#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Qt 绑定选择层 —— **全项目唯一**知道「当前用哪个 Qt 绑定」的地方。

为什么需要它
------------
项目以 **AGPL-3.0-or-later** 发布。PyQt6 是 **GPL-3.0-only**，与项目依赖的
**PyMuPDF（AGPL-3.0）互不兼容**，无法用单一开源许可合规分发；而 **PySide6**
是 **LGPL-3.0**，AGPLv3 项目可以合法链接。因此绑定优先选 PySide6。

但迁移期间必须**保持双兼容**：C 版（Win7 冻结版）仍用 PyQt5，开发机上也还
装着 PyQt6。所以这里的回退链是：

    PySide6（LGPL，首选） → PyQt6（GPL，过渡期回退） → PyQt5（C 版冻结）

⚠️ **同一进程只能加载一个绑定**：实测在同一进程里同时 import PyQt6 与
   PySide6 会直接 `DLL load failed while importing QtGui: 找不到指定的程序`。
   所以本模块必须在**进程启动最早期**做一次选择，之后全进程统一使用，
   **不能按需混用**。

⚠️ 本模块**只导出信号机制与对象守卫**，不做 `QtWidgets` 全量星号导入 ——
   那样会把 GUI 依赖拖进 `utils/` 层。GUI 侧的统一导入仍由
   `gui/_qt_compat.py` 负责，它从这里读 `BACKEND` 决定导哪一套。

为什么不放在 `gui/` 下
----------------------
`utils/qt_safe.py`、`utils/eco_qos.py`、`utils/crash_report.py`、
`utils/single_instance.py` 都需要知道绑定，而 `utils/` 层**不允许反向
import `gui/` 包**。把绑定探测下沉到 `utils/qt_binding.py` 后，
`utils/` 的所有绑定依赖都指向这里，`gui/` 也从这里取值，依赖方向干净。
"""

from __future__ import annotations

from typing import Any, Optional

__all__ = [
    "BACKEND",
    "IS_PYSIDE6",
    "IS_PYQT6",
    "IS_PYQT5",
    "Signal",
    "Slot",
    "Property",
    "pyqtSignal",
    "pyqtSlot",
    "pyqtProperty",
    "QT_VERSION_STR",
    "is_deleted",
    "sip_module",
    "qt_core",
    "qt_gui",
    "qt_widgets",
    "qt_network",
]

#: 当前绑定名：``"pyside6"`` / ``"pyqt6"`` / ``"pyqt5"``；都不可用时为 None
BACKEND: Optional[str] = None

#: 对象守卫所用的底层模块（``shiboken6`` 或 ``sip``）
_GUARD = None

#: Qt 版本字符串（PySide6 的 QtCore 没有 QT_VERSION_STR，见下）
QT_VERSION_STR: str = ""

# 惰性缓存：GUI 模块在首次访问时才导入，避免 utils 层启动即拖入 Widgets
_MODULES: dict = {}


def _try_pyside6() -> bool:
    """尝试选用 PySide6（LGPL，首选）。成功返回 True。"""
    global BACKEND, _GUARD, QT_VERSION_STR
    try:
        from PySide6.QtCore import Signal, Slot, Property  # noqa: F401
        import shiboken6
        from PySide6 import QtCore
    except Exception:  # noqa: BLE001 - 未安装或 DLL 加载失败都视为不可用
        return False
    globals().update(Signal=Signal, Slot=Slot, Property=Property)
    _GUARD = shiboken6
    BACKEND = "pyside6"
    # ⚠️ PySide6 的 QtCore **没有** QT_VERSION / QT_VERSION_STR / QT_VERSION_PY
    #    （实测），只有 __version__ 与 qVersion()。
    try:
        QT_VERSION_STR = str(getattr(QtCore, "__version__", "")
                             or QtCore.qVersion())
    except Exception:  # noqa: BLE001
        QT_VERSION_STR = ""
    return True


def _try_pyqt6() -> bool:
    """回退到 PyQt6（GPL-3.0，过渡期用）。成功返回 True。"""
    global BACKEND, _GUARD, QT_VERSION_STR
    try:
        from PyQt6.QtCore import (  # noqa: F401
            pyqtSignal as Signal, pyqtSlot as Slot, pyqtProperty as Property)
        from PyQt6 import sip
        from PyQt6.QtCore import QT_VERSION_STR as _ver
    except Exception:  # noqa: BLE001
        return False
    globals().update(Signal=Signal, Slot=Slot, Property=Property)
    _GUARD = sip
    BACKEND = "pyqt6"
    QT_VERSION_STR = str(_ver)
    return True


def _try_pyqt5() -> bool:
    """回退到 PyQt5（C 版 Win7 冻结版用）。成功返回 True。"""
    global BACKEND, _GUARD, QT_VERSION_STR
    try:
        from PyQt5.QtCore import (  # noqa: F401
            pyqtSignal as Signal, pyqtSlot as Slot, pyqtProperty as Property)
        from PyQt5 import sip
        from PyQt5.QtCore import QT_VERSION_STR as _ver
    except Exception:  # noqa: BLE001
        return False
    globals().update(Signal=Signal, Slot=Slot, Property=Property)
    _GUARD = sip
    BACKEND = "pyqt5"
    QT_VERSION_STR = str(_ver)
    return True


# ── 选择绑定（**进程启动最早期完成一次**，之后不再改变）──────────────
if not (_try_pyside6() or _try_pyqt6() or _try_pyqt5()):  # pragma: no cover
    # 三个都没有：保持 BACKEND=None，让上层在真正用 GUI 时给出清晰报错
    Signal = Slot = Property = None  # type: ignore[assignment]
    pyqtSignal = pyqtSlot = pyqtProperty = None  # type: ignore[assignment]

IS_PYSIDE6 = BACKEND == "pyside6"
IS_PYQT6 = BACKEND == "pyqt6"
IS_PYQT5 = BACKEND == "pyqt5"

# ── 兼容别名 ────────────────────────────────────────────────────────
# 项目里 13 个文件、40+ 处用的是 PyQt 风格名字 `pyqtSignal` / `pyqtSlot` /
# `pyqtProperty`。这里直接导出同名别名，**那些文件一个字都不用改**。
if BACKEND is not None:
    pyqtSignal = Signal
    pyqtSlot = Slot
    pyqtProperty = Property


def sip_module():
    """返回底层对象守卫模块（PySide6 → ``shiboken6``；PyQt → ``sip``）。

    Returns:
        模块对象；三个绑定都不可用时返回 None。
    """
    return _GUARD


def is_deleted(obj: Any) -> bool:
    """判断 Qt 对象的 C++ 实例是否已被销毁。

    ⚠️ **两个绑定的语义是相反的**，这是迁移里最容易写错的一处：
        * PySide6：``shiboken6.isValid(obj)`` 返回「**是否有效**」→ 需取反
        * PyQt6/5：``sip.isdeleted(obj)`` 返回「**是否已删除**」→ 直接用

    ⚠️ 另一处差异：``shiboken6.isValid(None)`` 返回 False **不抛异常**；
       ``sip.isdeleted(None)`` 会抛 ``TypeError``。所以必须先判 ``None``。

    Args:
        obj: 任意对象（通常是 QWidget / QObject 及其子类实例）。

    Returns:
        True 表示对象已销毁（禁止再调用其方法）；``None`` 视为已销毁。
        守卫不可用或判定异常时返回 **False**（保守放行，绝不因守卫本身
        阻断功能 —— 这是 ``utils/qt_safe.py`` 一贯的语义）。
    """
    if obj is None:
        return True
    guard = _GUARD
    if guard is None:
        return False
    try:
        if IS_PYSIDE6:
            # shiboken6.isValid 返回「有效」，取反才是「已删除」
            return not bool(guard.isValid(obj))
        return bool(guard.isdeleted(obj))
    except Exception:  # noqa: BLE001 - 判定失败一律保守放行
        return False


def _module(name: str):
    """按当前绑定惰性导入某个 Qt 子模块（``Core`` / ``Gui`` / ``Widgets`` / ``Network``）。

    Args:
        name: 子模块名，如 ``"Core"``。

    Returns:
        模块对象；不可用时返回 None。
    """
    if name in _MODULES:
        return _MODULES[name]
    mod = None
    if BACKEND == "pyside6":
        try:
            import importlib
            mod = importlib.import_module("PySide6.Qt" + name)
        except Exception:  # noqa: BLE001
            mod = None
    elif BACKEND == "pyqt6":
        try:
            import importlib
            mod = importlib.import_module("PyQt6.Qt" + name)
        except Exception:  # noqa: BLE001
            mod = None
    elif BACKEND == "pyqt5":
        try:
            import importlib
            mod = importlib.import_module("PyQt5.Qt" + name)
        except Exception:  # noqa: BLE001
            mod = None
    _MODULES[name] = mod
    return mod


class _ModuleProxy:
    """惰性代理：``qt_widgets.QWidget`` 首次访问时才真正导入 Widgets。"""

    __slots__ = ("_name",)

    def __init__(self, name: str):
        self._name = name

    def __getattr__(self, item):
        mod = _module(self._name)
        if mod is None:
            raise AttributeError(
                "当前 Qt 绑定（%r）下无法导入 Qt%s" % (BACKEND, self._name))
        return getattr(mod, item)

    def __repr__(self):  # pragma: no cover - 仅调试用
        return "<qt_binding proxy Qt%s backend=%r>" % (self._name, BACKEND)


qt_core = _ModuleProxy("Core")
qt_gui = _ModuleProxy("Gui")
qt_widgets = _ModuleProxy("Widgets")
qt_network = _ModuleProxy("Network")


def qt_module(suffix: str):
    """按当前绑定导入任意 Qt 子模块（用于**惰性导入**的重型模块）。

    典型场景：WebEngine / Multimedia 这类大模块不应在启动时就拖进来（普通
    PDF 查看用不到它们），业务代码里是「用到时才 import」。迁移后不能写死
    ``PyQt6``，统一走这里：

        from utils.qt_binding import qt_module
        QWebEngineView = qt_module("WebEngineWidgets").QWebEngineView

    Args:
        suffix: 子模块后缀，如 ``"WebEngineWidgets"`` / ``"Multimedia"`` /
            ``"OpenGLWidgets"``。

    Returns:
        模块对象；该绑定下不可用时返回 None（调用方需自行兜底）。
    """
    return _module(suffix)
