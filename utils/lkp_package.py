#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``.lkp`` 更新包：格式解析、校验、暂存（staging）。

规格单一来源：``docs/更新包与服务.md``（v1）。

为什么单独成模块
----------------
和 :mod:`utils.lang_pack` 的定位完全对称，只是容器内容不同：

* ``.lag`` = ``lakeview-lang`` 语言包，装完可热切换；
* ``.lkp`` = ``lakeview-update`` **程序本体更新包**，装完必须重启。

两者都是 ZIP + ``manifest.json`` + EULA，但规则不同（``format`` 标识、
``files/`` 载荷清单、版本必须更高）。把 ``.lkp`` 的规则写在这里，是为了
保证**三条入口**（双击文件关联的 ``--install-package``、将来可能的设置页
入口、更新服务下载后的自动安装）共用同一套校验，不会各写一份后漂移。

关键约定
--------
* :func:`read_lkp` **只解析**（manifest + EULA），任何解析失败抛
  :class:`LkpError`，``rule`` 指向规格 §1 的条目号；
* :func:`validate_lkp` 是**唯一**实现规格 §1 六条校验的地方，安装时必须
  重新调用（不信调用方 —— 双击到点「安装」之间文件可能被换掉）；
* :func:`stage_lkp` **先解到临时目录、逐文件复核 sha256，全部通过后才
  整体改名到** ``~/.lake_view/pending_update``。任一文件不符 → pending
  目录里**一个字节都不会被写**（规格 §1 第 5 条）；
* 路径穿越一律拒绝：``..`` / 绝对路径 / 盘符 / 反斜杠开头都在
  :func:`check_rel_path` 里用 :class:`PurePosixPath` 判定。

本模块**只用标准库**，不导入 Qt —— 这样 ``--install-package`` 才能在
创建 QApplication 之前跑校验并把失败原因说清楚。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, List, Optional

# ── 规格 §1 的硬性上限（改这里 = 改规格，请同步文档）──────────────
FORMAT_ID = "lakeview-update"
FORMAT_VERSION_MAX = 1
MAX_FILES = 8000
MAX_FILE_BYTES = 512 * 1024 * 1024            # 单文件 512 MB
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024      # 解压后总计 2 GB

LKP_FILE_EXT = ".lkp"
MANIFEST_NAME = "manifest.json"
PAYLOAD_DIR = "payload"
EULA_NAME = "EULA.txt"

#: 暂存目录里的「已就绪」标记（规格 §1 安装流程第 4 步）
READY_NAME = "READY"
#: 暂存目录的属主标识：:func:`discard_staged` 只删自己写出来的目录
OWNER_TAG = "lakeview-lkp"

#: 版本号格式（规格 §1 第 3 条）：必须三段数字
VERSION_PATTERN = r"^\d+\.\d+\.\d+$"
_VERSION_RE = re.compile(VERSION_PATTERN)

#: ``update_type`` -> 产品语言（与 :mod:`gui.update_available_dialog` 的
#: ``UPDATE_TYPE_LABELS`` 保持一致；放在这里是因为本模块不能导入 Qt）
UPDATE_TYPE_LABELS = {
    "hotfix": "热更新",
    "supplement": "补充更新",
    "patch": "补充更新",
    "quality": "质量更新",
    "security": "安全更新",
    "feature": "功能更新",
    "other": "其他更新",
}

#: 分块读大文件的块大小（不把 512 MB 一次性读进内存）
_CHUNK = 1 << 20

EULA_PLACEHOLDER = "此更新包未附带许可条款。"


class LkpError(Exception):
    """更新包校验失败。

    Attributes:
        rule: 规格 §1 的条目号（1–6）。
        message: 面向用户的具体原因。
        no_update: True 表示「版本不高于当前程序」这类**不需要安装**的情形
            （界面据此显示「无需更新」而不是「包是坏的」）。
    """

    def __init__(self, rule: int, message: str, no_update: bool = False):
        self.rule = int(rule)
        self.message = str(message)
        self.no_update = bool(no_update)
        super().__init__("校验第 %d 条失败：%s" % (self.rule, self.message))


class LkpCancelled(Exception):
    """用户取消了安装（进度窗口的「取消」按钮）。

    与 :class:`LkpError` 区分开：取消**不是**包有问题，界面应按中性（灰字）
    提示"已取消"，而不是红色错误。
    """


@dataclass
class LkpInfo:
    """一份 ``.lkp`` 更新包的元信息（解析结果，未必已通过校验）。"""

    version: str = ""
    build_code: str = ""
    update_type: str = ""
    notes: str = ""
    min_from: str = ""
    #: 载荷清单：``[{"path": "view.exe", "sha256": "...", "size": 123}]``
    files: List[Dict[str, Any]] = field(default_factory=list)
    eula: str = ""
    path: str = ""
    #: 可选 ``requires_ack: true``：安装前**必须**弹协议确认（规格 §7.1）
    requires_ack: bool = False
    #: 下面是解析原样保留的容器标识，供 :func:`validate_lkp` 第 2 条判定
    format: str = ""
    format_version: Optional[int] = None

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def total_size(self) -> int:
        total = 0
        for item in self.files:
            try:
                total += int(item.get("size", 0) or 0)
            except (TypeError, ValueError):
                pass
        return total

    def type_label(self) -> str:
        """``feature`` → 「功能更新」（不认识的枚举原样返回）。"""
        raw = str(self.update_type or "").strip()
        return UPDATE_TYPE_LABELS.get(raw.lower(), raw or "其他更新")

    def display_version(self) -> str:
        """``1.8.2（26H14）``（无构建号时只有版本号）。"""
        version = str(self.version or "?")
        build = str(self.build_code or "").strip()
        return "%s（%s）" % (version, build) if build else version


# ── 路径安全（规格 §1 第 4 条）─────────────────────────────────────


def check_rel_path(raw: Any) -> str:
    """校验清单里的路径是**安全的相对路径**，返回规范化后的 ``/`` 写法。

    Raises:
        LkpError: 路径为空、含反斜杠、绝对路径、带盘符、含 ``..``。

    单独一个函数是因为它既是「校验第 4 条」的实现，也是
    :func:`stage_lkp` 落盘时唯一允许的路径来源（绝不直接用清单原值拼接）。
    """
    text = str(raw or "").strip()
    if not text:
        raise LkpError(4, "payload 清单里的路径不能为空")
    if "\\" in text:
        # Windows 上 ``\`` 也是分隔符，放行等于给 ``..\..\`` 开后门
        raise LkpError(4, "路径不能包含反斜杠，必须用 / 分隔（问题路径：%r）" % text)
    if text.startswith("/"):
        raise LkpError(4, "路径必须是相对路径，不能以 / 开头（问题路径：%r）" % text)
    if re.match(r"^[A-Za-z]:", text):
        raise LkpError(4, "路径不能带盘符（问题路径：%r）" % text)
    pure = PurePosixPath(text)
    parts = [part for part in pure.parts if part not in ("", ".")]
    if not parts:
        raise LkpError(4, "路径不能为空（问题路径：%r）" % text)
    if ".." in parts:
        raise LkpError(4, "路径不能包含 ..（防止目录穿越，问题路径：%r）" % text)
    return "/".join(parts)


def is_safe_rel_path(raw: Any) -> bool:
    """宽松判定版（不抛异常），给扫描/展示用。"""
    try:
        check_rel_path(raw)
        return True
    except LkpError:
        return False


# ── 版本 ────────────────────────────────────────────────────────────


def current_version() -> str:
    """当前程序版本（``utils.version.VERSION``，取不到返回空串）。"""
    try:
        from utils.version import VERSION
        return str(VERSION or "")
    except Exception:  # noqa: BLE001 - 版本模块不可用时不让校验崩掉
        return ""


def _is_newer(latest: str, current: str) -> bool:
    """``latest`` 是否高于 ``current``（复用 auto_update 的 PEP 440 比较）。"""
    try:
        from utils.auto_update import is_newer
        return bool(is_newer(latest, current))
    except Exception:  # noqa: BLE001 - 退化为「按数字段比较」
        try:
            left = tuple(int(p) for p in str(latest).split("."))
            right = tuple(int(p) for p in str(current).split("."))
            return left > right
        except Exception:  # noqa: BLE001
            return False


def _version_below(value: str, other: str) -> bool:
    """``value`` 是否低于 ``other``（都必须是合法三段版本号）。"""
    return _is_newer(other, value)


# ── 目录 ────────────────────────────────────────────────────────────


def pending_dir() -> str:
    """暂存目录：``%USERPROFILE%\\.lake_view\\pending_update``（规格 §1 第 4 步）。"""
    try:
        from utils.config import config_dir  # type: ignore[attr-defined]
        base = config_dir()
    except Exception:  # noqa: BLE001 - 老结构没有该函数时退回默认
        base = os.path.join(os.path.expanduser("~"), ".lake_view")
    return os.path.join(base, "pending_update")


def pending_ready_path() -> str:
    return os.path.join(pending_dir(), READY_NAME)


def has_pending_update() -> bool:
    """暂存目录里是否有**本程序写好**的待应用更新。"""
    return _is_owned(pending_dir())


def read_ready() -> Dict[str, Any]:
    """读 ``pending_update/READY``（不存在 / 损坏返回 ``{}``，绝不抛异常）。"""
    try:
        with open(pending_ready_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _is_owned(folder: str) -> bool:
    """目录是否是本模块写出来的暂存目录（靠 READY 里的 ``created_by``）。"""
    if not os.path.isdir(folder):
        return False
    try:
        with open(os.path.join(folder, READY_NAME), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:  # noqa: BLE001 - 不是我们的目录
        return False
    return isinstance(data, dict) and data.get("created_by") == OWNER_TAG


# ── 读取（规格 §1 第 1 条）─────────────────────────────────────────


def _decode_text(raw: bytes) -> str:
    """解码 UTF-8 文本；**必须**容忍 BOM。"""
    return bytes(raw).decode("utf-8-sig")


def _opt_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clean_files(raw: Any) -> List[Dict[str, Any]]:
    """把 ``manifest.files`` 整理成 ``[{"path","sha256","size"}]``。

    **不做**路径安全判定（那是第 4 条校验的事），只做类型归一；非字典项
    保留为空路径，好让第 4 条报出「第 N 项」的明确原因。
    """
    out: List[Dict[str, Any]] = []
    items = raw if isinstance(raw, list) else []
    for entry in items:
        if not isinstance(entry, dict):
            out.append({"path": "", "sha256": "", "size": 0, "invalid": True})
            continue
        try:
            size = int(entry.get("size", 0) or 0)
        except (TypeError, ValueError):
            size = -1
        out.append({
            "path": str(entry.get("path", "") or "").strip(),
            "sha256": str(entry.get("sha256", "") or "").strip().lower(),
            "size": size,
        })
    return out


def read_lkp(path: str) -> LkpInfo:
    """解析 ``.lkp``：manifest + EULA（**不做**六条规则校验）。

    Args:
        path: ``.lkp`` 文件路径。

    Returns:
        :class:`LkpInfo`。字段缺失只是留空，由 :func:`validate_lkp` 报规则号。

    Raises:
        LkpError: 文件不存在 / 不是 ZIP / 缺 ``manifest.json`` / manifest
            不是合法 JSON 对象（都归入规格第 1 条）。
    """
    text = str(path or "")
    if not text or not os.path.isfile(text):
        raise LkpError(1, "找不到更新包文件：%s" % (text or "（未提供路径）"))

    try:
        zf = zipfile.ZipFile(text)
    except Exception as exc:  # noqa: BLE001 - BadZipFile / OSError
        raise LkpError(1, "不是合法的 ZIP 容器（%s）" % exc)

    with zf:
        names = set(zf.namelist())
        if MANIFEST_NAME not in names:
            raise LkpError(1, "压缩包内缺少 %s" % MANIFEST_NAME)
        try:
            manifest = json.loads(_decode_text(zf.read(MANIFEST_NAME)))
        except Exception as exc:  # noqa: BLE001
            raise LkpError(1, "manifest.json 不是合法 JSON（%s）" % exc)
        if not isinstance(manifest, dict):
            raise LkpError(1, "manifest.json 必须是 JSON 对象")

        eula = ""
        if EULA_NAME in names:
            try:
                eula = _decode_text(zf.read(EULA_NAME))
            except Exception:  # noqa: BLE001 - EULA 坏了不影响安装
                eula = ""

    raw_format_version = manifest.get("format_version", 1)
    format_version: Optional[int] = None
    if isinstance(raw_format_version, int) and not isinstance(raw_format_version, bool):
        format_version = raw_format_version

    return LkpInfo(
        version=_opt_str(manifest.get("version")),
        build_code=_opt_str(manifest.get("build_code")),
        update_type=_opt_str(manifest.get("update_type")),
        notes=str(manifest.get("notes") or ""),
        min_from=_opt_str(manifest.get("min_from")) or "0.0.0",
        files=_clean_files(manifest.get("files")),
        eula=eula,
        path=text,
        requires_ack=bool(manifest.get("requires_ack") is True),
        format=_opt_str(manifest.get("format")),
        format_version=format_version,
    )


# ── 校验（严格，规格 §1 六条）──────────────────────────────────────


def _sha256_member(zf: zipfile.ZipFile, member: str) -> tuple:
    """流式计算 ZIP 成员的 ``(sha256, size)``（不整块读进内存）。"""
    digest = hashlib.sha256()
    size = 0
    with zf.open(member) as handle:
        while True:
            block = handle.read(_CHUNK)
            if not block:
                break
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def validate_lkp(info: LkpInfo, verify_payload: bool = True) -> None:
    """按规格 §1 六条逐条校验；任一条不通过抛 :class:`LkpError`。

    Args:
        info: 包信息。
        verify_payload: 是否**逐字节**校验载荷（第 5 条）。True 时会把包里
            每个文件完整读一遍算 sha256（244 MB 的包要 1–4 秒）；
            界面流程可以先传 **False** 做秒级结构校验，字节校验交给
            :func:`stage_lkp`（它解包时本来就要逐块算 sha256，重复读一遍纯属浪费）。

    校验顺序刻意是「结构 → 版本 → 路径 → 上限 → 字节内容」：

    * 结构与版本问题**不需要**读载荷，能立刻给出原因（坏包大多是这两种）；
    * 上限检查放在逐文件哈希之前，避免为 8000 个超大文件白算哈希；
    * 字节内容（第 5 条）最后做，最贵。

    Raises:
        LkpError: ``rule`` 为 1–6 的条目号；同版本或更低版本时
            ``no_update=True``（界面显示「无需更新」而不是「包是坏的」）。
    """
    if not isinstance(info, LkpInfo):
        raise LkpError(1, "没有可校验的更新包")

    path = str(info.path or "")
    if not path or not os.path.isfile(path):
        raise LkpError(1, "找不到更新包文件：%s" % (path or "（未提供路径）"))
    try:
        zf = zipfile.ZipFile(path)
        names = set(zf.namelist())
        zf.close()
    except Exception as exc:  # noqa: BLE001
        raise LkpError(1, "不是合法的 ZIP 容器（%s）" % exc)
    if MANIFEST_NAME not in names:
        raise LkpError(1, "压缩包内缺少 %s" % MANIFEST_NAME)
    # 第 2 条：format / format_version
    if info.format != FORMAT_ID:
        raise LkpError(
            2, "format 必须为 \"%s\"（实际：%r）%s"
            % (FORMAT_ID, info.format,
               "；这可能是一个语言包（.lag）" if info.format == "lakeview-lang" else ""))
    if info.format_version is None:
        raise LkpError(2, "format_version 必须是整数")
    if info.format_version > FORMAT_VERSION_MAX:
        raise LkpError(
            2, "更新包格式版本 %d 高于本程序支持的 %d，请先升级 Lake View"
            % (info.format_version, FORMAT_VERSION_MAX))

    # 第 3 条：version 格式 + 必须高于当前版本 + min_from
    if not _VERSION_RE.match(str(info.version or "")):
        raise LkpError(
            3, "version 必须是三段数字（形如 1.8.2，实际：%r）" % (info.version,))
    current = current_version()
    if current and not _is_newer(info.version, current):
        raise LkpError(
            3, "目标版本 %s 不高于当前版本 %s，无需更新" % (info.version, current),
            no_update=True)
    if not _VERSION_RE.match(str(info.min_from or "")):
        raise LkpError(
            3, "min_from 必须是三段数字（形如 1.8.0，实际：%r）" % (info.min_from,))
    if current and _version_below(current, info.min_from):
        raise LkpError(
            3, "本更新包要求从 %s 或更高版本升级（当前 %s）"
               % (info.min_from, current))

    # 第 4 条：files 非空 + 路径必须安全相对
    if not info.files:
        raise LkpError(4, "payload 清单（files）不能为空")
    seen: Dict[str, int] = {}
    for index, item in enumerate(info.files, 1):
        rel = check_rel_path(item.get("path"))
        key = rel.lower()
        if key in seen:
            raise LkpError(
                4, "payload 清单第 %d 项与第 %d 项重复（%s）"
                   % (index, seen[key], rel))
        seen[key] = index
        if not str(item.get("sha256") or ""):
            raise LkpError(4, "payload 清单第 %d 项（%s）缺少 sha256" % (index, rel))
        try:
            size = int(item.get("size", 0) or 0)
        except (TypeError, ValueError):
            size = -1
        if size < 0:
            raise LkpError(
                4, "payload 清单第 %d 项（%s）的 size 不是非负整数" % (index, rel))

    # 第 6 条：数量与体积上限（先算，省下无谓的哈希）
    if len(info.files) > MAX_FILES:
        raise LkpError(6, "文件数 %d 个，超过 %d 个上限"
                          % (len(info.files), MAX_FILES))
    total = 0
    for item in info.files:
        rel = str(item.get("path") or "")
        size = int(item.get("size", 0) or 0)
        if size > MAX_FILE_BYTES:
            raise LkpError(
                6, "%s 的大小 %.1f MB 超过单文件 512 MB 上限"
                   % (rel, size / (1024.0 * 1024.0)))
        total += size
    if total > MAX_TOTAL_BYTES:
        raise LkpError(6, "解压后总大小 %.1f GB 超过 2 GB 上限"
                          % (total / (1024.0 ** 3)))

    # 第 5 条：逐个文件存在 / 大小 / sha256
    if not any(name.startswith(PAYLOAD_DIR + "/") for name in names):
        # 整个 payload/ 都不在：给出根因，而不是让用户看到「缺少 payload/x.y」
        raise LkpError(5, "压缩包内缺少 payload/ 目录（载荷全部缺失）")
    if not verify_payload:
        # 只确认成员都在（不读字节）；真正的 sha256 由 stage_lkp 解包时逐块算
        for item in info.files:
            rel = check_rel_path(item.get("path"))
            member = "%s/%s" % (PAYLOAD_DIR, rel)
            if member not in names:
                raise LkpError(5, "压缩包内缺少 %s" % member)
        return
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        for item in info.files:
            rel = check_rel_path(item.get("path"))
            member = "%s/%s" % (PAYLOAD_DIR, rel)
            if member not in names:
                raise LkpError(5, "压缩包内缺少 %s" % member)
            expected_sha = str(item.get("sha256") or "").lower()
            expected_size = int(item.get("size", 0) or 0)
            try:
                actual_sha, actual_size = _sha256_member(zf, member)
            except Exception as exc:  # noqa: BLE001 - 解压失败（CRC 错等）
                raise LkpError(5, "无法读取 %s（%s）" % (member, exc))
            if actual_size != expected_size:
                raise LkpError(
                    5, "%s 的大小与清单不符（清单 %d 字节，实际 %d 字节）"
                       % (member, expected_size, actual_size))
            if actual_sha != expected_sha:
                raise LkpError(
                    5, "%s 的 sha256 与清单不符（清单 %s…，实际 %s…）"
                       % (member, expected_sha[:12], actual_sha[:12]))


# ── 暂存（规格 §1 安装流程第 3–4 步）───────────────────────────────


def _write_json(path: str, data: Dict[str, Any]) -> None:
    """原子写 JSON（``<path>.tmp`` → ``os.replace``）。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, path)


def _move_tree(src: str, dst: str) -> None:
    """把整棵目录搬到 ``dst``（同卷用 rename，跨卷回退复制+删除）。"""
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        os.replace(src, dst)
        return
    except OSError:
        pass
    shutil.copytree(src, dst)
    shutil.rmtree(src, ignore_errors=True)


def _manifest_payload(info: LkpInfo) -> Dict[str, Any]:
    """暂存目录里的 ``manifest.json``（规范化后的副本，便于更新器读取）。"""
    return {
        "format": FORMAT_ID,
        "format_version": int(info.format_version or FORMAT_VERSION_MAX),
        "version": str(info.version or ""),
        "build_code": str(info.build_code or ""),
        "update_type": str(info.update_type or ""),
        "min_from": str(info.min_from or ""),
        "notes": str(info.notes or ""),
        "requires_ack": bool(info.requires_ack),
        "files": [{"path": str(item.get("path") or ""),
                   "sha256": str(item.get("sha256") or "").lower(),
                   "size": int(item.get("size", 0) or 0)}
                  for item in info.files],
        "source": os.path.basename(str(info.path or "")),
    }


def _write_update_plan(folder: str, info: LkpInfo) -> bool:
    """把载荷清单写成更新器认识的差分计划（``_update_plan.json``）。

    这样 ``pending_update/`` 就是一个**标准 staging 目录**：独立更新器
    （:func:`utils.updater.run_apply_update`）按计划逐文件替换，不会把
    ``manifest.json`` / ``READY`` 这些元数据误拷进安装目录。
    """
    try:
        from utils import updater
        plan = updater.UpdatePlan(version=str(info.version or ""), channel="")
        plan.download = [
            updater.FilePlan(str(item.get("path") or ""),
                             str(item.get("sha256") or "").lower(),
                             int(item.get("size", 0) or 0),
                             "missing")
            for item in info.files
        ]
        plan.total_download_size = sum(int(item.get("size", 0) or 0)
                                       for item in info.files)
        return bool(updater.save_plan(folder, plan))
    except Exception:  # noqa: BLE001 - 计划写不出来时退化为「整目录覆盖」
        return False


def _report_progress(progress: Optional[Callable[[int, int, str], None]],
                    done: int, total: int, rel: str) -> None:
    """安全地调一次进度回调（回调出错绝不影响安装）。"""
    if progress is None:
        return
    try:
        progress(int(done), int(total), str(rel or ""))
    except Exception:  # noqa: BLE001 - 界面回调失败不能拖垮解包
        pass


def _raise_if_cancelled(stop_event: Optional[Any]) -> None:
    """``stop_event`` 已置位 → 抛 :class:`LkpCancelled`（由调用方清理临时目录）。"""
    if stop_event is None:
        return
    try:
        if stop_event.is_set():
            raise LkpCancelled("用户取消安装")
    except LkpCancelled:
        raise
    except Exception:  # noqa: BLE001 - 事件对象异常时按"未取消"处理
        return


def stage_lkp(info: LkpInfo, dest: Optional[str] = None,
              progress: Optional[Callable[[int, int, str], None]] = None,
              stop_event: Optional[Any] = None) -> str:
    """解包并暂存到 ``pending_update/``（或指定目录），返回该目录。

    Args:
        info: 已解析的包信息。
        dest: 目标目录；None/空串 = ``~/.lake_view/pending_update``。
            后台服务用 ``%ProgramData%/LakeView/staging/<版本>``（服务以
            LocalSystem 运行，写不了用户目录），因此这里必须可指定。
        progress: 进度回调 ``progress(done_bytes, total_bytes, current_rel)``。
            每写完一个 1 MB 块调一次（244 MB 的包约 244 次，足够平滑且不刷爆
            事件循环）；回调抛异常会被吞掉，绝不影响安装。
        stop_event: 带 ``is_set()`` 的对象（``threading.Event``）；一旦置位
            就中止，清理临时目录并抛 :class:`LkpCancelled`，**不碰**已有
            ``pending_update``、不写 ``READY``。

    流程（严格按规格 §1 第 3–4 步）：

    1. **重新**校验（不信调用方结论）；
    2. 解到 ``%TEMP%\\lakeview_update_<pid>_*\\payload\\``，逐文件边写边算
       sha256；**任一不符立刻中止**，此时 ``pending_update`` 里一个字节都
       没写过；
    3. 写入 ``manifest.json`` / ``_update_plan.json`` / ``READY``；
    4. 整体改名为 ``pending_update``（同卷 rename，跨卷复制）。

    Raises:
        LkpError: 校验或解包复核失败（临时目录已清理，pending 保持原样）。
        OSError: 磁盘错误（同上，不留残余）。
    """
    if not isinstance(info, LkpInfo):
        raise LkpError(1, "没有可暂存的更新包")
    validate_lkp(info)

    pending = str(dest or "") or pending_dir()
    if os.path.isdir(pending) and not _is_owned(pending):
        # 不是我们写的目录：绝不覆盖（可能是别的程序/旧版本留下的东西）
        raise LkpError(
            1, "目标目录已存在且不是 Lake View 更新器创建的，为安全起见未覆盖：%s"
               % pending)

    temp_root = tempfile.mkdtemp(prefix="lakeview_update_%d_" % os.getpid())
    try:
        # ⚠️ 载荷按**安装目录相对路径平铺**在 staging 根，不再套一层 payload/：
        #    更新器（utils.updater）是按 ``_update_plan.json`` 里的相对路径去
        #    ``staging/<rel>`` 取文件的，套一层会导致每个文件都"找不到"→
        #    自动安装静默失败（2026-12-13 实测踩到）。manifest.json 里仍保留
        #    ``payload/<rel>`` 的打包形态，两者互不影响。
        payload_root = temp_root
        os.makedirs(payload_root, exist_ok=True)
        # 总字节数取自 manifest（解包前就能算，进度条不会先跳后缩）
        total_bytes = int(info.total_size or 0)
        done_bytes = 0
        _report_progress(progress, 0, total_bytes, "")
        with zipfile.ZipFile(info.path) as zf:
            for item in info.files:
                rel = check_rel_path(item.get("path"))
                member = "%s/%s" % (PAYLOAD_DIR, rel)
                target = os.path.join(payload_root, *rel.split("/"))
                parent = os.path.dirname(target)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                expected_sha = str(item.get("sha256") or "").lower()
                expected_size = int(item.get("size", 0) or 0)
                digest = hashlib.sha256()
                written = 0
                with zf.open(member) as src, open(target, "wb") as out:
                    while True:
                        _raise_if_cancelled(stop_event)
                        block = src.read(_CHUNK)
                        if not block:
                            break
                        out.write(block)
                        digest.update(block)
                        written += len(block)
                        done_bytes += len(block)
                        _report_progress(progress, done_bytes, total_bytes, rel)
                if written != expected_size:
                    raise LkpError(
                        5, "解包后 %s 的大小与清单不符（清单 %d 字节，实际 %d 字节）"
                           % (rel, expected_size, written))
                if digest.hexdigest() != expected_sha:
                    raise LkpError(
                        5, "解包后 %s 的 sha256 与清单不符（清单 %s…，实际 %s…）"
                           % (rel, expected_sha[:12], digest.hexdigest()[:12]))

        _write_json(os.path.join(temp_root, MANIFEST_NAME),
                    _manifest_payload(info))
        _write_update_plan(temp_root, info)
        _write_json(os.path.join(temp_root, READY_NAME), {
            "created_by": OWNER_TAG,
            "version": str(info.version or ""),
            "build_code": str(info.build_code or ""),
            "update_type": str(info.update_type or ""),
            "file_count": len(info.files),
            "source": os.path.basename(str(info.path or "")),
            "created_at": datetime.now().isoformat(timespec="seconds"),
        })

        if os.path.isdir(pending):
            shutil.rmtree(pending, ignore_errors=True)
            if os.path.isdir(pending):
                raise LkpError(1, "无法清理旧的待应用更新目录：%s" % pending)
        _move_tree(temp_root, pending)
        return pending
    finally:
        # 成功时 temp_root 已经被改名移走，这里只清理失败残局
        if os.path.isdir(temp_root):
            shutil.rmtree(temp_root, ignore_errors=True)


def discard_staged() -> bool:
    """清理 ``pending_update``（**只删本程序写出来的目录**）。

    Returns:
        bool: 是否真的删掉了（目录不存在 / 不是我们的目录 → False）。
    """
    pending = pending_dir()
    if not _is_owned(pending):
        return False
    shutil.rmtree(pending, ignore_errors=True)
    return not os.path.isdir(pending)


def cleanup_applied_pending() -> bool:
    """待应用更新**已经生效**（或已过时）时清掉 ``pending_update``。

    由主程序启动期调用：更新器应用完并拉起新版本后，``pending_update/`` 就
    没用了；留着会让 :func:`has_pending_update` 永远为 True，反复提示
    「有新版本待安装」。版本号仍然**高于**当前版本时不清（那种情况是真的
    还没应用，宁可留着）。

    Returns:
        bool: 是否发生了清理。
    """
    ready = read_ready()
    version = str(ready.get("version") or "").strip()
    current = current_version()
    if not version or not current:
        return False
    if not _VERSION_RE.match(version):
        return False
    if _is_newer(version, current):
        # 真的还没生效，保留
        return False
    return discard_staged()


# ── 展示 ────────────────────────────────────────────────────────────


def describe(info: LkpInfo) -> str:
    """安装器顶部一行摘要（规格 §1 安装流程第 1 步的字段都用上）。

    >>> "Lake View 1.8.2（26H14）· 功能更新 · 从 1.8.1 升级 · 1234 个文件"
    """
    version = str(info.version or "?")
    build = str(info.build_code or "").strip()
    head = "Lake View %s" % version
    if build:
        head += "（%s）" % build
    parts = [head, info.type_label()]
    current = current_version()
    if current:
        parts.append("从 %s 升级" % current)
    parts.append("%d 个文件" % info.file_count)
    return " · ".join(parts)
