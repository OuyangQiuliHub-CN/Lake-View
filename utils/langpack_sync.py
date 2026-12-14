#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""语言包独立更新通道（规格 v2 §11）。

## 为什么语言包要**单独**一条更新链路

程序更新（``utils/updater.py`` 的差异下载）与语言包更新解决的是两件事：

* **程序差异更新**：``install_manifest.json`` 里已经包含 ``langs/*.lag``
  （构建顺序保证：先 ``tools/build_lang_packs.py`` 生成 `.lag`，再生成清单），
  因此**新版程序会顺带带上变化了的语言包**——用户升级程序即得到新译法。
* **语言包独立更新（本模块）**：语言包只有 KB 级，译法修正 / 新增小语种
  不应当等一次程序发版。这里直接从仓库 ``langs/`` 拉索引与 ``.lag`` 本体，
  校验 ``sha256`` 与 ``size`` 后交给同一个扩展包安装器（EULA 流程不绕过）。

两条链路互不依赖：语言包通道**不写** ``install_manifest.json``，也不触碰
程序文件；程序通道不关心语言包是否已单独更新（下次 diff 时按 sha256 自然收敛）。

## 安全与容错

* 索引 / 下载地址是常量，代理复用 ``AppConfig.build_update_proxy_url()``；
* **必须**校验 ``sha256`` 与 ``size``，不匹配一律拒绝（"下载内容校验失败"）；
* 本模块所有对外函数**不抛异常**：失败返回 ``[]`` / ``None``，原因写进
  :func:`last_error`（供设置页状态行显示，绝不弹模态）；
* 所有网络入口都可注入 ``opener``，测试**绝不真联网**。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from typing import Dict, List, Optional
from urllib.parse import quote

#: 索引与包体地址（规格 §11）
#: 语言包独立仓库：改译法、加语言都不必重新发布主程序。
#: 独立成库的理由：语言包是 KB 级数据，跟主程序的发布节奏（166 MB 安装包）
#: 完全不该绑在一起；贡献者提 PR 也只改这个仓库，不需要碰主程序代码。
GITHUB_RAW_BASE = (
    "https://raw.githubusercontent.com/OuyangQiuliHub-CN/Lake-View-LangPacks/main/")
INDEX_URL = GITHUB_RAW_BASE + "index.json"

DEFAULT_TIMEOUT = 30.0
DOWNLOAD_TIMEOUT = 60.0
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024  # 与 lang_pack.MAX_FILE_BYTES 一致

_last_error = ""


def last_error() -> str:
    """最近一次失败原因（成功时为空串）。供设置页状态行显示。"""
    return _last_error


def _fail(message: str) -> None:
    global _last_error
    _last_error = str(message or "")


def _ok() -> None:
    _fail("")


# ── 网络（可注入 opener）──────────────────────────────────────────


def _build_opener(proxy: str):
    """按代理配置构造 urllib opener（空代理 = 跟随系统代理）。"""
    import urllib.request

    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def _build_opener_for(proxy: str):
    """构建 opener：按配置支持 HTTP / SOCKS4 / SOCKS5 代理。"""
    try:
        from utils.config import AppConfig
        cfg = AppConfig()
        kind = cfg.get_update_proxy_type()
        if kind in ("socks4", "socks5") and cfg.get_update_proxy().strip():
            from utils.proxy import build_opener as _bo
            return _bo(cfg.get_update_proxy(), kind,
                       cfg.get_update_proxy_user(), cfg.get_update_proxy_password())
    except Exception:  # noqa: BLE001 - 读配置失败沿用原逻辑
        pass
    return _build_opener(proxy)


def _read_url(url: str, proxy: str = "", opener=None,
              timeout: float = DEFAULT_TIMEOUT) -> Optional[bytes]:
    """读一个 URL 的全部字节；失败写 :func:`last_error` 并返回 None。

    ``opener`` 注入契约（测试用）：
      * 有 ``open(url, timeout=...)`` 方法 → 按 urllib ``OpenerDirector`` 用
        （返回对象需支持 ``read()`` / ``close()``）；
      * 否则视为可调用对象，``opener(url)`` 直接返回 ``bytes``。
    """
    try:
        client = opener if opener is not None else _build_opener_for(proxy)
        if hasattr(client, "open"):
            # 直连失败自动尝试内置加速节点（语言包 KB 级，重试成本极低）
            from utils.net_mirror import candidates as _candidates
            data = None
            last = None
            for candidate in _candidates(url):
                try:
                    response = client.open(candidate, timeout=timeout)
                    try:
                        data = response.read()
                    finally:
                        try:
                            response.close()
                        except Exception:  # noqa: BLE001
                            pass
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        raise
                    last = exc
                except Exception as exc:  # noqa: BLE001
                    last = exc
            if data is None:
                raise last if last is not None else urllib.error.URLError("无可用候选地址")
        else:
            data = client(url)
        if not isinstance(data, (bytes, bytearray)):
            _fail("下载返回了非字节内容")
            return None
        if len(data) > MAX_DOWNLOAD_BYTES:
            _fail("下载内容超过 %d 字节上限" % MAX_DOWNLOAD_BYTES)
            return None
        return bytes(data)
    except Exception as exc:  # noqa: BLE001 - 网络错误只记录，不抛
        # %r 会带出嵌套元组（URLError(ConnectionResetError(10054, ...))），
        # 用户看不懂；统一走 net_errors 的人话翻译。
        from utils.net_errors import describe_net_error
        _fail("网络请求失败：%s" % describe_net_error(exc))
        return None


# ── 索引 ──────────────────────────────────────────────────────────


def fetch_index(proxy: str = "", opener=None) -> List[dict]:
    """拉 ``langs/index.json``，返回 ``packs`` 列表；**失败返回 []**（不抛异常）。

    远端结构见规格 §11：``{"index_version": 1, "packs": [...]}``。只认识的字段
    会被原样带出（未知字段透传，方便以后扩展）。
    """
    _ok()
    data = _read_url(INDEX_URL, proxy=proxy, opener=opener,
                     timeout=DEFAULT_TIMEOUT)
    if data is None:
        return []
    try:
        payload = json.loads(bytes(data).decode("utf-8-sig"))
    except Exception as exc:  # noqa: BLE001 - BOM / 非法 JSON
        _fail("索引格式无法解析（不是合法 JSON）")
        return []
    packs = payload.get("packs") if isinstance(payload, dict) else payload
    if not isinstance(packs, list):
        _fail("索引缺少 packs 列表")
        return []
    result = [item for item in packs if isinstance(item, dict)]
    if not result:
        _fail("索引里没有任何语言包条目")
        return []
    return result


# ── 版本比对 ──────────────────────────────────────────────────────


def _version_tuple(value) -> tuple:
    """``"1.2.10"`` → ``(1, 2, 10)``；无数字时视为 ``(0,)``。"""
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(p) for p in parts) if parts else (0,)


def is_newer(remote: str, local: str) -> bool:
    """远端版本是否比本地新（本地为空视为 ``0.0.0``）。"""
    return _version_tuple(remote) > _version_tuple(local)


def _app_version() -> str:
    try:
        from utils.version import VERSION_STRING
        return str(VERSION_STRING or "")
    except Exception:  # noqa: BLE001
        return ""


def _normalize(code) -> str:
    try:
        from utils import lang_pack
        return lang_pack.normalize_code(code)
    except Exception:  # noqa: BLE001
        return str(code or "").strip()


def _local_versions(installed) -> Dict[str, str]:
    """把各种形态的「已安装清单」整理成 ``{code_lower: version}``。

    接受 :func:`utils.lang_pack.installed_pack_details` 的 dict 列表，也接受
    :func:`utils.i18n.installed_languages` 的 ``(code, name, builtin)`` 元组——
    元组里没有版本时回读该包的 ``manifest.json``；再拿不到就按 ``""``（=0.0.0）。
    """
    try:
        from utils import lang_pack
    except Exception:  # noqa: BLE001
        lang_pack = None
    out: Dict[str, str] = {}
    for item in installed or []:
        if isinstance(item, dict):
            code = item.get("code")
            version = item.get("version") or ""
        elif isinstance(item, (tuple, list)) and item:
            code = item[0]
            version = item[3] if len(item) >= 4 and isinstance(item[3], str) else ""
        else:
            continue
        norm = _normalize(code)
        if not norm:
            continue
        version = str(version or "")
        if not version and lang_pack is not None:
            path = lang_pack.pack_path_for(norm)
            manifest = lang_pack.read_manifest(path) if path else None
            version = str((manifest or {}).get("version") or "")
        out[norm.lower()] = version
    return out


def check_updates(index: list, installed: list) -> List[dict]:
    """返回**可更新**的条目（远端 ``version`` > 本地 ``version``）。

    ``installed`` 来自 :func:`utils.lang_pack.installed_pack_details`（带版本）
    或 :func:`utils.i18n.installed_languages`（无版本，会回读 manifest）；
    本地查不到版本的一律视为 ``0.0.0``，因此「未安装」也算可安装。

    每条结果在索引原字段之外补：``code``（归一化）、``name``、
    ``local_version``、``remote_version``、``min_app``、``compatible``
    （``min_app`` 高于当前程序版本时 False —— 设置页据此把按钮标灰）。
    """
    if isinstance(index, dict):
        index = index.get("packs") or []
    if not isinstance(index, list):
        return []
    local = _local_versions(installed)
    app_version = _app_version()
    updates: List[dict] = []
    for entry in index:
        if not isinstance(entry, dict):
            continue
        code = _normalize(entry.get("code"))
        if not code:
            continue
        remote_version = str(entry.get("version") or "")
        local_version = local.get(code.lower(), "")
        if not is_newer(remote_version, local_version):
            continue
        min_app = str(entry.get("min_app") or "")
        compatible = True
        if min_app and app_version:
            compatible = _version_tuple(min_app) <= _version_tuple(app_version)
        item = dict(entry)  # 未知字段透传（前向兼容）
        item.update({
            "code": code,
            "name": str(entry.get("name") or code),
            "local_version": local_version,
            "remote_version": remote_version,
            "min_app": min_app,
            "compatible": compatible,
            "installed": code.lower() in local,
        })
        updates.append(item)
    updates.sort(key=lambda it: it["code"].lower())
    return updates


# ── 下载 ──────────────────────────────────────────────────────────


def _pack_url(entry: dict) -> str:
    url = entry.get("url")
    if isinstance(url, str) and url:
        return url
    filename = str(entry.get("file") or "")
    if not filename:
        code = _normalize(entry.get("code"))
        filename = "%s.lag" % code if code else ""
    return GITHUB_RAW_BASE + quote(filename) if filename else ""


def verify_bytes(data: bytes, entry: dict) -> bool:
    """校验下载内容的 ``size`` 与 ``sha256``；不匹配时写 last_error 并返回 False。

    ``sha256`` **必须**存在于索引里——缺失即视为不可信（拒绝安装）。
    """
    expected_sha = str(entry.get("sha256") or "").strip().lower()
    if not expected_sha:
        _fail("索引缺少 sha256，拒绝安装")
        return False
    actual = hashlib.sha256(bytes(data)).hexdigest()
    if actual != expected_sha:
        _fail("下载内容校验失败（sha256 不匹配）")
        return False
    try:
        expected_size = int(entry.get("size") or 0)
    except (TypeError, ValueError):
        expected_size = 0
    if expected_size and len(data) != expected_size:
        _fail("下载内容校验失败（大小不符：期望 %d，实际 %d）"
              % (expected_size, len(data)))
        return False
    return True


def download_pack(entry: dict, dest_dir: str, proxy: str = "", opener=None,
                  timeout: float = DOWNLOAD_TIMEOUT) -> Optional[str]:
    """下载到 ``<dest_dir>/<code>.lag``（先写 ``.tmp`` 再原子改名）。

    校验通过才落盘；**失败返回 None** 并写 :func:`last_error`（不抛异常），
    临时文件会被清掉，不留残余。
    """
    _ok()
    if not isinstance(entry, dict):
        _fail("语言包条目格式不正确")
        return None
    code = _normalize(entry.get("code"))
    if not code:
        _fail("语言包条目缺少合法 code")
        return None
    url = _pack_url(entry)
    if not url:
        _fail("语言包条目缺少下载地址")
        return None

    data = _read_url(url, proxy=proxy, opener=opener, timeout=timeout)
    if data is None:
        return None
    if not verify_bytes(data, entry):
        return None

    try:
        os.makedirs(dest_dir, exist_ok=True)
    except OSError as exc:
        _fail("无法创建下载目录：%r" % (exc,))
        return None

    target = os.path.join(dest_dir, "%s.lag" % code)
    tmp_path = target + ".tmp"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, target)
    except OSError as exc:
        _fail("写入下载文件失败：%r" % (exc,))
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return None
    return target


def download_pack_to_temp(entry: dict, proxy: str = "", opener=None,
                          timeout: float = DOWNLOAD_TIMEOUT) -> Optional[str]:
    """便捷封装：下载到一个新建临时目录并返回 ``.lag`` 路径（失败 None）。"""
    try:
        dest_dir = tempfile.mkdtemp(prefix="lakeview-langpack-")
    except OSError as exc:
        _fail("无法创建临时目录：%r" % (exc,))
        return None
    path = download_pack(entry, dest_dir, proxy=proxy, opener=opener,
                         timeout=timeout)
    if path is None:
        try:
            shutil.rmtree(dest_dir, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass
    return path
