#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lake View 差异化更新（delta update）+ 独立更新器（standalone updater）。

用途
----
本模块只负责更新流水线的后三段：**下载 → 差分 → 替换**。

它**不检查**「有没有新版本」（那是 :mod:`utils.auto_update` 的职责）。
两者通过 manifest 这一数据结构解耦：本模块**不 import、不依赖**
``utils.auto_update``，可以单独测试、单独复用。

也不碰 Qt：进度通过 ``progress`` 回调交给调用方（UI 层）去画。

manifest 格式
-------------
服务端（Release 资产）提供两个东西：

1. ``manifest.json`` —— 描述目标版本的完整文件清单::

       {
         "version": "1.7.0",
         "channel": "release",
         "build": "20261212",
         "files": {
           "view.exe":               {"sha256": "…", "size": 5102009},
           "_internal/PyQt6/QtCore.pyd": {"sha256": "…", "size": 123456}
         }
       }

   ``files`` 的 **key 就是 Release 资产的相对路径**（用 ``/`` 分隔），
   每个被更新的文件本身作为一个独立 Release 资产发布。

2. 每个被更新的文件本身（作为独立资产下载）。

本地安装目录根部另存一份 ``install_manifest.json``，记录**当前安装**的每个
文件的 sha256（结构与上面一致，只是没有远端含义）。客户端据此算差异。

差分算法（文件级 sha256）
-------------------------
:func:`build_plan` 做的是**文件级**差分，不是二进制块级（bsdiff）差分：

* 远端有、本地清单没有            → ``missing``   → 需要下载
* 远端有、本地清单有但 sha256 不同 → ``modified`` → 需要下载
* 远端有、本地 sha256 相同        → ``unchanged`` → 不动
* 本地有、远端清单里没有          → ``local-only`` → **列入 remove 并删除**

最后一条很关键：如果不删，旧版本残留文件会在安装目录里永远堆积
（``_internal`` 越滚越大）。删除动作由 :func:`apply_update` 执行。

只做文件级差分是刻意的：PyInstaller 产物里绝大多数是 ``.pyd`` / ``.dll`` /
资源文件，按文件整体替换即可复用 PyInstaller 的加载逻辑；块级差分需要
为每个文件维护额外的 delta 补丁，成本高、收益低。

断点续传行为
------------
:func:`download_files` 把每个文件先下载到 ``<目标名>.part``：

* 已存在 ``.part`` 且 ``0 < 大小 < 期望大小`` → 发送 ``Range: bytes=<已有>-``
  请求头尝试续传；
* 服务端回 ``206 Partial Content`` → 追加写入 ``.part``；
* 服务端**忽略** Range 回 ``200``（或 ``416``） → **丢弃已有部分，从头重下**
  （绝不能把两段数据拼在一起，那会得到一个 sha256 永远对不上的坏文件）；
* 下载完成立刻计算 sha256 校验；**不匹配就删掉 ``.part`` 并记为失败**；
* 校验通过才 ``os.replace`` 成正式文件名（避免半截文件顶替正式文件）。

``.part`` 只在**下载被打断**（异常 / 取消）时保留，供下次续传；
校验失败说明内容本身有问题，直接丢弃。

代理支持范围
------------
* **支持** HTTP / HTTPS 代理：``urllib.request.ProxyHandler({"http": …, "https": …})``。
* **不支持 SOCKS5**：``urllib`` 的 ``ProxyHandler`` 只实现了 HTTP 代理协议，
  没有 SOCKS 握手实现，填了 socks5 地址也只会得到一个语义不明的错误。
  因此显式识别并直接报「**暂不支持 SOCKS5 代理**」（与
  ``utils/auto_update.py`` 的文案风格保持一致），避免用户拿到一堆
  天书般的 socket 错误。
* 不指定代理时使用环境变量里的代理设置（``urllib.request.ProxyHandler()``
  的默认行为）。

「失败一律不抛异常」约定
----------------------
本模块对外的**每一个**函数都不向调用方抛异常，失败以返回值表达：

* :func:`download_files` → 返回**成功**列表，失败项进 ``errors`` 列表；
* :func:`apply_update` → 返回 ``{"updated": [...], "removed": [...], "failed": [...]}``；
* :func:`load_manifest` → 文件损坏 / 不存在都返回 ``{}``；
* :func:`spawn_self_updater` → 返回 ``True`` / ``False``。

原因：这些函数跑在**用户的安装机上**，一个没写权限的目录、一个被杀毒软件
锁住的文件、一份下坏了的 manifest，都不应该让整个应用崩掉。更新是「锦上
添花」的功能，出错时**降级成「保持现状」并提示一句**才是正确姿态。
（唯一例外是编程错误 —— 那种会在本文件自带的 QA 套件里被测出来。）

为什么是「主进程退出 + 独立更新器进程」，而不是「不重启热替换」
----------------------------------------------------------------
1. **Windows 文件锁**：运行中的 ``view.exe``（以及已加载的 ``.pyd``/``.dll``）
   被系统独占锁定，**不能覆盖、也不能删除**。只要老进程还在，任何"就地
   替换"都不可能完成。
2. **Python 模块无法安全热重载**：``import`` 过的模块缓存在
   ``sys.modules`` 里，新代码不会自动生效；强行 ``del sys.modules[...]``
   再 reimport 会留下**两套并存的类对象**（isinstance 判断、信号/槽连接、
   单例状态全部错乱），而且 Qt 的 ``QObject`` 在运行期重建极易崩溃。
   Python 生态没有像 JVM 那样的可靠热替换方案。
3. 因此本项目的「热更新」落地形态是：
   **后台静默下载 → 应用内提示 → 用户点一下 → 主进程退出 → 独立更新器
   进程替换文件 → 启动新版本**。用户体验上只是「重启一次」，但替换动作
   100% 可靠。

Windows 上还有一个额外死结：**更新器进程本身如果就是 ``view.exe``，
它锁住的就是自己要替换的那个文件**。解法是让更新器跑在 ``view.exe`` 的
一份**同目录副本**上（副本与原 exe 同目录，PyInstaller 的 ``_internal``
查找仍然有效），副本不锁原 exe，原 exe 就能被删除/覆盖。
:func:`spawn_self_updater` 的 ``copy_self=True``（默认）就是这个行为；
同目录不可写时回退为直接用原 exe（此时 exe 本身的替换会进 ``failed``，
其余文件照常更新）。

接线说明见模块末尾「__apply-update__ 模式最小流程」。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "APPLY_UPDATE_FLAG",
    "APPLY_UPDATE_WAIT_FLAG",
    "INSTALL_MANIFEST_NAME",
    "PLAN_FILE_NAME",
    "ProxyNotSupportedError",
    "FilePlan",
    "UpdatePlan",
    "sha256_file",
    "manifest_files",
    "build_plan",
    "load_manifest",
    "save_manifest",
    "read_local_manifest",
    "scan_local_manifest",
    "download_files",
    "stage_ready",
    "apply_update",
    "spawn_self_updater",
    "is_apply_update_mode",
    "parse_apply_update_args",
    "plan_to_dict",
    "plan_from_dict",
    "save_plan",
    "load_plan",
    "plan_from_staging",
    "wait_for_process_exit",
    "run_apply_update",
    "default_app_dir",
    "plan_summary",
    "cleanup_stale_updater_copies",
]

# ── 常量 ────────────────────────────────────────────────────────────────

#: 内部命令行参数：让本 exe 以「独立更新器」身份启动
APPLY_UPDATE_FLAG = "--apply-update"
#: 内部命令行参数：更新器启动后等待这个 pid 的旧进程退出（解文件锁）
APPLY_UPDATE_WAIT_FLAG = "--apply-update-wait-pid"
#: 安装目录根部的本地清单文件名
INSTALL_MANIFEST_NAME = "install_manifest.json"
#: staging 目录里保存差分计划的文件名
PLAN_FILE_NAME = "_update_plan.json"

#: 更新器副本名前缀（同目录副本，见模块 docstring）
UPDATER_COPY_PREFIX = "LakeViewUpdater_"
#: 更新器副本文件后缀
UPDATER_COPY_SUFFIX = ".exe"

# Windows 进程创建标志（不在 Windows 上也有值，只是不会被用到）
CREATE_NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
DETACHED_PROCESS = int(getattr(subprocess, "DETACHED_PROCESS", 0x00000008))

#: 默认分块大小（1 MiB）——大文件**不**一次性读进内存
DEFAULT_CHUNK = 1 << 20

#: ``subprocess.Popen`` 的模块级别名：便于测试打桩替身
Popen = subprocess.Popen


class ProxyNotSupportedError(ValueError):
    """代理类型不受支持（例如 SOCKS5）。"""


# ── 数据结构 ────────────────────────────────────────────────────────────


@dataclass
class FilePlan:
    """单个文件的差分结论。

    Attributes:
        path: 相对安装目录的路径，**统一用 ``/`` 分隔**。
        remote_sha256: 远端文件的 sha256（小写十六进制）。
        size: 远端文件字节数。
        reason: ``"missing"`` | ``"modified"`` | ``"local-only"``。
    """

    path: str
    remote_sha256: str = ""
    size: int = 0
    reason: str = "missing"


@dataclass
class UpdatePlan:
    """一次更新的完整差分计划。

    Attributes:
        version: 目标版本号（来自远端 manifest）。
        channel: 更新通道（``release`` / ``beta``）。
        download: 需要下载并替换的文件。
        remove: 需要从安装目录删除的文件（远端已不存在）。
        unchanged: 无需处理的文件数。
        total_download_size: 需要下载的总字节数。
    """

    version: str = ""
    channel: str = ""
    download: List[FilePlan] = field(default_factory=list)
    remove: List[FilePlan] = field(default_factory=list)
    unchanged: int = 0
    total_download_size: int = 0


# ── 哈希 ────────────────────────────────────────────────────────────────


def sha256_file(path: str, chunk: int = DEFAULT_CHUNK) -> str:
    """分块计算文件的 sha256。

    **大文件不会一次性读进内存**——每次只读 ``chunk`` 字节（默认 1 MiB）。

    Args:
        path: 文件路径。
        chunk: 读块大小；<=0 时按默认 1 MiB 处理。

    Returns:
        小写十六进制 sha256；文件不存在 / 读失败时返回 ``""``（不抛异常）。
    """
    try:
        size = int(chunk)
    except (TypeError, ValueError):
        size = DEFAULT_CHUNK
    if size <= 0:
        size = DEFAULT_CHUNK
    digest = hashlib.sha256()
    try:
        with open(str(path), "rb") as handle:
            while True:
                block = handle.read(size)
                if not block:
                    break
                digest.update(block)
    except Exception:
        return ""
    return digest.hexdigest()


def _norm_rel(path: Any) -> str:
    """把路径规范化成「相对安装目录 + ``/`` 分隔」的形式。"""
    text = str(path or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.strip("/")


# ── manifest 读写 ───────────────────────────────────────────────────────


def load_manifest(path: str) -> Dict[str, Any]:
    """读取 manifest（JSON）。

    **容错**：文件不存在 / 内容损坏 / 不是对象 / 读失败，一律返回 ``{}``，
    绝不抛异常——坏掉的清单只能让更新退化成「全量」，不能让应用崩溃。
    """
    try:
        with open(str(path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def save_manifest(path: str, data: Dict[str, Any]) -> bool:
    """原子写入 manifest（JSON）。

    先写 ``<path>.tmp`` 再 ``os.replace``，避免写到一半断电留下半个文件。

    Returns:
        True 成功；False 失败（不抛异常）。
    """
    target = str(path)
    tmp = target + ".tmp"
    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data if isinstance(data, dict) else {}, handle,
                      ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
        os.replace(tmp, target)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def manifest_files(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """从 manifest 里取出「文件表」。

    兼容两种形状：
      * ``{"version": …, "files": {path: {…}}}``（远端 manifest）
      * ``{path: {"sha256": …, "size": …}}``（扁平的文件表）
    """
    if not isinstance(manifest, dict):
        return {}
    files = manifest.get("files")
    if isinstance(files, dict):
        return files
    result: Dict[str, Any] = {}
    for key, value in manifest.items():
        if isinstance(value, dict) and ("sha256" in value or "size" in value):
            result[key] = value
    return result


def read_local_manifest(app_dir: str) -> Dict[str, Any]:
    """读取 ``{app_dir}/install_manifest.json``。

    不存在 / 损坏都返回 ``{}``。
    """
    try:
        path = os.path.join(str(app_dir), INSTALL_MANIFEST_NAME)
    except Exception:
        return {}
    if not os.path.isfile(path):
        return {}
    return load_manifest(path)


def scan_local_manifest(app_dir: str,
                        relative_paths: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """对给定文件列表计算**实际** sha256，生成一份本地清单。

    用途：首次安装（没有清单）后生成一份；或校验本地文件有没有被篡改。

    Args:
        app_dir: 安装目录。
        relative_paths: 相对路径列表（``/`` 或 ``\\`` 分隔都行）。

    Returns:
        ``{rel_path: {"sha256": …, "size": …}}``；**不存在**的文件被跳过。
    """
    result: Dict[str, Dict[str, Any]] = {}
    base = str(app_dir)
    for raw in (relative_paths or []):
        rel = _norm_rel(raw)
        if not rel:
            continue
        full = os.path.join(base, *rel.split("/"))
        try:
            if not os.path.isfile(full):
                continue
            digest = sha256_file(full)
            if not digest:
                continue
            result[rel] = {"sha256": digest, "size": os.path.getsize(full)}
        except Exception:
            continue
    return result


# ── 差分 ────────────────────────────────────────────────────────────────


def build_plan(local_manifest: Dict[str, Any],
               remote_manifest: Dict[str, Any]) -> UpdatePlan:
    """比对本地清单与远端清单，算出差分计划。

    归类规则见模块 docstring。**本地多出的文件（远端没有）会进入
    ``remove``**，否则旧版本残留文件会一直堆积。

    Args:
        local_manifest: 本地清单（``read_local_manifest`` 的结果）。
        remote_manifest: 远端 manifest（``manifest.json`` 的内容）。

    Returns:
        :class:`UpdatePlan`。
    """
    local_files = manifest_files(local_manifest or {})
    remote_files = manifest_files(remote_manifest or {})

    download: List[FilePlan] = []
    remove: List[FilePlan] = []
    unchanged = 0

    for path in sorted(remote_files):
        info = remote_files[path] if isinstance(remote_files[path], dict) else {}
        remote_sha = str(info.get("sha256", "") or "").strip().lower()
        try:
            size = int(info.get("size", 0) or 0)
        except (TypeError, ValueError):
            size = 0
        local = local_files.get(path)
        local_sha = ""
        if isinstance(local, dict):
            local_sha = str(local.get("sha256", "") or "").strip().lower()
        if local is None:
            download.append(FilePlan(path, remote_sha, size, "missing"))
        elif not remote_sha:
            # 远端没给 sha256 —— 无法判断是否相同，按「需要重新下载」处理
            download.append(FilePlan(path, remote_sha, size, "missing"))
        elif local_sha != remote_sha:
            download.append(FilePlan(path, remote_sha, size, "modified"))
        else:
            unchanged += 1

    for path in sorted(local_files):
        if path in remote_files:
            continue
        info = local_files[path] if isinstance(local_files[path], dict) else {}
        try:
            size = int(info.get("size", 0) or 0)
        except (TypeError, ValueError):
            size = 0
        remove.append(FilePlan(path, str(info.get("sha256", "") or "").lower(),
                               size, "local-only"))

    plan = UpdatePlan(
        version=str((remote_manifest or {}).get("version", "") or ""),
        channel=str((remote_manifest or {}).get("channel", "") or ""),
        download=download,
        remove=remove,
        unchanged=unchanged,
    )
    plan.total_download_size = sum(item.size for item in download)
    return plan


def plan_summary(plan: UpdatePlan) -> str:
    """一行话的计划摘要（给日志 / UI 用）。"""
    try:
        return ("版本 %s（%s）：需下载 %d 个文件 / %.1f MB，需删除 %d 个，"
                "无需处理 %d 个" % (
                    plan.version or "?", plan.channel or "?",
                    len(plan.download), plan.total_download_size / 1048576.0,
                    len(plan.remove), plan.unchanged))
    except Exception:
        return "更新计划摘要不可用"


# ── 计划序列化（交给独立更新器进程用） ──────────────────────────────────


def plan_to_dict(plan: UpdatePlan) -> Dict[str, Any]:
    """把 :class:`UpdatePlan` 转成可 JSON 化的 dict。"""
    def dump(items: Sequence[FilePlan]) -> List[Dict[str, Any]]:
        return [{"path": item.path, "sha256": item.remote_sha256,
                 "size": int(item.size), "reason": item.reason}
                for item in items]

    return {
        "version": plan.version,
        "channel": plan.channel,
        "download": dump(plan.download),
        "remove": dump(plan.remove),
        "unchanged": int(plan.unchanged),
        "total_download_size": int(plan.total_download_size),
    }


def plan_from_dict(data: Dict[str, Any]) -> UpdatePlan:
    """把 dict 还原成 :class:`UpdatePlan`（损坏时返回空计划，不抛异常）。"""
    if not isinstance(data, dict):
        return UpdatePlan()

    def load(items: Any) -> List[FilePlan]:
        result: List[FilePlan] = []
        if not isinstance(items, list):
            return result
        for item in items:
            if not isinstance(item, dict):
                continue
            path = _norm_rel(item.get("path", ""))
            if not path:
                continue
            try:
                size = int(item.get("size", 0) or 0)
            except (TypeError, ValueError):
                size = 0
            result.append(FilePlan(path,
                                   str(item.get("sha256", "") or "").lower(),
                                   size,
                                   str(item.get("reason", "") or "")))
        return result

    plan = UpdatePlan(
        version=str(data.get("version", "") or ""),
        channel=str(data.get("channel", "") or ""),
        download=load(data.get("download")),
        remove=load(data.get("remove")),
    )
    try:
        plan.unchanged = int(data.get("unchanged", 0) or 0)
    except (TypeError, ValueError):
        plan.unchanged = 0
    plan.total_download_size = sum(item.size for item in plan.download)
    return plan


def save_plan(staging_dir: str, plan: UpdatePlan) -> bool:
    """把差分计划写进 staging 目录，供独立更新器进程读取。"""
    try:
        target = os.path.join(str(staging_dir), PLAN_FILE_NAME)
        return save_manifest(target, plan_to_dict(plan))
    except Exception:
        return False


def load_plan(staging_dir: str) -> Optional[UpdatePlan]:
    """从 staging 目录读取差分计划；没有则返回 ``None``。"""
    try:
        target = os.path.join(str(staging_dir), PLAN_FILE_NAME)
    except Exception:
        return None
    if not os.path.isfile(target):
        return None
    data = load_manifest(target)
    if not data:
        return None
    return plan_from_dict(data)


def plan_from_staging(staging_dir: str) -> UpdatePlan:
    """没有计划文件时，退化为「把 staging 里所有文件都覆盖过去」。"""
    download: List[FilePlan] = []
    total = 0
    try:
        for root, _dirs, files in os.walk(str(staging_dir)):
            for name in files:
                full = os.path.join(root, name)
                rel = _norm_rel(os.path.relpath(full, str(staging_dir)))
                if not rel or rel == PLAN_FILE_NAME:
                    continue
                digest = sha256_file(full)
                if not digest:
                    continue
                try:
                    size = os.path.getsize(full)
                except OSError:
                    size = 0
                download.append(FilePlan(rel, digest, size, "missing"))
                total += size
    except Exception:
        pass
    return UpdatePlan(version="", channel="", download=download, remove=[],
                      unchanged=0, total_download_size=total)


# ── 下载 ────────────────────────────────────────────────────────────────


def _build_proxy_handler(proxy: str) -> urllib.request.ProxyHandler:
    """按代理地址构造 :class:`urllib.request.ProxyHandler`。

    空字符串 → 用环境变量里的代理（``ProxyHandler()`` 默认行为）。
    socks5 → 抛 :class:`ProxyNotSupportedError`（urllib 不支持 SOCKS 握手）。
    """
    text = str(proxy or "").strip()
    if not text:
        return urllib.request.ProxyHandler()
    scheme = text.split("://", 1)[0].lower() if "://" in text else "http"
    if scheme.startswith("socks"):
        raise ProxyNotSupportedError("暂不支持 SOCKS5 代理")
    if "://" not in text:
        text = "http://" + text
    return urllib.request.ProxyHandler({"http": text, "https": text})


def _invoke_opener_factory(opener: Any,
                            handler: urllib.request.ProxyHandler) -> Any:
    """把 ``urllib.request.ProxyHandler`` 交给用户给的 opener 工厂。

    支持两种形状（测试替身可以任选）：

    * **工厂** ``f(handler) -> opener`` —— 能拿到 handler，便于断言代理生效；
    * **已构建的 opener**（有 ``.open`` 方法但不可调用，例如
      ``urllib.request.build_opener()``）—— 直接用。
    """
    if not callable(opener):
        # 已经构建好的 opener（例如 build_opener 的返回值）——直接使用
        return opener

    try:
        signature = inspect.signature(opener)
    except (TypeError, ValueError):
        signature = None

    if signature is not None:
        params = [p for p in signature.parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        has_varargs = any(p.kind == p.VAR_POSITIONAL
                          for p in signature.parameters.values())
        if not has_varargs and not params:
            return opener()

    try:
        return opener(handler)
    except TypeError:
        return opener()


def _resolve_opener(opener: Any,
                    proxy: str) -> Tuple[Any, urllib.request.ProxyHandler]:
    """返回 ``(opener, proxy_handler)``。"""
    handler = _build_proxy_handler(proxy)
    if opener is None:
        return urllib.request.build_opener(handler), handler
    return _invoke_opener_factory(opener, handler), handler


def _asset_url(base_url: str, rel_path: str) -> str:
    """拼出资产 URL：``base_url`` + 相对路径（``/`` 保留，其余百分号编码）。"""
    base = str(base_url or "").rstrip("/")
    rel = urllib.parse.quote(_norm_rel(rel_path), safe="/")
    if not base:
        return rel
    return base + "/" + rel


def _safe_makedirs(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except Exception:
        return False


def _file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _download_chunked(opener, urls, target: str, size: int, *,
                      workers: int = 4, timeout: float = 30.0,
                      cancel=None, progress=None) -> bool:
    """Range 分块并行下载到 ``target``（**已有 .part 时不走这里**）。

    为什么不直接用多线程续传：多线程 + 断点续传的状态机太容易出错（每块都要
    单独记偏移）。这里的边界很清楚：

      * **没有 .part**（首次下载大文件）→ 分 ``workers`` 块并行拉；
      * **有 .part**（上次中断）→ 交给原有串行续传，保证不拼坏数据；
      * 任一块失败 → 返回 False，调用方回退串行，绝不产出半个文件。

    Returns:
        bool: True 表示已完整写入并通过大小校验。
    """
    from concurrent.futures import ThreadPoolExecutor

    if size <= 0 or not urls:
        return False
    # 块大小至少 1 MB，避免为小文件开一堆连接
    workers = max(1, min(int(workers), max(1, size // (1024 * 1024))))
    if workers <= 1:
        return False
    step = (size + workers - 1) // workers
    ranges = []
    start = 0
    while start < size:
        end = min(size - 1, start + step - 1)
        ranges.append((start, end))
        start = end + 1

    def _fetch(span):
        begin, end = span
        if cancel is not None:
            try:
                if cancel():
                    raise RuntimeError("cancelled")
            except Exception:  # noqa: BLE001
                pass
        last = None
        for candidate in urls:
            try:
                request = urllib.request.Request(
                    candidate, headers={"Range": "bytes=%d-%d" % (begin, end)})
                response = opener.open(request, timeout=timeout)
                try:
                    status = getattr(response, "status", None) or getattr(response, "code", 0)
                    data = response.read()
                finally:
                    try:
                        response.close()
                    except Exception:  # noqa: BLE001
                        pass
                if status != 206 or len(data) != (end - begin + 1):
                    raise IOError("分块响应异常（status=%s len=%d）" % (status, len(data)))
                return data
            except Exception as exc:  # noqa: BLE001
                last = exc
        raise IOError("分块下载失败: %r" % (last,))

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_fetch, span) for span in ranges]
            blobs = []
            got = 0
            for future, span in zip(futures, ranges):
                blob = future.result()
                blobs.append(blob)
                got += len(blob)
                if progress is not None:
                    try:
                        progress(got, size, os.path.basename(target))
                    except Exception:  # noqa: BLE001
                        pass
        payload = b"".join(blobs)
        if len(payload) != size:
            return False
        part = target + ".part"
        with open(part, "wb") as fh:
            fh.write(payload)
        os.replace(part, target)
        return True
    except Exception as exc:  # noqa: BLE001 - 任一块失败即回退串行
        print("分块下载回退串行（%s）: %r" % (os.path.basename(target), exc))
        return False


def download_files(plan: Any,
                   base_url: str,
                   dest_dir: str,
                   *,
                   opener: Any = None,
                   proxy: str = "",
                   timeout: float = 30.0,
                   progress: Optional[Callable[[int, int, str], Any]] = None,
                   cancel: Optional[Callable[[], bool]] = None,
                   errors: Optional[List[str]] = None) -> List[str]:
    """按差分计划逐个下载文件到 ``dest_dir``（含断点续传 + sha256 校验）。

    行为：
        * 下载到 ``dest_dir/<相对路径>``（自动建子目录），先落在
          ``<目标>.part`` 上，校验通过才改名成正式文件；
        * **下载完立刻校验 sha256**，不匹配则删掉该文件并记为失败；
        * **断点续传**：已存在且大小匹配的 ``.part`` 用 ``Range`` 头续传
          （服务端不支持时自动从头重下）；
        * **任何单个文件失败都不中断整体**，返回成功列表；
        * ``cancel()`` 返回 True 时中止（已完成的文件保留）。

    Args:
        plan: :class:`UpdatePlan`（或 ``FilePlan`` 列表）。
        base_url: 资产根地址，例如
            ``https://github.com/<owner>/<repo>/releases/download/v1.7.0``。
        dest_dir: 下载目标根目录。
        opener: 自定义 opener。**工厂**形状 ``f(proxy_handler) -> opener``
            （测试用假 opener 即可在此断言代理生效）；也接受已经带
            ``.open`` 方法的 opener 对象。None 时用 urllib 默认。
        proxy: HTTP/HTTPS 代理地址；``socks5://`` 会被拒绝。
        timeout: 单次请求超时（秒）。
        progress: ``progress(done_bytes, total_bytes, current_path)`` 回调。
        cancel: ``cancel() -> bool``，返回 True 中止。
        errors: 可选的列表，调用方传入后，失败项会被 append 进去。

    Returns:
        成功下载的相对路径列表。
    """
    files: List[FilePlan] = []
    if isinstance(plan, UpdatePlan):
        files = list(plan.download or [])
    elif isinstance(plan, (list, tuple)):
        files = list(plan)
    elif plan is not None:
        files = list(getattr(plan, "download", []) or [])

    total_bytes = 0
    for item in files:
        try:
            total_bytes += int(getattr(item, "size", 0) or 0)
        except (TypeError, ValueError):
            pass

    try:
        # SOCKS4/5：PySocks 的 handler（HTTP/HTTPS 走原 _resolve_opener）
        try:
            from utils.config import AppConfig as _Cfg
            _cfg = _Cfg()
            _kind = _cfg.get_update_proxy_type()
            if opener is None and _kind in ("socks4", "socks5") and _cfg.get_update_proxy().strip():
                from utils.proxy import build_opener as _build_proxy_opener
                opener_obj, _handler = _build_proxy_opener(
                    _cfg.get_update_proxy(), _kind,
                    _cfg.get_update_proxy_user(), _cfg.get_update_proxy_password()), None
            else:
                opener_obj, _handler = _resolve_opener(opener, proxy)
        except Exception:
            opener_obj, _handler = _resolve_opener(opener, proxy)
    except ProxyNotSupportedError as exc:
        print("下载失败: %s" % (exc,))
        return []
    except Exception as exc:  # noqa: BLE001 - 代理配置错误不应让调用方崩溃
        print("下载失败: 代理配置错误 %r" % (exc,))
        return []

    if opener_obj is None or not hasattr(opener_obj, "open"):
        print("下载失败: opener 不可用")
        return []

    done_bytes = 0
    succeeded: List[str] = []
    last_path = ""

    def notify(path: str) -> None:
        if progress is None:
            return
        try:
            progress(done_bytes, total_bytes, path)
        except Exception:
            pass

    def should_cancel() -> bool:
        if cancel is None:
            return False
        try:
            return bool(cancel())
        except Exception:
            return False

    for item in files:
        if should_cancel():
            break
        rel = _norm_rel(getattr(item, "path", ""))
        if not rel:
            continue
        last_path = rel
        try:
            expected_sha = str(getattr(item, "remote_sha256", "") or "").lower()
        except Exception:
            expected_sha = ""
        try:
            expected_size = int(getattr(item, "size", 0) or 0)
        except (TypeError, ValueError):
            expected_size = 0

        target = os.path.join(str(dest_dir), *rel.split("/"))
        if not _safe_makedirs(os.path.dirname(target) or "."):
            if errors is not None:
                errors.append(rel)
            continue

        # 目标文件已经就位且哈希正确 → 跳过（重复调用时幂等）
        try:
            if os.path.isfile(target) and expected_sha:
                if sha256_file(target) == expected_sha:
                    succeeded.append(rel)
                    done_bytes += expected_size or _file_size(target)
                    notify(rel)
                    continue
        except Exception:
            pass

        part = target + ".part"
        existing = _file_size(part) if os.path.isfile(part) else 0
        # 大文件首次下载：优先分块并行（多线程）；失败自动回退下面的串行逻辑
        if existing == 0 and expected_size >= 8 * 1024 * 1024:
            try:
                from utils.net_mirror import candidates as _cand
                _par_urls = _cand(_asset_url(base_url, rel))
            except Exception:  # noqa: BLE001 - 镜像模块不可用时只直连
                _par_urls = [_asset_url(base_url, rel)]
            if _download_chunked(opener_obj, _par_urls, target,
                                 expected_size, workers=4, timeout=timeout,
                                 cancel=should_cancel, progress=progress):
                if expected_sha:
                    try:
                        if sha256_file(target) != expected_sha:
                            print("分块下载校验失败，回退串行: %s" % rel)
                        else:
                            succeeded.append(rel)
                            done_bytes += expected_size
                            notify(rel)
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    succeeded.append(rel)
                    done_bytes += expected_size
                    notify(rel)
                    continue
        if existing and expected_size and existing >= expected_size:
            # 半截文件已经比完整文件还大 —— 不可信，从头来
            try:
                os.remove(part)
            except Exception:
                pass
            existing = 0

        headers: Dict[str, str] = {}
        if existing > 0:
            headers["Range"] = "bytes=%d-" % existing

        url = _asset_url(base_url, rel)
        response = None
        # 直连失败自动尝试内置加速节点（如 gh-proxy.com / ghfast.top）。
        # Range 头会原样透传，所以断点续传在镜像下同样有效。
        try:
            from utils.net_mirror import candidates as _candidates
            try:
                from utils.config import AppConfig as _Cfg
                _mirrors = _Cfg().get_github_mirrors()
            except Exception:  # noqa: BLE001
                _mirrors = None
            _urls = _candidates(url, _mirrors) if _mirrors is not None else _candidates(url)
        except Exception:  # noqa: BLE001 - 镜像模块不可用时退回直连
            _urls = [url]
        _last_exc = None
        for _candidate in _urls:
            try:
                request = urllib.request.Request(_candidate, headers=headers)
                response = opener_obj.open(request, timeout=timeout)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    _last_exc = exc
                    break
                _last_exc = exc
            except Exception as exc:  # noqa: BLE001
                _last_exc = exc
        if response is None:
            print("下载失败 %s: %r" % (rel, _last_exc))
            if errors is not None:
                errors.append(rel)
            continue

        status = None
        try:
            status = getattr(response, "status", None)
            if status is None:
                status = getattr(response, "code", None)
        except Exception:
            status = None

        mode = "wb"
        if existing > 0:
            if status == 206:
                mode = "ab"
            else:
                # 服务端忽略 Range（或回 416）→ 从头重下，绝不拼两段数据
                existing = 0
                mode = "wb"

        wrote = 0
        try:
            with open(part, mode) as handle:
                while True:
                    if should_cancel():
                        break
                    try:
                        chunk = response.read(65536)
                    except Exception as exc:  # noqa: BLE001
                        print("下载中断 %s: %r" % (rel, exc))
                        break
                    if not chunk:
                        break
                    handle.write(chunk)
                    wrote += len(chunk)
                    done_bytes += len(chunk)
                    notify(rel)
        except Exception as exc:  # noqa: BLE001 - 写盘失败不中断整体
            print("下载写入失败 %s: %r" % (rel, exc))
            if errors is not None:
                errors.append(rel)
            continue
        finally:
            try:
                if response is not None and hasattr(response, "close"):
                    response.close()
            except Exception:
                pass

        if should_cancel():
            # 保留 .part，下次可以续传
            break

        actual = sha256_file(part)
        if expected_sha and actual != expected_sha:
            try:
                os.remove(part)
            except Exception:
                pass
            print("下载校验失败 %s（sha256 不匹配，已丢弃）" % (rel,))
            if errors is not None:
                errors.append(rel)
            continue

        try:
            os.replace(part, target)
        except Exception as exc:  # noqa: BLE001
            print("下载落盘失败 %s: %r" % (rel, exc))
            if errors is not None:
                errors.append(rel)
            continue

        succeeded.append(rel)

    notify(last_path)
    return succeeded


# ── staging 校验 ────────────────────────────────────────────────────────


def stage_ready(staging_dir: str, plan: Any) -> bool:
    """校验 staging 目录里待更新的文件是否**齐全且哈希正确**。

    Args:
        staging_dir: 下载目录。
        plan: :class:`UpdatePlan`（或 ``FilePlan`` 列表）。

    Returns:
        True 表示所有待更新文件都已就位且 sha256 匹配。
    """
    files: List[FilePlan] = []
    if isinstance(plan, UpdatePlan):
        files = list(plan.download or [])
    elif isinstance(plan, (list, tuple)):
        files = list(plan)
    elif plan is not None:
        files = list(getattr(plan, "download", []) or [])

    for item in files:
        rel = _norm_rel(getattr(item, "path", ""))
        if not rel:
            continue
        full = os.path.join(str(staging_dir), *rel.split("/"))
        if not os.path.isfile(full):
            return False
        expected_sha = str(getattr(item, "remote_sha256", "") or "").lower()
        if expected_sha and sha256_file(full) != expected_sha:
            return False
        try:
            expected_size = int(getattr(item, "size", 0) or 0)
        except (TypeError, ValueError):
            expected_size = 0
        if expected_size and _file_size(full) != expected_size:
            return False
    return True


# ── 替换 ────────────────────────────────────────────────────────────────


def _remove_file(path: str) -> None:
    """删除文件（测试可 monkeypatch 本函数模拟「文件被占用」）。"""
    os.remove(path)


def _copy_file(src: str, dst: str) -> None:
    """复制文件（测试可 monkeypatch 本函数模拟失败）。"""
    shutil.copy2(src, dst)


def _replace_file(src: str, dst: str) -> None:
    """**先删后拷**地替换一个文件。

    Windows 上不能直接覆盖正在使用的文件；即便目标没被占用，也先删后拷，
    避免「占用」与半截写入问题。

    实际做法：删旧 → 拷到 ``<dst>.lvupdate_tmp`` → ``os.replace`` 改名，
    这样即使拷贝中途失败，正式文件也不会变成半截的。
    """
    parent = os.path.dirname(dst)
    if parent:
        _safe_makedirs(parent)
    tmp = dst + ".lvupdate_tmp"
    try:
        if os.path.exists(dst):
            _remove_file(dst)
        _copy_file(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise


def apply_update(app_dir: str,
                 staging_dir: str,
                 plan: Any,
                 *,
                 skip_files: Iterable[str] = ()) -> Dict[str, List[str]]:
    """把 staging 里的文件替换到安装目录，并删除远端已不存在的文件。

    Args:
        app_dir: 安装目录。
        staging_dir: 下载目录。
        plan: :class:`UpdatePlan`。
        skip_files: 需要跳过的相对路径（例如更新器自己正在跑的 exe）。

    Returns:
        ``{"updated": [...], "removed": [...], "failed": [...]}``，
        列表里都是相对安装目录的路径（``/`` 分隔）。

        **任何失败都只是进 ``failed``，绝不抛异常**——Windows 上
        「文件被占用」（PermissionError）是最常见的失败原因，崩掉毫无意义。
    """
    result: Dict[str, List[str]] = {"updated": [], "removed": [], "failed": []}

    skip = set()
    for item in (skip_files or ()):
        rel = _norm_rel(item)
        if rel:
            skip.add(rel)

    if isinstance(plan, UpdatePlan):
        downloads = list(plan.download or [])
        removes = list(plan.remove or [])
    elif isinstance(plan, dict):
        downloads = list(plan.get("download", []) or [])
        removes = list(plan.get("remove", []) or [])
    elif isinstance(plan, (list, tuple)):
        downloads = list(plan)
        removes = []
    else:
        downloads = list(getattr(plan, "download", []) or [])
        removes = list(getattr(plan, "remove", []) or [])

    base = str(app_dir)
    staging = str(staging_dir)

    for item in downloads:
        rel = _norm_rel(getattr(item, "path", ""))
        if not rel or rel in skip:
            continue
        src = os.path.join(staging, *rel.split("/"))
        dst = os.path.join(base, *rel.split("/"))
        if not os.path.isfile(src):
            result["failed"].append(rel)
            continue
        try:
            _replace_file(src, dst)
            result["updated"].append(rel)
        except Exception as exc:  # noqa: BLE001 - 占用/权限错误只记录
            print("更新失败 %s: %r" % (rel, exc))
            result["failed"].append(rel)

    for item in removes:
        rel = _norm_rel(getattr(item, "path", ""))
        if not rel or rel in skip:
            continue
        dst = os.path.join(base, *rel.split("/"))
        try:
            if not os.path.exists(dst):
                continue
            _remove_file(dst)
            result["removed"].append(rel)
        except Exception as exc:  # noqa: BLE001
            print("删除失败 %s: %r" % (rel, exc))
            result["failed"].append(rel)

    return result


# ── 独立更新器进程 ──────────────────────────────────────────────────────


def is_apply_update_mode(argv: Sequence[str]) -> Tuple[bool, str]:
    """判断命令行是否处于 ``--apply-update`` 模式。

    支持两种写法：``--apply-update <目录>`` 与 ``--apply-update=<目录>``。

    Args:
        argv: 参数列表（通常是 ``sys.argv[1:]``；含不含 argv[0] 都行）。

    Returns:
        ``(True, staging_dir)`` 表示是更新器模式；
        ``(False, "")`` 表示不是，或缺少必需的目录参数。
    """
    items = list(argv or [])
    for index, raw in enumerate(items):
        text = str(raw)
        if text == APPLY_UPDATE_FLAG:
            if index + 1 < len(items):
                value = str(items[index + 1]).strip()
                if value and not value.startswith("--"):
                    return True, value
            return False, ""
        if text.lower().startswith(APPLY_UPDATE_FLAG + "="):
            value = text.split("=", 1)[1].strip()
            if value:
                return True, value
            return False, ""
    return False, ""


def parse_apply_update_args(argv: Sequence[str]) -> Tuple[bool, str, int]:
    """解析更新器模式的完整参数。

    在 :func:`is_apply_update_mode` 之上再解析可选的
    ``--apply-update-wait-pid <pid>``（更新器用它等旧进程退出，解文件锁）。

    Returns:
        ``(is_update, staging_dir, wait_pid)``。
    """
    is_update, staging = is_apply_update_mode(argv)
    wait_pid = 0
    items = list(argv or [])
    for index, raw in enumerate(items):
        text = str(raw)
        value = ""
        if text == APPLY_UPDATE_WAIT_FLAG and index + 1 < len(items):
            value = str(items[index + 1])
        elif text.lower().startswith(APPLY_UPDATE_WAIT_FLAG + "="):
            value = text.split("=", 1)[1]
        else:
            continue
        try:
            wait_pid = max(0, int(value.strip()))
        except (TypeError, ValueError):
            wait_pid = 0
        break
    return is_update, staging, wait_pid


def make_updater_copy(exe_path: str,
                      work_dir: Optional[str] = None) -> Optional[str]:
    """把 exe 复制成一份「同目录副本」，供独立更新器使用。

    为什么需要副本：Windows 上**正在运行的 exe 会被锁定**，更新器进程如果
    就是 ``view.exe`` 本身，它锁住的就是自己要替换的那个文件，替换必然
    失败（PermissionError）。换成同目录的另一份副本后，锁的是副本，
    原 exe 就自由了。

    副本必须放在**同一目录**：PyInstaller 的 bootloader 按 exe 所在目录
    查找 ``_internal``，换个目录就跑不起来。

    Args:
        exe_path: 原 exe 路径。
        work_dir: 副本输出目录；None 表示与原 exe 同目录。

    Returns:
        副本路径；失败返回 ``None``。
    """
    try:
        source = os.path.abspath(str(exe_path))
    except Exception:
        return None
    if not os.path.isfile(source):
        return None
    folder = os.path.dirname(source)
    if work_dir:
        try:
            folder = os.path.abspath(str(work_dir))
            os.makedirs(folder, exist_ok=True)
        except Exception:
            folder = os.path.dirname(source)
    target = os.path.join(folder, "%s%d%s" % (UPDATER_COPY_PREFIX,
                                              os.getpid(),
                                              UPDATER_COPY_SUFFIX))
    try:
        shutil.copy2(source, target)
        return target
    except Exception as exc:  # noqa: BLE001
        # ⚠️ **不要在别处另起副本**：PyInstaller 的 bootloader 按 exe 所在目录
        #    找 ``_internal``，放到 %TEMP% 的副本一启动就崩——而 Popen 仍返回
        #    成功，调用方会以为更新器已在跑（2026-12-13 现场：更新永远不生效）。
        print("创建更新器副本失败（同目录不可写？）: %r" % (exc,))
        return None


def cleanup_stale_updater_copies(app_dir: str,
                                 keep: Iterable[str] = ()) -> List[str]:
    """清理遗留的更新器副本（``LakeViewUpdater_*.exe``）。

    更新器进程**无法删除自己正在运行的副本**，所以由**新启动的实例**在
    启动后清理（见模块 docstring 的接线说明）。

    Returns:
        被删除的文件名列表（失败的文件不在其中）。
    """
    removed: List[str] = []
    keep_set = {os.path.basename(str(item)) for item in (keep or ())}
    try:
        entries = os.listdir(str(app_dir))
    except Exception:
        return removed
    for name in entries:
        if not name.startswith(UPDATER_COPY_PREFIX):
            continue
        if not name.lower().endswith(UPDATER_COPY_SUFFIX):
            continue
        if name in keep_set:
            continue
        full = os.path.join(str(app_dir), name)
        try:
            os.remove(full)
            removed.append(name)
        except Exception:
            continue
    return removed


def spawn_self_updater(exe_path: str,
                       staging_dir: str,
                       extra_args: Sequence[str] = (),
                       *,
                       copy_self: bool = True) -> bool:
    """拉起独立更新器进程：``<exe> --apply-update <staging_dir>``。

    该模式下新进程**不会加载 Qt 主窗口**，只负责「等旧进程退出 → 替换
    文件 → 拉起新版本 → 自身退出」。

    Windows 上使用 ``CREATE_NO_WINDOW``（隐藏控制台窗口）+
    ``DETACHED_PROCESS``（与当前进程脱离），并且 ``close_fds=True``，
    **不等待**子进程。

    Args:
        exe_path: 用于自举的 exe 路径。
        staging_dir: 已下载好的 staging 目录。
        extra_args: 追加参数（例如 ``["--apply-update-wait-pid", "1234"]``）。
        copy_self: True（默认）时先做一份**同目录副本**再启动副本
            ——否则更新器进程锁住的就是自己要替换的 exe。

    Returns:
        True 表示进程已拉起；False 表示失败（不抛异常）。
    """
    target_exe = str(exe_path)
    frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        # 源码模式下 exe_path 是 python.exe：`python.exe --apply-update ...`
        # 只会读空 stdin 后退出，什么都不做。必须明确报失败，不能骗调用方。
        print("源码模式无法自更新（需要打包后的 view.exe），已跳过更新器：%s"
              % (target_exe,))
        return False
    try:
        if copy_self:
            copied = make_updater_copy(target_exe)
            if not copied:
                print("更新器副本创建失败，无法应用更新：%s" % (target_exe,))
                return False
            if os.path.dirname(os.path.abspath(copied)) != os.path.dirname(
                    os.path.abspath(target_exe)):
                # 冻结态的副本必须与 _internal 同目录，否则必然启动失败
                print("更新器副本不在安装目录内，拒绝使用：%s" % (copied,))
                return False
            target_exe = copied
    except Exception as exc:  # noqa: BLE001
        print("准备更新器副本异常: %r" % (exc,))
        return False

    command = [target_exe, APPLY_UPDATE_FLAG, str(staging_dir)]
    for item in (extra_args or ()):
        command.append(str(item))

    kwargs: Dict[str, Any] = {
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW | DETACHED_PROCESS

    try:
        Popen(command, **kwargs)
        return True
    except Exception as exc:  # noqa: BLE001 - 拉不起来不该让主流程崩溃
        print("拉起更新器失败: %r (命令: %s)" % (exc, " ".join(command)))
        return False


def wait_for_process_exit(pid: int, timeout_ms: int = 20000) -> bool:
    """等待指定 pid 的进程退出（最多 ``timeout_ms`` 毫秒）。

    Windows 上用 ``OpenProcess`` + ``WaitForSingleObject``；其他平台用
    ``os.kill(pid, 0)`` 轮询。

    Returns:
        True 表示已退出（或本来就不存在）；False 表示超时 / 无法等待。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return True
    if pid <= 0:
        return True

    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x00100000, False, pid)
            if not handle:
                return True
            try:
                code = kernel32.WaitForSingleObject(handle, int(timeout_ms))
                return int(code) == 0
            finally:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    pass
        except Exception:
            return False

    deadline = time.time() + max(0.0, float(timeout_ms) / 1000.0)
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        except Exception:
            return False
        time.sleep(0.1)
    try:
        os.kill(pid, 0)
    except OSError:
        return True
    except Exception:
        return False
    return False


def default_app_dir(exe_path: Optional[str] = None) -> str:
    """推断安装目录。

    冻结包 → exe 所在目录；源码直跑 → 项目根目录。
    """
    candidate = exe_path or getattr(sys, "executable", "") or ""
    if candidate:
        folder = os.path.dirname(os.path.abspath(str(candidate)))
        if folder:
            return folder
    return os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        os.pardir))


def run_apply_update(staging_dir: str,
                     *,
                     app_dir: Optional[str] = None,
                     exe_path: Optional[str] = None,
                     wait_pid: int = 0,
                     timeout_ms: int = 20000,
                     relaunch: bool = True) -> Dict[str, Any]:
    """``--apply-update`` 模式的主流程（纯逻辑，可直接被主入口调用）。

    流程：
        1. 等旧进程退出（``wait_pid``）——否则文件还被锁着；
        2. 读 staging 里的差分计划（没有就退化成「整目录覆盖」）；
        3. 执行替换 + 删除；
        4. 拉起新版本（可选）。

    Args:
        staging_dir: 已下载好的 staging 目录。
        app_dir: 安装目录；None 表示自动推断。
        exe_path: 更新完成后要拉起的 exe；None 表示不拉起。
        wait_pid: 需要等待退出的旧进程 pid。
        timeout_ms: 等待上限。
        relaunch: 是否在完成后拉起新版本。

    Returns:
        ``{"ok": bool, "updated": [...], "removed": [...], "failed": [...],
        "relaunched": bool}``。
    """
    result: Dict[str, Any] = {"ok": False, "updated": [], "removed": [],
                               "failed": [], "relaunched": False}
    try:
        if wait_pid:
            wait_for_process_exit(wait_pid, timeout_ms)

        target_dir = str(app_dir) if app_dir else default_app_dir(exe_path)
        plan = load_plan(staging_dir)
        if plan is None:
            plan = plan_from_staging(staging_dir)
        applied = apply_update(target_dir, staging_dir, plan)
        result.update(applied)
        result["ok"] = not applied["failed"]

        if relaunch and exe_path:
            kwargs: Dict[str, Any] = {"close_fds": True,
                                      "stdin": subprocess.DEVNULL,
                                      "stdout": subprocess.DEVNULL,
                                      "stderr": subprocess.DEVNULL}
            if sys.platform == "win32":
                kwargs["creationflags"] = CREATE_NO_WINDOW | DETACHED_PROCESS
            try:
                Popen([str(exe_path)], **kwargs)
                result["relaunched"] = True
            except Exception as exc:  # noqa: BLE001
                print("拉起新版本失败: %r" % (exc,))
    except Exception as exc:  # noqa: BLE001 - 更新器进程绝不能裸崩
        print("应用更新失败: %r" % (exc,))
        result["failed"].append("<exception>")
    return result


# ══════════════════════════════════════════════════════════════════════
# __apply-update__ 模式最小流程（主入口照此接线即可）
#
#   from utils import updater
#
#   def main():
#       is_update, staging = updater.is_apply_update_mode(sys.argv[1:])
#       if is_update:
#           # 更新器模式：**不加载 Qt 主窗口**
#           updater.run_apply_update(staging,
#                                    app_dir=updater.default_app_dir(),
#                                    exe_path=sys.executable,
#                                    wait_pid=updater.parse_apply_update_args(
#                                        sys.argv[1:])[2])
#           return 0
#       ...  # 正常流程
#
#   下载阶段（主进程）：
#   plan = updater.build_plan(updater.read_local_manifest(app_dir), remote_manifest)
#   updater.save_plan(staging_dir, plan)          # 让更新器知道要删哪些文件
#   updater.download_files(plan, base_url, staging_dir, proxy=proxy,
#                          progress=on_progress, cancel=on_cancel)
#   if updater.stage_ready(staging_dir, plan):
#       updater.spawn_self_updater(sys.executable, staging_dir,
#                                  extra_args=["--apply-update-wait-pid",
#                                              str(os.getpid())])
#       # 然后主进程退出
# ══════════════════════════════════════════════════════════════════════
