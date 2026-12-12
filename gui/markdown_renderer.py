# -*- coding: utf-8 -*-
"""Markdown / 纯文本文档渲染器（M 版特性）。

基于 QTextBrowser + setMarkdown 实现零依赖的 .md 文档查看；纯文本（.txt）
通过 ``plain_text=True`` 走 setPlainText，按原文显示、不解析 Markdown 语法。
本类与 PDFRenderer 共用主窗口（lake_view.py）调用的一套统一接口（鸭子类型），
因此必须镜像 PDFRenderer 的公共方法签名。

⚠️ 必须用 ``QTextBrowser`` 而非 ``QTextEdit``：``setOpenLinks()`` /
``anchorClicked`` 是 QTextBrowser 独有 API，QTextEdit 没有，误用会在
打开文档时抛 AttributeError。QTextBrowser 是 QTextEdit 的子类，
setMarkdown / document / 滚动条等均可用。

Markdown 查看是 M 版（PyQt6 / Qt6）迭代特性；C 版（PyQt5）分发二进制
已冻结，不会包含本模块。Qt 5.14+ 起 QTextBrowser 即支持 setMarkdown，
故 PyQt5 源码下也能运行，仅 C 发布包不更新。
"""

import os
import codecs

from gui._qt_compat import QWidget, QVBoxLayout, QTextBrowser, QFont, Qt, pyqtSignal


class MarkdownRenderer(QWidget):
    """Markdown 渲染器 - 基于 QTextBrowser 的零依赖文档查看。"""

    # 与主窗口保持一致的信号接口（PDFRenderer 也定义了这些）
    zoom_changed = pyqtSignal(float)       # 真实缩放百分比
    fit_mode_changed = pyqtSignal(bool)     # 进入/退出"适应窗口"
    first_page_rendered = pyqtSignal()      # 首屏渲染完成（供启动画面关闭）

    # 字体缩放范围（百分比）
    MIN_ZOOM_PERCENT = 30
    MAX_ZOOM_PERCENT = 400
    DEFAULT_ZOOM_PERCENT = 100
    ZOOM_STEP_FACTOR = 1.25
    BASE_FONT_PT = 11

    def __init__(self, parent=None, plain_text=False):
        super().__init__(parent)
        self.doc_path = None
        self._source_text = ""
        # True = .txt 纯文本模式（setPlainText，原样显示）；False = Markdown 渲染
        self._plain_text = bool(plain_text)
        self._zoom_percent = self.DEFAULT_ZOOM_PERCENT
        self._fit_mode = True
        self.zoom_enabled = True
        self.hand_mode = True
        self._first_page_emitted = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._text_edit = QTextBrowser(self)
        self._text_edit.setReadOnly(True)
        self._text_edit.setOpenLinks(False)          # 不自动导航链接（安全）
        self._text_edit.setOpenExternalLinks(False)  # 不打开外部浏览器
        self._text_edit.anchorClicked.connect(self._on_anchor_clicked)
        self._text_edit.setTextInteractionFlags(self._selection_flags())
        self._apply_zoom()
        self._text_edit.document().setDocumentMargin(24)
        layout.addWidget(self._text_edit)

    @staticmethod
    def _selection_flags():
        """跨版本取文本交互标志（PyQt6/PyQt5 枚举位置不同）。

        必须包含 ``LinksAccessibleByMouse``：``setTextInteractionFlags``
        会整体覆盖默认标志，若不含此项则链接不可点，``anchorClicked``
        永远不会触发。
        """
        tif = getattr(Qt, "TextInteractionFlag", None)
        if tif is None:                     # PyQt5：常量直接挂在 Qt 上
            tif = Qt
        return (tif.TextSelectableByMouse | tif.TextSelectableByKeyboard
                | tif.LinksAccessibleByMouse)

    @staticmethod
    def _read_markdown(path):
        """读取 .md / .txt 文件，优先 UTF-8，失败回退 GBK / 系统编码。"""
        for enc in ("utf-8-sig", "utf-8", "gbk", "cp936", "latin-1"):
            try:
                with codecs.open(path, "r", encoding=enc) as f:
                    return f.read()
            except (UnicodeError, UnicodeDecodeError):
                continue
            except OSError:
                raise
        # 最后兜底：忽略无法解码的字节
        with codecs.open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()

    def open_file(self, file_path):
        """打开 .md / .txt 文件并渲染（同步完成）。返回 True/False。"""
        try:
            if not os.path.exists(file_path):
                return False
            text = self._read_markdown(file_path)
            self.doc_path = file_path
            self._source_text = text
            self._zoom_percent = self.DEFAULT_ZOOM_PERCENT
            self._fit_mode = True
            self._render_markdown()
            return True
        except Exception as e:
            print(f"打开文本失败: {e}")
            return False

    def _render_markdown(self):
        """按当前缩放渲染源文本，并尽量保持阅读位置。

        .md 走 setMarkdown；.txt 走 setPlainText，避免把文件中的 ``#``、
        ``*`` 等字符误解析成 Markdown 标记。
        """
        self._apply_zoom()
        vbar = self._text_edit.verticalScrollBar()
        ratio = 0.0
        if vbar.maximum() > 0:
            ratio = vbar.value() / vbar.maximum()
        # 在设好默认字号之后写入：Markdown 导入以默认字号为基准设置标题/正文；
        # 纯文本按原文写入，保留空行与缩进。
        if self._plain_text:
            self._text_edit.setPlainText(self._source_text)
        else:
            self._text_edit.setMarkdown(self._source_text)
        if vbar.maximum() > 0:
            vbar.setValue(int(ratio * vbar.maximum()))

    def _apply_zoom(self):
        """按当前百分比设置文档默认字号（markdown 导入时作为基准）。"""
        doc = self._text_edit.document()
        font = doc.defaultFont()
        if not font.family():
            font.setFamily("Microsoft YaHei")
        font.setPointSizeF(self.BASE_FONT_PT * self._zoom_percent / 100.0)
        doc.setDefaultFont(font)

    # ── 公开接口（镜像 PDFRenderer）──

    def start_rendering(self):
        """首屏渲染完成信号（主窗口连接信号后通过 QTimer 调用本方法）。"""
        if not self._first_page_emitted:
            self._first_page_emitted = True
            self.first_page_rendered.emit()

    def get_page_count(self):
        return 1

    def get_current_page(self):
        return 0

    def go_to_page(self, page_index):
        # 单页流动文档：回到顶部
        self._text_edit.verticalScrollBar().setValue(0)
        return True

    def fit_to_window(self):
        """Markdown 为流动文本，无"整页"概念：回到顶部并广播状态。"""
        self._fit_mode = True
        self._text_edit.verticalScrollBar().setValue(0)
        self.fit_mode_changed.emit(True)
        self.zoom_changed.emit(self.zoom_percent())

    def set_hand_mode(self, enabled):
        # 文本文档无需手型拖拽；记录状态以兼容主窗口交互模式切换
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
        self._zoom_percent = new
        self._render_markdown()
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
        self._text_edit.clear()
        self._source_text = ""
        self.doc_path = None

    def render_page_pixmap(self, page_index, scale=2.0):
        # Markdown 文档不支持导出位图
        return None

    def _on_anchor_clicked(self, url):
        """点击链接不导航，仅记录（避免安全风险）。"""
        try:
            print("Markdown 链接被点击（已禁用导航）: %s" % url.toString())
        except Exception:
            pass


class TextRenderer(MarkdownRenderer):
    """TXT 文本文档渲染器：复用文本查看接口，但按原文显示（不解析 Markdown）。"""

    def __init__(self, parent=None):
        super().__init__(parent, plain_text=True)
