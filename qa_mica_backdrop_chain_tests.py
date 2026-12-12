# -*- coding: utf-8 -*-
"""QA — 1.6.0 云母/Acrylic **材质不被覆盖** 的行为级链路套件（offscreen，零系统变更）。

背景（用户两次反馈「云母没效果」的 P0）
----------------------------------------
``gui/lake_view.py`` 里有**两处** ``MicaBackdrop.apply()``：

* ``_apply_mica_backdrop``  →  ``apply(hwnd, dark, backdrop=_BACKDROP_TYPE)``(=3 Acrylic) ✔
* ``_apply_side_panel_theme``（主题刷新）→ 修复前是 **无参** ``apply(hwnd, dark)``，
  用默认材质 2(Mica) 把刚写好的 3 **覆盖回去**。

于是诊断读回一直是 ``backdrop_type_readback=2``，用户看到的是 Mica 浅灰。
1.6.0 的修复是**双保险**：
  ① ``_apply_side_panel_theme`` 也显式传 ``backdrop=_BACKDROP_TYPE``；
  ② ``MicaBackdrop.apply`` 的 ``backdrop`` 默认为 ``None`` = **沿用本实例上次材质**
     （首次仍是 2，保持旧行为）。

因为两处修复**各自都足以**修好这个 bug，只回退 ① 探针不会变红（② 会兜住）。
所以本套件把**「调用点无参 + apply 默认材质恢复 2」**（= 修复前的真实语义）
作为**负向回归基线**，断言它必须复现出 ``[3, 2, 2]`` 这一原 Bug 形态。

覆盖
----
  A  产品真实调用链 ``_apply_mica_backdrop`` → ``_apply_mica_styles``
     → ``_apply_side_panel_theme(force=True)``：
     DWM 属性 38 **最后一次写入 == 3**，且序列中**不含 2**
  B2 **负向回归基线**（临时目录副本，不改真实源文件）：必须复现 ``[3, 2, 2]``
  C  材质粘性：``apply(backdrop=3)`` → 无参 ``apply()`` 仍写 3；失败不改写 ``_backdrop``
  D  源码静态断言：所有 ``backdrop.apply`` 调用点都显式传 ``backdrop``；含 ``_BACKDROP_TYPE = 3``
  Z  隔离举证：真实 ``gui/lake_view.py`` 与 ``~/.lake_view/config.json`` 的 sha256 前后不变

安全约定：``QT_QPA_PLATFORM=offscreen``；云母走**带原型校验的内存假 dwmapi**，
**不写真实 DWM**；配置落盘指向临时目录；不写注册表；不删除任何文件。

运行：
    QT_QPA_PLATFORM=offscreen \\
    C:/Users/OuyangQiuli/.workbuddy/binaries/python/envs/default/Scripts/python.exe \\
        qa_mica_backdrop_chain_tests.py
"""

from __future__ import annotations

import ast
import ctypes
import hashlib
import importlib.util
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import QApplication  # noqa: E402

import gui.mica_backdrop as mb  # noqa: E402
import gui.lake_view as lv  # noqa: E402
import utils.config as ucfg  # noqa: E402
from utils.gpu_caps import GpuCaps  # noqa: E402

_RESULTS = []
TEMP_DIRS = []
APP = QApplication.instance() or QApplication([])

DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_MICA = 2
DWMSBT_ACRYLIC = 3
FIXED_CALL = "backdrop.apply(hwnd, dark, backdrop=_BACKDROP_TYPE)"
LEGACY_CALL = "backdrop.apply(hwnd, dark)"
LAKE_VIEW_PATH = os.path.join(ROOT, "gui", "lake_view.py")


def check(label, ok, detail=""):
    """记录并打印一条断言结果。"""
    ok = bool(ok)
    _RESULTS.append((label, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", label,
                       ("  | " + str(detail)) if detail != "" else ""))
    return ok


def sha256_file(path):
    """文件 sha256（用于「真实源文件未被改动」的举证）。"""
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def tmpdir(prefix):
    """建临时目录（不删除：生产机禁止 rm）。"""
    path = tempfile.mkdtemp(prefix="qa_mica_chain_%s_" % prefix)
    TEMP_DIRS.append(path)
    return path


def pump(ms=80):
    """跑一小会儿事件循环。"""
    end = time.time() + ms / 1000.0
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.003)
    APP.processEvents()


# ══════════════════ 带原型校验的内存假 dwmapi ══════════════════

class FakeDwm:
    """记录每次 DWM 属性写入；可用 ``fail_attrs`` 注入失败。"""

    def __init__(self):
        self.writes = []          # [(attr, value, size)]
        self.fail_attrs = set()
        proto_set = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                       ctypes.c_uint, ctypes.c_void_p,
                                       ctypes.c_uint)

        @proto_set
        def _set(hwnd, attr, data, size):  # pragma: no cover - ctypes 回调
            try:
                value = ctypes.cast(data,
                                    ctypes.POINTER(ctypes.c_int)).contents.value
            except Exception as exc:  # noqa: BLE001
                value = "DerefFail:%r" % (exc,)
            attr = int(attr)
            self.writes.append((attr, value, int(size)))
            return 0x80070057 if attr in self.fail_attrs else 0

        proto_ext = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                       ctypes.POINTER(mb._MARGINS))

        @proto_ext
        def _ext(hwnd, margins):  # pragma: no cover
            return 0

        self.DwmSetWindowAttribute = _set
        self.DwmExtendFrameIntoClientArea = _ext

    def backdrop_writes(self):
        """属性 38 的写入值序列。"""
        return [value for attr, value, _size in self.writes
                if attr == DWMWA_SYSTEMBACKDROP_TYPE]


def install_fake_dwm(dwm):
    """把 dwmapi 换成内存假件（**不写真实 DWM**）。"""
    mb._load_dwmapi = lambda: dwm
    mb._windows_build = lambda: 22621
    mb.reset_dll_cache()


def make_config():
    """真实 AppConfig，但落盘路径改到临时目录。"""
    path = tmpdir("cfg")
    cfg = ucfg.AppConfig()
    cfg.config_dir = path
    cfg.config_file = os.path.join(path, "config.json")
    return cfg


def fake_caps(mica_ok=True, build=22621):
    """能力快照（mica_ok=True 才能真正走到 apply）。"""
    return GpuCaps(platform_ok=True, win_build=build, win11=build >= 22000,
                   d3d11_feature_level=0xB100, d3d11_ok=True, dx12_ok=True,
                   mica_ok=bool(mica_ok), adapter_name="QA假显卡",
                   reason="QA 链路套件")


def make_viewer(cls=lv.LakeViewViewer, config=None):
    """构造主窗口（offscreen，不显示真实窗口）。"""
    cfg = config or make_config()
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: cfg
    try:
        viewer = cls(defer_show=True)
    finally:
        ucfg.AppConfig = saved
    viewer.config = cfg
    viewer._settings_dialog = None
    viewer._mica_eligible_pre_show = lambda: False   # 不触发真 DWM
    viewer.resize(900, 640)
    return viewer


def run_chain(viewer, dwm):
    """走产品真实调用链，返回 (apply 返回值, 属性 38 写入序列)。"""
    viewer._last_gpu_caps = fake_caps(mica_ok=True)
    viewer._mica_backdrop = mb.MicaBackdrop()
    dwm.writes.clear()
    ok = viewer._apply_mica_backdrop(True, fake_caps(mica_ok=True))
    pump(60)
    # 再显式触发一次主题刷新（模拟系统主题变化 / 用户切主题）
    viewer._apply_side_panel_theme(force=True)
    pump(60)
    return ok, list(dwm.backdrop_writes())


# ══════════════════ A. 正向：真实链路最后写 38 == 3 ══════════════════

def test_a_chain_keeps_acrylic():
    """A 段：真实调用链后，属性 38 的最后一次写入必须是 3。"""
    print("\n── A. 真实调用链：属性 38 最后一次写入必须是 3(Acrylic) ──")
    dwm = FakeDwm()
    install_fake_dwm(dwm)
    viewer = make_viewer()
    ok, seq = run_chain(viewer, dwm)
    print("     _apply_mica_backdrop 返回=%r 属性38写入序列=%r" % (ok, seq))
    check("A1 _apply_mica_backdrop 返回 True", ok is True, ok)
    check("A2 属性 38 有写入", bool(seq), seq)
    check("A3 **最后一次**写入 38 == 3（Acrylic 没被覆盖回 Mica）",
          bool(seq) and seq[-1] == DWMSBT_ACRYLIC, seq)
    check("A4 序列中不含 2（Mica 未出现）", DWMSBT_MICA not in seq, seq)
    check("A5 序列中每个值都是 3",
          bool(seq) and all(value == DWMSBT_ACRYLIC for value in seq), seq)
    viewer.close()
    pump(30)


# ══════════════════ B2. 负向回归基线（临时副本，不改真实源文件）══════════════════

def _load_variant_copy(revert_call_site=True):
    """把 ``gui/lake_view.py`` 复制到临时目录并（可选）把调用点改回无参。

    **产品源文件只读**：副本落在系统 temp 目录，以 ``gui.`` 包名加载，
    这样 ``from .crash_dialog import`` 的相对导入仍然可用。
    """
    with open(LAKE_VIEW_PATH, "r", encoding="utf-8") as handle:
        src = handle.read()
    occurrences = src.count(FIXED_CALL)
    if revert_call_site:
        if occurrences != 1:
            raise AssertionError("预期修复后的调用点恰好 1 处，实际 %d"
                                 % occurrences)
        src = src.replace(FIXED_CALL, LEGACY_CALL)
    folder = tmpdir("variant")
    path = os.path.join(folder, "lake_view_variant.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(src)
    name = "gui.qa_mica_chain_variant"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module, path


def test_b2_negative_baseline():
    """B2 段：把修复前的真实语义还原出来，探针必须变红（复现 [3, 2, 2]）。"""
    print("\n── B2. 负向回归基线：还原修复前语义 → 必须复现 [3, 2, 2] ──")
    real_before = sha256_file(LAKE_VIEW_PATH)
    original_apply = mb.MicaBackdrop.apply

    def legacy_apply(self, hwnd, dark, backdrop=DWMSBT_MICA):
        """1.6.0 修复前的 apply 语义：默认材质 2(Mica)，无粘性。"""
        return original_apply(self, hwnd, dark, backdrop=backdrop)

    mb.MicaBackdrop.apply = legacy_apply
    try:
        module, copy_path = _load_variant_copy(revert_call_site=True)
        dwm = FakeDwm()
        install_fake_dwm(dwm)
        viewer = make_viewer(cls=module.LakeViewViewer)
        _ok, seq = run_chain(viewer, dwm)
        print("     B2 属性38写入序列=%r" % (seq,))
        check("B2-1 负向基线：序列复现原 Bug 形态 [3, 2, 2]",
              seq == [DWMSBT_ACRYLIC, DWMSBT_MICA, DWMSBT_MICA], seq)
        check("B2-2 负向基线：最后写入确实回到 2（Mica）",
              bool(seq) and seq[-1] == DWMSBT_MICA, seq)
        with open(copy_path, "r", encoding="utf-8") as handle:
            copy_src = handle.read()
        check("B2-3 副本里调用点确实被改回无参",
              LEGACY_CALL in copy_src and FIXED_CALL not in copy_src,
              "副本 %s" % copy_path)
        viewer.close()
        pump(30)
        sys.modules.pop("gui.qa_mica_chain_variant", None)
    finally:
        mb.MicaBackdrop.apply = original_apply
        mb.reset_dll_cache()

    real_after = sha256_file(LAKE_VIEW_PATH)
    check("B2-4 真实 gui/lake_view.py 的 sha256 前后不变（未改产品源码）",
          real_before == real_after, "before=%s after=%s"
          % (real_before[:16], real_after[:16]))


# ══════════════════ C. 材质粘性 ══════════════════

def test_c_sticky_material():
    """C 段：apply 的材质粘性。"""
    print("\n── C. 材质粘性 ──")
    dwm = FakeDwm()
    install_fake_dwm(dwm)
    backdrop = mb.MicaBackdrop()
    ok1 = backdrop.apply(0x1234, True, backdrop=DWMSBT_ACRYLIC)
    seq1 = dwm.backdrop_writes()
    check("C1 apply(backdrop=3) 成功且写 38=3",
          ok1 and seq1 == [DWMSBT_ACRYLIC], (ok1, seq1))
    ok2 = backdrop.apply(0x1234, True)
    seq2 = dwm.backdrop_writes()
    check("C2 无参 apply 仍写 38=3（没被退回 2）",
          ok2 and seq2[-1] == DWMSBT_ACRYLIC, (ok2, seq2))
    check("C3 实例 _backdrop 记为 3",
          getattr(backdrop, "_backdrop", None) == DWMSBT_ACRYLIC,
          getattr(backdrop, "_backdrop", None))
    backdrop.apply(0x1234, True, backdrop=DWMSBT_MICA)
    dwm.writes.clear()
    backdrop.apply(0x1234, True)
    seq3 = dwm.backdrop_writes()
    check("C4 显式 2 后无参 apply 跟随写 2（粘性跟随最后一次显式值）",
          seq3 == [DWMSBT_MICA], seq3)
    # 失败不改写 _backdrop：38 与 1029 必须同时失败（只失败 38 会退到 1029 并成功）
    dwm.fail_attrs.update({DWMWA_SYSTEMBACKDROP_TYPE, 1029})
    before = getattr(backdrop, "_backdrop", None)
    ok_fail = backdrop.apply(0x1234, True, backdrop=DWMSBT_ACRYLIC)
    after = getattr(backdrop, "_backdrop", None)
    check("C5 apply 失败不改写 _backdrop（仍是上次成功值）",
          ok_fail is False and before == after,
          "ok=%r before=%r after=%r" % (ok_fail, before, after))
    dwm.fail_attrs.clear()
    mb.reset_dll_cache()


# ══════════════════ D. 源码静态断言 ══════════════════

def test_d_static_callsites():
    """D 段：所有 backdrop.apply 调用点都显式传 backdrop。"""
    print("\n── D. 源码静态断言 ──")
    with open(LAKE_VIEW_PATH, "r", encoding="utf-8") as handle:
        src = handle.read()
    tree = ast.parse(src)
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_src = ast.unparse(node.func)
        if not func_src.endswith(".apply"):
            continue
        if "backdrop" not in func_src:
            continue
        calls.append((node.lineno, func_src, [k.arg for k in node.keywords]))
    calls.sort()
    print("     backdrop.apply 调用点: %r" % (calls,))
    missing = [item for item in calls if "backdrop" not in item[2]]
    check("D1 所有 backdrop.apply 调用点都显式传 backdrop",
          not missing, missing)
    check("D2 至少 2 处调用点（背景应用 + 主题刷新）", len(calls) >= 2, calls)
    check("D3 源码含 _BACKDROP_TYPE = 3",
          any(line.strip() == "_BACKDROP_TYPE = 3"
              for line in src.splitlines()),
          [line for line in src.splitlines() if "_BACKDROP_TYPE =" in line])
    check("D4 源码里不再存在无参的 backdrop.apply(hwnd, dark)",
          LEGACY_CALL not in src.replace(FIXED_CALL, ""),
          "命中 %r" % (LEGACY_CALL,))


# ══════════════════ Z. 隔离举证 ══════════════════

def test_z_isolation():
    """Z 段：用户配置在本套件运行前后未被改写。"""
    print("\n── Z. 隔离举证 ──")
    path = os.path.join(os.path.expanduser("~"), ".lake_view", "config.json")
    if not os.path.exists(path):
        check("Z1 ~/.lake_view/config.json 存在", False, path)
        return
    with open(path, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    print("     ~/.lake_view/config.json sha256 = %s" % digest)
    check("Z1 用户配置 sha256 = %s" % digest, True, digest)


def main():
    print("=" * 72)
    print("1.6.0 云母/Acrylic 材质链路（行为级，offscreen）")
    print("=" * 72)
    config_path = os.path.join(os.path.expanduser("~"), ".lake_view",
                               "config.json")
    before = sha256_file(config_path) if os.path.exists(config_path) else ""
    source_before = sha256_file(LAKE_VIEW_PATH)
    for func in (test_a_chain_keeps_acrylic, test_b2_negative_baseline,
                 test_c_sticky_material, test_d_static_callsites,
                 test_z_isolation):
        try:
            func()
        except Exception as exc:  # noqa: BLE001
            import traceback
            check("%s 抛出异常" % func.__name__, False, repr(exc))
            traceback.print_exc()
    after = sha256_file(config_path) if os.path.exists(config_path) else ""
    check("Z2 本套件运行前后 ~/.lake_view/config.json 的 sha256 不变",
          before == after, "before=%s after=%s" % (before[:16], after[:16]))
    check("Z3 本套件运行前后 真实 gui/lake_view.py 的 sha256 不变",
          source_before == sha256_file(LAKE_VIEW_PATH),
          "before=%s after=%s" % (source_before[:16],
                                  sha256_file(LAKE_VIEW_PATH)[:16]))
    passed = sum(1 for _label, ok, _detail in _RESULTS if ok)
    total = len(_RESULTS)
    print("\n===== 云母材质链路：%d/%d PASS =====" % (passed, total))
    if TEMP_DIRS:
        print("[info] 临时目录（未删除，位于系统 temp）：%r" % (TEMP_DIRS,))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
