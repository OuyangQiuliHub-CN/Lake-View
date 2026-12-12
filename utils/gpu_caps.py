# -*- coding: utf-8 -*-
"""GPU / DirectX 能力探测（**纯 ctypes，禁止 import Qt**）。

为什么需要真实探测
------------------
用户明确要求「GPU 加速要检查 DX 版本」：只看 Windows 版本号不足以判断显卡能力
（老机器可以装 Win11、虚拟机可能只有 WARP 软件光栅），因此这里**真的**创建一次
D3D11 设备并尝试一次 D3D12 设备创建，再按结果给出可用性结论。

判定口径
--------
* ``d3d11_ok``：``D3D11CreateDevice`` 用硬件驱动成功，且取到的 feature level
  ``>= 11_0 (0xB000)``（11.0 / 11.1 都算 11.x）。**WARP（软件光栅）不算 GPU
  加速可用**，只在硬件失败时再试一次以填 ``reason``。
* ``dx12_ok``：``D3D12CreateDevice(NULL, 11_0, IID_ID3D12Device)`` 返回 S_OK。
  能创建 DX12 设备即代表驱动/系统具备 DX12 能力。
* ``mica_ok``：``platform_ok and win11 and dx12_ok``，且 ``dwmapi.dll`` 里能找到
  ``DwmSetWindowAttribute``（云母必须通过它设置）。

安全约束
--------
* 本模块**只创建/释放 COM 对象**，不写注册表、不改系统设置，可安全地在生产机
  上只读执行；任何异常都被吞掉并返回「全部不可用」的降级值，绝不抛给调用方。
* 结果带缓存（``detect_gpu_caps(refresh=True)`` 可强制重测）。
"""

from __future__ import annotations

import ctypes
import sys
import threading
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Tuple

# ── D3D 常量（来自 d3dcommon.h / d3d11.h / d3d12.h）────────────────────────
D3D_FEATURE_LEVEL_9_1 = 0x9100
D3D_FEATURE_LEVEL_9_2 = 0x9200
D3D_FEATURE_LEVEL_9_3 = 0x9300
D3D_FEATURE_LEVEL_10_0 = 0xA000
D3D_FEATURE_LEVEL_10_1 = 0xA100
D3D_FEATURE_LEVEL_11_0 = 0xB000
D3D_FEATURE_LEVEL_11_1 = 0xB100
D3D_FEATURE_LEVEL_12_0 = 0xC000
D3D_FEATURE_LEVEL_12_1 = 0xC100

D3D11_SDK_VERSION = 7
DRIVER_TYPE_HARDWARE = 1
DRIVER_TYPE_WARP = 5

# Windows 11 起始 build 号：22000（21H2）
WIN11_MIN_BUILD = 22000
# DWMWA_SYSTEMBACKDROP_TYPE 从 22621（22H2）起可用；更早的 Win11 只能走 1029
MICA_BACKDROP_MIN_BUILD = 22621

_FEATURE_LEVEL_NAMES: Tuple[Tuple[int, str], ...] = (
    (D3D_FEATURE_LEVEL_12_1, "12.1"),
    (D3D_FEATURE_LEVEL_12_0, "12.0"),
    (D3D_FEATURE_LEVEL_11_1, "11.1"),
    (D3D_FEATURE_LEVEL_11_0, "11.0"),
    (D3D_FEATURE_LEVEL_10_1, "10.1"),
    (D3D_FEATURE_LEVEL_10_0, "10.0"),
    (D3D_FEATURE_LEVEL_9_3, "9.3"),
    (D3D_FEATURE_LEVEL_9_2, "9.2"),
    (D3D_FEATURE_LEVEL_9_1, "9.1"),
)


def feature_level_name(level: int) -> str:
    """把 feature level 数值转成人类可读文本（未知值返回十六进制）。"""
    try:
        value = int(level or 0)
    except (TypeError, ValueError):
        return "未知"
    if value <= 0:
        return "未知"
    for code, name in _FEATURE_LEVEL_NAMES:
        if value >= code:
            return name
    return "0x%X" % value


def d3d11_feature_level_ok(level: int) -> bool:
    """feature level 是否达到 11.0（含）以上（即 11.x / 12.x 均可）。"""
    try:
        return int(level) >= D3D_FEATURE_LEVEL_11_0
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class GpuCaps:
    """一次探测的只读结果快照。

    Attributes:
        platform_ok: 是否 Windows 且成功加载到 d3d11.dll。
        win_build: Windows build 号（非 Windows / 取不到为 0）。
        win11: build 是否 >= 22000。
        d3d11_feature_level: 硬件驱动创建 D3D11 设备取得的 feature level 数值。
        d3d11_ok: 硬件 D3D11 是否可用（feature level >= 11.0）。
        dx12_ok: D3D12CreateDevice 是否成功。
        mica_ok: 云母是否可启用（Win11 + DX12 + dwmapi 可用）。
        adapter_name: 探测到的显卡名（取不到为 ``"未知显卡"``）。
        reason: 不可用原因 / 探测说明（始终非空，便于日志与界面提示）。
    """

    platform_ok: bool
    win_build: int
    win11: bool
    d3d11_feature_level: int
    d3d11_ok: bool
    dx12_ok: bool
    mica_ok: bool
    adapter_name: str
    reason: str

    @property
    def d3d11_text(self) -> str:
        """feature level 文本，如 ``"11.1"`` / ``"未知"``。"""
        return feature_level_name(self.d3d11_feature_level)

    @property
    def win_build_text(self) -> str:
        """build 号文本（取不到时为 ``"未知"``）。"""
        return str(self.win_build) if self.win_build else "未知"


def _degraded_caps(reason: str, platform_ok: bool = False,
                   win_build: int = 0) -> GpuCaps:
    """构造「全部不可用」的降级快照。"""
    return GpuCaps(
        platform_ok=bool(platform_ok),
        win_build=int(win_build or 0),
        win11=bool(win_build) and int(win_build) >= WIN11_MIN_BUILD,
        d3d11_feature_level=0,
        d3d11_ok=False,
        dx12_ok=False,
        mica_ok=False,
        adapter_name="未知显卡",
        reason=reason,
    )


# ── DLL / COM 基础设施（测试可替换 _load_library 做纯内存 mock）───────────
_DLL_CACHE: Dict[str, object] = {}


def _load_library(name: str):
    """加载一个系统 DLL；失败返回 None（绝不抛异常）。

    测试注入点：把 :func:`_load_library` 换成返回假对象的函数，即可在纯内存中
    覆盖「DX11 可用 / 只剩 WARP / DX12 失败」等全部情形。
    """
    cached = _DLL_CACHE.get(name)
    if cached is not None:
        return cached
    lib = None
    windll = getattr(ctypes, "windll", None)
    if windll is not None:
        try:
            lib = getattr(windll, name)
        except Exception:
            lib = None
    if lib is None:
        loader = getattr(ctypes, "WinDLL", None)
        if loader is not None:
            try:
                lib = loader(name)
            except Exception:
                lib = None
    if lib is not None:
        _DLL_CACHE[name] = lib
    return lib


def reset_dll_cache() -> None:
    """清空 DLL 句柄缓存（仅供测试在替换 :func:`_load_library` 后使用）。"""
    _DLL_CACHE.clear()


class _GUID(ctypes.Structure):
    """Windows GUID 布局（D3D12CreateDevice 需要显式 IID）。"""

    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


IID_ID3D12Device = _GUID(
    0x189819F1, 0x1DB6, 0x4B57,
    (ctypes.c_ubyte * 8)(0xBE, 0x54, 0x18, 0x21, 0x33, 0x9B, 0x85, 0xF7))


def _com_release(ptr) -> None:
    """调用 COM 接口的 ``Release()``（vtable 第 3 个槽）；失败静默忽略。"""
    if not ptr:
        return
    try:
        vtable = ctypes.cast(
            ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[0]
        release = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
        release(ptr)
    except Exception:
        pass


def _probe_d3d11(dll) -> Tuple[int, bool, str]:
    """创建一次 D3D11 硬件设备，返回 ``(feature_level, 是否硬件成功, 说明)``。

    硬件驱动失败时再用 WARP 试一次，仅用于把原因写清楚；**WARP 永远不算可用**。
    """
    if dll is None:
        return (0, False, "无法加载 d3d11.dll")
    try:
        create = dll.D3D11CreateDevice
    except Exception:
        return (0, False, "d3d11.dll 缺少 D3D11CreateDevice 导出")
    try:
        create.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_uint), ctypes.c_uint, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        create.restype = ctypes.c_long
    except Exception:
        # 假对象（测试替身）可能不允许设置属性：忽略，按默认调用
        pass

    levels = (ctypes.c_uint * 2)(D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0)

    def _attempt(driver_type: int):
        device = ctypes.c_void_p()
        context = ctypes.c_void_p()
        level = ctypes.c_uint(0)
        hr = create(None, driver_type, None, 0, levels, 2,
                    D3D11_SDK_VERSION, ctypes.byref(device),
                    ctypes.byref(level), ctypes.byref(context))
        return int(hr), int(level.value), device, context

    hr, level, device, context = _attempt(DRIVER_TYPE_HARDWARE)
    warp_device = ctypes.c_void_p()
    warp_context = ctypes.c_void_p()
    try:
        if hr == 0 and level:
            return (level, True, "DirectX 硬件设备创建成功")
        warp_hr, warp_level, warp_device, warp_context = _attempt(DRIVER_TYPE_WARP)
        try:
            if warp_hr == 0 and warp_level:
                return (warp_level, False,
                        "仅 WARP 软件光栅可用（无硬件 DirectX 11 设备）")
        finally:
            _com_release(warp_device.value if warp_device else None)
            _com_release(warp_context.value if warp_context else None)
        return (0, False, "DirectX 11 设备创建失败（HRESULT=0x%08X）"
                % (hr & 0xFFFFFFFF))
    finally:
        _com_release(device.value if device else None)
        _com_release(context.value if context else None)


def _probe_dx12() -> Tuple[bool, str]:
    """尝试创建一次 DX12 设备，返回 ``(是否成功, 说明)``。"""
    dll = _load_library("d3d12")
    if dll is None:
        return (False, "无法加载 d3d12.dll")
    try:
        create = dll.D3D12CreateDevice
    except Exception:
        return (False, "d3d12.dll 缺少 D3D12CreateDevice 导出")
    try:
        create.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                           ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        create.restype = ctypes.c_long
    except Exception:
        pass
    device = ctypes.c_void_p()
    try:
        hr = create(None, D3D_FEATURE_LEVEL_11_0,
                    ctypes.byref(IID_ID3D12Device), ctypes.byref(device))
        if int(hr) == 0:
            return (True, "DirectX 12 设备创建成功")
        return (False, "DirectX 12 设备创建失败（HRESULT=0x%08X）"
                % (int(hr) & 0xFFFFFFFF))
    finally:
        _com_release(device.value if device else None)


def _dwm_api_available() -> bool:
    """dwmapi.dll 是否具备 ``DwmSetWindowAttribute``（云母的唯一设置通道）。"""
    dll = _load_library("dwmapi")
    if dll is None:
        return False
    try:
        return callable(getattr(dll, "DwmSetWindowAttribute"))
    except Exception:
        return False


def _windows_build() -> int:
    """当前 Windows build 号；非 Windows / 取不到返回 0。"""
    if sys.platform != "win32":
        return 0
    try:
        return int(sys.getwindowsversion().build)
    except Exception:
        return 0


def _adapter_name(dll) -> str:
    """显卡名称（本模块**不枚举** DXGI 适配器，固定返回 ``"未知显卡"``）。

    为什么不做：``CreateDXGIFactory1`` + ``IDXGIAdapter::GetDesc`` 需要手工走 COM
    虚表调用，在多显卡 / 远程桌面 / 驱动异常的环境里存在极小概率的进程级崩溃风险，
    而该字段只用于界面展示。为用户稳定性考虑，这里**不**做适配器枚举；需要真实
    名称时应改用受支持的公开 API 单独实现。
    """
    return "未知显卡"


_CACHE: Optional[GpuCaps] = None
_CACHE_LOCK = threading.Lock()


def detect_gpu_caps(refresh: bool = False) -> GpuCaps:
    """探测当前机器的 GPU / DirectX / 云母能力（带缓存，绝不抛异常）。

    Args:
        refresh: True 时忽略缓存重新探测。

    Returns:
        不可变 :class:`GpuCaps` 快照；任何异常都返回「全部不可用」的降级值。
    """
    global _CACHE
    with _CACHE_LOCK:
        if _CACHE is not None and not refresh:
            return _CACHE

    caps: GpuCaps
    try:
        build = _windows_build()
        if sys.platform != "win32":
            caps = _degraded_caps("非 Windows 平台，不支持 GPU 加速与云母效果")
        else:
            d3d11_dll = _load_library("d3d11")
            if d3d11_dll is None:
                caps = _degraded_caps("无法加载 d3d11.dll", win_build=build)
            else:
                level, d3d11_ok, d3d11_reason = _probe_d3d11(d3d11_dll)
                dx12_ok, dx12_reason = _probe_dx12()
                win11 = build >= WIN11_MIN_BUILD
                dwm_ok = _dwm_api_available()
                mica_ok = bool(win11 and dx12_ok and dwm_ok)
                adapter = _adapter_name(d3d11_dll)
                reasons = []
                if not d3d11_ok:
                    reasons.append(d3d11_reason)
                if not win11:
                    reasons.append("需要 Windows 11（build >= %d，当前 %s）"
                                   % (WIN11_MIN_BUILD, build or "未知"))
                if not dx12_ok:
                    reasons.append(dx12_reason)
                if not dwm_ok:
                    reasons.append("dwmapi 缺少 DwmSetWindowAttribute，无法设置云母")
                if mica_ok:
                    reasons.insert(0, "GPU 加速与云母效果均可用")
                caps = GpuCaps(
                    platform_ok=True,
                    win_build=build,
                    win11=bool(win11),
                    d3d11_feature_level=int(level),
                    d3d11_ok=bool(d3d11_ok),
                    dx12_ok=bool(dx12_ok),
                    mica_ok=bool(mica_ok),
                    adapter_name=adapter,
                    reason="；".join(reasons) or "能力探测完成",
                )
    except Exception as exc:  # noqa: BLE001 - 探测失败一律降级，绝不外抛
        caps = _degraded_caps("能力探测异常：%r" % (exc,))

    with _CACHE_LOCK:
        _CACHE = caps
    return caps


def detect_async(callback: Callable[[GpuCaps], None],
                 daemon: bool = True) -> threading.Thread:
    """在线程里探测，完成后把 :class:`GpuCaps` 回传 ``callback``。

    回调只接收一个 GpuCaps 对象；GUI 侧需自行用 Qt 信号 / ``QTimer.singleShot``
    切回主线程再改控件。回调内的异常被吞掉（探测线程不能因为槽函数崩掉）。

    Args:
        callback: 接收 GpuCaps 的可调用对象。
        daemon: 线程是否设为守护线程（默认 True，避免拖住退出）。

    Returns:
        已启动的线程对象（便于测试 join）。
    """
    def _worker():
        try:
            caps = detect_gpu_caps()
        except Exception:  # noqa: BLE001 - 双保险：detect_gpu_caps 已吞异常
            caps = _degraded_caps("能力探测线程异常")
        try:
            callback(caps)
        except Exception:
            pass

    thread = threading.Thread(target=_worker, name="gpu-caps-detect",
                              daemon=bool(daemon))
    thread.start()
    return thread
