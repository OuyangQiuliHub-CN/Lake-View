#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 `langs/*.json` 源数据打包成可分发的 `.lag` 语言包（ZIP 容器）。

## 为什么需要这一步

`.lag` 是**分发物**（用户双击安装、可再分发给别人），`langs/*.json` 是**源数据**
（便于审阅 diff）。构建时把源数据封成 ZIP 并附 `manifest.json` + `EULA.txt`，
格式见 `docs/语言包格式.md` §1。

## 产物

    build_trash/langpack/zh_CN.lag   内置（builtin: true，table 为空 = 源语言）
    build_trash/langpack/zh_TW.lag
    build_trash/langpack/en.lag

然后由 `build.py` 复制到：
    dist/view-M/langs/              用户可再分发
    dist/view-M/_internal/langs/    内置 zh_CN.lag（不可卸载）

## 铁律

* ZIP 内 `manifest.json` / `lang.json` 一律 **UTF-8 无 BOM**（BOM 会让 json 解析失败）；
* 不压缩图片类大字段（本包全是文本，用 deflate 即可）；
* 词条数、单条长度超限**直接报错**而不是悄悄裁剪 —— 宁可构建失败，也不要发出半个语言包。
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import zipfile

ROOT = r"D:\Project\Lake View"
SRC_DIR = os.path.join(ROOT, "langs")
OUT_DIR = os.path.join(ROOT, "build_trash", "langpack")
DIST_DIR = os.path.join(ROOT, "dist", "view-M")

MAX_ENTRIES = 20000
MAX_TEXT_LEN = 2000
MAX_BYTES = 8 * 1024 * 1024

#: 语言元信息（code -> manifest 字段）。`zh_CN` 是内置源语言，表为空。
#: BCP-47 语言代码。文件名与 manifest.code 都用这套写法。
#: `en-US` / `en-GB` 分开：美式与英式拼写不同（color/colour、center/centre），
#: 共用一个包会两边都别扭。后续加语言只需在这里加一行 + 一份 langs/<code>.json。
LANGS = {
    "zh-CN": {"name": "简体中文", "name_zh": "简体中文", "builtin": True,
              "version": "1.0", "source": "zh_CN"},
    "zh-TW": {"name": "繁體中文", "name_zh": "繁体中文", "builtin": False,
              "version": "1.0", "source": "zh_TW"},
    "en-US": {"name": "English (US)", "name_zh": "英语（美式）", "builtin": False,
              "version": "1.0", "source": "en"},
    "en-GB": {"name": "English (UK)", "name_zh": "英语（英式）", "builtin": False,
              "version": "1.0", "source": "en"},   # 由 en 表转写（见 _british()）
}

#: 通知文案 key：语言包**必须**提供，安装后 Toast 用目标语言询问是否切换
NOTIFY_KEYS = ("语言包已安装", "是否立即切换界面语言？", "应用", "稍后")

#: 美式 -> 英式拼写（只改明确有差异的词；`dialog`/`program` 在软件界面里保持美式，
#: 因为 Windows 自身 UI 也是 dialog，改了反而与系统不一致）
_GB_RULES = (
    (r"\bcolor", "colour"), (r"\bColor", "Colour"),
    (r"\bcenter", "centre"), (r"\bCenter", "Centre"),
    (r"\bbehavior", "behaviour"), (r"\bBehavior", "Behaviour"),
    (r"\blicense", "licence"), (r"\bLicense", "Licence"),
    (r"\borganization", "organisation"), (r"\bOrganization", "Organisation"),
    (r"\boptimize", "optimise"), (r"\bOptimize", "Optimise"),
    (r"\bcustomize", "customise"), (r"\bCustomize", "Customise"),
    (r"\binitialize", "initialise"), (r"\bInitialize", "Initialise"),
    (r"\bsynchronize", "synchronise"), (r"\bSynchronize", "Synchronise"),
    (r"\bfavorite", "favourite"), (r"\bFavorite", "Favourite"),
)


def _british(table: dict) -> dict:
    """把美式英文表转成英式拼写（只动译文，不动中文 key）。"""
    out = {}
    for key, value in table.items():
        if isinstance(value, str):
            for pattern, repl in _GB_RULES:
                value = re.sub(pattern, repl, value)
        out[key] = value
    return out

EULA = """Lake View 语言包许可条款

本语言包是 Lake View 的翻译数据，不包含任何可执行代码，仅包含翻译文本与元信息。
语言包随 Lake View 本体一并以 GNU Affero General Public License v3 or later
（AGPL-3.0-or-later）分发。

安装本语言包，即表示你已阅读并同意 AGPL-3.0 的全部条款。
完整条款见 Lake View 安装目录下的 LICENSE 文件，或 https://www.gnu.org/licenses/agpl-3.0.html

你可以自由复制、修改并再分发本语言包，但须保留本条款并以相同许可分发。
"""


def _load_source(code: str) -> dict:
    """读源数据 `langs/<source>.json` 的 table；简中没有源文件时返回空表。"""
    src = LANGS[code].get("source", code)
    path = os.path.join(SRC_DIR, "%s.json" % src)
    if not os.path.isfile(path):
        if LANGS[code].get("builtin"):
            return {}
        raise SystemExit("缺少语言包源数据：%s" % path)
    with io.open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    table = data.get("table") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        raise SystemExit("%s 里没有 table 对象" % path)
    return table


def _validate(code: str, table: dict) -> None:
    """按规范上限校验；超限直接失败（不裁剪）。"""
    if not LANGS[code].get("builtin"):
        if not table:
            raise SystemExit("%s 词条为空（只有内置简体中文允许空表）" % code)
        if len(table) > MAX_ENTRIES:
            raise SystemExit("%s 词条 %d 条，超过上限 %d" % (code, len(table), MAX_ENTRIES))
    for key, value in table.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise SystemExit("%s 存在非字符串词条：%r" % (code, key))
        if len(key) > MAX_TEXT_LEN or len(value) > MAX_TEXT_LEN:
            raise SystemExit("%s 词条超长（>%d）：%r…" % (code, MAX_TEXT_LEN, key[:40]))


def _write_lag(code: str, table: dict, out_dir: str) -> str:
    meta = LANGS[code]
    manifest = {
        "format": "lakeview-lang",
        "format_version": 1,
        "code": code,
        "name": meta["name"],
        "name_zh": meta["name_zh"],
        "author": "OuyangQiuli",
        "version": meta["version"],
        "builtin": bool(meta["builtin"]),
    }
    path = os.path.join(out_dir, "%s.lag" % code)
    tmp = path + ".tmp"
    # ⚠️ **确定性写入**：ZIP 内每个条目的时间戳固定，否则每次构建二进制都不同，
    #    导致 (a) index.json 的 sha256 每次变、(b) 无法入库做版本比对。
    _FIXED = (2026, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        def _put(name: str, text: str) -> None:
            info = zipfile.ZipInfo(name, date_time=_FIXED)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, text)
        # ⚠️ UTF-8 无 BOM：带 BOM 时 json.load 会直接抛 JSONDecodeError
        _put("manifest.json",
             json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        _put("lang.json",
             json.dumps({"table": table}, ensure_ascii=False,
                        indent=1, sort_keys=True) + "\n")
        _put("EULA.txt", EULA)
    size = os.path.getsize(tmp)
    if size > MAX_BYTES:
        os.remove(tmp)
        raise SystemExit("%s 达 %.1f MB，超过 8 MB 上限" % (code, size / 1048576.0))
    os.replace(tmp, path)
    return path


#: 通知文案的实际译文（zh-CN 是源语言，无需写表）
NOTIFY_FILL = {
    "zh-TW": {"语言包已安装": "語言包已安裝",
              "是否立即切换界面语言？": "是否立即切換介面語言？",
              "应用": "套用", "稍后": "稍後"},
    "en-GB": {"语言包已安装": "Language pack installed",
              "是否立即切换界面语言？": "Switch the interface language now?",
              "应用": "Apply", "稍后": "Later"},
    "en-US": {"语言包已安装": "Language pack installed",
              "是否立即切换界面语言？": "Switch the interface language now?",
              "应用": "Apply", "稍后": "Later"},
}


def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    built = []
    for code in LANGS:
        table = dict(_load_source(code))
        # 通知文案：语言包必须自带，缺失时安装后的 Toast 会退回简体
        if code != "zh-CN":
            table.update(NOTIFY_FILL.get(code, {}))
        if code == "en-GB":
            table = _british(table)
        _validate(code, table)
        path = _write_lag(code, table, OUT_DIR)
        built.append((code, path, len(table)))
        # 同时落一份到 langs/：设置页「从 GitHub 获取…」直接读
        # raw.githubusercontent.com/<owner>/<repo>/main/langs/<file>，
        # 不入库就下载不到。字节与 build_trash 里那份完全一致（确定性写入）。
        with open(path, "rb") as fh:
            blob = fh.read()
        with open(os.path.join(SRC_DIR, os.path.basename(path)), "wb") as fh:
            fh.write(blob)
        print("  %-6s %6d 条  %7.1f KB  %s" % (
            code, len(table), os.path.getsize(path) / 1024.0,
            os.path.relpath(path, ROOT)))

    # 分发到 dist（若 dist 尚未构建则跳过，由 build.py 在打包后再次调用）
    if os.path.isdir(DIST_DIR):
        langs_dir = os.path.join(DIST_DIR, "langs")
        builtin_dir = os.path.join(DIST_DIR, "_internal", "langs")
        os.makedirs(langs_dir, exist_ok=True)
        os.makedirs(builtin_dir, exist_ok=True)
        for code, path, _ in built:
            with open(path, "rb") as src:
                data = src.read()
            with open(os.path.join(langs_dir, "%s.lag" % code), "wb") as dst:
                dst.write(data)
        # 内置简体中文单独放一份到 _internal（不可卸载的兜底）
        zh = os.path.join(OUT_DIR, "zh-CN.lag")
        if os.path.isfile(zh):
            with open(zh, "rb") as src:
                data = src.read()
            with open(os.path.join(builtin_dir, "zh_CN.lag"), "wb") as dst:
                dst.write(data)
        print("  已分发到 dist/view-M/langs/ 与 _internal/langs/")
    else:
        print("  dist/view-M 尚未构建，仅生成到 build_trash/langpack/")
    # ① GitHub 在线获取用的索引（langs/index.json，随仓库与 Release 分发）
    import hashlib
    index = {"index_version": 1, "packs": []}
    for code, path, count in built:
        with open(path, "rb") as fh:
            blob = fh.read()
        index["packs"].append({
            "code": code,
            "name": LANGS[code]["name"],
            "file": os.path.basename(path),
            "sha256": hashlib.sha256(blob).hexdigest(),
            "size": len(blob),
            "version": LANGS[code]["version"],
            "builtin": bool(LANGS[code]["builtin"]),
        })
    idx_path = os.path.join(SRC_DIR, "index.json")
    io.open(idx_path, "w", encoding="utf-8").write(
        json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print("  langs/index.json 已更新（%d 个包）" % len(index["packs"]))
    print("✓ 共 %d 个语言包" % len(built))
    return 0


if __name__ == "__main__":
    sys.exit(main())
