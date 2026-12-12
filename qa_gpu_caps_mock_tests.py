# -*- coding: utf-8 -*-
"""QA — ``utils/gpu_caps.py`` 纯内存 mock 验证（任务 D1）。

**零系统调用**：本文件不加载任何真实 DLL（``_load_library`` 被替换为假工厂），
不写注册表、不改系统设置；全部 D3D / DWM 调用都是 Python 假对象。

覆盖：
  U1  feature_level_name / d3d11_feature_level_ok 纯函数边界
  U2  硬件 DX11 11.0 + DX12 成功 + build 22621  → d3d11_ok / mica_ok 全真
  U3  硬件 DX11 11.1 + build 19045（Win10）      → d3d11_ok 真、win11 / mica 假
  U4  硬件失败但 WARP 可用（11.0）               → d3d11_ok **假**（WARP 不算可用）
  U5  DX12 失败（fl 11.0 / build 22621）         → d3d11_ok 真、dx12_ok / mica 假
  U6  dwmapi 拿不到 DwmSetWindowAttribute        → mica 假
  U7  d3d11.dll 加载不到                          → 降级快照，platform_ok 假
  U8  ``_load_library`` 抛异常                    → 不抛，降级快照，reason 含异常
  U9  缓存：同参数第二次返回同一对象；refresh=True 重新探测
  U10 detect_async：回调拿到 GpuCaps，线程可 join，回调异常不外抛
  U11 真机只读探测（不写任何东西）打印能力快照

运行：
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_gpu_caps_mock_tests.py
"""

import ctypes
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from utils import gpu_caps as g  # noqa: E402

_RESULTS = []


def check(name, cond, detail=""):
    """记录一条断言结果。"""
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


# ────────────────────────── 假 DLL / 假导出 ──────────────────────────


class FakeFunc:
    """可调用 + 允许写 ``argtypes`` / ``restype`` 的假导出函数。"""

    def __init__(self, impl):
        self._impl = impl
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self._impl(*args)


class FakeDll:
    """最小假 DLL：把若干 FakeFunc 挂成属性。"""

    def __init__(self, **exports):
        for name, impl in exports.items():
            setattr(self, name, FakeFunc(impl))


def _write_out(pointer, value):
    """把 ``value`` 写进 C 出参（``ctypes.byref`` 对象）。"""
    ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint))[0] = int(value)


def make_d3d11(hardware=(0, 0xB000), warp=(0x80070005, 0)):
    """构造假 D3D11CreateDevice：按 driver_type 返回不同的 (HRESULT, level)。

    Args:
        hardware: DRIVER_TYPE_HARDWARE(1) 的 ``(hr, feature_level)``。
        warp: DRIVER_TYPE_WARP(5) 的 ``(hr, feature_level)``。
    """

    def impl(_adapter, driver_type, _software, _flags, _levels, _nlevels,
             _sdk, _device, level_ptr, _context):
        hr, level = hardware if driver_type == g.DRIVER_TYPE_HARDWARE else warp
        if level_ptr is not None:
            _write_out(level_ptr, level)
        return hr

    return FakeDll(D3D11CreateDevice=impl)


def make_dx12(hr=0):
    """构造假 D3D12CreateDevice（只返回 HRESULT）。"""

    def impl(_adapter, _min_level, _iid, _device):
        return hr

    return FakeDll(D3D12CreateDevice=impl)


def make_dwmapi():
    """构造假 dwmapi（只需 DwmSetWindowAttribute 可调用）。"""

    def impl(_hwnd, _attr, _data, _size):
        return 0

    return FakeDll(DwmSetWindowAttribute=impl)


def run_detect(libs, build=22621, refresh=True):
    """在假 DLL 环境下跑一次 detect_gpu_caps。

    Args:
        libs: ``{"d3d11": dll 或 None, "d3d12": ..., "dwmapi": ...}``。
        build: 假 Windows build 号。
        refresh: 是否绕过缓存（默认 True）。
    """
    saved_loader = g._load_library
    saved_build = g._windows_build
    g._load_library = lambda name: libs.get(name)
    g._windows_build = lambda: int(build)
    g._CACHE = None
    try:
        return g.detect_gpu_caps(refresh=refresh)
    finally:
        g._load_library = saved_loader
        g._windows_build = saved_build


# ────────────────────────── 用例 ──────────────────────────


def test_u1_pure_functions():
    check("U1a feature_level_name(0xB100) == '11.1'",
          g.feature_level_name(0xB100) == "11.1",
          g.feature_level_name(0xB100))
    check("U1b feature_level_name(0xB000) == '11.0'",
          g.feature_level_name(0xB000) == "11.0",
          g.feature_level_name(0xB000))
    check("U1c feature_level_name(0) == '未知'",
          g.feature_level_name(0) == "未知", g.feature_level_name(0))
    check("U1d 11.0 达标 / 10.0(0xA000) 不达标",
          g.d3d11_feature_level_ok(0xB000)
          and not g.d3d11_feature_level_ok(0xA000))
    check("U1e 非法值不抛且返回 False",
          g.d3d11_feature_level_ok(None) is False)


def test_u2_win11_dx12():
    caps = run_detect({"d3d11": make_d3d11(), "d3d12": make_dx12(0),
                       "dwmapi": make_dwmapi()}, build=22621)
    check("U2a d3d11_ok True（fl 11.0）", caps.d3d11_ok, caps.reason)
    check("U2b d3d11_feature_level == 0xB000",
          caps.d3d11_feature_level == 0xB000, str(caps.d3d11_feature_level))
    check("U2c win11 True / win_build 22621",
          caps.win11 and caps.win_build == 22621)
    check("U2d dx12_ok True", caps.dx12_ok)
    check("U2e mica_ok True", caps.mica_ok, caps.reason)
    check("U2f reason 非空且提到可用", bool(caps.reason) and "可用" in caps.reason,
          caps.reason)
    check("U2g d3d11_text / win_build_text 可读",
          caps.d3d11_text == "11.0" and caps.win_build_text == "22621")


def test_u3_win10_no_mica():
    caps = run_detect({"d3d11": make_d3d11(hardware=(0, 0xB100)),
                       "d3d12": make_dx12(0), "dwmapi": make_dwmapi()},
                      build=19045)
    check("U3a d3d11_ok True（11.1）", caps.d3d11_ok)
    check("U3b win11 False", not caps.win11)
    check("U3c mica_ok False（Win10 门槛）", not caps.mica_ok, caps.reason)
    check("U3d reason 提到 Windows 11", "Windows 11" in caps.reason, caps.reason)


def test_u4_warp_only():
    caps = run_detect({"d3d11": make_d3d11(hardware=(0x887A0004, 0),
                                           warp=(0, 0xB000)),
                       "d3d12": make_dx12(0), "dwmapi": make_dwmapi()},
                      build=22621)
    check("U4a WARP 可用也不算 d3d11_ok", not caps.d3d11_ok, caps.reason)
    check("U4b reason 提到 WARP", "WARP" in caps.reason, caps.reason)
    check("U4c dx12 / mica 仍按平台判定", caps.dx12_ok and caps.mica_ok)


def test_u5_dx12_fail():
    caps = run_detect({"d3d11": make_d3d11(), "d3d12": make_dx12(0x887A0004),
                       "dwmapi": make_dwmapi()}, build=22621)
    check("U5a d3d11_ok True", caps.d3d11_ok)
    check("U5b dx12_ok False", not caps.dx12_ok)
    check("U5c mica_ok False（DX12 门槛）", not caps.mica_ok, caps.reason)
    check("U5d reason 含 HRESULT", "0x887A0004" in caps.reason, caps.reason)


def test_u6_no_dwm_api():
    caps = run_detect({"d3d11": make_d3d11(), "d3d12": make_dx12(0),
                       "dwmapi": FakeDll()}, build=22621)
    check("U6a dwmapi 缺导出 → mica_ok False", not caps.mica_ok, caps.reason)
    check("U6b reason 指向 dwmapi", "dwmapi" in caps.reason, caps.reason)


def test_u7_no_d3d11_dll():
    caps = run_detect({"d3d11": None, "d3d12": make_dx12(0),
                       "dwmapi": make_dwmapi()}, build=22621)
    check("U7a 全部不可用", not (caps.d3d11_ok or caps.dx12_ok or caps.mica_ok))
    check("U7b reason 提到 d3d11.dll", "d3d11.dll" in caps.reason, caps.reason)


def test_u8_loader_raises():
    saved = g._load_library
    saved_cache = g._CACHE

    def boom(_name):
        raise OSError("模拟 DLL 加载崩溃")

    g._load_library = boom
    g._CACHE = None
    try:
        caps = g.detect_gpu_caps(refresh=True)
        raised = False
    except Exception:
        caps = None
        raised = True
    finally:
        g._load_library = saved
        g._CACHE = saved_cache
    check("U8a 异常不外抛", not raised)
    check("U8b 返回降级快照", caps is not None and not caps.d3d11_ok)
    check("U8c reason 含异常信息",
          caps is not None and "能力探测异常" in caps.reason,
          getattr(caps, "reason", ""))


def test_u9_cache():
    libs = {"d3d11": make_d3d11(), "d3d12": make_dx12(0),
            "dwmapi": make_dwmapi()}
    first = run_detect(libs, build=22621)
    saved_loader = g._load_library
    saved_build = g._windows_build

    def explode(_name):  # 走缓存时绝不该再加载 DLL
        raise AssertionError("缓存命中却重新加载 DLL: %s" % _name)

    g._load_library = explode
    g._windows_build = lambda: 0
    try:
        second = g.detect_gpu_caps()          # 命中缓存
        third = g.detect_gpu_caps(refresh=True)  # 强制重探（会走 explode）
        third_ok = third.d3d11_ok
    except AssertionError:
        second = None
        third_ok = None
    finally:
        g._load_library = saved_loader
        g._windows_build = saved_build
    check("U9a 第二次命中缓存（同一对象）", second is first)
    check("U9b refresh=True 重新探测且不抛", third_ok is False)


def test_u10_async():
    libs = {"d3d11": make_d3d11(), "d3d12": make_dx12(0),
            "dwmapi": make_dwmapi()}
    saved_loader = g._load_library
    saved_build = g._windows_build
    saved_cache = g._CACHE
    g._load_library = lambda name: libs.get(name)
    g._windows_build = lambda: 22621
    g._CACHE = None
    got = []
    try:
        thread = g.detect_async(got.append)
        thread.join(5.0)
    finally:
        g._load_library = saved_loader
        g._windows_build = saved_build
        g._CACHE = saved_cache
    check("U10a 线程结束", not thread.is_alive())
    check("U10b 回调收到 1 个 GpuCaps",
          len(got) == 1 and isinstance(got[0], g.GpuCaps))
    check("U10c 结果是可用快照", bool(got) and got[0].d3d11_ok)

    saved_loader = g._load_library
    saved_build = g._windows_build
    saved_cache = g._CACHE
    g._load_library = lambda name: libs.get(name)
    g._windows_build = lambda: 22621
    g._CACHE = None
    raised = False

    def exploding_callback(_caps):
        raise RuntimeError("槽函数炸了")

    try:
        t2 = g.detect_async(exploding_callback)
        t2.join(5.0)
    except Exception:
        raised = True
    finally:
        g._load_library = saved_loader
        g._windows_build = saved_build
        g._CACHE = saved_cache
    check("U10d 回调异常不外抛", not raised)


def test_u11_real_probe_readonly():
    """真机只读探测：只调用 CreateDevice / 读 build，零写入。"""
    g.reset_dll_cache()
    saved = g._CACHE
    g._CACHE = None
    try:
        caps = g.detect_gpu_caps(refresh=True)
    finally:
        g._CACHE = saved
        g.reset_dll_cache()
    print("  [真机] platform_ok=%s build=%s win11=%s fl=%s(%s) "
          "d3d11_ok=%s dx12_ok=%s mica_ok=%s"
          % (caps.platform_ok, caps.win_build, caps.win11,
             caps.d3d11_feature_level, caps.d3d11_text,
             caps.d3d11_ok, caps.dx12_ok, caps.mica_ok))
    print("  [真机] reason=%s" % caps.reason)
    check("U11a 真机探测不抛且字段自洽",
          isinstance(caps.win_build, int)
          and caps.d3d11_feature_level >= 0
          and bool(caps.reason))
    check("U11b mica_ok 蕴含 win11 且 dx12_ok",
          (not caps.mica_ok) or (caps.win11 and caps.dx12_ok and caps.d3d11_ok))


def main():
    for fn in (test_u1_pure_functions, test_u2_win11_dx12,
               test_u3_win10_no_mica, test_u4_warp_only, test_u5_dx12_fail,
               test_u6_no_dwm_api, test_u7_no_d3d11_dll, test_u8_loader_raises,
               test_u9_cache, test_u10_async, test_u11_real_probe_readonly):
        try:
            fn()
        except Exception:
            print("FAIL  %s 抛出异常" % fn.__name__)
            traceback.print_exc()
            _RESULTS.append((fn.__name__, False, "异常"))
    total = len(_RESULTS)
    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print("\n===== gpu_caps mock：%d/%d PASS =====" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
