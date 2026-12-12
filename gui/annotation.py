# -*- coding: utf-8 -*-
"""放映批注：透明绘制层 + 批注工具条。

设计要点
--------
* ``AnnotationLayer`` 是 ``PDFGraphicsView``（放映复用的渲染视图）视口的子控件，
  以完全透明背景覆盖在页面之上，自身不持有任何页面像素，只画用户笔画。
* 笔画以 **场景坐标** 存储（输入时用 ``renderer.mapToScene`` 转换、绘制时用
  ``renderer.mapFromScene`` 还原），因此与页面内容锚定：窗口缩放、设备像素比、
  甚至放映内缩放都不会让批注"跑偏"。
* 鼠标与手写笔（tablet / 触控笔）均可绘制；**手指触摸不在本层处理**，交由底层
  渲染器的触摸逻辑做平移 / 缩放，避免与已修复的触屏交互冲突，也形成
  "手指导航、笔 / 鼠标批注"的自然分工。
* 本模块仅依赖 ``gui._qt_compat``，保持 PyQt5 / PyQt6 双兼容（与项目其余部分一致）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from gui._qt_compat import (
    QColor,
    QEvent,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPainter,
    QPainterPath,
    QPen,
    QPointF,
    QPolygonF,
    QSizePolicy,
    QPushButton,
    Qt,
    QWidget,
    event_pos,
    pyqtSignal,
)
from gui._qt_compat import tablet_is_eraser
from gui._qt_compat import QCursor, QPixmap

# ── 笔宽常量（逻辑像素，绘制时直接映射到场景坐标）──
PEN_WIDTH = 3.0
HIGHLIGHTER_WIDTH = 16.0
# 橡皮擦命中半径（视口像素空间）
ERASER_RADIUS = 16.0

# 批注调色板
ANNOTATION_COLORS = [
    QColor(255, 69, 0),     # 橙红
    QColor(255, 214, 0),    # 黄
    QColor(0, 170, 64),     # 绿
    QColor(0, 120, 255),    # 蓝
    QColor(255, 255, 255),  # 白
    QColor(25, 25, 28),     # 近黑
]

# ── 笔形光标（自绘）────────────────────────────────────────────
#
# Qt 没有内置「笔」光标，批注时用十字（CrossCursor）会让用户误以为是
# 框选 / 精确取点，而不是「落笔写字」。这里自绘一支斜握的笔：
#   * 笔杆从左下（笔尖）向右上（笔尾）；
#   * 笔尖是实心深色三角，位于左下角；
#   * hot spot 精确落在**笔尖**（落笔点），这样光标位置 == 笔画起点。
#
# QCursor 必须被 Python 引用才不会析构 → 用模块级变量保活**一个**实例，
# 避免每次 set_active 都新建（会闪烁 + 反复分配）。
_PEN_CURSOR_SIZE = 24
#: 笔尖坐标（hot spot）：左下角内侧一点，落在笔画起笔处
_PEN_TIP_X = 5
_PEN_TIP_Y = 18

#: 模块级缓存的笔形光标（保活，避免析构导致光标变回默认）
_PEN_CURSOR: Optional[QCursor] = None


def _make_pen_cursor() -> QCursor:
    """自绘一支斜握的笔，返回以**笔尖**为 hot spot 的 QCursor。

    画法（24×24，笔尖在左下、笔尾在右上）：
      * 笔尖：实心深色三角，顶点在笔尖坐标；
      * 笔杆：深色半透明细长四边形 + 一条浅色高光边（立体感）；
      * 笔尾：一个小圆角帽。

    Returns:
        QCursor: 笔形光标（hot spot 落在笔尖）。
    """
    size = _PEN_CURSOR_SIZE
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    try:
        # 抗锯齿：没有它，斜边会出现明显锯齿（毛边），与「毛边」问题同源
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        tip_x, tip_y = _PEN_TIP_X, _PEN_TIP_Y
        # 笔尾（右上角）
        tail_x, tail_y = size - 4, 4

        # 笔杆：沿笔尖→笔尾方向的细长四边形
        shaft = QPainterPath()
        shaft.moveTo(tip_x + 1.2, tip_y - 1.2)
        shaft.lineTo(tail_x - 2.6, tail_y + 1.4)
        shaft.lineTo(tail_x + 0.6, tail_y + 3.4)
        shaft.lineTo(tip_x + 3.4, tip_y + 0.4)
        shaft.closeSubpath()
        painter.fillPath(shaft, QColor(38, 38, 44, 205))

        # 笔杆高光（一条更亮的窄条，增加圆柱体感）
        highlight = QPainterPath()
        highlight.moveTo(tip_x + 2.0, tip_y - 1.6)
        highlight.lineTo(tail_x - 2.0, tail_y + 0.9)
        painter.setPen(QPen(QColor(255, 255, 255, 120), 1.1))
        painter.drawPath(highlight)

        # 笔尖：实心深色三角，顶点正好落在 hot spot
        nib = QPainterPath()
        nib.moveTo(tip_x, tip_y)
        nib.lineTo(tip_x + 4.6, tip_y - 1.4)
        nib.lineTo(tip_x + 1.8, tip_y + 3.4)
        nib.closeSubpath()
        painter.fillPath(nib, QColor(16, 16, 20, 235))

        # 笔尾帽
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(72, 72, 80, 215))
        painter.drawRoundedRect(tail_x - 1, tail_y - 1, 5, 5, 2, 2)
    finally:
        painter.end()

    # hot spot 落在笔尖（落笔点）
    return QCursor(pixmap, _PEN_TIP_X, _PEN_TIP_Y)


def _pen_cursor() -> QCursor:
    """返回（并缓存）笔形光标实例。"""
    global _PEN_CURSOR
    if _PEN_CURSOR is None:
        _PEN_CURSOR = _make_pen_cursor()
    return _PEN_CURSOR


@dataclass
class Stroke:
    """一条批注笔画（场景坐标点序列）。"""

    color: QColor
    width: float
    tool: str = "pen"  # "pen" | "highlighter"
    points: List[QPointF] = field(default_factory=list)


class AnnotationLayer(QWidget):
    """覆盖在渲染视图视口之上的透明批注绘制层。

    作为 ``renderer.viewport()`` 的子控件存在，几何与视口完全重合，因此
    本层局部坐标 == 视口坐标，可直接与渲染器做 ``mapToScene`` / ``mapFromScene``。
    """

    def __init__(self, renderer, parent=None):
        # parent 应为 renderer.viewport()
        super().__init__(parent)
        self.renderer = renderer

        self.setObjectName("annotationLayer")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # 默认关闭批注：本层对鼠标透明，事件穿透到渲染视图（可平移 / 缩放）。
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setCursor(Qt.CursorShape.ArrowCursor)

        self.strokes: Dict[int, List[Stroke]] = {}
        self.page_index: int = 0
        self.active: bool = False
        self.tool: str = "pen"  # "pen" | "highlighter" | "eraser"
        self.color: QColor = ANNOTATION_COLORS[0]
        self.pen_width: float = PEN_WIDTH

        self._drawing: bool = False
        self._current: Optional[Stroke] = None

    # ── 外部接口 ──

    def set_active(self, on: bool) -> None:
        """开关批注模式。

        开启时本层开始接收鼠标 / 笔事件（不再透明穿透）；关闭时恢复透明，
        事件交回渲染视图，但已绘制的批注仍可见（放映讲解时能看到标注）。

        光标：批注（画笔 / 荧光笔）激活时用**自绘的笔形光标**（hot spot
        落在笔尖 = 落笔点）；橡皮工具与未激活时用普通箭头。
        """
        self.active = on
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, not on)
        self._refresh_cursor()
        self._drawing = False
        self._current = None
        self.update()

    def _refresh_cursor(self) -> None:
        """按当前激活状态与工具刷新光标形状。"""
        try:
            if self.active and self.tool in ("pen", "highlighter"):
                self.setCursor(_pen_cursor())
            else:
                # 橡皮（擦除）与未激活：普通箭头
                self.setCursor(Qt.CursorShape.ArrowCursor)
        except Exception:  # noqa: BLE001 - 光标失败不该影响批注功能
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_tool(self, tool: str) -> None:
        if tool in ("pen", "highlighter", "eraser"):
            self.tool = tool
            # 工具切换时同步默认笔宽，避免调用方忘记设置导致笔宽错位
            if tool == "pen":
                self.pen_width = PEN_WIDTH
            elif tool == "highlighter":
                self.pen_width = HIGHLIGHTER_WIDTH
            # 换工具时光标要跟着变（画笔 → 笔形；→ 橡皮 → 箭头）
            self._refresh_cursor()
            self.update()

    def set_color(self, color: QColor) -> None:
        self.color = QColor(color)

    def set_width(self, width: float) -> None:
        self.pen_width = float(width)

    def set_page(self, index: int) -> None:
        """翻页时切换当前页（笔画按页分别保存，已自动随页保留）。"""
        self.page_index = max(0, int(index))
        self._drawing = False
        self._current = None
        self.update()

    def undo(self) -> None:
        lst = self.strokes.get(self.page_index)
        if lst:
            lst.pop()
            self.update()

    def clear_page(self) -> None:
        if self.page_index in self.strokes:
            del self.strokes[self.page_index]
            self.update()

    def clear_all(self) -> None:
        if self.strokes:
            self.strokes.clear()
            self.update()

    def has_annotations(self) -> bool:
        return any(bool(v) for v in self.strokes.values())

    def sync_geometry(self) -> None:
        """让本层几何与渲染视图视口完全重合。"""
        vp = self.renderer.viewport()
        if vp is not None:
            self.setGeometry(0, 0, vp.width(), vp.height())
            self.update()

    # ── 绘制 ──

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        super().paintEvent(event)
        strokes = self.strokes.get(self.page_index)
        if not strokes:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for stroke in strokes:
            pts = stroke.points
            if not pts:
                continue
            poly = QPolygonF()
            for sp in pts:
                lp = self.renderer.mapFromScene(sp)  # 视口坐标 == 本层局部坐标
                poly.append(QPointF(lp.x(), lp.y()))
            is_hl = stroke.tool == "highlighter"
            pen = QPen(
                stroke.color,
                stroke.width,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            if is_hl:
                c = stroke.color
                pen.setColor(QColor(c.red(), c.green(), c.blue(), 90))
            painter.setPen(pen)
            if len(poly) == 1:
                # 单点：画一个实心圆点保证可见
                r = max(stroke.width / 2.0, 1.5)
                painter.setBrush(stroke.color)
                if is_hl:
                    painter.setBrush(QColor(stroke.color.red(),
                                            stroke.color.green(),
                                            stroke.color.blue(), 90))
                painter.drawEllipse(poly[0], r, r)
                painter.setBrush(Qt.BrushStyle.NoBrush)
            else:
                painter.drawPolyline(poly)
        painter.end()

    # ── 输入：鼠标 ──

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self.active:
            return
        self._handle_press(event_pos(event))
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self.active:
            return
        self._handle_move(event_pos(event))
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if not self.active:
            return
        self._handle_release()
        event.accept()

    # ── 输入：手写笔（tablet）──
    # 关闭批注时主动 ignore()，让事件上溯到渲染视图（父对象）由其处理平移 / 选择。

    def tabletEvent(self, event) -> None:  # noqa: N802
        if not self.active:
            event.ignore()
            return
        et = event.type()
        if et == QEvent.Type.TabletPress:
            if tablet_is_eraser(event):
                self._handle_erase(event_pos(event))
            else:
                self._handle_press(event_pos(event))
            event.accept()
        elif et == QEvent.Type.TabletMove:
            if self.tool == "eraser" or tablet_is_eraser(event):
                self._handle_erase(event_pos(event))
            else:
                self._handle_move(event_pos(event))
            event.accept()
        elif et == QEvent.Type.TabletRelease:
            self._handle_release()
            event.accept()
        else:
            event.ignore()

    # ── 笔画核心逻辑 ──

    def _handle_press(self, qpoint) -> None:
        if self.tool == "eraser":
            self._handle_erase(qpoint)
            self._drawing = False
            return
        self._drawing = True
        self._current = Stroke(
            color=QColor(self.color),
            width=self.pen_width,
            tool=self.tool,
        )
        self._current.points.append(self.renderer.mapToScene(qpoint))
        self.update()

    def _handle_move(self, qpoint) -> None:
        if self.tool == "eraser":
            self._handle_erase(qpoint)
            return
        if not self._drawing or self._current is None:
            return
        scene_pt = self.renderer.mapToScene(qpoint)
        last = self._current.points[-1]
        # 小于 1 个场景单位的位移不记录，避免点过密
        if (scene_pt - last).manhattanLength() >= 1.0:
            self._current.points.append(scene_pt)
            self.update()

    def _handle_release(self) -> None:
        if self._current is not None and len(self._current.points) >= 1:
            self.strokes.setdefault(self.page_index, []).append(self._current)
        self._current = None
        self._drawing = False
        self.update()

    def _handle_erase(self, qpoint) -> None:
        radius = ERASER_RADIUS
        changed = False
        keep: List[Stroke] = []
        for stroke in self.strokes.get(self.page_index, []):
            if self._stroke_hit(stroke, qpoint, radius):
                changed = True
                continue
            keep.append(stroke)
        if changed:
            self.strokes[self.page_index] = keep
            self.update()

    def _stroke_hit(self, stroke: Stroke, qpoint, radius: float) -> bool:
        """判断笔画在视口像素空间内是否距 qpoint 小于 radius。"""
        screen = [self.renderer.mapFromScene(sp) for sp in stroke.points]
        pts_screen = [QPointF(p.x(), p.y()) for p in screen]
        if len(pts_screen) == 1:
            return (pts_screen[0] - QPointF(qpoint.x(), qpoint.y())).manhattanLength() <= radius
        for i in range(len(pts_screen) - 1):
            a, b = pts_screen[i], pts_screen[i + 1]
            if _seg_dist(a, b, QPointF(qpoint.x(), qpoint.y())) <= radius:
                return True
        return False


def _seg_dist(a: QPointF, b: QPointF, p: QPointF) -> float:
    """点 p 到线段 ab 的最近距离。"""
    abx, aby = b.x() - a.x(), b.y() - a.y()
    apx, apy = p.x() - a.x(), p.y() - a.y()
    denom = abx * abx + aby * aby
    if denom == 0:
        return (p - a).manhattanLength()
    t = max(0.0, min(1.0, (apx * abx + apy * aby) / denom))
    proj = QPointF(a.x() + t * abx, a.y() + t * aby)
    return (p - proj).manhattanLength()


class AnnotationToolbar(QFrame):
    """批注模式开启时出现在屏幕顶部的工具调色板（自动显隐由控制器调度）。"""

    tool_selected = pyqtSignal(str)        # "pen" | "highlighter" | "eraser"
    color_selected = pyqtSignal(QColor)
    undo_requested = pyqtSignal()
    clear_page_requested = pyqtSignal()
    clear_all_requested = pyqtSignal()
    close_requested = pyqtSignal()

    STYLE = """
        QFrame#annotationToolbar {
            /* 背景 / 边框 / 圆角由 paintEvent 自绘（QSS 的半透明圆角矩形
               边缘没有抗锯齿，叠在深色文档上会出现明显毛边）。
               这里必须保持背景透明，否则 QSS 画的背景会盖住自绘背景。 */
            background: transparent;
            border: none;
        }
        QFrame#annotationToolbar QPushButton {
            color: #f2f2f2;
            background-color: transparent;
            border: 1px solid rgba(255, 255, 255, 35);
            border-radius: 6px;
            padding: 6px 12px;
            font-size: 13px;
        }
        QFrame#annotationToolbar QPushButton:hover {
            background-color: rgba(255, 255, 255, 45);
        }
        QFrame#annotationToolbar QPushButton:checked {
            background-color: rgba(90, 150, 255, 110);
            border-color: rgba(255, 255, 255, 120);
        }
        QFrame#annotationToolbar QLabel#annotSeparator {
            color: rgba(255, 255, 255, 60);
            font-size: 13px;
            padding: 0 2px;
        }
    """

    #: 自绘背景的配色（与旧 QSS 保持一致）
    BG_COLOR = QColor(28, 28, 30, 188)
    BORDER_COLOR = QColor(255, 255, 255, 45)
    BORDER_RADIUS = 9.0

    #: 停靠模式：``"top"`` = 停靠在文档标签页栏下方；``"free"`` = 自由拖动
    DOCK_TOP = "top"
    DOCK_FREE = "free"

    #: 拖动阈值（像素）：超过才算拖动，否则视为点击
    DRAG_THRESHOLD = 4

    #: 吸附回顶部的判定：工具栏顶边距窗口顶边小于该值即视为「拖到顶部」
    SNAP_TOP_DISTANCE = 120

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("annotationToolbar")
        # 不再设 WA_StyledBackground：背景改为 paintEvent 自绘（QSS 的半透明
        # 圆角矩形边缘无抗锯齿 → 毛边）。设了它反而会让 QSS 接管背景绘制。
        self.setStyleSheet(self.STYLE)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

        self._color_buttons: List[QPushButton] = []
        self.pen_button: Optional[QPushButton] = None
        self.highlighter_button: Optional[QPushButton] = None
        self.eraser_button: Optional[QPushButton] = None

        # ── 拖动 / 停靠状态 ──
        #: 停靠模式（"top" = 跟随标签页栏；"free" = 自由拖动）
        self.dock_mode: str = self.DOCK_TOP
        self._drag_active: bool = False
        self._drag_moved: bool = False
        self._drag_offset = QPointF()
        self._drag_start_pos = QPointF()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(6)

        self.close_button = self._make_button("退出批注", "关闭批注模式 (A)")
        self.close_button.clicked.connect(self.close_requested.emit)
        layout.addWidget(self.close_button)

        layout.addWidget(self._make_separator())

        self.pen_button = self._make_toggle("画笔", "画笔 (B)")
        self.pen_button.clicked.connect(lambda: self.tool_selected.emit("pen"))
        layout.addWidget(self.pen_button)

        self.highlighter_button = self._make_toggle("荧光笔", "荧光笔 (H)")
        self.highlighter_button.clicked.connect(
            lambda: self.tool_selected.emit("highlighter"))
        layout.addWidget(self.highlighter_button)

        self.eraser_button = self._make_toggle("橡皮", "橡皮 (E)")
        self.eraser_button.clicked.connect(
            lambda: self.tool_selected.emit("eraser"))
        layout.addWidget(self.eraser_button)

        layout.addWidget(self._make_separator())

        # 调色板
        for c in ANNOTATION_COLORS:
            btn = QPushButton(self)
            btn.setFixedSize(22, 22)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setStyleSheet(
                "border: 1px solid rgba(255,255,255,55); "
                "border-radius: 4px; background-color: %s;" % c.name())
            btn.setProperty("swatchColorName", c.name())
            btn.clicked.connect(
                lambda _checked=False, col=c: self.color_selected.emit(col))
            self._color_buttons.append(btn)
            layout.addWidget(btn)

        layout.addWidget(self._make_separator())

        undo_btn = self._make_button("撤销", "撤销上一笔 (Z)")
        undo_btn.clicked.connect(self.undo_requested.emit)
        layout.addWidget(undo_btn)

        clear_page_btn = self._make_button("清除本页", "清除当前页批注 (X)")
        clear_page_btn.clicked.connect(self.clear_page_requested.emit)
        layout.addWidget(clear_page_btn)

        clear_all_btn = self._make_button("清除全部", "清除所有页批注")
        clear_all_btn.clicked.connect(self.clear_all_requested.emit)
        layout.addWidget(clear_all_btn)

    # ── 绘制（自绘背景，抗锯齿）──

    def paintEvent(self, event) -> None:
        """自绘半透明圆角背景（抗锯齿），再让子控件正常绘制。

        为什么不用 QSS 画背景：QSS 的 ``border-radius`` + 半透明
        ``background-color`` 边缘**没有抗锯齿**（Qt 的 QSS 矩形是硬边），
        叠在深色文档上就是一圈明显的「毛边 / 锯齿」。用 QPainterPath 画
        圆角矩形并开启 Antialiasing 后，边缘是平滑过渡的。
        """
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = self.rect().adjusted(0, 0, -1, -1)
            path = QPainterPath()
            path.addRoundedRect(rect, self.BORDER_RADIUS, self.BORDER_RADIUS)
            painter.fillPath(path, self.BG_COLOR)
            painter.setPen(QPen(self.BORDER_COLOR, 1.0))
            painter.drawPath(path)
        finally:
            painter.end()
        # 子控件（按钮 / 分隔线）在背景之上绘制
        super().paintEvent(event)

    # ── 构建辅助 ──

    def _make_button(self, text: str, tooltip: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setToolTip(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def _make_toggle(self, text: str, tooltip: str) -> QPushButton:
        button = self._make_button(text, tooltip)
        button.setCheckable(True)
        return button

    def _make_separator(self) -> QLabel:
        separator = QLabel("|", self)
        separator.setObjectName("annotSeparator")
        return separator

    # ── 状态同步 ──

    def set_current_tool(self, tool: str) -> None:
        """高亮当前选中的工具按钮（阻断信号避免回环）。"""
        for btn, name in ((self.pen_button, "pen"),
                           (self.highlighter_button, "highlighter"),
                           (self.eraser_button, "eraser")):
            if btn is None:
                continue
            btn.blockSignals(True)
            btn.setChecked(name == tool)
            btn.blockSignals(False)

    def set_current_color(self, color: QColor) -> None:
        """高亮当前选中的颜色（用白色边框标识）。"""
        name = color.name()
        for btn in self._color_buttons:
            btn.blockSignals(True)
            if btn.property("swatchColorName") == name:
                btn.setStyleSheet(
                    "border: 2px solid #ffffff; border-radius: 4px; "
                    "background-color: %s;" % name)
            else:
                btn.setStyleSheet(
                    "border: 1px solid rgba(255,255,255,55); "
                    "border-radius: 4px; background-color: %s;"
                    % (btn.property("swatchColorName") or name))
            btn.blockSignals(False)

    # ── 拖动（可拖走 + 顶部吸附）─────────────────────────────

    def _is_on_button(self, pos) -> bool:
        """判断按下的位置是否落在**按钮 / 色块**上（这类点击不能当拖动）。

        颜色按钮是 ``QPushButton`` 子控件（还带自定义样式），分隔线是
        ``QLabel``；按在这些控件上时如果启动拖动，会把按钮点击吞掉。
        """
        try:
            child = self.childAt(pos)
        except Exception:  # noqa: BLE001
            return False
        if child is None or child is self:
            return False
        return isinstance(child, (QPushButton, QLabel))

    def mousePressEvent(self, event) -> None:
        """按下：记录起点（仅在工具栏空白处才可能拖动）。"""
        try:
            pos = event_pos(event)
            if event.button() != Qt.MouseButton.LeftButton:
                super().mousePressEvent(event)
                return
            if self._is_on_button(pos):
                # 按钮 / 色块：交给 Qt 正常处理点击，不启动拖动
                self._drag_active = False
                super().mousePressEvent(event)
                return
            self._drag_active = True
            self._drag_moved = False
            self._drag_start_pos = QPointF(pos)
            self._drag_offset = QPointF(pos.x() - self.x(), pos.y() - self.y())
        except Exception:  # noqa: BLE001
            self._drag_active = False
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        """移动：超过阈值才判定为拖动（否则是手抖，点击不能丢）。"""
        if not self._drag_active:
            super().mouseMoveEvent(event)
            return
        try:
            pos = event_pos(event)
            dx = pos.x() - self._drag_start_pos.x()
            dy = pos.y() - self._drag_start_pos.y()
            if not self._drag_moved and (abs(dx) >= self.DRAG_THRESHOLD
                                         or abs(dy) >= self.DRAG_THRESHOLD):
                self._drag_moved = True
            if not self._drag_moved:
                return
            self.move(int(pos.x() - self._drag_offset.x()),
                      int(pos.y() - self._drag_offset.y()))
            self.raise_()
        except Exception:  # noqa: BLE001
            pass

    def mouseReleaseEvent(self, event) -> None:
        """松开：结束拖动；拖到顶部区域则吸附回停靠位置。"""
        try:
            was_dragging = self._drag_active and self._drag_moved
            self._drag_active = False
            self._drag_moved = False
            if was_dragging:
                self._maybe_snap_to_top()
                return
            super().mouseReleaseEvent(event)
        except Exception:  # noqa: BLE001
            pass

    def _maybe_snap_to_top(self) -> None:
        """拖到窗口顶部区域 → 吸附回停靠位置（``dock_mode`` 置回 ``"top"``）。

        判定：工具栏顶边距**主窗口**顶边 < ``SNAP_TOP_DISTANCE``（120px）。
        """
        try:
            window = self.window()
            if window is None:
                return
            top_in_window = self.mapTo(window, QPointF(0, 0)).y()
        except Exception:  # noqa: BLE001
            return
        if top_in_window < self.SNAP_TOP_DISTANCE:
            self.dock_mode = self.DOCK_TOP
            self._request_dock_top()
        else:
            self.dock_mode = self.DOCK_FREE

    def _request_dock_top(self) -> None:
        """请求主窗口把工具栏重新停靠到标签页栏下方。

        主窗口通过 ``_sync_annotation_toolbar_geometry()`` 实现停靠；这里
        找不到主窗口时静默跳过（下次几何同步会自己纠正）。
        """
        window = self.window()
        if window is None:
            return
        sync = getattr(window, "_sync_annotation_toolbar_geometry", None)
        if callable(sync):
            try:
                sync()
            except Exception:  # noqa: BLE001
                pass

    def clamp_into_window(self) -> None:
        """自由拖动模式下被窗口裁剪时，把工具栏夹回可视范围。"""
        if self.dock_mode != self.DOCK_FREE:
            return
        try:
            window = self.window()
            if window is None:
                return
            area = window.rect()
            w, h = self.width(), self.height()
            x = min(max(self.x(), area.left()), area.right() - w)
            y = min(max(self.y(), area.top()), area.bottom() - h)
            if x != self.x() or y != self.y():
                self.move(int(x), int(y))
        except Exception:  # noqa: BLE001
            pass
