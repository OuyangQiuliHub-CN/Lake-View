# -*- coding: utf-8 -*-
"""
Qt 绑定兼容层（PySide6 / PyQt6 / PyQt5）。

Lake View 需要同时兼容三类运行环境：
  * 现代 Windows（Win10 / Win11）→ **PySide6**（首选，LGPL-3.0，可与本项目的
    AGPL-3.0 合法链接；PyQt6 是 GPL-3.0-only，与 PyMuPDF 的 AGPLv3 不兼容），
    缺失时回退 **PyQt6**（过渡期）
  * Windows 7 → **PyQt5**（Qt6 已放弃 Win7 支持；C 版冻结分支）

绑定由 ``utils/qt_binding.py`` 在**进程启动最早期**统一选定（同一进程不能同时
加载两个绑定），本模块只负责按该选择做**星号导入**并补齐 PyQt 风格的别名，
业务代码仍然只写 ``from gui._qt_compat import ...``。

⚠️ ``pyqtSignal`` / ``pyqtSlot`` / ``pyqtProperty`` 三个别名**必须**从这里导出：
   项目里 13 个文件、40+ 处用的是 PyQt 风格名字，靠别名才能一字不改地
   同时跑在 PySide6 与 PyQt 上（PySide6 里它们叫 ``Signal`` / ``Slot`` /
   ``Property``）。

构建所用的虚拟环境应只安装其中一个绑定：PyInstaller 只会收集当前环境中
实际存在的那个 Qt，不会把多个绑定打进同一个包。
"""

from utils.qt_binding import (  # noqa: F401 - 对外转出，供业务代码统一导入
    BACKEND,
    IS_PYSIDE6,
    IS_PYQT5,
    IS_PYQT6,
    Signal,
    Slot,
    Property,
    pyqtProperty,
    pyqtSignal,
    pyqtSlot,
)

if IS_PYSIDE6:
    from PySide6.QtWidgets import *  # noqa: F401,F403
    from PySide6.QtGui import *      # noqa: F403
    from PySide6.QtCore import *     # noqa: F403
    from PySide6.QtNetwork import *  # noqa: F403
    _QT6 = True
elif IS_PYQT6:
    from PyQt6.QtWidgets import *  # noqa: F401,F403
    from PyQt6.QtGui import *      # noqa: F403
    from PyQt6.QtCore import *     # noqa: F403
    from PyQt6.QtNetwork import *  # noqa: F403
    _QT6 = True
else:
    from PyQt5.QtWidgets import *  # noqa: F401,F403
    from PyQt5.QtGui import *      # noqa: F403
    from PyQt5.QtCore import *     # noqa: F403
    from PyQt5.QtNetwork import *  # noqa: F403
    _QT6 = False

QT_VERSION = 6 if _QT6 else 5


def event_pos(event):
    """返回鼠标 / 滚轮事件的坐标点，统一为 ``QPoint``。

    * PyQt6: ``event.position()`` 返回 ``QPointF``，转成 ``QPoint``。
    * PyQt5: ``event.position()`` 不存在，用 ``event.pos()`` 返回 ``QPoint``。
    """
    if hasattr(event, "position"):
        p = event.position()
        return p.toPoint() if hasattr(p, "toPoint") else p
    return event.pos()


def set_high_dpi():
    """开启高 DPI 缩放。

    PyQt6 默认已开启；PyQt5 必须显式设置，否则高分屏（如 150% 缩放）
    下界面会模糊。务必在创建 ``QApplication`` **之前**调用。
    """
    if not _QT6:
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)


def is_qt6() -> bool:
    """当前是否运行在 PyQt6 / Qt6 之上。"""
    return _QT6


def widget_attribute(name):
    """跨版本取 ``Qt.WidgetAttribute.*``（Qt6）或 ``Qt.WA_*``（Qt5）。

    Qt6 把 ``WA_AcceptTouchEvents`` 等收进了 ``Qt.WidgetAttribute`` 子枚举；
    Qt5 直接挂在 ``Qt`` 命名空间下。统一从这里取，业务代码无需关心。
    """
    wa = getattr(Qt, "WidgetAttribute", None)
    if wa is not None:
        return getattr(wa, name)
    return getattr(Qt, name)


def window_state_flag(name):
    """跨版本取窗口状态标志（Qt6: ``Qt.WindowState.X``；Qt5: ``Qt.X``）。

    Args:
        name: 状态名，例如 ``"WindowMaximized"`` / ``"WindowNoState"``。

    Returns:
        对应的枚举值；两个命名空间都没有时返回 0（等价于「无状态」）。
    """
    holder = getattr(Qt, "WindowState", None)
    if holder is not None and hasattr(holder, name):
        return getattr(holder, name)
    return getattr(Qt, name, 0)


def event_type_value(*names):
    """按名字取事件类型的整数值（Qt6 优先 ``QEvent.Type``）。

    Args:
        *names: 候选事件名，按顺序尝试（Qt6 用 ``QEvent.Type.X``，
            Qt5 顶层 ``QEvent.X``）。

    Returns:
        int: 事件类型整数值；全部找不到时返回 -1。
    """
    holder = getattr(QEvent, "Type", None)
    for name in names:
        if holder is not None and hasattr(holder, name):
            return int(getattr(holder, name))
        if hasattr(QEvent, name):
            return int(getattr(QEvent, name))
    return -1



def _event_type_enum(*names):
    """从 ``QEvent.Type``（Qt6）或 ``QEvent``（Qt5）里取一组事件类型常量。

    Qt6 新增了 ``QEvent.Type`` 子枚举，旧的 ``QEvent.TouchBegin`` 整型常量
    虽仍可用但已被标记为废弃；这里统一优先走 ``QEvent.Type``，缺失成员时
    回退到 ``QEvent`` 顶层命名空间，兼顾两类环境。
    """
    t = getattr(QEvent, "Type", None)
    out = []
    for n in names:
        if t is not None and hasattr(t, n):
            out.append(getattr(t, n))
        else:
            out.append(getattr(QEvent, n))
    return tuple(out)


def touch_event_types():
    """返回 ``(TouchBegin, TouchUpdate, TouchEnd, TouchCancel)`` 四元组。"""
    return _event_type_enum(
        "TouchBegin", "TouchUpdate", "TouchEnd", "TouchCancel")


def tablet_event_types():
    """返回 ``(TabletPress, TabletMove, TabletRelease)`` 三元组。"""
    return _event_type_enum("TabletPress", "TabletMove", "TabletRelease")


def tablet_proximity_types():
    """返回 ``(TabletEnterProximity, TabletLeaveProximity)`` 二元组。"""
    return _event_type_enum("TabletEnterProximity", "TabletLeaveProximity")


def touch_points(event):
    """返回当前触摸事件包含的全部触点。

    * Qt6: ``event.points()`` 返回 ``QEventPoint`` 列表。
    * Qt5: ``event.touchPoints()`` 返回 ``QTouchEvent.TouchPoint`` 列表。
    """
    if _QT6:
        return event.points()
    return event.touchPoints()


def touch_point_pos(tp):
    """返回某个触点的局部坐标（``QPointF``）。"""
    if _QT6:
        return tp.position()
    return tp.pos()


def touch_point_id(tp):
    """返回某个触点的稳定整数 id（用于跨事件追踪同一根手指）。"""
    if _QT6:
        return tp.id()
    return tp.id()


def touch_point_state(tp):
    """返回某个触点的状态（Pressed/Moved/Released/Stationary）。

    * Qt6: ``QEventPoint.state()`` 返回 ``QEventPoint.State`` 枚举。
    * Qt5: ``QTouchEvent.TouchPoint.state()`` 返回 ``Qt.TouchPointState`` 枚举。
    两种返回值都是可比较的枚举值，配合下方 ``TOUCH_RELEASED`` 使用即可。
    """
    if _QT6:
        return tp.state()
    return tp.state()


def _touch_state_enum(member):
    """跨版本取触点的状态枚举值（Qt6: ``QEventPoint.State.*`` / Qt5: ``Qt.TouchPoint*``）。"""
    if _QT6:
        try:
            # 走绑定层取（PySide6 下 QEventPoint 同样在 QtGui）
            from utils.qt_binding import qt_gui as _qbg
            QEventPoint = _qbg.QEventPoint  # noqa: F401 - 仅用于取枚举
        except Exception:
            QEventPoint = globals().get("QEventPoint")
        if QEventPoint is not None:
            st = getattr(QEventPoint, "State", None)
            if st is not None and hasattr(st, member):
                return getattr(st, member)
            return getattr(QEventPoint, member)
    return getattr(Qt, "TouchPoint" + member)


TOUCH_RELEASED = _touch_state_enum("Released")


def tablet_pointer_type(event):
    """返回笔触事件的设备类型（Pen / Eraser / …）。"""
    return event.pointerType()


def tablet_pointer_type_name(event):
    """返回笔触设备类型的名字字符串（如 ``"Pen"`` / ``"Eraser"``）。

    Qt6 的 ``pointerType()`` 返回带 ``.name`` 属性的枚举；Qt5 返回 ``Qt``
    顶层老式枚举（无 ``.name``），此时退回到与 ``Qt.TabletPen`` /
    ``Qt.TabletEraser`` 比较。这样无需引用在部分 PyQt6 构建里未挂出的
    ``QTabletEvent.PointerType`` 类。
    """
    try:
        pt = tablet_pointer_type(event)
        name = getattr(pt, "name", None)
        if name is not None:
            return str(name)
        if pt == Qt.TabletPen:
            return "Pen"
        if pt == Qt.TabletEraser:
            return "Eraser"
        return str(int(pt))
    except Exception:
        return ""


def tablet_is_eraser(event) -> bool:
    """该笔触事件是否来自橡皮擦笔尖。"""
    return tablet_pointer_type_name(event) == "Eraser"


def tablet_is_pen(event) -> bool:
    """该笔触事件是否来自普通手写笔尖。"""
    return tablet_pointer_type_name(event) == "Pen"
