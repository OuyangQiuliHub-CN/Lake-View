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
LANGS = {
    "zh_CN": {"name": "简体中文", "name_zh": "简体中文", "builtin": True, "version": "1.0"},
    "zh_TW": {"name": "繁體中文", "name_zh": "繁体中文", "builtin": False, "version": "1.0"},
    "en": {"name": "English", "name_zh": "英语", "builtin": False, "version": "1.0"},
}

EULA = """Lake View 语言包许可条款

本语言包是 Lake View 的翻译数据，不包含任何可执行代码，仅包含翻译文本与元信息。
语言包随 Lake View 本体一并以 GNU Affero General Public License v3 or later
（AGPL-3.0-or-later）分发。

安装本语言包，即表示你已阅读并同意 AGPL-3.0 的全部条款。
完整条款见 Lake View 安装目录下的 LICENSE 文件，或 https://www.gnu.org/licenses/agpl-3.0.html

你可以自由复制、修改并再分发本语言包，但须保留本条款并以相同许可分发。
"""


def _load_source(code: str) -> dict:
    """读 `langs/<code>.json` 的 table；简中没有源文件时返回空表。"""
    path = os.path.join(SRC_DIR, "%s.json" % code)
    if not os.path.isfile(path):
        if code == "zh_CN":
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
    if code != "zh_CN":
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
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        # ⚠️ UTF-8 无 BOM：带 BOM 时 json.load 会直接抛 JSONDecodeError
        zf.writestr("manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        zf.writestr("lang.json",
                    json.dumps({"table": table}, ensure_ascii=False,
                               indent=1, sort_keys=True) + "\n")
        zf.writestr("EULA.txt", EULA)
    size = os.path.getsize(tmp)
    if size > MAX_BYTES:
        os.remove(tmp)
        raise SystemExit("%s 达 %.1f MB，超过 8 MB 上限" % (code, size / 1048576.0))
    os.replace(tmp, path)
    return path


def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    built = []
    for code in LANGS:
        table = _load_source(code)
        _validate(code, table)
        path = _write_lag(code, table, OUT_DIR)
        built.append((code, path, len(table)))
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
        zh = os.path.join(OUT_DIR, "zh_CN.lag")
        if os.path.isfile(zh):
            with open(zh, "rb") as src:
                data = src.read()
            with open(os.path.join(builtin_dir, "zh_CN.lag"), "wb") as dst:
                dst.write(data)
        print("  已分发到 dist/view-M/langs/ 与 _internal/langs/")
    else:
        print("  dist/view-M 尚未构建，仅生成到 build_trash/langpack/")
    print("✓ 共 %d 个语言包" % len(built))
    return 0


if __name__ == "__main__":
    sys.exit(main())
