#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 `dist/view-M` 打成 `.lkp` 独立更新包（Lake 更新安装包）。

## 与 `.lag` 的区别

`.lag` 是语言包（KB 级、可热切换）；`.lkp` 是**程序本体更新包**（一次性、装完
需重启）。两者都是 ZIP，但 `manifest.format` 不同，安装器据此分流。

## 为什么是**全量包**

服务/差异更新解决"增量下载"，而 `.lkp` 的用户场景是**离线替换**：别人给的
U 盘、内网拷过来的单个文件。所以这里打全量（约 150 MB），不做差异裁剪——
差异包一旦缺文件就无法自证完整，而 `.lkp` 的价值恰恰是"一个文件就能修好"。

## 产物

    setup/release/LakeView_<version>.lkp

由 `build.py` 在安装包生成之后调用（不进 install_manifest，避免自我引用）。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist", "view-M")
OUT_DIR = os.path.join(ROOT, "setup", "release")
EULA_SRC = os.path.join(ROOT, "setup", "_assets", "使用条款.txt")

MAX_FILES = 8000
MAX_SINGLE = 512 * 1024 * 1024
MAX_TOTAL = 2 * 1024 * 1024 * 1024
_FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def _version() -> tuple:
    sys.path.insert(0, ROOT)
    from utils.version import MAJOR_VERSION, VERSION
    return VERSION, MAJOR_VERSION


def _changelog_notes(version: str) -> str:
    """取 CHANGELOG 里当前版本的段落，作为 `.lkp` 的更新日志。"""
    try:
        with io.open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8-sig") as fh:
            content = fh.read()
    except Exception:
        return ""
    marker = "## [%s]" % version
    start = content.find(marker)
    if start < 0:
        return ""
    nxt = content.find("\n## [", start + 5)
    return content[start:nxt if nxt > 0 else None].strip()


def _collect() -> list:
    """收集 dist 下所有文件（相对路径 + 绝对路径 + 大小 + sha256）。"""
    items = []
    for dirpath, _dirnames, filenames in os.walk(DIST):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, DIST).replace("\\", "/")
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            items.append((rel, full, size))
    items.sort(key=lambda x: x[0])
    return items


def main() -> int:
    version, build_code = _version()
    if not os.path.isdir(DIST):
        print("错误：dist/view-M 不存在，先构建")
        return 1

    items = _collect()
    if len(items) > MAX_FILES:
        print("错误：文件数 %d 超过上限 %d" % (len(items), MAX_FILES))
        return 1

    total = 0
    files_meta = []
    for rel, full, size in items:
        if size > MAX_SINGLE:
            print("错误：%s 超过单文件上限" % rel)
            return 1
        total += size
        digest = hashlib.sha256()
        with open(full, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        files_meta.append({"path": rel, "sha256": digest.hexdigest(), "size": size})
    if total > MAX_TOTAL:
        print("错误：解压总量 %.1f GB 超过上限" % (total / 1073741824.0))
        return 1

    # 更新类型由环境变量控制（build.py 透传 LAKEVIEW_UPDATE_TYPE）
    update_type = os.environ.get("LAKEVIEW_UPDATE_TYPE", "feature").strip() or "feature"
    manifest = {
        "format": "lakeview-update",
        "format_version": 1,
        "version": version,
        "build_code": build_code,
        "update_type": update_type,
        "notes": _changelog_notes(version),
        "min_from": "0.0.0",
        "files": files_meta,
    }

    os.makedirs(OUT_DIR, exist_ok=True)
    target = os.path.join(OUT_DIR, "LakeView_%s.lkp" % version)
    tmp = target + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        def _put(name: str, data: bytes) -> None:
            info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)

        _put("manifest.json",
             (json.dumps(manifest, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
        if os.path.isfile(EULA_SRC):
            with open(EULA_SRC, "rb") as fh:
                _put("EULA.txt", fh.read())
        for rel, full, _size in items:
            with open(full, "rb") as fh:
                _put("payload/" + rel, fh.read())

    size_mb = os.path.getsize(tmp) / 1048576.0
    os.replace(tmp, target)
    print("  .lkp 已生成: %s（%d 文件，%.1f MB）"
          % (os.path.basename(target), len(files_meta), size_mb))
    return 0


if __name__ == "__main__":
    sys.exit(main())
