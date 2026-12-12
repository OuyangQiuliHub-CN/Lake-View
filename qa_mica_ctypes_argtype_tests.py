# -*- coding: utf-8 -*-
"""QA — 云母 P0 回归：``DwmSetWindowAttribute`` 的 ctypes 传参必须是**指针**。

背景（2026-12 真机活体探针复现）
--------------------------------
``gui/mica_backdrop.py`` 历史写法::

    data = ctypes.byref(value) if hasattr(value, "_obj") else value

``ctypes.c_int(2)`` 是 ``_SimpleCData``，**没有** ``_obj``（``_obj`` 只出现在
``byref()`` 返回的 CArgObject 与结构体字段上），因此 ``hasattr`` 恒为 False，
于是把 ``c_int`` **对象本身**当实参传给已声明 ``argtypes = [c_void_p, c_uint,
c_void_p, c_uint]`` 的导出，ctypes 抛::

    ArgumentError: argument 3: TypeError: 'c_long' object cannot be
    interpreted as ctypes.c_void_p

结果：属性 38 / 1029 一次都没写进 DWM，``apply()`` 恒返回 False，界面按设计
静默保持不透明 —— 这就是「云母效果从未生效」的真因。

旧 mock 套件（``qa_mica_mock_tests.py`` 41/41）之所以没抓到：它的假导出是
**纯 Python 函数**（``FakeFunc``），没有原型，``argtypes`` 赋值只是记录，任何
实参都能被接受，因此「传值 vs 传指针」这个差异被完全吞掉。

本套件的假导出改用 ``ctypes.WINFUNCTYPE`` **生成**，ctypes 会按原型逐个校验
实参：一旦有人把传参改回「值」，调用端立刻抛 ``ArgumentError``。

覆盖
----
  K0  负向对照：新建原型直接传 ``c_int`` 值 → 抛 ``ArgumentError``（argument 3）
  K1  ``_set_attr(hwnd, 38, c_int(2), 4)`` → True，假 DLL 解引用读到 2
  K2  传裸 ``int`` 也有兜底（自动包成 ``c_int`` 再取地址）
  K3  build 22621 的 ``apply()`` → True，属性序列恰为 ``[38, 20]``，不再退 1029
  K4  build 22000 的 ``apply()`` → True，序列 ``[1029, 20]``，38 不出现
  K5  ``remove()`` → 38 写 1（NONE）、1029 写 0、扩展帧 0
  K6  回归反例：把 ``_as_pointer_arg`` 换成恒等函数（= 旧写法）→ ``apply()``
      False、``last_error`` 含 ``ArgumentError``、假 DLL **零次**被调用
  K7  原型只设置一次（重复设 argtypes 既不必要又会吞掉替身报错）
  K8  非零 HRESULT 时 ``last_error`` 带 32 位无符号十六进制（可定位到属性号）

安全约定：**零系统调用** —— ``_load_dwmapi`` 与 ``_windows_build`` 全部替换为
假实现，不加载真实 ``dwmapi.dll``、不碰任何窗口、不写注册表。

运行：
    QT_QPA_PLATFORM=offscreen \\
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \\
        qa_mica_ctypes_argtype_tests.py
"""

import ctypes
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui import mica_backdrop as mb  # noqa: E402

_RESULTS = []

_WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

# 与 dwmapi 的真实原型一致：HWND / DWORD attr / LPCVOID pvAttribute / DWORD cbAttribute
_PROTO_SET_ATTR = _WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
    ctypes.c_uint)
_PROTO_EXTEND = _WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(mb._MARGINS))


def check(name, cond, detail=""):
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


def _read_int(addr):
    """把 ctypes 回调收到的裸地址解引用成 int；非法地址返回 None。"""
    try:
        ptr = ctypes.cast(ctypes.c_void_p(addr), ctypes.POINTER(ctypes.c_int))
        return int(ptr.contents.value)
    except Exception:  # noqa: BLE001 - 假地址 / 空指针
        return None


class StrictDwm:
    """**带真实原型校验**的假 dwmapi（这是抓到 P0 的关键）。"""

    def __init__(self, fail_attrs=(), fail_extend=False):
        self.calls = []            # [(attr, size, value)] / [("extend", margin)]
        self.fail_attrs = set(int(a) for a in fail_attrs)
        self.fail_extend = bool(fail_extend)
        # 用 CFUNCTYPE 生成：ctypes 会按原型检查每个实参
        self.DwmSetWindowAttribute = _PROTO_SET_ATTR(self._set)
        self.DwmExtendFrameIntoClientArea = _PROTO_EXTEND(self._extend)

    # ── 回调实现 ──
    def _set(self, _hwnd, attr, data_ptr, size):
        value = _read_int(data_ptr)
        self.calls.append((int(attr), int(size), value))
        return 0x80070057 if int(attr) in self.fail_attrs else 0

    def _extend(self, _hwnd, margins_ptr):
        margins = margins_ptr.contents
        self.calls.append(("extend", int(margins.cxLeftWidth)))
        return 0x80070057 if self.fail_extend else 0

    # ── 查询辅助 ──
    def attr_pairs(self):
        return [(c[0], c[2]) for c in self.calls if c[0] != "extend"]

    def attrs(self):
        return [c[0] for c in self.calls if c[0] != "extend"]

    def attr_values(self, attr):
        return [c[2] for c in self.calls if c[0] == attr]

    def attr_sizes(self, attr):
        return [c[1] for c in self.calls if c[0] == attr]

    def extends(self):
        return [c[1] for c in self.calls if c[0] == "extend"]


class FakeFunc:
    """纯 Python 假导出（可写 argtypes / restype），用于「原型只设一次」计数。"""

    def __init__(self, impl):
        self._impl = impl
        self._argtypes = None
        self.restype = None
        self.argtypes_sets = 0

    @property
    def argtypes(self):
        return self._argtypes

    @argtypes.setter
    def argtypes(self, value):
        self._argtypes = value
        self.argtypes_sets += 1

    def __call__(self, *args):
        return self._impl(*args)


class FakeDll:
    def __init__(self, **exports):
        for name, impl in exports.items():
            setattr(self, name, FakeFunc(impl))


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


# ══════════════════════ K0 负向对照 ══════════════════════

def test_k0_value_argument_rejected_by_prototype():
    """把 **值** 传给 ``c_void_p`` 形参 → ctypes 自己抛 ArgumentError。

    这是「本套件能抓到 P0」的证明：如果生产代码回退成传值，同一条路径必然失败。
    """
    proto = _WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint,
                         ctypes.c_void_p, ctypes.c_uint)
    seen = []

    def _impl(_h, attr, ptr, _s):
        # 必须在回调里就地解引用：byref 的临时 c_int 在调用返回后即被回收
        seen.append((int(attr), _read_int(ptr)))
        return 0

    fake = proto(_impl)

    raised = None
    try:
        fake(ctypes.c_void_p(1), ctypes.c_uint(38), ctypes.c_int(2),
             ctypes.c_uint(4))
    except Exception as exc:  # noqa: BLE001
        raised = exc
    check("K0a 传值被原型拒绝", isinstance(raised, ctypes.ArgumentError),
          repr(raised))
    check("K0b 错误信息指向第 3 个实参",
          raised is not None and "argument 3" in str(raised), str(raised))
    check("K0c 拒绝时回调一次都没被调用", seen == [], str(seen))

    # 同一原型，改用 byref（= 生产代码现在的做法）→ 正常通过
    ok = None
    try:
        ok = fake(ctypes.c_void_p(1), ctypes.c_uint(38),
                  ctypes.byref(ctypes.c_int(2)), ctypes.c_uint(4))
    except Exception as exc:  # noqa: BLE001
        ok = repr(exc)
    check("K0d 传指针通过原型并读到值 2",
          ok == 0 and seen and seen[-1] == (38, 2), "%r / %r" % (ok, seen))


# ══════════════════════ K1 / K2 单属性写入 ══════════════════════

def test_k1_set_attr_passes_pointer():
    dll = StrictDwm()
    restore = use_dwm(dll, build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst._set_attr(4321, mb.DWMWA_SYSTEMBACKDROP_TYPE,
                            ctypes.c_int(mb.DWMSBT_MAINWINDOW),
                            ctypes.sizeof(ctypes.c_int))
    finally:
        restore()
    check("K1a _set_attr 返回 True", ok, inst.last_error)
    check("K1b 假 DLL 解引用读到 2（Mica）",
          dll.attr_values(mb.DWMWA_SYSTEMBACKDROP_TYPE) == [2],
          str(dll.calls))
    check("K1c 属性号 / 字节数正确",
          dll.attrs() == [mb.DWMWA_SYSTEMBACKDROP_TYPE]
          and dll.attr_sizes(mb.DWMWA_SYSTEMBACKDROP_TYPE) == [4],
          str(dll.calls))


def test_k2_int_fallback():
    dll = StrictDwm()
    restore = use_dwm(dll, build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst._set_attr(4321, mb.DWMWA_USE_IMMERSIVE_DARK_MODE, 1,
                            ctypes.sizeof(ctypes.c_int))
    finally:
        restore()
    check("K2a 传裸 int 也能成功（自动包成 c_int 再取地址）", ok,
          inst.last_error)
    check("K2b 值 1 被正确读出",
          dll.attr_values(mb.DWMWA_USE_IMMERSIVE_DARK_MODE) == [1],
          str(dll.calls))


# ══════════════════════ K3 / K4 apply ══════════════════════

def test_k3_apply_22621():
    dll = StrictDwm()
    restore = use_dwm(dll, build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(5678, dark=True)
    finally:
        restore()
    check("K3a apply() 返回 True（P0 修复后必须为 True）", ok, inst.last_error)
    check("K3b 属性序列恰为 [38, 20]（38 成功就不试 1029）",
          dll.attrs() == [mb.DWMWA_SYSTEMBACKDROP_TYPE,
                          mb.DWMWA_USE_IMMERSIVE_DARK_MODE],
          str(dll.attr_pairs()))
    check("K3c 38=2 / 20=1",
          dll.attr_values(mb.DWMWA_SYSTEMBACKDROP_TYPE) == [2]
          and dll.attr_values(mb.DWMWA_USE_IMMERSIVE_DARK_MODE) == [1],
          str(dll.attr_pairs()))
    check("K3d 未写旧属性 1029", dll.attr_values(mb.DWMWA_MICA_EFFECT) == [],
          str(dll.attr_pairs()))
    check("K3e 扩展帧 margins == -1", dll.extends() == [-1], str(dll.extends()))
    check("K3f is_applied / hwnd", inst.is_applied and inst.hwnd == 5678,
          "%r / %r" % (inst.is_applied, inst.hwnd))


def test_k4_apply_22000():
    dll = StrictDwm()
    restore = use_dwm(dll, build=22000)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(99, dark=False)
    finally:
        restore()
    check("K4a build 22000 apply() 返回 True", ok, inst.last_error)
    check("K4b 属性序列 [1029, 20] 且 38 不出现",
          dll.attrs() == [mb.DWMWA_MICA_EFFECT,
                          mb.DWMWA_USE_IMMERSIVE_DARK_MODE],
          str(dll.attr_pairs()))
    check("K4c 1029=1 / 20=0（浅色）",
          dll.attr_values(mb.DWMWA_MICA_EFFECT) == [1]
          and dll.attr_values(mb.DWMWA_USE_IMMERSIVE_DARK_MODE) == [0],
          str(dll.attr_pairs()))


# ══════════════════════ K5 remove ══════════════════════

def test_k5_remove_sequence():
    dll = StrictDwm()
    restore = use_dwm(dll, build=22621)
    try:
        inst = mb.MicaBackdrop()
        inst.apply(777, dark=True)
        marked = len(dll.calls)
        ok = inst.remove()
        tail = dll.calls[marked:]
    finally:
        restore()
    check("K5a remove() 返回 True", ok and inst.is_applied is False)
    check("K5b 恢复写入 38=1（DWMSBT_NONE）", (mb.DWMWA_SYSTEMBACKDROP_TYPE, 1)
          in [(c[0], c[2]) for c in tail if c[0] != "extend"], str(tail))
    check("K5c 恢复写入 1029=0", (mb.DWMWA_MICA_EFFECT, 0)
          in [(c[0], c[2]) for c in tail if c[0] != "extend"], str(tail))
    check("K5d 扩展帧收回为 0", [c[1] for c in tail if c[0] == "extend"] == [0],
          str(tail))


# ══════════════════════ K6 旧写法回归反例 ══════════════════════

def test_k6_old_behaviour_would_fail():
    """把 ``_as_pointer_arg`` 换成恒等函数（等价于 P0 前的写法）→ apply 必须失败。

    这条用例保证：任何人把传参改回「传值」，本套件一定变红。
    """
    dll = StrictDwm()
    restore = use_dwm(dll, build=22621)
    saved = mb._as_pointer_arg
    mb._as_pointer_arg = lambda value: value          # ← 复刻旧 bug
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(888, dark=True)
    finally:
        mb._as_pointer_arg = saved
        restore()
    check("K6a 旧写法下 apply() 返回 False", ok is False, inst.last_error)
    check("K6b last_error 含 ArgumentError（而不是静默通过）",
          "ArgumentError" in inst.last_error
          and "argument 3" in inst.last_error, inst.last_error)
    check("K6c 假 DLL 一次属性都没收到（属性根本没进 DWM）",
          dll.attr_pairs() == [], str(dll.calls))


# ══════════════════════ K7 原型只设一次 ══════════════════════

def test_k7_prototype_set_once():
    sets = {"attr": 0, "extend": 0}

    def _set(_h, attr, data, _s):
        target = getattr(data, "_obj", data)
        return 0

    def _extend(_h, margins):
        return 0

    dll = FakeDll(DwmSetWindowAttribute=_set,
                  DwmExtendFrameIntoClientArea=_extend)
    restore = use_dwm(dll, build=22621)
    try:
        inst = mb.MicaBackdrop()
        for _ in range(3):
            inst.apply(101, dark=True)
        first = (dll.DwmSetWindowAttribute.argtypes_sets,
                 dll.DwmExtendFrameIntoClientArea.argtypes_sets)
        mb.reset_dll_cache()          # 换替身 / 重载 DLL 后应允许再设一次
        inst.apply(101, dark=True)
        second = dll.DwmSetWindowAttribute.argtypes_sets
    finally:
        restore()
    check("K7a 三次 apply 只设一次原型",
          first == (1, 1), "%r（期望 (1, 1)）" % (first,))
    check("K7b reset_dll_cache 后才允许重设",
          second == 2, "%r（期望 2）" % (second,))


# ══════════════════════ K8 失败信息可定位 ══════════════════════

def test_k8_nonzero_hresult_is_readable():
    dll = StrictDwm(fail_attrs=(mb.DWMWA_SYSTEMBACKDROP_TYPE,
                                mb.DWMWA_MICA_EFFECT))
    restore = use_dwm(dll, build=22621)
    try:
        inst = mb.MicaBackdrop()
        ok = inst.apply(555, dark=True)
    finally:
        restore()
    check("K8a 两个背景属性都被拒 → apply False", ok is False, inst.last_error)
    check("K8b last_error 带 32 位无符号十六进制 HRESULT",
          "0x80070057" in inst.last_error, inst.last_error)
    check("K8c 回滚已执行（38/1029 被写回）",
          len(dll.attr_values(mb.DWMWA_SYSTEMBACKDROP_TYPE)) >= 2
          and len(dll.attr_values(mb.DWMWA_MICA_EFFECT)) >= 2,
          str(dll.attr_pairs()))


def main():
    print("=" * 72)
    print("云母 P0 回归（ctypes 传参必须是指针）")
    print("=" * 72)
    for fn in (test_k0_value_argument_rejected_by_prototype,
               test_k1_set_attr_passes_pointer,
               test_k2_int_fallback,
               test_k3_apply_22621,
               test_k4_apply_22000,
               test_k5_remove_sequence,
               test_k6_old_behaviour_would_fail,
               test_k7_prototype_set_once,
               test_k8_nonzero_hresult_is_readable):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            check("%s 抛出异常" % fn.__name__, False, repr(exc))
    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    total = len(_RESULTS)
    print("\n===== 云母 P0：%d/%d PASS =====" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
