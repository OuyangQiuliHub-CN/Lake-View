#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按配置构建网络 opener：直连 / HTTP(S) 代理 / SOCKS4 / SOCKS5。

## 为什么单独一个模块

检查更新、语言包下载、差异更新下载**三条链路**都要走代理，之前各自
``build_opener(ProxyHandler(...))``，只支持 HTTP/HTTPS。现在统一到这里：

* **未启用代理** → 直连（``build_opener()``），并**不读系统代理**——用户
  勾选才有代理，避免"明明没设却被系统代理拦掉"；
* **HTTP / HTTPS** → 标准 ``ProxyHandler``；
* **SOCKS4 / SOCKS5** → ``PySocks`` 的 ``SocksiPyHandler``（PySocks 自带的
  urllib handler，不用自己 patch socket）。SOCKS 协议本身不支持 `https://`
  目标内的 TLS 终止，但 handler 会在隧道里正常协商 TLS。

## 依赖

``PySocks``（纯 Python，无编译）。未安装时 SOCKS 请求返回明确错误，
不影响直连/HTTP 代理。
"""
from __future__ import annotations

from typing import Optional, Tuple

PROXY_TYPES = ("http", "socks5", "socks4")

#: 类型显示名（设置页下拉用）
PROXY_TYPE_LABELS = {
    "http": "HTTP / HTTPS",
    "socks5": "SOCKS5",
    "socks4": "SOCKS4",
}


def parse_proxy_url(url: str) -> Optional[Tuple[str, str, int, str, str]]:
    """把 ``scheme://[user:pass@]host:port`` 拆成 ``(scheme, host, port, user, pw)``。

    解析失败返回 ``None``（调用方回退直连，不要把整条链路卡死）。
    """
    text = str(url or "").strip()
    if not text:
        return None
    try:
        from urllib.parse import unquote, urlsplit
        parsed = urlsplit(text if "://" in text else ("http://" + text))
        host = parsed.hostname or ""
        if not host:
            return None
        port = parsed.port or (1080 if parsed.scheme.lower().startswith("socks") else 8080)
        user = unquote(parsed.username or "")
        password = unquote(parsed.password or "")
        return (parsed.scheme.lower() or "http", host, int(port), user, password)
    except Exception:  # noqa: BLE001
        return None


def build_opener(proxy_url: str = "", proxy_type: str = "http",
                 user: str = "", password: str = "",
                 verify_socks: bool = False):
    """构建 urllib opener。

    Args:
        proxy_url: 代理地址，空串 = 直连。
        proxy_type: ``http`` / ``socks5`` / ``socks4``（大小写不敏感）。
        user / password: SOCKS 认证；HTTP 代理的认证仍可写进 URL。
        verify_socks: 为 True 时强制检查 PySocks 是否可用（测试用）。

    Returns:
        ``OpenerDirector``。SOCKS 依赖缺失时抛 ``RuntimeError``（调用方转成
        可读的错误信息），**绝不**静默直连——否则用户以为走了代理。
    """
    import urllib.request

    kind = str(proxy_type or "http").strip().lower()
    if kind not in PROXY_TYPES:
        kind = "http"
    url = str(proxy_url or "").strip()
    parsed = parse_proxy_url(url)
    if not parsed:
        # 直连：显式空 ProxyHandler，**不继承系统代理**（用户勾选才有）
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))

    scheme, host, port, url_user, url_pass = parsed
    user = str(user or "") or url_user
    password = str(password or "") or url_pass

    if kind in ("socks4", "socks5"):
        try:
            import socks  # PySocks
            from sockshandler import SocksiPyHandler
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "SOCKS 代理需要 PySocks，当前环境不可用：%r" % (exc,)) from exc
        proxy_kind = socks.SOCKS5 if kind == "socks5" else socks.SOCKS4
        try:
            if user:
                handler = SocksiPyHandler(proxy_kind, host, port,
                                          username=user, password=password)
            else:
                handler = SocksiPyHandler(proxy_kind, host, port)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("SOCKS 代理初始化失败：%r" % (exc,)) from exc
        return urllib.request.build_opener(handler)

    # HTTP / HTTPS 代理：ProxyHandler 统一给 http/https
    entry = url if "://" in url else ("http://" + url)
    if user and "@" not in entry.split("://", 1)[-1]:
        # URL 里没写认证时补上（与既有「username/password 留空即不叠加」一致）
        scheme_part, rest = entry.split("://", 1)
        from urllib.parse import quote
        entry = "%s://%s:%s@%s" % (scheme_part, quote(user, safe=""),
                                   quote(password, safe=""), rest)
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": entry, "https": entry}))


def describe(proxy_url: str, proxy_type: str) -> str:
    """给日志/界面用的一行描述（**不暴露密码**）。"""
    parsed = parse_proxy_url(proxy_url)
    if not parsed:
        return "直连"
    _scheme, host, port, user, _pw = parsed
    label = PROXY_TYPE_LABELS.get(str(proxy_type or "http").lower(), proxy_type)
    return "%s · %s:%d%s" % (label, host, port, ("（认证）" if user else ""))
