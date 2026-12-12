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

if QT_VERSION == 5:  # pragma: no cover - C 版冻结，仅为双兼容保留
    from PyQt5.QtWidgets import QProxyStyle, QStyle, QStyleFactory
else:
    from PyQt6.QtWidgets import QProxyStyle, QStyle, QStyleFactory

__all__ = [
    "FUSION_STYLE_NAME",
    "ScrollBarOnlyProxyStyle",
    "apply_global_style",
]

#: 滚动条绘制所用的风格名（Fusion 是唯一自带无箭头滚动条的内置风格）
FUSION_STYLE_NAME = "Fusion"

#: 候选的**原生**底风格（按优先级）
_NATIVE_STYLE_NAMES = ("windows11", "windowsvista")


def _scrollbar_elements():
    """需要交给 Fusion 绘制的滚动条 ControlElement 集合。

    PyQt6 用 ``QStyle.ControlElement``，PyQt5 用 ``QStyle.CE_*``；
    这里做兼容取值，两种风味都能跑。
    """
    names = ("CE_ScrollBarSubControl", "CE_ScrollBarSlider",
             "CE_ScrollBarAddLine", "CE_ScrollBarSubLine")
    out = set()
    for name in names:
        # PyQt6: QStyle.ControlElement.CE_xxx
        holder = getattr(QStyle, "ControlElement", None)
        if holder is not None:
            value = getattr(holder, name, None)
            if value is not None:
                out.add(value)
                continue
        # PyQt5: QStyle.CE_xxx
        value = getattr(QStyle, name, None)
        if value is not None:
            out.add(value)
    return out


def _scrollbar_groove_element():
    """滚动条**轨道**（groove）对应的绘制元素。

    PyQt6 用 ``QStyle.PrimitiveElement.PE_ScrollBarGroove``，
    PyQt5 用 ``QStyle.PE_ScrollBarGroove``；照 ``_scrollbar_elements()``
    的兼容模式取值。

    Returns:
        元素枚举值；两个命名空间都没有时返回 None（表示该平台不支持，
        此时无需抑制 —— 不绘制 groove 本来就是「不调用」的默认行为）。
    """
    holder = getattr(QStyle, "PrimitiveElement", None)
    if holder is not None:
        value = getattr(holder, "PE_ScrollBarGroove", None)
        if value is not None:
            return value
    return getattr(QStyle, "PE_ScrollBarGroove", None)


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
        self._groove_element = _scrollbar_groove_element()

    def drawControl(self, element, option, painter, widget=None):
        """滚动条相关元素交给 Fusion 绘制，其余走原生。"""
        try:
            if element in self._scrollbar_elements:
                return self._fusion.drawControl(element, option, painter,
                                                widget)
        except Exception:  # noqa: BLE001 - 委托失败退回原生绘制
            pass
        return super().drawControl(element, option, painter, widget)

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

