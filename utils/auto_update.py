#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动更新检查（GitHub Releases，Release / Beta 双通道 + 代理支持）。

用途
----
从 GitHub Releases API 查询本项目是否存在比当前版本更新的发布版本，并把结果
整理成一个**不依赖 Qt、不依赖第三方库**的纯标准库模块，供 GUI 菜单
「检查更新」调用。

本模块只负责「查清楚有没有新版」，**不负责下载、更不负责运行安装包**
（下载与安装交给浏览器与用户的显式确认）。

两个通道的语义与 tag 规则
--------------------------
本项目自 **1.7.0** 起采用 Release / Beta 双通道发布：

* :data:`CHANNEL_RELEASE`（正式通道）
  - 只认**正式版**：GitHub API 上 ``prerelease == false`` 的 release。
  - 请求 ``https://api.github.com/repos/OuyangQiuliHub-CN/Lake-View/releases/latest``
    （该端点本身只返回最新的非预发布、非草稿 release）。
  - tag 形如 ``v1.7.0``（允许省略 ``v``，即 ``1.7.0``）。

* :data:`CHANNEL_BETA`（测试通道）
  - 只认**预发布版**：``prerelease == true`` 的 release。
  - 请求 ``https://api.github.com/repos/OuyangQiuliHub-CN/Lake-View/releases``
    列表端点，取其中**第一个** ``prerelease == true``（且非草稿）的条目
    ——GitHub 按发布时间倒序返回，第一个即为最新预发布版。
  - tag 形如 ``v1.7.0-beta.1`` / ``v1.7.0-beta.2``（允许省略 ``v``）。

版本号比较遵循 **PEP 440 语义**：预发布版本**低于**同号正式版，即
``1.7.0-beta.1 < 1.7.0``；数字段按**数值**比较（``1.10.0 > 1.9.0``），
绝不是字符串比较。tag 里第 4 段及以后的数字（例如安装包名里的
``1.7.0.20261212``）按**构建号**忽略。

代理支持范围
------------
* **支持** ``http://`` 与 ``https://`` 代理（含带认证的
  ``http://user:pw@host:port``）。
* **不传 proxy 时自动读取系统代理设置**：调用 ``urllib.request.getproxies()``。
  在 Windows 上该调用会读取注册表（**只读**，不写不改），因此在公司/校园网
  后无法直连 GitHub 的用户可以只配置系统代理而不必单独填。
* **暂不支持 SOCKS5**：``socks5://`` / ``socks5h://`` 会被明确拒绝，返回
  ``UpdateInfo(available=False, error="暂不支持 SOCKS5 代理（需系统级代理或 HTTP 代理）")``。
  原因：标准库 ``urllib`` 原生只支持 HTTP 代理，SOCKS5 需要额外的 SOCKS
  握手实现（PySocks 之类）；而本项目**不允许引入新依赖**（安装包体积与
  依赖清单都要保持精简），因此选择**明确报错并降级**，而不是让用户面对
  一个含糊的连接超时。系统代理若被配置为 SOCKS5 亦同。
* 代理连接失败、认证失败等同样走下面的「静默降级」路径。

失败一律静默降级、绝不抛异常（设计约定）
----------------------------------------
:func:`check_for_update` 位于**程序启动流程**上：用户点「检查更新」时，
任何网络异常都不应该让主界面崩掉或弹出一堆调用栈。因此本模块的契约是：

* **网络不可达、HTTP 403（限流）/ 404、超时、代理认证失败、JSON 解析失败、
  返回结构异常……全部静默降级**：返回
  ``UpdateInfo(available=False, error="…")``，``error`` 里给出人话原因，
  **绝不向外抛异常**。
* 同理，:func:`check_for_update` 的**任何**一条失败路径都不会抛出，
  调用方只需要读 ``info.available`` 与 ``info.error`` 两个字段即可。

测试约定
--------
本模块的所有 HTTP 访问都通过可注入的 ``opener`` 完成
（``urllib.request.OpenerDirector`` 风格对象，只需有 ``.open(req, timeout=)``），
因此单元测试可以用假 opener 完全**离线**验证行为，不碰真实网络与注册表。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "CHANNEL_RELEASE",
    "CHANNEL_BETA",
    "CHANNELS",
    "REPO_OWNER",
    "REPO_NAME",
    "API_RELEASES_URL",
    "API_LATEST_URL",
    "USER_AGENT",
    "DEFAULT_TIMEOUT",
    "SOCKS5_UNSUPPORTED_ERROR",
    "ProxyUnsupportedError",
    "UpdateInfo",
    "parse_version",
    "is_newer",
    "pick_asset",
    "resolve_proxies",
    "build_opener",
    "check_for_update",
]


# --------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------

#: 正式通道：只认非预发布版本
CHANNEL_RELEASE = "release"
#: 测试通道：只认预发布版本
CHANNEL_BETA = "beta"
#: 全部合法通道
CHANNELS = (CHANNEL_RELEASE, CHANNEL_BETA)

REPO_OWNER = "OuyangQiuliHub-CN"
REPO_NAME = "Lake-View"

#: Releases 列表端点（Beta 通道用）
API_RELEASES_URL = "https://api.github.com/repos/%s/%s/releases" % (REPO_OWNER, REPO_NAME)
#: 最新正式版端点（Release 通道用）
API_LATEST_URL = API_RELEASES_URL + "/latest"

#: GitHub API 强制要求带 User-Agent，否则返回 403
USER_AGENT = "LakeView-UpdateCheck/1.7.0 (+https://github.com/%s/%s)" % (REPO_OWNER, REPO_NAME)
_ACCEPT = "application/vnd.github+json"

#: 默认超时（秒）
DEFAULT_TIMEOUT = 10.0

#: SOCKS5 代理的统一提示文案
SOCKS5_UNSUPPORTED_ERROR = "暂不支持 SOCKS5 代理（需系统级代理或 HTTP 代理）"

#: 预发布标签的严重程度排序（数值越大越接近正式版）
_PRERELEASE_STAGE = {
    "dev": 0,
    "a": 1,
    "alpha": 1,
    "b": 2,
    "beta": 2,
    "pre": 3,
    "preview": 3,
    "rc": 4,
    "c": 4,
}
#: 正式版的 stage（必须大于任何预发布标签）
_FINAL_STAGE = 5

#: 从自由文本（如 release 标题）里抠版本号的正则
_VERSION_IN_TEXT = re.compile(
    r"v?(\d+(?:\.\d+)*(?:-[A-Za-z]+[._-]?\d*)?)", re.IGNORECASE)


class ProxyUnsupportedError(Exception):
    """代理协议不受支持（目前只有 SOCKS5 会触发）。"""


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------

@dataclass
class UpdateInfo:
    """一次「检查更新」的结果。

    字段语义与 :func:`check_for_update` 的返回值一一对应；``error`` 为空串
    表示检查过程本身没有出错（``available=False`` 可能只是因为已是最新）。
    """

    #: 是否有比当前版本更新的版本
    available: bool = False
    #: 当前版本（不含 build 号；预发布后缀会保留）
    current_version: str = ""
    #: 最新版本（不含 build 号 / 不含 beta 后缀），如 ``1.7.0``
    latest_version: str = ""
    #: 通道：``release`` | ``beta``
    channel: str = CHANNEL_RELEASE
    #: 最新版本是否为预发布版
    is_prerelease: bool = False
    #: 该 release 的浏览器下载页 URL
    download_url: str = ""
    #: 附件列表：[{"name": ..., "url": ..., "size": ...}]
    assets: List[Dict[str, Any]] = field(default_factory=list)
    #: release notes（markdown 原文）
    notes: str = ""
    #: 发布时间（ISO 8601 字符串）
    published_at: str = ""
    #: 检查失败时的原因；成功时为空串
    error: str = ""

    # ---- 以下为补充字段（供 GUI 展示用，均有默认值，不影响上面的契约）----
    #: 最新版本的完整形式（含 beta 后缀），如 ``1.7.0-beta.2``
    latest_full_version: str = ""
    #: 远端 release 的原始 tag，如 ``v1.7.0-beta.2``
    tag_name: str = ""


# --------------------------------------------------------------------------
# 版本号
# --------------------------------------------------------------------------

def parse_version(v: str) -> Tuple[int, int, int, int, int]:
    """把版本号字符串解析成**可比较**的元组。

    支持的写法：``1.7.0`` / ``v1.7.0`` / ``1.7`` / ``1.7.0-beta.1`` /
    ``v1.7.0-beta.2`` / ``1.7.0-rc.1``，以及 ``1.7.0+build20261212``
    （``+`` 之后的构建元数据被忽略）。

    返回元组固定为 ``(major, minor, patch, stage, stage_num)``：

    * ``major/minor/patch``：数字段，不足补 0；**第 4 段及以后视为构建号忽略**
      （安装包名 ``Lake View_1.7.0.20261212.exe`` 里的 ``20261212`` 即构建号）。
    * ``stage``：正式版为 ``5``；预发布按标签排序
      （dev < alpha < beta < rc < 正式版），因此
      ``1.7.0-beta.1 < 1.7.0``（PEP 440 语义）。
    * ``stage_num``：预发布序号，如 ``beta.2`` 的 ``2``；正式版为 ``0``。

    Raises:
        ValueError: 版本号无法解析（例如空串或没有数字段）。
    """
    text = _clean_version_string(v)
    if not text:
        raise ValueError("版本号为空")

    # 拆掉预发布后缀
    core = text
    pre = ""
    if "-" in core:
        core, _, pre = core.partition("-")
    elif "_" in core:
        core, _, pre = core.partition("_")
    core = core.strip()

    if not pre and "." in core:
        # "1.7.0.test" 这种点分后缀
        parts = core.split(".")
        digits: List[str] = []
        for part in parts:
            if part.isdigit():
                digits.append(part)
            else:
                pre = ".".join(parts[len(digits):])
                break
        core = ".".join(digits)

    if not core or not re.match(r"^\d", core):
        raise ValueError("无法解析版本号: %r" % (v,))

    values: List[int] = []
    for part in core.split(".")[:3]:
        if not part.isdigit():
            raise ValueError("无法解析版本号: %r" % (v,))
        values.append(int(part))
    while len(values) < 3:
        values.append(0)

    if pre:
        match = re.match(r"^([A-Za-z]+)[._-]?(\d+)?$", pre.strip())
        if not match:
            # 无法识别的后缀：按 beta 处理，但仍然是预发布（低于正式版）
            stage, stage_num = _PRERELEASE_STAGE["beta"], 0
        else:
            label = match.group(1).lower()
            stage = _PRERELEASE_STAGE.get(label, _PRERELEASE_STAGE["beta"])
            stage_num = int(match.group(2)) if match.group(2) else 0
    else:
        stage, stage_num = _FINAL_STAGE, 0

    return (values[0], values[1], values[2], stage, stage_num)


def is_newer(latest: str, current: str) -> bool:
    """``latest`` 是否比 ``current`` 新。

    语义与 :func:`parse_version` 一致：数字段按数值比较，
    预发布版本低于同号正式版（``1.7.0-beta.1 < 1.7.0``）。
    任一版本号无法解析时返回 ``False``（保守：宁可说"没有更新"，
    也不要把用户送去装一个版本不对的包）。
    """
    try:
        return parse_version(latest) > parse_version(current)
    except (ValueError, TypeError):
        return False


def _clean_version_string(value: Any) -> str:
    """清洗版本号：去空白、去 ``v`` 前缀、去 ``+构建元数据``、去 build 尾巴。"""
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    parts = text.split()
    if parts:
        text = parts[0]
    if text[:1] in ("v", "V") and text[1:2].isdigit():
        text = text[1:]
    if "+" in text:
        text = text.split("+", 1)[0]
    return text.strip()


def _base_version(text: str) -> str:
    """取版本号里的数字段部分（去掉 beta 之类后缀）：``1.7.0-beta.2`` -> ``1.7.0``。"""
    core = str(text or "").strip()
    for sep in ("-", "_"):
        if sep in core:
            core = core.split(sep, 1)[0]
            break
    core = core.split("+", 1)[0]
    return core.strip()


# --------------------------------------------------------------------------
# 代理
# --------------------------------------------------------------------------

def _scheme_of(url: str) -> str:
    """取 URL 的 scheme（没有 ``://`` 时按 ``http`` 处理）。"""
    text = str(url or "").strip()
    if "://" in text:
        return text.split("://", 1)[0].lower()
    return "http"


def _is_socks(url: str) -> bool:
    """判断 URL 是否是 SOCKS 代理。"""
    return _scheme_of(url).startswith("socks")


def _with_scheme(url: str) -> str:
    """补全缺失的 scheme（Windows 注册表里的代理常常写成 ``1.2.3.4:7890``）。"""
    text = str(url or "").strip()
    if not text:
        return text
    if "://" in text:
        return text
    return "http://" + text


def resolve_proxies(proxy: str = "") -> Dict[str, str]:
    """把用户传入的/系统的代理设置解析成 ``urllib.request.ProxyHandler`` 用的映射。

    Args:
        proxy: 用户显式填写的代理地址；空串表示"使用系统代理设置"。

    Returns:
        ``{"http": ..., "https": ...}`` 形式的映射；空 dict 表示直连。

    Raises:
        ProxyUnsupportedError: 代理是 SOCKS5（标准库不支持）。
    """
    text = str(proxy or "").strip()
    if text:
        if _is_socks(text):
            raise ProxyUnsupportedError(SOCKS5_UNSUPPORTED_ERROR)
        url = _with_scheme(text)
        return {"http": url, "https": url}

    # 系统代理（Windows 上会读注册表，只读）
    try:
        system = urllib.request.getproxies() or {}
    except Exception:  # noqa: BLE001 - 读系统代理失败不应影响检查
        system = {}
    resolved: Dict[str, str] = {}
    for scheme, url in system.items():
        name = str(scheme).lower()
        value = str(url or "").strip()
        if not value:
            continue
        if name in ("http", "https"):
            if _is_socks(value):
                raise ProxyUnsupportedError(SOCKS5_UNSUPPORTED_ERROR)
            resolved[name] = _with_scheme(value)
        # 其它 scheme（如 'socks'、'ftp'、'no'、'all'）一律忽略：
        # 本模块只访问 https://api.github.com。
    return resolved


def build_opener(proxies: Optional[Dict[str, str]] = None) -> urllib.request.OpenerDirector:
    """按给定的代理映射构造 opener。

    显式传入 :class:`urllib.request.ProxyHandler` 很重要：``build_opener()``
    默认会塞一个"自动读环境变量"的 ProxyHandler，显式传入可以保证真正生效的
    就是我们解析出来的那套代理（包括"直连"这种空字典的情况）。
    """
    handler = urllib.request.ProxyHandler(dict(proxies or {}))
    return urllib.request.build_opener(handler)


def _remove_handler(opener: Any, handler: Any) -> None:
    """把一个 handler 从 opener 的各个查找表里摘掉（尽力而为）。"""
    try:
        opener.handlers.remove(handler)
    except Exception:  # noqa: BLE001
        pass
    for attr in ("handle_open", "process_request", "process_response"):
        lookup = getattr(opener, attr, None)
        if not isinstance(lookup, dict):
            continue
        for kind, handlers in list(lookup.items()):
            if isinstance(handlers, list) and handler in handlers:
                try:
                    handlers.remove(handler)
                except Exception:  # noqa: BLE001
                    pass


def _apply_proxy(opener: Any, proxies: Dict[str, str]) -> None:
    """把代理设置挂到 opener 上（尽力而为，失败不报错）。

    实现要点：

    * 先摘掉 opener 上**原有的** ProxyHandler——否则它（可能读的是环境变量
      或注册表）会排在我们的 handler 前面先命中，导致用户填的代理不生效；
    * 再装上我们自己的 ProxyHandler，并保证它排在 ``handle_open`` 的最前面
      （``ProxyHandler.handler_order == 100``，本来就比 HTTP/HTTPSHandler 靠前，
      这里再兜一次底）。

    替身 opener（例如测试用的假 opener）只要提供 ``add_handler()`` 即可，
    它就能记录到我们装上去的 ProxyHandler，从而验证"代理确实生效"。
    """
    try:
        handler = urllib.request.ProxyHandler(dict(proxies or {}))
    except Exception:  # noqa: BLE001
        return
    try:
        existing = [h for h in list(getattr(opener, "handlers", []) or [])
                    if isinstance(h, urllib.request.ProxyHandler)]
    except Exception:  # noqa: BLE001
        existing = []
    for old in existing:
        _remove_handler(opener, old)
    try:
        opener.add_handler(handler)
    except Exception:  # noqa: BLE001 - 替身 opener 可能不支持 add_handler
        return
    for kind in ("http", "https"):
        try:
            handlers = opener.handle_open.get(kind)
        except Exception:  # noqa: BLE001
            handlers = None
        if isinstance(handlers, list) and handler in handlers:
            try:
                handlers.remove(handler)
                handlers.insert(0, handler)
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------
# 结果整理
# --------------------------------------------------------------------------

def _extract_version(payload: Dict[str, Any]) -> str:
    """从 release payload 里取出版本号（优先 tag_name，其次标题里的版本号）。"""
    tag = _clean_version_string(payload.get("tag_name"))
    if tag:
        return tag
    name = str(payload.get("name") or "")
    match = _VERSION_IN_TEXT.search(name)
    if match:
        return _clean_version_string(match.group(1))
    return ""


def _extract_assets(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把 GitHub 的 assets 结构整理成 ``[{"name","url","size"}]``。"""
    result: List[Dict[str, Any]] = []
    raw = payload.get("assets")
    if not isinstance(raw, list):
        return result
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        url = str(item.get("browser_download_url") or item.get("url") or "")
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        result.append({"name": name, "url": url, "size": size})
    return result


def _build_info(payload: Dict[str, Any], channel: str,
                current_version: str) -> UpdateInfo:
    """把一个 release payload 转成 :class:`UpdateInfo`。"""
    full_version = _extract_version(payload)
    info = UpdateInfo(
        available=False,
        current_version=_clean_version_string(current_version),
        latest_version=_base_version(full_version),
        channel=channel,
        is_prerelease=bool(payload.get("prerelease")),
        download_url=str(payload.get("html_url") or ""),
        assets=_extract_assets(payload),
        notes=str(payload.get("body") or ""),
        published_at=str(payload.get("published_at") or ""),
        error="",
        latest_full_version=full_version,
        tag_name=str(payload.get("tag_name") or ""),
    )
    if full_version:
        # 比较用**完整版本号**（含 beta 后缀），否则 1.7.0-beta.1 会被
        # 误判成"低于 1.7.0"或"高于 1.7.0"。
        info.available = is_newer(full_version, current_version)
    return info


def _pick_release(payload: Any, channel: str) -> Optional[Dict[str, Any]]:
    """从 API 返回体里挑出本通道对应的 release。

    * Release 通道：单个 dict（``/releases/latest``）；若它带 ``prerelease``
      标记则视为不符合通道要求，返回 ``None``。
    * Beta 通道：列表，取**第一个** ``prerelease == true`` 且非草稿的条目。
    """
    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, dict):
                continue
            if item.get("draft"):
                continue
            if channel == CHANNEL_BETA and bool(item.get("prerelease")):
                return item
            if channel == CHANNEL_RELEASE and not bool(item.get("prerelease")):
                return item
        return None
    if isinstance(payload, dict):
        if payload.get("draft"):
            return None
        if channel == CHANNEL_RELEASE and bool(payload.get("prerelease")):
            return None
        if channel == CHANNEL_BETA and not bool(payload.get("prerelease")):
            return None
        return payload
    return None


def pick_asset(info: UpdateInfo, suffix: str = ".exe") -> Optional[Dict[str, Any]]:
    """从 :attr:`UpdateInfo.assets` 里挑出安装包。

    挑选规则（依次比较）：

    1. 文件名以 ``suffix`` 结尾（**忽略大小写**）——安装包名含空格
       （``Lake View_1.7.0.20261212.exe``）不影响匹配；
    2. 文件名以 ``Lake View`` 开头（项目自己的安装包优先）；
    3. 通道标签匹配：正式通道优先**不带** ``-Test`` / ``-Beta`` 的包；
       测试通道优先带 ``-Beta`` 的包；
    4. 体积更大者优先。

    ``-Test`` / ``-Beta`` 后缀都能被容忍：即使只有带后缀的包，
    依然会被选中（不会因为后缀而返回 ``None``）。

    Args:
        info: 检查结果。
        suffix: 期望的文件后缀，默认 ``.exe``。

    Returns:
        命中的 asset 字典（``{"name","url","size"}``）；没有则返回 ``None``。
    """
    assets = getattr(info, "assets", None) or []
    if not isinstance(assets, list):
        return None
    wanted = str(suffix or "").lower()

    candidates: List[Dict[str, Any]] = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        if not name:
            continue
        if wanted and not name.lower().endswith(wanted):
            continue
        candidates.append(asset)
    if not candidates:
        return None

    channel = str(getattr(info, "channel", CHANNEL_RELEASE) or CHANNEL_RELEASE)

    def _score(asset: Dict[str, Any]) -> Tuple[int, int, int]:
        name = str(asset.get("name") or "")
        low = name.lower()
        is_product = 0 if low.replace(" ", "").startswith("lakeview") else 1
        if channel == CHANNEL_BETA:
            tag_rank = 0 if "-beta" in low else 1
        else:
            tag_rank = 0 if ("-test" not in low and "-beta" not in low) else 1
        try:
            size = int(asset.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        return (is_product, tag_rank, -size)

    candidates.sort(key=_score)
    return candidates[0]


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def _error_info(message: str, current_version: str, channel: str) -> UpdateInfo:
    """构造"检查失败"的结果（绝不抛异常的那条路径）。"""
    return UpdateInfo(
        available=False,
        current_version=_clean_version_string(current_version),
        latest_version="",
        channel=channel,
        is_prerelease=False,
        download_url="",
        assets=[],
        notes="",
        published_at="",
        error=str(message or "检查更新失败"),
    )


def _no_release_info(current_version: str, channel: str) -> UpdateInfo:
    """构造"检查成功但本通道没有任何 release"的结果。"""
    return UpdateInfo(
        available=False,
        current_version=_clean_version_string(current_version),
        latest_version="",
        channel=channel,
        is_prerelease=(channel == CHANNEL_BETA),
        download_url="",
        assets=[],
        notes="",
        published_at="",
        error="",
    )


def _open_with_mirrors(opener, url: str, headers: dict, timeout: float,
                       mirrors=None):
    """按「直连 + 镜像」顺序打开 URL，返回第一个成功的响应。

    规则（来自实测）：
      * **404 直接抛**——仓库/版本不存在是确定性结果，试镜像没有意义；
      * 403/5xx/连接错误**继续试下一个**：公共镜像对 API 的支持不一致
        （实测 ghfast.top 对 api.github.com 返回 403，gh-proxy.com 返回 200）；
      * 全部失败时抛**最后一个**异常，由调用方按原逻辑分类提示。
    """
    from utils.net_mirror import candidates as _candidates
    last = None
    tried = 0
    for candidate in _candidates(url, mirrors):
        tried += 1
        request = urllib.request.Request(candidate, headers=headers, method="GET")
        try:
            return opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise
            last = exc
        except Exception as exc:  # noqa: BLE001 - 连接失败/超时都换下一个
            last = exc
    if last is not None:
        raise last
    raise urllib.error.URLError("没有可用的候选地址（%d 个）" % tried)


def check_for_update(current_version: str,
                     channel: str = CHANNEL_RELEASE,
                     *,
                     proxy: str = "",
                     timeout: float = DEFAULT_TIMEOUT,
                     opener: Any = None) -> UpdateInfo:
    """检查是否存在比 ``current_version`` 更新的版本。

    Args:
        current_version: 当前版本号，如 ``1.7.0`` / ``1.7.0-beta.1``
            （可带 ``v`` 前缀；构建号会被忽略）。
        channel: :data:`CHANNEL_RELEASE`（正式）或 :data:`CHANNEL_BETA`（测试）。
        proxy: 代理地址，如 ``http://127.0.0.1:7890``；空串表示读取系统
            代理设置。``socks5://`` 会被明确拒绝（返回 error，不抛异常）。
        timeout: 单次请求超时（秒）。
        opener: 可注入的 opener（``urllib.request.OpenerDirector`` 风格，
            只需 ``.open(req, timeout=)``）。**测试用假 opener 即可完全离线**；
            不传时本函数自行构造（带代理 handler）。

    Returns:
        UpdateInfo: 检查结果。**任何失败都只是 ``available=False`` + 非空
        ``error``，本函数绝不抛异常**（它位于启动流程上）。
    """
    chan = str(channel or CHANNEL_RELEASE).strip().lower()
    if chan not in CHANNELS:
        return _error_info("未知的更新通道：%r" % (channel,),
                           current_version, str(channel or CHANNEL_RELEASE))

    # 1) 代理解析（失败也要降级成 error，而不是抛异常）
    try:
        proxies = resolve_proxies(proxy)
    except ProxyUnsupportedError as exc:
        return _error_info(str(exc), current_version, chan)
    except Exception as exc:  # noqa: BLE001 - 任何代理异常都降级
        return _error_info("代理设置不可用：%r" % (exc,), current_version, chan)

    # 2) 当前版本号必须能解析，否则无法判断"有没有更新"
    try:
        parse_version(current_version)
    except (ValueError, TypeError) as exc:
        return _error_info("当前版本号无法解析：%s" % (exc,), current_version, chan)

    # 3) 构造 / 复用 opener
    if opener is None:
        try:
            # SOCKS4/5 走 PySocks 的 urllib handler；HTTP/HTTPS 仍用原逻辑
            try:
                from utils.config import AppConfig as _Cfg
                _cfg = _Cfg()
                _kind = _cfg.get_update_proxy_type()
                if _kind in ("socks4", "socks5") and _cfg.get_update_proxy().strip():
                    from utils.proxy import build_opener as _build_proxy_opener
                    opener = _build_proxy_opener(
                        _cfg.get_update_proxy(), _kind,
                        _cfg.get_update_proxy_user(), _cfg.get_update_proxy_password())
                else:
                    opener = build_opener(proxies)
            except Exception:
                opener = build_opener(proxies)
        except Exception as exc:  # noqa: BLE001
            return _error_info("无法初始化网络请求：%r" % (exc,), current_version, chan)
    else:
        _apply_proxy(opener, proxies)

    url = API_LATEST_URL if chan == CHANNEL_RELEASE else API_RELEASES_URL
    # 4) 发起请求：直连失败自动尝试内置加速节点（用户可在设置里覆盖）
    #    —— 任何异常都在这里被吃掉
    response = None
    try:
        try:
            from utils.config import AppConfig as _Cfg
            _mirrors = _Cfg().get_github_mirrors()
        except Exception:  # noqa: BLE001 - 读不到就用内置默认
            _mirrors = None
        response = _open_with_mirrors(
            opener, url, {"User-Agent": USER_AGENT, "Accept": _ACCEPT},
            timeout, _mirrors)
        raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = exc.read()
            if body:
                payload = json.loads(body.decode("utf-8", "replace"))
                detail = str(payload.get("message") or "")
        except Exception:  # noqa: BLE001 - 错误体解析失败不影响提示
            detail = ""
        if exc.code == 403:
            message = "GitHub API 返回 HTTP 403（可能是请求过于频繁被限流）"
        elif exc.code == 404:
            message = "GitHub API 返回 HTTP 404（仓库名不正确，或尚未发布任何版本）"
        else:
            message = "GitHub API 返回 HTTP %s" % (exc.code,)
        if detail:
            message += "：%s" % (detail,)
        return _error_info(message, current_version, chan)
    except urllib.error.URLError as exc:
        return _error_info("网络不可达或被阻断：%s" % (exc.reason,), current_version, chan)
    except TimeoutError:
        return _error_info("检查更新超时（%.0f 秒）" % (timeout,), current_version, chan)
    except OSError as exc:
        return _error_info("网络错误：%s" % (exc,), current_version, chan)
    except Exception as exc:  # noqa: BLE001 - 兜底：绝不把异常抛给调用方
        return _error_info("检查更新失败：%r" % (exc,), current_version, chan)
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass

    # 5) 解析响应
    try:
        payload = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
    except (ValueError, TypeError) as exc:
        return _error_info("服务器返回的内容不是合法的 JSON：%s" % (exc,), current_version, chan)

    # 6) 取出本通道的 release
    release = _pick_release(payload, chan)
    if release is None:
        return _no_release_info(current_version, chan)

    try:
        return _build_info(release, chan, current_version)
    except Exception as exc:  # noqa: BLE001 - 兜底
        return _error_info("解析发布信息失败：%r" % (exc,), current_version, chan)
