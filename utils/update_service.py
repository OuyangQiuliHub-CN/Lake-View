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
* **检查来源是补丁索引**：读主仓库 ``patches/index.xml``（规格 §5.3），
  **不再**查 GitHub Release API。选包规则：版本高于当前 ``VERSION`` 者取
  最高；下载后必须核对 ``sha256`` 与 ``size``，不符即弃用并记日志；
  索引坏（XML 解析失败 / 缺必备属性）→ 记日志**本轮跳过**，不改 ``ready.json``。
* **版本号兼容两套结构**（规格 §5.2）：``1.8.1`` 与 ``27.1.1-27H1`` 都能比较，
  解析失败就跳过该轮，绝不抛异常。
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
#: 服务/更新器**已经装好**的证据：主程序启动时据此弹「更新已完成」
APPLIED_FILE_NAME = "applied.json"
#: 传给更新器副本：应用完成后把 ``Lvus`` 服务重新拉起来（服务自动安装流程用）
APPLY_RESTART_SERVICE_FLAG = "--apply-update-restart-service"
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


def applied_path() -> str:
    return os.path.join(program_data_dir(), APPLIED_FILE_NAME)


def read_applied() -> Dict[str, Any]:
    """读 ``%ProgramData%/LakeView/applied.json``；不存在/损坏返回 ``{}``。"""
    try:
        with open(applied_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def write_applied(data: Dict[str, Any]) -> bool:
    """原子写 ``applied.json``（``<path>.tmp`` → ``os.replace``）。"""
    target = applied_path()
    tmp = target + ".tmp"
    try:
        folder = os.path.dirname(target)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data or {}, handle, ensure_ascii=False, indent=2,
                      sort_keys=True)
        os.replace(tmp, target)
        return True
    except Exception:  # noqa: BLE001
        _remove_quietly(tmp)
        return False


def discard_applied() -> bool:
    """删除 ``applied.json``（弹过摘要就删；失败由调用方写 ``shown`` 兜底）。"""
    target = applied_path()
    try:
        if os.path.isfile(target):
            os.remove(target)
        return not os.path.isfile(target)
    except OSError:
        return False


def record_applied(staging_dir: str, app_dir: str, result: Dict[str, Any],
                   *, applied_at: str = "") -> Dict[str, Any]:
    """把一次成功应用写成 ``applied.json``（服务/更新器两条链路共用）。

    版本/构建号/更新类型/更新日志都取自 staging 里的 ``manifest.json``
    ——它是 :func:`utils.lkp_package.stage_lkp` 写的规范化副本，一定有。

    Returns:
        写入的字典；失败返回 ``{}``（**不抛异常**，应用本身已经成功了）。
    """
    data: Dict[str, Any] = {
        "version": "",
        "build": "",
        "type": "",
        "notes": "",
        "applied_at": applied_at or _now_iso(),
        "files_applied": int(len((result or {}).get("updated") or [])),
        "files_removed": int(len((result or {}).get("removed") or [])),
        "app_dir": str(app_dir or ""),
        "shown": False,
    }
    try:
        manifest_path = os.path.join(str(staging_dir or ""), "manifest.json")
        with open(manifest_path, "r", encoding="utf-8-sig") as handle:
            manifest = json.load(handle)
        if isinstance(manifest, dict):
            data["version"] = str(manifest.get("version") or "")
            data["build"] = str(manifest.get("build_code") or "")
            data["type"] = str(manifest.get("update_type") or "")
            data["notes"] = str(manifest.get("notes") or "")
    except Exception:  # noqa: BLE001 - 读不到 manifest 也要记下"装过了"
        pass
    write_applied(data)
    return data


def _process_image_paths() -> List[str]:
    """枚举所有进程的镜像路径（ctypes，不依赖 Qt / tasklist）。

    失败返回空列表——调用方据此决定「无法判定」。
    """
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_wchar_p, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        count = 2048
        while True:
            array = (wintypes.DWORD * count)()
            needed = wintypes.DWORD(0)
            if not psapi.EnumProcesses(array, ctypes.sizeof(array),
                                       ctypes.byref(needed)):
                return []
            total = int(needed.value) // ctypes.sizeof(wintypes.DWORD)
            if total < count:
                break
            count *= 2

        paths: List[str] = []
        for index in range(total):
            pid = int(array[index])
            if pid <= 0 or pid == os.getpid():
                continue
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
            if not handle:
                continue
            try:
                buffer = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(len(buffer))
                if kernel32.QueryFullProcessImageNameW(
                        handle, 0, buffer, ctypes.byref(size)):
                    value = buffer.value
                    if value:
                        paths.append(value)
            finally:
                kernel32.CloseHandle(handle)
        return paths
    except Exception:  # noqa: BLE001 - 枚举失败按"无法判定"处理
        return []


def is_main_app_running(*, image_paths: Optional[List[str]] = None
                        ) -> Tuple[bool, str]:
    """主程序（``view.exe``）是否有实例在运行（**不含本进程与更新器副本**）。

    Returns:
        ``(running, 说明)``。**无法判定时按「正在运行」处理**——宁可写
        ready.json 让主程序下次退出时装，也绝不冒险替换正在被读的文件。
    """
    exe_name = os.path.basename(str(sys.executable or "")).lower()
    if not exe_name:
        return (True, "无法确定本程序名称")
    paths = _process_image_paths() if image_paths is None else list(image_paths)
    if not paths:
        return (True, "无法枚举进程（保守按运行中处理）")
    hits = []
    for path in paths:
        name = os.path.basename(str(path)).lower()
        if name == exe_name:
            hits.append(path)
    if hits:
        return (True, "%d 个实例在运行" % len(hits))
    return (False, "未发现运行中的实例")


# ── 计费网络（规格 §7.8：按流量计费的网络默认不下载）──────────────
#: INetworkListManager（COM）：CLSID 与 IID 都取自 Windows SDK
_NLM_CLSID = "{DCB00C01-570F-4A9B-8D69-199FDBA5723B}"
_NLM_IID = "{DCB00005-570F-4A9B-8D69-199FDBA5723B}"
#: IsConnectionMetered 在 INetworkListManager 虚表中的槽位
#: （IUnknown 3 + IDispatch 4 + 6 个属性/方法 = 13）
_NLM_VT_IS_METERED = 13
_NLM_VT_RELEASE = 2


def is_metered_connection() -> bool:
    """当前网络是否**按流量计费**（手机热点等）。

    实现：``ctypes`` 直调 COM 的 ``INetworkListManager::IsConnectionMetered``
    （**不装 pywin32**），先 ``CoCreateInstance`` 再按虚表取第 13 个槽。

    **任何失败都返回 False（视为非计费）**——检测不出就把更新卡死，比多花
    一点流量糟糕得多（用户明确要求这条降级方向）。
    """
    if sys.platform != "win32":
        return False
    ole32 = None
    interface = None
    try:
        import ctypes
        from ctypes import wintypes
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD),
                        ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD),
                        ("Data4", ctypes.c_ubyte * 8)]

        clsid = GUID()
        iid = GUID()
        if ole32.CLSIDFromString(ctypes.c_wchar_p(_NLM_CLSID),
                                 ctypes.byref(clsid)) < 0:
            return False
        if ole32.CLSIDFromString(ctypes.c_wchar_p(_NLM_IID),
                                 ctypes.byref(iid)) < 0:
            return False

        # 已初始化（RPC_E_CHANGED_MODE = -2147417850）时继续用现有套间
        ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        pointer = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1,
                                    ctypes.byref(iid), ctypes.byref(pointer))
        if hr < 0 or not pointer.value:
            return False
        interface = pointer

        vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
        entry = vtable[0]
        prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                       ctypes.POINTER(ctypes.c_short))
        func = prototype(entry[_NLM_VT_IS_METERED])
        flag = ctypes.c_short(-1)
        hr = func(pointer, ctypes.byref(flag))
        return bool(hr == 0 and flag.value != 0)
    except Exception:  # noqa: BLE001 - 检测失败按非计费处理
        return False
    finally:
        try:
            if interface is not None and ole32 is not None:
                vtable = ctypes.cast(interface,
                                     ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
                release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(
                    vtable[0][_NLM_VT_RELEASE])
                release(interface)
        except Exception:  # noqa: BLE001
            pass


def targets_writable(app_dir: str, plan: Any) -> Tuple[bool, str]:
    """预检：``plan`` 里要替换的每个文件是否**当前可写**（未被占用）。

    为什么先查再做：``updater.apply_update`` 是逐文件替换，中途遇到占用会
    「装了一半」。服务自动安装必须避免半套状态，所以先一次性探测，任一被
    占用就整轮放弃（ready.json 留着，主程序退出后仍能装）。

    Returns:
        ``(全部可写?, 第一个被占用的相对路径)``。文件**不存在**也算可写
        （新建不需要解开旧锁）。
    """
    try:
        downloads = list(getattr(plan, "download", None) or [])
    except Exception:  # noqa: BLE001
        downloads = []
    for item in downloads:
        rel = str(getattr(item, "path", "") or "")
        if not rel:
            continue
        target = os.path.join(str(app_dir), *rel.split("/"))
        if not os.path.exists(target):
            continue
        try:
            with open(target, "r+b"):
                pass
        except Exception:  # noqa: BLE001 - 被占用 / 无权限
            return (False, rel)
    return (True, "")


def start_service(name: str = SERVICE_NAME) -> bool:
    """启动本服务（更新器副本应用完成后把它拉回来）。失败返回 False。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        manager = advapi32.OpenSCManagerW(None, None, 0x0001)  # CONNECT
        if not manager:
            return False
        try:
            handle = advapi32.OpenServiceW(manager, ctypes.c_wchar_p(name),
                                           0x0010)  # START
            if not handle:
                return False
            try:
                return bool(advapi32.StartServiceW(handle, 0, None))
            finally:
                advapi32.CloseServiceHandle(handle)
        finally:
            advapi32.CloseServiceHandle(manager)
    except Exception:  # noqa: BLE001
        return False


def downloads_dir() -> str:
    return os.path.join(program_data_dir(), "downloads")


def ready_path() -> str:
    return os.path.join(program_data_dir(), READY_FILE_NAME)


def log_path() -> str:
    return os.path.join(program_data_dir(), LOG_FILE_NAME)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _user_agent() -> str:
    """HTTP User-Agent（GitHub raw 与 Release 资产都要求带 UA）。"""
    try:
        from utils.auto_update import USER_AGENT
        return USER_AGENT
    except Exception:  # noqa: BLE001 - 版本模块不可用也不影响下载
        return "LakeView-UpdateService/1.0"


def _remove_quietly(path: str) -> None:
    """删文件，失败静默（服务里任何清理动作都不值得抛异常）。"""
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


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
            # 频道等级（可选）：``beta`` 表示测试包，只发给 beta 频道用户
            "level": attrs.get("level", ""),
            # 灰度百分比（可选，1–100，缺省 100 = 全员可见；规格 §7.2）
            "rollout": attrs.get("rollout", ""),
            # 最低程序版本（可选）：低于它时列表显示「需要更高程序版本」
            "min_app": attrs.get("min_app", ""),
            # ``tools/build_lkp.py`` 会写可选 url（发布到 Release 后的资产地址）；
            # 为空时客户端按「索引同目录 + file」解析（工具里就是这么约定的）
            "url": attrs.get("url", ""),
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


def config_opener():
    """按 :class:`utils.config.AppConfig` 的代理设置构造 opener（HTTP/SOCKS）。

    设置页与「下载」共用；构造失败返回 ``None``（调用方按"没有网络"处理）。
    """
    try:
        from utils.config import AppConfig
        from utils.proxy import build_opener
        cfg = AppConfig()
        return build_opener(cfg.get_update_proxy(), cfg.get_update_proxy_type(),
                            cfg.get_update_proxy_user(),
                            cfg.get_update_proxy_password())
    except Exception:  # noqa: BLE001 - 代理配置错误不该让调用方崩
        return None


def fetch_index_packages(*, opener: Any = None, index_url: str = "") -> Tuple[List[Dict[str, Any]], str]:
    """取并严格解析 ``index.xml``（服务与设置页共用）。

    Args:
        opener: 可注入 opener（测试用假响应）；None 时按配置构造。
        index_url: 覆盖索引地址；空串用 :func:`index_url`。

    Returns:
        ``(packages, error)``。**失败时 packages 为空、error 为人话原因**，
        绝不抛异常（设置页要把原因显示出来，服务要记日志后跳过本轮）。
    """
    url = str(index_url or "") or globals()["index_url"]()
    net = opener if opener is not None else config_opener()
    if net is None:
        return [], "无法初始化网络请求（代理配置不可用）"

    response = None
    try:
        import urllib.request
        request = urllib.request.Request(url, headers={"User-Agent": _user_agent()})
        response = net.open(request, timeout=30.0)
        raw = response.read(INDEX_MAX_BYTES + 1)
    except Exception as exc:  # noqa: BLE001 - 网络错误只返回原因
        # ⚠️ 不能 %r：URLError 的 repr 会把嵌套元组与 WinSock 错误号原样吐给
        # 用户（2026-12-14 截图：URLError(ConnectionResetError(10054, ...))）。
        from utils.net_errors import describe_net_error
        return [], "读取补丁索引失败：%s" % describe_net_error(exc)
    finally:
        try:
            if response is not None:
                response.close()
        except Exception:  # noqa: BLE001
            pass

    if len(raw) > INDEX_MAX_BYTES:
        return [], "补丁索引超过 %d 字节上限" % INDEX_MAX_BYTES
    try:
        return parse_index_xml(raw), ""
    except LkpIndexError as exc:
        return [], "补丁索引格式错误：%s" % exc


def download_package(package: Dict[str, Any], dest_dir: str, *,
                     opener: Any = None, index_url: str = "",
                     stop_event: Optional[threading.Event] = None) -> Tuple[str, str]:
    """下载并校验一个索引条目（服务与设置页共用同一套校验）。

    ``url`` 优先用索引里的属性；为空时按「索引同目录 + file」解析
    （与 ``tools/build_lkp.py`` 的约定一致）。**sha256 与 size 都要核对**。

    Returns:
        ``(path, error)``；失败时 path 为空串、error 为原因（已清理 ``.part``）。
    """
    name = str((package or {}).get("file") or (package or {}).get("name") or "")
    name = os.path.basename(name).replace("\\", "_").replace("/", "_")
    if not name:
        return "", "索引条目缺少 file 属性"
    base_url = str(index_url or "") or globals()["index_url"]()
    from urllib.parse import urljoin
    url = str((package or {}).get("url") or "").strip() or urljoin(base_url, name)
    try:
        expected_sha = str((package or {}).get("sha256") or "").lower()
        expected_size = int((package or {}).get("size") or 0)
    except (TypeError, ValueError):
        expected_sha, expected_size = "", 0

    net = opener if opener is not None else config_opener()
    if net is None:
        return "", "没有可用的网络 opener"

    try:
        os.makedirs(dest_dir, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        return "", "无法创建下载目录：%r" % (exc,)

    target = os.path.join(dest_dir, name)
    part = target + ".part"
    response = None
    written = 0
    digest = hashlib.sha256()
    try:
        import urllib.request
        from utils import patch_auth
        # 私有补丁仓库的资产需要只读 token（patch_auth 内部判断 URL 前缀）
        headers = {"User-Agent": _user_agent()}
        headers.update(patch_auth.auth_headers(url))
        request = urllib.request.Request(url, headers=headers)
        response = net.open(request, timeout=60.0)
        with open(part, "wb") as handle:
            while True:
                if stop_event is not None and stop_event.is_set():
                    _remove_quietly(part)
                    return "", "下载被中止"
                block = response.read(_CHUNK)
                if not block:
                    break
                handle.write(block)
                digest.update(block)
                written += len(block)
    except Exception as exc:  # noqa: BLE001 - 网络错误只返回原因
        _remove_quietly(part)
        return "", "下载 %s 失败：%r" % (name, exc)
    finally:
        try:
            if response is not None:
                response.close()
        except Exception:  # noqa: BLE001
            pass

    actual_sha = digest.hexdigest()
    if expected_size and written != expected_size:
        _remove_quietly(part)
        return "", "%s 的大小与索引不符（索引 %d，实际 %d）" % (name, expected_size, written)
    if expected_sha and actual_sha != expected_sha:
        _remove_quietly(part)
        return "", "%s 的 sha256 与索引不符" % name
    try:
        os.replace(part, target)
    except OSError as exc:
        _remove_quietly(part)
        return "", "下载落盘失败：%r" % (exc,)
    return target, ""


def visible_packages(packages: List[Dict[str, Any]], *, uid: str = "",
                     early_access: bool = False, channel: str = "release"
                     ) -> List[Dict[str, Any]]:
    """按灰度与频道过滤（规格 §7.2）：服务与设置页共用。

    * 灰度：:func:`utils.rollout.is_visible`（稳定分桶）；
    * 频道：``level="beta"`` 的包只对 beta 频道可见。
    """
    from utils import rollout
    use_uid = uid or rollout.machine_uid()
    result: List[Dict[str, Any]] = []
    for item in packages or []:
        if not rollout.is_visible(item, uid=use_uid, early_access=early_access):
            continue
        if str(item.get("level") or "").lower() == "beta" \
                and str(channel or "").lower() != "beta":
            continue
        result.append(item)
    return result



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


def _pick_from_index(packages: list, current_version: str) -> dict:
    """兼容旧调用：等价于 :func:`pick_package`（返回 ``{}`` 表示无更新）。"""
    picked = pick_package(packages, current_version)
    return picked or {}


class ServiceRuntime:
    """一次服务生命周期的运行体：检查 → 下载 → 写 ready.json → 等待。

    所有可注入点都是**为了让 QA 能完全离线**跑：``opener`` 换成假对象
    即可，``work_dir`` 换成临时目录，``stop_event`` 换成自己控制的 Event。
    """

    def __init__(self, *, stop_event: Optional[threading.Event] = None,
                 opener: Any = None, interval_hours: Optional[int] = None,
                 work_dir: str = "", logger: Optional[ServiceLog] = None,
                 current_version: str = "", index_url: str = "",
                 channel: str = "", proxy: Optional[str] = None,
                 apply_when_idle: bool = True, app_dir: str = "",
                 apply_runner: Any = None, is_running_fn: Any = None,
                 metered_fn: Any = None, allow_metered: Any = None):
        self.stop_event = stop_event or threading.Event()
        self.opener = opener
        self.interval_hours = (int(interval_hours) if interval_hours
                               else self._config_interval())
        self.work_dir = work_dir or program_data_dir()
        self.log = logger or ServiceLog(os.path.join(self.work_dir, LOG_FILE_NAME))
        self._version = str(current_version or "")
        self.index_url = str(index_url or "") or globals()["index_url"]()
        self._channel = str(channel or "")
        self._proxy = proxy
        #: 主程序未运行时就地安装（服务自动安装，2026-12-13 用户要求）
        self.apply_when_idle = bool(apply_when_idle)
        self.app_dir = str(app_dir or "")
        #: 测试注入：apply_runner(staging, plan, app_dir) -> dict|None
        self.apply_runner = apply_runner
        #: 测试注入：is_running_fn() -> (bool, str)
        self.is_running_fn = is_running_fn
        #: 测试注入：metered_fn() -> bool
        self.metered_fn = metered_fn
        #: 测试注入：allow_metered（None = 读配置）
        self.allow_metered = allow_metered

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

    @property
    def channel(self) -> str:
        """更新通道（``release`` / ``beta``）：决定是否接受索引里的测试包。"""
        if self._channel:
            return self._channel
        try:
            from utils.config import AppConfig
            return AppConfig().is_update_channel()
        except Exception:  # noqa: BLE001
            return "release"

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

    # ── 单次检查（规格 §5.3：以 index.xml 为准）────────────────────

    def tick(self) -> Dict[str, Any]:
        """做一次「读索引 → 选最高可用包 → 下载校验」，**绝不抛异常**。

        Returns:
            ``{"ok": bool, "available": bool, "version": str, "file": str,
            "path": str, "error": str}``。
        """
        result: Dict[str, Any] = {"ok": False, "available": False, "version": "",
                                  "file": "", "path": "", "error": ""}
        started = time.time()
        try:
            version = self.current_version
            if parse_version_loose(version) is None:
                # 版本号解析失败 → 跳过该轮，绝不让服务崩（规格 §5.2）
                result["error"] = "当前版本号无法解析：%r" % (version,)
                self.log.warn(result["error"] + "，本轮跳过")
                return result

            self.log.info("开始检查补丁索引（当前 %s）" % version)
            if not self._network_allowed():
                result["error"] = "当前为计费网络，已跳过（可在设置中允许）"
                return result
            packages = self._fetch_index()
            if packages is None:
                result["error"] = "补丁索引不可用（本轮跳过，ready.json 不变）"
                return result

            # 灰度 + 频道过滤（与服务/设置页共用同一判定，规格 §7.2）
            early = self._early_access()
            visible = visible_packages(packages, early_access=early,
                                       channel=self.channel)
            if len(visible) != len(packages):
                self.log.info("灰度过滤：%d 个包中 %d 个对本机可见（early_access=%s）"
                              % (len(packages), len(visible), early))

            picked = pick_package(visible, version)
            if not picked:
                result["ok"] = True
                self.log.info("索引中已无更高版本（%d 个包，当前 %s，%.1f 秒）"
                              % (len(packages), version, time.time() - started))
                return result

            name = str(picked.get("file") or "")
            result["version"] = str(picked.get("version") or "")
            result["file"] = name
            self.log.info("索引命中新补丁 %s（版本 %s / 构建 %s / 类型 %s）"
                          % (name or "?", result["version"] or "?",
                             picked.get("build") or "?", picked.get("type") or "?"))

            path = self._download(picked)
            if not path:
                result["error"] = "下载或校验失败：%s" % (name or "?")
                return result

            result.update({"ok": True, "available": True, "path": path})

            # 主程序没在跑 → 直接装完（服务自动安装）；在跑 → 只写 ready.json
            applied = self._maybe_apply(picked, path)
            result["applied"] = bool(applied)
            if applied and not applied.get("deferred"):
                self.log.info("主程序未运行，已就地安装 %s（applied.json 已写）"
                              % (os.path.basename(path),))
                return result

            self._write_ready(picked, path)
            self.log.info("已下载 %s → %s，ready.json 已更新"
                          % (os.path.basename(path), self.ready_path()))
            return result
        except Exception as exc:  # noqa: BLE001 - 一次失败绝不退出服务
            result["error"] = "检查/下载异常：%r" % (exc,)
            self.log.error(result["error"])
            return result

    # ── 计费网络（规格 §7.8）────────────────────────────────

    def _metered_now(self) -> bool:
        """当前网络是否计费（注入优先）；失败按非计费。"""
        if self.metered_fn is not None:
            try:
                return bool(self.metered_fn())
            except Exception:  # noqa: BLE001
                return False
        return is_metered_connection()

    def _metered_allowed(self) -> bool:
        """用户是否允许在计费网络上下载（``update_on_metered``）。"""
        if self.allow_metered is not None:
            return bool(self.allow_metered)
        try:
            from utils.config import AppConfig
            return bool(AppConfig().get_update_on_metered())
        except Exception:  # noqa: BLE001
            return False

    def _network_allowed(self) -> bool:
        """计费网络门：计费且未允许 → 记日志并跳过本轮（不下载、不改 ready）。"""
        metered = self._metered_now()
        if not metered:
            return True
        if self._metered_allowed():
            self.log.info("当前为计费网络，但已允许下载（update_on_metered=True）")
            return True
        self.log.info("当前为计费网络，已跳过（可在设置中允许）")
        return False

    # ── 主程序未运行时自动安装（服务职责）────────────────────

    def _is_running(self) -> Tuple[bool, str]:
        """主程序是否在运行（注入优先）。"""
        if self.is_running_fn is not None:
            try:
                running, why = self.is_running_fn()
                return (bool(running), str(why or ""))
            except Exception as exc:  # noqa: BLE001 - 探测失败按运行中
                return (True, "探测异常：%r" % (exc,))
        return is_main_app_running()

    def _maybe_apply(self, package: Dict[str, Any],
                     path: str) -> Optional[Dict[str, Any]]:
        """主程序没在跑就装上；在跑就返回 ``None``（调用方写 ready.json）。"""
        if not self.apply_when_idle:
            return None
        running, why = self._is_running()
        if running:
            self.log.info("主程序在运行（%s）→ 只写 ready.json，退出后由更新器应用"
                          % (why or "运行中",))
            return None
        return self._apply_package(package, path)

    def _apply_package(self, package: Dict[str, Any],
                       path: str) -> Optional[Dict[str, Any]]:
        """解包 → 逐文件复核 → 交给独立更新器替换（服务自己锁着 view.exe）。

        关键点（踩过就知道）：服务本身就是 ``view.exe --update-service``，
        **它锁着自己的 exe 与已加载的 ``_internal`` 文件**，所以绝不能在
        本进程里替换。做法是拉一份更新器副本（`make_updater_copy`），让它在
        本进程退出后替换，并把服务重新拉起来。

        Returns:
            成功（或已委派给更新器）返回结果字典；任何失败返回 ``None``，
            **此时 staging 保留、ready.json 照写**，主程序仍可自己装。
        """
        from utils import lkp_package, updater
        version = str(package.get("version") or "")
        safe_version = "".join(c for c in version if c.isalnum() or c in ".-_")
        staging = os.path.join(self.work_dir, "staging", safe_version or "update")
        try:
            info = lkp_package.read_lkp(path)
            lkp_package.validate_lkp(info)
            lkp_package.stage_lkp(info, dest=staging)
        except Exception as exc:  # noqa: BLE001 - 解包/校验失败：不装
            self.log.error("解包或校验失败，保留 ready.json 交给主程序：%r" % (exc,))
            return None

        try:
            plan = updater.load_plan(staging) or updater.plan_from_staging(staging)
            if not updater.stage_ready(staging, plan):
                self.log.error("staging 校验未通过（缺文件或 sha256 不符），不安装")
                return None
        except Exception as exc:  # noqa: BLE001
            self.log.error("读取更新计划失败：%r" % (exc,))
            return None

        app_dir = self.app_dir or os.path.dirname(str(sys.executable or ""))
        # 替换前**预检可写性**：任一个目标被占用就直接放弃，绝不留半套
        writable, blocked = targets_writable(app_dir, plan)
        if not writable:
            self.log.error("目标文件被占用（%s），本轮不替换，保留 ready.json"
                           % (blocked or "?",))
            return None
        runner = self.apply_runner or self._spawn_apply_helper
        try:
            applied = runner(staging, plan, app_dir)
        except Exception as exc:  # noqa: BLE001
            self.log.error("应用更新异常：%r" % (exc,))
            return None
        if not applied:
            return None
        if applied.get("deferred"):
            # 更新器副本已拉起：让它等本进程退出，服务随即正常 STOPPED
            self.log.info("已拉起独立更新器（等本服务退出后替换文件并重启服务）")
            self.stop_event.set()
            return applied
        if applied.get("failed"):
            self.log.error("替换失败 %d 个文件，保留 ready.json 交给主程序：%s"
                           % (len(applied["failed"]),
                              "、".join(applied["failed"][:3])))
            return None
        record_applied(staging, app_dir, applied)
        return applied

    def _spawn_apply_helper(self, staging: str, plan: Any,
                            app_dir: str) -> Optional[Dict[str, Any]]:
        """拉起更新器副本（生产路径）：等本服务退出 → 替换 → 重启服务。"""
        try:
            import subprocess
            from utils import updater
            copy = updater.make_updater_copy(sys.executable, app_dir)
            if not copy:
                self.log.error("创建更新器副本失败（同目录与临时目录都不可写）")
                return None
            command = [str(copy), "--apply-update", str(staging),
                       updater.APPLY_UPDATE_WAIT_FLAG, str(os.getpid()),
                       APPLY_RESTART_SERVICE_FLAG]
            kwargs: Dict[str, Any] = {
                "close_fds": True,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 8)
                                          | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            subprocess.Popen(command, **kwargs)
            return {"deferred": True, "updated": [], "removed": [], "failed": [],
                    "helper": os.path.basename(str(copy))}
        except Exception as exc:  # noqa: BLE001
            self.log.error("拉起更新器副本失败：%r" % (exc,))
            return None

    def _fetch_index(self) -> Optional[List[Dict[str, Any]]]:
        """取并严格解析 ``index.xml``（委托给模块级 :func:`fetch_index_packages`）。

        Returns:
            包列表（可能为空）；**失败返回 ``None``**——已记日志，调用方跳过
            本轮且**不改** ``ready.json``（规格 §5.3）。
        """
        packages, error = fetch_index_packages(
            opener=self._download_opener(), index_url=self.index_url)
        if error:
            self.log.error("%s（本轮跳过，ready.json 保持不变）" % error)
            return None
        self.log.info("补丁索引解析成功（%d 个包）" % len(packages))
        return packages

    def _early_access(self) -> bool:
        """用户是否勾了「当更新发布时立即获取」（规格 §7.3）。"""
        try:
            from utils.config import AppConfig
            return bool(AppConfig().get_early_access())
        except Exception:  # noqa: BLE001
            return False

    def _download(self, package: Dict[str, Any]) -> str:
        """下载索引条目对应的补丁（委托给模块级 :func:`download_package`）。

        Returns:
            本地绝对路径；sha256/size 不符或网络失败 → 空串（原因已记日志，
            规格 §5.3「不符即弃用并记日志」）。
        """
        path, error = download_package(
            package, self.downloads_dir(),
            opener=self._download_opener(), index_url=self.index_url,
            stop_event=self.stop_event)
        if error:
            self.log.warn("%s，弃用" % error)
        return path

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

    def _write_ready(self, package: Dict[str, Any], path: str) -> bool:
        """写 ``ready.json``：``file``/``version``/``build``/``type``/``sha256``
        /``checked_at``（下载完成时间）+ ``path``/``size``（规格 §5.3）。"""
        data = {
            "file": str(package.get("file") or ""),
            "version": str(package.get("version") or ""),
            "build": str(package.get("build") or ""),
            "type": str(package.get("type") or ""),
            "sha256": str(package.get("sha256") or "").lower(),
            "size": int(package.get("size") or 0),
            "path": str(path or ""),
            "checked_at": _now_iso(),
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
            _remove_quietly(tmp)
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
