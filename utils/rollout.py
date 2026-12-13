#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""灰度推送（staged rollout）与更新级别的**唯一**判定实现。

规格单一来源：``docs/更新包与服务.md`` §7.2 / §7.5。

为什么单独成模块
----------------
「某个更新这台机器看不看得见」这件事，**服务**（后台下载）与**设置页**
（列表展示 / 安装）必须给出完全一致的答案——否则会出现「列表里看得见、
服务却永远不下载」这种自相矛盾的状态。因此判定逻辑只在这里写一次，
两边都调 :func:`is_visible`。

分桶必须**稳定**
----------------
``bucket = int(sha256(machine_uid + version)[:8], 16) % 100``

* ``machine_uid`` 是 :meth:`utils.config.AppConfig.get_machine_uid` 里
  **首次生成的随机 UUID**（持久化，不是硬件指纹——不泄露设备信息）；
* 同一个 ``machine_uid + version`` 永远落同一个桶，所以同一台机器多次检查
  结果一致；不同版本各自独立分桶（不会"进了 1.9.1 的灰度就再也看不到 2.0"）。

本模块**只用标准库**，不导入 Qt：服务态（无 Qt）也要用它。
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict

__all__ = [
    "LEVEL_CRITICAL",
    "LEVEL_OPTIONAL",
    "LEVEL_BETA",
    "LEVEL_LABELS",
    "STATUS_INSTALLABLE",
    "STATUS_PENDING",
    "STATUS_UP_TO_DATE",
    "STATUS_NEEDS_NEWER",
    "machine_uid",
    "bucket",
    "rollout_of",
    "is_visible",
    "level_of",
    "level_label",
    "level_color",
    "default_checked",
    "status_of",
]

#: 更新级别（规格 §7.5）：重要 / 可选 / 测试
LEVEL_CRITICAL = "critical"
LEVEL_OPTIONAL = "optional"
LEVEL_BETA = "beta"

LEVEL_LABELS = {
    LEVEL_CRITICAL: "重要",
    LEVEL_OPTIONAL: "可选",
    LEVEL_BETA: "测试",
}
#: 列表里的颜色（重要红、可选黑灰、测试棕黄；#666666 系与设置页一致观感）
LEVEL_COLORS = {
    LEVEL_CRITICAL: "#c00000",
    LEVEL_OPTIONAL: "#444444",
    LEVEL_BETA: "#8a6d00",
}

#: 列表状态列文案（规格 §7.1）
STATUS_INSTALLABLE = "可安装"
STATUS_PENDING = "已下载待应用"
STATUS_UP_TO_DATE = "已是最新"
STATUS_NEEDS_NEWER = "需要更高程序版本"

#: rollout 缺省值（100 = 对所有人可见）
DEFAULT_ROLLOUT = 100


def machine_uid() -> str:
    """本机随机 UUID（首次生成并持久化）。配置读不到时返回空串。"""
    try:
        from utils.config import AppConfig
        return AppConfig().get_machine_uid()
    except Exception:  # noqa: BLE001 - 服务态配置不可用时按"无 uid"处理
        return ""


def bucket(uid: str, version: str) -> int:
    """稳定分桶：``int(sha256(uid + version)[:8], 16) % 100``（0–99）。"""
    text = "%s%s" % (str(uid or ""), str(version or ""))
    digest = hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()
    try:
        return int(digest[:8], 16) % 100
    except (TypeError, ValueError):  # pragma: no cover - sha256 恒为十六进制
        return 0


def rollout_of(package: Dict[str, Any]) -> int:
    """索引条目里的 ``rollout`` 百分比（1–100，缺省/非法一律 100）。"""
    raw = (package or {}).get("rollout", None)
    if raw is None or str(raw).strip() == "":
        return DEFAULT_ROLLOUT
    try:
        value = int(float(str(raw).strip().rstrip("%")))
    except (TypeError, ValueError):
        return DEFAULT_ROLLOUT
    return max(0, min(100, value))


def is_visible(package: Dict[str, Any], *, uid: str = "",
               early_access: bool = False) -> bool:
    """该更新在这台机器上是否**可见**（规格 §7.2）。

    ``visible = rollout >= 100
                or early_access
                or bucket(machine_uid, version) < rollout``

    Args:
        package: 索引条目（用 ``rollout`` 与 ``version``）。
        uid: ``machine_uid``；空串时自动取配置里的值。
        early_access: 用户勾了「当更新发布时立即获取」→ 跳过灰度。
    """
    rollout = rollout_of(package)
    if rollout >= 100:
        return True
    if early_access:
        return True
    if rollout <= 0:
        # 0% 灰度 = 谁都看不到（只对 early_access 开放，上面已处理）
        return False
    use_uid = uid or machine_uid()
    if not use_uid:
        # 没有 uid 时保守"不可见"：宁可晚一步，也不把人当小白鼠
        return False
    return bucket(use_uid, str((package or {}).get("version") or "")) < rollout


def level_of(package: Dict[str, Any]) -> str:
    """更新级别：显式 ``level`` 优先，其次按 ``type`` 推断（规格 §7.5）。"""
    raw = str((package or {}).get("level", "") or "").strip().lower()
    if raw in LEVEL_LABELS:
        return raw
    kind = str((package or {}).get("type", "") or "").strip().lower()
    if kind == "security":
        return LEVEL_CRITICAL
    return LEVEL_OPTIONAL


def level_label(level: str) -> str:
    return LEVEL_LABELS.get(str(level or "").lower(), "可选")


def level_color(level: str) -> str:
    return LEVEL_COLORS.get(str(level or "").lower(), LEVEL_COLORS[LEVEL_OPTIONAL])


def default_checked(package: Dict[str, Any]) -> bool:
    """列表默认勾选：**重要更新**才勾（规格 §7.1 / §7.5）。"""
    return level_of(package) == LEVEL_CRITICAL


def _version_key(text: str):
    """版本号 → 可比较元组（复用 update_service 的宽松解析）。"""
    try:
        from utils.update_service import parse_version_loose
        return parse_version_loose(text)
    except Exception:  # noqa: BLE001
        return None


def status_of(package: Dict[str, Any], current_version: str,
              pending_version: str = "") -> str:
    """计算列表「状态」列（规格 §7.1）。

    判断顺序：
        ① 与本地 ``pending_update`` 同版本 → 已下载待应用
        ② 带 ``min_app`` 且当前程序太低 → 需要更高程序版本
        ③ 不高于当前版本 → 已是最新
        ④ 其余 → 可安装
    """
    version = str((package or {}).get("version") or "")
    if pending_version and version and version == pending_version:
        return STATUS_PENDING
    min_app = str((package or {}).get("min_app", "") or "").strip()
    if min_app:
        cur_key = _version_key(current_version)
        need_key = _version_key(min_app)
        if cur_key is not None and need_key is not None and cur_key < need_key:
            return STATUS_NEEDS_NEWER
    cur_key = _version_key(current_version)
    pkg_key = _version_key(version)
    if cur_key is not None and pkg_key is not None and pkg_key <= cur_key:
        return STATUS_UP_TO_DATE
    return STATUS_INSTALLABLE
