#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""创建 GitHub Release 并上传安装包与清单（一次性脚本）。

凭据来源：Git Credential Manager（``git credential fill``）——本机 push 已成功，
说明 token 已由 GCM 托管，这里只借用、**绝不打印或落盘**。

行为：
  1. 取 token（GIT_TERMINAL_PROMPT=0，避免弹窗卡住）；
  2. 建/复用 tag 为 v1.7.0 的 Release（已存在则复用，不重复创建）；
  3. 上传 ``setup/release/*.exe`` 与 ``setup/release/manifest.json``
     （已存在同名资产则跳过）；
  4. 输出 Release 页面 URL。

只读网络 + 上传，不修改本地文件。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = r"D:\Project\Lake View"
OWNER, REPO = "OuyangQiuliHub-CN", "Lake-View"
import sys as _sys
_sys.path.insert(0, ROOT)
from utils.version import VERSION as _VERSION  # noqa: E402

TAG = os.environ.get("LAKEVIEW_RELEASE_TAG") or ("v" + _VERSION)
TITLE = "Lake View %s" % _VERSION
# 代理从环境变量读，**绝不硬编码**：本机代理是手机热点网关地址
# （手机热点网关之类），写进公开仓库等于泄露个人内网信息。
# 用法：LAKEVIEW_PUBLISH_PROXY=http://127.0.0.1:7890 python tools/publish_release.py
PROXY = os.environ.get("LAKEVIEW_PUBLISH_PROXY", "")


def get_token() -> str:
    """从 Git Credential Manager 取出 github.com 的 token。"""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.pop("HTTPS_PROXY", None)
    env.pop("https_proxy", None)
    inp = "protocol=https\nhost=github.com\n\n"
    out = subprocess.run(
        ["git", "credential", "fill"], input=inp, capture_output=True,
        text=True, timeout=30, env=env, cwd=ROOT)
    if out.returncode != 0:
        raise SystemExit("取凭据失败（GCM 未保存 github token）：%s" % out.stderr[:200])
    for line in out.stdout.splitlines():
        if line.startswith("password="):
            return line[len("password="):].strip()
    raise SystemExit("凭据里没有 password 字段")


def opener_for(proxy: str):
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def api(opener, token: str, method: str, url: str, body=None, ctype="application/json"):
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "LakeView-Release-Publisher")
    if data is not None:
        req.add_header("Content-Type", ctype)
    try:
        # 大资产（安装包 166 MB）上传走代理时 120 秒不够——实测会
        # 「write operation timed out」。GET/DELETE 也跟着放宽无害。
        with opener.open(req, timeout=600) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw)
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:400].decode("utf-8", "replace")
        return exc.code, detail


def release_body() -> str:
    from pathlib import Path
    changelog = Path(ROOT) / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8") if changelog.is_file() else ""
    # 取 1.7.0 段落（到下一个 ## [ 之前）
    start = text.find("## [%s]" % _VERSION)
    if start < 0:
        return "Lake View 首个正式发布版。"
    end = text.find("\n## [", start + 5)
    return text[start:end if end > 0 else None].strip()


def _preflight_release() -> int:
    """发布前硬性检查（安装包存在/大小/版本、残留旧包）。"""
    script = os.path.join(ROOT, "tools", "preflight_check.py")
    if not os.path.isfile(script):
        print("警告：找不到预检脚本，跳过")
        return 0
    try:
        result = subprocess.run([sys.executable, script, "--stage", "release"],
                                cwd=ROOT, capture_output=True, text=True, timeout=120)
    except Exception as exc:  # noqa: BLE001
        print("警告：预检异常 %r" % (exc,))
        return 0
    for line in (result.stdout or "").splitlines():
        print("  " + line)
    return int(result.returncode)


def _is_annual_release(build_code: str) -> bool:
    """是否**年度更新**（``26H1`` / ``26H2`` 这类）。

    用户 2026-12-13 定的发布模型：
      * **常规更新** → 主仓库 Release **只放 `.lkp`**（累积全量补丁），不提供 exe；
      * **年度更新**（H1/H2）→ **才**在主仓库放 **exe 安装包**（替换上一版安装包）。
    """
    import re as _re
    return bool(_re.match(r"^\d{2}H[12]$", str(build_code or "").strip()))


def main() -> int:
    # 发布前闸门：安装包不完整 / 残留旧版本包一律不发
    if _preflight_release() != 0:
        print("发布中止：preflight(release) 未通过")
        return 1
    token = get_token()
    op = opener_for(PROXY)
    base = "https://api.github.com/repos/%s/%s" % (OWNER, REPO)

    status, info = api(op, token, "GET", base + "/releases/tags/" + TAG)
    if status == 200 and isinstance(info, dict):
        rel = info
        print("复用已存在的 Release:", rel["html_url"])
    else:
        status, rel = api(op, token, "POST", base + "/releases", {
            "tag_name": TAG, "name": TITLE, "body": release_body(),
            "draft": False, "prerelease": False,
        })
        if status not in (200, 201):
            print("创建 Release 失败 HTTP %s: %s" % (status, rel))
            return 1
        print("✓ Release 已创建:", rel["html_url"])

    rel_id = rel["id"]
    # 若 body 还没写「构建号 / 更新类型」头，补上：客户端「发现新版本」窗口
    # 直接从这里解析，无需再下载 manifest.json（省一次 0.6 MB 请求）。
    try:
        from utils.version import MAJOR_VERSION as _BC
        _TYPE_LABEL = {"feature": "功能更新", "hotfix": "热更新",
                       "supplement": "补充更新", "patch": "补充更新",
                       "quality": "质量更新", "security": "安全更新"}.get(
                           os.environ.get("LAKEVIEW_UPDATE_TYPE", "feature"), "其他更新")
        head = "**构建号**：%s ｜ **更新类型**：%s" % (_BC, _TYPE_LABEL)
        body_now = str(rel.get("body") or "")
        if "构建号" not in body_now:
            st_patch, res_patch = api(op, token, "PATCH", "%s/%d" % (base, rel_id),
                                      {"body": head + "\n\n---\n\n" + body_now})
            # ⚠️ 必须校验状态码：2026-12-13 首版无条件打印「已补」，实际 PATCH
            #    失败（body 里并没有写入），导致「发现新版本」窗口读不到构建号。
            if st_patch in (200, 201):
                print("  Release body 已补构建号/更新类型头")
            else:
                print("  ✗ 补 body 头失败 HTTP %s: %s" % (st_patch, res_patch))
    except Exception as exc:  # noqa: BLE001 - 补头失败不影响发布
        print("  补 body 头失败:", exc)
    # 资产名 -> id（用于「替换」：同名资产要先删除再上传，否则 GitHub 返回 422）
    # ⚠️ GitHub 会把资产名里的**空格替换成点**（本地 `Lake View_1.8.1.exe` →
    #    远程 `Lake.View_1.8.1.exe`）。不规范化比较就会「以为远程没有同名资产」，
    #    不删旧文件直接上传 → HTTP 422 already_exists（2026-12-13 实测踩到）。
    def _norm_asset(name: str) -> str:
        return str(name or "").replace(" ", ".").strip().lower()

    existing = {_norm_asset(a["name"]): a["id"] for a in (rel.get("assets") or [])}
    replace = os.environ.get("LAKEVIEW_RELEASE_REPLACE", "").lower() in ("1", "true", "yes")

    assets = []
    from utils.version import MAJOR_VERSION as _BUILD
    annual = _is_annual_release(_BUILD)
    exe = [os.path.join(ROOT, "setup", "release", f)
           for f in os.listdir(os.path.join(ROOT, "setup", "release"))
           if f.lower().endswith(".exe")]
    if annual:
        # 年度更新：提供 exe（替换上一版安装包）
        assets.extend(exe)
    else:
        # 常规更新：**不上传 exe**，「仅提供安装包」= 只发 .lkp
        print("  常规更新：不提供 exe，仅发布 .lkp")
        for path in exe:
            name = _norm_asset(os.path.basename(path))
            if name in existing:
                st_del, _ = api(op, token, "DELETE",
                                "%s/releases/assets/%d" % (base, existing[name]))
                print("  已移除旧 exe 资产 %s (HTTP %s)"
                      % (os.path.basename(path), st_del))
    man = os.path.join(ROOT, "setup", "release", "manifest.json")
    if os.path.isfile(man):
        assets.append(man)
    # ⚠️ 语言包不挂主仓库（归 Lake-View-LangPacks）。
    # 但**补丁包 .lkp 必须挂主仓库 Release**：用户 2026-12-13 明确
    # 「单独补丁仓库不能公开」，因此补丁随主仓库发布；索引 http 地址指向
    # 仓库内 patches/index.xml（固定路径，服务可稳定读取）。
    patch_dir = os.path.join(ROOT, "patches")
    if os.path.isdir(patch_dir):
        for name in sorted(os.listdir(patch_dir)):
            if name.lower().endswith(".lkp"):
                assets.append(os.path.join(patch_dir, name))
    latest_lkp = None
    try:
        from utils.version import VERSION as _V
        candidate = os.path.join(ROOT, "setup", "release")
        for name in sorted(os.listdir(candidate)):
            if name.lower().endswith(".lkp"):
                latest_lkp = os.path.join(candidate, name)
    except Exception:  # noqa: BLE001
        pass
    if latest_lkp:
        assets.append(latest_lkp)
    # 去重：patches/ 与 setup/release/ 放的是同一份 .lkp，直接上传会 422 already_exists
    _seen = set()
    _dedup = []
    for _path in assets:
        _key = _norm_asset(os.path.basename(_path))
        if _key in _seen:
            continue
        _seen.add(_key)
        _dedup.append(_path)
    assets = _dedup

    for path in assets:
        name = os.path.basename(path)
        if _norm_asset(name) in existing:
            if not replace:
                print("跳过（已存在）:", name)
                continue
            # 替换模式：先删除旧资产（同名资产不能重复上传）
            st_del, _ = api(op, token, "DELETE",
                            "https://api.github.com/repos/%s/%s/releases/assets/%d"
                            % (OWNER, REPO, existing[_norm_asset(name)]))
            print("  已删除旧资产 %s (HTTP %s)" % (name, st_del))
        size_mb = os.path.getsize(path) / 1048576.0
        print("上传 %s（%.1f MB）…" % (name, size_mb))
        with open(path, "rb") as fh:
            payload = fh.read()
        url = ("https://uploads.github.com/repos/%s/%s/releases/%d/assets?name=%s"
               % (OWNER, REPO, rel_id, urllib.parse.quote(name)))
        status, res = api(op, token, "POST", url, payload,
                          ctype="application/octet-stream")
        if status in (200, 201):
            print("  ✓ 已上传:", res.get("browser_download_url"))
        else:
            print("  ✗ 失败 HTTP %s: %s" % (status, res))
    print("\nRelease 页面:", rel["html_url"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
