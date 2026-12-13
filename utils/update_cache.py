#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""更新日志缓存：发现新版本时把 Release notes 落盘，离线也能看到新版本说明。

## 为什么需要缓存

「发现新版本」窗口拿到的 ``UpdateInfo.notes`` 是 Release body（含构建号头 +
更新日志）。用户点「确定」去更新后，程序重启为新版本——**新版本的说明应当
仍在本地可见**，不能要求用户再联网查一次。所以发现更新时就把 notes 写进
``~/.lake_view/update_cache/<版本>.md``，更新完成后设置页直接读它。

## 版本号做文件名

``<版本>.md`` 文件名本身就是索引：更新成功后 ``VERSION`` 变化，自然读到
新版本的缓存；旧缓存留着无害（KB 级），也便于对比两版改了什么。
"""
from __future__ import annotations

import os
import re
from typing import Optional

MAX_NOTES_BYTES = 256 * 1024

_VERSION_RE = re.compile(r"^\d+(\.\d+)*(?:-[0-9A-Za-z.\-]+)?$")


def cache_dir() -> str:
    """缓存目录（跟随配置文件位置，便于测试隔离）。"""
    try:
        from utils.config import config_dir  # type: ignore[attr-defined]
        base = config_dir()
    except Exception:  # noqa: BLE001 - 老结构没有该函数时退回默认
        base = os.path.join(os.path.expanduser("~"), ".lake_view")
    return os.path.join(base, "update_cache")


def _safe_version(version: str) -> str:
    """只接受形如 ``1.8.2`` / ``1.9.0-beta.1`` 的版本号，防止路径穿越。"""
    text = str(version or "").strip()
    return text if text and _VERSION_RE.match(text) else ""


def save_notes(version: str, notes: str) -> bool:
    """把某版本的更新日志写入缓存（失败返回 False，绝不抛异常）。"""
    name = _safe_version(version)
    text = str(notes or "")
    if not name or not text.strip():
        return False
    if len(text.encode("utf-8", "ignore")) > MAX_NOTES_BYTES:
        text = text[: MAX_NOTES_BYTES // 4] + "\n…（过长已截断）"
    try:
        folder = cache_dir()
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, "%s.md" % name)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, target)
        return True
    except Exception:  # noqa: BLE001 - 缓存是增强功能，失败不影响主流程
        return False


def load_notes(version: str) -> str:
    """读某版本的缓存日志；没有就返回空串。"""
    name = _safe_version(version)
    if not name:
        return ""
    try:
        path = os.path.join(cache_dir(), "%s.md" % name)
        if not os.path.isfile(path):
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except Exception:  # noqa: BLE001
        return ""


def cached_versions() -> list:
    """已缓存的版本号（按版本号降序，供调试/诊断用）。"""
    try:
        names = [n[:-3] for n in os.listdir(cache_dir())
                 if n.endswith(".md") and _safe_version(n[:-3])]
    except Exception:  # noqa: BLE001
        return []

    def _key(v: str):
        return [int(p) for p in re.findall(r"\d+", v)]

    return sorted(names, key=_key, reverse=True)
