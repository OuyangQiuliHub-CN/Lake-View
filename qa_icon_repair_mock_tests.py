# -*- coding: utf-8 -*-
"""QA — 启动自愈（图标修复）纯内存验证。

**绝不写注册表**：本文件把 ``utils.file_association`` 的注册表读写入口
（``_read_value`` / ``_read_value_root`` / ``_set_value`` / ``_delete_value`` /
``_delete_userchoice_key`` / ``_icon_path`` / ``notify_shell_assoc_changed``）
整体替换为**内存实现**，并把真实的 ``winreg`` 写 API（CreateKeyEx / SetValueEx /
DeleteValue / DeleteKey）临时替换为「一旦被调用就抛异常」的探针，因此任何漏网的
真实写入都会让测试直接失败，而不是污染本机（这是生产机，禁止系统级变更）。

模拟的真机状态（已在目标机器只读确认）：
    * ``.jpg`` / ``.txt`` / ``.png`` 的 ``UserChoice\\ProgId`` 都是
      ``Applications\\view.exe``（应用级占位 ProgID → 只显示应用通用图标）；
    * ``.tga`` 的 ``HKCU\\Software\\Classes\\.tga`` 默认值仍是旧通用 ProgID
      ``LakeView.Document``；
    * ``.pdf`` 的 ``UserChoice\\ProgId`` 是别家的 ``MSEdgePDF``（绝不能被碰）。

运行：
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_icon_repair_mock_tests.py
"""

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import winreg  # noqa: E402  - 真实件引用：仅用于「零真实写入」毒丸探针

# 生产机红线：**整体替换** sys.modules['winreg']（必须在导入 utils.file_association
# 之前完成），毒丸只作第二道防线。入口断言拿到的必须是假件。
from tests._fake_winreg import (  # noqa: E402
    assert_fake_winreg, install_fake_winreg, print_readonly_snapshot)

WINREG = install_fake_winreg()
assert_fake_winreg()

from utils import file_association as fa  # noqa: E402

_RESULTS = []

_FAKE_EXE = r"C:\Program Files\Lake\Lake View\view.exe"
_FAKE_INTERNAL = r"C:\Program Files\Lake\Lake View\_internal"


# ────────────────────────── 内存注册表 ──────────────────────────


class FakeRegistry:
    """极简内存注册表：只支持本模块用到的「字符串值 + 键存在性」语义。"""

    def __init__(self):
        self.hives = {"hkcu": {}, "hkcr": {}}
        self.writes = []        # [(hive, subkey, name, data)]
        self.value_deletes = []  # [(hive, subkey, name)]
        self.key_deletes = []   # [subkey]

    # ── 内部工具 ──
    @staticmethod
    def _norm(key):
        return key.replace("/", "\\").strip("\\").lower()

    def _hive(self, hive):
        bucket = self.hives.get(hive.lower())
        if bucket is None:
            raise AssertionError("未知 hive: %r" % (hive,))
        return bucket

    # ── 测试种子 / 断言用的公开接口 ──
    def seed(self, subkey, name, data, hive="hkcu"):
        key = self._norm(subkey)
        self._hive(hive).setdefault(key, {})[name.lower()] = data

    def get(self, subkey, name, hive="hkcu"):
        values = self._hive(hive).get(self._norm(subkey))
        if values is None:
            return None
        return values.get(name.lower())

    def key_exists(self, subkey, hive="hkcu"):
        return self._norm(subkey) in self._hive(hive)

    # ── 被 monkeypatch 的写/读入口调用 ──
    def set_value(self, subkey, name, data, hive="hkcu"):
        key = self._norm(subkey)
        self.writes.append((hive, key, name, data))
        self._hive(hive).setdefault(key, {})[name.lower()] = data

    def delete_value_at(self, subkey, name, hive="hkcu"):
        key = self._norm(subkey)
        self.value_deletes.append((hive, key, name))
        values = self._hive(hive).get(key)
        if values is not None:
            values.pop(name.lower(), None)

    def delete_key(self, subkey, hive="hkcu"):
        key = self._norm(subkey)
        self.key_deletes.append(key)
        bucket = self._hive(hive)
        for existing in [k for k in bucket if k == key or k.startswith(key + "\\")]:
            bucket.pop(existing, None)

    def writes_for(self, subkey, hive="hkcu"):
        key = self._norm(subkey)
        return [w for w in self.writes if w[0] == hive and w[1] == key]


class _RealWriteProbe:
    """把真实 winreg 写 API 换成「被调用即失败」的探针（证明零真实写入）。"""

    _NAMES = ("CreateKeyEx", "SetValueEx", "DeleteValue", "DeleteKey",
              "CreateKey", "SetValue", "DeleteKeyEx")

    def __init__(self):
        self._saved = {}
        self.calls = []

    def __enter__(self):
        for name in self._NAMES:
            if hasattr(winreg, name):
                self._saved[name] = getattr(winreg, name)
                setattr(winreg, name, self._make(name))
        return self

    def __exit__(self, *exc_info):
        for name, original in self._saved.items():
            setattr(winreg, name, original)
        return False

    def _make(self, name):
        def _boom(*args, **kwargs):
            self.calls.append(name)
            raise AssertionError(
                "检测到真实注册表写调用 winreg.%s(*%r, **%r) —— 生产环境禁止！"
                % (name, args, kwargs))
        return _boom


class FakeShell:
    """模拟随包 ICO 的探测结果与 SHChangeNotify 调用次数。"""

    def __init__(self, icons_present=True):
        self.icons_present = icons_present
        self.notify_count = 0
        self.icon_probes = []

    def icon_path(self, icon_file, executable=None):
        self.icon_probes.append(icon_file)
        if not self.icons_present:
            return None
        return os.path.join(_FAKE_INTERNAL, icon_file)

    def notify(self):
        self.notify_count += 1


class Patched:
    """``utils.file_association`` 注册表入口 -> 内存实现的上下文管理器。"""

    def __init__(self, icons_present=True):
        self.reg = FakeRegistry()
        self.shell = FakeShell(icons_present)
        self._saved = {}

    def __enter__(self):
        reg, shell = self.reg, self.shell
        patches = {
            "_read_value":
                lambda subkey, name: reg.get(subkey, name, "hkcu"),
            "_read_value_root":
                lambda root, subkey, name: reg.get(
                    subkey, name,
                    "hkcr" if root == winreg.HKEY_CLASSES_ROOT else "hkcu"),
            "_set_value":
                lambda subkey, name, reg_type, data:
                    reg.set_value(subkey, name, data, "hkcu"),
            "_delete_value":
                lambda subkey, name: reg.delete_value_at(subkey, name, "hkcu"),
            "_delete_userchoice_key":
                lambda key: _guarded_delete_userchoice(key),
            "_icon_path":
                lambda icon_file, executable=None:
                    shell.icon_path(icon_file, executable),
            "notify_shell_assoc_changed": shell.notify,
        }

        def _guarded_delete_userchoice(key):
            # 白名单必须与真正删除的目标一致（校验通过才允许删）
            assert fa._is_userchoice_key(key), \
                "拒绝断言：非 UserChoice 键被删除 %r" % (key,)
            reg.delete_key(fa._normalize_key(key))

        for name, replacement in patches.items():
            self._saved[name] = getattr(fa, name)
            setattr(fa, name, replacement)
        return self

    def __exit__(self, *exc_info):
        for name, original in self._saved.items():
            setattr(fa, name, original)
        return False


# ────────────────────────── 断言工具 ──────────────────────────


def ok(cond, msg):
    assert cond, msg


def eq(actual, expected, msg):
    assert actual == expected, "%s (期望 %r, 实际 %r)" % (msg, expected, actual)


def run(name, fn):
    try:
        fn()
        _RESULTS.append((name, True, ""))
        print("[PASS] %s" % name)
    except AssertionError as exc:
        _RESULTS.append((name, False, str(exc)))
        print("[FAIL] %s : %s" % (name, exc))
    except Exception as exc:  # noqa: BLE001
        _RESULTS.append((name, False, repr(exc)))
        print("[FAIL] %s : %r" % (name, exc))


def seed_real_machine_state(reg):
    """按真机只读快照种入初始状态。"""
    # 用户曾用「打开方式 → Lake View」选过这些类型 → 应用级占位 ProgID
    for ext in (".jpg", ".txt", ".png"):
        reg.seed("%s\\%s\\%s" % (fa.USERCHOICE_ROOT, ext, fa.USERCHOICE_SUBKEY),
                 "ProgId", fa.APP_PROG_ID)
    # .tga 由旧版本写下的通用 ProgID 残留（无 UserChoice）
    reg.seed(r"Software\Classes\.tga", "", fa.LEGACY_PROG_ID)
    # .pdf 是别家程序（Edge）的关联，绝不能碰
    reg.seed("%s\\%s\\%s" % (fa.USERCHOICE_ROOT, ".pdf", fa.USERCHOICE_SUBKEY),
             "ProgId", "MSEdgePDF")
    reg.seed(r"Software\Classes\.pdf", "", fa.PROG_PDF)
    # 应用级 ProgID（Windows 自动生成）已存在，指向应用通用图标
    reg.seed(r"Software\Classes\Applications\view.exe\DefaultIcon", "",
             '"%s"' % os.path.join(_FAKE_INTERNAL, fa.GENERIC_ICON))


# ────────────────────────── 用例 ──────────────────────────


def test_needs_icon_repair_rules():
    """纯判定函数：只对「本程序自己占用的非分组 ProgID」返回 True。"""
    eq(fa.needs_icon_repair(".jpg", fa.APP_PROG_ID, fa.APP_PROG_ID), True,
       ".jpg + UserChoice=Applications\\view.exe 应需要修复")
    eq(fa.needs_icon_repair(".jpg", fa.LEGACY_PROG_ID, fa.LEGACY_PROG_ID), True,
       ".jpg + UserChoice=LakeView.Document 应需要修复")
    eq(fa.needs_icon_repair(".tga", None, fa.LEGACY_PROG_ID), True,
       ".tga + 生效值=LakeView.Document 应需要修复")
    eq(fa.needs_icon_repair(".tga", None, fa.APP_PROG_ID), True,
       ".tga + 生效值=Applications\\view.exe 应需要修复")
    eq(fa.needs_icon_repair(".jpg", fa.PROG_IMAGE, fa.PROG_IMAGE), False,
       "已是分组 ProgID 不应再修")
    eq(fa.needs_icon_repair(".pdf", "MSEdgePDF", "MSEdgePDF"), False,
       "别家程序的关联绝不能修")
    eq(fa.needs_icon_repair(".pdf", None, None), False,
       "无任何关联时不应新注册默认关联")
    eq(fa.needs_icon_repair(".pdf", fa.PROG_PDF, fa.PROG_PDF), False,
       ".pdf 已是 Lake View.PDF 时不应再修")


def test_repair_jpg_writes_group_progid_and_ext_default():
    with Patched() as p:
        seed_real_machine_state(p.reg)
        with _RealWriteProbe() as probe:
            repaired = fa.repair_legacy_bindings(_FAKE_EXE)
        eq(probe.calls, [], "自愈过程中不得调用真实 winreg 写 API")
    reg = p.reg
    # 1) 分组 ProgID 键三项齐全
    prog_key = r"Software\Classes\%s" % fa.PROG_IMAGE
    eq(reg.get(prog_key, ""), fa.PROG_ID_DESCRIPTIONS[fa.PROG_IMAGE],
       "Lake View.Image 默认值应为描述文本")
    eq(reg.get(prog_key + r"\DefaultIcon", ""),
       '"%s"' % os.path.join(_FAKE_INTERNAL, fa.ICON_FILES[fa.PROG_IMAGE]),
       "Lake View.Image 的 DefaultIcon 应指向 image_icon.ico")
    ok("view.exe" in (reg.get(prog_key + r"\shell\open\command", "") or "")
       and '"%1"' in (reg.get(prog_key + r"\shell\open\command", "") or ""),
       "Lake View.Image 的打开命令应指向 view.exe 且带 %%1")
    # 2) .jpg 默认值 = Lake View.Image，且 UserChoice 已删除
    eq(reg.get(r"Software\Classes\.jpg", ""), fa.PROG_IMAGE,
       ".jpg 默认值应升级为 Lake View.Image")
    eq(reg.get(r"Software\Classes\.jpg\OpenWithProgIDs", fa.PROG_IMAGE), "",
       ".jpg\\OpenWithProgIDs 应写入分组 ProgID")
    ok(reg.get("%s\\%s\\%s" % (fa.USERCHOICE_ROOT, ".jpg",
                               fa.USERCHOICE_SUBKEY), "ProgId") is None,
       ".jpg 的 UserChoice\\ProgId 应已被删除")
    ok(fa._normalize_key(
        "%s\\%s\\%s" % (fa.USERCHOICE_ROOT, ".jpg", fa.USERCHOICE_SUBKEY)
    ).lower() in reg.key_deletes,
        ".jpg 的 UserChoice 键应进入删除目标")
    # 3) .txt / .png / .tga 同样被升级
    eq(reg.get(r"Software\Classes\.txt", ""), fa.PROG_TEXT,
       ".txt 默认值应升级为 Lake View.Text")
    eq(reg.get(r"Software\Classes\%s\DefaultIcon" % fa.PROG_TEXT, ""),
       '"%s"' % os.path.join(_FAKE_INTERNAL, fa.ICON_FILES[fa.PROG_TEXT]),
       "Lake View.Text 的 DefaultIcon 应指向 txt_icon.ico")
    eq(reg.get(r"Software\Classes\.png", ""), fa.PROG_IMAGE,
       ".png 默认值应升级为 Lake View.Image")
    eq(reg.get(r"Software\Classes\.tga", ""), fa.PROG_IMAGE,
       ".tga 生效的旧通用 ProgID 应升级为 Lake View.Image")
    eq(repaired, 4, ".jpg/.txt/.png/.tga 应恰好修复 4 项")
    eq(p.shell.notify_count, 1, "修复成功应通知外壳刷新一次")


def test_repair_never_touches_other_program_association():
    with Patched() as p:
        seed_real_machine_state(p.reg)
        with _RealWriteProbe():
            fa.repair_legacy_bindings(_FAKE_EXE)
    reg = p.reg
    eq(reg.get(r"Software\Classes\.pdf", ""), fa.PROG_PDF,
       ".pdf 的 HKCU 默认值不应被改")
    eq(reg.get("%s\\%s\\%s" % (fa.USERCHOICE_ROOT, ".pdf", fa.USERCHOICE_SUBKEY),
               "ProgId"), "MSEdgePDF",
       ".pdf 的 UserChoice（Edge）不应被清除")
    pdf_writes = [w for w in reg.writes if ".pdf" in w[1]]
    eq(pdf_writes, [], ".pdf 相关键不应出现任何写入")
    pdf_deletes = [k for k in reg.key_deletes if ".pdf" in k]
    eq(pdf_deletes, [], ".pdf 不应出现任何键删除")


def test_repair_all_17_image_types():
    """19 个图片类型全部能升级（不被任何 ico 探测短路）。

    数量由 17 增至 19：2026-12 媒体批次把 .heic / .heif 归入图片类。
    """
    image_exts = list(fa.IMAGE_EXTENSIONS)
    eq(len(image_exts), 19, "图片扩展名应为 19 个")
    with Patched() as p:
        for ext in image_exts:
            p.reg.seed(
                "%s\\%s\\%s" % (fa.USERCHOICE_ROOT, ext, fa.USERCHOICE_SUBKEY),
                "ProgId", fa.APP_PROG_ID)
        with _RealWriteProbe():
            repaired = fa.repair_legacy_bindings(_FAKE_EXE)
    eq(repaired, 19, "19 个图片类型应全部修复")
    for ext in image_exts:
        eq(p.reg.get(r"Software\Classes\%s" % ext, ""), fa.PROG_IMAGE,
           "%s 默认值应升级为 Lake View.Image" % ext)
        ok(p.reg.get("%s\\%s\\%s" % (fa.USERCHOICE_ROOT, ext,
                                     fa.USERCHOICE_SUBKEY), "ProgId") is None,
           "%s 的 UserChoice 应已删除" % ext)


def test_missing_icon_falls_back_to_exe_icon():
    """ico 缺失时回退 "view.exe",0，不放弃修复、也不留下空图标。"""
    with Patched(icons_present=False) as p:
        seed_real_machine_state(p.reg)
        with _RealWriteProbe():
            repaired = fa.repair_legacy_bindings(_FAKE_EXE)
        eq(repaired, 4, "ico 缺失时仍应修复 4 项")
    prog_key = r"Software\Classes\%s" % fa.PROG_IMAGE
    eq(p.reg.get(prog_key + r"\DefaultIcon", ""), '"%s",0' % _FAKE_EXE,
       "ico 缺失时应回退为 \"view.exe\",0")
    eq(p.reg.get(r"Software\Classes\.jpg", ""), fa.PROG_IMAGE,
       ".jpg 仍应升级为使用分组 ProgID（图标为应用内嵌图标而非空白）")


def test_no_repair_needed_means_no_shell_notify():
    with Patched() as p:
        p.reg.seed(r"Software\Classes\.jpg", "", fa.PROG_IMAGE)
        with _RealWriteProbe():
            repaired = fa.repair_legacy_bindings(_FAKE_EXE)
    eq(repaired, 0, "已是分组 ProgID 时不应修复任何项")
    eq(p.shell.notify_count, 0, "无需修复时不应通知外壳")
    eq(p.reg.writes, [], "无需修复时不应产生任何写入")


def test_read_icon_health_is_read_only():
    with Patched() as p:
        seed_real_machine_state(p.reg)
        with _RealWriteProbe() as probe:
            health = fa.read_icon_health(_FAKE_EXE)
        eq(probe.calls, [], "read_icon_health 不得调用任何真实 winreg 写 API")
    eq(len(health), len(fa.all_extensions()), "应覆盖全部 24 个扩展名")
    eq(health[".jpg"]["needs_repair"], True, ".jpg 应报告需要修复")
    eq(health[".jpg"]["userchoice"], fa.APP_PROG_ID,
       ".jpg 的 UserChoice 应被如实报告")
    eq(health[".jpg"]["prog_id"], fa.PROG_IMAGE,
       ".jpg 应报告目标分组 ProgID")
    eq(health[".jpg"]["icon_available"], True,
       ".jpg 应报告 image_icon.ico 可用")
    eq(health[".tga"]["needs_repair"], True, ".tga 应报告需要修复")
    eq(health[".pdf"]["needs_repair"], False, ".pdf（Edge）不应报告需要修复")
    eq(health[".md"]["needs_repair"], False, ".md（无关联）不应报告需要修复")
    eq(p.reg.writes, [], "read_icon_health 期间不应产生任何写入")
    eq(p.reg.key_deletes, [], "read_icon_health 期间不应删除任何键")


def test_txt_semantics_unchanged_in_build_plan():
    """A1 回归：``build_association_plan`` 的 .txt 语义保持原样（分组 ProgID）。"""
    plan = fa.build_association_plan(
        {".txt": True}, executable=_FAKE_EXE,
        userchoice={".txt": fa.APP_PROG_ID})
    ext_ops = [op for op in plan
               if op.get("key") == r"Software\Classes\.txt" and op.get("name") == ""]
    eq(len(ext_ops), 1, ".txt 应恰好写一个默认值")
    eq(ext_ops[0]["data"], fa.PROG_TEXT, ".txt 默认值仍应为 Lake View.Text")
    uc_deletes = [op for op in plan if op.get("op") == "delete_key"
                  and op.get("ext") == ".txt"]
    eq(len(uc_deletes), 1, ".txt 的应用级 UserChoice 仍应被清理")
    # 图片即使出现在 checked 里也完全忽略（不写 .ext 默认值）
    plan2 = fa.build_association_plan({".jpg": True}, executable=_FAKE_EXE)
    eq([op for op in plan2 if op.get("key") == r"Software\Classes\.jpg"], [],
       "图片不应由设置页写入默认关联")


def test_repair_uses_only_userchoice_whitelist_targets():
    """所有键删除目标都必须落在 FileExts\\<ext>\\UserChoice 白名单内。"""
    with Patched() as p:
        seed_real_machine_state(p.reg)
        with _RealWriteProbe():
            fa.repair_legacy_bindings(_FAKE_EXE)
    for key in p.reg.key_deletes:
        ok(fa._is_userchoice_key(key),
           "删除目标 %r 不在 UserChoice 白名单内" % (key,))


def main():
    run("needs_icon_repair 判定规则", test_needs_icon_repair_rules)
    run("修复 .jpg：分组 ProgID + .ext 默认值 + 清 UserChoice",
        test_repair_jpg_writes_group_progid_and_ext_default)
    run("绝不碰别家程序（.pdf = MSEdgePDF）",
        test_repair_never_touches_other_program_association)
    run("19 个图片类型全部可修复", test_repair_all_17_image_types)
    run("ico 缺失回退 view.exe,0", test_missing_icon_falls_back_to_exe_icon)
    run("无需修复时不写不通知", test_no_repair_needed_means_no_shell_notify)
    run("read_icon_health 只读", test_read_icon_health_is_read_only)
    run("build_association_plan 的 .txt 语义未变",
        test_txt_semantics_unchanged_in_build_plan)
    run("删除目标白名单校验",
        test_repair_uses_only_userchoice_whitelist_targets)

    failed = [r for r in _RESULTS if not r[1]]
    print("\n==== 汇总: %d/%d 通过 ====" % (len(_RESULTS) - len(failed),
                                            len(_RESULTS)))
    if failed:
        for name, _ok_, msg in failed:
            print("  - %s : %s" % (name, msg))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
