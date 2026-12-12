#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PDF渲染模块 - 基于PyMuPDF(fitz)的高质量PDF查看器

架构:
  RenderThread(QThread)    — 后台渲染页面为QPixmap
  PDFGraphicsView           — 自定义视图，支持手型拖拽、文本选择、滚轮缩放
  PDFRenderer(QWidget)      — 对外统一接口
"""

import os
import tempfile
import time
from collections import OrderedDict

# 注意：fitz(PyMuPDF) 故意不在模块顶层导入——它是启动耗时大户，
# 而启动时往往还没打开任何 PDF。改为在 open_file() 与渲染线程 run() 内懒加载，
# 只在真正打开文档时才付出加载代价，从而缩短程序冷启动时间。
# （lake_view.spec 的 hiddenimports 已含 ['fitz','pymupdf']，打包不受影响。）

from gui._qt_compat import QWidget, QVBoxLayout, QGraphicsView, QGraphicsScene, QGraphicsPixmapItem, QGraphicsRectItem, QApplication
from gui._qt_compat import QColor, QCursor, QPixmap, QImage, QPainter, QPen, QBrush, QGuiApplication
from gui._qt_compat import Qt, QRectF, QPointF, QThread, pyqtSignal, QTimer, QEvent, event_pos, QT_VERSION
from gui._qt_compat import (
    widget_attribute, touch_event_types, tablet_event_types, tablet_proximity_types,
    touch_points, touch_point_pos, touch_point_id, touch_point_state, TOUCH_RELEASED,
    tablet_is_eraser, tablet_is_pen,
)


# 程序以 console=False 打包，没有控制台窗口，print() 的内容用户看不到。
# 因此把渲染诊断信息（真实 DPR / 最终 render_scale）写到临时目录的日志文件里，
# 便于在真机上确认"高 DPI 下到底按多少倍率渲染"。
LOG_PATH = os.path.join(tempfile.gettempdir(), "lakeview_render.log")


def _log(message: str) -> None:
    """追加一行渲染诊断日志。

    所有异常都必须被吞掉：日志是旁路上报，绝不能影响渲染主流程。

    Args:
        message: 要写入的一行文本（内部会补时间戳）。
    """
    try:
        with open(LOG_PATH, "a", encoding="utf-8", errors="replace") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), message))
    except Exception:
        pass


# ────────────────────────────────────────────────────────────────
#  后台渲染线程
# ────────────────────────────────────────────────────────────────

class RenderThread(QThread):
    """在后台线程中将PDF页面渲染为QPixmap"""
    page_rendered = pyqtSignal(int, QPixmap)   # (page_index, pixmap)
    render_failed = pyqtSignal(int, str)        # (page_index, error_msg)

    def __init__(self, doc_path, page_index, zoom, parent=None):
        super().__init__(parent)
        self.doc_path = doc_path
        self.page_index = page_index
        self.zoom = zoom

    def run(self):
        try:
            import pymupdf as fitz  # PyMuPDF（懒加载：避免拖慢启动）
            # 每个线程独立打开文档（fitz文档非线程安全）
            doc = fitz.open(self.doc_path)
            try:
                page = doc[self.page_index]
                mat = fitz.Matrix(self.zoom, self.zoom)
                pix = page.get_pixmap(matrix=mat, alpha=False)

                # fitz pixmap: samples 是 RGB 字节序
                img = QImage(pix.samples, pix.width, pix.height, pix.stride,
                             QImage.Format.Format_RGB888)
                # 必须 copy，因为 pix.samples 的生命周期不超出本函数
                img = img.copy()
                pixmap = QPixmap.fromImage(img)

                self.page_rendered.emit(self.page_index, pixmap)
            finally:
                doc.close()
        except Exception as e:
            self.render_failed.emit(self.page_index, str(e))


# ────────────────────────────────────────────────────────────────
#  自定义 QGraphicsView — 手型拖拽 + 文本选择 + 滚轮缩放
# ────────────────────────────────────────────────────────────────

class PDFGraphicsView(QGraphicsView):
    """支持手型平移、文本框选、Ctrl+滚轮缩放的PDF视图"""

    zoom_requested = pyqtSignal(float)  # 外部缩放请求 (delta_factor)

    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)
        self.hand_mode = True
        self.zoom_enabled = True      # 全局缩放开关：False 时滚轮/快捷键均不可缩放
        self._panning = False
        self._pan_start = QPointF()

        # 文本选择状态
        self._selecting = False
        self._sel_start = QPointF()
        self._sel_rect_item = None
        self._selection_rect = None  # 场景坐标下的选区
        # 滚轮增量的累加器（触控板会把一次手势拆成很多小 delta）
        self._wheel_delta_accum = 0

        # ── 触屏 / 笔触（Tablet）状态 ──
        # 当前在屏的触摸点表：{touch_id: QPointF(视口局部坐标)}
        self._touch_points = {}
        self._touch_mode = None        # None / "pan"（单指平移）/ "pinch"（双指捏合）
        # 捏合手势的上一帧基准：中点(视口坐标)、两指距离、视图变换缩放系数
        self._pinch_last_mid = QPointF()
        self._pinch_last_dist = 0.0
        self._pinch_last_scale = 1.0
        # 笔触状态
        self._tablet_active = False
        self._tablet_eraser = False
        # 反向持有渲染器引用：用于捏合结束时复用其缩放封顶/_apply_actual_zoom 逻辑
        self._renderer = None

        self._setup_mode()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setInteractive(True)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QColor(180, 180, 180))

        # 开启触屏与笔触（手写笔）输入：必须同时置位视图与视口子控件，
        # 否则 QGraphicsView 的视口收不到 Touch/Tablet 事件（默认不接受）。
        # 此特性为 M 版（PyQt6 / QT_VERSION==6）迭代内容；C 版（PyQt5）二进制
        # 已冻结在 1.2.0，不纳入任何新特性，故严格限定 QT_VERSION==6 才激活。
        if QT_VERSION == 6:
            wa_touch = widget_attribute("WA_AcceptTouchEvents")
            wa_tablet = widget_attribute("WA_TabletTracking")
            self.setAttribute(wa_touch, True)
            self.viewport().setAttribute(wa_touch, True)
            self.setAttribute(wa_tablet, True)
            self.viewport().setAttribute(wa_tablet, True)
            # 触摸 / 笔触 / 系统手势统一在"视口"与"视图"两级拦截：
            # 实测部分 Qt6 构建下事件会落在视图级而非视口级，两级都挂最稳妥。
            self.viewport().installEventFilter(self)
            self.installEventFilter(self)
            # 采用 Qt 官方手势框架处理双指捏合：Windows 触摸屏走 WM_GESTURE，
            # 比自行解析 QTouchEvent 双指更可靠——老实现完全收不到捏合导致无法缩放。
            try:
                self.grabGesture(Qt.GestureType.PinchGesture)
            except Exception:
                pass
            # 系统原生手势（Windows 触控板双指捏合）状态
            self._ng_active = False
            self._ng_last_scale = 1.0
            # Qt 手势框架捏合状态（与上方原生手势互斥，避免双重缩放）
            self._pinch_gesture_active = False
            self._pg_base_scale = 1.0
            # 触屏诊断：设置环境变量 LAKEVIEW_TOUCH_DEBUG=1 后把到达的事件类型
            # 写入 %TEMP%/lakeview_touch.log，便于在真机确认事件是否真的送达。
            self._touch_debug = os.environ.get("LAKEVIEW_TOUCH_DEBUG") == "1"

    def _setup_mode(self):
        if self.hand_mode:
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_hand_mode(self, enabled):
        self.hand_mode = enabled
        self._selecting = False
        self._clear_selection_rect()
        self._setup_mode()

    # ── 公共：定位渲染器父对象（缩放/文本提取需回调它） ──

    def _find_renderer_parent(self):
        """向上遍历父链找到 ``PDFRenderer`` 实例（无则 None）。"""
        parent = self.parent()
        while parent is not None and not isinstance(parent, PDFRenderer):
            parent = parent.parent()
        return parent

    # ── 平移 / 框选状态机（鼠标与笔触共用，保证两套输入行为一致） ──

    def _begin_pan(self, viewport_pos):
        self._panning = True
        self._pan_start = QPointF(viewport_pos)
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _update_pan(self, viewport_pos):
        if not self._panning:
            return
        delta = QPointF(viewport_pos) - self._pan_start
        self._pan_start = QPointF(viewport_pos)
        self.horizontalScrollBar().setValue(
            self.horizontalScrollBar().value() - int(delta.x()))
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() - int(delta.y()))

    def _end_pan(self):
        if self._panning:
            self._panning = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _begin_selection(self, viewport_pos):
        if self._selecting:
            return
        self._selecting = True
        self._sel_start = self.mapToScene(viewport_pos)
        self._clear_selection_rect()
        pen = QPen(QColor(60, 120, 216, 180), 1, Qt.PenStyle.DashLine)
        brush = QBrush(QColor(60, 120, 216, 40))
        self._sel_rect_item = self.scene().addRect(
            QRectF(self._sel_start, self._sel_start), pen, brush)

    def _update_selection(self, viewport_pos):
        if not (self._selecting and self._sel_rect_item):
            return
        current = self.mapToScene(viewport_pos)
        rect = QRectF(self._sel_start, current).normalized()
        self._sel_rect_item.setRect(rect)

    def _finish_selection(self):
        if not self._selecting:
            return
        self._selecting = False
        if self._sel_rect_item:
            self._selection_rect = self._sel_rect_item.rect()
        parent = self._find_renderer_parent()
        if parent and self._selection_rect:
            parent._on_text_selection(self._selection_rect)

    # ── 鼠标：手型平移 / 文本选择（核心交互，触屏与笔触在此基础上扩展） ──

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.hand_mode:
                self._begin_pan(event_pos(event))
            else:
                self._begin_selection(event_pos(event))
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._panning:
            self._update_pan(event_pos(event))
            return
        if self._selecting and self._sel_rect_item:
            self._update_selection(event_pos(event))
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._panning:
                self._end_pan()
                return
            if self._selecting:
                self._finish_selection()
                return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if not self.hand_mode and event.button() == Qt.MouseButton.LeftButton:
            parent = self._find_renderer_parent()
            if parent:
                scene_pos = self.mapToScene(event_pos(event))
                parent._on_double_click_select(scene_pos)
                return
        super().mouseDoubleClickEvent(event)

    # ── 触屏 / 笔触：事件入口 ──

    def viewportEvent(self, event):  # noqa: N802 - Qt 约定方法名
        """把视口上的触摸 / 笔触事件截获到本类自定义处理器。

        QGraphicsView 的视口子控件收到的 Touch/Tablet 事件会先经过
        ``viewportEvent``。在这里 ``accept()`` 并拦截，可避免 Qt 再把
        触摸/笔触合成为鼠标事件，从而与上面的 ``mouse*Event`` 互不干扰。
        其余事件（鼠标、滚轮、绘制等）照常交给基类处理。
        """
        et = event.type()
        tpress, tmove, trelease = tablet_event_types()
        tenter, tleave = tablet_proximity_types()
        tablet_evts = (tpress, tmove, trelease, tenter, tleave)
        tbegin, tupdate, tend, tcancel = touch_event_types()
        touch_evts = (tbegin, tupdate, tend, tcancel)

        if et in tablet_evts:
            return self._handle_tablet_event(event)
        if et in touch_evts:
            return self._handle_touch_event(event)
        return super().viewportEvent(event)

    def eventFilter(self, watched, event):  # noqa: N802 - Qt 约定的方法名
        """视口事件过滤器：触摸 / 笔触 / 系统手势的统一拦截入口。

        在 ``QT_VERSION == 6`` 下对视口安装了本过滤器。它比 ``viewportEvent``
        更可靠：位于事件分发链更靠前，必然能拿到 Touch/Tablet/NativeGesture；
        命中即 ``return True`` 拦截，避免 Qt 再把未处理触摸合成为鼠标（那样会
        绕过我们的缩放 / 平移逻辑）。其余事件交回基类。
        """
        if watched is self or watched is self.viewport():
            et = event.type()
            tpress, tmove, trelease = tablet_event_types()
            tenter, tleave = tablet_proximity_types()
            tablet_evts = (tpress, tmove, trelease, tenter, tleave)
            tbegin, tupdate, tend, tcancel = touch_event_types()
            touch_evts = (tbegin, tupdate, tend, tcancel)
            ng_type = getattr(QEvent.Type, "NativeGesture", None)

            if et in touch_evts:
                self._dbg_touch("touch", et)
                self._handle_touch_event(event)
                return True
            if et in tablet_evts:
                self._handle_tablet_event(event)
                return True
            if ng_type is not None and et == ng_type:
                self._handle_native_gesture(event)
                return True
        return super().eventFilter(watched, event)

    def event(self, event):  # noqa: N802 - Qt 约定的方法名
        """拦截手势事件：Qt 官方手势框架的捏合走这里（Windows 触摸屏最可靠路径）。"""
        _gesture_type = getattr(QEvent.Type, "Gesture", None)
        if QT_VERSION == 6 and _gesture_type is not None \
                and event.type() == _gesture_type:
            return self._handle_gesture_event(event)
        return super().event(event)

    def _handle_gesture_event(self, event):
        """分发手势事件：仅处理双指捏合（QPinchGesture）。"""
        try:
            pinch = event.gesture(Qt.GestureType.PinchGesture)
        except Exception:
            pinch = None
        if pinch is not None:
            self._handle_pinch_gesture(pinch)
            event.accept()
            return True
        return super().event(event)

    def _handle_pinch_gesture(self, gesture):
        """Qt 官方手势框架的捏合缩放（Windows 触摸屏最可靠路径）。

        以手势中心为锚点，按"基准缩放 × 累计捏合系数"增量缩放；
        手势结束才提交一次到渲染器并重渲染清晰位图（避免频繁重渲染）。
        """
        try:
            state = gesture.state()
            factor = float(gesture.totalScaleFactor())
            center = gesture.centerPoint()  # 视口坐标 QPointF
        except Exception:
            return
        self._pinch_gesture_active = True
        GS = Qt.GestureState
        if state == GS.GestureStarted:
            self._pg_base_scale = self.transform().m11() or 1.0
            self.setTransformationAnchor(
                QGraphicsView.ViewportAnchor.AnchorViewCenter)
        cur = self.transform().m11() or 1.0
        target = self._pg_base_scale * factor
        if target > 0 and cur > 0:
            self._zoom_at_viewport_point(center, target / cur)
        if state in (GS.GestureFinished, GS.GestureCanceled):
            self._commit_touch_zoom()
            self._pinch_gesture_active = False
            self.setTransformationAnchor(
                QGraphicsView.ViewportAnchor.AnchorUnderMouse)

    def _dbg_touch(self, tag, et):
        """触屏诊断：仅在 LAKEVIEW_TOUCH_DEBUG=1 时把事件类型写入临时日志。"""
        if not self._touch_debug:
            return
        try:
            with open(os.path.join(tempfile.gettempdir(),
                                   "lakeview_touch.log"), "a", encoding="utf-8") as f:
                f.write("%s et=%s\n" % (tag, int(et)))
        except Exception:
            pass

    # ── 触屏：单指平移 + 双指捏合缩放 ──

    def _handle_touch_event(self, event):
        """统一处理触摸序列（单指平移 / 双指捏合），全程 accept 以阻止鼠标合成。"""
        tbegin, tupdate, tend, tcancel = touch_event_types()
        et = event.type()
        try:
            pts = touch_points(event)
        except Exception:
            pts = []

        # 按各触点状态增量更新在屏点表：Released 的移除，其余更新位置。
        # 该逻辑在 Qt5（仅含变化点）/ Qt6（含全部点）下都正确。
        for p in pts:
            pid = touch_point_id(p)
            if touch_point_state(p) == TOUCH_RELEASED:
                self._touch_points.pop(pid, None)
            else:
                self._touch_points[pid] = touch_point_pos(p)

        if et == tbegin:
            event.accept()
            self._touch_classify()
        elif et == tupdate:
            event.accept()
            self._touch_update()
        elif et in (tend, tcancel):
            event.accept()
            if self._touch_points:
                # 多指→单指（抬起一指）：重新归类为平移，避免中途跳变
                self._touch_classify()
            else:
                self._touch_end()
        return True

    def _touch_classify(self):
        """依据当前在屏触点数量切换手势状态。"""
        n = len(self._touch_points)
        if n >= 2:
            self._touch_mode = "pinch"
            self._init_pinch()
        elif n == 1:
            self._touch_mode = "pan"
            self._panning = True
            self._pan_start = QPointF(next(iter(self._touch_points.values())))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            self._touch_mode = None

    def _touch_update(self):
        """触点移动时按当前手势状态推进平移或捏合。"""
        n = len(self._touch_points)
        if n >= 2:
            if self._touch_mode != "pinch":
                self._touch_mode = "pinch"
                self._init_pinch()
            else:
                self._step_pinch()
        elif n == 1:
            if self._touch_mode == "pinch":
                # 抬起一指，回到单指平移
                self._touch_mode = "pan"
                self._panning = True
                self._pan_start = QPointF(next(iter(self._touch_points.values())))
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            else:
                self._update_pan(next(iter(self._touch_points.values())))

    def _touch_end(self):
        """手势结束：平移收尾；捏合提交最终缩放到渲染器并重渲染清晰位图。"""
        if self._touch_mode == "pinch":
            self._commit_touch_zoom()
        elif self._touch_mode == "pan":
            self._end_pan()
        self._touch_mode = None
        self._touch_points = {}

    def _commit_touch_zoom(self):
        """把当前视觉缩放系数提交到渲染器（封顶），并重渲染清晰位图。

        供双指捏合（QTouchEvent）与系统原生手势（QNativeGestureEvent）在
        手势结束时共用；期间只动视觉变换，结束才提交一次，避免频繁重渲染。
        """
        r = self._renderer
        disp = self._displayed_render_scale or 1.0
        s_view = self.transform().m11()
        if r is not None and disp > 0:
            try:
                new_actual = r._clamp_actual_zoom(s_view * disp)
                r._apply_actual_zoom(new_actual)
            except Exception:
                pass
        self._pinch_last_scale = 1.0
        self._pinch_last_dist = 0.0

    def _init_pinch(self):
        """记录双指捏合的起始基准（中点 / 距离 / 当前视图缩放）。"""
        ids = list(self._touch_points)[:2]
        p0 = self._touch_points[ids[0]]
        p1 = self._touch_points[ids[1]]
        self._pinch_last_mid = (p0 + p1) / 2.0
        self._pinch_last_dist = max((p1 - p0).manhattanLength(), 1.0)
        self._pinch_last_scale = self.transform().m11() or 1.0
        # 捏合期间固定以"视图中心"为缩放锚点，保证 _step_pinch 的几何计算可预测
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)

    def _step_pinch(self):
        """按双指距离变化施加捏合缩放，并以移动中的中点为焦点同步平移。

        几何模型：以上一帧中点为"焦点"，让其下方的场景点始终跟随当前中点，
        从而一次手势同时完成"缩放 + 平移"，与系统相册/地图的捏合手感一致。
        """
        ids = list(self._touch_points)[:2]
        p0 = self._touch_points[ids[0]]
        p1 = self._touch_points[ids[1]]
        mid = (p0 + p1) / 2.0
        dist = max((p1 - p0).manhattanLength(), 1.0)
        if self._pinch_last_dist <= 0:
            self._pinch_last_dist = dist

        factor = dist / self._pinch_last_dist
        disp = self._displayed_render_scale or 1.0
        r = self._renderer
        if r is not None and disp > 0:
            # 把"视觉缩放系数"换算回实际倍率后再交给渲染器封顶，避免越界
            new_actual = r._clamp_actual_zoom(
                (self._pinch_last_scale * factor) * disp)
            new_scale = new_actual / disp
        else:
            new_scale = self._pinch_last_scale * factor

        # 焦点：上一帧中点所对应的场景坐标（务必在重置变换前计算）
        focal_scene = self.mapToScene(self._pinch_last_mid.toPoint())

        self.resetTransform()
        self.scale(new_scale, new_scale)
        # 先把焦点放到视口中心，再平移使其落在当前中点位置
        self.centerOn(focal_scene)
        vp_center = self.viewport().rect().center()
        dx = mid.x() - vp_center.x()
        dy = mid.y() - vp_center.y()
        self.horizontalScrollBar().setValue(
            self.horizontalScrollBar().value() - int(dx))
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() - int(dy))

        self._pinch_last_mid = mid
        self._pinch_last_dist = dist
        self._pinch_last_scale = new_scale

    # ── 笔触（手写笔 / 橡皮擦）：作为高精度指针驱动现有交互 ──

    def _handle_tablet_event(self, event):
        """处理手写笔事件：按下拖拽平移或框选，悬停显示精确光标。"""
        tpress, tmove, trelease = tablet_event_types()
        tenter, tleave = tablet_proximity_types()
        et = event.type()

        # 笔尖进出 proximity：仅切换光标，不产生交互
        if et == tenter:
            event.accept()
            self._set_pen_hover_cursor()
            return True
        if et == tleave:
            event.accept()
            self._restore_cursor()
            return True

        pos = event_pos(event)

        if et == tpress:
            event.accept()
            self._tablet_active = True
            self._tablet_eraser = tablet_is_eraser(event)
            if self.hand_mode:
                self._begin_pan(pos)
            else:
                self._begin_selection(pos)
            return True

        if et == tmove:
            # 悬停（无任何按键按下）：仅显示精确光标，不触发平移/选择
            if event.buttons() == Qt.MouseButton.NoButton:
                event.accept()
                self._set_pen_hover_cursor()
                return True
            event.accept()
            if self.hand_mode:
                self._update_pan(pos)
            else:
                self._update_selection(pos)
            return True

        if et == trelease:
            event.accept()
            if self.hand_mode:
                self._end_pan()
            else:
                self._finish_selection()
            self._tablet_active = False
            self._tablet_eraser = False
            self._restore_cursor()
            return True

        return super().viewportEvent(event)

    # ── 系统原生手势（Windows 双指捏合等）──

    def _handle_native_gesture(self, event):
        """处理系统原生手势（Windows 双指捏合 → ZoomNativeGesture）。

        Windows 常把双指捏合作为 ``QNativeGestureEvent`` 而非 ``QTouchEvent``
        送达，之前未处理导致无法缩放。以手势中心为锚点增量缩放；若双指触摸
        事件（QTouchEvent）已在处理，则跳过避免双重缩放。
        """
        try:
            gtype = event.gestureType()
        except Exception:
            return
        try:
            NG = Qt.NativeGestureType
            # PyQt6/PyQt5 实际枚举名为 BeginNativeGesture/EndNativeGesture
            # （非 GestureBegin/GestureEnd），用 getattr 兼容两种命名，避免
            # 取不到属性时整个原生手势处理被 except 吞掉而静默失效。
            begin = getattr(NG, "BeginNativeGesture", None)
            zoom = getattr(NG, "ZoomNativeGesture", None)
            end = getattr(NG, "EndNativeGesture", None)
            if begin is None or zoom is None or end is None:
                return
        except Exception:
            return

        # Qt 手势框架已在处理触摸屏捏合时，跳过原生手势避免双重缩放
        if self._pinch_gesture_active:
            event.accept()
            return

        if gtype == begin:
            self._ng_active = True
            self._ng_last_scale = self.transform().m11() or 1.0
            self.setTransformationAnchor(
                QGraphicsView.ViewportAnchor.AnchorViewCenter)
            event.accept()
            return
        if gtype == zoom:
            # QTouchEvent 双指已在处理 → 跳过，避免叠加缩放
            if self._touch_points:
                event.accept()
                return
            try:
                value = float(event.value())
            except Exception:
                value = 0.0
            # value 是本帧缩放增量（小量）：1 + value 即得本帧倍率
            factor = 1.0 + value
            if factor <= 0:
                factor = 1e-4
            raw = event.position() if hasattr(event, "position") else event.pos()
            pos = raw if isinstance(raw, QPointF) else QPointF(raw)
            self._zoom_at_viewport_point(pos, factor)
            event.accept()
            return
        if gtype == end:
            self._commit_touch_zoom()
            self._ng_active = False
            self.setTransformationAnchor(
                QGraphicsView.ViewportAnchor.AnchorUnderMouse)
            event.accept()
            return
        event.accept()

    def _zoom_at_viewport_point(self, viewport_pos, factor):
        """以视口坐标 ``viewport_pos`` 为焦点，按 ``factor`` 增量缩放。

        仅在视觉变换层缩放（不立即重渲染清晰位图）；由调用方在手势结束时
        调用 ``_commit_touch_zoom`` 提交。几何模型与 ``_step_pinch`` 一致：
        以焦点为锚点同时完成"缩放 + 平移"。
        """
        disp = self._displayed_render_scale or 1.0
        r = self._renderer
        s_view = self.transform().m11()
        if r is not None and disp > 0:
            new_actual = r._clamp_actual_zoom(s_view * factor * disp)
            new_scale = new_actual / disp
        else:
            new_scale = s_view * factor
        if new_scale <= 0:
            return
        focal_scene = self.mapToScene(viewport_pos.toPoint())
        self.resetTransform()
        self.scale(new_scale, new_scale)
        self.centerOn(focal_scene)
        vp_center = self.viewport().rect().center()
        dx = viewport_pos.x() - vp_center.x()
        dy = viewport_pos.y() - vp_center.y()
        self.horizontalScrollBar().setValue(
            self.horizontalScrollBar().value() - int(dx))
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() - int(dy))

    def _set_pen_hover_cursor(self):
        """笔尖悬停时显示精确光标：普通笔尖用十字，橡皮擦用禁用光标。"""
        if self._tablet_eraser:
            self.setCursor(Qt.CursorShape.ForbiddenCursor)
        elif self.hand_mode:
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.IBeamCursor)

    def _restore_cursor(self):
        """笔触离开后恢复模式对应的常规光标。"""
        if self.hand_mode:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    # ── 滚轮：缩放 / 滚动 ──

    # 累计多少 angleDelta 才走一步缩放（一格标准鼠标滚轮 = 120）。
    # 触控板会持续发很多小 delta，不累积的话会瞬间缩放到极限。
    WHEEL_DELTA_THRESHOLD = 120
    WHEEL_ZOOM_FACTOR = 1.15
    # 滚动余量小于这个像素数就视为"页面已完整可见"，普通滚轮改为缩放
    SCROLLABLE_MARGIN_PX = 8

    def wheelEvent(self, event):  # noqa: N802 - Qt 约定的方法名
        """滚轮行为（设计原则：选择模式专注缩放，手型模式专注平移）：

        * **选择模式**（非手型工具）：任意页面大小，滚轮直接缩放。
          缩放锚定在**光标中心**，更符合"滚轮滚轮就放大光标处内容"的直觉。
        * **手型模式**（手型工具）：普通滚轮走默认滚动（平移页面，阅读手感）；
          仅当按住 ``Ctrl/⌘`` 时滚轮才缩放，且同样以**光标中心**为锚点。

        两条规则互不干扰：选择模式永远缩放，手型模式默认平移、Ctrl 才缩放。
        """
        try:
            if self.hand_mode:
                # 手型模式：仅 Ctrl/⌘+滚轮 缩放（光标中心）；其余交给默认滚动/平移
                if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self._handle_zoom_wheel(event, anchor_under_mouse=True)
                else:
                    super().wheelEvent(event)
                return
            else:
                # 选择模式：任意页面大小，滚轮即缩放（光标中心锚定）
                self._handle_zoom_wheel(event, anchor_under_mouse=True)
                return
        except Exception:
            # 任何异常都退回 Qt 默认行为，绝不让滚轮把界面卡死
            super().wheelEvent(event)
            return
        super().wheelEvent(event)

    def _can_scroll(self) -> bool:
        """当前是否存在"有意义"的可滚动内容

        适应窗口时位图尺寸与视口只差取整误差（几个像素），若把这当成
        "可滚动"，普通滚轮就会退化成滚不动也缩不了的死状态。
        """
        try:
            vbar = self.verticalScrollBar()
            if vbar is not None and (vbar.maximum() - vbar.minimum()) > self.SCROLLABLE_MARGIN_PX:
                return True
            hbar = self.horizontalScrollBar()
            if hbar is not None and (hbar.maximum() - hbar.minimum()) > self.SCROLLABLE_MARGIN_PX:
                return True
        except Exception:
            pass
        return False

    def _handle_zoom_wheel(self, event, anchor_under_mouse: bool = False) -> None:
        """把滚轮增量累积成整步缩放，达到一档才发一次 zoom_requested

        Args:
            event: QWheelEvent
            anchor_under_mouse: 为 True 时把本次缩定的锚点设为光标中心，
                否则用视图中心。选择模式 / 手型+Ctrl 走光标中心，更自然。
        """
        # 全局缩放开关关闭时，滚轮退化为默认滚动/平移，绝不缩放
        if not self.zoom_enabled:
            super().wheelEvent(event)
            return

        # 记录本次缩放的锚点，供 _on_wheel_zoom 在施加变换前临时切换
        self._zoom_anchor = (
            QGraphicsView.ViewportAnchor.AnchorUnderMouse
            if anchor_under_mouse
            else QGraphicsView.ViewportAnchor.AnchorViewCenter
        )
        try:
            delta = int(event.angleDelta().y())
        except Exception:
            delta = 0
        if delta == 0:
            try:
                delta = int(event.angleDelta().x())
            except Exception:
                delta = 0
        if delta == 0:
            event.ignore()
            return

        self._wheel_delta_accum += delta
        steps = 0
        while abs(self._wheel_delta_accum) >= self.WHEEL_DELTA_THRESHOLD:
            step = 1 if self._wheel_delta_accum > 0 else -1
            self._wheel_delta_accum -= step * self.WHEEL_DELTA_THRESHOLD
            steps += step

        if steps:
            self.zoom_requested.emit(self.WHEEL_ZOOM_FACTOR ** steps)
        event.accept()

    # ── 键盘复制 ──

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_C and (
                event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            parent = self.parent()
            while parent and not isinstance(parent, PDFRenderer):
                parent = parent.parent()
            if parent:
                parent._copy_selected_text()
            return
        super().keyPressEvent(event)

    # ── 辅助 ──

    def _clear_selection_rect(self):
        if self._sel_rect_item and self.scene():
            self.scene().removeItem(self._sel_rect_item)
            self._sel_rect_item = None
        self._selection_rect = None


# ────────────────────────────────────────────────────────────────
#  文本高亮覆盖层
# ────────────────────────────────────────────────────────────────

class TextHighlightItem(QGraphicsRectItem):
    """半透明高亮矩形，标记选中的文本区域"""

    def __init__(self, rect, parent=None):
        super().__init__(rect, parent)
        self.setBrush(QBrush(QColor(60, 120, 216, 80)))
        self.setPen(QPen(Qt.PenStyle.NoPen))
        self.setZValue(10)


# ────────────────────────────────────────────────────────────────
#  PDFRenderer — 对外接口
# ────────────────────────────────────────────────────────────────

class PDFRenderer(QWidget):
    """PDF渲染器 - 基于PyMuPDF的高质量PDF显示"""

    zoom_changed = pyqtSignal(float)     # 真实缩放百分比（100% = 页面原始尺寸）
    fit_mode_changed = pyqtSignal(bool)  # 进入/退出"适应窗口"
    first_page_rendered = pyqtSignal()   # 首页（首次）渲染完成，供启动画面关闭等场景使用
    # 每次接受一次真实渲染结果后发出（page_index, pixmap），供主窗口在
    # fit_to_window 触发的真实倍率重渲染完成时及时关闭启动画面。
    page_rendered = pyqtSignal(int, QPixmap)

    # 显示倍率范围（与主窗口一致）
    MIN_ZOOM_DISPLAY = 10
    MAX_ZOOM_DISPLAY = 100

    # 与显示倍率对应的实际倍率区间（logical px / pt）。
    # current_zoom 是自由缩放模式下的唯一真值来源，因此实际倍率必须落在
    # display→actual 映射能表达的区间内，否则换算回写时会被悄悄截断。
    MIN_ACTUAL_ZOOM = 0.5
    MAX_ACTUAL_ZOOM = 5.0

    # 按钮/菜单的缩放步进（乘性，符合 PDF 阅读器直觉）
    ZOOM_STEP_FACTOR = 1.25

    # 适应窗口时的实际倍率硬下限（logical px / pt）。仅用于防止 0/负数导致
    # fitz 渲染失败，不代表"清晰度下限"——适应窗口的语义就是要整页可见，
    # 人为抬高会使页面显示不全。
    MIN_FIT_ZOOM = 0.02

    # 单次渲染的像素上限：高 DPI 屏 × 高倍率时像素量按平方增长，
    # 超过上限就降低渲染倍率（视图变换会自动补偿，表现为轻微插值而非 OOM）。
    MAX_RENDER_PIXELS = 24_000_000

    # LRU 缓存：条目数上限 + 总像素预算（高 DPI 下单张位图更大）
    CACHE_MAX_BYTES = 256 * 1024 * 1024

    # 视口尚未完成布局时的重试参数
    FIT_RETRY_INTERVAL_MS = 100
    FIT_RETRY_MAX = 20

    # 视口迟迟拿不到有效尺寸时（极小窗口/启动时最小化）的兜底阅读视口，
    # 用来替代"退回 0.5x（≈36 DPI）"这种必然模糊的结果。
    FALLBACK_VIEWPORT = (900, 1100)
    MIN_FALLBACK_ZOOM = 1.0

    # 设备像素比巡检间隔：DPR 一旦变化就按新 DPR 重渲染。
    # 首次渲染时窗口/屏幕有时还没给出最终 DPR（或之后被拖到另一块屏、
    # 系统缩放被改），没有这个兜底就会一直显示旧 DPR 渲染的模糊位图。
    DPR_WATCHDOG_INTERVAL_MS = 500

    def _defer_self(self, delay_ms, fn, *args):
        """登记绑定本渲染器生命周期的单次延迟调用。

        旧写法 ``QTimer.singleShot(delay, self.start_rendering)`` 在渲染器
        （或其所属标签页）已被销毁后仍会触发，访问已删除的 C++ 对象抛
        ``RuntimeError: wrapped C/C++ object ... has been deleted``。
        统一走 ``utils.qt_safe.defer``：触发时先 ``sip.isdeleted(self)`` 判定。

        Args:
            delay_ms: 延迟毫秒数。
            fn: 待调用对象（通常是本类的方法）。
            *args: 传给 ``fn`` 的位置参数。
        """
        try:
            from utils.qt_safe import defer as _qt_defer
        except Exception:
            QTimer.singleShot(int(delay_ms), lambda: fn(*args))
            return
        _qt_defer(int(delay_ms), self, fn, *args)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.scene = QGraphicsScene()
        self.view = PDFGraphicsView(self.scene)
        self.view._renderer = self   # 反向引用：捏合结束时复用本类缩放/重渲染逻辑
        self.view.zoom_requested.connect(self._on_wheel_zoom)
        layout.addWidget(self.view)
        # 捕捉 DevicePixelRatioChange / ScreenChangeInternal，DPR 变化时立即重渲染
        self.view.installEventFilter(self)

        # 文档状态
        self.doc = None           # fitz.Document（主线程，仅用于元数据/文本提取）
        self.doc_path = None
        self.current_page = 0
        self.total_pages = 0
        self.hand_mode = True
        self.zoom_enabled = True     # 与 PDFGraphicsView 同步的全局缩放开关

        # 缩放：current_zoom 是"显示倍率"(10-100)，需要映射为 fitz 渲染倍率
        self.current_zoom = self.MIN_ZOOM_DISPLAY
        self._fit_mode = True     # 是否处于"适应窗口"模式
        # 适应窗口模式下按真实视口算出的实际倍率（logical px / pt）。
        # 与 current_zoom 分开保存，避免 [10,100] 的 UI clamp 反过来污染渲染倍率。
        self._fit_zoom = None
        self._fit_retry = 0
        # 首页渲染信号只发一次（避免翻页/重渲染反复触发启动画面关闭逻辑）
        self._first_page_emitted = False
        # 当前正在显示的位图是用哪个 fitz 倍率渲染出来的。
        # 所有"场景坐标 → 页面坐标(pt)"的换算都必须用它，而不是 current_zoom。
        self._displayed_render_scale = 1.0
        # 当前显示的位图是按哪个 DPR 渲染的；与实时 DPR 不一致时需要重渲染
        self._displayed_dpr = None
        # 上一次写日志时的渲染倍率，避免同一状态反复刷日志
        self._last_logged_scale = -1.0
        # 仅限测试/调试：强制指定设备像素比，None 表示使用真实 DPR
        self._dpr_override = None
        # 自由缩放模式下的实际倍率（logical px / pt）。
        # 单独保存而不是每次从 current_zoom 换算，是为了防止 [10,100] 的
        # UI clamp 把"适应窗口"算出的小倍率反向截断成大跳动。
        self._free_zoom = self._display_to_actual(self.current_zoom)

        # 设备像素比巡检定时器（只在打开文档后才有实际工作量，开销可忽略）
        self._dpr_watchdog = QTimer(self)
        self._dpr_watchdog.setInterval(self.DPR_WATCHDOG_INTERVAL_MS)
        self._dpr_watchdog.timeout.connect(self._check_dpr_change)
        self._dpr_watchdog.start()

        # 滚轮缩放后的防抖重渲染定时器
        self._rerender_timer = QTimer(self)
        self._rerender_timer.setSingleShot(True)
        self._rerender_timer.timeout.connect(self._rerender_after_wheel)

        # 渲染线程
        self._render_thread = None
        # 被新渲染抢走、但仍需保留引用直到自然结束的旧线程
        self._retired_threads = []
        # 预渲染下一页的线程（同时最多一个）
        self._prefetch_thread = None
        # 期望被预取的页号：当现有预取线程还在跑、但目标已因翻页而过时时，
        # 记下"真正想要的下一页"，等线程结束后由 _drop_prefetch_thread 补起正确的一页。
        self._prefetch_target = None
        # 本次渲染请求的描述 (page_index, render_scale, cache_key)
        self._pending_render = None

        # LRU 缓存: (page_index, actual_zoom, dpr) -> {"pixmap", "render_scale"}
        # 缓存键显式带上 DPR，避免高 DPI 下命中低 DPI 的旧位图导致模糊
        self._cache = OrderedDict()
        self._cache_max = 20
        self._cache_bytes = 0

        # 当前页面上的 QGraphicsPixmapItem
        self._page_item = None

        # 文本高亮项列表
        self._highlight_items = []

        # 选中的文本
        self._selected_text = ""

        # 视口尺寸变化后的防抖重算（拖动分隔条时避免渲染风暴）
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._on_resize_debounced)

    # ── 公开接口 ──

    def open_file(self, file_path):
        """打开PDF文件（仅打开文档，不渲染）"""
        try:
            import pymupdf as fitz  # PyMuPDF（懒加载：避免拖慢启动）
            if not os.path.exists(file_path):
                return False
            self.doc = fitz.open(file_path)
            self.doc_path = file_path
            self.total_pages = len(self.doc)
            self.current_page = 0
            self._cache.clear()
            self._cache_bytes = 0
            self._clear_highlights()
            self._selected_text = ""
            self._fit_mode = True
            # 关键：不能沿用 MIN_ZOOM_DISPLAY 这个下限常量当渲染倍率。
            # 这里按真实视口预算一次；视口若尚未完成布局则由 start_rendering 兜底重试。
            self._fit_zoom = None
            self._fit_retry = 0
            self._displayed_render_scale = 1.0
            self._displayed_dpr = None
            self._last_logged_scale = -1.0
            self._pending_render = None
            self._free_zoom = self._display_to_actual(self.MIN_ZOOM_DISPLAY)
            self._update_fit_zoom()
            _log("open_file: %s | dpr=%.3f (view=%.3f screen=%.3f) | 日志: %s"
                 % (os.path.basename(file_path), self._get_dpr(),
                    self._probe_dpr(self.view), self._probe_screen_dpr(), LOG_PATH))
            return True
        except Exception as e:
            print(f"打开PDF失败: {e}")
            return False

    def start_rendering(self):
        """开始渲染（在控件被添加到布局后调用）"""
        if not self.doc:
            return
        if self._fit_mode and self._fit_zoom is None:
            # 视口还没布局好，稍后重试（有上限，不会无限排队）
            if self._fit_retry < self.FIT_RETRY_MAX:
                self._fit_retry += 1
                # 绑定渲染器生命周期：渲染器/窗口已销毁时不再重试（旧写法会
                # 在已删除的 QWidget 上调用 start_rendering → RuntimeError）。
                self._defer_self(self.FIT_RETRY_INTERVAL_MS, self.start_rendering)
                return
            # 重试耗尽：视口始终没能给出有效尺寸（例如启动时窗口被最小化）。
            # 这时若直接渲染，_target_actual_zoom() 会退回 _free_zoom 初值 0.5
            # （≈36 DPI），整页必然模糊——用一个常规阅读视口兜底。
            if not self._update_fit_zoom():
                fallback = self._fallback_fit_zoom()
                if fallback is not None:
                    _log("start_rendering: 视口无效，使用兜底倍率 %.3f" % fallback)
                    self._fit_zoom = fallback
        self._fit_retry = 0
        self._render_current_page()

    def get_page_count(self):
        if self.doc:
            return len(self.doc)
        return 0

    def go_to_page(self, page_index):
        if not self.doc or page_index < 0 or page_index >= len(self.doc):
            return False
        self.current_page = page_index
        if self._fit_mode:
            # 同一文档各页尺寸可能不同（扫描件/混合版面），换页要重算适配倍率
            self._update_fit_zoom()
        self._clear_highlights()
        self._selected_text = ""
        self._render_current_page()
        return True

    def fit_to_window(self):
        """适应窗口大小：按真实视口算出渲染倍率后重新渲染（不再靠拉伸位图兜底）"""
        if not self.doc:
            return
        self._fit_mode = True
        if not self._update_fit_zoom():
            # 视口尚未完成布局，延迟重试（有上限）
            if self._fit_retry < self.FIT_RETRY_MAX:
                self._fit_retry += 1
                self._defer_self(self.FIT_RETRY_INTERVAL_MS, self.fit_to_window)
                return
            fallback = self._fallback_fit_zoom()
            if fallback is not None:
                self._fit_zoom = fallback
        self._fit_retry = 0
        self.fit_mode_changed.emit(True)
        self._render_current_page()
        self.zoom_changed.emit(self.zoom_percent())

    def set_hand_mode(self, enabled):
        self.hand_mode = enabled
        self.view.set_hand_mode(enabled)
        if not enabled:
            # 切换到选择模式时清除高亮
            pass
        else:
            self._clear_highlights()
            self._selected_text = ""

    def set_zoom_enabled(self, enabled):
        """全局缩放开关：关闭后滚轮（手型+Ctrl / 选择模式）与缩放按钮/菜单均失效"""
        self.zoom_enabled = bool(enabled)
        self.view.zoom_enabled = bool(enabled)

    def zoom_in(self):
        """放大一档（乘性步进，以当前真实倍率为基准）"""
        if not self.doc:
            return
        self._apply_actual_zoom(self._target_actual_zoom() * self.ZOOM_STEP_FACTOR)

    def zoom_out(self):
        """缩小一档（乘性步进，以当前真实倍率为基准）"""
        if not self.doc:
            return
        self._apply_actual_zoom(self._target_actual_zoom() / self.ZOOM_STEP_FACTOR)

    def set_zoom(self, display_zoom):
        """按"显示倍率"(10-100) 设置缩放（保留给主窗口/放映模块使用）"""
        if not self.doc:
            return
        display = max(self.MIN_ZOOM_DISPLAY,
                      min(self.MAX_ZOOM_DISPLAY, float(display_zoom)))
        self._apply_actual_zoom(self._display_to_actual(display))

    def set_zoom_percent(self, percent):
        """按真实百分比设置缩放：100% 表示页面按原始物理尺寸显示

        Args:
            percent: 目标缩放百分比，如 100 表示 1pt 渲染成 1/72 英寸。
        """
        if not self.doc:
            return
        actual = float(percent) / 100.0 * (self._logical_dpi() / 72.0)
        self._apply_actual_zoom(actual)

    def unfreeze_zoom(self):
        """退出"适应窗口"但保持当前视觉倍率不变

        直接沿用 current_zoom 会跳到另一个完全不同的倍率（它只是
        [10,100] 的 UI 值，和 fit 算出的实际倍率不是一回事），
        所以这里显式把当前实际倍率固化为自由缩放的倍率。
        """
        if not self.doc:
            return
        self._free_zoom = self._clamp_actual_zoom(self._target_actual_zoom())
        self._fit_mode = False
        self.fit_mode_changed.emit(False)
        self.zoom_changed.emit(self.zoom_percent())

    def zoom_percent(self):
        """当前真实缩放百分比：100% == 页面按其原始物理尺寸显示"""
        return self._target_actual_zoom() * 72.0 / self._logical_dpi() * 100.0

    def get_zoom(self):
        return self.current_zoom

    def get_current_page(self):
        return self.current_page

    def render_page_pixmap(self, page_index, scale=2.0):
        """把指定页按给定倍率渲染为 QPixmap，用于「保存为图片」。

        scale 为相对页面原始尺寸(72 DPI)的渲染倍率，例如 300 DPI → 300/72 ≈ 4.17。
        返回 QPixmap；失败（文档未打开 / 页面越界 / fitz 异常）返回 None。
        使用主线程持有的 self.doc，与后台渲染线程各自独立的 doc 互不干扰。
        """
        if self.doc is None:
            return None
        if not (0 <= page_index < len(self.doc)):
            return None
        try:
            import pymupdf as fitz  # PyMuPDF（懒加载，与项目约定一致）
            page = self.doc[page_index]
            mat = fitz.Matrix(scale, scale)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            img = QImage(pix.samples, pix.width, pix.height, pix.stride,
                         QImage.Format.Format_RGB888)
            img = img.copy()
            return QPixmap.fromImage(img)
        except Exception as e:
            print(f"渲染页面为图片失败: {e}")
            return None

    def clear(self):
        """清空视图"""
        if self._render_thread and self._render_thread.isRunning():
            self._render_thread.quit()
            self._render_thread.wait()
        # 退休区/预渲染线程也要收干净，避免关闭文档后仍有线程在读它
        for thread in list(self._retired_threads):
            try:
                if thread.isRunning():
                    thread.quit()
                    thread.wait()
            except Exception:
                pass
        self._retired_threads = []
        if self._prefetch_thread is not None and self._prefetch_thread.isRunning():
            try:
                self._prefetch_thread.quit()
                self._prefetch_thread.wait()
            except Exception:
                pass
        self._prefetch_thread = None
        self._prefetch_target = None
        self._render_thread = None
        self.scene.clear()
        self._page_item = None
        if self.doc:
            self.doc.close()
        self.doc = None
        self.doc_path = None
        self.current_page = 0
        self.total_pages = 0
        self._cache.clear()
        self._cache_bytes = 0
        self._highlight_items.clear()
        self._selected_text = ""
        self._fit_zoom = None
        self._fit_retry = 0
        self._pending_render = None
        self._displayed_dpr = None
        self._last_logged_scale = -1.0
        self._free_zoom = self._display_to_actual(self.MIN_ZOOM_DISPLAY)

    # ── 视口尺寸变化 ──

    def resizeEvent(self, event):
        """视口尺寸变化后必须重算适配倍率，否则位图会被拉伸"""
        super().resizeEvent(event)
        if self._fit_mode and self.doc:
            self._resize_timer.start(60)

    def _on_resize_debounced(self):
        """防抖后重算适应窗口倍率并重新渲染"""
        if not self.doc or not self._fit_mode:
            return
        self.fit_to_window()

    # ── 内部方法 ──

    @staticmethod
    def _display_to_actual(display_zoom):
        """显示倍率(10-100) → fitz渲染倍率"""
        # 10 → 0.5,  100 → 5.0  (线性映射)
        return 0.5 + (display_zoom - 10) * (5.0 - 0.5) / (100 - 10)

    @staticmethod
    def _actual_to_display(actual_zoom):
        """fitz渲染倍率 → 显示倍率(10-100)"""
        return 10 + (actual_zoom - 0.5) * (100 - 10) / (5.0 - 0.5)

    # ── 设备像素比 / 倍率计算 ──

    def set_device_pixel_ratio_override(self, ratio):
        """强制指定设备像素比（测试与调试用），传 None 恢复自动探测"""
        self._dpr_override = float(ratio) if ratio else None
        # 让下一次巡检判定为"DPR 已变化"；若文档已打开则立刻按新 DPR 重渲染
        self._displayed_dpr = None
        if self.doc:
            self._render_current_page()

    def _get_dpr(self):
        """获取设备像素比（物理像素 / 逻辑像素）

        取值顺序：
          1. 视图自身的 devicePixelRatioF()——多显示器且各屏缩放不同时，
             只有它知道控件当前所在的那块屏；
          2. QApplication.devicePixelRatio()；
          3. 控件所在屏（其次主屏）的 devicePixelRatio()。
        三者都拿不到时退回 1.0。

        注意：DPR 只在"渲染那一刻"被读取。若此刻窗口还没稳定，取到的可能
        是 1.0，因此 _check_dpr_change() 会持续巡检并在 DPR 变化后重渲染。
        """
        if self._dpr_override:
            return float(self._dpr_override)
        ratio = self._probe_dpr(self.view)
        if ratio > 0:
            return ratio
        try:
            app = QApplication.instance()
            if app is not None:
                ratio = float(app.devicePixelRatio())
                if ratio > 0:
                    return ratio
        except Exception:
            pass
        ratio = self._probe_screen_dpr()
        if ratio > 0:
            return ratio
        return 1.0

    @staticmethod
    def _probe_dpr(widget):
        """读取某个控件的 devicePixelRatioF()，失败返回 0.0"""
        if widget is None:
            return 0.0
        try:
            ratio = float(widget.devicePixelRatioF())
        except Exception:
            return 0.0
        return ratio if ratio > 0 else 0.0

    def _probe_screen_dpr(self):
        """读取控件所在屏（其次主屏）的 devicePixelRatio()，失败返回 0.0"""
        screen = None
        try:
            screen = self.view.screen()
        except Exception:
            screen = None
        if screen is None:
            try:
                screen = QApplication.primaryScreen()
            except Exception:
                screen = None
        if screen is None:
            return 0.0
        try:
            ratio = float(screen.devicePixelRatio())
        except Exception:
            return 0.0
        return ratio if ratio > 0 else 0.0

    def _logical_dpi(self):
        """屏幕的逻辑 DPI（Windows 上通常恒为 96，与系统缩放无关）"""
        try:
            dpi = float(self.logicalDpiX())
        except Exception:
            dpi = 0.0
        if dpi <= 0:
            dpi = 96.0
        return dpi

    def _clamp_actual_zoom(self, actual_zoom):
        """把实际倍率限制在 display↔actual 映射能表达的量程内"""
        return max(self.MIN_ACTUAL_ZOOM,
                   min(self.MAX_ACTUAL_ZOOM, float(actual_zoom)))

    def _apply_actual_zoom(self, actual_zoom):
        """以"实际倍率"为基准统一设置缩放并重新渲染

        主窗口与渲染器各存一份 current_zoom、各加一次 ±5 是此前缩放"看起来
        没反应/一下到底"的根因：这里改为渲染器独占实际倍率，主窗口只读回显。

        Args:
            actual_zoom: 目标实际倍率（logical px / pt）。
        """
        if not self.doc:
            return
        actual = self._clamp_actual_zoom(actual_zoom)
        self._fit_mode = False
        self._free_zoom = actual
        self.current_zoom = max(self.MIN_ZOOM_DISPLAY,
                                min(self.MAX_ZOOM_DISPLAY,
                                    self._actual_to_display(actual)))
        self.fit_mode_changed.emit(False)
        self._render_current_page()
        self.zoom_changed.emit(self.zoom_percent())

    def _check_dpr_change(self):
        """设备像素比变化后按新 DPR 重新渲染

        高 DPI 下"页面模糊"的根因就在这里：位图是按渲染那一刻的 DPR 生成的，
        之后 DPR 即使变正确了也不会有人再触发渲染，用户就一直看那张旧位图。
        """
        if not self.doc:
            return
        if self._displayed_dpr is None:
            # 还没有任何位图显示出来，等首次渲染结束后再比对
            return
        dpr = self._get_dpr()
        if abs(dpr - self._displayed_dpr) <= 0.001:
            return
        _log("DPR 变化: %.3f -> %.3f，重新渲染（旧位图会显得模糊）"
             % (self._displayed_dpr, dpr))
        self._render_current_page()

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 约定的方法名
        """设备像素比变化时立刻复查一次（不拦截任何事件）"""
        try:
            if event.type() == QEvent.Type.DevicePixelRatioChange:
                self._defer_self(0, self._check_dpr_change)
        except Exception:
            pass
        return super().eventFilter(obj, event)

    def _target_actual_zoom(self):
        """当前应当使用的"实际倍率"（logical px / pt，不含 DPR）"""
        if self._fit_mode:
            if self._fit_zoom:
                return float(self._fit_zoom)
            # 视口尺寸始终无效时的兜底，避免退回 0.5x（≈36 DPI）导致整页模糊
            fallback = self._fallback_fit_zoom()
            if fallback is not None:
                return fallback
        return float(self._free_zoom)

    def _fallback_fit_zoom(self):
        """按一个常规阅读视口估算适配倍率；页面尺寸未知时返回 None"""
        page_size = self._current_page_pt_size()
        if page_size is None:
            return float(self.MIN_FALLBACK_ZOOM)
        width_pt, height_pt = page_size
        if width_pt <= 0 or height_pt <= 0:
            return float(self.MIN_FALLBACK_ZOOM)
        zoom = min(self.FALLBACK_VIEWPORT[0] / width_pt,
                   self.FALLBACK_VIEWPORT[1] / height_pt)
        return max(self.MIN_FIT_ZOOM, min(zoom, self.MAX_ACTUAL_ZOOM))

    def _render_scale(self):
        """fitz 渲染倍率 = 目标实际倍率 × 设备像素比

        这样渲染出的位图恰好是"一个页面点 → 一个物理像素"，
        既不会因为少乘 DPR 而先天缺分辨率，也不会过采样浪费内存。
        """
        return self._target_actual_zoom() * self._get_dpr()

    def _clamp_render_scale(self, render_scale):
        """限制单次渲染的像素总量，避免超大页面 × 高 DPI 打爆内存"""
        page_size = self._current_page_pt_size()
        if page_size is None or render_scale <= 0:
            return max(render_scale, 0.01)
        width_pt, height_pt = page_size
        pixels = (width_pt * render_scale) * (height_pt * render_scale)
        if pixels <= self.MAX_RENDER_PIXELS:
            return render_scale
        factor = (self.MAX_RENDER_PIXELS / pixels) ** 0.5
        return max(render_scale * factor, 0.01)

    def _current_page_pt_size(self):
        """当前页面的尺寸（pt）；无文档或取不到时返回 None"""
        return self._page_pt_size(self.current_page)

    def _page_pt_size(self, page_index):
        """指定页面的尺寸（pt）；无文档 / 越界 / 取不到时返回 None"""
        if not self.doc or page_index < 0 or page_index >= len(self.doc):
            return None
        try:
            rect = self.doc[page_index].rect
        except Exception:
            return None
        if rect.width <= 0 or rect.height <= 0:
            return None
        return float(rect.width), float(rect.height)

    def _fit_zoom_for_page(self, page_index):
        """按真实视口尺寸计算"指定页"的适应窗口实际倍率

        与 _update_fit_zoom() 等价，但作用于任意页号。预渲染下一页时必须用
        目标页自身的尺寸来算倍率，否则不同页尺寸（扫描件/混合版面）会让预渲染
        位图的倍率与真正显示时算出的倍率不一致，既缓存命中失败、又失去
        "提前渲染好、翻页瞬间切换"的意义。
        """
        page_size = self._page_pt_size(page_index)
        if page_size is None:
            return None
        width_pt, height_pt = page_size
        vp = self.view.viewport().size()
        if vp.width() <= 1 or vp.height() <= 1:
            return None
        zoom = min(vp.width() / width_pt, vp.height() / height_pt)
        if zoom <= 0:
            return None
        return max(self.MIN_FIT_ZOOM, zoom)

    def _update_fit_zoom(self):
        """按真实视口尺寸计算适应窗口的实际倍率，成功返回 True

        同时同步 current_zoom（用于状态栏/菜单显示），但渲染始终以
        _fit_zoom 为准，因此 [10,100] 的 UI clamp 不会再把渲染拖到 36 DPI。
        """
        page_size = self._current_page_pt_size()
        if page_size is None:
            return False
        width_pt, height_pt = page_size
        vp = self.view.viewport().size()
        if vp.width() <= 1 or vp.height() <= 1:
            return False

        zoom = min(vp.width() / width_pt, vp.height() / height_pt)
        if zoom <= 0:
            return False
        zoom = max(self.MIN_FIT_ZOOM, zoom)
        self._fit_zoom = zoom

        display = self._actual_to_display(zoom)
        self.current_zoom = max(self.MIN_ZOOM_DISPLAY,
                                min(self.MAX_ZOOM_DISPLAY, display))
        return True

    def _fit_alignment_scale(self):
        """fit 模式下按真实视口算出的对齐系数

        渲染倍率已经按视口算好，理论上该系数≈1.0；只在视口变化后、位图
        尚未重渲染的窗口期内承担"视觉对齐"作用，不再是主要缩放手段。
        """
        page_size = self._current_page_pt_size()
        if page_size is None:
            return None
        width_pt, height_pt = page_size
        vp = self.view.viewport().size()
        if vp.width() <= 1 or vp.height() <= 1:
            return None
        actual = self._target_actual_zoom()
        if actual <= 0:
            return None
        return min(vp.width() / (width_pt * actual),
                   vp.height() / (height_pt * actual))

    # ── 渲染 ──

    def _render_current_page(self):
        """渲染当前页面"""
        if not self.doc:
            return

        actual_zoom = self._target_actual_zoom()
        dpr = self._get_dpr()
        render_scale = self._clamp_render_scale(actual_zoom * dpr)
        cache_key = (self.current_page, round(actual_zoom, 4), round(dpr, 3))

        if abs(render_scale - self._last_logged_scale) > 1e-4:
            self._last_logged_scale = render_scale
            page_size = self._current_page_pt_size()
            if page_size is None:
                pix_w, pix_h = 0, 0
            else:
                pix_w = int(page_size[0] * render_scale)
                pix_h = int(page_size[1] * render_scale)
            _log("render: page=%d actual=%.4f dpr=%.3f -> render_scale=%.4f "
                 "(%s, 位图约 %dx%d px)"
                 % (self.current_page + 1, actual_zoom, dpr, render_scale,
                    "适应窗口" if self._fit_mode else "自由缩放", pix_w, pix_h))

        if cache_key in self._cache:
            # 缓存命中，直接显示（带上当时真正的渲染倍率）
            self._cache.move_to_end(cache_key)
            entry = self._cache[cache_key]
            self._set_page_pixmap(entry["pixmap"], entry["render_scale"])
            # 关键：命中缓存意味着这一页是"被提前预渲染好的"，但预取链不能断。
            # 原先这里直接 return 跳过了 _maybe_prefetch_next()，于是"预取页"的
            # 下一页永远不会被预热——翻到它时又变成冷渲染（每翻一页都卡）。
            # 翻页卡顿的根因就在这里，必须补上预取。
            self._maybe_prefetch_next()
            return

        # 取消正在进行的渲染
        self._retire_render_thread()

        # 启动后台渲染
        self._pending_render = (self.current_page, render_scale, cache_key)
        self._render_thread = RenderThread(
            self.doc_path, self.current_page, render_scale)
        self._render_thread.page_rendered.connect(self._on_page_rendered)
        self._render_thread.render_failed.connect(self._on_render_failed)
        self._render_thread.start()

    def _retire_render_thread(self):
        """把仍在运行的渲染线程转入"退休区"，不阻塞调用方

        原先这里是 ``quit(); wait()``：quit() 对重写过的 run() 无效，
        wait() 会直接卡住 **GUI 线程**直到上一页渲染完。放映连续翻页时
        每一页都得先等上一页，这就是"翻页卡顿"的主要来源。

        过期结果本来就靠 _on_page_rendered 里的 sender()/pending 双重校验
        丢弃，正确性不依赖阻塞；这里只需要保证线程对象在跑完之前不会被
        GC——RenderThread 没有 QObject 父对象，直接丢引用会在线程还活着时
        被回收并崩溃，所以用 _retired_threads 持有引用直到 finished。
        """
        thread = self._render_thread
        self._render_thread = None
        if thread is None:
            return
        for signal, slot in ((thread.page_rendered, self._on_page_rendered),
                             (thread.render_failed, self._on_render_failed)):
            try:
                signal.disconnect(slot)
            except Exception:
                pass
        if not thread.isRunning():
            return
        self._retired_threads.append(thread)
        try:
            thread.finished.connect(lambda: self._drop_retired_thread(thread))
        except Exception:
            pass

    def _drop_retired_thread(self, thread):
        """退休的渲染线程自然结束后释放引用"""
        try:
            self._retired_threads.remove(thread)
        except Exception:
            pass
        try:
            thread.deleteLater()
        except Exception:
            pass

    def prefetch_page(self, page_index):
        """后台预渲染指定页并只存入缓存（不显示），用于消除翻页等待

        只在没有其它预渲染在跑时启动，绝不重复排队。渲染倍率与当前页面
        完全一致（同样含 DPR），因此预渲染命中时清晰度不会有任何损失。

        Args:
            page_index: 要预渲染的页号（0-based）

        Returns:
            bool: 是否真的启动了预渲染（缓存已命中 / 正忙时返回 False）
        """
        if not self.doc or page_index < 0 or page_index >= len(self.doc):
            return False
        if self._prefetch_thread is not None and self._prefetch_thread.isRunning():
            return False

        # 预渲染必须用"目标页自身"的适配倍率，而不是当前页的。
        # 文档各页尺寸可能不同（扫描件/混合版面），若按当前页（page-1）的
        # fit_zoom 渲染下一页，位图倍率会与真正显示时算出的倍率不一致，
        # 既缓存命中失败、又失去消除卡顿的意义。
        if self._fit_mode:
            fit_zoom = self._fit_zoom_for_page(page_index)
            if fit_zoom is None:
                fit_zoom = self._target_actual_zoom()
            actual_zoom = fit_zoom
        else:
            actual_zoom = self._target_actual_zoom()
        dpr = self._get_dpr()
        render_scale = self._clamp_render_scale(actual_zoom * dpr)
        cache_key = (page_index, round(actual_zoom, 4), round(dpr, 3))
        if cache_key in self._cache:
            return False

        thread = RenderThread(self.doc_path, page_index, render_scale)
        thread.page_rendered.connect(
            lambda page, pix, key=cache_key, rs=render_scale:
                self._on_prefetch_rendered(page, pix, key, rs))
        thread.finished.connect(lambda: self._drop_prefetch_thread(thread))
        self._prefetch_thread = thread
        thread.start()
        return True

    def _on_prefetch_rendered(self, page_index, pixmap, cache_key, render_scale):
        """预渲染完成：只入库缓存，绝不显示（页面可能早就翻走了）"""
        try:
            if cache_key in self._cache:
                return
            self._cache[cache_key] = {
                "pixmap": pixmap,
                "render_scale": float(render_scale),
            }
            self._cache_bytes += self._pixmap_bytes(pixmap)
            while self._cache and (len(self._cache) > self._cache_max
                                   or self._cache_bytes > self.CACHE_MAX_BYTES):
                _, evicted = self._cache.popitem(last=False)
                self._cache_bytes -= self._pixmap_bytes(evicted["pixmap"])
            self._cache_bytes = max(self._cache_bytes, 0)
        except Exception:
            pass

    def _drop_prefetch_thread(self, thread):
        """预渲染线程结束后释放引用，并补起"当前应预取的下一页"

        上一页的预取可能目标已过时（翻页后下一页变了）。这里在旧线程结束后
        立刻重新发起对"当前页下一页"的预取，保证翻页时那一页已候在缓存里。
        """
        if self._prefetch_thread is thread:
            self._prefetch_thread = None
        self._prefetch_target = None
        try:
            thread.deleteLater()
        except Exception:
            pass
        # 旧预取完成后，按最新的当前页补起正确的下一页预取（只保持一页领先）
        self._maybe_prefetch_next()

    def _maybe_prefetch_next(self):
        """当前页渲染完成后顺手把下一页渲进缓存

        翻页卡顿的根源是"翻到某页才开始渲染它"。提前渲染好下一页，翻页时
        就能直接命中缓存、瞬间切换。任何时刻只保持"当前页的下一页"这一个
        预取（不会无限向前预取空转）。

        关键修正：若上一个预取线程还在跑（多半是早先翻页前启动的、目标已
        过时的一页），不要简单地 return 放弃，否则后续每一页都会因同样的
        "预取线程忙"被判掉、导致预取机制整体失效、每页都现渲 → 卡顿。
        这里记录"真正想要的下一页"，由 _drop_prefetch_thread 在线程结束后
        补起正确的一页。
        """
        if not self.doc:
            return
        next_page = self.current_page + 1
        if next_page >= len(self.doc):
            self._prefetch_target = None
            return
        # 已有预取在跑：只有目标一致才跳过；目标已过时记下期望页，待结束补起
        if self._prefetch_thread is not None and self._prefetch_thread.isRunning():
            if self._prefetch_target == next_page:
                return
            self._prefetch_target = next_page
            return
        self._prefetch_target = next_page
        self.prefetch_page(next_page)

    def _on_page_rendered(self, page_index, pixmap):
        """后台渲染完成回调"""
        # 只接受"当前这次渲染请求"的结果，避免旧的慢渲染覆盖新的
        if self.sender() is not None and self.sender() is not self._render_thread:
            return
        pending = self._pending_render
        if not pending or pending[0] != page_index:
            return
        if page_index != self.current_page:
            return

        _, render_scale, cache_key = pending
        self._pending_render = None

        self._cache[cache_key] = {
            "pixmap": pixmap,
            "render_scale": float(render_scale),
        }
        self._cache_bytes += self._pixmap_bytes(pixmap)
        while self._cache and (len(self._cache) > self._cache_max
                               or self._cache_bytes > self.CACHE_MAX_BYTES):
            _, evicted = self._cache.popitem(last=False)
            self._cache_bytes -= self._pixmap_bytes(evicted["pixmap"])
        self._cache_bytes = max(self._cache_bytes, 0)

        self._set_page_pixmap(pixmap, render_scale)
        # 首页渲染完成：发一次信号（启动画面关闭、首屏就绪等场景依赖它）
        if not self._first_page_emitted:
            self._first_page_emitted = True
            self.first_page_rendered.emit()
        # 每次接受的真实渲染结果都对外发一次：fit_to_window 会触发真实倍率
        # 重渲染，主窗口据此在重渲染完成时及时关闭启动画面（而非等兜底定时器）。
        self.page_rendered.emit(page_index, pixmap)
        # 趁空闲把下一页渲进缓存，翻页时直接命中（不改变任何渲染倍率）
        self._maybe_prefetch_next()

    @staticmethod
    def _pixmap_bytes(pixmap):
        """估算一张位图占用的显存/内存（RGB32 ≈ 4 字节每像素）"""
        if pixmap is None:
            return 0
        return int(pixmap.width()) * int(pixmap.height()) * 4

    def _on_render_failed(self, page_index, error_msg):
        print(f"渲染第 {page_index + 1} 页失败: {error_msg}")

    def _set_page_pixmap(self, pixmap, render_scale=None, preserve_center=True):
        """将渲染好的pixmap显示到场景中

        视图变换由"目标实际倍率 / 该位图的渲染倍率"直接算出，而不是用
        fitInView 去拉伸：这样渲染分辨率与最终显示分辨率始终一致，
        不会出现在低分辨率位图上放大的情况。

        Args:
            pixmap: 渲染结果
            render_scale: 该位图实际使用的 fitz 倍率（含 DPR）。None 时按当前
                zoom 推算——仅在调用方没有记录时作为兜底。
            preserve_center: 自由缩放模式下是否保持视图中心
        """
        # 记录当前视图中心对应的"页面坐标(pt)"：换图后按新倍率再换算回场景
        # 坐标。直接用旧的场景坐标 centerOn 会因为新旧位图尺寸不同而漂移。
        center_pt = None
        if preserve_center and self._page_item:
            old_scale = self._displayed_render_scale
            if old_scale <= 0:
                old_scale = self._render_scale()
            if old_scale > 0:
                center = self.view.mapToScene(
                    self.view.viewport().rect().center())
                center_pt = QPointF(center.x() / old_scale,
                                    center.y() / old_scale)

        self.scene.clear()
        self._highlight_items.clear()
        self._page_item = self.scene.addPixmap(pixmap)
        self._page_item.setTransformationMode(
            Qt.TransformationMode.SmoothTransformation)
        self.scene.setSceneRect(0, 0, pixmap.width(), pixmap.height())

        if not render_scale or render_scale <= 0:
            render_scale = self._render_scale()
        # 场景坐标 == 位图像素坐标，页面坐标(pt) == 场景坐标 / render_scale。
        # 文本选择、双击选词都必须用这个值，DPR 引入后才不会错位。
        self._displayed_render_scale = float(render_scale)
        # 记录"这张位图是按哪个 DPR 渲染的"，供 DPR 巡检比对
        self._displayed_dpr = self._get_dpr()

        # 目标：把这张位图显示为 page_pt × 目标实际倍率 个"逻辑像素"
        scale = self._target_actual_zoom() / self._displayed_render_scale

        if self._fit_mode:
            # 适应窗口：只做取整/时延造成的极小对齐微调
            align = self._fit_alignment_scale()
            if align:
                scale *= align
            self.view.resetTransform()
            self.view.scale(scale, scale)
            self.view.centerOn(self.scene.sceneRect().center())
        else:
            # 自由缩放：按算出的比例显示，pixmap 与显示比例严格一致
            self.view.resetTransform()
            self.view.scale(scale, scale)
            # 恢复之前的视图中心位置（按页面坐标换算，换图也不会漂移）
            if center_pt is not None:
                self.view.centerOn(QPointF(center_pt.x() * self._displayed_render_scale,
                                           center_pt.y() * self._displayed_render_scale))

    def _on_wheel_zoom(self, factor):
        """滚轮缩放 — 先快速视觉缩放，再后台按新倍率重渲染出清晰位图

        Args:
            factor: 乘性缩放因子（>1 放大，<1 缩小）。
        """
        if not self.doc:
            return
        try:
            factor = float(factor)
        except Exception:
            return
        if factor <= 0:
            return

        base = self._target_actual_zoom()
        new_actual = self._clamp_actual_zoom(base * factor)
        # 触到上下限时按实际生效的比例做视觉缩放，避免视觉与倍率脱节
        effective = (new_actual / base) if base > 0 else factor

        self._fit_mode = False
        self._free_zoom = new_actual
        self.current_zoom = max(self.MIN_ZOOM_DISPLAY,
                                min(self.MAX_ZOOM_DISPLAY,
                                    self._actual_to_display(new_actual)))
        self.fit_mode_changed.emit(False)

        # 快速视觉缩放：对当前视图施加缩放变换，立即反馈
        # 临时把锚点切到光标中心（选择模式 / 手型+Ctrl 走这里），缩放完还原默认视图中心
        anchor = getattr(self, "_zoom_anchor", QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.view.setTransformationAnchor(anchor)
        self.view.scale(effective, effective)
        self.view.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.zoom_changed.emit(self.zoom_percent())

        # 延迟后台重渲染（等渲染完成后替换为清晰版本）
        self._rerender_timer.start(150)  # 150ms 防抖

    def _rerender_after_wheel(self):
        """滚轮缩放后的后台重渲染"""
        self._render_current_page()

    # ── 文本选择相关 ──

    def _on_text_selection(self, scene_rect):
        """视图框选完成后的回调 — 提取选区内的文本"""
        if not self.doc:
            return

        self._clear_highlights()
        self._selected_text = ""

        # 将场景坐标映射回页面坐标（pt）
        # 渲染出的pixmap尺寸 = page_pt * render_scale（render_scale 已含 DPR）
        # 场景坐标 = pixmap像素坐标
        # 页面坐标 = 场景坐标 / render_scale
        #
        # 注意：必须用"当前这张位图的渲染倍率"，而不是 current_zoom 换算出的
        # 逻辑倍率——两者相差一个 DPR，用错会让选区整体偏移。
        render_scale = self._displayed_render_scale
        if render_scale <= 0:
            render_scale = self._render_scale()

        page = self.doc[self.current_page]
        # 获取所有文本块
        blocks = page.get_text("dict")["blocks"]

        selected_lines = []
        for block in blocks:
            if block.get("type") != 0:  # 只处理文本块
                continue
            for line in block.get("lines", []):
                line_bbox = line["bbox"]  # (x0, y0, x1, y1) in pt
                # 转换到场景坐标（位图像素坐标）
                sx0 = line_bbox[0] * render_scale
                sy0 = line_bbox[1] * render_scale
                sx1 = line_bbox[2] * render_scale
                sy1 = line_bbox[3] * render_scale

                line_rect = QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0)
                if scene_rect.intersects(line_rect):
                    # 这行文本与选区相交
                    line_text_parts = []
                    for span in line.get("spans", []):
                        span_bbox = span["bbox"]
                        sx0_s = span_bbox[0] * render_scale
                        sy0_s = span_bbox[1] * render_scale
                        sx1_s = span_bbox[2] * render_scale
                        sy1_s = span_bbox[3] * render_scale
                        span_rect = QRectF(sx0_s, sy0_s, sx1_s - sx0_s,
                                           sy1_s - sy0_s)
                        if scene_rect.intersects(span_rect):
                            line_text_parts.append(span["text"])
                            # 高亮这个 span
                            hl = TextHighlightItem(span_rect)
                            self.scene.addItem(hl)
                            self._highlight_items.append(hl)
                    if line_text_parts:
                        selected_lines.append("".join(line_text_parts))

        self._selected_text = "\n".join(selected_lines)

    def _on_double_click_select(self, scene_pos):
        """双击选中单词"""
        if not self.doc:
            return

        self._clear_highlights()
        self._selected_text = ""

        # 与框选同理：场景坐标是位图像素坐标，除以"渲染倍率"才是页面坐标
        render_scale = self._displayed_render_scale
        if render_scale <= 0:
            render_scale = self._render_scale()
        page = self.current_page

        # 将场景坐标转为页面坐标
        px = scene_pos.x() / render_scale
        py = scene_pos.y() / render_scale

        # 获取所有词
        words = self.doc[page].get_text("words")  # (x0, y0, x1, y1, word, ...)
        for w in words:
            x0, y0, x1, y1, word = w[0], w[1], w[2], w[3], w[4]
            if x0 <= px <= x1 and y0 <= py <= y1:
                # 找到了被点击的词
                sx0 = x0 * render_scale
                sy0 = y0 * render_scale
                sx1 = x1 * render_scale
                sy1 = y1 * render_scale
                word_rect = QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0)
                hl = TextHighlightItem(word_rect)
                self.scene.addItem(hl)
                self._highlight_items.append(hl)
                self._selected_text = word
                break

    def _copy_selected_text(self):
        """复制选中的文本到剪贴板"""
        if self._selected_text:
            clipboard = QGuiApplication.clipboard()
            clipboard.setText(self._selected_text)

    def _clear_highlights(self):
        """清除所有文本高亮"""
        for item in self._highlight_items:
            if self.scene:
                self.scene.removeItem(item)
        self._highlight_items.clear()
