# -*- coding: utf-8 -*-
"""HTML 页查看渲染器（M 版特性）。

基于 QWebEngineView 渲染本地 .html/.htm/.xhtml/.mhtml 文件，原生支持 CSS
（含外链样式表、内联样式、相对路径的图片/字体）。

WebEngine 较重且与主进程 GUI 线程耦合，故**懒导入**：仅当用户真正打开 HTML
文件时才 import PyQt6.QtWebEngineWidgets，避免普通 PDF / Markdown 查看也拖入
WebEngine 依赖。

HTML 查看不显示左侧页码栏（无离散页码），主窗口会在 _update_page_list 中
隐藏侧栏并禁用“显示/隐藏页列表栏”菜单项（用户明确要求）。

统一接口（鸭子类型）镜像 PDFRenderer / MarkdownRenderer / ImageRenderer。
"""

import os

from utils.qt_binding import qt_core as _qbc
QUrl = _qbc.QUrl

from gui._qt_compat import QWidget, QVBoxLayout, pyqtSignal


class HTMLRenderer(QWidget):
    """HTML 渲染器 - 基于 QWebEngineView 的网页渲染。"""

    zoom_changed = pyqtSignal(float)       # 真实缩放百分比
    fit_mode_changed = pyqtSignal(bool)     # 进入/退出"适应窗口"
    first_page_rendered = pyqtSignal()      # 首屏渲染完成（供启动画面关闭）

    MIN_ZOOM_PERCENT = 30
    MAX_ZOOM_PERCENT = 400
    DEFAULT_ZOOM_PERCENT = 100
    ZOOM_STEP_FACTOR = 1.25

    def __init__(self, parent=None):
        super().__init__(parent)
        self.doc_path = None
        self._zoom_percent = self.DEFAULT_ZOOM_PERCENT
        self._fit_mode = True
        self.zoom_enabled = True
        self.hand_mode = True
        self._first_emitted = False
        self._view = None
        self._build_view()

    def _build_view(self):
        """懒导入并构造 WebEngine 视图（仅打开 HTML 时才会执行到）。"""
        from utils.qt_binding import qt_module as _qt_module
        _wew = _qt_module("WebEngineWidgets")
        _wec = _qt_module("WebEngineCore")
        QWebEngineView = _wew.QWebEngineView
        QWebEngineProfile = _wec.QWebEngineProfile
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._view = QWebEngineView(self)
        self._view.loadFinished.connect(self._on_load_finished)
        # 程序仅支持简体/繁体中文：让网页默认以中文（简体优先、繁体其次）加载，
        # 使站点返回中文版内容。
        try:
            QWebEngineProfile.defaultProfile().setHttpAcceptLanguage(
                "zh-CN,zh-TW")
        except Exception:
            pass
        layout.addWidget(self._view)

    def open_file(self, file_path):
        """打开本地 HTML 文件（按本地文件路径加载，外链资源相对解析）。"""
        try:
            if not os.path.exists(file_path):
                return False
            self.doc_path = file_path
            # 用 fromLocalFile 加载：以文件所在目录为 base URL，CSS/图片/字体
            # 等相对路径资源才能正确解析。
            url = QUrl.fromLocalFile(os.path.abspath(file_path))
            self._view.load(url)
            return True
        except Exception as e:
            print("打开 HTML 失败: %s" % e)
            return False

    def _on_load_finished(self, ok):
        """页面（含 CSS）加载完成：通知主窗口可关闭启动画面。

        最近文件不再记录缩略图，故这里不再抓取 / 缓存网页首帧。
        """
        if not self._first_emitted:
            self._first_emitted = True
            self.first_page_rendered.emit()

    def start_rendering(self):
        """首屏渲染完成信号（主窗口连接信号后通过 QTimer 调用本方法）。"""
        if not self._first_emitted:
            self._first_emitted = True
            self.first_page_rendered.emit()

    def get_page_count(self):
        return 1

    def get_current_page(self):
        return 0

    def get_current_file(self):
        return self.doc_path

    def go_to_page(self, page_index):
        # 单页网页：无离散页码，调用即视为成功（保持接口一致）
        return True

    def fit_to_window(self):
        """网页无离散页面：适应窗口 = 缩放因子重置为 100%。"""
        self._fit_mode = True
        self._zoom_percent = 100
        if self._view is not None:
            self._view.setZoomFactor(1.0)
        self.fit_mode_changed.emit(True)
        self.zoom_changed.emit(self.zoom_percent())

    def set_hand_mode(self, enabled):
        self.hand_mode = bool(enabled)

    def set_zoom_enabled(self, enabled):
        self.zoom_enabled = bool(enabled)

    def zoom_in(self):
        if not self.zoom_enabled:
            return
        self._set_zoom_percent(self._zoom_percent * self.ZOOM_STEP_FACTOR)

    def zoom_out(self):
        if not self.zoom_enabled:
            return
        self._set_zoom_percent(self._zoom_percent / self.ZOOM_STEP_FACTOR)

    def _set_zoom_percent(self, percent):
        new = max(self.MIN_ZOOM_PERCENT,
                  min(self.MAX_ZOOM_PERCENT, float(percent)))
        if abs(new - self._zoom_percent) < 0.01:
            return
        self._fit_mode = False
        self._zoom_percent = new
        if self._view is not None:
            self._view.setZoomFactor(new / 100.0)
        self.fit_mode_changed.emit(False)
        self.zoom_changed.emit(self.zoom_percent())

    def set_zoom_percent(self, percent):
        self._set_zoom_percent(percent)

    def unfreeze_zoom(self):
        self._fit_mode = False
        self.fit_mode_changed.emit(False)
        self.zoom_changed.emit(self.zoom_percent())

    def zoom_percent(self):
        return float(self._zoom_percent)

    def get_zoom(self):
        return float(self._zoom_percent)

    def clear(self):
        self.doc_path = None
        if self._view is not None:
            self._view.setUrl(QUrl("about:blank"))

    def render_page_pixmap(self, page_index, scale=2.0):
        # 网页查看不支持导出位图
        return None
