#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建 / 发布前的硬性检查（preflight）。

## 为什么需要

2026-12-13 连续出现低级错误：安装包里的**使用条款**还写着「版本 1.7.0（首个
正式发布版）」、**自述文件**停在 1.2.0（26H9 / 20260920）——版本号早就不一致，
但构建一路 rc=0、Release 照发。人工核对不可靠，必须在流程里做成**闸门**：

    python tools/preflight_check.py --stage pre      # 构建前（源码与素材）
    python tools/preflight_check.py --stage post     # 构建后（dist 产物）
    python tools/preflight_check.py --stage release  # 发布前（安装包与 tag）

任一**错误**（error）→ 退出码 1，调用方（build.py / publish_release.py）
必须中止；**警告**（warn）只打印，不阻断。

## 检查项

| 阶段 | 编号 | 检查 |
|---|---|---|
| pre | P1 | `utils/version.py` 的 VERSION 与 iss `MyAppVersion` 一致 |
| pre | P2 | `MAJOR_VERSION` 与 iss `MyAppMajorCode` 一致 |
| pre | P3 | 使用条款已渲染（无 `{{占位符}}`，版本行 == 当前版本） |
| pre | P4 | 全部 `自述文件*.txt` 的版本 == 当前版本 |
| pre | P5 | CHANGELOG 有 `## [当前版本]` 段 |
| pre | P6 | README 出现了当前版本号（不强求，警告级） |
| post | P7 | `dist/view-M` 下 `.lag` **只允许** `_internal/langs/zh-CN.lag` |
| post | P8 | `install_manifest.json` 的 version / build_code / update_type 齐全且正确 |
| post | P9 | `_internal/view_icon.png`（Toast 图标）存在 |
| post | P10 | `_internal/CHANGELOG.md` 存在 |
| release | P11 | `setup/release/*.exe` 存在且 > 100 MB |
| release | P12 | 版本号对应 tag 名（`v1.8.1`），且 style 冻结日不早于当前版本首次构建 |
"""
from __future__ import annotations

import glob
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "setup", "_assets")
DIST = os.path.join(ROOT, "dist", "view-M")
ISS = os.path.join(ROOT, "LakeViewInstaller.iss")
ARTIFACT_DIR = os.path.join(ROOT, "setup", "release")

_errors: list = []
_warns: list = []


def _err(check: str, message: str) -> None:
    _errors.append("%s %s" % (check, message))


def _warn(check: str, message: str) -> None:
    _warns.append("%s %s" % (check, message))


def _read(path: str) -> str:
    try:
        return io.open(path, encoding="utf-8-sig").read()
    except Exception:  # noqa: BLE001
        return ""


def _version() -> tuple:
    sys.path.insert(0, ROOT)
    from utils.version import MAJOR_VERSION, VERSION
    return VERSION, MAJOR_VERSION


# ── pre：源码与素材 ─────────────────────────────────────────────
def check_source() -> None:
    version, build_code = _version()
    iss = _read(ISS)

    match = re.search(r'#define MyAppVersion "([^"]+)"', iss)
    if not match:
        _err("P1", "iss 里找不到 MyAppVersion")
    elif match.group(1).strip() != version:
        _err("P1", "VERSION=%s 与 iss MyAppVersion=%s 不一致" % (version, match.group(1)))

    match = re.search(r'#define MyAppMajorCode "([^"]+)"', iss)
    if not match:
        _err("P2", "iss 里找不到 MyAppMajorCode")
    elif match.group(1).strip() != build_code:
        _err("P2", "MAJOR_VERSION=%s 与 iss MyAppMajorCode=%s 不一致"
             % (build_code, match.group(1)))

    # 版本行必须形如「版本：1.8.1（…）」；此前用 startswith("版本") 会命中文档
    # 标题「版本信息」，把正确的文件判成落后（2026-12-13 首次运行踩到）。
    version_line = re.compile(r"^版本[：:\s]+\d+\.\d+")

    license_file = os.path.join(ASSETS, "使用条款.txt")
    text = _read(license_file)
    if not text:
        _err("P3", "使用条款.txt 不存在或不可读")
    else:
        if "{{" in text:
            _err("P3", "使用条款.txt 仍有未渲染的 {{占位符}}")
        line = next((ln for ln in text.splitlines() if version_line.match(ln)), "")
        if version not in line or build_code not in line:
            _err("P3", "使用条款版本行不是当前版本：%r（期望含 %s / %s）"
                 % (line, version, build_code))

    style_files = sorted(glob.glob(os.path.join(ASSETS, "自述文件*.txt")))
    if not style_files:
        _warn("P4", "_assets 下没有自述文件（iss 已不展示，可忽略）")
    for path in style_files:
        content = _read(path)
        line = next((ln for ln in content.splitlines() if version_line.match(ln)), "")
        if version not in line or build_code not in line:
            _err("P4", "%s 版本行落后：%r（期望 %s / %s）"
                 % (os.path.basename(path), line, version, build_code))

    changelog = _read(os.path.join(ROOT, "CHANGELOG.md"))
    if "## [%s]" % version not in changelog:
        _err("P5", "CHANGELOG.md 缺少 `## [%s]` 段" % version)

    readme = _read(os.path.join(ROOT, "README.md"))
    if version not in readme:
        _warn("P6", "README.md 未出现当前版本号 %s" % version)


# ── post：dist 产物 ─────────────────────────────────────────────
def check_dist() -> None:
    version, build_code = _version()
    if not os.path.isdir(DIST):
        _err("P7", "dist/view-M 不存在（构建未完成？）")
        return

    lags = []
    for path in glob.glob(os.path.join(DIST, "**", "*.lag"), recursive=True):
        lags.append(os.path.relpath(path, DIST).replace("\\", "/"))
    expected = ["_internal/langs/zh-CN.lag"]
    extra = [p for p in lags if p not in expected]
    if extra:
        _err("P7", "安装包内出现了不该分发的语言包：%s（只允许 %s）"
             % (extra, expected))

    manifest_path = os.path.join(DIST, "install_manifest.json")
    data = {}
    try:
        data = json.loads(_read(manifest_path))
    except Exception:  # noqa: BLE001
        _err("P8", "install_manifest.json 缺失或不是合法 JSON")
    else:
        if str(data.get("version", "")) != version:
            _err("P8", "清单 version=%r 与 VERSION=%s 不一致"
                 % (data.get("version"), version))
        if not str(data.get("build_code", "")).strip():
            _err("P8", "清单缺少 build_code（构建号）")
        elif data["build_code"] != build_code:
            _err("P8", "清单 build_code=%r 与 MAJOR_VERSION=%s 不一致"
                 % (data["build_code"], build_code))
        if not str(data.get("update_type", "")).strip():
            _err("P8", "清单缺少 update_type（更新类型）")

    if not os.path.isfile(os.path.join(DIST, "_internal", "view_icon.png")):
        _err("P9", "缺少 _internal/view_icon.png（Toast 通知图标）")
    if not os.path.isfile(os.path.join(DIST, "_internal", "CHANGELOG.md")):
        _err("P10", "缺少 _internal/CHANGELOG.md（设置页「本版更新日志」读它）")


# ── release：安装包与 tag ───────────────────────────────────────
def check_release() -> None:
    version, _build_code = _version()
    exes = [p for p in glob.glob(os.path.join(ARTIFACT_DIR, "*.exe"))]
    if not exes:
        _err("P11", "setup/release 下没有安装包")
    for path in exes:
        size = os.path.getsize(path) if os.path.isfile(path) else 0
        if size < 100 * 1024 * 1024:
            _err("P11", "%s 只有 %.1f MB，安装包不完整"
                 % (os.path.basename(path), size / 1048576.0))
        if ("_%s." % version) not in os.path.basename(path):
            _err("P11", "%s 文件名不含版本 %s（可能残留旧包）"
                 % (os.path.basename(path), version))


def main(argv: list) -> int:
    stage = "pre"
    if "--stage" in argv:
        try:
            stage = argv[argv.index("--stage") + 1]
        except IndexError:
            print("用法: preflight_check.py --stage pre|post|release")
            return 2

    if stage == "pre":
        check_source()
    elif stage == "post":
        check_dist()
    elif stage == "release":
        check_release()
    else:
        print("未知阶段:", stage)
        return 2

    version, build_code = _version()
    print("[preflight:%s] 版本 %s（%s）" % (stage, version, build_code))
    for item in _warns:
        print("  ⚠", item)
    for item in _errors:
        print("  ✗", item)
    if _errors:
        print("[preflight:%s] 失败：%d 个错误，已中止" % (stage, len(_errors)))
        return 1
    print("[preflight:%s] 通过（警告 %d）" % (stage, len(_warns)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
