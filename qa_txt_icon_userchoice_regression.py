# -*- coding: utf-8 -*-
"""QA（Edward/严过关）— TXT 图标 UserChoice 修复的独立回归套件。

覆盖主理人要求的 B/C/D/E/F/H 各项：

* B 计划生成（纯函数，绝不落盘）
* C 删除白名单安全（monkeypatch 计数，绝不真实删除）
* D ``repair_legacy_bindings`` 行为（全 mock，绝不真实执行）
* E 设置页勾选态回落 + 应用链路（offscreen + FakeConfig + mock apply/notify）
* F 启动接线静态核验（QTimer 位置、slideshow 守卫、--thumbnail-worker 分流）
* H 独立质疑（白名单穿越语义、备份覆盖、.tga/.xpm 误改风险）

【安全约定】本文件：
  * 只调用 ``build_association_plan``（纯函数）与白名单纯函数；
  * 对 ``_set_value`` / ``_delete_value`` / ``_delete_userchoice_key`` /
    ``apply_association_plan`` / ``notify_shell_assoc_changed`` 一律 monkeypatch；
  * 白名单反例只用**不存在**的伪造键，即便断言写错也不会删本机任何真实键。

运行（隔离、只读）：
    QT_QPA_PLATFORM=offscreen D:/App/Python/3.13.3/python.exe qa_txt_icon_userchoice_regression.py
退出码 0 = 全部 PASS。
"""

import io
import os
import re
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# 生产机红线：**整体替换** winreg（必须在导入 utils.file_association 之前），
# 入口断言拿到的是假件；本文件会调用 repair_legacy_bindings，绝不能写真实注册表。
from tests._fake_winreg import (  # noqa: E402
    assert_fake_winreg, install_fake_winreg, print_readonly_snapshot)

WINREG = install_fake_winreg()
assert_fake_winreg()

from utils import file_association as fa  # noqa: E402

RESULTS = []
EXE = r"C:\Program Files\Lake View\view.exe"
UC_TXT = (fa.USERCHOICE_ROOT.replace("/", "\\") + "\\.txt\\UserChoice")


def run(name, fn):
    try:
        fn()
        RESULTS.append((name, True, ""))
        print("[PASS] %s" % name)
    except AssertionError as exc:
        RESULTS.append((name, False, str(exc)))
        print("[FAIL] %s : %s" % (name, exc))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((name, False, repr(exc)))
        print("[FAIL] %s : %r" % (name, exc))


def ok(cond, msg):
    assert cond, msg


def eq(actual, expected, msg):
    assert actual == expected, "%s (期望 %r, 实际 %r)" % (msg, expected, actual)


class Patched(object):
    """上下文管理器：临时替换模块属性，退出时精确还原。"""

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


def plan_for(checked, userchoice=None, force_clear=(), register_protocol=False):
    return fa.build_association_plan(
        checked, executable=EXE, register_protocol=register_protocol,
        userchoice=userchoice, force_clear=force_clear)


def delete_ops(plan, ext):
    target = fa.USERCHOICE_ROOT + "\\" + ext + "\\UserChoice"
    return [op for op in plan
            if op.get("op") == "delete_key" and op.get("key") == target]


# ══════════════════ B. 计划生成（纯函数，禁止落盘）══════════════════
def test_b1_own_userchoice_creates_delete_key():
    plan = plan_for({".txt": True},
                    userchoice={".txt": "Applications\\view.exe"})
    ops = delete_ops(plan, ".txt")
    eq(len(ops), 1, "B1 应恰好生成 1 条 .txt delete_key")
    eq(ops[0]["key"], UC_TXT, "B1 delete_key 路径应为 FileExts\\.txt\\UserChoice")
    eq(ops[0]["reason"], "own", "B1 归因为 own")


def test_b2_foreign_userchoice_kept():
    plan = plan_for({".txt": True}, userchoice={".txt": "MSEdgeHTM"})
    eq(len(delete_ops(plan, ".txt")), 0, "B2 非 force 时不得删除别家 UserChoice")


def test_b3_foreign_userchoice_forced():
    plan = plan_for({".txt": True}, userchoice={".txt": "MSEdgeHTM"},
                    force_clear={".txt"})
    ops = delete_ops(plan, ".txt")
    eq(len(ops), 1, "B3 force_clear 应生成 delete_key")
    eq(ops[0]["reason"], "forced", "B3 归因为 forced")


def test_b4_uncheck_own_group_progid():
    plan = plan_for({".txt": False}, userchoice={".txt": fa.PROG_TEXT})
    ops = delete_ops(plan, ".txt")
    eq(len(ops), 1, "B4 取消勾选应删除自己写的分组 ProgID UserChoice")
    eq(ops[0]["reason"], "uncheck", "B4 归因为 uncheck")


def test_b5_no_userchoice_snapshot_backward_compatible():
    for snap in (None, {}):
        plan = plan_for({".txt": True}, userchoice=snap)
        eq(len(delete_ops(plan, ".txt")), 0,
           "B5 userchoice=%r 时不应生成 delete_key（向后兼容）" % (snap,))
        # 其余原有写入必须仍在（备份/OpenWithProgIDs/SupportedTypes）
        keys = {op.get("key") for op in plan}
        ok(r"Software\Classes\.txt" in keys, "B5 仍应写 Classes\\.txt 默认值")
        ok(r"Software\Classes\.txt\OpenWithProgIDs" in keys,
           "B5 仍应写 OpenWithProgIDs")


def test_b6_grouped_icons_point_to_existing_ico():
    # 图片不注册默认打开方式（阶段二语义），故这里只检查非图片类型；
    # 图片专属图标的存在性由 ICON_FILES/_icon_path 用例覆盖。
    cases = ((".txt", fa.PROG_TEXT, "txt_icon.ico"),
             (".html", fa.PROG_WEB, "web_icon.ico"),
             (".pdf", fa.PROG_PDF, "pdf_icon.ico"))
    for ext, prog_id, icon_name in cases:
        plan = plan_for({ext: True})
        ops = [op for op in plan
               if op.get("key") == r"Software\Classes\%s\DefaultIcon" % prog_id]
        eq(len(ops), 1, "B6 %s 应写 1 条 DefaultIcon" % prog_id)
        path = ops[0]["data"].strip('"')
        ok(path.endswith(icon_name),
           "B6 %s 图标应指向 %s（实际 %s）" % (prog_id, icon_name, path))
        ok(os.path.exists(path), "B6 图标应真实存在: %s" % path)
    ok(fa._icon_path("image_icon.ico") is not None, "B6 图片图标应随包存在")


def test_b7_legacy_paths_intact():
    """B 附带：原有协议 / SupportedTypes / 备份语义未被改坏。"""
    plan = plan_for({".txt": True}, register_protocol=True)
    proto = [op for op in plan
             if op.get("key") == r"Software\Classes\%s" % fa.PROTOCOL_SCHEME]
    # 2026-12：自定义 URL 协议已移除 → 即使 register_protocol=True 也不得生成
    eq(len(proto), 0, "协议已移除，不应再生成任何协议注册项")
    supported = {op["name"] for op in plan
                 if op.get("key")
                 == r"Software\Classes\Applications\view.exe\SupportedTypes"}
    eq(supported, set(fa.all_extensions()), "SupportedTypes 应覆盖全部扩展名")
    ext_op = [op for op in plan if op.get("key") == r"Software\Classes\.txt"]
    eq(len(ext_op), 1, "应写 1 条 .txt 默认值")
    ok(ext_op[0].get("backup") is True, ".txt 默认值应带 backup 标记")


# ══════════════════ C. 删除白名单安全 ══════════════════
def test_c1_whitelist_positive():
    good = [
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\UserChoice",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.pdf\UserChoice",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mhtml\UserChoice",
        r"software\microsoft\windows\currentversion\explorer\fileexts\.TXT\userchoice",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\UserChoice\\",
        r"Software/Microsoft/Windows/CurrentVersion/Explorer/FileExts/.txt/UserChoice",
        # 双反斜杠（空段）：注册表 API 把空段视作「当前键」，等价于单反斜杠，
        # 因此接受它并不改变实际删除目标。
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\\.txt\UserChoice",
    ]
    for key in good:
        ok(fa._is_userchoice_key(key), "C1 应允许: %r" % key)


def test_c2_whitelist_negative():
    bad = [
        "",
        None,
        r"Software\Classes\.txt",
        r"Software\Classes\Lake View.Text",
        r"Software\Classes\LakeView.Document\AssocBackup",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\UserChoice",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\UserChoice\Sub",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\OpenWithProgIDs",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExtsX\.txt\UserChoice",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\UserChoiceX",
        r"XSoftware\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.txt\UserChoice",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\\UserChoice",
    ]
    eq(len(bad), 13, "C2 负例数量应 >= 8")
    for key in bad:
        ok(not fa._is_userchoice_key(key), "C2 应拒绝: %r" % (key,))


def test_c3_apply_rejects_forged_without_delete():
    calls = []

    def fake_delete(key):
        calls.append(key)

    with Patched(fa, _delete_userchoice_key=fake_delete):
        forged = [
            {"op": "delete_key", "key": r"Software\Classes\.txt", "ext": ".txt"},
            {"op": "delete_key",
             "key": r"Software\Classes\Applications\view.exe", "ext": ".exe"},
            {"op": "delete_key",
             "key": (r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                     r"\FileExts\.qa_nonexistent\UserChoice\Sub"), "ext": ".x"},
            {"op": "delete_key",
             "key": (r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                     r"\FileExts\UserChoice"), "ext": ".x"},
        ]
        applied, errors = fa.apply_association_plan(forged)
    eq(len(errors), 4, "C3 4 条伪造操作都应报错: %r" % (errors,))
    ok(all("拒绝" in e for e in errors), "C3 错误信息应说明被拒绝: %r" % (errors,))
    eq(applied, 0, "C3 被拒绝的操作不计入成功数")
    eq(calls, [], "C3 白名单拒绝时不得调用真实删除函数")


def test_c4_apply_allows_real_userchoice_path():
    """正例：合法路径 → 恰好 1 次删除调用（仍被 mock，绝不真实删除）。"""
    calls = []
    with Patched(fa, _delete_userchoice_key=lambda key: calls.append(key)):
        plan = [{"op": "delete_key", "key": UC_TXT, "ext": ".txt",
                 "reason": "own"}]
        applied, errors = fa.apply_association_plan(plan)
    eq(errors, [], "C4 合法 UserChoice 路径不应报错")
    eq(applied, 1, "C4 计 1 次成功")
    eq(calls, [UC_TXT], "C4 应调用 1 次删除且路径一致")


# ══════════════════ D. repair_legacy_bindings（全 mock）══════════════════
def _run_repair(userchoice_map, icon_available=True, effective_map=None):
    """以全 mock 方式跑一次 repair_legacy_bindings，返回 (repaired, writes, deletes, notify)。

    阶段二起 ``repair_legacy_bindings`` 还会读**生效** ProgID（UserChoice 缺失时
    回落到 Software\\Classes\\<ext> / HKCR），因此这里必须一并 mock
    ``read_effective_progid``，否则会读真实注册表（本机 .tga/.xpm 恰为
    LakeView.Document）而让断言失真。
    """
    writes, deletes, notify = [], [], []
    if effective_map is None:
        effective_map = dict(userchoice_map)

    def fake_read_uc(ext):
        return userchoice_map.get(ext)

    def fake_set_value(subkey, name, reg_type, data):
        writes.append((subkey, name, data))

    def fake_delete_value(subkey, name):
        deletes.append((subkey, name))

    def fake_delete_uc(key):
        deletes.append((key, "<delete_key>"))

    def fake_icon(icon_file, executable=None):
        return (os.path.join(ROOT, icon_file) if icon_available else None)

    # 2026-12：自愈会额外读取 HKCU\Software\Classes\<ext> 默认值（修正本产品
    # 残留）。这里必须一并 mock，否则会读到**真机**注册表而让断言漂移。
    # 默认全为 None = 无残留。
    residuals = {}
    if effective_map:
        for ext, value in effective_map.items():
            if value in (fa.APP_PROG_ID, fa.LEGACY_PROG_ID):
                residuals.setdefault(ext, value)

    prefix = "Software\\\\Classes\\\\"

    def fake_read_value(subkey, name):
        """只回答 ``Software\\\\Classes\\<ext>`` 的默认值，其余一律 None。"""
        if not str(subkey).startswith(prefix):
            return None
        if str(subkey).lower().endswith("openwithprogids"):
            return None
        return residuals.get(str(subkey)[len(prefix):], None)

    with Patched(fa,
                 read_userchoice_progid=fake_read_uc,
                 read_effective_progid=lambda ext: effective_map.get(ext),
                 _read_value=fake_read_value,
                 _set_value=fake_set_value,
                 _delete_value=fake_delete_value,
                 _delete_userchoice_key=fake_delete_uc,
                 _icon_path=fake_icon,
                 notify_shell_assoc_changed=lambda: notify.append(1)):
        repaired = fa.repair_legacy_bindings(EXE)
    return repaired, writes, deletes, notify


def test_d1_foreign_userchoice_untouched():
    repaired, writes, deletes, notify = _run_repair(
        {".pdf": "MSEdgePDF", ".txt": "AppXq0fevzme2pys62n3e0fbqa7peapykr8v"})
    eq(repaired, 0, "D1 别家 UserChoice 不应被修复")
    eq(writes, [], "D1 别家关联不得产生任何写入: %r" % (writes,))
    eq(deletes, [], "D1 别家关联不得产生任何删除")
    eq(notify, [], "D1 修复数为 0 时不应刷新外壳")


def test_d2_app_progid_repaired():
    repaired, writes, deletes, notify = _run_repair(
        {".txt": "Applications\\view.exe"})
    eq(repaired, 1, "D2 应用级 ProgID 应修复 1 个")
    keys = [w[0] for w in writes]
    ok(r"Software\Classes\%s" % fa.PROG_TEXT in keys,
       "D2 应写分组 ProgID 键: %r" % (keys,))
    icon_writes = [w for w in writes
                   if w[0] == r"Software\Classes\%s\DefaultIcon" % fa.PROG_TEXT]
    eq(len(icon_writes), 1, "D2 应写 DefaultIcon")
    ok(icon_writes[0][2].endswith("txt_icon.ico\""),
       "D2 DefaultIcon 应指向 txt_icon.ico: %r" % (icon_writes[0][2],))
    ok((r"Software\Classes\.txt", "") in [(w[0], w[1]) for w in writes],
       "D2 应写 Classes\\.txt 默认值")
    ext_default = [w for w in writes
                   if w[0] == r"Software\Classes\.txt" and w[1] == ""]
    eq(ext_default[0][2], fa.PROG_TEXT, "D2 .txt 默认值应为 Lake View.Text")
    ok((UC_TXT, "<delete_key>") in deletes,
       "D2 应删除 .txt UserChoice: %r" % (deletes,))
    # 其它扩展名不得被牵连
    touched = {w[0] for w in writes}
    ok(r"Software\Classes\.pdf" not in touched, "D2 不得牵连 .pdf")
    eq(len(notify), 1, "D2 修复成功应刷新外壳 1 次")


def test_d3_legacy_progid_repaired():
    repaired, writes, _deletes, _notify = _run_repair(
        {".pdf": fa.LEGACY_PROG_ID})
    eq(repaired, 1, "D3 旧通用 ProgID 应修复 1 个")
    ext_default = [w for w in writes
                   if w[0] == r"Software\Classes\.pdf" and w[1] == ""]
    eq(ext_default[0][2], fa.PROG_PDF, "D3 .pdf 应升级为 Lake View.PDF")


def test_d4_missing_icon_falls_back():
    """D4 缺专属 ico 时不再跳过：DefaultIcon 回退 ``"<exe>",0``，升级照做。

    （2026-12 修订：回退值仍是真实存在的应用内嵌图标，不会变成「无图标」。）
    """
    repaired, writes, deletes, notify = _run_repair(
        {".txt": "Applications\\view.exe"}, icon_available=False)
    eq(repaired, 1, "D4 缺专属 ico 时仍应修复 1 项")
    icon = [w for w in writes
            if w[0] == r"Software\Classes\%s\DefaultIcon" % fa.PROG_TEXT]
    eq(len(icon), 1, "D4 仍应写 Lake View.Text 的 DefaultIcon")
    ok(icon[0][2].endswith('",0'), "D4 缺 ico 时应回退 \"<exe>\",0")
    ok(any(d[1] == "<delete_key>" for d in deletes), "D4 仍应删除 UserChoice")
    eq(len(notify), 1, "D4 仍应刷新外壳 1 次")


def test_d5_return_count_and_notify_once():
    repaired, _writes, _deletes, notify = _run_repair(
        {".txt": "Applications\\view.exe",
         ".png": "Applications\\view.exe",
         ".pdf": "MSEdgePDF"})
    eq(repaired, 2, "D5 应修复 2 个（.txt/.png），.pdf 属别家不动")
    eq(len(notify), 1, "D5 无论修几个，外壳只刷新 1 次")


# ══════════════════ E. 设置页（offscreen + FakeConfig）══════════════════
class FakeConfig(object):
    """最小 AppConfig 替身：不落盘。"""

    def __init__(self, associations):
        self._assoc = dict(associations)
        self._values = {}

    # 读取
    def is_auto_fit_on_resize(self):
        return True

    # 1.6.0 新增的图形设置开关（设置页构造时会读，替身必须响应）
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

    # 写入（记录但不落盘）
    def set_auto_fit_on_resize(self, value):
        self._values["auto_fit"] = value

    def set_save_recent_files(self, value):
        self._values["save_recent"] = value

    def set_image_show_folder(self, value):
        self._values["image_folder"] = value

    def set_file_associations(self, associations):
        self._assoc = dict(associations)
        self._values["assoc_written"] = True

    def set(self, key, value):
        self._values[key] = value

    # 任务 D 起设置页构造期就会读 GPU 开关（「图形」分组）
    def is_gpu_acceleration(self):
        return False

    def set_gpu_acceleration(self, value):
        self._values["gpu_acceleration"] = bool(value)


class FakeViewer(object):
    def __init__(self, config):
        self.config = config
        self.auto_fit_on_resize = True
        self.fit_to_window_auto_action = None
        self.status = []

    def _set_status(self, text):
        self.status.append(text)


def _make_dialog(associations, effective):
    from gui._qt_compat import QApplication
    from gui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    config = FakeConfig(associations)
    viewer = FakeViewer(config)

    def fake_effective():
        return dict(effective)

    with Patched(fa, read_effective_associations=fake_effective):
        dialog = SettingsDialog(viewer)
    return app, dialog, config, viewer


def test_e1_txt_checkbox_falls_back_to_effective():
    # 旧配置缺 .txt 键；生效态显示 .txt 已由本程序打开
    effective = {ext: False for ext in fa.all_extensions()}
    effective.update({".txt": True, ".pdf": True, ".md": True})
    _app, dialog, _config, _viewer = _make_dialog(
        {".pdf": True, ".md": True}, effective)
    ok(".txt" in dialog._assoc_checks, "E1 应存在 .txt 复选框")
    ok(dialog._assoc_checks[".txt"].isChecked(),
       "E1 config 缺 .txt 键时应按生效态显示为已勾选")
    ok(dialog._assoc_checks[".pdf"].isChecked(), "E1 .pdf 应勾选")
    dialog.deleteLater()


def test_e2_apply_passes_userchoice_and_notifies():
    effective = {ext: False for ext in fa.all_extensions()}
    effective.update({".txt": True, ".pdf": True, ".md": True})
    _app, dialog, _config, _viewer = _make_dialog(
        {".pdf": True, ".md": True}, effective)

    # 模拟真机：.pdf/.md 的生效 ProgID 已是分组 ProgID（无漂移），
    # 只有 .txt 仍是 Applications\view.exe 这种「本程序但不严格」的漂移态。
    strict = {ext: False for ext in fa.all_extensions()}
    strict.update({".pdf": True, ".md": True})
    captured = {}
    notify = []
    real_plan = fa.build_association_plan

    def fake_plan(checked, executable=None, register_protocol=False,
                  userchoice=None, force_clear=()):
        captured["checked"] = dict(checked)
        captured["userchoice"] = dict(userchoice or {})
        captured["force_clear"] = set(force_clear)
        captured["register_protocol"] = register_protocol
        return real_plan(checked, executable=executable,
                         register_protocol=register_protocol,
                         userchoice=userchoice, force_clear=force_clear)

    def fake_apply(plan):
        captured["plan"] = list(plan)
        return (len(captured["plan"]), [])

    with Patched(fa,
                 read_own_associations=lambda: dict(strict),
                 read_protocol_registered=lambda: True,
                 read_userchoice_progid=lambda ext: (
                     "Applications\\view.exe" if ext == ".txt" else None),
                 build_association_plan=fake_plan,
                 apply_association_plan=fake_apply,
                 notify_shell_assoc_changed=lambda: notify.append(1)):
        dialog._apply_association_settings()

    eq(captured["checked"], {".txt": True},
       "E2 应只对漂移的 .txt 生成计划（界面无变化 + 生效态不一致）")
    eq(captured["userchoice"].get(".txt"), "Applications\\view.exe",
       "E2 必须把 UserChoice 快照交给 plan")
    eq(len(captured["userchoice"]), len(fa.all_extensions()),
       "E2 userchoice 快照应覆盖全部扩展名")
    eq(captured["force_clear"], set(),
       "E2 快照前后均为勾选（未显式勾选）→ force_clear 应为空")
    dl = [op for op in captured["plan"] if op.get("op") == "delete_key"]
    eq(len(dl), 1, "E2 计划应含 1 条 delete_key")
    eq(dl[0].get("reason"), "own", "E2 归因应为 own")
    eq(len(notify), 1, "E2 无错误时 notify_shell_assoc_changed 必须被调用 1 次")
    dialog.deleteLater()


def test_e3_uncheck_to_check_sets_force_clear():
    """未勾选 → 勾选（用户显式选择）→ force_clear 必须包含该扩展名。"""
    effective = {ext: False for ext in fa.all_extensions()}
    _app, dialog, _config, _viewer = _make_dialog(
        {".txt": False, ".pdf": True, ".md": True}, effective)
    ok(not dialog._assoc_checks[".txt"].isChecked(), "E3 初始应为未勾选")

    dialog._assoc_checks[".txt"].setChecked(True)   # 用户显式勾选
    captured = {}

    def fake_plan(checked, executable=None, register_protocol=False,
                  userchoice=None, force_clear=()):
        captured["force_clear"] = set(force_clear)
        captured["checked"] = dict(checked)
        return []

    strict = {ext: False for ext in fa.all_extensions()}
    with Patched(fa,
                 read_own_associations=lambda: dict(strict),
                 read_protocol_registered=lambda: True,
                 read_userchoice_progid=lambda ext: None,
                 build_association_plan=fake_plan,
                 apply_association_plan=lambda plan: (0, []),
                 notify_shell_assoc_changed=lambda: None):
        dialog._apply_association_settings()

    eq(captured["checked"].get(".txt"), True, "E3 应把 .txt 视为需要写入")
    ok(".txt" in captured["force_clear"],
       "E3 未勾选→勾选 应进入 force_clear: %r" % (captured["force_clear"],))
    dialog.deleteLater()


# ══════════════════ F. 启动接线（静态核验）══════════════════
def _read(rel):
    with io.open(os.path.join(ROOT, rel), "r", encoding="utf-8") as handle:
        return handle.read()


def test_f1_qtimer_hook_only_in_main_branch():
    src = _read("gui/lake_view.py")
    # 2026-12：延迟调用统一改为 qt_safe.defer（绑定 viewer 生命周期 + sip 守卫），
    # 因此这里接受两种写法，但必须**恰好 1 处**。
    hits = list(re.finditer(
        r"QTimer\.singleShot\(\s*300\s*,\s*viewer\._repair_legacy_file_associations\s*\)",
        src))
    if not hits:
        hits = list(re.finditer(
            r"qt_safe\.defer\(\s*300\s*,\s*viewer\s*,"
            r"\s*viewer\._repair_legacy_file_associations\s*\)", src))
    eq(len(hits), 1, "F1 应恰好有 1 处 300ms 自愈接线")
    start = hits[0].start()
    # 往前找最近的 if / else 分支守卫
    window = src[max(0, start - 900):start]
    ok("if not slideshow_mode:" in window,
       "F1 接线前 900 字符内应有 `if not slideshow_mode:` 守卫")
    # 确认它不在 if slideshow_mode: 分支里（最近的 if 应为 not slideshow_mode）
    guard_pos = window.rfind("if not slideshow_mode:")
    other = window.rfind("if slideshow_mode:")
    ok(guard_pos > other,
       "F1 最近的守卫应为 `if not slideshow_mode:`（guard=%d, other=%d）"
       % (guard_pos, other))


def test_f2_repair_method_guarded_and_silent():
    src = _read("gui/lake_view.py")
    m = re.search(r"def _repair_legacy_file_associations\(self\):(.*?)\n    def ",
                  src, re.S)
    ok(m is not None, "F2 应存在 _repair_legacy_file_associations 方法")
    body = m.group(1)
    ok('getattr(self, "_slideshow_mode", False)' in body,
       "F2 方法内应有 _slideshow_mode 守卫")
    ok("try:" in body and "except Exception" in body,
       "F2 方法内应吞掉所有异常")
    ok("repair_legacy_bindings" in body, "F2 应调用 repair_legacy_bindings")


def test_f3_thumbnail_worker_routed_first():
    src = _read("viewer.py")
    main_body = src[src.index("def main():"):]
    pos_worker = main_body.index('"--thumbnail-worker" in sys.argv')
    pos_run = main_body.index("run_viewer(")
    pos_single = main_body.index("_ensure_single_instance(")
    ok(pos_worker < pos_run, "F3 --thumbnail-worker 分流必须早于 run_viewer")
    ok(pos_worker < pos_single,
       "F3 --thumbnail-worker 分流必须早于单实例锁（否则会抢锁/阻塞）")
    ok("run_thumbnail_worker" in main_body, "F3 应调用 run_thumbnail_worker")
    # worker 模块不得触碰注册表 / 关联自愈
    worker = _read("utils/thumbnail_worker.py")
    for token in ("file_association", "repair_legacy_bindings", "winreg"):
        ok(token not in worker,
           "F3 thumbnail_worker 不得引用 %s（会被启动自愈牵连）" % token)


# ══════════════════ H. 独立质疑 ══════════════════
def test_h1_path_traversal_semantics():
    """``..`` 会被白名单当作合法「扩展名段」接受，但注册表 API 无穿越语义。

    结论：该接受**不构成误删风险**——RegOpenKeyEx/RegDeleteKey 只按反斜杠
    切分层级，``..`` 是字面键名，不会回溯到父键；且计划中的 key 一律由
    ``userchoice_key(ext)``（ext 来自 EXTENSION_CATALOG 常量）生成，外部无法注入。
    """
    dotted = (fa.USERCHOICE_ROOT.replace("/", "\\")
              + "\\.txt\\..\\UserChoice")
    ok(fa._is_userchoice_key(dotted),
       "H1 现状：`..` 段被接受（记录为已知语义，非漏洞）")
    # 关键论证：白名单只为计划服务，而计划不可能产出 `..`
    plan = plan_for({"*": True})
    keys = [op["key"] for op in plan if op.get("op") == "delete_key"]
    eq(keys, [], "H1 空勾选态不应产出任何 delete_key")
    for key in keys:
        ok(".." not in key, "H1 计划中的 delete_key 不应含 `..`")


def test_h2_backup_not_overwritten_on_second_heal():
    """连续两次自愈：第二次时 Classes\\.ext 默认值已是分组 ProgID，不得覆盖原备份。"""
    state = {r"Software\Classes\.txt": "txtfilelegacy"}
    backups = []
    deletes = []

    def fake_read_uc(ext):
        return "Applications\\view.exe" if ext == ".txt" else None

    def fake_get(key, name, _state=state):
        return _state.get(key) if name == "" else None

    def fake_set(subkey, name, reg_type, data):
        if "AssocBackup" in subkey:
            backups.append((name, data))
            return
        if name == "":
            state[subkey] = data

    def fake_icon(icon_file, executable=None):
        return os.path.join(ROOT, icon_file)

    with Patched(fa,
                 read_userchoice_progid=fake_read_uc,
                 read_effective_progid=(lambda ext: "Applications\\view.exe"
                                        if ext == ".txt" else None),
                 _read_value=fake_get,
                 _set_value=fake_set,
                 _delete_value=lambda k, n: deletes.append((k, n)),
                 _delete_userchoice_key=lambda k: deletes.append((k, "<dk>")),
                 _icon_path=fake_icon,
                 notify_shell_assoc_changed=lambda: None):
        first = fa.repair_legacy_bindings(EXE)
        second = fa.repair_legacy_bindings(EXE)

    eq(first, 1, "H2 第一次自愈应成功 1 个")
    eq(len(backups), 1, "H2 第一次自愈应备份 1 次: %r" % (backups,))
    eq(backups[0], (".txt", "txtfilelegacy"), "H2 备份内容应为原默认值")
    eq(second, 1, "H2 第二次自愈仍会命中（UserChoice 被外部改回）")
    eq(len(backups), 1,
       "H2 第二次不得覆盖已有备份（previous 已是本程序 ProgID）: %r"
       % (backups,))
    eq(state.get(r"Software\Classes\.txt"), fa.PROG_TEXT,
       "H2 最终默认值应为分组 ProgID")


def test_h3_tga_xpm_not_touched_without_userchoice():
    """H3：无 UserChoice 且生效 ProgID 与 LakeView.Document 无关 → 自愈完全不动。

    阶段二起自愈的触发条件扩展为「UserChoice ∈ {Applications\\view.exe,
    LakeView.Document} **或** effective == LakeView.Document」，因此这里必须让
    ``read_effective_progid`` 也返回非本程序值（默认由 userchoice_map 派生 →
    None），否则真实注册表里的 .tga/.xpm 会命中。
    """
    repaired, writes, deletes, notify = _run_repair({})
    eq(repaired, 0, "无 UserChoice / 生效值非旧通用 ProgID 时不应修复任何扩展名")
    eq(writes, [], "H3 不应写入任何键（含 .tga/.xpm）")
    eq(deletes, [], "H3 不应删除任何键")
    eq(notify, [], "H3 不应刷新外壳")

    # 反证：只有显式记录为本程序应用级 ProgID 才会被升级为 Lake View.Image
    repaired2, writes2, _d2, _n2 = _run_repair({".tga": "Applications\\view.exe"})
    eq(repaired2, 1, "H3b .tga 若确实由 view.exe 打开则升级 1 个")
    ext_default = [w for w in writes2
                   if w[0] == r"Software\Classes\.tga" and w[1] == ""]
    eq(ext_default[0][2], fa.PROG_IMAGE,
       "H3b .tga 应升级为 Lake View.Image（符合设计）")

    # H3c（阶段二新增）：无 UserChoice、但生效值是旧通用 ProgID → 同样升级
    repaired3, writes3, _d3, _n3 = _run_repair(
        {}, effective_map={".svg": fa.LEGACY_PROG_ID})
    eq(repaired3, 1, "H3c effective=LakeView.Document 应被升级 1 个")
    defaults3 = [w for w in writes3
                 if w[0] == r"Software\Classes\.svg" and w[1] == ""]
    eq(defaults3[0][2], fa.PROG_IMAGE, "H3c .svg 应升级为 Lake View.Image")

    # H3d：生效值是别家程序 → 零动作
    repaired4, writes4, _d4, _n4 = _run_repair(
        {}, effective_map={".png": "pngfile"})
    eq(repaired4, 0, "H3d 别家生效值不应被修复")
    eq(writes4, [], "H3d 不得写入")


def test_h4_no_registry_write_outside_apply():
    """H4：模块内真实写注册表的入口只有 apply_association_plan / repair_legacy_bindings。"""
    src = _read("utils/file_association.py")
    creators = re.findall(r"winreg\.CreateKeyEx", src)
    eq(len(creators), 1, "H4 只有 _set_value 一处 CreateKeyEx")
    ok("def _set_value" in src, "H4 CreateKeyEx 应在 _set_value 内")
    deleters = re.findall(r"winreg\.DeleteKey", src)
    # 2026-12：新增 _delete_key_tree_beneath（清理旧通用 ProgID 整棵子树），
    # 因此 DeleteKey 合法出现 2 处，且都必须位于这两个白名单辅助函数内。
    eq(len(deleters), 2,
       "H4 DeleteKey 应恰 2 处（_delete_userchoice_key + _delete_key_tree_beneath）")
    ok("def _delete_key_tree_beneath" in src, "H4 第二处应在整树清理辅助函数内")
    ok(src.count("DeleteKey(winreg.HKEY_CURRENT_USER, key)") == 1,
       "H4 UserChoice 删除仍需走白名单路径")


def main():
    print("=" * 72)
    print("QA 独立回归：TXT 图标 UserChoice 修复（B/C/D/E/F/H）")
    print("=" * 72)

    print("-- B 计划生成（纯函数）--")
    run("B1.own_userchoice_delete_key", test_b1_own_userchoice_creates_delete_key)
    run("B2.foreign_keep", test_b2_foreign_userchoice_kept)
    run("B3.foreign_forced", test_b3_foreign_userchoice_forced)
    run("B4.uncheck_own", test_b4_uncheck_own_group_progid)
    run("B5.no_snapshot_compat", test_b5_no_userchoice_snapshot_backward_compatible)
    run("B6.grouped_icons_exist", test_b6_grouped_icons_point_to_existing_ico)
    run("B7.legacy_paths_intact", test_b7_legacy_paths_intact)

    print("-- C 删除白名单安全 --")
    run("C1.whitelist_positive", test_c1_whitelist_positive)
    run("C2.whitelist_negative", test_c2_whitelist_negative)
    run("C3.apply_reject_forged", test_c3_apply_rejects_forged_without_delete)
    run("C4.apply_allow_real_path", test_c4_apply_allows_real_userchoice_path)

    print("-- D repair_legacy_bindings（全 mock）--")
    run("D1.foreign_untouched", test_d1_foreign_userchoice_untouched)
    run("D2.app_progid_repaired", test_d2_app_progid_repaired)
    run("D3.legacy_progid_repaired", test_d3_legacy_progid_repaired)
    run("D4.missing_icon_skips", test_d4_missing_icon_falls_back)
    run("D5.count_and_notify", test_d5_return_count_and_notify_once)

    print("-- E 设置页（offscreen）--")
    run("E1.txt_checkbox_effective", test_e1_txt_checkbox_falls_back_to_effective)
    run("E2.apply_userchoice_notify", test_e2_apply_passes_userchoice_and_notifies)
    run("E3.force_clear_on_check", test_e3_uncheck_to_check_sets_force_clear)

    print("-- F 启动接线（静态）--")
    run("F1.qtimer_main_branch", test_f1_qtimer_hook_only_in_main_branch)
    run("F2.repair_guarded_silent", test_f2_repair_method_guarded_and_silent)
    run("F3.thumbnail_worker_first", test_f3_thumbnail_worker_routed_first)

    print("-- H 独立质疑 --")
    run("H1.traversal_semantics", test_h1_path_traversal_semantics)
    run("H2.backup_preserved", test_h2_backup_not_overwritten_on_second_heal)
    run("H3.tga_xpm_safe", test_h3_tga_xpm_not_touched_without_userchoice)
    run("H4.single_write_entry", test_h4_no_registry_write_outside_apply)

    total = len(RESULTS)
    passed = sum(1 for _n, good, _d in RESULTS if good)
    print("=" * 72)
    print("结果: %d/%d PASS" % (passed, total))
    for name, good, detail in RESULTS:
        if not good:
            print("  - %s : %s" % (name, detail))
    print("=" * 72)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
