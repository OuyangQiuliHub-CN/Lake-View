#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub 加速节点（检查更新与下载共用的镜像链）。

## 为什么需要

国内直连 ``api.github.com`` / ``github.com`` / ``objects.githubusercontent.com``
经常超时或被阻断（本机实测过：直连 github.com:443 2.6 秒后失败）。主程序
不能要求用户先配代理才能更新，所以内置一组公共镜像作为**兜底**：

* 直连**永远排第一**——有代理/网络正常时不该绕路；
* 镜像只在直连失败后按顺序尝试，任何一个成功即停；
* 镜像不可用时**绝不影响**「已是最新」这类正常结果（失败即跳过）。

## 只改写「可代理」的 URL

公共镜像基本只代理 `github.com` 的 release 下载与 `raw.githubusercontent.com`；
``api.github.com`` 有的支持有的不支持，所以 **API 也会尝试**，失败就跳过。
其它域名（自建服务器、任意 http 源）不做改写。

## 用户可覆盖

``config.github_mirrors``（列表）优先于内置默认；留空列表 = 只用直连。
"""
from __future__ import annotations

from typing import Iterable, List, Optional

#: 镜像前缀（拼接在原始 URL 前）。空串代表直连。
#: ⚠️ 2026-12-13 实测（本机 + 代理）：ghproxy.net 与 mirror.ghproxy.com 已
#:    返回 000（不可用），gh-proxy.com / ghfast.top 正常。只保留实测可用的。
DEFAULT_MIRRORS = (
    "",
    "https://gh-proxy.com/",
    "https://ghfast.top/",
)

#: 允许被镜像改写的域名（其余原样直连）
_MIRRORABLE_HOSTS = (
    "github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "api.github.com",
    "codeload.github.com",
)


def is_mirrorable(url: str) -> bool:
    """该 URL 是否值得尝试镜像。"""
    text = str(url or "")
    if not text.startswith(("http://", "https://")):
        return False
    rest = text.split("://", 1)[1]
    host = rest.split("/", 1)[0].split("@")[-1].split(":")[0].lower()
    return any(host == h or host.endswith("." + h) for h in _MIRRORABLE_HOSTS)


def rewrite(url: str, mirror: str) -> str:
    """把 URL 拼到镜像前缀后；镜像为空则原样返回。"""
    base = str(mirror or "").rstrip("/")
    if not base:
        return url
    return "%s/%s" % (base, url)


def get_mirrors(configured: Optional[Iterable[str]] = None) -> List[str]:
    """返回候选镜像列表（含开头空串 = 直连）。

    Args:
        configured: 用户配置；``None`` 用内置默认。传入空列表表示**只用直连**。
    """
    if configured is None:
        return list(DEFAULT_MIRRORS)
    seen = []
    for item in configured:
        text = str(item or "").strip()
        if text not in seen:
            seen.append(text)
    if "" not in seen:
        seen.insert(0, "")
    return seen


def candidates(url: str, mirrors: Optional[Iterable[str]] = None) -> List[str]:
    """按「直连 + 各镜像」生成候选 URL（不可镜像的只返回原地址）。"""
    if not is_mirrorable(url):
        return [url]
    out: List[str] = []
    for mirror in get_mirrors(mirrors):
        candidate = rewrite(url, mirror)
        if candidate not in out:
            out.append(candidate)
    return out
