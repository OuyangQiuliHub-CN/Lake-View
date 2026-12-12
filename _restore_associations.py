#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""恢复被「卸载程序」清空的文件关联（**默认 dry-run，只打印不写**）。

背景（2026-12 事故）
-------------------
本机 ``HKCU\\Software\\Classes`` 下的 5 个分组 ProgID 与全部本产品 ``.ext``
默认值曾被整块清空。经只读排查，这批删除**只可能**来自
``LakeViewInstaller.iss::InitializeUninstaller()``（第 1232-1270 行）——它用
``RegDeleteKeyIncludingSubkeys`` 逐个删 ``Lake View.PDF/MD/Text/Web/Image``、
``Applications\\view.exe``、``LakeView.Document``，再 ``RemoveOwnAssociationValues``
逐值清默认值并删 ``UserChoice``。Python 侧唯一能删键的是
``purge_legacy_progid()``（写死 ``LakeView.Document``），无法删分组 ProgID。

本脚本把这批关联按产品语义写回去，**不碰**任何不属于本产品的扩展名。

用法
----
只打印计划（**完全不读也不写注册表**，可在任何机器上安全跑）::

    python _restore_associations.py --plan-only

dry-run（只读注册表，逐条打印「旧值 → 新值」，**不写**）::

    python _restore_associations.py

真正写入（需明确确认后才允许执行）::

    python _restore_associations.py --apply

可选参数::

    --exe "D:\\path\\to\\install"     覆盖安装目录（默认 C:\\Program Files\\Lake\\Lake View）
    --ico "D:\\path\\to\\_internal"   覆盖图标目录（默认 <exe>\\_internal）
    --with-web-exts                  同时恢复 .html/.htm/.xhtml/.mhtml 的默认值
    --with-app-reg                   同时恢复 Applications\\view.exe 应用注册（HKLM 需管理员）

安全设计（硬约束，代码里有断言兜底）
------------------------------------
1. **默认 dry-run**：不加 ``--apply`` 绝不调用任何写 API。
2. **不写 UserChoice**：事故中 ``.jpg`` 的 ``UserChoice`` 被删；UserChoice 带
   ``Hash`` 校验、删了无法原样重建，写完默认值后行为等效，故一律不碰。
3. **不重建** ``LakeView.Document``（产品终态就是删它）。
4. **不动** ``.png`` / ``.gif`` / ``.webp`` / ``.bmp`` / ``.tiff`` / ``.jpeg``
   之外的非本产品扩展名；``.jpeg`` 属于本产品图片组，按清单恢复。
5. 幂等：已是目标值就跳过，重复执行不会产生差异。
"""

from __future__ import annotations

import argparse
import os
import sys

DEFAULT_EXE = r"C:\Program Files\Lake\Lake View"
VIEW_EXE = "view.exe"

# 5 个分组 ProgID：ProgID -> (显示名, 图标文件)
PROG_IDS = (
    ("Lake View.PDF", "PDF 文件", "pdf_icon.ico"),
    ("Lake View.MD", "Markdown 文档", "md_icon.ico"),
    ("Lake View.Text", "纯文本文档", "txt_icon.ico"),
    ("Lake View.Web", "网页文档", "web_icon.ico"),
    ("Lake View.Image", "图片文件", "image_icon.ico"),
)

# 扩展名默认值（**只含本产品且事故中被清空的**）
EXT_DEFAULTS = (
    (".pdf", "Lake View.PDF"),
    (".md", "Lake View.MD"),
    (".txt", "Lake View.Text"),
    (".jpg", "Lake View.Image"),
    (".jpeg", "Lake View.Image"),
)

# .tif：事故前是旧通用 ProgID（错误图标），产品终态应改写为图片分组
TIF_EXT = ".tif"
TIF_FROM_LEGACY = "LakeView.Document"
TIF_TO = "Lake View.Image"

# 清单外、默认不动：事故前这些扩展名的默认值就不是本产品的
# （``.jpeg`` 属图片分组、在 EXT_DEFAULTS 里，故**不在**此列）
NO_TOUCH_EXTS = (".png", ".gif", ".webp", ".bmp", ".tiff", ".tga", ".ico",
                 ".svg", ".xpm", ".pbm", ".pgm", ".ppm", ".wbmp", ".jfif")

WEB_EXTS = (".html", ".htm", ".xhtml", ".mhtml")

CLASSES = r"Software\Classes"


# ══════════════════════ 计划构造（纯函数，不读不写注册表）══════════════════════

def build_restore_plan(exe: str = DEFAULT_EXE, ico: str = "",
                       with_web_exts: bool = False,
                       with_app_reg: bool = False) -> list:
    """构造恢复计划（**纯函数**：不导入 winreg、不读写注册表）。

    Args:
        exe: 安装目录（含 ``view.exe``）。
        ico: 图标目录；空串等价于 ``<exe>\\_internal``。
        with_web_exts: 是否同时写 ``.html/.htm/.xhtml/.mhtml`` 的默认值。
        with_app_reg: 是否写 ``Applications\\view.exe`` 应用注册（HKLM，需管理员）。

    Returns:
        list[dict]: 每项为 ``{"kind","root","subkey","name","data","type","note"}``，
        ``kind`` 取 ``"value"``（写值）或 ``"key"``（仅建键）。
    """
    ico_dir = ico or os.path.join(exe, "_internal")
    command = '"%s" "%%1"' % os.path.join(exe, VIEW_EXE)
    ops = []

    # ① 5 个分组 ProgID：默认值 + DefaultIcon + shell\open\command
    for prog_id, display, icon in PROG_IDS:
        base = "%s\\%s" % (CLASSES, prog_id)
        ops.append({"kind": "value", "root": "HKCU", "subkey": base,
                    "name": "", "data": display, "type": "REG_SZ",
                    "note": "%s 显示名" % prog_id})
        ops.append({"kind": "value", "root": "HKCU",
                    "subkey": base + r"\DefaultIcon", "name": "",
                    "data": '"%s"' % os.path.join(ico_dir, icon),
                    "type": "REG_SZ", "note": "%s 图标" % prog_id})
        ops.append({"kind": "value", "root": "HKCU",
                    "subkey": base + r"\shell\open\command", "name": "",
                    "data": command, "type": "REG_SZ",
                    "note": "%s 打开命令" % prog_id})

    # ② 扩展名默认值 + OpenWithProgIDs 空值条目
    ext_pairs = list(EXT_DEFAULTS)
    if with_web_exts:
        for ext in WEB_EXTS:
            ext_pairs.append((ext, "Lake View.Web"))
    ext_pairs.append((TIF_EXT, TIF_TO))
    for ext, prog_id in ext_pairs:
        ext_key = "%s\\%s" % (CLASSES, ext)
        note = "%s 默认值" % ext
        if ext == TIF_EXT:
            note = "%s 默认值（旧通用 ProgID → 图片分组）" % ext
        ops.append({"kind": "value", "root": "HKCU", "subkey": ext_key,
                    "name": "", "data": prog_id, "type": "REG_SZ",
                    "note": note})
        ops.append({"kind": "value", "root": "HKCU",
                    "subkey": ext_key + r"\OpenWithProgIDs", "name": prog_id,
                    "data": "", "type": "REG_SZ",
                    "note": "%s 的「打开方式」条目" % ext})

    # ③ 可选：应用注册（让「打开方式」列出本程序）
    if with_app_reg:
        app_key = "%s\\Applications\\%s" % (CLASSES, VIEW_EXE)
        ops.append({"kind": "value", "root": "HKCU", "subkey": app_key,
                    "name": "", "data": "Lake View", "type": "REG_SZ",
                    "note": "应用注册显示名"})
        ops.append({"kind": "value", "root": "HKCU",
                    "subkey": app_key + r"\shell\open\command", "name": "",
                    "data": command, "type": "REG_SZ",
                    "note": "应用注册打开命令"})
        ops.append({"kind": "value", "root": "HKCU",
                    "subkey": app_key + r"\DefaultIcon", "name": "",
                    "data": '"%s"' % os.path.join(ico_dir, "view_icon.ico"),
                    "type": "REG_SZ", "note": "应用注册图标"})

    _assert_safe(ops)
    return ops


def _assert_safe(ops) -> None:
    """硬约束自检：绝不生成 UserChoice / 旧通用 ProgID / 清单外扩展名的写入。"""
    for op in ops:
        key = op["subkey"].lower()
        assert "userchoice" not in key, "拒绝生成 UserChoice 写入: %r" % (op,)
        assert not key.endswith("lakeview.document"), (
            "拒绝重建旧通用 ProgID: %r" % (op,))
        assert op["root"] == "HKCU", "只允许写 HKCU: %r" % (op,)
        for ext in NO_TOUCH_EXTS:
            assert not key.startswith(("%s\\%s" % (CLASSES, ext)).lower()), (
                "拒绝写清单外扩展名 %s: %r" % (ext, op))


# ══════════════════════ 注册表只读（dry-run 用）══════════════════════

def _read_current(op) -> object:
    """只读读取该操作当前的值；键/值不存在返回 ``None``。"""
    try:
        import winreg
    except ImportError:
        return None
    root = getattr(winreg, "HKEY_CURRENT_USER")
    try:
        with winreg.OpenKey(root, op["subkey"], 0, winreg.KEY_READ) as key:
            value, _typ = winreg.QueryValueEx(key, op["name"])
            return value
    except FileNotFoundError:
        return None
    except OSError:
        return None


def _print_row(op, current, apply_mode: bool) -> None:
    """打印一条「旧值 → 新值」。"""
    old = "<键/值不存在>" if current is None else repr(current)
    new = repr(op["data"])
    if current == op["data"]:
        state = "已正确，跳过"
    elif apply_mode:
        state = "写入"
    else:
        state = "待写入"
    print("  [%s] %s\\%s\\%s\n        旧值 %s\n        新值 %s   (%s)"
          % (state, op["root"], op["subkey"], op["name"] or "<默认>", old, new,
             op["note"]))


# ══════════════════════ 写入（仅 --apply）══════════════════════

def apply_plan(ops) -> list:
    """按计划写入 HKCU（**仅在 ``--apply`` 时调用**）。

    Returns:
        list[str]: 失败条目说明（空列表表示全部成功）。
    """
    import winreg
    failures = []
    for op in ops:
        subkey, name = op["subkey"], op["name"]
        data = op["data"]
        try:
            key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0,
                                     winreg.KEY_SET_VALUE)
            try:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, data)
            finally:
                winreg.CloseKey(key)
        except OSError as exc:
            failures.append("%s\\%s [%s] -> %r" % (subkey, name or "<默认>",
                                                   exc, data))
    return failures


def notify_shell() -> None:
    """通知外壳刷新关联 / 图标缓存（仅 Windows，异常一律吞掉）。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x2000, 0, 0)
    except Exception:  # noqa: BLE001
        pass


# ══════════════════════ main ══════════════════════

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="恢复被卸载程序清空的 Lake View 文件关联（默认 dry-run）")
    parser.add_argument("--apply", action="store_true",
                        help="真正写入注册表（默认只打印，不写）")
    parser.add_argument("--plan-only", action="store_true",
                        help="只打印计划，完全不读也不写注册表")
    parser.add_argument("--exe", default=DEFAULT_EXE,
                        help="安装目录（默认 %r）" % DEFAULT_EXE)
    parser.add_argument("--ico", default="",
                        help="图标目录（默认 <exe>\\_internal）")
    parser.add_argument("--with-web-exts", action="store_true",
                        help="同时恢复 .html/.htm/.xhtml/.mhtml 默认值")
    parser.add_argument("--with-app-reg", action="store_true",
                        help="同时恢复 Applications\\view.exe 应用注册")
    args = parser.parse_args(argv)

    ico_dir = args.ico or os.path.join(args.exe, "_internal")
    view_exe = os.path.join(args.exe, VIEW_EXE)

    print("=" * 78)
    print("Lake View 文件关联恢复脚本")
    print("=" * 78)
    print("模式      : %s" % ("APPLY（真正写入）" if args.apply
                             else ("PLAN-ONLY（不碰注册表）" if args.plan_only
                                   else "DRY-RUN（只读，不写）")))
    print("安装目录  : %s   %s" % (args.exe,
                                  "(view.exe 存在)" if os.path.exists(view_exe)
                                  else "(!! view.exe 不存在)"))
    print("图标目录  : %s" % ico_dir)
    missing_icons = [icon for _p, _d, icon in PROG_IDS
                     if not os.path.exists(os.path.join(ico_dir, icon))]
    if missing_icons:
        print("!! 缺少图标文件: %s（脚本仍会写入路径，显示时会回落到通用图标）"
              % ", ".join(missing_icons))

    ops = build_restore_plan(args.exe, args.ico, args.with_web_exts,
                             args.with_app_reg)
    print("\n计划共 %d 条写入（5 个分组 ProgID + 扩展名默认值 + OpenWithProgIDs）"
          % len(ops))
    print("-" * 78)

    if args.plan_only:
        for op in ops:
            _print_row(op, None, False)
        print("-" * 78)
        print("plan-only：以上为将要写入的内容，未读取也未写入任何注册表项。")
        return 0

    changed = 0
    for op in ops:
        current = _read_current(op)
        _print_row(op, current, args.apply)
        if current != op["data"]:
            changed += 1

    print("-" * 78)
    if not args.apply:
        print("dry-run 结束：需写入 %d 条，实际写入 0 条。" % changed)
        print("确认无误后再执行：python _restore_associations.py --apply")
        return 0

    failures = apply_plan(ops)
    print("apply 结束：计划 %d 条，需变更 %d 条，失败 %d 条。"
          % (len(ops), changed, len(failures)))
    for item in failures:
        print("  失败: %s" % item)
    if not failures:
        notify_shell()
        print("已通知外壳刷新关联/图标缓存（SHChangeNotify）。")
        print("提示：.jpg 的 UserChoice 未重建（带 Hash 校验，无法原样恢复）；"
              "默认值已写回，行为等效。")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
