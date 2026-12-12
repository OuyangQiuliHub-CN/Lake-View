# -*- coding: utf-8 -*-
"""QA — 文件关联图标 / 打开方式绑定静态测试（纯函数，绝不写注册表）。

验证 utils.file_association 的两组行为：

1. ``build_association_plan`` 对每种类型使用分组 ProgID 与专属 ICO，并写入
   ``Applications\\view.exe\\SupportedTypes`` 让「打开方式」列出本程序；
2. Win10/11 的 ``UserChoice`` 清理规则：只有「本程序自己的残留」或「用户本次
   显式勾选（force_clear）」才生成 ``delete_key``，且该操作受白名单严格限制。

安全约定：本文件**只调用纯函数**（``build_association_plan`` /
``_is_userchoice_key``）与**只读**函数；白名单用例传入的是**不存在**的伪造
键路径，即便断言逻辑本身出错也不会删除本机任何真实键。

运行（隔离、只读）：
    D:/App/Python/3.13.3/python.exe qa_file_assoc_icons_tests.py
"""

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# 生产机红线：**整体替换** winreg（必须在导入 utils.file_association 之前），
# 并在入口断言拿到的确实是假件 —— 本文件会调用 repair_legacy_bindings /
# apply_association_plan，绝不能落到真实注册表上。
from tests._fake_winreg import (  # noqa: E402
    assert_fake_winreg, install_fake_winreg, print_readonly_snapshot)

WINREG = install_fake_winreg()
assert_fake_winreg()

from utils import file_association as fa  # noqa: E402

_RESULTS = []


def run(name, fn):
    try:
        fn()
        _RESULTS.append((name, True, ""))
        print("[PASS] %s" % name)
    except AssertionError as e:
        _RESULTS.append((name, False, str(e)))
        print("[FAIL] %s : %s" % (name, e))
    except Exception as e:  # noqa: BLE001
        _RESULTS.append((name, False, repr(e)))
        print("[FAIL] %s : %r" % (name, e))


def ok(cond, msg):
    assert cond, msg


def eq(a, b, msg):
    assert a == b, "%s (期望 %r, 实际 %r)" % (msg, b, a)


def plan_for(checked, userchoice=None, force_clear=()):
    return fa.build_association_plan(
        checked,
        executable=r"C:\Program Files\Lake View\view.exe",
        userchoice=userchoice, force_clear=force_clear)


def ops_of(plan, key, name=""):
    return [op for op in plan if op.get("key") == key and op.get("name") == name]


def delete_keys(plan, ext):
    """返回计划中针对该扩展名的 delete_key 操作列表。"""
    target = fa.USERCHOICE_ROOT + "\\" + ext + "\\UserChoice"
    return [op for op in plan
            if op.get("op") == "delete_key" and op.get("key") == target]


def test_txt_uses_text_progid_and_icon():
    plan = plan_for({".txt": True})
    ext = ops_of(plan, r"Software\Classes\.txt")
    eq(len(ext), 1, ".txt 应恰好写一个默认值")
    eq(ext[0]["data"], fa.PROG_TEXT, ".txt 默认 ProgID 应为 Lake View.Text")
    icon = ops_of(plan, r"Software\Classes\%s\DefaultIcon" % fa.PROG_TEXT)
    eq(len(icon), 1, "应写入 Lake View.Text 的 DefaultIcon")
    ok("txt_icon.ico" in icon[0]["data"], "TXT ProgID 图标应为 txt_icon.ico")


def test_image_not_registered_as_default():
    """图片**不注册为默认打开方式**：即使 checked 里出现图片也完全忽略。

    产品语义（2026-11-29）：安装程序不写默认关联；设置页只让用户勾选非图片类型；
    图片仅保留在 SupportedTypes 里供「打开方式」选择。
    """
    plan = plan_for({".png": True, ".jpg": True})
    for ext in (".png", ".jpg"):
        eq(ops_of(plan, r"Software\Classes\%s" % ext), [],
           "%s 不应写 .ext 默认值" % ext)
        eq([op for op in plan
            if op.get("key", "").startswith(r"Software\Classes\%s\\" % ext)],
           [], "%s 不应写 OpenWithProgIDs 等子键" % ext)
        eq(delete_keys(plan, ext), [], "%s 不应生成 delete_key" % ext)
        eq([op for op in plan
            if op.get("op") == "restore" and op.get("ext") == ext],
           [], "%s 不应生成 restore" % ext)
    # 图片分组 ProgID 也不会被这个纯函数写入（改由启动自愈按需写入）
    ok(not ops_of(plan, r"Software\Classes\%s" % fa.PROG_IMAGE),
       "不应写 Lake View.Image ProgID 键")
    # 但 SupportedTypes 仍覆盖全部扩展名（含图片）
    supported = {op["name"] for op in plan
                 if op.get("key")
                 == r"Software\Classes\Applications\view.exe\SupportedTypes"}
    ok(".png" in supported and ".jpg" in supported,
       "SupportedTypes 应包含图片扩展名")


def test_association_extensions_partition():
    """ASSOCIATION_EXTENSIONS 与 IMAGE_EXTENSIONS 必须恰好分割 24 项目录。"""
    eq(set(fa.ASSOCIATION_EXTENSIONS) & set(fa.IMAGE_EXTENSIONS), set(),
       "两组不得重叠")
    eq(set(fa.ASSOCIATION_EXTENSIONS) | set(fa.IMAGE_EXTENSIONS),
       set(fa.all_extensions()), "两组并集应为全部扩展名")
    eq(len(fa.ASSOCIATION_EXTENSIONS), 7, "非图片类型应为 7 个")
    # 19 = 原 17 个 + 2026-12 媒体批次新增的 .heic / .heif
    eq(len(fa.IMAGE_EXTENSIONS), 19, "图片类型应为 19 个")
    eq(tuple(fa.DEFAULT_ENABLED_EXTENSIONS), (".pdf", ".md"),
       "默认勾选应与安装向导一致（PDF / MD）")
    for ext in fa.ASSOCIATION_EXTENSIONS:
        ok(fa.prog_id_for_ext(ext) != fa.PROG_IMAGE,
           "%s 不应落到 Lake View.Image" % ext)


def test_all_association_exts_get_default_and_openwith():
    """7 个非图片类型勾选后，每个都应写默认值 + OpenWithProgIDs。"""
    checked = {ext: True for ext in fa.ASSOCIATION_EXTENSIONS}
    plan = plan_for(checked)
    for ext in fa.ASSOCIATION_EXTENSIONS:
        defaults = ops_of(plan, r"Software\Classes\%s" % ext)
        eq(len(defaults), 1, "%s 应写 1 条默认值" % ext)
        eq(defaults[0]["data"], fa.prog_id_for_ext(ext),
           "%s 默认值应为分组 ProgID" % ext)
        ow = ops_of(plan, r"Software\Classes\%s\OpenWithProgIDs" % ext,
                    fa.prog_id_for_ext(ext))
        eq(len(ow), 1, "%s 应写 OpenWithProgIDs" % ext)


def test_web_uses_web_progid_and_icon():
    plan = plan_for({".html": True})
    ext = ops_of(plan, r"Software\Classes\.html")
    eq(ext[0]["data"], fa.PROG_WEB, ".html 应使用 Lake View.Web")
    icon = ops_of(plan, r"Software\Classes\%s\DefaultIcon" % fa.PROG_WEB)
    ok("web_icon.ico" in icon[0]["data"], "网页 ProgID 图标应为 web_icon.ico")


def test_pdf_md_icons():
    for ext, progid, icon_name in (
            (".pdf", fa.PROG_PDF, "pdf_icon.ico"),
            (".md", fa.PROG_MD, "md_icon.ico")):
        plan = plan_for({ext: True})
        icon = ops_of(plan, r"Software\Classes\%s\DefaultIcon" % progid)
        ok(icon_name in icon[0]["data"], "%s 图标应为 %s" % (ext, icon_name))


def test_supported_types_all_extensions():
    checked = {".txt": True}
    plan = plan_for(checked)  # SupportedTypes 应与勾选无关
    supported = [op for op in plan
                 if op.get("key") == r"Software\Classes\Applications\view.exe\SupportedTypes"]
    names = {op["name"] for op in supported}
    eq(names, set(fa.all_extensions()), "SupportedTypes 应覆盖全部 24 种扩展名")


def test_no_generic_progid_for_ext_defaults():
    plan = plan_for({".txt": True, ".html": True})
    for ext in (".txt", ".html"):
        op = ops_of(plan, r"Software\Classes\%s" % ext)[0]
        ok(op["data"] != fa.LEGACY_PROG_ID,
           "%s 不应再写旧通用 ProgID" % ext)
        ok(op.get("prog_id") == fa.prog_id_for_ext(ext),
           "%s 应带分组 prog_id 供备份/恢复使用" % ext)


def test_uncheck_deletes_both_progids():
    plan = plan_for({".txt": False})
    ow = r"Software\Classes\.txt\OpenWithProgIDs"
    deleted = {op["name"] for op in plan
               if op.get("op") == "delete_value" and op.get("key") == ow}
    ok(fa.PROG_TEXT in deleted, "取消勾选应删除分组 ProgID")
    ok(fa.LEGACY_PROG_ID in deleted, "取消勾选应删除旧通用 ProgID")


def test_icon_files_exist_in_project():
    for icon in set(fa.ICON_FILES.values()) | {fa.GENERIC_ICON}:
        ok(os.path.exists(os.path.join(ROOT, icon)), "缺少图标文件: %s" % icon)


# ── UserChoice 清理规则（Win10/11 图标不生效的根因）────────────────────

def test_txt_own_userchoice_generates_delete_key():
    """勾选 TXT 且 UserChoice=Applications\\view.exe（本程序自己的残留）→ 删它。"""
    plan = plan_for({".txt": True},
                    userchoice={".txt": fa.APP_PROG_ID})
    keys = delete_keys(plan, ".txt")
    eq(len(keys), 1, "应生成 1 条 .txt\\UserChoice 删除操作")
    eq(keys[0]["key"],
       r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\UserChoice",
       "delete_key 应指向 .txt 的 UserChoice 子键")


def test_legacy_progid_userchoice_generates_delete_key():
    """旧通用 ProgID 的 UserChoice 同样属于本程序，也应清理。"""
    plan = plan_for({".txt": True},
                    userchoice={".txt": fa.LEGACY_PROG_ID})
    eq(len(delete_keys(plan, ".txt")), 1,
       "旧通用 ProgID 的 UserChoice 应被删除")


def test_foreign_userchoice_not_deleted_without_force():
    """UserChoice=MSEdgeHTM（别家程序）且未显式勾选 → 绝不抢占。"""
    plan = plan_for({".txt": True}, userchoice={".txt": "MSEdgeHTM"})
    eq(len(delete_keys(plan, ".txt")), 0,
       "未显式勾选时不得删除别家程序的 UserChoice")


def test_foreign_userchoice_deleted_when_forced():
    """用户本次显式勾选（force_clear）→ 允许覆盖别家程序的 UserChoice。"""
    plan = plan_for({".txt": True}, userchoice={".txt": "MSEdgeHTM"},
                    force_clear={".txt"})
    keys = delete_keys(plan, ".txt")
    eq(len(keys), 1, "force_clear 中的扩展名应生成删除操作")
    eq(keys[0].get("reason"), "forced", "删除原因应标记为 forced")


def test_uncheck_removes_own_userchoice():
    """取消勾选且 UserChoice 正是我们写的分组 ProgID → 对称撤销。"""
    plan = plan_for({".txt": False}, userchoice={".txt": fa.PROG_TEXT})
    eq(len(delete_keys(plan, ".txt")), 1,
       "取消勾选应删除自己写入的 UserChoice")


def test_uncheck_keeps_foreign_userchoice():
    """取消勾选但 UserChoice 是别家程序 → 不动。"""
    plan = plan_for({".txt": False}, userchoice={".txt": "MSEdgeHTM"})
    eq(len(delete_keys(plan, ".txt")), 0,
       "取消勾选不得删除别家程序的 UserChoice")


def test_no_userchoice_snapshot_means_no_delete():
    """未提供 userchoice 快照（旧调用方式）→ 不生成任何删除操作。"""
    plan = plan_for({".txt": True})
    eq(len(delete_keys(plan, ".txt")), 0,
       "无 userchoice 快照时不应生成删除操作")


def test_grouped_icon_paths_resolve_to_ico_files():
    """分组 ProgID 的 DefaultIcon 必须指向存在的专属 ICO（源码直跑路径）。"""
    for ext, progid, icon_name in (
            (".txt", fa.PROG_TEXT, "txt_icon.ico"),
            (".html", fa.PROG_WEB, "web_icon.ico"),
            (".pdf", fa.PROG_PDF, "pdf_icon.ico")):
        plan = plan_for({ext: True})
        icon = ops_of(plan, r"Software\Classes\%s\DefaultIcon" % progid)
        eq(len(icon), 1, "%s 应写入一条 DefaultIcon" % progid)
        path = icon[0]["data"].strip('"')
        ok(path.endswith(icon_name),
           "%s 图标应为 %s（实际 %s）" % (progid, icon_name, path))
        ok(os.path.exists(path), "图标文件应真实存在: %s" % path)
    # 图片专属图标同样随包发布（其 ProgID 由启动自愈按需写入，不在计划里）
    image_icon = fa._icon_path("image_icon.ico")
    ok(image_icon is not None and os.path.exists(image_icon),
       "图片专属图标 image_icon.ico 应存在")


# ── 启动自愈（全 mock，绝不写注册表）─────────────────────────────────

class _Patched:
    """临时替换模块属性，退出时精确还原。"""

    def __init__(self, module, **attrs):
        self.module = module
        self.new = attrs
        self.old = {}

    def __enter__(self):
        for name, value in self.new.items():
            self.old[name] = getattr(self.module, name)
            setattr(self.module, name, value)
        return self

    def __exit__(self, *_exc):
        for name, value in self.old.items():
            setattr(self.module, name, value)
        return False


def _run_repair(userchoice_map, effective_map=None, icon_available=True):
    """全 mock 跑一次 repair_legacy_bindings，返回 (repaired, writes, deletes, notify)。"""
    writes, deletes, notify = [], [], []
    if effective_map is None:
        effective_map = dict(userchoice_map)

    with _Patched(
            fa,
            read_userchoice_progid=lambda ext: userchoice_map.get(ext),
            read_effective_progid=lambda ext: effective_map.get(ext),
            _read_value=lambda key, name: None,
            _set_value=lambda key, name, reg_type, data: writes.append(
                (key, name, data)),
            _delete_value=lambda key, name: deletes.append((key, name)),
            _delete_userchoice_key=lambda key: deletes.append(
                (key, "<delete_key>")),
            _icon_path=(lambda icon_file, executable=None:
                        os.path.join(ROOT, icon_file) if icon_available else None),
            notify_shell_assoc_changed=lambda: notify.append(1)):
        repaired = fa.repair_legacy_bindings(
            r"C:\Program Files\Lake View\view.exe")
    return repaired, writes, deletes, notify


def test_repair_app_progid_userchoice():
    """UserChoice=Applications\\view.exe → 升级为分组 ProgID 并清理 UserChoice。"""
    repaired, writes, deletes, notify = _run_repair(
        {".txt": fa.APP_PROG_ID})
    eq(repaired, 1, "应修复 1 个扩展名")
    defaults = [w for w in writes
                if w[0] == r"Software\Classes\.txt" and w[1] == ""]
    eq(len(defaults), 1, "应写 .txt 默认值")
    eq(defaults[0][2], fa.PROG_TEXT, ".txt 默认值应为 Lake View.Text")
    ok((fa.userchoice_key(".txt"), "<delete_key>") in deletes,
       "应删除 .txt 的 UserChoice")
    eq(len(notify), 1, "修复成功后应刷新外壳 1 次")


def test_repair_legacy_effective_without_userchoice():
    """UserChoice 缺失但 effective == LakeView.Document → 同样升级（图标修复）。"""
    repaired, writes, deletes, notify = _run_repair(
        {}, effective_map={".tga": fa.LEGACY_PROG_ID})
    eq(repaired, 1, "旧通用 ProgID 残留应被升级 1 个")
    defaults = [w for w in writes
                if w[0] == r"Software\Classes\.tga" and w[1] == ""]
    eq(len(defaults), 1, "应写 .tga 默认值（图片类型也允许，这是修复用户已做的选择）")
    eq(defaults[0][2], fa.PROG_IMAGE, ".tga 应升级为 Lake View.Image")
    # UserChoice 不存在时删除是 no-op，不得报错（mock 下记录一次调用即可）
    eq(notify, [1], "修复成功后应刷新外壳")


def test_repair_foreign_effective_untouched():
    """effective 指向别家程序（如 pngfile）→ 零动作。"""
    repaired, writes, deletes, notify = _run_repair(
        {}, effective_map={".png": "pngfile", ".pdf": "MSEdgePDF"})
    eq(repaired, 0, "别家程序的生效 ProgID 不应被修复")
    eq(writes, [], "不得写入任何键")
    eq(deletes, [], "不得删除任何键")
    eq(notify, [], "修复数为 0 时不刷新外壳")


def test_repair_missing_icon_falls_back():
    """缺专属 ico **不再跳过**：DefaultIcon 回退 ``"view.exe",0``，仍完成升级。

    产品要求（2026-12 修订）：放弃修复等于让用户继续看到错误的通用图标；
    回退到 exe 内嵌图标仍是一个真实存在的图标，不会把关联改成「无图标」。
    """
    repaired, writes, deletes, notify = _run_repair(
        {".txt": fa.APP_PROG_ID}, icon_available=False)
    eq(repaired, 1, "缺专属 ico 时仍应修复 1 项")
    defaults = [w for w in writes
                if w[0] == r"Software\Classes\.txt" and w[1] == ""]
    eq(len(defaults), 1, "仍应写 .txt 默认值")
    eq(defaults[0][2], fa.PROG_TEXT, ".txt 默认值仍应为 Lake View.Text")
    icons = [w for w in writes
             if w[0] == r"Software\Classes\%s\DefaultIcon" % fa.PROG_TEXT]
    eq(len(icons), 1, "仍应写分组 ProgID 的 DefaultIcon")
    ok(icons[0][2].endswith('",0'), "缺 ico 时应回退为 \"<exe>\",0")
    eq((fa.userchoice_key(".txt"), "<delete_key>") in deletes, True,
       "仍应删除 .txt 的 UserChoice")
    eq(notify, [1], "修复成功后应刷新外壳")


# ── 设置页「系统」页勾选区（offscreen，FakeConfig，绝不落盘）────────────

class _FakeConfig:
    """AppConfig 最小替身：全部内存，不读写磁盘。"""

    def __init__(self, associations):
        self._assoc = dict(associations)
        self._values = {}

    def is_auto_fit_on_resize(self):
        return True

    # 1.6.0 新增的图形设置开关：设置页构造时会读，替身必须响应，
    # 否则 `_build_graphics_group` / `_load_settings` 会 AttributeError。
    def is_blur_transparent(self):
        return True

    def set_blur_transparent(self, value):
        self._values["blur_transparent"] = bool(value)

    def is_disable_blur_in_fullscreen(self):
        return True

    def is_slideshow_blur_transparent(self):
        return False

    def set_slideshow_blur_transparent(self, value):
        self._values["slideshow_blur_transparent"] = bool(value)

    def is_view_blur_transparent(self):
        return True

    def set_view_blur_transparent(self, value):
        self._values["view_blur_transparent"] = bool(value)

    def set_disable_blur_in_fullscreen(self, value):
        self._values["disable_blur_in_fullscreen"] = bool(value)

    def is_gpu_acceleration(self):
        return False

    def set_gpu_acceleration(self, value):
        self._values["gpu_acceleration"] = bool(value)

    def is_save_recent_files(self):
        return True

    def is_image_show_folder(self):
        return False

    def get_file_associations(self):
        return dict(self._assoc)

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set_auto_fit_on_resize(self, value):
        self._values["auto_fit"] = value

    def set_save_recent_files(self, value):
        self._values["save_recent"] = value

    def set_image_show_folder(self, value):
        self._values["image_folder"] = value

    def set_file_associations(self, associations):
        self._assoc = dict(associations)

    def set(self, key, value):
        self._values[key] = value

    # 任务 D 起设置页会构建「图形」分组并读 GPU 开关（设置页构造期就会调用）
    def is_gpu_acceleration(self):
        return False

    def set_gpu_acceleration(self, value):
        self._values["gpu_acceleration"] = bool(value)


class _FakeViewer:
    def __init__(self, config):
        self.config = config
        self.auto_fit_on_resize = True
        self.fit_to_window_auto_action = None
        self.status = []

    def _set_status(self, text):
        self.status.append(text)


def test_settings_lists_only_non_image_exts():
    """设置页勾选区只列 7 个非图片类型；全新配置下按默认勾选 PDF / MD。"""
    try:
        from gui._qt_compat import QApplication
        from gui.settings_dialog import SettingsDialog
    except Exception as exc:  # 无 Qt 环境则跳过
        print("    (skip: Qt 不可用 %r)" % (exc,))
        return

    app = QApplication.instance() or QApplication([])  # noqa: F841 - 保持引用
    empty_effective = {ext: False for ext in fa.all_extensions()}
    with _Patched(fa, read_effective_associations=lambda: dict(empty_effective)):
        dialog = SettingsDialog(_FakeViewer(_FakeConfig({})))

    eq(sorted(dialog._assoc_checks.keys()),
       sorted(fa.ASSOCIATION_EXTENSIONS),
       "勾选区应恰好是 7 个非图片类型")
    for ext in fa.IMAGE_EXTENSIONS:
        ok(ext not in dialog._assoc_checks, "图片 %s 不应出现在勾选区" % ext)
    for ext, check in dialog._assoc_checks.items():
        expected = ext in fa.DEFAULT_ENABLED_EXTENSIONS
        eq(check.isChecked(), expected,
           "%s 全新配置下勾选态应为 %s（默认勾选仅 PDF/MD）" % (ext, expected))
    dialog.deleteLater()


def test_userchoice_key_whitelist():
    """白名单纯函数：仅接受 FileExts\\<ext>\\UserChoice。"""
    good = [
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\UserChoice",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.png\UserChoice",
        r"software\microsoft\windows\currentversion\explorer\fileexts\.txt\userchoice",
    ]
    for key in good:
        ok(fa._is_userchoice_key(key), "应允许: %s" % key)
    bad = [
        "",
        r"Software\Classes\.txt",
        r"Software\Classes\Lake View.Text",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\UserChoice",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\UserChoice\Extra",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\OpenWithProgIDs",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExtsX\.txt\UserChoice",
    ]
    for key in bad:
        ok(not fa._is_userchoice_key(key), "应拒绝: %s" % key)


def test_apply_rejects_forged_delete_key():
    """apply_association_plan 必须拒绝非 UserChoice 键，且不删除任何东西。

    伪造键指向**不存在**的路径：即使白名单逻辑本身出错，DeleteKey 也只会得到
    「键不存在」而无实际系统变更。
    """
    forged = {
        "op": "delete_key",
        "key": r"Software\Classes\LakeViewQaNonexistent\.txt",
        "ext": ".txt",
    }
    applied, errors = fa.apply_association_plan([forged])
    ok(errors, "伪造的非 UserChoice 键应产生错误")
    ok(any("拒绝" in e for e in errors), "错误信息应说明被拒绝: %r" % (errors,))
    eq(applied, 0, "被拒绝的操作不计入成功数")

    # 非空 shell 段（多一层子键）同样拒绝
    deeper = {
        "op": "delete_key",
        "key": (r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                r"\FileExts\.qa_probe\UserChoice\Sub"),
        "ext": ".qa_probe",
    }
    applied2, errors2 = fa.apply_association_plan([deeper])
    ok(errors2, "多层级伪造键应产生错误")
    eq(applied2, 0, "多层级伪造键不应计入成功数")


def test_repair_is_win32_guarded_and_readonly_safe():
    """repair_legacy_bindings 在非 Windows 上直接返回 0（不得抛异常）。

    本用例只断言签名与平台守卫，不在 Windows 上真实调用（避免写注册表）。
    """
    if sys.platform == "win32":
        return
    eq(fa.repair_legacy_bindings(), 0, "非 Windows 应返回 0")


def main():
    run("txt.progid_and_icon", test_txt_uses_text_progid_and_icon)
    run("image.not_registered_default", test_image_not_registered_as_default)
    run("assoc_exts.partition", test_association_extensions_partition)
    run("assoc_exts.all_get_default",
        test_all_association_exts_get_default_and_openwith)
    run("web.progid_and_icon", test_web_uses_web_progid_and_icon)
    run("pdf_md.icons", test_pdf_md_icons)
    run("open_with.supported_types", test_supported_types_all_extensions)
    run("ext.no_generic_progid", test_no_generic_progid_for_ext_defaults)
    run("uncheck.delete_both", test_uncheck_deletes_both_progids)
    run("icon.files_exist", test_icon_files_exist_in_project)
    run("userchoice.own_app_progid", test_txt_own_userchoice_generates_delete_key)
    run("userchoice.legacy_progid",
        test_legacy_progid_userchoice_generates_delete_key)
    run("userchoice.foreign_keep",
        test_foreign_userchoice_not_deleted_without_force)
    run("userchoice.foreign_forced",
        test_foreign_userchoice_deleted_when_forced)
    run("userchoice.uncheck_own", test_uncheck_removes_own_userchoice)
    run("userchoice.uncheck_foreign", test_uncheck_keeps_foreign_userchoice)
    run("userchoice.no_snapshot", test_no_userchoice_snapshot_means_no_delete)
    run("icon.grouped_paths", test_grouped_icon_paths_resolve_to_ico_files)
    run("userchoice.whitelist", test_userchoice_key_whitelist)
    run("userchoice.apply_rejects_forged", test_apply_rejects_forged_delete_key)
    run("repair.app_progid", test_repair_app_progid_userchoice)
    run("repair.legacy_effective", test_repair_legacy_effective_without_userchoice)
    run("repair.foreign_effective", test_repair_foreign_effective_untouched)
    run("repair.missing_icon", test_repair_missing_icon_falls_back)
    run("settings.only_non_image", test_settings_lists_only_non_image_exts)
    run("repair.win32_guard", test_repair_is_win32_guarded_and_readonly_safe)

    total = len(_RESULTS)
    passed = sum(1 for _, good, _ in _RESULTS if good)
    print("结果: %d/%d PASS" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
