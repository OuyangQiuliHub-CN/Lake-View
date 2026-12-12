#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全局界面样式：保留 Windows 原生观感，只把滚动条换成 Fusion 绘制。

为什么需要它
------------
Windows 11 的 ``QWindows11Style`` **不自己绘制滚动条**——它把
``CE_ScrollBarSubControl`` 等委托给 vista 风格，于是 ``QScrollArea``
（设置对话框的滚动区就是它）会渲染出**经典 Win32 滚动条**：顶部/底部
方块三角箭头按钮 + 宽灰滑块。用户明确要求去掉这种样式。

而直接 ``app.setStyle("Fusion")`` 确实能根治，代价是**所有控件观感都
变成 Fusion**（按钮/复选框/下拉框全变扁平方角），不再是 1.5.0 的
Windows 原生样子——用户不接受。

所以本模块用 **QProxyStyle** 折中：

* 底风格 = 系统原生（``windows11``，取不到则回退 vista / Fusion）
* **只有滚动条的绘制**委托给 Fusion（它无箭头按钮、滑块细窄）
* 其余控件一律走原生绘制，外观与 1.5.0 完全一致

⚠️ **不要**再调 ``app.setStyleSheet()``：一旦挂上应用级样式表，Qt 会用
``QStyleSheetStyle`` 接管绘制，控件观感会再次偏离原生（这正是 1.6.0
初版「全局 QSS + Fusion」的副作用）。本模块只做 QProxyStyle，不挂 QSS。

设计约束
--------
* 绝不设任何全局背景色（``QWidget`` / ``QMainWindow`` / ``QDialog``）：
  云母（Acrylic）依赖窗口自身的 alpha 表面，全局不透明背景会把半透明
  效果洗成实色。
* 窗口动画等 Win11 平台行为必须由**原生风格**提供（Fusion 不实现
  DWM 材质与窗口动画），这也是必须保留原生底风格的另一个原因。
"""

from __future__ import annotations

from gui._qt_compat import QT_VERSION

# 绑定由 utils.qt_binding 统一选定（PySide6 优先 → PyQt6 → PyQt5），
# 这里不再写死任何绑定名：三个绑定的 QProxyStyle/QStyle/QStyleFactory
# 都在同一个子模块里，取法完全一致。
from utils.qt_binding import qt_widgets as _qw

QProxyStyle = _qw.QProxyStyle
QStyle = _qw.QStyle
QStyleFactory = _qw.QStyleFactory

__all__ = [
    "FUSION_STYLE_NAME",
    "ScrollBarOnlyProxyStyle",
    "apply_global_style",
]

#: 滚动条绘制所用的风格名（Fusion 是唯一自带无箭头滚动条的内置风格）
FUSION_STYLE_NAME = "Fusion"

#: 候选的**原生**底风格（按优先级）
_NATIVE_STYLE_NAMES = ("windows11", "windowsvista")


def _enum_value(ns_name, member):
    """取 QStyle 下某个枚举成员的兼容值（PyQt6 走子枚举命名空间，PyQt5 走顶层）。

    PyQt6：``QStyle.ControlElement.CE_ScrollBarSlider``
    PyQt5：``QStyle.CE_ScrollBarSlider``
    """
    holder = getattr(QStyle, ns_name, None)
    if holder is not None:
        value = getattr(holder, member, None)
        if value is not None:
            return value
    return getattr(QStyle, member, None)


def _scrollbar_elements():
    """需要**交给 Fusion 绘制**的滚动条 ControlElement 集合（滑块 + 箭头）。

    ⚠️ 只放这三项：``CE_ScrollBarSlider`` / ``CE_ScrollBarAddLine`` /
    ``CE_ScrollBarSubLine``。轨道页（AddPage/SubPage）**不在这里**——
    它们要走"不绘制"分支，见 :func:`_scrollbar_page_elements`。

    （``CE_ScrollBarSubControl`` 在 Qt 6 已不存在，取值返回 None 被跳过。）
    """
    names = ("CE_ScrollBarSubControl", "CE_ScrollBarSlider",
             "CE_ScrollBarAddLine", "CE_ScrollBarSubLine")
    return {v for v in (_enum_value("ControlElement", n) for n in names)
            if v is not None}


def _scrollbar_page_elements():
    """滚动条**轨道页**元素：``CE_ScrollBarAddPage`` / ``CE_ScrollBarSubPage``。

    ⚠️ **这是 Qt 6 的关键点**：Qt 5 里轨道底由 ``PE_ScrollBarGroove``（primitive）
    绘制，而 **Qt 6 已移除该 primitive**，轨道底改由这两个 **ControlElement**
    绘制。若不在 ``drawControl`` 里拦掉它们，轨道仍会走原生/ Fusion 绘制 →
    用户看到的「旧样式」和那条与内容背景不一致的灰色轨道带就是这么来的。
    """
    names = ("CE_ScrollBarAddPage", "CE_ScrollBarSubPage")
    return {v for v in (_enum_value("ControlElement", n) for n in names)
            if v is not None}


def _scrollbar_metrics():
    """需要**改用 Fusion 尺寸**的滚动条 PixelMetric 集合。

    只委托 ``drawControl`` 是不够的：proxy 的 ``baseStyle`` 是系统原生，
    ``pixelMetric(PM_ScrollBarExtent)`` 仍返回**原生窄滑块**的宽度，
    Fusion 只能按这个尺寸去画 → 看起来几乎没变。
    把尺寸也交给 Fusion，Fusion 的观感才真正生效。
    """
    names = ("PM_ScrollBarExtent", "PM_ScrollBarSliderThickness")
    return {v for v in (_enum_value("PixelMetric", n) for n in names)
            if v is not None}


def _scrollbar_groove_element():
    """滚动条**轨道底**对应的 primitive 元素（Qt 5 有效，Qt 6 返回 None）。

    PyQt6 用 ``QStyle.PrimitiveElement.PE_ScrollBarGroove``，
    PyQt5 用 ``QStyle.PE_ScrollBarGroove``。

    Returns:
        元素枚举值；两边都没有时返回 None。
        ⚠️ **Qt 6 返回 None 是正常的**（该 primitive 已被移除），Qt 6 的轨道底
        抑制靠 :func:`_scrollbar_page_elements` + ``drawControl`` 实现，
        不是靠这里。保留本函数只为 Qt 5（C 版冻结）分支仍生效。
    """
    return _enum_value("PrimitiveElement", "PE_ScrollBarGroove")


class ScrollBarOnlyProxyStyle(QProxyStyle):
    """保留系统原生观感，**仅滚动条**用 Fusion 绘制。

    * 底风格 = 系统原生（``windows11``，取不到回退 vista / Fusion）；
    * ``drawControl`` 遇到滚动条相关元素时委托给 Fusion 实例；
    * 其余元素（按钮、复选框、下拉框、边框……）一律走原生绘制。

    这样既去掉了经典 Win32 滚动条的方块箭头，又让全部控件保持 1.5.0
    的 Windows 原生观感。
    """

    def __init__(self, base_style=None):
        super().__init__()
        base = base_style
        if base is None:
            for name in _NATIVE_STYLE_NAMES:
                base = QStyleFactory.create(name)
                if base is not None:
                    break
        if base is None:
            base = QStyleFactory.create(FUSION_STYLE_NAME)
        self.setBaseStyle(base)
        self._fusion = QStyleFactory.create(FUSION_STYLE_NAME)
        if self._fusion is None:
            self._fusion = self.baseStyle()
        self._scrollbar_elements = _scrollbar_elements()
        self._scrollbar_page_elements = _scrollbar_page_elements()
        self._scrollbar_metrics = _scrollbar_metrics()
        self._groove_element = _scrollbar_groove_element()

    def drawControl(self, element, option, painter, widget=None):
        """滚动条：轨道页**不绘制**，滑块与箭头交给 Fusion，其余走原生。

        顺序很重要——必须先判轨道页（"不绘制"），再判滑块/箭头（"委托"）。
        """
        # ① 轨道页不绘制：轨道完全透明、融进窗口背景，消除割裂色带。
        #    ⚠️ Qt 6 的轨道底就是由这两个元素绘制的（Qt 5 的 PE_ScrollBarGroove
        #    在 Qt 6 已移除），漏掉这一步 = 轨道仍按原生样式画出来。
        if element in self._scrollbar_page_elements:
            return None
        # ② 滑块与箭头交给 Fusion（无方块箭头、滑块细净）
        try:
            if element in self._scrollbar_elements:
                return self._fusion.drawControl(element, option, painter,
                                                widget)
        except Exception:  # noqa: BLE001 - 委托失败退回原生绘制
            pass
        return super().drawControl(element, option, painter, widget)

    def pixelMetric(self, metric, option=None, widget=None):
        """滚动条尺寸类 metric 改用 Fusion 的值。

        为什么必须覆写：只委托 ``drawControl`` 时，proxy 的 ``baseStyle`` 是系统
        原生，``pixelMetric(PM_ScrollBarExtent)`` 仍返回**原生窄滑块**宽度，
        Fusion 只能按原生尺寸去画 → 视觉上几乎没变化。尺寸归 Fusion 后，
        Fusion 的观感才真正生效。

        其余 metric 一律走原生（按钮尺寸、图标间距等保持 Windows 原生观感）。
        """
        if metric in self._scrollbar_metrics:
            try:
                return self._fusion.pixelMetric(metric, option, widget)
            except Exception:  # noqa: BLE001 - 委托失败退回原生
                pass
        return super().pixelMetric(metric, option, widget)

    def drawPrimitive(self, element, option, painter, widget=None):
        """抑制滚动条**轨道底（groove）**的绘制。

        为什么：Fusion 的滚动条会画一条**不透明的灰色 groove（轨道底）**，
        这条灰色带与窗口 / 内容背景色不同 → 在滚动条与文档内容之间形成
        一道明显的浅色**竖向缝隙 / 色块分界**，观感「割裂」。

        这里让 groove **不绘制**（轨道透明、融进背景），滑块与箭头照旧
        由 Fusion 绘制。其余 primitive 一律走原生。
        """
        if self._groove_element is not None and element == self._groove_element:
            # 不画轨道底：返回 None 表示「本元素不绘制」
            return None
        return super().drawPrimitive(element, option, painter, widget)


def apply_global_style(app) -> bool:
    """给 ``QApplication`` 换上「原生观感 + Fusion 滚动条」的组合样式。

    必须在**创建任何控件之前**调用（控件已创建时再换风格会让绘制细节与
    Windows 原生混用，出现「半原生半 Fusion」的观感）。

    Args:
        app: 已创建的 :class:`QApplication`（传 None 时返回 False）。

    Returns:
        bool: True 表示样式已成功套用；False 表示失败（调用方应继续使用
        原风格，绝不因此中断启动）。
    """
    if app is None:
        return False
    try:
        app.setStyle(ScrollBarOnlyProxyStyle())
        return True
    except Exception:  # noqa: BLE001 - 换风格失败不影响启动
        return False

