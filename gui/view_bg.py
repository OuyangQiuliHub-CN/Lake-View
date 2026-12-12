#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档视图区背景透明（配合 Acrylic 材质）。

「查看视图背景模糊透明」开关的实现：让**滚动区视口**的背景变为透明，
这样窗口的 Acrylic 材质能从**页面以外的空白处**透出来。

注意：**页面自身**的背景（PDF 页面的白底、图片本身）不受影响——那部分由
渲染器绘制，与视口背景无关。

各渲染器的视图控件路径不同（PDF 是 QGraphicsView、图片是 QScrollArea、
Markdown 是 QTextBrowser、HTML 是 QWebEngineView），这里用探测式取值统一处理，
避免在每个渲染器里各写一份。
"""

from __future__ import annotations

from typing import Any, Optional

from gui._qt_compat import QColor, QPalette, Qt

__all__ = ["find_viewport", "set_viewport_transparent"]

#: 渲染器 → 视口的候选属性链（按顺序探测）
_VIEWPORT_PATHS = (
    ("view", "viewport"),        # PDF：QGraphicsView
    ("_scroll", "viewport"),     # 图片：QScrollArea
    ("_text_edit",),             # Markdown / TXT：QTextBrowser 自身
    ("_view",),                  # HTML：QWebEngineView 自身
)


def find_viewport(renderer: Any) -> Optional[Any]:
    """从一个渲染器对象里找出可设置背景的视口控件。

    Args:
        renderer: 渲染器实例（PDFRenderer / ImageRenderer / …）。

    Returns:
        视口 QWidget，找不到时返回 None。
    """
    if renderer is None:
        return None
    for path in _VIEWPORT_PATHS:
        node = renderer
        try:
            for attr in path:
                node = getattr(node, attr)
                if callable(node) and attr == "viewport":
                    node = node()
            if node is not None and hasattr(node, "setPalette"):
                return node
        except Exception:  # noqa: BLE001 - 路径不存在就试下一个
            continue
    return None


def set_viewport_transparent(viewport: Any, enabled: bool) -> bool:
    """设置视口背景是否透明。

    关闭透明时**恢复系统默认调色板**（而不是记一个「原色」），这样跟随
    系统深/浅色主题自动正确。

    Args:
        viewport: 视口控件。
        enabled: True = 背景透明（透出材质）；False = 恢复默认不透明。

    Returns:
        bool: 是否成功设置。
    """
    if viewport is None:
        return False
    try:
        if enabled:
            palette = viewport.palette()
            transparent = QColor(0, 0, 0, 0)
            palette.setColor(QPalette.ColorRole.Base, transparent)
            palette.setColor(QPalette.ColorRole.Window, transparent)
            viewport.setPalette(palette)
            viewport.setAutoFillBackground(False)
            viewport.setAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground, True)
        else:
            # 恢复不透明：
            # ⚠️ **绝不能** `setPalette(QPalette())` —— 默认构造的 QPalette
            #    所有角色都是**黑色**，会把视口背景直接染成纯黑（2026-12-12
            #    真实踩过：图片显示正常但周围一整片黑，误以为"图片没渲染"）。
            #    必须用应用/父控件的调色板，才能跟随主题回到正常底色。
            viewport.setAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground, False)
            viewport.setAutoFillBackground(True)
            palette = None
            try:
                from gui._qt_compat import QApplication
                if QApplication.instance() is not None:
                    palette = QApplication.palette()
            except Exception:  # noqa: BLE001
                palette = None
            if palette is None:
                parent = viewport.parentWidget()
                palette = parent.palette() if parent is not None else None
            if palette is not None:
                viewport.setPalette(palette)
        viewport.update()
        return True
    except Exception:  # noqa: BLE001 - 失败不影响主流程
        return False
