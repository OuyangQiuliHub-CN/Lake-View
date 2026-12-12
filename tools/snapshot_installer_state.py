#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安装/卸载行为快照工具（**只读**，绝不写注册表）。

用途：在跑安装包之前与之后各拍一次快照，用差异证明安装器到底做了什么，
以及卸载后是否留下残留。

监控范围（针对本项目历史踩过的坑）
  1. ``HKLM\\SOFTWARE\\Classes`` 下 ``Lake View*`` / ``LakeView*`` 开头的键
  2. ``HKCU\\SOFTWARE\\Classes`` 同上（含 ``Applications\\view.exe``）
  3. ``HKCR`` 的 ``.pdf/.md/.txt/.html/.htm`` 默认值 + OpenWithProgIDs
     —— 2026-12-12 起安装器**不应**再写默认打开方式，快照要能证明这一点
  4. ``HKLM/HKCU ...\\Uninstall`` 下的卸载项
  5. ``HKCU\\SOFTWARE\\Lake View``（InstallPath / UserChoice）
  6. 安装目录文件清单（名称 + 大小）
  7. 桌面与开始菜单快捷方式
  8. ``FileExts\\<ext>\\UserChoice``（用户默认应用指向）

用法：
    python tools/snapshot_installer_state.py <输出.json>
"""
from __future__ import annotations

import json
import os
import sys

try:
    import winreg
except ImportError:  # pragma: no cover - 非 Windows
    print("仅支持 Windows")
    sys.exit(2)

APP_DIR = r"C:\Program Files\Lake\Lake View"
EXTS = (".pdf", ".md", ".txt", ".html", ".htm",
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif")
ASSOC_PREFIXES = ("Lake View", "LakeView", "lakeview")


def _read_value(hive, path, name):
    """读取一个注册表值；不存在返回 None（不抛异常）。"""
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ) as k:
            v, _t = winreg.QueryValueEx(k, name)
            return v
    except OSError:
        return None


def _subkeys(hive, path):
    """列出某个键的子键名；键不存在返回空列表。"""
    out = []
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                    i += 1
                except OSError:
                    break
    except OSError:
        pass
    return out


def _tree(hive, root, depth=3, prefix_filter=None):
    """递归收集一个键下（限深度）的所有键路径与值，便于差异对比。"""
    result = {}

    def walk(path, level):
        if level > depth:
            return
        try:
            with winreg.OpenKey(hive, path, 0, winreg.KEY_READ) as k:
                # 读值
                vals = {}
                i = 0
                while True:
                    try:
                        name, val, _t = winreg.EnumValue(k, i)
                        vals[name or "(默认)"] = str(val)
                        i += 1
                    except OSError:
                        break
                if vals:
                    result[path] = vals
        except OSError:
            return
        for sub in _subkeys(hive, path):
            if prefix_filter is not None and level == 0:
                if not any(sub.startswith(p) for p in prefix_filter):
                    continue
            walk(path + "\\" + sub, level + 1)

    walk(root, 0)
    return result


def snapshot():
    snap = {}

    # ① HKLM / HKCU 的 Classes 下与产品相关的自定义键
    snap["hklm_classes_product"] = _tree(
        winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Classes", depth=3,
        prefix_filter=ASSOC_PREFIXES)
    snap["hkcu_classes_product"] = _tree(
        winreg.HKEY_CURRENT_USER, r"SOFTWARE\Classes", depth=3,
        prefix_filter=ASSOC_PREFIXES)

    # ② 扩展名相关的默认值与 OpenWithProgIDs（安装器不应写默认值）
    ext_state = {}
    for ext in EXTS:
        entry = {}
        for hive_name, hive in (("HKCR", winreg.HKEY_CLASSES_ROOT),
                                ("HKCU", winreg.HKEY_CURRENT_USER)):
            path = ext if hive_name == "HKCR" else r"SOFTWARE\Classes" + ext
            entry[hive_name + "_default"] = _read_value(hive, path, "")
            entry[hive_name + "_openwith"] = _tree(
                hive, (path if hive_name == "HKCR"
                       else r"SOFTWARE\Classes" + ext) + r"\OpenWithProgIDs",
                depth=1)
        # UserChoice（用户默认应用）
        entry["userchoice"] = _read_value(
            winreg.HKEY_CURRENT_USER,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\FileExts"
            + ext + r"\UserChoice", "ProgId")
        ext_state[ext] = entry
    snap["extensions"] = ext_state

    # ③ 卸载项
    uninstall = {}
    for hive_name, hive in (("HKLM", winreg.HKEY_LOCAL_MACHINE),
                            ("HKCU", winreg.HKEY_CURRENT_USER)):
        base = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")
        # ⚠️ 卸载项的键名对 Inno Setup 是 `<AppId>_is1`，AppId 可能是 **GUID**
        #    （本项目的就是 `{9C1A...}_is1`），键名里不一定含 "lake"。
        #    因此必须按 **DisplayName / InstallLocation** 识别，否则会漏掉整条卸载项
        #    （首次实测就因此误报「卸载项 0 条」）。
        for sub in _subkeys(hive, base):
            full = base + "\\" + sub
            disp = str(_read_value(hive, full, "DisplayName") or "")
            loc = str(_read_value(hive, full, "InstallLocation") or "")
            uninst = str(_read_value(hive, full, "UninstallString") or "")
            hay = (disp + " " + loc + " " + uninst).lower()
            if "lake view" in hay or "lakeview" in hay:
                uninstall[hive_name + "\\" + sub] = _tree(hive, full, depth=0).get(full, {})
    snap["uninstall_entries"] = uninstall

    # ④ HKCU\SOFTWARE\Lake View（InstallPath）与 HKLM 同名键
    snap["hkcu_software_lakeview"] = _tree(
        winreg.HKEY_CURRENT_USER, r"SOFTWARE\Lake View", depth=2)
    snap["hklm_software_lakeview"] = _tree(
        winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Lake View", depth=2)

    # ⑤ 安装目录文件清单（只列名字与大小，不读内容）
    files = {}
    if os.path.isdir(APP_DIR):
        for dirpath, _dirnames, filenames in os.walk(APP_DIR):
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, APP_DIR)
                try:
                    files[rel] = os.path.getsize(full)
                except OSError:
                    files[rel] = -1
    snap["app_dir_exists"] = os.path.isdir(APP_DIR)
    snap["app_dir_file_count"] = len(files)
    snap["app_dir_files"] = files

    # ⑥ 快捷方式
    shortcuts = {}
    candidates = {
        "desktop": os.path.join(os.path.expanduser("~"), "Desktop"),
        "startmenu": os.path.join(
            os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        "startmenu_all": os.path.join(
            os.environ.get("ProgramData", ""), r"Microsoft\Windows\Start Menu\Programs"),
    }
    for label, base in candidates.items():
        found = []
        if base and os.path.isdir(base):
            for dirpath, _dn, fns in os.walk(base):
                for fn in fns:
                    if "lake" in fn.lower() and fn.lower().endswith(".lnk"):
                        found.append(os.path.join(dirpath, fn))
        shortcuts[label] = found
    snap["shortcuts"] = shortcuts

    return snap


def diff(before, after):
    """输出 before -> after 的差异（精简、可读）。"""
    lines = []
    for key in sorted(set(before) | set(after)):
        b, a = before.get(key), after.get(key)
        if b == a:
            continue
        if isinstance(b, dict) and isinstance(a, dict):
            added = [k for k in a if k not in b]
            removed = [k for k in b if k not in a]
            changed = [k for k in a if k in b and a[k] != b[k]]
            if added:
                lines.append("[%s] + 新增 %d 项" % (key, len(added)))
                for k in added[:12]:
                    lines.append("    + %s = %s" % (k, str(a[k])[:160]))
            if removed:
                lines.append("[%s] - 移除 %d 项" % (key, len(removed)))
                for k in removed[:12]:
                    lines.append("    - %s" % k)
            if changed:
                lines.append("[%s] ~ 变化 %d 项" % (key, len(changed)))
                for k in changed[:12]:
                    lines.append("    ~ %s: %s -> %s" % (
                        k, str(b[k])[:80], str(a[k])[:80]))
        elif isinstance(b, list) and isinstance(a, list):
            added = [x for x in a if x not in b]
            removed = [x for x in b if x not in a]
            if added:
                lines.append("[%s] + %s" % (key, added))
            if removed:
                lines.append("[%s] - %s" % (key, removed))
        else:
            lines.append("[%s] %s -> %s" % (key, str(b)[:100], str(a)[:100]))
    return lines


def main():
    if len(sys.argv) < 2:
        print("用法: python snapshot_installer_state.py <输出.json> [--diff 对照.json]")
        sys.exit(2)
    out_path = sys.argv[1]
    snap = snapshot()
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(snap, fh, ensure_ascii=False, indent=1, sort_keys=True)
    print("快照已写入: %s" % out_path)
    print("  安装目录存在: %s（%d 个文件）" % (
        snap["app_dir_exists"], snap["app_dir_file_count"]))
    print("  HKLM 产品键: %d 条 | HKCU 产品键: %d 条" % (
        len(snap["hklm_classes_product"]), len(snap["hkcu_classes_product"])))
    print("  卸载项: %d 条" % len(snap["uninstall_entries"]))

    if "--diff" in sys.argv:
        idx = sys.argv.index("--diff")
        if idx + 1 < len(sys.argv):
            with open(sys.argv[idx + 1], encoding="utf-8") as fh:
                before = json.load(fh)
            print("\n" + "=" * 70)
            print("差异（对照 %s）" % sys.argv[idx + 1])
            print("=" * 70)
            for line in diff(before, snap):
                print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
