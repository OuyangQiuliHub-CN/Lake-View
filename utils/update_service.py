#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``Lvus`` —— Lake View 后台更新服务（Windows 服务模式 + 控制台调试模式）。

规格单一来源：``docs/更新包与服务.md`` §2。

为什么是这样实现的
------------------
* **零新依赖**：不装 ``pywin32``，直接用 ``ctypes`` 调
  ``StartServiceCtrlDispatcherW`` / ``RegisterServiceCtrlHandlerExW`` /
  ``SetServiceStatus``。服务里的三件事（检查、下载、写 ready.json）本来就
  只用标准库。
* **同 exe 双形态**：服务可执行就是 ``view.exe --update-service``（规格 §2
  表格）。``viewer.py`` 在 Qt 初始化之前路由该参数，因此服务态**没有**
  Qt、没有窗口、没有 splash、不申请单实例互斥量（规格 U08）。
* **不替换正在运行的程序文件**：服务只把新版本下载到
  ``%ProgramData%\\LakeView\\downloads\\`` 并写 ``ready.json``；真正的替换
  交给主程序退出后的独立更新器（规格 §2.2「不做」那一条）。
* **失败静默重试**：一次网络失败只记日志，绝不退出进程——服务被 SCM
  判成「意外终止」会触发恢复策略，用户会看到一个莫名重启的后台服务。
* **可被停止唤醒的 sleep**：用 ``threading.Event.wait(秒)``，``sc stop``
  能立刻打断等待（规格 U06 要求无残留进程）。

安装 / 卸载**不在本模块**：服务由 ``LakeViewInstaller.iss`` 的
``sc create`` / ``sc delete`` 建删（规格 §2.3）。本模块绝不写注册表。

调试
----
``view.exe --update-service-console``：以控制台模式跑同一个循环（不向 SCM
注册），Ctrl+C 退出。QA 自测也用这条入口注入假 opener，全程不联网。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "SERVICE_NAME",
    "SERVICE_DISPLAY_NAME",
    "SERVICE_DESCRIPTION",
    "READY_FILE_NAME",
    "ServiceLog",
    "ServiceRuntime",
    "program_data_dir",
    "downloads_dir",
    "ready_path",
    "run_service",
    "run_console",
    "main",
]

# ── 服务标识（与 LakeViewInstaller.iss 必须一字不差）─────────────────
SERVICE_NAME = "Lvus"
SERVICE_DISPLAY_NAME = "Lake View Update Service"
SERVICE_DESCRIPTION = ("为 Lake View 提供自动更新、后台下载服务，"
                       "此服务是保持查看器最新、包最新的必要服务。")

READY_FILE_NAME = "ready.json"
LOG_FILE_NAME = "service.log"
#: 日志滚动：单文件上限 1 MB，保留 3 个历史副本（规格 §2.2）
LOG_MAX_BYTES = 1024 * 1024
LOG_BACKUPS = 3

#: 下载分块大小
_CHUNK = 64 * 1024

# ── Win32 常量 ─────────────────────────────────────────────────────
SERVICE_WIN32_OWN_PROCESS = 0x00000010
SERVICE_ACCEPT_STOP = 0x00000001
SERVICE_ACCEPT_SHUTDOWN = 0x00000004
SERVICE_CONTROL_STOP = 0x00000001
SERVICE_CONTROL_INTERROGATE = 0x00000004
SERVICE_CONTROL_SHUTDOWN = 0x00000005
SERVICE_STOPPED = 0x00000001
SERVICE_START_PENDING = 0x00000002
SERVICE_STOP_PENDING = 0x00000003
SERVICE_RUNNING = 0x00000004
ERROR_FAILED_SERVICE_CONTROLLER_CONNECT = 1063


# ── 目录与日志 ─────────────────────────────────────────────────────


def program_data_dir() -> str:
    """``%ProgramData%\\LakeView``（服务以 LocalSystem 运行，只写这里）。"""
    base = os.environ.get("ProgramData") or ""
    if not base:
        base = os.path.join(os.path.abspath(os.sep), "ProgramData")
    return os.path.join(base, "LakeView")


def downloads_dir() -> str:
    return os.path.join(program_data_dir(), "downloads")


def ready_path() -> str:
    return os.path.join(program_data_dir(), READY_FILE_NAME)


def log_path() -> str:
    return os.path.join(program_data_dir(), LOG_FILE_NAME)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ── 补丁索引 index.xml（规格 §5.3）──────────────────────────────────

#: 补丁索引地址：``tools/build_lkp.py`` 把 ``index.xml`` 写到仓库固定路径
#: ``patches/index.xml``（与 ``.lkp`` 同目录概念），服务读该文件的 raw 地址。
#: 用户明确「单独补丁仓库不能公开」，所以索引与包都走主仓库。
PATCH_INDEX_URL = (
    "https://raw.githubusercontent.com/OuyangQiuliHub-CN/Lake-View/main/patches/index.xml")
#: 覆盖索引地址的环境变量（内网/离线部署、以及 QA 注入用）
INDEX_URL_ENV = "LAKEVIEW_LKP_INDEX_URL"
#: 索引文件体积上限（正常只有几 KB；防被塞进巨型文件）
INDEX_MAX_BYTES = 2 * 1024 * 1024

INDEX_ROOT_TAG = "lkp-index"
INDEX_PACKAGE_TAG = "package"
#: ``<package>`` 的必备属性（缺任一 = 索引损坏，本轮跳过）
INDEX_REQUIRED_ATTRS = ("file", "version", "sha256", "size")

#: ``<年份>.<月份>.<构建日>[-<构建号>]``：``1.8.1`` / ``27.1.1-27H1``
_VERSION_LOOSE_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{1,2})(?:-([0-9A-Za-z]+))?$")
#: 版本号后缀里的构建号：``27H1`` -> (27, 1)
_BUILD_CODE_RE = re.compile(r"^(\d{2})H(\d+)$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class LkpIndexError(Exception):
    """``index.xml`` 结构不合法（缺节点 / 缺属性 / 值非法）。"""


def index_url() -> str:
    """索引地址：环境变量优先，否则 :data:`PATCH_INDEX_URL`。"""
    return (os.environ.get(INDEX_URL_ENV) or "").strip() or PATCH_INDEX_URL


def parse_version_loose(value: Any) -> Optional[Tuple[int, int, int, int, int]]:
    """把版本号解析成**可比较**的元组，兼容两套结构。

    * ``1.8.1``（26Hxx 阶段）→ ``(1, 8, 1, 0, 0)``
    * ``27.1.1-27H1``（27H1 起新结构）→ ``(27, 1, 1, 27, 1)``
    * ``27.1.1`` → ``(27, 1, 1, 0, 0)``

    后两位是版本号后缀里的**构建号** ``<YY>H<n>``，用于同一天多个包时定序。

    Returns:
        元组；**解析失败返回 ``None``**（调用方记日志跳过，绝不抛异常——
        规格要求「解析失败就跳过该轮」）。
    """
    text = str(value or "").strip()
    if text[:1] in ("v", "V") and text[1:2].isdigit():
        text = text[1:]
    match = _VERSION_LOOSE_RE.match(text)
    if not match:
        return None
    major, minor, micro = (int(match.group(1)), int(match.group(2)),
                           int(match.group(3)))
    build_year, build_seq = 0, 0
    suffix = match.group(4)
    if suffix:
        build = _BUILD_CODE_RE.match(suffix)
        if not build:
            return None
        build_year, build_seq = int(build.group(1)), int(build.group(2))
    return (major, minor, micro, build_year, build_seq)


def parse_index_xml(data: Any) -> List[Dict[str, Any]]:
    """解析 ``index.xml``，返回 ``[{"file","version","build","type","sha256",
    "size","released"}]``（节点顺序无意义）。

    Raises:
        LkpIndexError: 根节点不对、``<package>`` 缺必备属性、sha256/size/file
            值非法、版本号无法解析——**全部**视为「索引损坏 → 本轮跳过」。
    """
    import xml.etree.ElementTree as ET

    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data or b"")
    if not raw.strip():
        raise LkpIndexError("索引内容为空")
    try:
        root = ET.fromstring(raw)
    except Exception as exc:  # noqa: BLE001 - ParseError
        raise LkpIndexError("不是合法的 XML（%s）" % exc)

    if str(root.tag) != INDEX_ROOT_TAG:
        raise LkpIndexError("根节点必须是 <%s>（实际 <%s>）"
                            % (INDEX_ROOT_TAG, root.tag))

    packages: List[Dict[str, Any]] = []
    for node in list(root):
        if str(node.tag) != INDEX_PACKAGE_TAG:
            continue  # 未知节点忽略（前向兼容）
        attrs = {key: str(value or "").strip() for key, value in node.attrib.items()}
        missing = [key for key in INDEX_REQUIRED_ATTRS if not attrs.get(key)]
        if missing:
            raise LkpIndexError("<package> 缺少属性：%s" % ", ".join(missing))
        name = attrs["file"]
        if "/" in name or "\\" in name or name in (".", ".."):
            raise LkpIndexError("file 必须是纯文件名（实际：%r）" % name)
        if not _SHA256_RE.match(attrs["sha256"].lower()):
            raise LkpIndexError("%s 的 sha256 不是 64 位十六进制" % name)
        try:
            size = int(attrs["size"])
        except (TypeError, ValueError):
            raise LkpIndexError("%s 的 size 不是整数（实际：%r）"
                                % (name, attrs["size"]))
        if size < 0:
            raise LkpIndexError("%s 的 size 为负数" % name)
        if parse_version_loose(attrs["version"]) is None:
            raise LkpIndexError("%s 的 version 无法解析（实际：%r）"
                                % (name, attrs["version"]))
        packages.append({
            "file": name,
            "version": attrs["version"],
            "build": attrs.get("build", ""),
            "type": attrs.get("type", ""),
            "sha256": attrs["sha256"].lower(),
            "size": size,
            "released": attrs.get("released", ""),
        })
    return packages


def pick_package(packages: List[Dict[str, Any]],
                 current: str) -> Optional[Dict[str, Any]]:
    """选出「版本高于当前」里**最高**的那个包（节点顺序无意义）。

    Returns:
        命中的包字典；没有更新的包返回 ``None``；当前版本号无法解析也返回
        ``None``（调用方据此跳过该轮，不做任何下载）。
    """
    base = parse_version_loose(current)
    if base is None:
        return None
    best: Optional[Dict[str, Any]] = None
    best_key: Optional[Tuple[int, int, int, int, int]] = None
    for item in packages or []:
        key = parse_version_loose(item.get("version"))
        if key is None or key <= base:
            continue
        if best_key is None or key > best_key:
            best, best_key = item, key
    return best


class ServiceLog:
    """极简滚动日志：单文件 1 MB，滚动保留 3 个副本。

    为什么不用 ``logging.handlers.RotatingFileHandler``：服务的日志目录可能在
    ``%ProgramData%``（需要权限），而 ``logging`` 的异常处理会把 "文件被占用"
    变成静默丢失；这里自己写，**任何写日志失败都不影响服务逻辑**。
    """

    def __init__(self, path: str = "", max_bytes: int = LOG_MAX_BYTES,
                 backups: int = LOG_BACKUPS):
        self.path = path or log_path()
        self.max_bytes = max(1024, int(max_bytes))
        self.backups = max(0, int(backups))
        self._lock = threading.Lock()

    def _rotate(self) -> None:
        try:
            if not os.path.isfile(self.path):
                return
            if os.path.getsize(self.path) <= self.max_bytes:
                return
        except OSError:
            return
        for index in range(self.backups, 0, -1):
            older = "%s.%d" % (self.path, index)
            newer = "%s.%d" % (self.path, index - 1) if index > 1 else self.path
            try:
                if os.path.isfile(newer):
                    os.replace(newer, older)
            except OSError:
                pass

    def write(self, message: str, level: str = "INFO") -> None:
        line = "[%s] %s %s\n" % (_now_iso(), level, message)
        with self._lock:
            try:
                folder = os.path.dirname(self.path)
                if folder:
                    os.makedirs(folder, exist_ok=True)
                self._rotate()
                with open(self.path, "a", encoding="utf-8", newline="\n") as handle:
                    handle.write(line)
            except Exception:  # noqa: BLE001 - 日志失败绝不影响服务
                pass
        try:
            print(line.rstrip())
        except Exception:  # noqa: BLE001 - windowed 模式下 stdout 为 None
            pass

    def info(self, message: str) -> None:
        self.write(message, "INFO")

    def warn(self, message: str) -> None:
        self.write(message, "WARN")

    def error(self, message: str) -> None:
        self.write(message, "ERROR")


# ── 服务主体（纯逻辑，可离线测试）──────────────────────────────────

#: 补丁索引（仓库内固定路径，服务与客户端都读它）。
#: 用户明确「单独补丁仓库不能公开」，所以索引与 .lkp 都走主仓库：
#: 索引在 main 分支的 patches/index.xml，包作为 Release 资产（latest 可匿名下载）。
PATCH_INDEX_URL = (
    "https://raw.githubusercontent.com/OuyangQiuliHub-CN/Lake-View/main/patches/index.xml")


def _version_key(text: str):
    """版本号 → 可比较元组（取所有数字段）；无法解析返回 None。

    两种结构都要能吃：``1.8.1`` 与 ``27.1.1-27H1`` → (27,1,1,27,1)；
    解析失败返回 None，调用方跳过该条，不影响其它包。
    """
    import re
    parts = re.findall(r"\d+", str(text or ""))
    return tuple(int(p) for p in parts) if parts else None


def _pick_from_index(packages: list, current_version: str) -> dict:
    """从索引里挑出版本高于当前、且最高的一个包（节点顺序无意义）。

    版本比较用 ``utils.version`` 的宽松解析：新结构（27.1.1-27H1）与旧结构
    （1.8.1）都可能出现，解析失败即跳过该条，绝不抛异常。
    """
    best = None
    best_key = None
    for item in packages or []:
        version = str(item.get("version") or "").strip()
        if not version:
            continue
        key = _version_key(version)
        if key is None:
            continue
        if current_version:
            cur = _version_key(current_version)
            if cur is not None and key <= cur:
                continue
        if best_key is None or key > best_key:
            best, best_key = item, key
    return best or {}


def parse_index_xml(data: bytes) -> list:
    """解析 ``<lkp-index>``，返回 ``[{file,version,build,type,sha256,size,url}]``。

    结构坏 / 缺节点 → 返回空列表（调用方据此跳过本轮，不写 ready.json）。
    """
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(data)
    except Exception:  # noqa: BLE001
        return []
    if root.tag != "lkp-index":
        return []
    out = []
    for node in root.findall("package"):
        item = dict(node.attrib)
        if not item.get("file") or not item.get("version"):
            continue
        out.append(item)
    return out


class ServiceRuntime:
    """一次服务生命周期的运行体：检查 → 下载 → 写 ready.json → 等待。

    所有可注入点都是**为了让 QA 能完全离线**跑：``opener`` 换成假对象
    即可，``work_dir`` 换成临时目录，``stop_event`` 换成自己控制的 Event。
    """

    def __init__(self, *, stop_event: Optional[threading.Event] = None,
                 opener: Any = None, interval_hours: Optional[int] = None,
                 work_dir: str = "", logger: Optional[ServiceLog] = None,
                 current_version: str = "", index_url: str = "",
                 proxy: Optional[str] = None):
        self.stop_event = stop_event or threading.Event()
        self.opener = opener
        self.interval_hours = (int(interval_hours) if interval_hours
                               else self._config_interval())
        self.work_dir = work_dir or program_data_dir()
        self.log = logger or ServiceLog(os.path.join(self.work_dir, LOG_FILE_NAME))
        self._version = str(current_version or "")
        self.index_url = str(index_url or "") or globals()["index_url"]()
        self._proxy = proxy

    # ── 配置 ────────────────────────────────────────────────

    @staticmethod
    def _config_interval() -> int:
        """``config.get_update_service_interval_hours()``（默认 6，1–168）。"""
        try:
            from utils.config import AppConfig
            return int(AppConfig().get_update_service_interval_hours())
        except Exception:  # noqa: BLE001 - 配置不可用时用默认值
            return 6

    @property
    def current_version(self) -> str:
        """当前程序版本：优先注入值，否则 ``utils.version.VERSION``。"""
        if self._version:
            return self._version
        from utils.lkp_package import current_version
        return current_version()

    def _proxy_url(self) -> str:
        """按配置拼代理 URL（HTTP 代理带认证；SOCKS 交给 ``utils.proxy``）。"""
        if self._proxy is not None:
            return str(self._proxy)
        try:
            from utils.config import AppConfig
            cfg = AppConfig()
            if cfg.get_update_proxy_type() != "http":
                # SOCKS 需要 PySocks 的 handler，由 _download_opener 走 utils.proxy
                return ""
            return cfg.build_update_proxy_url()
        except Exception:  # noqa: BLE001
            return ""

    # ── 路径 ────────────────────────────────────────────────

    def downloads_dir(self) -> str:
        return os.path.join(self.work_dir, "downloads")

    def ready_path(self) -> str:
        return os.path.join(self.work_dir, READY_FILE_NAME)

    # ── 单次检查 ────────────────────────────────────────────

    def _pick_from_patch_index(self):
        """读补丁索引并选包。返回 ``(picked_dict_or_empty, index_available)``。

        ``index_available=False`` 表示索引本身拿不到/解析失败 → 调用方回退 API。
        """
        try:
            opener = self.opener
            if opener is None:
                from urllib.request import build_opener
                opener = build_opener()
            resp = opener.open(PATCH_INDEX_URL, timeout=30)
            try:
                raw = resp.read()
            finally:
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass
            packages = parse_index_xml(raw)
            if not packages:
                self.log.warn("补丁索引为空或解析失败，回退 Release API")
                return {}, False
            return _pick_from_index(packages, self.current_version), True
        except Exception as exc:  # noqa: BLE001 - 索引不可达不算失败
            self.log.warn("读取补丁索引失败：%r，回退 Release API" % (exc,))
            return {}, False

    def tick(self) -> Dict[str, Any]:
        """做一次「检查 + 有必要就下载」，**绝不抛异常**（规格 §2.2）。

        Returns:
            ``{"ok": bool, "available": bool, "version": str,
            "path": str, "error": str}``。
        """
        result: Dict[str, Any] = {"ok": False, "available": False,
                                  "version": "", "path": "", "error": ""}
        started = time.time()
        try:
            # ① 优先走**补丁索引**（主仓库 patches/index.xml）：
            #    .lkp 独立发布、索引固定路径；索引拿不到或没有更高版本才回退
            #    GitHub Release API —— 避免单一通道故障导致服务"永远不更新"。
            picked, index_ok = self._pick_from_patch_index()
            if index_ok:
                # 测试更新只发给 beta 频道用户（release 用户永远看不到）
                if picked and str(picked.get("level") or "").lower() == "beta" \
                        and str(self.channel or "").lower() != "beta":
                    self.log.info("跳过测试更新（当前为 %s 频道）" % self.channel)
                    picked = {}
                if not picked:
                    result["ok"] = True
                    self.log.info("索引中已无更高版本（当前 %s）"
                                  % (self.current_version or "?"))
                    return result
                name = str(picked.get("file") or "")
                url = str(picked.get("url") or "").strip()
                if not url:
                    # 索引未写 url → 用 Release latest 下载地址（主仓库公开可匿名）
                    url = ("https://github.com/OuyangQiuliHub-CN/Lake-View/"
                           "releases/latest/download/%s" % name)
                self.log.info("索引命中新版本 %s（%s）"
                              % (picked.get("version"), name))
                asset = {"name": name, "url": url,
                         "size": int(picked.get("size") or 0)}
                path = self._download(asset)
                if not path:
                    result["error"] = "下载失败：%s" % name
                    return result
                result.update({"ok": True, "available": True,
                               "version": str(picked.get("version") or ""),
                               "path": path})
                self._write_ready(result["version"], path, "patch-index")
                return result

            from utils import auto_update
            version = self.current_version
            channel = self.channel
            proxy = self._proxy_url()
            self.log.info("开始检查更新（当前 %s，通道 %s）" % (version or "?", channel))

            if self.opener is None:
                info = auto_update.check_for_update(version, channel, proxy=proxy)
            else:
                info = auto_update.check_for_update(version, channel,
                                                    proxy=proxy, opener=self.opener)

            if info.error:
                result["error"] = info.error
                self.log.warn("检查更新失败：%s（%.1f 秒后进入下一轮等待）"
                              % (info.error, time.time() - started))
                return result

            result["ok"] = True
            if not info.available:
                self.log.info("已是最新版本（远端 %s）" % (info.latest_version or "?"))
                return result

            result["available"] = True
            result["version"] = str(info.latest_version or "")
            self.log.info("发现新版本 %s（通道 %s）"
                          % (info.latest_version or "?", info.channel))

            asset = (auto_update.pick_asset(info, ".lkp")
                     or auto_update.pick_asset(info, ".exe"))
            if not asset:
                result["error"] = "该版本没有可下载的安装包"
                self.log.warn(result["error"])
                return result

            path = self._download(asset)
            if not path:
                result["error"] = "下载失败：%s" % (asset.get("name") or "?")
                return result

            result["path"] = path
            self._write_ready(result["version"], path, info.channel)
            self.log.info("已下载 %s → %s，ready.json 已更新"
                          % (os.path.basename(path), self.ready_path()))
            return result
        except Exception as exc:  # noqa: BLE001 - 一次失败绝不退出服务
            result["error"] = "检查/下载异常：%r" % (exc,)
            self.log.error(result["error"])
            return result

    def _download(self, asset: Dict[str, Any]) -> str:
        """把资产下载到 ``downloads/``（先 ``.part`` 再改名）。

        Returns:
            本地绝对路径；失败返回空串（原因已写日志）。
        """
        name = os.path.basename(str(asset.get("name") or ""))
        url = str(asset.get("url") or "")
        if not name or not url:
            self.log.warn("资产信息不完整（name=%r url=%r）" % (name, url))
            return ""
        # 文件名安全：只留 basename 且去掉路径分隔符（防目录穿越）
        name = name.replace("\\", "_").replace("/", "_")
        folder = self.downloads_dir()
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self.log.error("无法创建下载目录 %s：%r" % (folder, exc))
            return ""
        target = os.path.join(folder, name)
        part = target + ".part"
        try:
            expected = int(asset.get("size") or 0)
        except (TypeError, ValueError):
            expected = 0

        opener = self._download_opener()
        if opener is None:
            self.log.warn("没有可用的网络 opener，跳过下载")
            return ""

        response = None
        written = 0
        try:
            import urllib.request
            from utils.auto_update import USER_AGENT
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            response = opener.open(request, timeout=60.0)
            with open(part, "wb") as handle:
                while True:
                    if self.stop_event.is_set():
                        self.log.warn("下载被服务停止打断：%s" % name)
                        break
                    block = response.read(_CHUNK)
                    if not block:
                        break
                    handle.write(block)
                    written += len(block)
        except Exception as exc:  # noqa: BLE001 - 网络错误只记录
            self.log.error("下载 %s 失败：%r" % (name, exc))
            try:
                if os.path.isfile(part):
                    os.remove(part)
            except OSError:
                pass
            return ""
        finally:
            try:
                if response is not None:
                    response.close()
            except Exception:  # noqa: BLE001
                pass

        if expected and written != expected:
            self.log.warn("%s 的大小与远端不符（远端 %d，实际 %d），丢弃"
                          % (name, expected, written))
            try:
                os.remove(part)
            except OSError:
                pass
            return ""
        try:
            os.replace(part, target)
        except OSError as exc:
            self.log.error("下载落盘失败 %s：%r" % (name, exc))
            return ""
        return target

    def _download_opener(self):
        """下载用 opener：注入优先，否则按 :mod:`utils.proxy` 配置构造。"""
        if self.opener is not None:
            return self.opener
        try:
            from utils.config import AppConfig
            from utils.proxy import build_opener
            cfg = AppConfig()
            return build_opener(cfg.get_update_proxy(), cfg.get_update_proxy_type(),
                                cfg.get_update_proxy_user(),
                                cfg.get_update_proxy_password())
        except Exception as exc:  # noqa: BLE001 - 代理配置错误不该让服务退出
            self.log.error("构造网络 opener 失败：%r" % (exc,))
            return None

    def _write_ready(self, version: str, path: str, channel: str) -> bool:
        """写 ``ready.json``（``{"version","path","checked_at"}``，原子改名）。"""
        data = {
            "version": str(version or ""),
            "path": str(path or ""),
            "checked_at": _now_iso(),
            "channel": str(channel or ""),
        }
        target = self.ready_path()
        tmp = target + ".tmp"
        try:
            folder = os.path.dirname(target)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            os.replace(tmp, target)
            return True
        except Exception as exc:  # noqa: BLE001
            self.log.error("写 ready.json 失败：%r" % (exc,))
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return False

    # ── 循环 ────────────────────────────────────────────────

    def run(self, iterations: Optional[int] = None) -> int:
        """服务主循环：每 ``interval_hours`` 小时检查一次，直到 stop 事件。

        Args:
            iterations: 只跑 N 轮（测试用）；None 表示一直跑到停止事件。

        Returns:
            进程退出码（0 = 正常停止）。
        """
        self.log.info("Lake View 更新服务循环启动（间隔 %d 小时，目录 %s）"
                      % (self.interval_hours, self.work_dir))
        if not os.path.isdir(self.work_dir):
            try:
                os.makedirs(self.downloads_dir(), exist_ok=True)
            except Exception as exc:  # noqa: BLE001
                self.log.error("无法创建服务目录 %s：%r" % (self.work_dir, exc))
        rounds = 0
        while not self.stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - 双保险：tick 已自吞异常
                self.log.error("检查轮次异常：%r" % (exc,))
            rounds += 1
            if iterations is not None and rounds >= int(iterations):
                break
            if self.stop_event.is_set():
                break
            # 可被 sc stop 立刻唤醒的 sleep（不是 time.sleep）
            self.stop_event.wait(max(60, self.interval_hours * 3600))
        self.log.info("Lake View 更新服务循环结束（共 %d 轮）" % rounds)
        return 0


# ── Win32 服务封装（ctypes，零依赖）────────────────────────────────

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    class SERVICE_STATUS(ctypes.Structure):
        """Win32 ``SERVICE_STATUS``（WINSVC.h）。"""

        _fields_ = [
            ("dwServiceType", wintypes.DWORD),
            ("dwCurrentState", wintypes.DWORD),
            ("dwControlsAccepted", wintypes.DWORD),
            ("dwWin32ExitCode", wintypes.DWORD),
            ("dwServiceSpecificExitCode", wintypes.DWORD),
            ("dwCheckPoint", wintypes.DWORD),
            ("dwWaitHint", wintypes.DWORD),
        ]

    #: ``LPSERVICE_STATUS_HANDLE``（必须当指针取，否则 64 位会被截断成 int）
    SERVICE_STATUS_HANDLE = ctypes.c_void_p
    #: ``LPHANDLER_FUNCTION_EX``
    HANDLER_EX = ctypes.WINFUNCTYPE(wintypes.DWORD,      # dwControl
                                    wintypes.DWORD,      # dwEventType
                                    ctypes.c_void_p,     # lpEventData
                                    ctypes.c_void_p)     # lpContext
    #: ``LPSERVICE_MAIN_FUNCTIONW``
    SERVICE_MAIN_FUNCTION = ctypes.WINFUNCTYPE(
        None, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR))

    class SERVICE_TABLE_ENTRYW(ctypes.Structure):
        """Win32 ``SERVICE_TABLE_ENTRYW``。"""

        _fields_ = [
            ("lpServiceName", wintypes.LPWSTR),
            ("lpServiceProc", SERVICE_MAIN_FUNCTION),
        ]

    _advapi32.RegisterServiceCtrlHandlerExW.argtypes = [
        wintypes.LPCWSTR, HANDLER_EX, ctypes.c_void_p]
    _advapi32.RegisterServiceCtrlHandlerExW.restype = SERVICE_STATUS_HANDLE
    _advapi32.SetServiceStatus.argtypes = [
        SERVICE_STATUS_HANDLE, ctypes.POINTER(SERVICE_STATUS)]
    _advapi32.SetServiceStatus.restype = wintypes.BOOL
    _advapi32.StartServiceCtrlDispatcherW.argtypes = [
        ctypes.POINTER(SERVICE_TABLE_ENTRYW)]
    _advapi32.StartServiceCtrlDispatcherW.restype = wintypes.BOOL

    _status_handle: Any = None
    _stop_event: Optional[threading.Event] = None

    def _report_status(state: int, accepted: int = 0,
                       exit_code: int = 0, wait_hint: int = 0) -> None:
        """``SetServiceStatus`` 上报当前状态（不抛异常）。"""
        if _status_handle is None:
            return
        try:
            status = SERVICE_STATUS(SERVICE_WIN32_OWN_PROCESS, int(state),
                                    int(accepted), int(exit_code), 0, 0,
                                    int(wait_hint))
            _advapi32.SetServiceStatus(_status_handle, ctypes.byref(status))
        except Exception as exc:  # noqa: BLE001 - 上报失败也只能记日志
            print("[Lvus] SetServiceStatus 失败: %r" % (exc,))

    def _control_handler(control: int, event_type: int,
                         event_data: Any, context: Any) -> int:
        """``HandlerEx``：响应 STOP / SHUTDOWN（规格 §2.1）。"""
        try:
            if control in (SERVICE_CONTROL_STOP, SERVICE_CONTROL_SHUTDOWN):
                if _stop_event is not None:
                    _stop_event.set()
                # 先报 STOP_PENDING，SCM 才不会在 30 秒后强杀进程
                _report_status(SERVICE_STOP_PENDING,
                               accepted=SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN,
                               wait_hint=5000)
        except Exception:  # noqa: BLE001 - 控制处理绝不能抛
            pass
        return 0

    # 保持引用：ctypes 回调被 GC 回收后 SCM 再回调就是野指针
    _control_handler_ref = HANDLER_EX(_control_handler)

    def _service_main(argc: int, argv: Any) -> None:
        """``ServiceMain``：注册 handler → 上报 RUNNING → 跑循环 → 上报 STOPPED。"""
        global _status_handle
        try:
            _status_handle = _advapi32.RegisterServiceCtrlHandlerExW(
                SERVICE_NAME, _control_handler_ref, None)
        except Exception as exc:  # noqa: BLE001
            print("[Lvus] RegisterServiceCtrlHandlerExW 异常: %r" % (exc,))
            return
        if not _status_handle:
            print("[Lvus] RegisterServiceCtrlHandlerExW 失败: %s"
                  % ctypes.get_last_error())
            return

        _report_status(SERVICE_START_PENDING, wait_hint=5000)
        _report_status(SERVICE_RUNNING,
                       accepted=SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN)
        log = ServiceLog()
        log.info("Lvus 已启动（pid=%d）" % os.getpid())

        runtime = ServiceRuntime(stop_event=_stop_event)
        try:
            runtime.run()
        except Exception as exc:  # noqa: BLE001 - 服务主函数绝不能裸崩
            log.error("服务循环异常退出：%r" % (exc,))

        _report_status(SERVICE_STOP_PENDING,
                       accepted=SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN,
                       wait_hint=5000)
        _report_status(SERVICE_STOPPED)
        log.info("Lvus 已停止")

    _service_main_ref = SERVICE_MAIN_FUNCTION(_service_main)
else:  # pragma: no cover - 非 Windows 仅用于导入与静态检查
    _advapi32 = None
    SERVICE_STATUS = None  # type: ignore[assignment]
    SERVICE_STATUS_HANDLE = None  # type: ignore[assignment]
    HANDLER_EX = None  # type: ignore[assignment]
    SERVICE_MAIN_FUNCTION = None  # type: ignore[assignment]
    SERVICE_TABLE_ENTRYW = None  # type: ignore[assignment]
    _status_handle = None
    _stop_event = None
    _service_main_ref = None
    _control_handler_ref = None


def run_service() -> int:
    """服务模式入口（``view.exe --update-service``，由 SCM 拉起）。

    Returns:
        进程退出码：0 = 正常结束；1 = 不在 Windows 或未被 SCM 拉起。
    """
    if sys.platform != "win32" or _advapi32 is None:
        print("[Lvus] 当前平台不支持 Windows 服务模式")
        return 1

    global _stop_event
    _stop_event = threading.Event()

    table = (SERVICE_TABLE_ENTRYW * 2)()
    table[0].lpServiceName = SERVICE_NAME
    table[0].lpServiceProc = _service_main_ref
    table[1].lpServiceName = None
    table[1].lpServiceProc = ctypes.cast(None, SERVICE_MAIN_FUNCTION)

    try:
        ok = _advapi32.StartServiceCtrlDispatcherW(table)
    except Exception as exc:  # noqa: BLE001
        ServiceLog().error("StartServiceCtrlDispatcherW 异常：%r" % (exc,))
        return 1

    if not ok:
        code = ctypes.get_last_error()
        log = ServiceLog()
        if code == ERROR_FAILED_SERVICE_CONTROLLER_CONNECT:
            # 手工双击/命令行跑服务模式时的必然结果：没有 SCM 连接
            log.error("未被服务控制管理器拉起（错误 1063）；"
                      "调试请用 --update-service-console")
        else:
            log.error("StartServiceCtrlDispatcherW 失败（错误 %d）" % code)
        return 1
    return 0


# ── 控制台调试模式 ─────────────────────────────────────────────────

def run_console(*, stop_event: Optional[threading.Event] = None,
                opener: Any = None, iterations: Optional[int] = None,
                work_dir: str = "", interval_hours: Optional[int] = None) -> int:
    """控制台模式跑同一个循环（``--update-service-console``）。

    Args:
        stop_event: 外部控制的停止事件（测试用）；None 时 Ctrl+C 停止。
        opener: 注入的 opener（测试用假对象，全程不联网）。
        iterations: 只跑 N 轮；None 表示一直跑。
        work_dir: 服务目录（测试用临时目录）；空串 = ``%ProgramData%\\LakeView``。
        interval_hours: 覆盖检查间隔（测试用）。

    Returns:
        0。
    """
    event = stop_event or threading.Event()
    logger = ServiceLog(os.path.join(work_dir or program_data_dir(), LOG_FILE_NAME))
    if stop_event is None:
        # Ctrl+C 优雅退出（非主线程注册信号会抛 ValueError，忽略即可）
        try:
            import signal

            def _on_break(_signum, _frame):
                event.set()

            signal.signal(signal.SIGINT, _on_break)
            signal.signal(signal.SIGTERM, _on_break)
        except Exception:  # noqa: BLE001
            pass
    logger.info("控制台调试模式启动（Lvus）")
    runtime = ServiceRuntime(stop_event=event, opener=opener,
                             interval_hours=interval_hours, work_dir=work_dir,
                             logger=logger)
    try:
        runtime.run(iterations=iterations)
    except KeyboardInterrupt:  # pragma: no cover - 交互式
        event.set()
    return 0


def main() -> int:
    """``--update-service-console`` 的入口。"""
    return run_console()


def read_ready() -> Dict[str, Any]:
    """读 ``%ProgramData%\\LakeView\\ready.json``（供主程序启动时提示用）。

    不存在 / 损坏返回 ``{}``，**绝不抛异常**。
    """
    try:
        with open(ready_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def describe_ready(data: Optional[Dict[str, Any]] = None) -> str:
    """一行话描述 ready.json（日志 / 提示用）。"""
    payload = read_ready() if data is None else dict(data or {})
    version = str(payload.get("version") or "?")
    path = str(payload.get("path") or "")
    return "已下载 Lake View %s → %s" % (version, os.path.basename(path) or "?")
