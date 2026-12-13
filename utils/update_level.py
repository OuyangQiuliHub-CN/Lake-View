#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""更新分级：重要 / 可选 / 测试（用户 2026-12-13 定义）。

| 级别 | 语义 | 行为 |
|---|---|---|
| ``critical`` 重要更新 | 修安全问题、致命缺陷 | **立即安装**：服务下载完就置 `urgent`，主程序退出时优先应用 |
| ``optional`` 可选更新 | 功能改进、非必须 | **用户可选**：只提示，不催；后续版本会合并进来，减少重启次数 |
| ``beta`` 测试更新 | 仅 beta 频道 | **只有 `update_channel == "beta"` 的用户**收到 |

与 **更新类型**（feature / quality / security，用于文件名与展示）是**两个维度**：
类型说明"改了什么"，级别决定"要不要立刻装"。

默认推导（未显式指定时）：
    安全 / 质量  → critical
    功能         → optional
    beta 频道    → beta（覆盖上面两项）
"""
from __future__ import annotations

UPGRADE_CRITICAL = "critical"
UPGRADE_OPTIONAL = "optional"
UPGRADE_BETA = "beta"

LEVELS = (UPGRADE_CRITICAL, UPGRADE_OPTIONAL, UPGRADE_BETA)

#: 级别 → 产品语言（界面展示）
LEVEL_LABELS = {
    UPGRADE_CRITICAL: "重要更新",
    UPGRADE_OPTIONAL: "可选更新",
    UPGRADE_BETA: "测试更新",
}

#: 类型 → 默认级别
_TYPE_TO_LEVEL = {
    "security": UPGRADE_CRITICAL,
    "quality": UPGRADE_CRITICAL,
    "feature": UPGRADE_OPTIONAL,
    "hotfix": UPGRADE_CRITICAL,
    "supplement": UPGRADE_OPTIONAL,
}


def normalize_level(value: str) -> str:
    """把任意输入归一到合法级别；非法返回空串。"""
    text = str(value or "").strip().lower()
    return text if text in LEVELS else ""


def level_for(update_type: str, channel: str = "release") -> str:
    """按类型与频道推导级别（显式级别优先由调用方处理）。"""
    if str(channel or "").strip().lower() == "beta":
        return UPGRADE_BETA
    return _TYPE_TO_LEVEL.get(str(update_type or "").strip().lower(), UPGRADE_OPTIONAL)


def label_for(level: str) -> str:
    return LEVEL_LABELS.get(normalize_level(level), "可选更新")


def is_urgent(level: str) -> bool:
    """是否需要"退出即应用"（重要更新）。"""
    return normalize_level(level) == UPGRADE_CRITICAL
