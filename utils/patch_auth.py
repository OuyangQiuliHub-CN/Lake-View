#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补丁仓库认证：为**私有仓库** Lake-View-Patches 的请求附加只读 token。

## 为什么需要

`.lkp` 放在私有仓库（用户要求「不能公开」），GitHub 私有 Release 资产
**必须带 Authorization 头**才能下载。客户端（主程序 / `Lvus` 服务）用内置的
**只读 token** 取包。

## token 从哪来（关键设计）

**绝不写进 Git**：`utils/_patch_token.py` 由 `build.py` 在打包时从环境变量
``LAKEVIEW_PATCH_TOKEN`` 注入，并列入 `.gitignore`。这样主仓库公开的源码里
没有凭证，只有构建产物 exe 内有（可被提取，这是用户已知并接受的代价）。

运行时优先级：
    1. ``utils/_patch_token.TOKEN``（构建注入）
    2. 环境变量 ``LAKEVIEW_PATCH_TOKEN``（开发/调试）
    3. 空 → 不加头（公开仓库场景，或未配置时由调用方给出可读错误）
"""
from __future__ import annotations

import os

#: 私有补丁仓库的 URL 前缀（只有这些请求需要认证）
PRIVATE_PATCH_PREFIX = "github.com/OuyangQiuliHub-CN/Lake-View-Patches"

_CACHE = {"token": None}


def patch_token() -> str:
    """取只读 token（构建注入 > 环境变量 > 空串）。"""
    if _CACHE["token"] is not None:
        return _CACHE["token"]
    token = ""
    try:
        from utils._patch_token import TOKEN as _T  # type: ignore
        token = str(_T or "").strip()
    except Exception:  # noqa: BLE001 - 未注入时正常
        token = ""
    if not token:
        token = str(os.environ.get("LAKEVIEW_PATCH_TOKEN", "") or "").strip()
    _CACHE["token"] = token
    return token


def needs_auth(url: str) -> bool:
    return PRIVATE_PATCH_PREFIX.lower() in str(url or "").lower()


def auth_headers(url: str) -> dict:
    """该 URL 需要的请求头（无需认证时返回空 dict）。"""
    if not needs_auth(url):
        return {}
    token = patch_token()
    return {"Authorization": "Bearer " + token} if token else {}


def open_url(opener, url: str, timeout: float = 30.0):
    """用 opener 打开 URL，并在需要时附加认证头。

    接受任何有 ``open(request_or_url, timeout=)`` 的对象（urllib opener 或
    测试替身）。为兼容替身，先尝试构造 ``Request``；替身若只接受字符串，
    退回直接传 URL（此时替身自行忽略 headers）。
    """
    headers = auth_headers(url)
    if not headers:
        return opener.open(url, timeout=timeout)
    try:
        import urllib.request
        request = urllib.request.Request(url, headers=headers, method="GET")
        return opener.open(request, timeout=timeout)
    except TypeError:
        return opener.open(url, timeout=timeout)
