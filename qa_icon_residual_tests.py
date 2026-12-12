# -*- coding: utf-8 -*-
"""QA — 图标残留修复（ProgID 默认值）纯内存验证。

**绝不写注册表**：``sys.modules['winreg']`` 整体替换为内存假件（源码里都是
函数内 ``import winreg``，因此一定拿到假件），同时把**真实** ``winreg`` 的写 API
换成「一调用就抛异常 + 计数」的毒丸（证明零真实写入）。本机是生产环境。

按 team-lead 给的真机只读快照播种：

* ``.tif``           UserChoice = Photos 的 AppX ProgID，**默认值 = LakeView.Document**
  → 旧逻辑（只看 UserChoice）永不修复；新逻辑必须改写为 ``Lake View.Image``
  且 **UserChoice 保持不动**（改默认值不影响 UserChoice 生效结果）。
* ``.tiff``          默认值 = ``Photoshop.TIFFFile.190``（别家）→ 零写入。
* ``.jpg``           默认值已是 ``Lake View.Image`` → 不重复写。

覆盖：
  R1  needs_default_value_fix 真值表（纯函数，不读注册表）
  R2  真机快照：``.tif`` 默认值被改写为 Lake View.Image，UC 不动
  R3  ``.tiff``（Photoshop）/ 别家默认值零写入
  R4  ``.jpg``（已是分组 ProgID）不重复写
  R5  ``LakeView.Document`` 整键被删除（HKCU），``Applications\\view.exe`` 保留
  R6  真实 winreg 写 API 调用次数 = 0（毒丸）
  R7  ``read_icon_health`` 新增字段：is_own_residual / needs_default_value_fix
  R8  ``RepairResult`` 兼容 int，且区分 residual_fixed / seized
  R9  安装包断言：卸载段覆盖 5 个分组 ProgID + LakeView.Document

运行：
    C:/Users/OuyangQiuli/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_icon_residual_tests.py
"""

import io
import os
import sys
import types

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import winreg as REAL_WINREG  # noqa: E402  - 仅用于毒丸与还原

# 生产机红线：整体替换 winreg（本文件另有自己的 FAKE_WINREG，_Seam 会再换一次，
# 两者都带同一个 <fake-winreg> 标记；这里先把「默认值」设成假件，任何漏网调用
# 都不可能落到真实注册表上）。
from tests._fake_winreg import (  # noqa: E402
    FAKE_FILE_MARKER, assert_fake_winreg, install_fake_winreg)

_SHARED_FAKE = install_fake_winreg()
assert_fake_winreg()

_RESULTS = []

HKCU = 0x80000001
HKLM = 0x80000002
HKCR = 0x80000000
KEY_READ = 0x20019
KEY_SET_VALUE = 0x0002
KEY_ALL_ACCESS = 0xF003F
REG_SZ = 1
REG_NONE = 0
REG_DW = 4

CLA = r"Software\Classes"
UC_ROOT = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts"
PHOTOS_PROGID = "AppXk0g4vb8gvt7b93tg50ybcy892pge6jmt"
PS_TIFF = "Photoshop.TIFFFile.190"


def check(name, cond, detail=""):
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


# ══════════════════════ 内存假 winreg ══════════════════════


class _Key:
    """假注册表键句柄（支持 with 语句）。"""

    def __init__(self, store, root, subkey):
        self.store = store
        self.root = root
        self.subkey = subkey

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class Store:
    """``{(root, subkey_lower): {name_lower: (value, type)}}`` + 操作明细。"""

    def __init__(self):
        self.data = {}
        self.writes = []
        self.value_deletes = []
        self.key_deletes = []

    @staticmethod
    def norm(subkey):
        return str(subkey).replace("/", "\\").strip("\\").lower()

    def exists(self, root, subkey):
        return (root, self.norm(subkey)) in self.data

    def ensure(self, root, subkey):
        """建键（并隐式建出所有祖先键，与真实注册表一致）。"""
        norm = self.norm(subkey)
        parts = norm.split("\\") if norm else []
        for index in range(1, len(parts) + 1):
            self.data.setdefault((root, "\\".join(parts[:index])), {})
        return self.data[(root, norm)]

    def put(self, root, subkey, name="", value="", typ=REG_SZ):
        self.ensure(root, subkey)[str(name).lower()] = (value, typ)

    def get(self, root, subkey, name=""):
        values = self.data.get((root, self.norm(subkey)))
        if values is None:
            return None
        item = values.get(str(name).lower())
        return None if item is None else item[0]

    def key_exists(self, root, subkey):
        return self.exists(root, subkey)


STORE = Store()


def _children(root, subkey):
    """返回某键的直接子键名列表。"""
    prefix = STORE.norm(subkey) + "\\"
    names = []
    for (r, sub) in STORE.data:
        if r != root or not sub.startswith(prefix):
            continue
        rest = sub[len(prefix):]
        if not rest:
            continue
        head = rest.split("\\")[0]
        if head not in names:
            names.append(head)
    return names


def OpenKey(root, subkey, reserved=0, access=0):
    """假 OpenKey：键不存在抛 FileNotFoundError。"""
    if not STORE.exists(root, subkey):
        raise FileNotFoundError(2, "系统找不到指定的文件。", subkey)
    return _Key(STORE, root, subkey)


def CreateKeyEx(root, subkey, reserved=0, access=0, option=0):
    """假 CreateKeyEx：建键（已存在则打开）。"""
    STORE.ensure(root, subkey)
    STORE.writes.append(("CreateKeyEx", root, Store.norm(subkey)))
    return _Key(STORE, root, subkey)


def QueryValueEx(key, name):
    """假 QueryValueEx：值不存在抛 FileNotFoundError。"""
    values = STORE.data.get((key.root, Store.norm(key.subkey))) or {}
    item = values.get(str(name).lower())
    if item is None:
        raise FileNotFoundError(2, "系统找不到指定的文件。", name)
    return item


def SetValueEx(key, name, reserved, typ, data):
    """假 SetValueEx：写值并记录明细（供断言）。"""
    STORE.ensure(key.root, key.subkey)[str(name).lower()] = (data, typ)
    STORE.writes.append(("SetValueEx", key.root, Store.norm(key.subkey),
                         str(name).lower(), data))


def DeleteValue(key, name):
    """假 DeleteValue：值不存在抛 FileNotFoundError。"""
    values = STORE.data.get((key.root, Store.norm(key.subkey)))
    if values is None or str(name).lower() not in values:
        raise FileNotFoundError(2, "系统找不到指定的文件。", name)
    del values[str(name).lower()]
    STORE.value_deletes.append((key.root, Store.norm(key.subkey),
                                str(name).lower()))


def DeleteKey(root, subkey):
    """假 DeleteKey：有子键时抛 OSError（与真实 API 一致）。"""
    norm = Store.norm(subkey)
    if not STORE.exists(root, subkey):
        raise FileNotFoundError(2, "系统找不到指定的文件。", subkey)
    if _children(root, subkey):
        raise OSError(5, "拒绝访问。（键非空）", subkey)
    del STORE.data[(root, norm)]
    STORE.key_deletes.append((root, norm))


def EnumKey(key, index):
    """假 EnumKey：越界抛 OSError（与真实 API 一致）。"""
    names = _children(key.root, key.subkey)
    if index >= len(names):
        raise OSError(259, "没有更多的数据。")
    return names[index]


def CloseKey(_key):
    """假 CloseKey：无操作。"""
    return None


def FlushKey(_key):
    """假 FlushKey：无操作。"""
    return None


FAKE_WINREG = types.ModuleType("winreg")
for _name, _value in (
        ("HKEY_CURRENT_USER", HKCU), ("HKEY_LOCAL_MACHINE", HKLM),
        ("HKEY_CLASSES_ROOT", HKCR), ("KEY_READ", KEY_READ),
        ("KEY_SET_VALUE", KEY_SET_VALUE), ("KEY_ALL_ACCESS", KEY_ALL_ACCESS),
        ("REG_SZ", REG_SZ), ("REG_NONE", REG_NONE), ("REG_DWORD", REG_DW),
        ("OpenKey", OpenKey), ("CreateKeyEx", CreateKeyEx),
        ("QueryValueEx", QueryValueEx), ("SetValueEx", SetValueEx),
        ("DeleteValue", DeleteValue), ("DeleteKey", DeleteKey),
        ("EnumKey", EnumKey), ("CloseKey", CloseKey), ("FlushKey", FlushKey)):
    setattr(FAKE_WINREG, _name, _value)
# 「整模块替换」的统一标记：assert_fake_winreg() 靠它确认没在真件上跑
FAKE_WINREG.__file__ = FAKE_FILE_MARKER


# ══════════════════════ 真实 winreg 毒丸 ══════════════════════

REAL_WRITE_CALLS = []
_POISONED_NAMES = ("CreateKeyEx", "CreateKey", "SetValueEx", "DeleteValue",
                   "DeleteKey", "DeleteKeyEx", "SetValue", "SaveKey")
_ORIG = {name: getattr(REAL_WINREG, name, None) for name in _POISONED_NAMES}


def _poison(name):
    """生成毒丸：被调用即记录并抛异常（证明没有任何真实写入）。"""
    def _boom(*args, **kwargs):
        REAL_WRITE_CALLS.append((name, args, kwargs))
        raise RuntimeError("毒丸：真实注册表写 API 被调用 -> winreg.%s" % name)
    return _boom


class _Seam:
    """把假 winreg 装进 sys.modules，并毒丸真实写 API；退出时完整还原。"""

    def __enter__(self):
        for name, original in _ORIG.items():
            if original is not None:
                setattr(REAL_WINREG, name, _poison(name))
        self._saved_module = sys.modules.get("winreg")
        sys.modules["winreg"] = FAKE_WINREG
        assert_fake_winreg()          # 红线：进入 seam 后再确认一次
        return self

    def __exit__(self, *_exc):
        for name, original in _ORIG.items():
            if original is not None:
                setattr(REAL_WINREG, name, original)
        if self._saved_module is not None:
            sys.modules["winreg"] = self._saved_module
        else:
            sys.modules.pop("winreg", None)
        return False


# ══════════════════════ 播种真机快照 ══════════════════════


def seed_real_snapshot():
    """按真机只读快照播种（team-lead 已核实）。"""
    STORE.data.clear()
    del STORE.writes[:]
    del STORE.value_deletes[:]
    del STORE.key_deletes[:]
    del REAL_WRITE_CALLS[:]

    # .tif：UserChoice = Photos AppX，HKCU 默认值 = 旧通用 ProgID（本产品残留）
    STORE.put(HKCU, "%s\\.tif\\UserChoice" % UC_ROOT, "ProgId", PHOTOS_PROGID)
    STORE.put(HKCU, "%s\\.tif\\UserChoice" % UC_ROOT, "Hash", "TiFhash==")
    STORE.put(HKCU, "%s\\.tif" % CLA, "", "LakeView.Document")
    # .tiff：默认值是 Photoshop 的（别家，绝不能动）
    STORE.put(HKCU, "%s\\.tiff" % CLA, "", PS_TIFF)
    # .jpg：已经是正确分组 ProgID
    STORE.put(HKCU, "%s\\.jpg" % CLA, "", "Lake View.Image")
    # 旧通用 ProgID 键本身（含 DefaultIcon 子树）
    STORE.put(HKCU, "%s\\LakeView.Document" % CLA, "", "Lake View 文档")
    STORE.put(HKCU, "%s\\LakeView.Document\\DefaultIcon" % CLA, "",
              r"C:\Program Files\Lake\Lake View\_internal\view_icon.ico")
    STORE.put(HKCU, "%s\\LakeView.Document\\shell\\open\\command" % CLA, "",
              r'"C:\Program Files\Lake\Lake View\view.exe" "%1"')
    # Applications\view.exe（应用注册，保留，绝不能被删）
    STORE.put(HKCU, "%s\\Applications\\view.exe" % CLA, "", "Lake View")
    # .pdf 已被 Edge 抢占（UserChoice 别家）→ 不得有任何写入
    STORE.put(HKCU, "%s\\.pdf\\UserChoice" % UC_ROOT, "ProgId", "MSEdgePDF")


def _run_repair(exe=r"C:\Program Files\Lake\Lake View\view.exe"):
    """在假 winreg 环境里跑一次 repair_legacy_bindings（外壳通知静默）。"""
    from utils import file_association as fa
    with _Seam():
        original_notify = fa.notify_shell_assoc_changed
        fa.notify_shell_assoc_changed = lambda: None
        try:
            # 显式开启旧 ProgID 清理（产品运行期由 lake_view 传同样的 True）
            return fa.repair_legacy_bindings(exe, purge_legacy=True)
        finally:
            fa.notify_shell_assoc_changed = original_notify


# ══════════════════════ R1 纯函数真值表 ══════════════════════


def test_r1_needs_default_value_fix_truth_table():
    """纯函数：只看 HKCU 默认值归属，绝不看 UserChoice。"""
    from utils import file_association as fa
    eq = {
        (".tif", "LakeView.Document"): True,
        (".tif", "Applications\\view.exe"): True,
        (".tif", "Lake View.Image"): False,       # 已正确
        (".tif", PS_TIFF): False,                 # 别家
        (".tif", None): False,
        (".tif", ""): False,
        (".jpg", "Lake View.Text"): True,         # 本产品但分组错了
        (".jpg", "lake view.image"): False,       # 大小写不敏感
        (".pdf", "LakeView.Document"): True,
        (".pdf", "Lake View.PDF"): False,
    }
    for (ext, value), expected in eq.items():
        got = fa.needs_default_value_fix(ext, value)
        check("R1 needs_default_value_fix(%r, %r) == %s" % (ext, value, expected),
              got == expected, "实际 %r" % (got,))
    check("R1.b 纯函数不读注册表",
          not STORE.writes and not REAL_WRITE_CALLS,
          "writes=%r poison=%r" % (STORE.writes, REAL_WRITE_CALLS))


# ══════════════════════ R2 真机快照：.tif 被修 ══════════════════════


def test_r2_tif_residual_fixed_userchoice_untouched():
    """``.tif``（UC=Photos，默认值=LakeView.Document）→ 改写为 Lake View.Image。"""
    seed_real_snapshot()
    repaired = _run_repair()
    value = STORE.get(HKCU, "%s\\.tif" % CLA, "")
    check("R2 .tif 默认值改写为 Lake View.Image", value == "Lake View.Image",
          "实际 %r" % (value,))
    uc = STORE.get(HKCU, "%s\\.tif\\UserChoice" % UC_ROOT, "ProgId")
    check("R2 UserChoice 保持不动（仍是 Photos AppX）", uc == PHOTOS_PROGID,
          "实际 %r" % (uc,))
    check("R2 .tif 的 UserChoice 键未被删除",
          STORE.key_exists(HKCU, "%s\\.tif\\UserChoice" % UC_ROOT))
    check("R2 Lake View.Image ProgID 已写（图标字典）",
          STORE.get(HKCU, "%s\\Lake View.Image\\DefaultIcon" % CLA) not in (None, ""),
          "DefaultIcon=%r" % (STORE.get(HKCU, "%s\\Lake View.Image\\DefaultIcon" % CLA),))
    check("R2 返回值区分 residual_fixed", ".tif" in repaired.residual_fixed,
          "%r" % (repaired.as_dict(),))
    check("R2 .tif 未计入 seized（UserChoice 不属于本产品）",
          ".tif" not in repaired.seized, "%r" % (repaired.as_dict(),))


# ══════════════════════ R3 别家默认值零写入 ══════════════════════


def test_r3_foreign_default_untouched():
    """``.tiff`` = Photoshop / ``.pdf`` UC = Edge → 零写入。"""
    seed_real_snapshot()
    _run_repair()
    value = STORE.get(HKCU, "%s\\.tiff" % CLA, "")
    check("R3 .tiff 默认值保持 Photoshop.TIFFFile.190", value == PS_TIFF,
          "实际 %r" % (value,))
    tiff_writes = [w for w in STORE.writes
                   if Store.norm(w[2] if len(w) > 2 else "") == ".tiff"]
    check("R3 .tiff 零写入", not tiff_writes, "%r" % (tiff_writes,))
    check("R3 .tiff UserChoice 零删除",
          not any(".tiff" in str(d) for d in STORE.key_deletes),
          "%r" % (STORE.key_deletes,))
    pdf_writes = [w for w in STORE.writes
                  if ".pdf" in (Store.norm(w[2]) if len(w) > 2 else "")]
    check("R3 .pdf（Edge 占用）零写入", not pdf_writes, "%r" % (pdf_writes,))


# ══════════════════════ R4 已是分组 ProgID 不重复写 ══════════════════════


def test_r4_correct_group_progid_not_rewritten():
    """``.jpg`` 默认值已是 Lake View.Image → 不重复写。"""
    seed_real_snapshot()
    _run_repair()
    jpg_writes = [w for w in STORE.writes
                  if len(w) == 5 and Store.norm(w[2]) == ".jpg"]
    check("R4 .jpg 默认值不重复写", not jpg_writes, "%r" % (jpg_writes,))


# ══════════════════════ R5 旧 ProgID 整键删除 ══════════════════════


def test_r5_legacy_progid_purged():
    """``LakeView.Document`` 整棵子树被删；``Applications\\view.exe`` 保留。"""
    seed_real_snapshot()
    repaired = _run_repair()
    check("R5 LakeView.Document 键已删除",
          not STORE.key_exists(HKCU, "%s\\LakeView.Document" % CLA),
          "剩余=%r" % ([k for k in STORE.data if "lakeview.document" in k[1]],))
    check("R5 子键 DefaultIcon 一并删除",
          not STORE.key_exists(HKCU, "%s\\LakeView.Document\\DefaultIcon" % CLA))
    check("R5 Applications\\view.exe 保留（绝不能被删）",
          STORE.key_exists(HKCU, "%s\\Applications\\view.exe" % CLA))
    check("R5 Applications 子树无删除记录",
          not any("applications" in sub for _r, sub in STORE.key_deletes),
          "%r" % (STORE.key_deletes,))
    check("R5 RepairResult.legacy_purged 为 True", repaired.legacy_purged is True,
          "%r" % (repaired.as_dict(),))


# ══════════════════════ R6 毒丸：零真实写入 ══════════════════════


def test_r6_no_real_registry_write():
    """整个过程不得调用任何真实 winreg 写 API。"""
    seed_real_snapshot()
    _run_repair()
    check("R6 真实 winreg 写 API 调用次数 = 0", not REAL_WRITE_CALLS,
          "%r" % (REAL_WRITE_CALLS[:3],))


# ══════════════════════ R7 read_icon_health 新字段 ══════════════════════


def test_r7_icon_health_fields():
    """``read_icon_health`` 增加 hkcu_default / is_own_residual / needs_default_value_fix。"""
    seed_real_snapshot()
    from utils import file_association as fa
    with _Seam():
        health = fa.read_icon_health(r"C:\Program Files\Lake\Lake View\view.exe")
    entry = health[".tif"]
    check("R7 .tif hkcu_default 如实报告",
          entry.get("hkcu_default") == "LakeView.Document",
          "%r" % (entry.get("hkcu_default"),))
    check("R7 .tif is_own_residual = True", entry.get("is_own_residual") is True)
    check("R7 .tif needs_default_value_fix = True",
          entry.get("needs_default_value_fix") is True)
    check("R7 .tif needs_repair 仍为 False（抢占语义不看残留）",
          entry.get("needs_repair") is False,
          "UserChoice=%r" % (entry.get("userchoice"),))
    check("R7 .tiff is_own_residual = False",
          health[".tiff"].get("is_own_residual") is False)
    check("R7 .jpg 无残留", health[".jpg"].get("is_own_residual") is False)
    check("R7 read_icon_health 期间零写入",
          not STORE.writes and not REAL_WRITE_CALLS,
          "writes=%r poison=%r" % (STORE.writes, REAL_WRITE_CALLS))


# ══════════════════════ R8 RepairResult 兼容 int ══════════════════════


def test_r8_repair_result_int_compatible():
    """返回值仍是 int（旧调用方 ``if repaired:`` / ``== n`` 均成立）。"""
    seed_real_snapshot()
    repaired = _run_repair()
    check("R8 isinstance(int)", isinstance(repaired, int),
          "type=%r" % (type(repaired),))
    check("R8 int 值 = 去重后的修复总数",
          int(repaired) == len(set(repaired.residual_fixed) | set(repaired.seized)),
          "int=%d residual=%r seized=%r" % (int(repaired),
                                            repaired.residual_fixed,
                                            repaired.seized))
    check("R8 修复总数 >= 1（.tif 必须被修）", int(repaired) >= 1,
          "int=%d" % int(repaired))
    check("R8 as_dict 结构完整",
          set(repaired.as_dict()) == {"total", "residual_fixed", "seized",
                                      "legacy_purged"},
          "%r" % (repaired.as_dict(),))
    check("R8 非 Windows 分支返回空 RepairResult（源码守卫存在）",
          "RepairResult()" in io.open(
              os.path.join(ROOT, "utils", "file_association.py"),
              encoding="utf-8").read())


# ══════════════════════ R9 安装包断言 ══════════════════════


def test_r9_iss_uninstall_covers_progids():
    """卸载段必须覆盖 5 个分组 ProgID + 旧通用 LakeView.Document。"""
    src = io.open(os.path.join(ROOT, "LakeViewInstaller.iss"),
                  encoding="utf-8").read()
    uninstall = src[src.index("procedure InitializeUninstaller"):]
    for prog_id in ("Lake View.PDF", "Lake View.MD", "Lake View.Text",
                    "Lake View.Web", "Lake View.Image", "LakeView.Document"):
        line = "RegDeleteKeyIncludingSubkeys(HKCU, 'Software\\Classes\\%s');" % prog_id
        check("R9 卸载段覆盖 %s" % prog_id, line in uninstall)
    check("R9 备份键也在卸载清理范围内",
          "Software\\Lake View\\AssocBackup" in uninstall)
    check("R9 安装完成时也清一次旧键",
          "RegDeleteKeyIncludingSubkeys(HKCU, 'Software\\Classes\\LakeView.Document')"
          in src[src.index("procedure CurStepChanged"):src.index(
              "function FindExistingAncestorDir")])


def main():
    """入口：依次运行 R1–R9，返回进程退出码。"""
    print("=" * 72)
    print("QA：图标残留修复（ProgID 默认值）纯内存验证")
    print("=" * 72)
    for name, func in (
            ("R1.needs_default_value_fix_truth_table",
             test_r1_needs_default_value_fix_truth_table),
            ("R2.tif_residual_fixed", test_r2_tif_residual_fixed_userchoice_untouched),
            ("R3.foreign_default_untouched", test_r3_foreign_default_untouched),
            ("R4.correct_progid_not_rewritten",
             test_r4_correct_group_progid_not_rewritten),
            ("R5.legacy_progid_purged", test_r5_legacy_progid_purged),
            ("R6.no_real_registry_write", test_r6_no_real_registry_write),
            ("R7.icon_health_fields", test_r7_icon_health_fields),
            ("R8.repair_result_int_compatible",
             test_r8_repair_result_int_compatible),
            ("R9.iss_uninstall_scope", test_r9_iss_uninstall_covers_progids)):
        try:
            func()
        except Exception:
            import traceback
            check(name, False, "异常:\n%s" % traceback.format_exc())
    total = len(_RESULTS)
    passed = sum(1 for _n, good, _d in _RESULTS if good)
    print("=" * 72)
    print("结果: %d/%d PASS" % (passed, total))
    for name, good, detail in _RESULTS:
        if not good:
            print("  - %s : %s" % (name, detail))
    print("=" * 72)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
