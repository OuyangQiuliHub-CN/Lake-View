# -*- coding: utf-8 -*-
"""开始页（空状态欢迎页）。

未打开任何文件、或关闭最后一个文件标签页时，主窗口中央显示本页：左侧为
「最近打开」的**按钮式链接列表**，右侧为「打开文件」入口。纯平面 2D 原生
风格（无阴影、无渐变、无过渡特效）。

用户明确要求（2026-12 改版）：
  * 最近文件**不显示 `file:///` 前缀**，只显示本地路径（盘符 + 目录 + 文件名）；
  * 条目做成「按钮上的 URL 链接样式」：可点击、有 hover / pressed 反馈，
    但**不是蓝色字体、也不带下划线**（旧实现的 ``<a href>`` 富文本会被 Qt
    渲染成蓝字 + 下划线）；
  * **去掉列表区域的黑框**（旧实现 ``QScrollArea`` 只是 ``border:none``，
    viewport 与内层容器仍自绘不透明背景，深色主题下看起来就是一个黑框）；
  * 最近文件**不记录缩略图**，也不显示任何图标/预览卡片：本页既不读取磁盘
    缩略图缓存，也不生成或落盘任何缩略图；PDF 阅读的页码缩略图与图片侧栏
    缩略图由各自渲染器负责，与本页完全无关。
"""

import os

from gui._qt_compat import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QSpacerItem, QSizePolicy, QScrollArea, QFrame, QFontMetrics,
    Qt, pyqtSignal, QUrl,
)

from utils.config import AppConfig

# QSizePolicy 枚举在 PyQt6 收进 QSizePolicy.Policy 子枚举，PyQt5 仍挂在顶层；
# 这里统一取值，保证 PyQt5 / PyQt6 两版兼容。
try:
    _SP = QSizePolicy.Policy
except AttributeError:
    _SP = QSizePolicy
_QSP_MIN = _SP.Minimum
_QSP_EXP = _SP.Expanding
_QSP_FIXED = _SP.Fixed

# 左侧「最近打开」栏宽度与链接文本可视宽度（px）
_RECENT_SIDEBAR_W = 360
# 文本省略宽度：必须比侧栏窄出一个 padding(8+8) 与竖向滚动条（~16）的余量，
# 否则条目最小宽度会超过视口 → 出现横向滚动条 → 又挤掉高度 → 竖向滚动条复活。
_RECENT_LINK_W = 300
# 最近打开最多展示的链接数量
_MAX_RECENTS = 8
# 条目高度（与 QSS 的 padding 一起构成 26px 的扁平按钮）
_RECENT_LINK_H = 26

# 跨版本枚举兼容
try:
    _ELIDE_MIDDLE = Qt.TextElideMode.ElideMiddle
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _ELIDE_MIDDLE = Qt.ElideMiddle
try:
    _NO_FRAME = QFrame.Shape.NoFrame
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _NO_FRAME = QFrame.NoFrame
try:
    _NO_FOCUS = Qt.FocusPolicy.NoFocus
    _POINTING_HAND = Qt.CursorShape.PointingHandCursor
    _ALIGN_TOP = Qt.AlignmentFlag.AlignTop
    _ALIGN_HCENTER = Qt.AlignmentFlag.AlignHCenter
    _BAR_OFF = Qt.ScrollBarPolicy.ScrollBarAlwaysOff
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _NO_FOCUS = Qt.NoFocus
    _POINTING_HAND = Qt.PointingHandCursor
    _ALIGN_TOP = Qt.AlignTop
    _ALIGN_HCENTER = Qt.AlignHCenter
    _BAR_OFF = Qt.ScrollBarAlwaysOff


def _recent_link_qss(dark: bool) -> str:
    """最近文件条目的 QSS（唯一出处：不要在其他地方再写条目配色）。

    设计要点：扁平按钮 + 左对齐 + 无边框；文字用主题前景色（**不是蓝色**），
    无下划线（QPushButton 默认没有），`:focus` 再显式去掉边框，避免点击后
    出现虚线/黑框焦点框。
    """
    if dark:
        color = "#dcdcdc"
        hover = "rgba(255,255,255,0.08)"
        pressed = "rgba(255,255,255,0.12)"
    else:
        color = "#2b2b2b"
        hover = "rgba(0,0,0,0.05)"
        pressed = "rgba(0,0,0,0.09)"
    return (
        "QPushButton{color:%s;text-align:left;padding:3px 8px;border:none;"
        "background:transparent;font-size:13px;}"
        "QPushButton:hover{background-color:%s;}"
        "QPushButton:pressed{background-color:%s;}"
        "QPushButton:focus{background-color:%s;border:none;outline:none;}"
        % (color, hover, pressed, hover)
    )


class RecentLinkButton(QPushButton):
    """最近文件条目：扁平按钮式链接（点击即打开，无下划线 / 无蓝字 / 无焦点框）。

    为什么不用 ``QLabel`` + ``<a href>``：Qt 的富文本链接固定渲染成蓝色 + 下划线，
    无法通过 QSS 改成「普通文字颜色」；改用 QPushButton 后配色、hover、焦点框
    全部可控，且点击语义（整行可点）更明确。

    Attributes:
        _path: 条目对应的文件绝对路径（点击时原样 emit，不做任何 URL 解析）。
    """

    # 点击条目（参数为文件绝对路径）
    open_requested = pyqtSignal(str)

    def __init__(self, path: str, display_text: str, parent=None):
        super().__init__(display_text, parent)
        self._path = str(path)
        self.setFlat(True)
        self.setCursor(_POINTING_HAND)
        self.setFixedHeight(_RECENT_LINK_H)
        self.setSizePolicy(_QSP_EXP, _QSP_FIXED)
        # 不留焦点：彻底消除点击后的虚线框 / 黑框
        self.setFocusPolicy(_NO_FOCUS)
        self.setToolTip(self._path)
        # 辅助功能：省略后的文本会丢信息，完整路径必须仍可被读屏拿到
        self.setAccessibleName(self._path)
        self.setAccessibleDescription("最近打开的本地文件：%s" % self._path)
        self.clicked.connect(
            lambda _checked=False: self.open_requested.emit(self._path))

    @property
    def path(self) -> str:
        """条目对应的文件绝对路径。"""
        return self._path


class StartPageWidget(QWidget):
    """VS Code 风格的开始页（最近打开为按钮式链接列表）。"""

    # 点击「打开文件」主按钮
    open_file_dialog_requested = pyqtSignal()
    # 点击最近文件条目（参数为文件绝对路径）
    open_file_requested = pyqtSignal(str)

    def __init__(self, parent=None, config=None, dark=None):
        super().__init__(parent)
        # 云母 / 普通模式的样式备份与恢复依赖这个 objectName（见 lake_view）
        self.setObjectName("start_page_root")
        self._config = config or AppConfig()
        self._dark = bool(dark)
        # [(file_path, RecentLinkButton), ...]：仅文本条目，无任何图标/缩略图控件
        self._recent_links = []
        # 最近文件为空时的占位文案（主题切换时要改颜色）
        self._empty_label = None
        self._build_ui()
        self.refresh_recent()
        self.apply_theme(self._dark)

    # ── 界面构建 ────────────────────────────────────────────────────
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(40, 40, 40, 32)
        root.setSpacing(0)

        # 顶部弹性留白：与底部留白对称，让内容整体垂直居中
        root.addSpacerItem(QSpacerItem(0, 16, _QSP_MIN, _QSP_EXP))

        content = QHBoxLayout()
        content.setSpacing(48)

        # ── 左侧栏：最近打开（按钮式链接列表）────────────────────────
        recent_side = QVBoxLayout()
        recent_side.setAlignment(_ALIGN_TOP)
        recent_side.setSpacing(8)

        self._recent_title = QLabel("最近打开")
        recent_side.addWidget(self._recent_title)

        self._recent_scroll = QScrollArea()
        self._recent_scroll.setFixedWidth(_RECENT_SIDEBAR_W)
        self._recent_scroll.setWidgetResizable(True)
        # 去黑框：无边框 + 视口不自动填充背景 + 视口与内层容器一律透明
        self._recent_scroll.setFrameShape(_NO_FRAME)
        # 横向滚动条永不需要（文本已按宽度省略），关掉它可避免「横条挤高度 →
        # 竖条又复活」的级联，也不会在侧栏底部多出一条灰杠。
        self._recent_scroll.setHorizontalScrollBarPolicy(_BAR_OFF)
        self._recent_scroll.viewport().setAutoFillBackground(False)
        self._recent_scroll.setStyleSheet(
            "QScrollArea{background:transparent;border:none;}"
            "QScrollArea > QWidget > QWidget{background:transparent;}")

        self._recent_container = QWidget()
        self._recent_container.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._recent_container.setStyleSheet(
            "background:transparent;border:none;")
        self._recent_container.setAutoFillBackground(False)
        self._recent_layout = QVBoxLayout(self._recent_container)
        self._recent_layout.setContentsMargins(0, 6, 0, 0)
        self._recent_layout.setSpacing(10)
        self._recent_layout.setAlignment(_ALIGN_TOP)
        self._recent_scroll.setWidget(self._recent_container)
        recent_side.addWidget(self._recent_scroll)
        content.addLayout(recent_side, 0)

        # ── 右侧主区：标题与打开文件入口 ─────────────────────────────
        main = QVBoxLayout()
        main.setAlignment(_ALIGN_HCENTER)
        main.setSpacing(6)

        self._title_label = QLabel("Lake View")
        self._title_label.setAlignment(_ALIGN_HCENTER)
        self._subtitle_label = QLabel("文档查看器")
        self._subtitle_label.setAlignment(_ALIGN_HCENTER)
        main.addWidget(self._title_label)
        main.addWidget(self._subtitle_label)

        main.addSpacing(22)
        btn_open = QPushButton("打开文件")
        btn_open.setMinimumSize(220, 42)
        btn_open.setCursor(_POINTING_HAND)
        btn_open.clicked.connect(
            lambda _checked=False: self.open_file_dialog_requested.emit())
        main.addWidget(btn_open, alignment=_ALIGN_HCENTER)
        content.addLayout(main, 1)

        root.addLayout(content)

        # 底部弹性留白：与顶部留白对称，让内容保持垂直居中
        root.addSpacerItem(QSpacerItem(0, 16, _QSP_MIN, _QSP_EXP))

    # ── 最近打开链接列表 ────────────────────────────────────────────
    def refresh_recent(self):
        """重建侧栏最近文件条目（读取 config，跳过已不存在的文件）。

        只读地展示本地路径文本，不读取、不生成、不缓存任何缩略图。
        """
        while self._recent_layout.count():
            item = self._recent_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._recent_links = []
        self._empty_label = None

        qss = _recent_link_qss(self._dark)
        shown = 0
        for path in self._config.get_recent_files():
            if shown >= _MAX_RECENTS:
                break
            if not os.path.exists(path):
                continue
            button = self._make_link(path, qss)
            self._recent_layout.addWidget(button)
            shown += 1

        if shown == 0:
            self._empty_label = QLabel("暂无最近文件")
            self._empty_label.setStyleSheet(
                "QLabel{font-size:12px;color:%s;}"
                % ("#8a8a8a" if self._dark else "#bbbbbb"))
            self._recent_layout.addWidget(self._empty_label)

    def _make_link(self, path: str, qss=None) -> RecentLinkButton:
        """构造一个按钮式最近文件条目（纯文本，无图标）。"""
        display = self._elide(self._local_display_path(path), _RECENT_LINK_W)
        button = RecentLinkButton(path, display, self._recent_container)
        button.setStyleSheet(qss if qss is not None else
                             _recent_link_qss(self._dark))
        button.open_requested.connect(self._on_link_clicked)
        self._recent_links.append((path, button))
        return button

    @staticmethod
    def _local_display_path(path: str) -> str:
        """把任意路径规范成「本地绝对路径」文本（**不含 file:/// 前缀**）。

        ``QUrl.fromLocalFile(...).toLocalFile()`` 负责把 URL 形式转回本地路径；
        再 ``os.path.normpath`` 统一成 ``C:\\dir\\file.pdf`` 这种 Windows 写法
        （处理正斜杠、``..``、双分隔符）。
        """
        absolute = os.path.abspath(path)
        try:
            local = QUrl.fromLocalFile(absolute).toLocalFile() or absolute
        except Exception:
            local = absolute
        try:
            return os.path.normpath(local)
        except Exception:
            return local

    def _on_link_clicked(self, path: str):
        """点击条目 -> 打开对应本地文件（不存在则忽略）。"""
        if path and os.path.exists(path):
            self.open_file_requested.emit(path)

    # ── 主题 ────────────────────────────────────────────────────────
    def apply_theme(self, dark: bool) -> None:
        """按深浅主题刷新标题 / 副标题 / 空态文案 / 所有条目配色。

        Args:
            dark: True=深色（浅字浅 hover），False=浅色（深字浅灰 hover）。

        云母模式只改根节点背景（``QWidget#start_page_root``），不会与本方法冲突；
        恢复云母时根节点样式被还原，条目配色仍由本方法负责。
        """
        dark = bool(dark)
        self._dark = dark
        title_color = "#f0f0f0" if dark else "#1c1c1c"
        sub_color = "#a0a0a0" if dark else "#888888"
        side_title_color = "#a8a8a8" if dark else "#666666"
        empty_color = "#8a8a8a" if dark else "#bbbbbb"
        try:
            self._title_label.setStyleSheet(
                "QLabel{font-size:32px;font-weight:600;color:%s;}"
                % title_color)
            self._subtitle_label.setStyleSheet(
                "QLabel{font-size:14px;color:%s;}" % sub_color)
            self._recent_title.setStyleSheet(
                "QLabel{font-size:13px;color:%s;font-weight:600;}"
                % side_title_color)
        except RuntimeError:
            return
        qss = _recent_link_qss(dark)
        for _path, button in self._recent_links:
            try:
                button.setStyleSheet(qss)
            except RuntimeError:
                continue
        if self._empty_label is not None:
            try:
                self._empty_label.setStyleSheet(
                    "QLabel{font-size:12px;color:%s;}" % empty_color)
            except RuntimeError:
                pass

    @property
    def is_dark(self) -> bool:
        """最近一次应用的主题是否为深色。"""
        return bool(self._dark)

    # ── 辅助：文本省略 ──────────────────────────────────────────────
    def _elide(self, text: str, width: int) -> str:
        """按宽度用省略号压缩路径文本（中间省略，保留盘符与文件名）。"""
        metrics = QFontMetrics(self.font())
        return metrics.elidedText(text, _ELIDE_MIDDLE, width)
