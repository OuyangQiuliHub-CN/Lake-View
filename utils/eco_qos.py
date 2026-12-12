# -*- coding: utf-8 -*-
"""EcoQoS（节能服务质量）控制。

进程进入 EcoQoS 后，Windows 10/11 会在其任务栏按钮上显示一个绿色叶子图标，
并向系统声明"该工作不贡献前台用户体验"，从而换取更长的续航与更低的热量 /
风扇噪音（降低 CPU 频率或迁移到更省电的核心）。

本模块提供：
  * ``set_eco_qos(enabled)``        —— 纯 ctypes 设置/取消当前进程的 EcoQoS，
                                      可在任意子进程（主进程 / 放映进程 / 页面
                                      预读进程）中调用，无需 Qt 环境。
  * ``IdleEcoController``           —— 基于 Qt 的空闲探测器：一段时间无任何用户输入
                                      后自动进入 EcoQoS，一旦有输入立即退出。
                                      直接驱动"空闲后任务栏显示绿叶"的需求。

仅 Windows 生效；其它平台（或导入失败）所有接口安全降级为 no-op（返回 False）。
"""

import sys

# ── Windows EcoQoS 常量（来自 processthreadsapi.h，已与官方示例逐一核对）──
_PROCESS_POWER_THROTTLING = 4          # PROCESS_INFORMATION_CLASS::ProcessPowerThrottling
_PPT_CURRENT_VERSION = 1               # PROCESS_POWER_THROTTLING_STATE::Version
_PPT_EXECUTION_SPEED = 1               # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
# 启用 EcoQoS：ControlMask=EXECUTION_SPEED，StateMask=EXECUTION_SPEED
# 退出 EcoQoS（恢复系统托管/HighQoS）：ControlMask=EXECUTION_SPEED，StateMask=0


def is_eco_supported() -> bool:
    """当前平台是否支持 EcoQoS（仅 Windows 8+，实际叶子图标为 Win10/11）。"""
    return sys.platform == "win32"


def set_eco_qos(enabled: bool) -> bool:
    """设置当前进程是否进入 EcoQoS。

    成功返回 True；平台不支持 / 调用失败返回 False。全程不抛异常。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32

        class _PPT_STATE(ctypes.Structure):
            _fields_ = [
                ("Version", ctypes.c_ulong),
                ("ControlMask", ctypes.c_ulong),
                ("StateMask", ctypes.c_ulong),
            ]

        kernel32.SetProcessInformation.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        kernel32.SetProcessInformation.restype = ctypes.c_int
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p

        state = _PPT_STATE()
        state.Version = _PPT_CURRENT_VERSION
        state.ControlMask = _PPT_EXECUTION_SPEED
        state.StateMask = _PPT_EXECUTION_SPEED if enabled else 0
        hproc = kernel32.GetCurrentProcess()
        ok = kernel32.SetProcessInformation(
            hproc, _PROCESS_POWER_THROTTLING,
            ctypes.byref(state), ctypes.sizeof(state))
        return bool(ok)
    except Exception:
        return False


# 事件过滤器**必须是 QObject 子类**——Qt 的
# `QObject.installEventFilter(QObject*)` 在参数不是 QObject 时抛
# `TypeError: argument 1 has unexpected type 'IdleEcoController'`
# （2026-12-12 从崩溃报告的日志尾部发现：这个错误在每次启动时反复刷屏，
#  说明 EcoQoS 功能其实**从未生效**）。
# Qt 一定已加载（本模块只被 GUI 启动流程调用），所以这里可以安全导入。
try:
    from PyQt6.QtCore import QObject as _EventFilterBase
except Exception:  # pragma: no cover - PyQt5 兜底
    try:
        from PyQt5.QtCore import QObject as _EventFilterBase
    except Exception:  # pragma: no cover - 无 Qt 时降级为普通对象
        _EventFilterBase = object


class IdleEcoController(_EventFilterBase):
    """空闲自动 EcoQoS 控制器（需 Qt 运行时）。

    安装为 QApplication 的事件过滤器，监听任意用户输入事件；若在 ``idle_ms``
    毫秒内没有任何输入，则令当前进程进入 EcoQoS（任务栏显示绿叶）；一旦再有
    输入立即退出 EcoQoS。所有失败路径静默降级，绝不抛异常影响主流程。

    ⚠️ 必须继承 QObject：事件过滤器的第一个参数类型是 ``QObject*``，
    普通 Python 类传进去会抛 TypeError（见模块上方注释）。
    """

    def __init__(self, app, idle_ms: int = 60000):
        if _EventFilterBase is not object:
            super().__init__()
        self._eco_on = False
        self._idle_ms = max(5000, int(idle_ms))
        # 懒加载 Qt，避免 utils 反向依赖 gui 包；非 Windows / 无 Qt 时直接降级。
        try:
            from PyQt6.QtCore import QTimer, QEvent  # noqa: F401
            from PyQt6.QtWidgets import QApplication  # noqa: F401
        except Exception:
            try:
                from PyQt5.QtCore import QTimer, QEvent  # noqa: F401
                from PyQt5.QtWidgets import QApplication  # noqa: F401
            except Exception:
                QTimer = QEvent = None
        if QTimer is None or QEvent is None or app is None:
            self._timer = None
            return

        self._app = app
        self._QEvent = QEvent
        self._timer = QTimer(app)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._enter_eco)
        app.installEventFilter(self)
        self._timer.start(self._idle_ms)

    # 监听这些"用户活动"事件以复位空闲计时器
    _ACTIVITY = None

    def _activity_types(self):
        if self._ACTIVITY is not None:
            return self._ACTIVITY
        T = self._QEvent.Type
        self._ACTIVITY = (
            T.MouseButtonPress, T.MouseButtonRelease, T.MouseMove,
            T.KeyPress, T.KeyRelease, T.Wheel,
            T.TouchBegin, T.TabletPress, T.TabletRelease,
        )
        return self._ACTIVITY

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 约定的方法名
        try:
            et = event.type()
        except Exception:  # noqa: BLE001 - 事件对象异常时直接放行
            return False
        # 仅在"真正有用户输入"时复位；MouseMove 过于频繁，但单次 start 代价极低
        if et in self._activity_types():
            self._on_activity()
        return False  # 仅观察，不拦截任何事件

    def _on_activity(self):
        if self._eco_on:
            set_eco_qos(False)
            self._eco_on = False
        if self._timer is not None:
            self._timer.start(self._idle_ms)

    def _enter_eco(self):
        if set_eco_qos(True):
            self._eco_on = True

    def dispose(self):
        """解除安装、退出 EcoQoS。"""
        try:
            if self._app is not None:
                self._app.removeEventFilter(self)
            if self._timer is not None:
                self._timer.stop()
        except Exception:
            pass
        if self._eco_on:
            set_eco_qos(False)
            self._eco_on = False
