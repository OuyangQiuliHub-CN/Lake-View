# -*- coding: utf-8 -*-
"""QA — ``gui/mica_backdrop.py`` 纯内存 mock 验证（任务 D2）。

**零系统调用**：``_load_dwmapi`` 被替换为假 DLL，不加载真实 dwmapi.dll，
不碰任何窗口；build 号由假函数给定。

覆盖：
  M1  22621：apply 成功 → 属性 38=2 先于 20（dark=1），margins=-1，is_applied
  M2  22000（< 22621）：只走旧属性 1029=1，**不调** 38
  M3  22621 但 38 被拒 → 回退 1029=1 并成功
  M4  dark=True 且 20 被拒 → 回退 19（值 1）
  M5  dark=False → 属性 20 值为 0
  M6  margins 失败 → apply False，且已回滚（38=1 / 1029=0 / margins=0）
  M7  Win10（19045）：直接 False，且**一次属性都没调**
  M8  dwmapi 加载失败 → False + last_error 指向 dwmapi
  M9  hwnd=0 → False，不调属性
  M10 dll 缺导出（AttributeError）→ False，不抛
  M11 remove：38=1、1029=0、margins=0；is_applied False；重复调用幂等
  M12 未 apply 就 remove（hwnd=None）→ True 且零调用

运行：
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_mica_mock_tests.py
"""

import ctypes
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui import mica_backdrop as mb  # noqa: E402

_RESULTS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


class FakeFunc:
    """可调用且允许写 argtypes / restype 的假导出。"""

    def __init__(self, impl):
        self._impl = impl
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self._impl(*args)


class FakeDll:
    def __init__(self, **exports):
        for name, impl in exports.items():
            setattr(self, name, FakeFunc(impl))


class Recorder:
    """记录 DWM 调用，并可按属性号 / 扩展帧注入失败。"""

    def __init__(self, fail_attrs=(), fail_extend=False):
        self.calls = []            # [("attr", attr, value) / ("extend", margin)]
        self.pointer_args = []     # 每次属性写入的第 3 参是否为 CArgObject（指针）
        self.fail_attrs = set(int(a) for a in fail_attrs)
        self.fail_extend = bool(fail_extend)

    # ── 假导出实现 ──
    def _set_attr(self, _hwnd, attr, data, _size):
        attr_no = int(getattr(attr, "value", attr))
        # 生产代码按 argtypes 的 c_void_p 形参传**指针**（byref → CArgObject），
        # 这里先解引用再取值；若有人把传参改回「值」，getattr 会退化到自身，
        # 由 qa_mica_ctypes_argtype_tests.py 的负向对照用例负责抓出来。
        target = getattr(data, "_obj", data)
        # 注：``ctypes.CArgObject`` 不挂在 ``ctypes`` 命名空间上（3.13 实测），只能按类型名判断
        self.pointer_args.append(type(data).__name__ == "CArgObject")
        value = int(getattr(target, "value", 0)) if target is not None else 0
        self.calls.append(("attr", attr_no, value))
        return 0x80070057 if attr_no in self.fail_attrs else 0

    def _extend(self, _hwnd, margins):
        target = getattr(margins, "_obj", margins)
        self.calls.append(("extend", int(target.cxLeftWidth)))
        return 0x80070057 if self.fail_extend else 0

    def dll(self):
        return FakeDll(DwmSetWindowAttribute=self._set_attr,
                       DwmExtendFrameIntoClientArea=self._extend)

    # ── 查询辅助 ──
    def attrs(self):
        return [(c[1], c[2]) for c in self.calls if c[0] == "attr"]

    def attr_values(self, attr):
        return [v for a, v in self.attrs() if a == attr]

    def attr_index(self, attr):
        for i, (kind, a, _v) in enumerate(self.calls):
            if kind == "attr" and a == attr:
                return i
        return -1

    def extends(self):
        return [c[1] for c in self.calls if c[0] == "extend"]


def use_dwm(dll, build=22621):
    """把假 DLL / 假 build 装进模块（返回还原函数）。"""
    saved_loader = mb._load_dwmapi
    saved_build = mb._windows_build
    mb._load_dwmapi = lambda: dll
    mb._windows_build = lambda: int(build)
    mb.reset_dll_cache()

    def restore():
        mb._load_dwmapi = saved_loader
        mb._windows_build = saved_build
        mb.reset_dll_cache()

    return restore


def test_m1_apply_22621():
    rec = Recorder()
    restore = use_dwm(rec.dll(), build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(1234, dark=True)
    finally:
        restore()
    check("M1a apply 返回 True", ok, inst.last_error)
    check("M1b is_applied / hwnd 正确",
          inst.is_applied and inst.hwnd == 1234)
    check("M1c 属性 38 值为 2（Mica）", rec.attr_values(38) == [2],
          str(rec.attrs()))
    check("M1d 深色属性 20 值为 1", rec.attr_values(20) == [1], str(rec.attrs()))
    check("M1e 38 在 20 之前写入",
          0 <= rec.attr_index(38) < rec.attr_index(20), str(rec.calls))
    check("M1f 未写旧属性 1029", rec.attr_values(1029) == [], str(rec.attrs()))
    check("M1g 扩展帧 margins == -1", rec.extends() == [-1], str(rec.extends()))


def test_m2_build_22000():
    rec = Recorder()
    restore = use_dwm(rec.dll(), build=22000)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(2222, dark=False)
    finally:
        restore()
    check("M2a apply 成功（旧属性 1029）", ok, inst.last_error)
    check("M2b 从未调用属性 38", rec.attr_values(38) == [], str(rec.attrs()))
    check("M2c 属性 1029 值为 1", rec.attr_values(1029) == [1], str(rec.attrs()))
    check("M2d dark=False → 属性 20 值为 0", rec.attr_values(20) == [0],
          str(rec.attrs()))


def test_m3_38_rejected():
    rec = Recorder(fail_attrs=(38,))
    restore = use_dwm(rec.dll(), build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(3333, dark=True)
    finally:
        restore()
    check("M3a 38 被拒后仍成功（回退 1029）", ok, inst.last_error)
    check("M3b 先试 38 再试 1029",
          rec.attr_index(38) < rec.attr_index(1029) >= 0, str(rec.calls))
    check("M3c 1029 值为 1", rec.attr_values(1029) == [1], str(rec.attrs()))


def test_m4_dark_fallback():
    rec = Recorder(fail_attrs=(20,))
    restore = use_dwm(rec.dll(), build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(4444, dark=True)
    finally:
        restore()
    check("M4a 属性 20 失败回退 19 后成功", ok, inst.last_error)
    check("M4b 属性 19 值为 1", rec.attr_values(19) == [1], str(rec.attrs()))
    check("M4c 20 与 19 都试过",
          rec.attr_values(20) == [1] and rec.attr_index(19) > rec.attr_index(20),
          str(rec.calls))


def test_m5_light():
    rec = Recorder()
    restore = use_dwm(rec.dll(), build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(5555, dark=False)
    finally:
        restore()
    check("M5a 浅色 apply 成功", ok, inst.last_error)
    check("M5b 属性 20 值为 0（浅色）", rec.attr_values(20) == [0],
          str(rec.attrs()))


def test_m6_extend_fails():
    rec = Recorder(fail_extend=True)
    restore = use_dwm(rec.dll(), build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(6666, dark=True)
    finally:
        restore()
    check("M6a margins 失败 → apply False", not ok)
    check("M6b 未标记已应用", not inst.is_applied and inst.hwnd == 0)
    check("M6c 已回滚：38 先 2 后 1",
          rec.attr_values(38) == [2, 1], str(rec.attrs()))
    check("M6d 已回滚：1029 收尾为 0", rec.attr_values(1029) == [0],
          str(rec.attrs()))
    check("M6e 已回滚：margins 先 -1 后 0", rec.extends() == [-1, 0],
          str(rec.extends()))


def test_m7_win10():
    rec = Recorder()
    restore = use_dwm(rec.dll(), build=19045)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(7777, dark=True)
    finally:
        restore()
    check("M7a Win10 直接 False", not ok)
    check("M7b 一次属性调用都没有", rec.calls == [], str(rec.calls))
    check("M7c last_error 提到 Windows 11", "Windows 11" in inst.last_error,
          inst.last_error)


def test_m8_no_dll():
    restore = use_dwm(None, build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(8888, dark=True)
    finally:
        restore()
    check("M8a 无 dwmapi → False", not ok)
    check("M8b last_error 提到 dwmapi", "dwmapi" in inst.last_error,
          inst.last_error)


def test_m9_bad_hwnd():
    rec = Recorder()
    restore = use_dwm(rec.dll(), build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(0, dark=True)
    finally:
        restore()
    check("M9a hwnd=0 → False", not ok)
    check("M9b 未调用属性", rec.calls == [], str(rec.calls))


def test_m10_missing_export():
    # 只缺 DwmSetWindowAttribute（扩展帧导出仍在，避免回滚把它覆盖成别的原因）
    rec = Recorder()
    restore = use_dwm(FakeDll(DwmExtendFrameIntoClientArea=rec._extend),
                      build=22621)
    try:
        inst = mb.MicaBackdrop()
        raised = False
        try:
            ok = inst.apply(9999, dark=True)
        except Exception:
            ok = False
            raised = True
    finally:
        restore()
    check("M10a 缺导出 → False 且不抛", (not ok) and (not raised))
    check("M10b last_error 提到 DwmSetWindowAttribute",
          "DwmSetWindowAttribute" in inst.last_error, inst.last_error)


def test_m11_remove():
    rec = Recorder()
    restore = use_dwm(rec.dll(), build=22621)
    try:
        inst = mb.MicaBackdrop()
        inst.apply(1111, dark=True)
        rec.calls = []                      # 只看 remove 的调用
        ok1 = inst.remove()
        check("M11a remove 返回 True", ok1)
        check("M11b 状态清零", not inst.is_applied and inst.hwnd == 0)
        check("M11c 属性 38 = 1（None）", rec.attr_values(38) == [1],
              str(rec.attrs()))
        check("M11d 属性 1029 = 0", rec.attr_values(1029) == [0],
              str(rec.attrs()))
        check("M11e margins = 0", rec.extends() == [0], str(rec.extends()))
        before = len(rec.calls)
        ok2 = inst.remove()                 # 幂等：句柄已清，仍返回 True
        check("M11f 重复 remove 幂等", ok2 and len(rec.calls) == before,
              "新增调用 %d" % (len(rec.calls) - before))
    finally:
        restore()


def test_m12_remove_without_apply():
    rec = Recorder()
    restore = use_dwm(rec.dll(), build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.remove()
    finally:
        restore()
    check("M12a 未 apply 就 remove → True", ok)
    check("M12b 零调用（无句柄）", rec.calls == [], str(rec.calls))


def main():
    for fn in (test_m1_apply_22621, test_m2_build_22000, test_m3_38_rejected,
               test_m4_dark_fallback, test_m5_light, test_m6_extend_fails,
               test_m7_win10, test_m8_no_dll, test_m9_bad_hwnd,
               test_m10_missing_export, test_m11_remove,
               test_m12_remove_without_apply):
        try:
            fn()
        except Exception:
            print("FAIL  %s 抛出异常" % fn.__name__)
            traceback.print_exc()
            _RESULTS.append((fn.__name__, False, "异常"))
    total = len(_RESULTS)
    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print("\n===== mica mock：%d/%d PASS =====" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
