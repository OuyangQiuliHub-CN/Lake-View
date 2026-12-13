#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""版本与月标记规则（2026-12-13 用户定义，**自 `27H1` 起启用**）。

## 旧规则（26Hxx 阶段，现行）

    VERSION       = 1.8.2         三段时间，主版本.次版本.修订
    MAJOR_VERSION = 26H12         年(26) + 月(12)

## 新规则（自 `27H1` 启用）

    MAJOR_VERSION = 27H1          H 前 = 年，H 后 = **月**（1–12）
    VERSION       = 27.1.5        年.月.**该月第几次发布**

用户原话：「2027 年 1 月第 5 次更新就是 27H1 27.1.5」。
即同一月份内**每次发布递增第三段**，而不是像旧规则那样只改 1.8.x 的修订号。

## 为什么单独一个模块

`utils/version.py` 是打包/安装器读取的**单一真源**（iss 也对齐它）。规则切换
必须**一次完成、可回溯**：这里给出判定与生成函数，`version.py` 在 27H1 上线时
直接写成新结构，历史版本无需回溯改名。

## 判定「是否已切换到新规则」

`VERSION` 第一段为两位年份（如 ``27``）且 `MAJOR_VERSION` 形如 ``YYHMM`` 即新结构；
``1.x.y`` 一律按旧结构处理。这保证 1.8.x 与 27.x 可以共存于同一份检查逻辑中。
"""
from __future__ import annotations

import os
import re

#: 新规则起始月（此前的版本号沿用 1.x.y）
NEW_RULE_START = "27H1"

#: 月份内发布次数的计数文件（相对项目根）
COUNTER_FILE = os.path.join("patches", "release_counter.json")


def is_new_rule(version: str, build_code: str) -> bool:
    """当前版本串是否已切到新规则。"""
    return bool(re.match(r"^\d{2}\.\d{1,2}\.\d+$", str(version or "").strip())) \
        and bool(re.match(r"^\d{2}H(?:1[0-2]|[1-9])$", str(build_code or "").strip()))


def build_code_for(year: int, month: int) -> str:
    """生成月标记：``27`` + ``1`` → ``27H1``。"""
    if not 1 <= int(month) <= 12:
        raise ValueError("月份必须在 1–12：%r" % (month,))
    return "%02dH%d" % (int(year) % 100, int(month))


def next_sequence(root: str, year: int, month: int) -> int:
    """读/写该月的发布次数，返回**本次**应使用的序号（从 1 开始）。

    计数落在 ``patches/release_counter.json``（随仓库提交，便于审计）。
    只增加不重置：同月第 5 次发布 → 返回 5。
    """
    import json
    key = "%02d.%d" % (int(year) % 100, int(month))
    path = os.path.join(root, COUNTER_FILE)
    data = {}
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh) or {}
    except Exception:  # noqa: BLE001
        data = {}
    seq = int(data.get(key, 0)) + 1
    data[key] = seq
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception:  # noqa: BLE001 - 写失败不阻断构建
        pass
    return seq


def format_version(year: int, month: int, seq: int) -> str:
    """新规则版本串：``27.1.5``。"""
    if not 1 <= int(month) <= 12:
        raise ValueError("月份必须在 1–12：%r" % (month,))
    return "%02d.%d.%d" % (int(year) % 100, int(month), int(seq))
