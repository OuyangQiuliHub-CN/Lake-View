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


#: 补丁包文件名类型标识（用户 2026-12-13 定义）：
#:   KB + 年份 + 发布时间 + 类型数字
#:   功能更新 = 可被 1 整除的数（取 1）
#:   质量更新 = 可被 5 整除的数（取 5）
#:   安全更新 = 可被 4 整除的数（取 4）
#:   大版本更新 = 形如 27H1（年份 + H + 序号），不带数字标识
#:
#: ⚠️ 整除集合会重叠（20 同时被 1/4/5 整除），所以这里给**固定标识值**，
#:   而不是用发布序号去整除判断 —— 否则同一个包会同时属于三种类型。
#:   优先级：安全 > 质量 > 功能（越具体越优先）。
_TYPE_CODE = {
    "security": "4",     # 安全更新
    "quality": "5",      # 质量更新
    "feature": "1",      # 功能更新
    "hotfix": "1",       # 热修复按功能更新归类（用户未单列）
    "supplement": "1",   # 补充更新同上
}

#: 大版本号形如 27H1 / 26H13 —— 出现即视为大版本更新，文件名尾部用它本身
_MAJOR_RE = r"^\d{2}H\d{1,2}$"


def _is_major_release(build_code: str) -> bool:
    """是否**大版本**更新（例：27H1）。

    判定只用两条，避免把常规副 tag（26H14）误判成大版本：
      **序号为 1（H1）**——该年度第一个包；其它序号一律按类型数字命名。
    2026-12-13 首版曾用「只要是 2位H数字 就是大版本」，结果 26H13/26H14
    全被当成大版本，文件名后缀变成构建号而不是类型数字。
    """
    import datetime as _dt
    import re as _re
    match = _re.match(r"^(\d{2})H(\d{1,2})$", str(build_code or ""))
    if not match:
        return False
    year, seq = int(match.group(1)), int(match.group(2))
    # 只认**年度首版**（H1）：27H1 是大版本，27H2 仍是常规更新。
    # 原先还加了「年份 > 当前年」，导致 27H2 也被判成大版本（2026-12-13 修正）。
    return seq == 1


def _lkp_filename(version: str, build_code: str, update_type: str) -> str:
    """按规则生成补丁包文件名：``KB<YY><MMDD><类型>.lkp``。

    大版本（构建号为 27H1 这类）→ ``KB<YY><MMDD>27H1.lkp``。
    """
    import datetime as _dt
    import re as _re
    now = _dt.datetime.now()
    stamp = "%02d%02d%02d" % (now.year % 100, now.month, now.day)
    kind = str(update_type or "feature").strip().lower()
    if _is_major_release(str(build_code or "")):
        # 年度更新（27H1 这类）**不带 KB 前缀**，签名就是构建号本身
        return "%s.lkp" % build_code
    suffix = _TYPE_CODE.get(kind, "1")
    return "KB%s%s.lkp" % (stamp, suffix)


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
    # 显式级别优先（LAKEVIEW_UPDATE_LEVEL）；否则按类型 + 频道推导
    try:
        from utils.update_level import level_for, normalize_level
        _level = normalize_level(os.environ.get("LAKEVIEW_UPDATE_LEVEL", "")) \
                 or level_for(update_type, os.environ.get("LAKEVIEW_UPDATE_CHANNEL", "release"))
    except Exception:  # noqa: BLE001
        _level = "optional"
    manifest = {
        "level": _level,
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
    target = os.path.join(OUT_DIR, _lkp_filename(version, build_code, update_type))
    tmp = target + ".tmp"
    # 用 LZMA（不是 deflate）：载荷里有 PyInstaller 的 zip 与 Qt DLL，deflate 几乎
    # 压不动（实测 244 MB），LZMA 能压到接近安装包的 166 MB —— 用户要下载它。
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_LZMA) as zf:
        def _put(name: str, data: bytes) -> None:
            info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_LZMA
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
    _write_index(target, version, build_code, update_type)
    return 0


def _write_index(target: str, version: str, build_code: str, update_type: str) -> None:
    """维护补丁索引 ``index.xml``（与 `.lkp` 同目录）。

    为什么用 XML 而不是 JSON：这是**发布侧的交换格式**，要能被手工编辑、
    被非 Python 工具读取、被差分脚本按节点处理；JSON 对"追加一个包"不够
    直观。客户端只做只读解析，不关心节点顺序。

    结构（``<lkp-index version="1">`` 下每个 ``<package>`` 一条，最新在最前）：
        file / version / build / type / released / sha256 / size
    """
    import datetime as _dt
    import xml.etree.ElementTree as ET

    # 索引必须放在**仓库内固定路径**（patches/index.xml），服务才能拿到稳定的
    # raw 地址；Release 资产的 URL 随版本变化，不适合作索引位置。
    patch_dir = os.path.join(ROOT, "patches")
    os.makedirs(patch_dir, exist_ok=True)
    index_path = os.path.join(patch_dir, "index.xml")
    root = ET.Element("lkp-index", {"version": "1"})
    records = []
    if os.path.isfile(index_path):
        try:
            old_root = ET.parse(index_path).getroot()
            for node in list(old_root.findall("package")):
                records.append(dict(node.attrib))
        except Exception:  # noqa: BLE001 - 旧索引损坏则重建，不影响出包
            records = []

    with open(target, "rb") as fh:
        digest = hashlib.sha256()
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)

    # 灰度：LAKEVIEW_ROLLOUT=1..100（缺省 100=全量）。客户端按稳定哈希判定可见性。
    try:
        _rollout = int(os.environ.get("LAKEVIEW_ROLLOUT", "100"))
    except ValueError:
        _rollout = 100
    _rollout = max(1, min(100, _rollout))
    try:
        from utils.update_level import level_for as _lf, normalize_level as _nl
        _level = _nl(os.environ.get("LAKEVIEW_UPDATE_LEVEL", "")) \
                 or _lf(update_type, os.environ.get("LAKEVIEW_UPDATE_CHANNEL", "release"))
    except Exception:  # noqa: BLE001
        _level = "optional"

    entry = {
        "file": os.path.basename(target),
        "version": version,
        "build": build_code,
        "type": update_type,
        "level": _level,
        "rollout": str(_rollout),
        "released": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "sha256": digest.hexdigest(),
        "size": str(os.path.getsize(target)),
        # Release 资产地址（由 publish_release 按 v<VERSION> 上传后可用）；
        # 留空时客户端回退「同目录 + file」解析
        "url": os.environ.get("LAKEVIEW_PATCH_URL", ""),
    }
    # 同一版本/构建号覆盖旧记录（重打包不产生重复条目）
    records = [r for r in records
               if not (r.get("version") == version and r.get("build") == build_code)]
    records.insert(0, entry)

    for item in records:
        ET.SubElement(root, "package", item)
    ET.indent(root, space="  ")
    tree = ET.ElementTree(root)
    tree.write(index_path, encoding="utf-8", xml_declaration=True)
    print("  index.xml 已更新（%d 个补丁包）" % len(records))


if __name__ == "__main__":
    sys.exit(main())
