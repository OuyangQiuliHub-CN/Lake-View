#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把网络异常翻译成用户能读懂的简体中文短句。

## 为什么需要

2026-12-14 用户截图：设置 → 更新里状态行直接显示

```
检查失败：读取补丁索引失败：URLError(ConnectionResetError(10054,
'远程主机强迫关闭了一个现有的连接。', None, 10054, None))
```

`%r`/`%s` 对 `URLError` 会带出嵌套元组与 WinSock 错误号——对用户零信息量。
这里按异常链归一成人话，保留**可操作**的建议（检查网络 / 代理 / 稍后重试）。

## 返回约定

返回**不含**"检查失败："前缀的纯原因句，由调用方拼前缀。无法归类时退回
异常的最内层 `str`（截断 120 字），绝不再次展开元组。
"""
from __future__ import annotations

import socket
from typing import Optional

#: WinSock / 常见 errno → 人话
_ERRNO_HINTS = {
    10054: "网络连接被中断（可能被代理或防火墙拦截）",
    10053: "网络连接被本机中断",
    10060: "连接超时",
    10061: "目标服务器拒绝连接",
    104: "网络连接被重置",
    110: "连接超时",
    111: "目标服务器拒绝连接",
}


def _root(exc: BaseException) -> BaseException:
    """沿 ``__cause__`` / ``reason`` 找到最内层异常。"""
    seen = set()
    node = exc
    while True:
        if id(node) in seen:
            return node
        seen.add(id(node))
        nxt = getattr(node, "__cause__", None) or getattr(node, "reason", None)
        if isinstance(nxt, BaseException):
            node = nxt
            continue
        return node


def describe_net_error(exc: BaseException) -> str:
    """异常 → 简体中文原因句（不含前缀）。"""
    if exc is None:
        return "未知错误"
    text = str(exc or "")

    # HTTP 状态码（urllib.error.HTTPError 自带 code）
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        if code == 404:
            return "服务器上没有这个文件（可能尚未发布或地址已变更）"
        if code == 403:
            return "服务器拒绝访问（HTTP 403，可能认证或限流）"
        if code == 429:
            return "请求过于频繁被限流（HTTP 429），请稍后重试"
        if 500 <= code < 600:
            return "服务器暂时不可用（HTTP %d），请稍后重试" % code
        return "服务器返回 HTTP %d" % code

    root = _root(exc)
    errno = getattr(root, "errno", None) or getattr(exc, "errno", None)
    if isinstance(errno, int) and errno in _ERRNO_HINTS:
        hint = _ERRNO_HINTS[errno]
    else:
        hint = ""

    if isinstance(root, (ConnectionResetError, ConnectionAbortedError)) or "10054" in text:
        hint = hint or "网络连接被中断（可能被代理或防火墙拦截）"
    elif isinstance(root, (socket.timeout, TimeoutError)) or "timed out" in text.lower():
        hint = hint or "连接超时"
    elif isinstance(root, ConnectionRefusedError) or "10061" in text:
        hint = hint or "目标服务器拒绝连接"
    elif "CERTIFICATE" in text.upper() or "SSL" in text.upper() or "TLS" in text.upper():
        hint = hint or "HTTPS 握手失败（证书或代理解密问题）"
    elif "getaddrinfo" in text or "Name or service not known" in text:
        hint = hint or "无法解析服务器地址（DNS 失败）"

    if hint:
        return hint + "，请检查网络或代理设置后重试"

    # 兜底：取最内层异常的一句话，去掉元组/类名噪音
    inner = str(root or exc).strip()
    if "(" in inner and "None" in inner:
        inner = inner.split("(", 1)[0]
    inner = inner.replace("\n", " ").strip()
    return (inner[:120] + "…") if len(inner) > 120 else (inner or "未知错误")
