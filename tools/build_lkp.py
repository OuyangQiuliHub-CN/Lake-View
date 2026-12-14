#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 `dist/view-M` 打成 `.lkp`（Lake 更新安装包）。

## 关键约束（2026-12-13 用户定义，迭代了数次，这里记录最终语义）

1. **更新包是累积差异包，不是完整安装包**：
   只装「相对**基线版本**有变化的文件」。用户说的「包含以往所有补丁」指
   **累积**——基线固定为 `patches/baseline/<ver>.json`（当前 1.8.1），
   每次出包都与它比，所以 1.9.2 的包天然覆盖 1.9.1、1.9.0 的全部变化，
   而**不需要**把没变的 Qt DLL 再打一遍。
2. **必须带校验材料**（用户明确要求）：
   - `checksums.sha256` / `checksums.md5`（校验盒，标准 `<hash>  <path>`，
     可用 `sha256sum -c` / `md5sum -c` 直接验）
   - `CA.crt`（若 `setup/_assets/CA.crt` 存在则一并打包；不存在**不伪造**签名链）
3. **索引**：`manifest.json` 记录目标版本、级别、灰度、基线、文件清单、删除列表。
4. **安装包（exe）与此无关**：exe 始终是完整程序，天然包含所有历史内容；
   本工具只负责补丁包。

## 产物

    patches/<KB…>.lkp            ← 发布用（publish_release 上传它）
    setup/release/<同名>.lkp     ← 同一份拷贝，便于本地测试
    patches/index.xml            ← 索引（仓库内固定路径，服务读取）

## 为什么不用 LZMA

差异包通常只有几 MB（DLL 未变则完全不入包），deflate 足够；LZMA 只在数百 MB
的全量包里才有收益，而全量包已被本规则取代。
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
PATCH_DIR = os.path.join(ROOT, "patches")
BASELINE_DIR = os.path.join(PATCH_DIR, "baseline")
ASSETS = os.path.join(ROOT, "setup", "_assets")
FIXED_TIME = (2026, 1, 1, 0, 0, 0)

#: 文件名类型标识（功能 1 / 质量 5 / 安全 4）
_TYPE_CODE = {
    "security": "4",
    "quality": "5",
    "feature": "1",
    "hotfix": "1",
    "supplement": "1",
}


def _version() -> tuple:
    sys.path.insert(0, ROOT)
    from utils.version import MAJOR_VERSION, VERSION
    return VERSION, MAJOR_VERSION


def _is_major_release(build_code: str) -> bool:
    """年度更新判定：``H`` 后的数字是**月份**，``H1`` 即每年 1 月。

    用户 2026-12-13 规则：``27H1`` = 2027 年 1 月，年度包文件名直接用构建号
    （``27H1.lkp``，不带 KB）；其余月份走常规 ``KB<年><月日><类型>.lkp``。
    """
    import re
    match = re.match(r"^(\d{2})H(\d{1,2})$", str(build_code or ""))
    return bool(match) and int(match.group(2)) == 1


def _lkp_filename(version: str, build_code: str, update_type: str) -> str:
    import datetime as _dt
    if _is_major_release(build_code):
        return "%s.lkp" % build_code
    now = _dt.datetime.now()
    stamp = "%02d%02d%02d" % (now.year % 100, now.month, now.day)
    kind = str(update_type or "feature").strip().lower()
    return "KB%s%s.lkp" % (stamp, _TYPE_CODE.get(kind, "1"))


def _sha256_of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _md5_of(path: str) -> str:
    digest = hashlib.md5()  # noqa: S324 - 校验盒按用户要求提供 MD5，仅用于完整性核对
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _vkey(text: str) -> tuple:
    return tuple(int(p) for p in str(text or "").replace("-", ".").split(".") if p.isdigit())


def _load_baseline(current_version: str = "") -> tuple:
    """取**低于当前版本的最低**那份基线，返回 ``(version, {path: sha256})``。

    ## 为什么不是「版本号最高」

    2026-12-14 用户指出「补丁包不能比完整包还大」。实测根因就在这里：
    原来取**最高**基线（当时是已废弃的 1.8.3），于是当前 1.8.2 的 2946 个
    文件被全部判为"变化"→ `.lkp` 244 MB，比完整安装包 166 MB 还大。

    正确语义是：补丁要服务**已装的老用户**，所以基线取**最老的那个已发布
    版本**（`v < current` 中最低者）。这样 1.8.2 的包天然包含 1.8.1 及更早
    的全部变更（用户要求的「累积」），而后发布的新版本不会污染比对。

    实测 1.8.1 → 1.8.2 真实差异只有 4 个文件 / 6.7 MB：Qt 的 DLL、QML、
    图标等 2941 个文件字节完全相同（PyInstaller 构建在这条链上是可复现的）。
    """
    if not os.path.isdir(BASELINE_DIR):
        return "", {}
    names = [n[:-5] for n in os.listdir(BASELINE_DIR) if n.lower().endswith(".json")]
    if not names:
        return "", {}
    names = [n for n in names if _vkey(n) and (not current_version or _vkey(n) < _vkey(current_version))]
    if not names:
        return "", {}
    names.sort(key=_vkey)
    best = names[0]
    try:
        with io.open(os.path.join(BASELINE_DIR, best + ".json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:  # noqa: BLE001
        return "", {}
    files = data.get("files") or {}

    def _sha_of(value) -> str:
        """取出纯 sha256。

        ⚠️ 必须兼容 ``{path: {"sha256":…, "size":…}}``（历史基线就是这个格式）。
        之前直接 ``str(v).lower()`` 会把整个 dict 字符串化，
        与 ``_sha256_of()`` 返回的纯 hex **永不相等** → 2946 个文件全判为
        "变化" → `.lkp` 244 MB 反而大于完整包（2026-12-14 实测定位）。
        """
        if isinstance(value, dict):
            return str(value.get("sha256") or "").strip().lower()
        return str(value or "").strip().lower()

    if isinstance(files, list):
        table = {str(it.get("path")): _sha_of(it)
                 for it in files if it.get("path")}
    else:
        table = {str(k): _sha_of(v) for k, v in files.items()}
    return best, table


def _collect() -> list:
    items = []
    for dirpath, _dirnames, filenames in os.walk(DIST):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, DIST).replace("\\", "/")
            items.append((rel, full))
    items.sort(key=lambda x: x[0])
    return items


def _changelog_notes(version: str) -> str:
    try:
        with io.open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8-sig") as fh:
            content = fh.read()
    except Exception:  # noqa: BLE001
        return ""
    marker = "## [%s]" % version
    start = content.find(marker)
    if start < 0:
        return ""
    nxt = content.find("\n## [", start + 5)
    return content[start:nxt if nxt > 0 else None].strip()


def main() -> int:
    version, build_code = _version()
    if not os.path.isdir(DIST):
        print("错误：dist/view-M 不存在，先构建")
        return 1

    baseline_version, baseline = _load_baseline(version)
    changed, removed, hashes = [], [], {}
    for rel, full in _collect():
        digest = _sha256_of(full)
        hashes[rel] = digest
        if baseline.get(rel) != digest:
            changed.append((rel, full, digest))
    for rel in baseline:
        if rel not in hashes:
            removed.append(rel)

    if not changed and not removed:
        print("  与基线 %s 完全一致，无需出包" % (baseline_version or "（无）"))
        return 0

    update_type = os.environ.get("LAKEVIEW_UPDATE_TYPE", "feature").strip() or "feature"
    try:
        from utils.update_level import level_for, normalize_level
        level = (normalize_level(os.environ.get("LAKEVIEW_UPDATE_LEVEL", ""))
                 or level_for(update_type, os.environ.get("LAKEVIEW_UPDATE_CHANNEL", "release")))
    except Exception:  # noqa: BLE001
        level = "optional"
    try:
        rollout = max(1, min(100, int(os.environ.get("LAKEVIEW_ROLLOUT", "100"))))
    except ValueError:
        rollout = 100

    manifest = {
        "format": "lakeview-update",
        "format_version": 1,
        "version": version,
        "build_code": build_code,
        "update_type": update_type,
        "level": level,
        "rollout": rollout,
        "notes": _changelog_notes(version),
        "min_from": baseline_version or "0.0.0",
        "baseline": baseline_version,
        "requires_ack": False,
        "files": [{"path": rel, "sha256": digest, "size": os.path.getsize(full)}
                  for rel, full, digest in changed],
        "removed": removed,
    }

    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(PATCH_DIR, exist_ok=True)
    name = _lkp_filename(version, build_code, update_type)
    target = os.path.join(PATCH_DIR, name)
    tmp = target + ".tmp"

    sha_lines = ["%s  %s" % (digest, rel) for rel, _f, digest in changed]
    md5_lines = ["%s  %s" % (_md5_of(full), rel) for rel, full, _d in changed]

    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        def _put(inner: str, data: bytes) -> None:
            info = zipfile.ZipInfo(inner, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)

        _put("manifest.json",
             (json.dumps(manifest, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
        _put("checksums.sha256", ("\n".join(sha_lines) + "\n").encode("utf-8"))
        _put("checksums.md5", ("\n".join(md5_lines) + "\n").encode("utf-8"))
        ca = os.path.join(ASSETS, "CA.crt")
        if os.path.isfile(ca):
            with open(ca, "rb") as fh:
                _put("CA.crt", fh.read())
        eula = os.path.join(ASSETS, "使用条款.txt")
        if os.path.isfile(eula):
            with open(eula, "rb") as fh:
                _put("EULA.txt", fh.read())
        for rel, full, _digest in changed:
            with open(full, "rb") as fh:
                _put("payload/" + rel, fh.read())

    size_bytes = os.path.getsize(tmp)
    size_mb = size_bytes / 1048576.0

    # 硬闸门：补丁包**必须显著小于**完整安装包，否则"独立更新"没有意义。
    # 2026-12-14 用户明确要求；基线选错时就表现为 `.lkp` 244 MB > exe 166 MB。
    exe_size = 0
    try:
        for name in os.listdir(OUT_DIR):
            if name.lower().endswith(".exe"):
                exe_size = max(exe_size, os.path.getsize(os.path.join(OUT_DIR, name)))
    except Exception:  # noqa: BLE001
        exe_size = 0
    if exe_size and size_bytes >= exe_size * 0.95:
        os.remove(tmp)
        print("  ✗ 补丁包 %.1f MB 不显著小于完整包 %.1f MB，已放弃生成"
              % (size_mb, exe_size / 1048576.0))
        print("    原因通常是基线选择错误或差异退化（%d 个文件被判为变化）"
              % len(changed))
        print("    已装用户请改用完整安装包升级")
        return 2

    os.replace(tmp, target)
    try:
        import shutil
        shutil.copy2(target, os.path.join(OUT_DIR, name))
    except Exception:  # noqa: BLE001
        pass

    print("  .lkp: %s（基线 %s → 变化 %d / 删除 %d，%.1f MB）"
          % (name, baseline_version or "无（退化为全量）",
             len(changed), len(removed), size_mb))
    print("  校验盒: sha256 %d 条 + md5 %d 条%s"
          % (len(changed), len(md5_lines),
             "，含 CA.crt" if os.path.isfile(os.path.join(ASSETS, "CA.crt")) else "（无 CA.crt）"))
    _write_index(target, version, build_code, update_type, level, rollout)
    return 0


def _write_index(target: str, version: str, build_code: str, update_type: str,
                 level: str, rollout: int) -> None:
    """维护补丁索引 ``patches/index.xml``（仓库内固定路径，服务可稳定读取）。"""
    import datetime as _dt
    import xml.etree.ElementTree as ET

    index_path = os.path.join(PATCH_DIR, "index.xml")
    records = []
    if os.path.isfile(index_path):
        try:
            for node in list(ET.parse(index_path).getroot().findall("package")):
                records.append(dict(node.attrib))
        except Exception:  # noqa: BLE001
            records = []

    entry = {
        "file": os.path.basename(target),
        "version": version,
        "build": build_code,
        "type": update_type,
        "level": level,
        "rollout": str(rollout),
        "released": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "sha256": _sha256_of(target),
        "size": str(os.path.getsize(target)),
        # 最低程序版本：低于它的客户端应显示「需要更高程序版本」而不是硬装
        "min_app": os.environ.get("LAKEVIEW_MIN_APP", ""),
        "url": os.environ.get("LAKEVIEW_PATCH_URL", ""),
    }
    records = [r for r in records
               if not (r.get("version") == version and r.get("build") == build_code)]
    records.insert(0, entry)

    root = ET.Element("lkp-index", {"version": "1"})
    for item in records:
        ET.SubElement(root, "package", item)
    ET.indent(root, space="  ")
    ET.ElementTree(root).write(index_path, encoding="utf-8", xml_declaration=True)
    print("  index.xml 已更新（%d 个补丁包）" % len(records))


if __name__ == "__main__":
    sys.exit(main())
