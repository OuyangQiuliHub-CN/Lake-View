#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QA 离线单测：utils/auto_update.py 自动更新检查模块。

本套件覆盖需求 1~4 的全部行为约定：

  ① Release 通道有新版 → available=True，版本号解析正确
  ② Release 通道已是最新 → available=False
  ③ Beta 通道只取 prerelease，忽略正式版
  ④ Beta 通道 1.7.0-beta.1 vs 当前 1.7.0 → 不算更新（beta 低于正式版）
  ⑤ Beta 通道 当前 1.7.0-beta.1 vs 最新 1.7.0-beta.2 → 算更新
  ⑥ 版本比较边界：1.10.0 > 1.9.0、1.7.0 > 1.7.0-beta.1
  ⑦ 代理生效：传入 proxy=... 时 opener 确实带上该代理
  ⑧ 系统代理回退：不传 proxy 时读 urllib.request.getproxies()
  ⑨ 失败降级：网络异常 / 403 / 非法 JSON → available=False 且 error 非空，不抛异常
  ⑩ pick_asset 能从含空格的文件名挑出 .exe，且容忍 -Test/-Beta 后缀
  ⑪ 请求头带 User-Agent

**绝不联网**：所有 HTTP 请求都走假的 opener 替身（只回放预置 JSON），
并额外装一道"网络熔断"——把 socket.socket 换成会抛异常的假货，
万一哪条路径真的想联网，测试会立刻失败而不是偷偷访问外网。
同理，注册表相关的 urllib.request.getproxies 一律 monkeypatch 成假数据。

用法：python qa_auto_update_tests.py    （退出码 0 = 全 PASS；非 0 = 有 FAIL）
"""

import io
import json
import os
import socket
import sys
import traceback
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from utils import auto_update  # noqa: E402
from utils.auto_update import (  # noqa: E402
    CHANNEL_BETA,
    CHANNEL_RELEASE,
    UpdateInfo,
    check_for_update,
    is_newer,
    parse_version,
    pick_asset,
    resolve_proxies,
)


# ==========================================================================
# 测试替身
# ==========================================================================

class FakeResponse(io.BytesIO):
    """最小可用的 HTTP 响应替身（只需 read() 与 close()）。"""

    def __init__(self, payload, status=200):
        if isinstance(payload, (bytes, bytearray)):
            data = bytes(payload)
        else:
            data = json.dumps(payload).encode("utf-8")
        super().__init__(data)
        self.status = status
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeOpener:
    """假的 opener：记录请求、回放预置响应。

    记录的内容供测试断言：
      * ``requests``  —— 每次请求的 Request 对象（含 URL / 请求头）
      * ``proxy_handlers`` —— 被 ``add_handler`` 装上来的 ProxyHandler 列表
        （用来验证"代理确实生效"）
    """

    def __init__(self, payload=None, raw=None, error=None, status=200):
        self.payload = payload
        self.raw = raw
        self.error = error
        self.status = status
        self.requests = []
        self.proxy_handlers = []
        self.handlers = []

    # -- OpenerDirector 风格接口 -------------------------------------------
    def add_handler(self, handler):
        self.handlers.append(handler)
        if isinstance(handler, urllib.request.ProxyHandler):
            self.proxy_handlers.append(handler)

    def open(self, req, timeout=None):
        self.requests.append(req)
        self.last_timeout = timeout
        if self.error is not None:
            raise self.error
        if self.raw is not None:
            return FakeResponse(self.raw, self.status)
        return FakeResponse(self.payload, self.status)

    # -- 断言辅助 -----------------------------------------------------------
    @property
    def urls(self):
        return [r.get_full_url() for r in self.requests]

    def header_of(self, req, name):
        """取请求头（urllib 会把 User-Agent 归一化成 'User-agent'）。"""
        for key in (name, name.lower(), name.title()):
            value = req.get_header(key)
            if value:
                return value
        for key, value in req.headers.items():
            if key.lower() == name.lower():
                return value
        return None


class NetworkTripwire:
    """网络熔断器：把 socket.socket 换成会抛异常的假货。

    只要有任何代码真的想建连，测试就会立刻失败——保证本套件**绝不联网**。
    """

    def __init__(self):
        self._orig_socket = socket.socket
        self._orig_create = socket.create_connection
        self.tripped = False

    def _boom(self, *args, **kwargs):
        self.tripped = True
        raise AssertionError("测试套件禁止联网：检测到 socket 构造/连接")

    def __enter__(self):
        def fake_socket(*args, **kwargs):
            self._boom()

        socket.socket = fake_socket
        socket.create_connection = self._boom
        return self

    def __exit__(self, *exc):
        socket.socket = self._orig_socket
        socket.create_connection = self._orig_create
        return False


# ==========================================================================
# 预置的 GitHub API 假数据
# ==========================================================================

RELEASE_170 = {
    "tag_name": "v1.7.0",
    "name": "Lake View 1.7.0",
    "draft": False,
    "prerelease": False,
    "html_url": "https://github.com/OuyangQiuliHub-CN/Lake-View/releases/tag/v1.7.0",
    "body": "## 1.7.0\n首个正式发布版。",
    "published_at": "2026-12-12T10:00:00Z",
    "assets": [
        {
            "name": "Lake View_1.7.0.20261212.exe",
            "browser_download_url": "https://github.com/x/Lake%20View_1.7.0.20261212.exe",
            "size": 12345678,
        },
        {
            "name": "Lake View_1.7.0.20261212-Test.exe",
            "browser_download_url": "https://github.com/x/Lake%20View_1.7.0.20261212-Test.exe",
            "size": 12345678,
        },
        {
            "name": "checksums.txt",
            "browser_download_url": "https://github.com/x/checksums.txt",
            "size": 100,
        },
    ],
}

RELEASE_180 = {
    "tag_name": "v1.8.0",
    "name": "Lake View 1.8.0",
    "draft": False,
    "prerelease": False,
    "html_url": "https://github.com/OuyangQiuliHub-CN/Lake-View/releases/tag/v1.8.0",
    "body": "## 1.8.0\n更新内容。",
    "published_at": "2027-01-05T10:00:00Z",
    "assets": [
        {
            "name": "Lake View_1.8.0.20270105.exe",
            "browser_download_url": "https://github.com/x/Lake%20View_1.8.0.20270105.exe",
            "size": 23456789,
        },
    ],
}

BETA_170_B1 = {
    "tag_name": "v1.7.0-beta.1",
    "name": "Lake View 1.7.0-beta.1",
    "draft": False,
    "prerelease": True,
    "html_url": "https://github.com/OuyangQiuliHub-CN/Lake-View/releases/tag/v1.7.0-beta.1",
    "body": "1.7.0 的第一个测试版",
    "published_at": "2026-12-20T10:00:00Z",
    "assets": [
        {
            "name": "Lake View_1.7.0.20261220-Beta.exe",
            "browser_download_url": "https://github.com/x/Lake%20View_1.7.0.20261220-Beta.exe",
            "size": 22222222,
        },
    ],
}

BETA_170_B2 = {
    "tag_name": "v1.7.0-beta.2",
    "name": "Lake View 1.7.0-beta.2",
    "draft": False,
    "prerelease": True,
    "html_url": "https://github.com/OuyangQiuliHub-CN/Lake-View/releases/tag/v1.7.0-beta.2",
    "body": "1.7.0 的第二个测试版",
    "published_at": "2026-12-25T10:00:00Z",
    "assets": [
        {
            "name": "Lake View_1.7.0.20261225-Beta.exe",
            "browser_download_url": "https://github.com/x/Lake%20View_1.7.0.20261225-Beta.exe",
            "size": 23232323,
        },
    ],
}

#: 1.8.0 的测试版（版本线比正式版 1.7.0 新，用于验证 Beta 通道"只取 prerelease"）
BETA_180_B1 = {
    "tag_name": "v1.8.0-beta.1",
    "name": "Lake View 1.8.0-beta.1",
    "draft": False,
    "prerelease": True,
    "html_url": "https://github.com/OuyangQiuliHub-CN/Lake-View/releases/tag/v1.8.0-beta.1",
    "body": "1.8.0 的第一个测试版",
    "published_at": "2027-01-01T10:00:00Z",
    "assets": [
        {
            "name": "Lake View_1.8.0.20270101-Beta.exe",
            "browser_download_url": "https://github.com/x/Lake%20View_1.8.0.20270101-Beta.exe",
            "size": 24444444,
        },
    ],
}


# ==========================================================================
# 断言小工具
# ==========================================================================

class Results:
    """收集每个用例的 PASS/FAIL。"""

    def __init__(self):
        self.items = []

    def check(self, name, condition, detail=""):
        ok = bool(condition)
        self.items.append((name, ok))
        print("[%s] %s" % ("PASS" if ok else "FAIL", name))
        if detail:
            for line in str(detail).splitlines():
                print("        " + line)
        print("")
        return ok

    def summary(self):
        total = len(self.items)
        passed = sum(1 for _, ok in self.items if ok)
        print("=" * 60)
        print("结果: %d/%d PASS" % (passed, total))
        if passed != total:
            print("失败用例:")
            for name, ok in self.items:
                if not ok:
                    print("  - " + name)
        return 0 if passed == total else 1


def section(title):
    print("-" * 60)
    print(title)
    print("-" * 60)


class patched:
    """极简 monkeypatch：把模块属性临时换掉，退出时还原。"""

    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.had = hasattr(obj, name)
        self.old = getattr(obj, name, None)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *exc):
        if self.had:
            setattr(self.obj, self.name, self.old)
        else:
            try:
                delattr(self.obj, self.name)
            except Exception:
                pass
        return False


# ==========================================================================
# 各个测试用例
# ==========================================================================

def test_release_channel_has_update(res):
    section("用例 1  Release 通道：有新版本 -> available=True")

    opener = FakeOpener(payload=RELEASE_180)
    info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)

    res.check("1.1 available 为 True", info.available is True,
              "available=%r error=%r" % (info.available, info.error))
    res.check("1.2 latest_version 解析为 1.8.0", info.latest_version == "1.8.0",
              "latest_version=%r" % (info.latest_version,))
    res.check("1.3 current_version 回显为 1.7.0", info.current_version == "1.7.0",
              "current_version=%r" % (info.current_version,))
    res.check("1.4 channel 为 release", info.channel == CHANNEL_RELEASE,
              "channel=%r" % (info.channel,))
    res.check("1.5 is_prerelease 为 False", info.is_prerelease is False,
              "is_prerelease=%r" % (info.is_prerelease,))
    res.check("1.6 download_url 是 release 页面",
              info.download_url == RELEASE_180["html_url"],
              "download_url=%r" % (info.download_url,))
    res.check("1.7 assets 已整理成 name/url/size",
              bool(info.assets) and set(info.assets[0]) == {"name", "url", "size"},
              "assets[0]=%r" % (info.assets[0] if info.assets else None,))
    res.check("1.8 notes 是 release body", "1.8.0" in (info.notes or ""),
              "notes=%r" % (info.notes,))
    res.check("1.9 published_at 已带出",
              info.published_at == RELEASE_180["published_at"],
              "published_at=%r" % (info.published_at,))
    res.check("1.10 error 为空", info.error == "", "error=%r" % (info.error,))
    res.check("1.11 命中 releases/latest 端点",
              opener.urls == [auto_update.API_LATEST_URL],
              "urls=%r" % (opener.urls,))


def test_release_channel_up_to_date(res):
    section("用例 2  Release 通道：已是最新 -> available=False")

    opener = FakeOpener(payload=RELEASE_170)
    info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)

    res.check("2.1 available 为 False", info.available is False,
              "available=%r" % (info.available,))
    res.check("2.2 latest_version 为 1.7.0", info.latest_version == "1.7.0",
              "latest_version=%r" % (info.latest_version,))
    res.check("2.3 error 为空（不是失败）", info.error == "",
              "error=%r" % (info.error,))
    res.check("2.4 download_url 仍然可用", bool(info.download_url),
              "download_url=%r" % (info.download_url,))


def test_beta_channel_picks_prerelease(res):
    section("用例 3  Beta 通道：只取 prerelease，忽略正式版")

    # 列表里同时有正式版 1.7.0 和预发布版，Beta 通道必须只认预发布版
    opener = FakeOpener(payload=[BETA_180_B1, BETA_170_B2, RELEASE_170])
    info = check_for_update("1.7.0", CHANNEL_BETA, opener=opener)

    res.check("3.1 命中 releases 列表端点",
              opener.urls == [auto_update.API_RELEASES_URL],
              "urls=%r" % (opener.urls,))
    res.check("3.2 拿到的是列表里第一个 prerelease（1.8.0-beta.1）",
              info.latest_full_version == "1.8.0-beta.1",
              "latest_full_version=%r tag=%r"
              % (info.latest_full_version, info.tag_name))
    res.check("3.3 忽略同列表里的正式版 1.7.0",
              info.latest_version != "1.7.0",
              "latest_version=%r" % (info.latest_version,))
    res.check("3.4 is_prerelease 为 True", info.is_prerelease is True,
              "is_prerelease=%r" % (info.is_prerelease,))
    res.check("3.5 channel 为 beta", info.channel == CHANNEL_BETA,
              "channel=%r" % (info.channel,))
    res.check("3.6 available 为 True（1.8.0-beta.1 > 1.7.0）",
              info.available is True,
              "available=%r error=%r" % (info.available, info.error))
    res.check("3.7 tag 形如 v1.8.0-beta.1（v 前缀被容忍）",
              info.tag_name == "v1.8.0-beta.1", "tag_name=%r" % (info.tag_name,))


def test_beta_below_release_is_not_update(res):
    section("用例 4  Beta 通道：1.7.0-beta.1 vs 当前 1.7.0 -> 不算更新")

    opener = FakeOpener(payload=[BETA_170_B1, RELEASE_170])
    info = check_for_update("1.7.0", CHANNEL_BETA, opener=opener)

    res.check("4.1 拿到的确实是 1.7.0-beta.1 那一版",
              info.latest_full_version == "1.7.0-beta.1",
              "latest_full_version=%r" % (info.latest_full_version,))
    res.check("4.2 available 为 False（beta 低于同号正式版）",
              info.available is False,
              "available=%r" % (info.available,))
    res.check("4.3 error 为空", info.error == "", "error=%r" % (info.error,))
    res.check("4.4 直接比较也一致：1.7.0-beta.1 < 1.7.0",
              is_newer("1.7.0", "1.7.0-beta.1") is True
              and is_newer("1.7.0-beta.1", "1.7.0") is False)


def test_beta_upgrade_is_update(res):
    section("用例 5  Beta 通道：当前 1.7.0-beta.1 vs 最新 1.7.0-beta.2 -> 算更新")

    opener = FakeOpener(payload=[BETA_170_B2, BETA_170_B1, RELEASE_170])
    info = check_for_update("1.7.0-beta.1", CHANNEL_BETA, opener=opener)

    res.check("5.1 available 为 True", info.available is True,
              "available=%r error=%r" % (info.available, info.error))
    res.check("5.2 latest_full_version 为 1.7.0-beta.2",
              info.latest_full_version == "1.7.0-beta.2",
              "latest_full_version=%r" % (info.latest_full_version,))
    res.check("5.3 latest_version 去掉了 beta 后缀",
              info.latest_version == "1.7.0",
              "latest_version=%r" % (info.latest_version,))
    res.check("5.4 current_version 保留了 beta 后缀",
              info.current_version == "1.7.0-beta.1",
              "current_version=%r" % (info.current_version,))
    res.check("5.5 同号 beta.2 > beta.1",
              is_newer("1.7.0-beta.2", "1.7.0-beta.1") is True)
    res.check("5.6 同号 beta.1 < beta.2（顺序敏感，不是字符串比较）",
              is_newer("1.7.0-beta.1", "1.7.0-beta.2") is False)


def test_version_comparison_edges(res):
    section("用例 6  版本比较边界")

    res.check("6.1 1.10.0 > 1.9.0（数值比较，不是字符串）",
              is_newer("1.10.0", "1.9.0") is True)
    res.check("6.2 1.9.0 < 1.10.0",
              is_newer("1.9.0", "1.10.0") is False)
    res.check("6.3 1.7.0 > 1.7.0-beta.1",
              is_newer("1.7.0", "1.7.0-beta.1") is True)
    res.check("6.4 1.7.0-beta.1 < 1.7.0",
              is_newer("1.7.0-beta.1", "1.7.0") is False)
    res.check("6.5 相同版本不算更新",
              is_newer("1.7.0", "1.7.0") is False)
    res.check("6.6 1.7.1 > 1.7.0",
              is_newer("1.7.1", "1.7.0") is True)
    res.check("6.7 v 前缀不影响解析",
              parse_version("v1.7.0") == parse_version("1.7.0"))
    res.check("6.8 构建号被忽略（1.7.0.20261212 == 1.7.0）",
              parse_version("1.7.0.20261212") == parse_version("1.7.0"))
    res.check("6.9 parse_version 返回可比较元组",
              isinstance(parse_version("1.7.0"), tuple)
              and parse_version("1.7.0") > parse_version("1.7.0-beta.1"))
    res.check("6.10 非法版本号不抛异常（is_newer 返回 False）",
              is_newer("garbage", "1.7.0") is False)


def test_proxy_applied(res):
    section("用例 7  代理生效：传入 proxy 时 opener 确实带上该代理")

    proxy = "http://127.0.0.1:7890"
    opener = FakeOpener(payload=RELEASE_180)
    info = check_for_update("1.7.0", CHANNEL_RELEASE, proxy=proxy, opener=opener)

    res.check("7.1 检查仍然成功（代理不影响功能）", info.available is True,
              "available=%r error=%r" % (info.available, info.error))
    res.check("7.2 opener 上被装上了 ProxyHandler",
              len(opener.proxy_handlers) == 1,
              "proxy_handlers=%d" % len(opener.proxy_handlers))
    if opener.proxy_handlers:
        proxies = opener.proxy_handlers[0].proxies
        res.check("7.3 ProxyHandler 里带着用户填的代理",
                  proxies.get("http") == proxy and proxies.get("https") == proxy,
                  "proxies=%r" % (proxies,))

    # 不注入 opener 时，内部构造的 opener 同样必须带上代理
    built = auto_update.build_opener(resolve_proxies(proxy))
    handlers = [h for h in built.handlers if isinstance(h, urllib.request.ProxyHandler)]
    res.check("7.4 内部构造的 opener 也带上了代理",
              len(handlers) == 1
              and handlers[0].proxies.get("https") == proxy,
              "handlers=%r" % ([h.proxies for h in handlers],))

    # https 代理写法同样支持
    res.check("7.5 https:// 代理写法被接受",
              resolve_proxies("https://proxy.corp:8443").get("https")
              == "https://proxy.corp:8443")
    # 无 scheme 的写法会被补上 http://
    res.check("7.6 缺少 scheme 时补 http://",
              resolve_proxies("127.0.0.1:1081").get("http")
              == "http://127.0.0.1:1081")


def test_socks5_rejected(res):
    section("用例 7b  SOCKS5 代理被明确拒绝（不抛异常）")

    for socks in ("socks5://127.0.0.1:1080", "socks5h://127.0.0.1:1080"):
        opener = FakeOpener(payload=RELEASE_180)
        info = check_for_update("1.7.0", CHANNEL_RELEASE, proxy=socks, opener=opener)
        res.check("7b.1 %s -> available=False 且 error 非空" % socks,
                  info.available is False and bool(info.error),
                  "available=%r error=%r" % (info.available, info.error))
        res.check("7b.2 %s 的提示文案明确" % socks,
                  "SOCKS5" in (info.error or ""),
                  "error=%r" % (info.error,))
        res.check("7b.3 %s 时没有真的发请求" % socks,
                  not opener.requests, "requests=%d" % len(opener.requests))


def test_system_proxy_fallback(res):
    section("用例 8  系统代理回退：不传 proxy 时读 urllib.request.getproxies()")

    fake_system = {"http": "http://sysproxy.corp:3128",
                   "https": "http://sysproxy.corp:3128"}

    with patched(urllib.request, "getproxies", lambda: dict(fake_system)):
        opener = FakeOpener(payload=RELEASE_180)
        info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)

        res.check("8.1 检查成功", info.available is True,
                  "available=%r error=%r" % (info.available, info.error))
        res.check("8.2 opener 上了 ProxyHandler",
                  len(opener.proxy_handlers) == 1,
                  "proxy_handlers=%d" % len(opener.proxy_handlers))
        if opener.proxy_handlers:
            proxies = opener.proxy_handlers[0].proxies
            res.check("8.3 用的是系统代理地址",
                      proxies.get("http") == fake_system["http"]
                      and proxies.get("https") == fake_system["https"],
                      "proxies=%r" % (proxies,))

    # 系统代理是 SOCKS5 时也要明确报错
    with patched(urllib.request, "getproxies",
                 lambda: {"https": "socks5://127.0.0.1:1080"}):
        opener = FakeOpener(payload=RELEASE_180)
        info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)
        res.check("8.4 系统代理是 SOCKS5 -> 明确报错且不请求",
                  info.available is False and "SOCKS5" in (info.error or "")
                  and not opener.requests,
                  "error=%r requests=%d" % (info.error, len(opener.requests)))

    # 系统里没有代理时直连，且不会带上任何实际代理地址
    with patched(urllib.request, "getproxies", lambda: {}):
        opener = FakeOpener(payload=RELEASE_180)
        info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)
        proxies = opener.proxy_handlers[0].proxies if opener.proxy_handlers else None
        res.check("8.5 无系统代理 -> 直连且检查成功",
                  info.available is True and proxies == {},
                  "available=%r proxies=%r"
                  % (info.available, proxies))
        res.check("8.6 无系统代理时 ProxyHandler 不会设置 *_open 钩子（真正直连）",
                  not hasattr(opener.proxy_handlers[0], "http_open")
                  if opener.proxy_handlers else True)


def test_failure_degradation(res):
    section("用例 9  失败降级：网络异常 / 403 / 非法 JSON 都不抛异常")

    # 9.1 网络不可达
    opener = FakeOpener(error=urllib.error.URLError("Name or service not known"))
    try:
        info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)
        ok = info.available is False and bool(info.error)
        detail = "available=%r error=%r" % (info.available, info.error)
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "抛异常了: %r" % (exc,)
    res.check("9.1 网络不可达 -> available=False 且 error 非空，不抛异常", ok, detail)

    # 9.2 HTTP 403（GitHub 限流）
    opener = FakeOpener(error=urllib.error.HTTPError(
        auto_update.API_LATEST_URL, 403, "rate limit exceeded", None, None))
    try:
        info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)
        ok = info.available is False and bool(info.error)
        detail = "available=%r error=%r" % (info.available, info.error)
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "抛异常了: %r" % (exc,)
    res.check("9.2 HTTP 403 -> available=False 且 error 非空，不抛异常", ok, detail)

    # 9.3 非法 JSON
    opener = FakeOpener(raw=b"<<not json at all>>")
    try:
        info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)
        ok = info.available is False and bool(info.error)
        detail = "available=%r error=%r" % (info.available, info.error)
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "抛异常了: %r" % (exc,)
    res.check("9.3 非法 JSON -> available=False 且 error 非空，不抛异常", ok, detail)

    # 9.4 超时
    opener = FakeOpener(error=TimeoutError("timed out"))
    try:
        info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)
        ok = info.available is False and bool(info.error)
        detail = "available=%r error=%r" % (info.available, info.error)
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "抛异常了: %r" % (exc,)
    res.check("9.4 超时 -> available=False 且 error 非空，不抛异常", ok, detail)

    # 9.5 代理认证失败（407）
    opener = FakeOpener(error=urllib.error.HTTPError(
        auto_update.API_LATEST_URL, 407, "Proxy Authentication Required", None, None))
    try:
        info = check_for_update("1.7.0", CHANNEL_RELEASE,
                                proxy="http://user:bad@127.0.0.1:7890", opener=opener)
        ok = info.available is False and bool(info.error)
        detail = "available=%r error=%r" % (info.available, info.error)
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "抛异常了: %r" % (exc,)
    res.check("9.5 代理认证失败(407) -> 静默降级，不抛异常", ok, detail)

    # 9.6 空响应体
    opener = FakeOpener(raw=b"")
    try:
        info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)
        ok = info.available is False and bool(info.error)
        detail = "available=%r error=%r" % (info.available, info.error)
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "抛异常了: %r" % (exc,)
    res.check("9.6 空响应 -> available=False 且 error 非空，不抛异常", ok, detail)

    # 9.7 当前版本号无法解析
    opener = FakeOpener(payload=RELEASE_180)
    try:
        info = check_for_update("", CHANNEL_RELEASE, opener=opener)
        ok = info.available is False and bool(info.error)
        detail = "available=%r error=%r" % (info.available, info.error)
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "抛异常了: %r" % (exc,)
    res.check("9.7 版本号非法 -> 静默降级，不抛异常", ok, detail)

    # 9.8 未知通道
    opener = FakeOpener(payload=RELEASE_180)
    try:
        info = check_for_update("1.7.0", "nightly", opener=opener)
        ok = info.available is False and bool(info.error)
        detail = "available=%r error=%r" % (info.available, info.error)
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "抛异常了: %r" % (exc,)
    res.check("9.8 未知通道 -> 静默降级，不抛异常", ok, detail)


def test_pick_asset(res):
    section("用例 10  pick_asset：含空格的文件名 + -Test/-Beta 后缀")

    info = UpdateInfo(available=True, channel=CHANNEL_RELEASE,
                       assets=list(RELEASE_170["assets"]))
    asset = pick_asset(info, ".exe")
    res.check("10.1 从含空格的文件名里挑出 .exe",
              asset is not None and asset["name"] == "Lake View_1.7.0.20261212.exe",
              "asset=%r" % (asset,))
    res.check("10.2 不会挑中 checksums.txt",
              asset is not None and asset["name"].endswith(".exe"))

    # 只有 -Test 包时也要能挑出来（容忍后缀）
    test_only = UpdateInfo(available=True, channel=CHANNEL_RELEASE,
                            assets=[RELEASE_170["assets"][1]])
    asset = pick_asset(test_only, ".exe")
    res.check("10.3 只有 -Test 包时也能挑出 .exe",
              asset is not None and asset["name"].endswith("-Test.exe"),
              "asset=%r" % (asset,))

    # Beta 通道优先 -Beta 包
    beta_info = UpdateInfo(available=True, channel=CHANNEL_BETA,
                           assets=[RELEASE_170["assets"][0],
                                   BETA_170_B2["assets"][0]])
    asset = pick_asset(beta_info, ".exe")
    res.check("10.4 Beta 通道优先 -Beta 包",
              asset is not None and asset["name"].endswith("-Beta.exe"),
              "asset=%r" % (asset,))

    # 大小写不敏感
    upper = UpdateInfo(available=True, channel=CHANNEL_RELEASE,
                       assets=[{"name": "Lake View_1.7.0.20261212.EXE", "url": "u", "size": 1}])
    res.check("10.5 后缀匹配忽略大小写",
              pick_asset(upper, ".exe") is not None)

    # 没有 .exe 时返回 None
    res.check("10.6 没有匹配后缀时返回 None",
              pick_asset(UpdateInfo(assets=[{"name": "a.zip", "url": "u", "size": 1}]),
                         ".exe") is None)
    # 空 assets
    res.check("10.7 assets 为空时返回 None",
              pick_asset(UpdateInfo(assets=[]), ".exe") is None)
    # 自定义后缀
    res.check("10.8 支持自定义后缀",
              pick_asset(UpdateInfo(assets=[{"name": "a.txt", "url": "u", "size": 1}]),
                         ".txt") is not None)


def test_user_agent_header(res):
    section("用例 11  请求头带 User-Agent（GitHub API 强制要求）")

    opener = FakeOpener(payload=RELEASE_180)
    check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)

    res.check("11.1 确实发了一次请求", len(opener.requests) == 1,
              "requests=%d" % len(opener.requests))
    if opener.requests:
        req = opener.requests[0]
        ua = opener.header_of(req, "User-Agent")
        res.check("11.2 请求头里带上了 User-Agent",
                  bool(ua) and "LakeView" in ua,
                  "User-Agent=%r" % (ua,))
        res.check("11.3 Accept 头是 GitHub JSON",
                  opener.header_of(req, "Accept") == "application/vnd.github+json",
                  "Accept=%r" % (opener.header_of(req, "Accept"),))
        res.check("11.4 请求方法是 GET", req.get_method() == "GET",
                  "method=%r" % (req.get_method(),))
        res.check("11.5 请求 URL 指向 api.github.com",
                  req.get_full_url().startswith("https://api.github.com/"),
                  "url=%r" % (req.get_full_url(),))


def test_broken_opener_never_raises(res):
    section("用例 12  兜底：任何情况下都不抛异常")

    class ExplodingOpener:
        def open(self, req, timeout=None):
            raise RuntimeError("boom")

    class NoneOpener:
        def open(self, req, timeout=None):
            return None

    class BadPayloadOpener:
        def open(self, req, timeout=None):
            return FakeResponse([1, 2, 3])  # 列表而不是 release 对象

    cases = [
        ("抛 RuntimeError", ExplodingOpener()),
        ("返回 None", NoneOpener()),
        ("返回列表 payload", BadPayloadOpener()),
    ]
    for label, opener in cases:
        try:
            info = check_for_update("1.7.0", CHANNEL_RELEASE, opener=opener)
            ok = isinstance(info, UpdateInfo) and info.available is False
            detail = "available=%r error=%r" % (info.available, info.error)
        except Exception as exc:  # noqa: BLE001
            ok = False
            detail = "抛异常了: %r\n%s" % (exc, traceback.format_exc())
        res.check("12 %s -> 返回 UpdateInfo 且 available=False" % label, ok, detail)


# ==========================================================================
# 入口
# ==========================================================================

def main():
    print("QA 离线单测：utils/auto_update.py")
    print("（本套件装好了网络熔断器，绝不联网）\n")

    res = Results()
    with NetworkTripwire():
        test_release_channel_has_update(res)
        test_release_channel_up_to_date(res)
        test_beta_channel_picks_prerelease(res)
        test_beta_below_release_is_not_update(res)
        test_beta_upgrade_is_update(res)
        test_version_comparison_edges(res)
        test_proxy_applied(res)
        test_socks5_rejected(res)
        test_system_proxy_fallback(res)
        test_failure_degradation(res)
        test_pick_asset(res)
        test_user_agent_header(res)
        test_broken_opener_never_raises(res)

    return res.summary()


if __name__ == "__main__":
    sys.exit(main())
