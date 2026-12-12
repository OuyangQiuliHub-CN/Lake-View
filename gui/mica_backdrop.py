# -*- coding: utf-8 -*-
"""Windows 11 云母（Mica）背景设置（纯 ctypes 调 dwmapi，**绝不抛异常**）。

设计要点
--------
* 只用 ``dwmapi.dll`` 的 ``DwmSetWindowAttribute`` / ``DwmExtendFrameIntoClientArea``，
  不写注册表、不改系统设置，失败即放弃。
* **apply 是原子的**：三步（背景材质 → 深浅色 → 扩展客户区）任一失败都会立刻
  ``remove`` 回滚，绝不留下「半开」状态（半开 = 窗口变黑 / 文字与背景同色）。
* Win10（build < 22000）直接返回 False，且**不调用** ``DWMWA_SYSTEMBACKDROP_TYPE``
  （该属性在 Win10 上不存在，调用会被 DWM 拒绝或产生未定义行为）。
* ``remove`` 幂等，可重复调用。
"""

from __future__ import annotations

import ctypes
import sys
from typing import Optional

# ── DWM 属性号 / 取值（dwmapi.h）────────────────────────────────────────
DWMWA_USE_IMMERSIVE_DARK_MODE = 20     # Win10 20H1+ / Win11 正式属性号
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19  # 早期 Win10 预览版属性号（回退）
DWMWA_MICA_EFFECT = 1029               # 未公开属性：Win11 22000 才有，值 1 = 开
DWMWA_SYSTEMBACKDROP_TYPE = 38         # Win11 22621+：0 自动 / 1 无 / 2 云母 ...
DWMWA_WINDOW_CORNER_PREFERENCE = 33    # 圆角（诊断用，读回窗口当前值）

DWMSBT_AUTO = 0
DWMSBT_NONE = 1
DWMSBT_MAINWINDOW = 2                  # 云母（Mica）
DWMSBT_TRANSIENTWINDOW = 3
DWMSBT_TABBEDWINDOW = 4

WIN11_MIN_BUILD = 22000
MICA_BACKDROP_MIN_BUILD = 22621

_DLL_CACHE = {}


def _load_dwmapi():
    """加载 dwmapi.dll（失败返回 None）。测试通过替换本函数注入假对象。"""
    if "dwmapi" in _DLL_CACHE:
        return _DLL_CACHE["dwmapi"]
    lib = None
    windll = getattr(ctypes, "windll", None)
    if windll is not None:
        try:
            lib = getattr(windll, "dwmapi")
        except Exception:
            lib = None
    if lib is None:
        loader = getattr(ctypes, "WinDLL", None)
        if loader is not None:
            try:
                lib = loader("dwmapi")
            except Exception:
                lib = None
    _DLL_CACHE["dwmapi"] = lib
    return lib


def reset_dll_cache() -> None:
    """清空 DLL / 原型缓存（仅供测试替换 :func:`_load_dwmapi` 后使用）。"""
    _DLL_CACHE.clear()
    _PROTO_READY.clear()


def _windows_build() -> int:
    """当前 Windows build 号；非 Windows / 取不到返回 0。"""
    if sys.platform != "win32":
        return 0
    try:
        return int(sys.getwindowsversion().build)
    except Exception:
        return 0


class _MARGINS(ctypes.Structure):
    """DWM MARGINS 结构（-1 表示「扩展满整个客户区」）。"""

    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


def probe_detail(hwnd: int, apply_writes: bool = False,
                 dark: bool = True) -> dict:
    """**诊断用**：返回云母各步骤的 HRESULT 明细字典（不改任何模块状态）。

    用途：真机排错时区分「DWM 直接拒绝」「属性号不支持」「帧扩展被拒」
    「属性写成功但读回仍为 NONE」这些不同失败形态——只看 ``apply()`` 的
    True/False 与 ``last_error`` 字符串是不够的。

    Args:
        hwnd: 目标顶层窗口句柄。
        apply_writes: True 时**真的**执行 apply 的四步写入并记录每步 HRESULT
            （用于 ``_qa_mica_live_probe.py`` 的活体探针；会改变窗口外观）。
            False（默认）时**只做只读查询**：``DwmGetWindowAttribute`` 读回
            当前背景类型 / 圆角，不写任何属性。
        dark: apply_writes=True 时深浅色步骤使用的值（True=深色）。

    Returns:
        dict: 固定字段如下，失败步骤的 HRESULT 为 32 位无符号整数，
        ``*_ok`` 为对应布尔值；``error`` 保存最后一次异常文本（无异常为空串）。
            ``platform`` / ``windows_build`` / ``dwmapi_loaded`` /
            ``hwnd`` / ``mode``（"read_only" 或 "write_probe"）/
            ``hr_set_38`` / ``hr_set_1029`` / ``hr_set_dark20`` /
            ``hr_set_dark19`` / ``hr_extend`` /
            ``backdrop_type_readback`` / ``corner_readback`` / ``error``
    """
    detail = {
        "platform": sys.platform,
        "windows_build": _windows_build(),
        "dwmapi_loaded": False,
        "hwnd": int(hwnd or 0),
        "mode": "write_probe" if apply_writes else "read_only",
        "hr_set_38": None,
        "hr_set_1029": None,
        "hr_set_dark20": None,
        "hr_set_dark19": None,
        "hr_extend": None,
        "backdrop_type_readback": None,
        "corner_readback": None,
        "error": "",
    }
    dll = _load_dwmapi()
    if dll is None:
        detail["error"] = "无法加载 dwmapi.dll"
        return detail
    detail["dwmapi_loaded"] = True

    setter = getattr(dll, "DwmSetWindowAttribute", None)
    extender = getattr(dll, "DwmExtendFrameIntoClientArea", None)
    getter = getattr(dll, "DwmGetWindowAttribute", None)

    if apply_writes and detail["hwnd"]:
        # 与 apply() 完全一致的写入顺序（38 → 1029 → 20/19 → margins）
        if setter is not None:
            try:
                detail["hr_set_38"] = _hr(setter(
                    ctypes.c_void_p(detail["hwnd"]),
                    ctypes.c_uint(DWMWA_SYSTEMBACKDROP_TYPE),
                    ctypes.byref(ctypes.c_int(DWMSBT_MAINWINDOW)),
                    ctypes.c_uint(ctypes.sizeof(ctypes.c_int))))
            except Exception as exc:  # noqa: BLE001
                detail["error"] = "set38: %r" % (exc,)
            try:
                detail["hr_set_1029"] = _hr(setter(
                    ctypes.c_void_p(detail["hwnd"]),
                    ctypes.c_uint(DWMWA_MICA_EFFECT),
                    ctypes.byref(ctypes.c_int(1)),
                    ctypes.c_uint(ctypes.sizeof(ctypes.c_int))))
            except Exception as exc:  # noqa: BLE001
                detail["error"] = "set1029: %r" % (exc,)
        argtypes_ok = False
        if setter is not None:
            try:
                setter.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.c_void_p, ctypes.c_uint]
                setter.restype = ctypes.c_long
                argtypes_ok = True
            except Exception:
                argtypes_ok = False
        if argtypes_ok:
            for key, attr in (("hr_set_dark20", DWMWA_USE_IMMERSIVE_DARK_MODE),
                              ("hr_set_dark19", DWMWA_USE_IMMERSIVE_DARK_MODE_OLD)):
                try:
                    detail[key] = _hr(setter(
                        ctypes.c_void_p(detail["hwnd"]),
                        ctypes.c_uint(attr),
                        ctypes.byref(ctypes.c_int(1 if dark else 0)),
                        ctypes.c_uint(ctypes.sizeof(ctypes.c_int))))
                except Exception as exc:  # noqa: BLE001
                    detail["error"] = "%s: %r" % (key, exc)
        if extender is not None:
            try:
                margins = _MARGINS(-1, -1, -1, -1)
                detail["hr_extend"] = _hr(extender(
                    ctypes.c_void_p(detail["hwnd"]), ctypes.byref(margins)))
            except Exception as exc:  # noqa: BLE001
                detail["error"] = "extend: %r" % (exc,)

    # 只读回读（无论 write_probe 与否都做）
    if getter is not None and detail["hwnd"]:
        for key, attr in (("backdrop_type_readback", DWMWA_SYSTEMBACKDROP_TYPE),
                          ("corner_readback", DWMWA_WINDOW_CORNER_PREFERENCE)):
            try:
                buf = ctypes.c_int(0)
                hr = _hr(getter(ctypes.c_void_p(detail["hwnd"]),
                                ctypes.c_uint(attr), ctypes.byref(buf),
                                ctypes.c_uint(ctypes.sizeof(buf))))
                detail[key] = int(buf.value) if hr == 0 else None
                detail[key + "_hr"] = hr
            except Exception:  # noqa: BLE001 - 假 DLL / 旧系统无该导出
                detail[key] = None
    return detail


def _hr(value: object) -> int:
    """把 DWM 返回值（可能为负数 c_long）规整成 32 位无符号 HRESULT。"""
    try:
        return int(value) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return 0xFFFFFFFF


# ── ctypes 实参规整（2026-12 P0 修复的核心）──────────────────────────
# 历史 bug：``data = ctypes.byref(value) if hasattr(value, "_obj") else value``。
# ``ctypes.c_int(2)`` 是 ``_SimpleCData``，**没有** ``_obj`` 属性（``_obj`` 只在
# ``byref()`` 返回的 CArgObject 与结构体字段上出现），所以 hasattr 恒为 False，
# 结果是**把 c_int 对象本身**传给形参；而 ``argtypes`` 已声明第 3 个参数为
# ``c_void_p``，ctypes 于是抛
# ``ArgumentError: argument 3: TypeError: 'c_long' object cannot be interpreted
# as ctypes.c_void_p``，属性 38 / 1029 一次都没写进 DWM —— 这就是「云母从未生效」
# 的真因（apply() 一直返回 False，界面按设计静默保持不透明）。

_POINTER_LIKE_TYPES = tuple(
    _t for _t in (getattr(ctypes, _n, None)
                  for _n in ("c_void_p", "c_char_p", "c_wchar_p"))
    if _t is not None)


def _as_pointer_arg(value: object) -> object:
    """把「值」规整成适合声明为 ``c_void_p`` 形参的实参。

    规则（顺序很重要）：

    1. Python ``int`` / ``bool`` → ``ctypes.c_int``（再取地址）；
    2. 已是指针语义（``c_void_p`` / ``c_char_p`` / ``c_wchar_p`` / ``_Pointer``）
       → 原样返回，**绝不**再取二级地址；
    3. ctypes 标量（``_SimpleCData``：c_int / c_uint / c_long ...）→ ``byref()``；
    4. ctypes 结构体（``_CData`` 子类）→ ``byref()``；
    5. 其它（已经是 ``byref()`` 的 CArgObject、裸整数地址等）→ 原样返回。

    Args:
        value: 待写入 DWM 的数据（通常是 ``ctypes.c_int``，也允许裸 ``int``）。

    Returns:
        object: 可直接传给 ``argtypes`` 含 ``c_void_p`` 的 ctypes 函数的实参。
    """
    if isinstance(value, bool) or (
            isinstance(value, int) and not isinstance(value, ctypes.c_int)):
        value = ctypes.c_int(int(value))
    if _POINTER_LIKE_TYPES and isinstance(value, _POINTER_LIKE_TYPES):
        return value
    pointer_cls = getattr(ctypes, "_Pointer", None)
    if pointer_cls is not None and isinstance(value, pointer_cls):
        return value
    simple_cls = getattr(ctypes, "_SimpleCData", None)
    if simple_cls is not None and isinstance(value, simple_cls):
        return ctypes.byref(value)
    # 注：``ctypes._CData`` 在 CPython 里是 ``_ctypes`` 扩展类型、并不挂在
    # ``ctypes`` 模块命名空间上（3.13 实测 AttributeError），故用公开基类判断。
    if isinstance(value, (ctypes.Structure, ctypes.Union, ctypes.Array)):
        return ctypes.byref(value)
    return value


# 原型只设置一次：真 DLL 上重复设 argtypes 既慢，又会被测试替身吞掉异常。
_PROTO_READY: dict = {}  # id(func) -> (func, tag)  （持有 func 强引用防 id 复用）


def _ensure_prototype(func: object, argtypes, restype, tag: str) -> bool:
    """给 ctypes 导出设置一次原型（``argtypes`` / ``restype``）。

    Args:
        func: ``dll.DwmSetWindowAttribute`` 之类的导出对象。
        argtypes: 形参类型列表。
        restype: 返回类型。
        tag: 原型标识（同一 func 换 tag 会重设一次，便于测试替身切换）。

    Returns:
        bool: 本次是否真的写入了原型（替身不可写时为 False，但调用仍可继续）。
    """
    entry = _PROTO_READY.get(id(func))
    if entry is not None and entry[0] is func and entry[1] == tag:
        return True
    applied = False
    try:
        func.argtypes = list(argtypes)
        func.restype = restype
        applied = True
    except Exception:  # noqa: BLE001 - CFUNCTYPE / 纯 Python 替身不可写
        applied = False
    if len(_PROTO_READY) > 64:  # 测试里频繁换替身时避免无界增长
        _PROTO_READY.clear()
    _PROTO_READY[id(func)] = (func, tag)
    return applied


def _dwm_api_available() -> bool:
    """dwmapi 是否可用（能被 ctypes 加载并导出 DwmSetWindowAttribute）。"""
    lib = _load_dwmapi()
    if lib is None:
        return False
    return hasattr(lib, "DwmSetWindowAttribute")


def material_supported() -> bool:
    """**轻量**判定：当前系统能否挂载 DWM 背景材质（云母 / Acrylic）。

    为什么不看 GPU 能力快照（``caps.mica_ok``）：
        * ``caps.mica_ok`` 混入了 ``dx12_ok`` —— DX12 是给 OpenGL 视口用的，
          与 DWM 背景材质**毫无关系**；
        * GPU 能力探测是**异步**的（冷启实测约 170ms），拿它当前提会让
          「材质挂载」被迫等待探测结果 → 启动阶段出现黑帧。

    判定只依赖两件轻量事实：Windows 版本够新（正式材质属性 38 需要
    Win11 22621+）与 dwmapi 可加载。真正的写入成败仍由
    :meth:`MicaBackdrop.apply` 自己判定（失败返回 False 并写 ``last_error``）。

    Returns:
        bool: True 表示可以尝试挂载材质。
    """
    if _windows_build() < MICA_BACKDROP_MIN_BUILD:
        return False
    return _dwm_api_available()


class MicaBackdrop:
    """云母背景的 apply / remove 封装（每个窗口一个实例，无全局状态依赖）。"""

    def __init__(self) -> None:
        self._applied = False
        self._hwnd = 0
        self._dark = False
        # 最近一次使用的材质类型。带参数调用时更新，不带参数调用时沿用。
        # 这样主题刷新等"只想同步深浅色"的调用不会把 Acrylic 悄悄退回 Mica
        # （1.6.0 真 Bug：lake_view 第二处 apply 没传 backdrop，导致刚设的
        #  Acrylic 立刻被改回 2，用户完全看不到效果）。
        self._backdrop = DWMSBT_MAINWINDOW
        # 最近一次失败的说明，便于日志 / 设置页提示
        self.last_error = ""

    # ── 只读属性 ──
    @property
    def is_applied(self) -> bool:
        """云母是否已成功应用到某个窗口。"""
        return bool(self._applied)

    @property
    def hwnd(self) -> int:
        """已应用云母的窗口句柄（未应用为 0）。"""
        return int(self._hwnd)

    # ── 内部：单属性写入 ──
    def _set_attr(self, hwnd: int, attr: int, value: object,
                  size: int) -> bool:
        """调用一次 ``DwmSetWindowAttribute``；失败返回 False 并记录原因。

        Args:
            hwnd: 顶层窗口句柄。
            attr: DWMWA_* 属性号。
            value: 待写入的值（通常为 ``ctypes.c_int``，也接受裸 ``int``）。
            size: 值的字节数（``ctypes.sizeof(ctypes.c_int)`` = 4）。

        Returns:
            bool: HRESULT == 0 时 True；加载失败 / 缺导出 / 传参错误 / 非零
            HRESULT 一律 False，原因写入 :attr:`last_error`。
        """
        dll = _load_dwmapi()
        if dll is None:
            self.last_error = "无法加载 dwmapi.dll"
            return False
        try:
            func = dll.DwmSetWindowAttribute
        except Exception:
            self.last_error = "dwmapi.dll 缺少 DwmSetWindowAttribute"
            return False
        _ensure_prototype(
            func,
            (ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint),
            ctypes.c_long, "DwmSetWindowAttribute")
        try:
            # 关键：第 3 参声明为 c_void_p，必须传**指针**（byref），不能传 c_int 本身
            data = _as_pointer_arg(value)
            hr = func(ctypes.c_void_p(hwnd), ctypes.c_uint(attr), data,
                      ctypes.c_uint(size))
            if int(hr) == 0:
                return True
            self.last_error = "DwmSetWindowAttribute(%d) 返回 0x%08X" % (
                attr, int(hr) & 0xFFFFFFFF)
            return False
        except Exception as exc:  # noqa: BLE001
            self.last_error = "DwmSetWindowAttribute(%d) 异常: %r" % (attr, exc)
            return False

    def _extend_frame(self, hwnd: int, negative: bool) -> bool:
        """扩展/收回 DWM 帧到客户区（云母生效的必要条件）。"""
        dll = _load_dwmapi()
        if dll is None:
            self.last_error = "无法加载 dwmapi.dll"
            return False
        try:
            func = dll.DwmExtendFrameIntoClientArea
        except Exception:
            self.last_error = "dwmapi.dll 缺少 DwmExtendFrameIntoClientArea"
            return False
        _ensure_prototype(func, (ctypes.c_void_p, ctypes.POINTER(_MARGINS)),
                          ctypes.c_long, "DwmExtendFrameIntoClientArea")
        value = -1 if negative else 0
        margins = _MARGINS(value, value, value, value)
        try:
            hr = func(ctypes.c_void_p(hwnd), ctypes.byref(margins))
            if int(hr) == 0:
                return True
            self.last_error = "DwmExtendFrameIntoClientArea 返回 0x%08X" % (
                int(hr) & 0xFFFFFFFF)
            return False
        except Exception as exc:  # noqa: BLE001
            self.last_error = "DwmExtendFrameIntoClientArea 异常: %r" % (exc,)
            return False

    # ── 公开接口 ──
    def apply(self, hwnd: int, dark: bool,
              backdrop: int = None) -> bool:
        """给窗口启用系统背景材质（云母或亚克力）。

        Args:
            hwnd: 顶层窗口句柄（``int(self.winId())``）。
            dark: 是否深色（决定标题栏 / 边框明暗，值 20，失败回退 19）。
            backdrop: ``DWMSBT_MAINWINDOW``（2，云母 Mica）或
                ``DWMSBT_TRANSIENTWINDOW``（3，亚克力 Acrylic）。
                **传 None 表示沿用本实例上一次的材质类型**（首次为 Mica），
                避免主题刷新等调用把 Acrylic 悄悄退回 Mica。

        Returns:
            三步全部成功返回 True；任一失败会 ``remove`` 回滚并返回 False。

        注意：build < 22000（Win10）直接返回 False，且不调用属性 38。
        """
        self.last_error = ""
        try:
            handle = int(hwnd or 0)
            if handle == 0:
                self.last_error = "无效窗口句柄"
                return False
            build = _windows_build()
            if build < WIN11_MIN_BUILD:
                self.last_error = "需要 Windows 11（build >= %d，当前 %s）" % (
                    WIN11_MIN_BUILD, build or "未知")
                return False

            # ① **必须最先**扩展 DWM 帧：让 DWM 接管整个客户区。
            #    ⚠️ 顺序错了材质就不画（2026-12-12 真机实测）：
            #       先 DwmSetWindowAttribute(38, 3) 再 extend_frame 时，
            #       两个调用**都返回 hr=0**、readback 也读到 3，但画面上
            #       完全没有模糊 —— 只有 alpha 透明（能看清后面的文字）。
            #       改成先 extend_frame 再设 38，立刻出现磨砂玻璃质感。
            #    微软的 SystemBackdrop 示例也是先 ExtendFrame 再设属性。
            if not self._extend_frame(handle, negative=True):
                self._remove_quietly(handle)
                if not self.last_error:
                    self.last_error = "扩展 DWM 帧失败"
                return False

            backdrop_set = False
            # None = 沿用本实例上一次的材质类型（首次默认 Mica=2）
            backdrop_type = (self._backdrop if backdrop is None
                             else int(backdrop))
            if build >= MICA_BACKDROP_MIN_BUILD:
                # ① 正式属性 38（22621+）：2=Mica / 3=Acrylic
                value = ctypes.c_int(backdrop_type)
                backdrop_set = self._set_attr(
                    handle, DWMWA_SYSTEMBACKDROP_TYPE, value,
                    ctypes.sizeof(ctypes.c_int))
            if not backdrop_set:
                # ② 旧属性 1029（22000~22620，或 38 被拒时兜底）：值 1 = 开
                legacy = ctypes.c_int(1)
                backdrop_set = self._set_attr(
                    handle, DWMWA_MICA_EFFECT, legacy,
                    ctypes.sizeof(ctypes.c_int))
            if not backdrop_set:
                self._remove_quietly(handle)
                if not self.last_error:
                    self.last_error = "云母背景属性写入失败"
                return False

            # ③ 深浅色：20 正式，失败回退 19（早期 Win10/11 预览版）
            dark_value = ctypes.c_int(1 if dark else 0)
            if not self._set_attr(handle, DWMWA_USE_IMMERSIVE_DARK_MODE,
                                  dark_value, ctypes.sizeof(ctypes.c_int)):
                if not self._set_attr(handle,
                                      DWMWA_USE_IMMERSIVE_DARK_MODE_OLD,
                                      dark_value, ctypes.sizeof(ctypes.c_int)):
                    self._remove_quietly(handle)
                    return False

            self._applied = True
            self._hwnd = handle
            self._dark = bool(dark)
            # 记住本次实际生效的材质类型：后续 apply(hwnd, dark) 不带参数时
            # 沿用它，不会退回 Mica。
            self._backdrop = int(backdrop_type)
            return True
        except Exception as exc:  # noqa: BLE001 - 绝不外抛
            self.last_error = "启用云母异常: %r" % (exc,)
            try:
                self._remove_quietly(int(hwnd or 0))
            except Exception:
                pass
            return False

    def remove(self, hwnd: Optional[int] = None) -> bool:
        """关闭云母背景（幂等，可重复调用）。

        Args:
            hwnd: 目标窗口；None 时用上次 apply 成功时的句柄。

        Returns:
            三步恢复调用全部未抛异常即返回 True（窗口已销毁等情形按成功处理，
            因为目标状态「无云母」已经达成）。
        """
        try:
            handle = int(hwnd if hwnd is not None else self._hwnd)
        except (TypeError, ValueError):
            handle = 0
        try:
            self._remove_quietly(handle)
        except Exception:  # noqa: BLE001
            pass
        self._applied = False
        self._hwnd = 0
        return True

    def _remove_quietly(self, handle: int) -> None:
        """执行三步恢复，绝不抛异常（供 apply 回滚复用）。"""
        if not handle:
            return
        build = _windows_build()
        if build >= MICA_BACKDROP_MIN_BUILD:
            none_value = ctypes.c_int(DWMSBT_NONE)
            self._set_attr(handle, DWMWA_SYSTEMBACKDROP_TYPE, none_value,
                           ctypes.sizeof(ctypes.c_int))
        off_value = ctypes.c_int(0)
        self._set_attr(handle, DWMWA_MICA_EFFECT, off_value,
                       ctypes.sizeof(ctypes.c_int))
        self._extend_frame(handle, negative=False)
