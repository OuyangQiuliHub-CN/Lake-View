#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PPT 式放映模块

提供全屏放映能力：透明浮动工具条（自动隐藏）、快速视图（缩略图导航）、
手动/自动/循环翻页，以及放映设置对话框。

设计要点
--------
* 本模块是纯增量模块，只依赖主窗口的既有属性，不改变主窗口结构。
  主窗口只需做三处挂接：
      1) self.slideshow = SlideshowController(self, self.config)
      2) 菜单 / 快捷键 → self.slideshow.start() / show_settings_dialog()
      3) keyPressEvent 开头：if self.slideshow.handle_key(event): return
* 状态机：IDLE -> (MANUAL | PLAYING) <-> PAUSED -> IDLE
      MANUAL  = 放映中，自动翻页关闭（默认）
      PLAYING = 放映中，自动翻页定时器运行中
      PAUSED  = 放映中，自动翻页已暂停（含"播到末页且未开循环"）
* 定时器共 3 个：自动翻页 / 工具条空闲隐藏 / 缩略图分批加载。
  全部在进入放映时启动、退出放映时停止，不留悬挂定时器。
* 缩略图复用 gui.lake_view.ThumbnailThread（惰性导入以避开循环导入），
  不另起一套缩略图生成逻辑。

坐标 / 缩放约定
---------------
放映期间页面一律走渲染器的 fit_to_window()（整页可见），不做位图拉伸。
渲染清晰度由 pdf_renderer 内部 "目标实际倍率 x devicePixelRatio" 的机制保证，
本模块不参与任何像素级换算，避免出现第二个缩放真相源。
"""

from __future__ import annotations

import os
import tempfile
import time
from enum import Enum
from typing import Any, Dict, List, Optional

from gui._qt_compat import (
    QByteArray,
    QEvent,
    QObject,
    QPropertyAnimation,
    QPointF,
    QSize,
    QTimer,
    Qt,
    pyqtSignal,
)
from gui._qt_compat import QCursor, QIcon
from gui._qt_compat import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

try:  # 正常以包 / 项目根路径导入
    from utils.config import AppConfig
except ImportError:  # pragma: no cover - 极端打包环境下的兜底
    AppConfig = None  # type: ignore[assignment]

# 放映批注功能（M 版特性）：导入失败时降级为 None，放映仍可用只是无批注。
try:
    from gui.annotation import (
        AnnotationLayer,
        AnnotationToolbar,
        PEN_WIDTH,
        HIGHLIGHTER_WIDTH,
    )
except Exception:  # pragma: no cover - 极端打包环境下的兜底
    AnnotationLayer = None  # type: ignore[assignment]
    AnnotationToolbar = None  # type: ignore[assignment]
    PEN_WIDTH = 3.0  # type: ignore[assignment]
    HIGHLIGHTER_WIDTH = 16.0  # type: ignore[assignment]


# ────────────────────────────────────────────────────────────────
#  常量
# ────────────────────────────────────────────────────────────────

MIN_INTERVAL_SEC = 1        # 自动翻页间隔下限（秒）
MAX_INTERVAL_SEC = 3600     # 自动翻页间隔上限（秒，1 小时）
DEFAULT_INTERVAL_SEC = 6    # 自动翻页间隔默认值（秒）

TOOLBAR_HIDE_DELAY_MS = 2500    # 鼠标静止多久后隐藏工具条
TOOLBAR_FADE_MS = 220           # 工具条淡入 / 淡出时长
TOOLBAR_BOTTOM_MARGIN = 28      # 工具条距屏幕底部距离
ANNOT_TOOLBAR_TOP_MARGIN = 24    # 批注调色板距屏幕顶部距离

QUICK_VIEW_WIDTH = 200          # 快速视图宽度
QUICK_VIEW_MARGIN = 16          # 快速视图边距
QUICK_VIEW_ICON = QSize(72, 96)  # 快速视图里的缩略图尺寸

THUMB_TICK_MS = 20              # 缩略图分批加载节拍
THUMB_BATCH_SIZE = 3            # 每批生成几张缩略图
THUMB_MAX_PAGES = 1000          # 超过此页数只列表、不生成缩略图
THUMB_MAX_EDGE_PX = 200         # 缩略图源位图的最长边像素上限

# 放映中被吞掉的按键：F5 会重复进入放映，F11 会把全屏切掉
SWALLOWED_KEYS = (Qt.Key.Key_F5, Qt.Key.Key_F11)

NEXT_KEYS = (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Space,
             Qt.Key.Key_PageDown, Qt.Key.Key_Enter, Qt.Key.Key_Return)
PREV_KEYS = (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_PageUp,
             Qt.Key.Key_Backspace)

# 只有"真实用户输入"才会唤醒工具条。
#
# 必须白名单而不是"非浮层事件全部处理"：显示浮层、跑透明度动画本身就会
# 产生 Move / ScrollPrepare / ToolTipChange 等一系列 Qt 内部事件，
# 若对这些事件也调用 _reset_idle_timer()，就会形成
#   _fade() → animation.start() → Qt 事件 → eventFilter → _reset_idle_timer()
#   → _show_toolbar() → _fade() → ...
# 的无限递归。
USER_INPUT_EVENTS = (
    QEvent.Type.MouseMove,
    QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonRelease,
    QEvent.Type.MouseButtonDblClick,
    QEvent.Type.Wheel,
    QEvent.Type.KeyPress,
    QEvent.Type.KeyRelease,
)

# 判定"用户真的动了鼠标"的位移阈值（像素，全局坐标）。
#
# 浮层显隐会让 Qt / Windows 重新派发一次鼠标事件：控件在光标下被隐藏或显示时，
# 系统会补发一个 MouseMove 来刷新 hover，其坐标与上一次完全相同。
# 原来的实现里 MouseMove 无条件 _reset_idle_timer()，于是
#   隐藏 → 补发 MouseMove → 立刻重新显示 → 2.5s 后再隐藏 → ...
# 表现为"工具条永远不自动隐藏"。合成事件的位移恒为 0，用位移阈值即可滤掉。
MOUSE_MOVE_THRESHOLD_PX = 4

# 程序以 console=False 打包，print() 用户看不到，放映相关的诊断写日志文件。
SLIDESHOW_LOG_PATH = os.path.join(tempfile.gettempdir(), "lakeview_slideshow.log")


def _log(message: str) -> None:
    """追加一行放映诊断日志（异常一律吞掉，绝不影响放映本身）"""
    try:
        with open(SLIDESHOW_LOG_PATH, "a", encoding="utf-8",
                  errors="replace") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), message))
    except Exception:
        pass


# ────────────────────────────────────────────────────────────────
#  纯逻辑（可脱离 GUI 单测）
# ────────────────────────────────────────────────────────────────

def clamp_interval(seconds: Any) -> int:
    """把任意输入夹到合法的自动翻页间隔（秒）

    校验的唯一真相源是 AppConfig.clamp_slideshow_interval()；
    只有在该模块导入失败（极端打包环境）时才退回本地常量。

    Args:
        seconds: 期望的间隔秒数，可以是任意类型

    Returns:
        int: [MIN_INTERVAL_SEC, MAX_INTERVAL_SEC] 区间内的秒数
    """
    if AppConfig is not None:
        try:
            return int(AppConfig.clamp_slideshow_interval(seconds))
        except Exception:
            pass
    try:
        value = int(seconds)
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_SEC
    return max(MIN_INTERVAL_SEC, min(value, MAX_INTERVAL_SEC))


def resolve_next_page(current_page: int, total_pages: int,
                      loop: bool = False) -> Optional[int]:
    """计算"下一页"的页号

    Args:
        current_page: 当前页号（0-based）
        total_pages: 总页数
        loop: 到达末页后是否回到首页

    Returns:
        Optional[int]: 下一页页号；无法前进（已在末页且不循环）时返回 None
    """
    if total_pages <= 0:
        return None
    if current_page < 0:
        return 0
    if current_page >= total_pages:
        # 越界输入：循环时回到首页，否则视为无法前进
        return 0 if loop else None
    if current_page + 1 < total_pages:
        return current_page + 1
    return 0 if loop else None


def resolve_prev_page(current_page: int, total_pages: int,
                      loop: bool = False) -> Optional[int]:
    """计算"上一页"的页号

    Args:
        current_page: 当前页号（0-based）
        total_pages: 总页数
        loop: 在首页时是否跳到末页

    Returns:
        Optional[int]: 上一页页号；无法后退（已在首页且不循环）时返回 None
    """
    if total_pages <= 0:
        return None
    if current_page > total_pages - 1:
        return total_pages - 1
    if current_page <= 0:
        # 已在首页（或越界为负）
        return total_pages - 1 if loop else None
    return current_page - 1


class SlideshowState(Enum):
    """放映状态机的状态"""

    IDLE = 0     # 未放映
    MANUAL = 1   # 放映中，手动翻页（自动翻页关闭）
    PLAYING = 2  # 放映中，自动翻页定时器运行中
    PAUSED = 3   # 放映中，自动翻页已暂停


# ────────────────────────────────────────────────────────────────
#  透明浮动工具条
# ────────────────────────────────────────────────────────────────

class SlideshowToolbar(QFrame):
    """放映时的透明浮动工具条

    只负责外观与信号发射；定时隐藏逻辑由控制器统一调度，
    避免"工具条自己管自己"导致退出放映后仍有定时器在跑。
    """

    prev_requested = pyqtSignal()
    next_requested = pyqtSignal()
    toggle_play_requested = pyqtSignal()
    quick_view_requested = pyqtSignal()
    annotation_toggled = pyqtSignal(bool)
    exit_requested = pyqtSignal()

    STYLE = """
        QFrame#slideshowToolbar {
            background-color: rgba(28, 28, 30, 175);
            border: 1px solid rgba(255, 255, 255, 45);
            border-radius: 9px;
        }
        QFrame#slideshowToolbar QPushButton {
            color: #f2f2f2;
            background-color: transparent;
            border: none;
            border-radius: 6px;
            padding: 7px 13px;
            font-size: 13px;
        }
        QFrame#slideshowToolbar QPushButton:hover {
            background-color: rgba(255, 255, 255, 45);
        }
        QFrame#slideshowToolbar QPushButton:pressed {
            background-color: rgba(255, 255, 255, 70);
        }
        QFrame#slideshowToolbar QPushButton:disabled {
            color: #7a7a7a;
        }
        QFrame#slideshowToolbar QLabel#toolbarSeparator {
            color: rgba(255, 255, 255, 60);
            font-size: 13px;
            padding: 0 2px;
        }
        QFrame#slideshowToolbar QLabel#pageIndicator {
            color: #ffffff;
            font-size: 13px;
            font-weight: bold;
            padding: 0 10px;
            min-width: 64px;
            qproperty-alignment: AlignCenter;
        }
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("slideshowToolbar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(self.STYLE)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(4)

        self.prev_button = self._make_button("上一页", "上一页 (← / ↑ / PageUp)")
        self.prev_button.clicked.connect(self.prev_requested.emit)
        layout.addWidget(self.prev_button)

        self.page_label = QLabel("0 / 0", self)
        self.page_label.setObjectName("pageIndicator")
        layout.addWidget(self.page_label)

        self.next_button = self._make_button("下一页", "下一页 (→ / ↓ / 空格 / PageDown)")
        self.next_button.clicked.connect(self.next_requested.emit)
        layout.addWidget(self.next_button)

        layout.addWidget(self._make_separator())

        self.play_button = self._make_button("播放", "开始自动翻页 (P)")
        self.play_button.clicked.connect(self.toggle_play_requested.emit)
        layout.addWidget(self.play_button)

        self.quick_view_button = self._make_button("页面", "快速视图：缩略图导航 (G)")
        self.quick_view_button.setCheckable(True)
        self.quick_view_button.clicked.connect(self.quick_view_requested.emit)
        layout.addWidget(self.quick_view_button)

        self.annotation_button = self._make_button("批注", "批注模式开关 (A)")
        self.annotation_button.setCheckable(True)
        self.annotation_button.clicked.connect(
            lambda checked: self.annotation_toggled.emit(checked))
        layout.addWidget(self.annotation_button)

        layout.addWidget(self._make_separator())

        self.exit_button = self._make_button("退出", "退出放映 (Esc)")
        self.exit_button.clicked.connect(self.exit_requested.emit)
        layout.addWidget(self.exit_button)

    # ── 构建辅助 ──

    def _make_button(self, text: str, tooltip: str) -> QPushButton:
        """创建一个统一样式的工具条按钮"""
        button = QPushButton(text, self)
        button.setToolTip(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def _make_separator(self) -> QLabel:
        """创建一个竖线分隔符"""
        separator = QLabel("|", self)
        separator.setObjectName("toolbarSeparator")
        return separator

    # ── 外部接口 ──

    def set_page_text(self, current_page: int, total_pages: int) -> None:
        """更新页码显示（1-based / 总数）"""
        self.page_label.setText(f"{current_page + 1} / {max(total_pages, 0)}")

    def set_playing(self, playing: bool) -> None:
        """根据播放状态切换播放按钮文案"""
        self.play_button.setText("暂停" if playing else "播放")
        self.play_button.setToolTip(
            "暂停自动翻页 (P)" if playing else "开始自动翻页 (P)")

    def set_quick_view_checked(self, checked: bool) -> None:
        """同步"页面"按钮的按下态"""
        self.quick_view_button.setChecked(bool(checked))

    def set_annotation_checked(self, checked: bool) -> None:
        """同步"批注"按钮的按下态（阻断信号避免与控制器回环）"""
        self.annotation_button.blockSignals(True)
        self.annotation_button.setChecked(bool(checked))
        self.annotation_button.blockSignals(False)

    def contains_cursor(self) -> bool:
        """光标是否悬停在本工具条（含子控件）上

        用几何判断而不是 underMouse()，后者在控件刚显示、鼠标尚未移动时
        可能来不及更新。
        """
        if not self.isVisible():
            return False
        try:
            return self.rect().contains(self.mapFromGlobal(QCursor.pos()))
        except Exception:
            return bool(self.underMouse())


# ────────────────────────────────────────────────────────────────
#  快速视图（缩略图导航面板）
# ────────────────────────────────────────────────────────────────

class QuickViewPanel(QFrame):
    """放映中的快速视图：页面缩略图导航面板"""

    page_selected = pyqtSignal(int)

    STYLE = """
        QFrame#quickViewPanel {
            background-color: rgba(24, 24, 26, 215);
            border: 1px solid rgba(255, 255, 255, 45);
            border-radius: 9px;
        }
        QLabel#quickViewTitle {
            color: #dddddd;
            font-size: 12px;
            padding: 4px 2px 2px 2px;
        }
        QListWidget#quickViewList {
            background-color: transparent;
            border: none;
            color: #cccccc;
            font-size: 12px;
            outline: none;
        }
        QListWidget#quickViewList::item {
            padding: 5px 6px;
            border-radius: 4px;
            margin: 1px 2px;
        }
        QListWidget#quickViewList::item:hover {
            background-color: rgba(255, 255, 255, 35);
        }
        QListWidget#quickViewList::item:selected {
            background-color: rgba(70, 130, 220, 150);
            color: #ffffff;
        }
        QListWidget#quickViewList QScrollBar:vertical {
            background-color: transparent;
            width: 8px;
            margin: 0;
        }
        QListWidget#quickViewList QScrollBar::handle:vertical {
            background-color: rgba(255, 255, 255, 70);
            border-radius: 4px;
            min-height: 24px;
        }
        QListWidget#quickViewList QScrollBar::add-line:vertical,
        QListWidget#quickViewList QScrollBar::sub-line:vertical {
            background: none;
            height: 0;
        }
        QListWidget#quickViewList QScrollBar::add-page:vertical,
        QListWidget#quickViewList QScrollBar::sub-page:vertical {
            background: none;
        }
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("quickViewPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(self.STYLE)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        title = QLabel("快速视图", self)
        title.setObjectName("quickViewTitle")
        layout.addWidget(title)

        self.list_widget = QListWidget(self)
        self.list_widget.setObjectName("quickViewList")
        self.list_widget.setViewMode(QListWidget.ViewMode.ListMode)
        self.list_widget.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list_widget.setSpacing(2)
        self.list_widget.setIconSize(QUICK_VIEW_ICON)
        self.list_widget.setMovement(QListWidget.Movement.Static)
        self.list_widget.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.list_widget.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list_widget.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self.list_widget)

        hint = QLabel("点击缩略图跳转，G 键开关", self)
        hint.setObjectName("quickViewTitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)

    # ── 外部接口 ──

    def populate(self, total_pages: int, current_page: int = 0) -> None:
        """按页数重建列表项（缩略图由控制器异步填充）"""
        self.list_widget.clear()
        for i in range(max(total_pages, 0)):
            item = QListWidgetItem(f"第 {i + 1} 页")
            item.setData(Qt.ItemDataRole.UserRole, i)
            item.setToolTip(f"第 {i + 1} 页")
            item.setSizeHint(QSize(QUICK_VIEW_WIDTH - 56, 100))
            self.list_widget.addItem(item)
        self.set_current_page(current_page)

    def set_current_page(self, page_index: int) -> None:
        """高亮并滚动到指定页"""
        count = self.list_widget.count()
        if count <= 0:
            return
        index = max(0, min(int(page_index), count - 1))
        self.list_widget.setCurrentRow(index)
        item = self.list_widget.item(index)
        if item is not None:
            self.list_widget.scrollToItem(
                item, QAbstractItemView.ScrollHint.EnsureVisible)

    def set_page_icon(self, page_index: int, icon: QIcon) -> None:
        """给某一页设置缩略图（由缩略图线程回调）"""
        if page_index < 0 or page_index >= self.list_widget.count():
            return
        item = self.list_widget.item(page_index)
        if item is not None:
            item.setIcon(icon)

    def contains_cursor(self) -> bool:
        """光标是否悬停在本面板上"""
        if not self.isVisible():
            return False
        try:
            return self.rect().contains(self.mapFromGlobal(QCursor.pos()))
        except Exception:
            return bool(self.underMouse())

    # ── 内部 ──

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        """列表项点击 → 发出跳转信号"""
        page_index = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(page_index, int) and page_index >= 0:
            self.page_selected.emit(page_index)


# ────────────────────────────────────────────────────────────────
#  放映设置对话框
# ────────────────────────────────────────────────────────────────

class SlideshowSettingsDialog(QDialog):
    """放映设置对话框

    读写 utils.config.AppConfig 中的三项放映配置：
      - slideshow_auto_advance : 放映时是否自动翻页（默认关闭）
      - slideshow_interval     : 自动翻页间隔（秒，默认 6）
      - slideshow_loop         : 到末页是否循环回首页
    """

    def __init__(self, config, parent: Optional[QWidget] = None):
        """
        Args:
            config: utils.config.AppConfig 实例
            parent: 父窗口，用于模态归属、居中与图标继承
        """
        super().__init__(parent)

        self.config = config
        self.saved: bool = False

        self.setWindowTitle("放映设置")
        self.setModal(True)
        self.setMinimumWidth(380)

        if parent is not None:
            parent_icon = parent.windowIcon()
            if parent_icon is not None and not parent_icon.isNull():
                self.setWindowIcon(parent_icon)

        self._build_ui()
        self._load_from_config()

    def _build_ui(self) -> None:
        """构建界面"""
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 12)
        root_layout.setSpacing(12)

        group = QGroupBox("自动翻页", self)
        form_layout = QFormLayout(group)
        form_layout.setContentsMargins(12, 12, 12, 12)
        form_layout.setSpacing(10)

        self.auto_advance_box = QCheckBox("放映时自动翻页", group)
        self.auto_advance_box.setToolTip("默认关闭；开启后按下面的间隔自动翻页")
        self.auto_advance_box.toggled.connect(self._on_auto_advance_toggled)
        form_layout.addRow(self.auto_advance_box)

        self.interval_spin = QSpinBox(group)
        self.interval_spin.setRange(MIN_INTERVAL_SEC, MAX_INTERVAL_SEC)
        self.interval_spin.setSuffix(" 秒")
        self.interval_spin.setToolTip("每一页停留的秒数")
        self.interval_label = QLabel("翻页间隔(秒):", group)
        form_layout.addRow(self.interval_label, self.interval_spin)

        self.loop_box = QCheckBox("到末页后循环回首页", group)
        self.loop_box.setToolTip("关闭时，播到最后一页会自动暂停")
        form_layout.addRow(self.loop_box)

        root_layout.addWidget(group)

        hint = QLabel(
            "提示: 放映中可用 P 键随时开关自动翻页（该操作不会改写这里的设置）。\n"
            "快捷键: F5 进入放映，Esc 退出，G 开关快速视图。",
            self
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #666666;")
        root_layout.addWidget(hint)

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self
        )
        ok_button = button_box.button(QDialogButtonBox.StandardButton.Ok)
        cancel_button = button_box.button(QDialogButtonBox.StandardButton.Cancel)
        if ok_button is not None:
            ok_button.setText("确定")
            ok_button.setDefault(True)
        if cancel_button is not None:
            cancel_button.setText("取消")
        button_box.accepted.connect(self._on_accept)
        button_box.rejected.connect(self.reject)
        root_layout.addWidget(button_box)

    def _load_from_config(self) -> None:
        """从配置载入当前值"""
        auto_advance = False
        interval_sec = DEFAULT_INTERVAL_SEC
        loop = False
        try:
            auto_advance = bool(self.config.is_slideshow_auto_advance())
            interval_sec = int(self.config.get_slideshow_interval())
            loop = bool(self.config.is_slideshow_loop())
        except Exception as e:
            print(f"读取放映设置失败，使用默认值: {e}")

        interval_sec = clamp_interval(interval_sec)

        self.auto_advance_box.setChecked(auto_advance)
        self.interval_spin.setValue(interval_sec)
        self.loop_box.setChecked(loop)
        self._on_auto_advance_toggled(auto_advance)

    def _on_auto_advance_toggled(self, checked: bool) -> None:
        """关闭自动翻页时禁用间隔设置，避免歧义"""
        self.interval_spin.setEnabled(bool(checked))
        self.interval_label.setEnabled(bool(checked))

    def _on_accept(self) -> None:
        """保存配置并关闭"""
        auto_advance = self.auto_advance_box.isChecked()
        interval_sec = self.interval_spin.value()
        loop = self.loop_box.isChecked()

        try:
            self.config.set_slideshow_auto_advance(auto_advance)
            self.config.set_slideshow_interval(interval_sec)
            self.config.set_slideshow_loop(loop)
        except Exception as e:
            QMessageBox.critical(self, "保存失败", f"无法保存放映设置:\n{e}")
            return

        self.saved = True
        self.accept()


# ────────────────────────────────────────────────────────────────
#  放映控制器
# ────────────────────────────────────────────────────────────────

class SlideshowController(QObject):
    """PPT 式放映控制器

    负责：全屏切换与状态保存 / 还原、状态机、三个定时器的生命周期、
    透明工具条的自动隐藏、快速视图的构建与缩略图加载、键盘与鼠标翻页。
    """

    def __init__(self, main_window: QWidget, config=None,
                 parent: Optional[QObject] = None):
        """
        Args:
            main_window: LakeViewViewer 主窗口实例
            config: utils.config.AppConfig 实例；None 时取 main_window.config
            parent: QObject 父对象
        """
        super().__init__(parent)

        self.main_window = main_window
        self.config = config if config is not None else getattr(main_window, "config", None)

        self.state: SlideshowState = SlideshowState.IDLE
        self._saved_state: Dict[str, Any] = {}

        # 运行时（不写回配置）的放映参数，初值取配置
        self._auto_advance: bool = self._config_auto_advance()
        self._interval_sec: int = self._config_interval()
        self._loop: bool = self._config_loop()
        # 上一次从配置里读到的"自动翻页"值，用于区分
        # "用户改了设置" 与 "用户在放映中用 P 键临时切换"，
        # 详见 reload_config() 的注释。
        self._config_auto_seen: bool = self._auto_advance

        # ── 定时器 1：自动翻页 ──
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(False)
        self._auto_timer.timeout.connect(self._on_auto_tick)

        # ── 定时器 2：工具条空闲隐藏 ──
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._on_idle_timeout)

        # ── 定时器 3：缩略图分批加载 ──
        self._thumb_timer = QTimer(self)
        self._thumb_timer.setSingleShot(False)
        self._thumb_timer.timeout.connect(self._load_thumbnail_batch)

        self._thumb_queue: List[int] = []
        self._thumb_threads: List[Any] = []
        self._thumbnail_thread_cls = None

        self.toolbar: Optional[SlideshowToolbar] = None
        self.quick_view: Optional[QuickViewPanel] = None
        self.annotation_layer: Optional["AnnotationLayer"] = None
        self.annotation_toolbar: Optional["AnnotationToolbar"] = None
        self.annotation_active: bool = False
        self._app: Optional[QApplication] = None
        self._filter_installed: bool = False
        # 浮层调整的重入深度，>0 表示正在调整浮层（见 _reset_idle_timer）
        self._ui_sync_depth: int = 0
        # 上一次"唤醒工具条"时的鼠标全局坐标，用于滤掉显隐补发的合成 MouseMove
        self._mouse_ref_pos: Optional[QPointF] = None
        # 放映子进程钩子：退出放映（stop）后由调用方回调。默认为 None，
        # 主进程不设置，行为完全不变；放映子进程借此在 Esc 退出后结束自身。
        self.on_stop: Optional[Any] = None

    # ══════════════════════════════════════════════════════════
    #  配置读取（全部带兜底，配置不可用时退回默认值）
    # ══════════════════════════════════════════════════════════

    def _config_auto_advance(self) -> bool:
        """读取"是否自动翻页"，配置不可用时返回 False（默认关闭）"""
        try:
            return bool(self.config.is_slideshow_auto_advance())
        except Exception:
            return False

    def _config_interval(self) -> int:
        """读取自动翻页间隔（秒）"""
        try:
            return clamp_interval(self.config.get_slideshow_interval())
        except Exception:
            return DEFAULT_INTERVAL_SEC

    def _config_loop(self) -> bool:
        """读取"是否循环"，配置不可用时返回 False"""
        try:
            return bool(self.config.is_slideshow_loop())
        except Exception:
            return False

    def reload_config(self) -> None:
        """重新从配置载入放映参数（设置对话框保存后调用）

        间隔与循环无条件重载；"自动翻页"只在**配置值真的变了**时才覆盖
        运行时状态。

        这样做的原因：放映中按 P 键手动开始的播放只是运行时行为，不会
        写回配置，因此配置里的"自动翻页"仍是未勾选。若这里无条件以配置
        为准，用户只想把间隔从 6 秒改成 12 秒，保存后放映却莫名其妙停了
        ——这是明显的体验问题。

        Returns:
            None
        """
        previous_auto = self._config_auto_seen
        current_auto = self._config_auto_advance()
        self._config_auto_seen = current_auto

        self._interval_sec = self._config_interval()
        self._loop = self._config_loop()

        if not self.is_active():
            self._auto_advance = current_auto
            return

        if current_auto != previous_auto:
            # 用户在设置里显式改了这一项，以设置为准
            self._auto_advance = current_auto

        if self._auto_advance:
            if self.state == SlideshowState.PLAYING:
                # 状态未变时 _set_state 会提前返回，这里手动应用新间隔
                self._start_auto_timer()
            self._set_state(SlideshowState.PLAYING)
        else:
            self._auto_timer.stop()
            self._set_state(SlideshowState.MANUAL)

    # ══════════════════════════════════════════════════════════
    #  状态机
    # ══════════════════════════════════════════════════════════

    def is_active(self) -> bool:
        """是否处于放映中"""
        return self.state != SlideshowState.IDLE

    def is_playing(self) -> bool:
        """自动翻页定时器是否正在运行"""
        return self.state == SlideshowState.PLAYING

    def _set_state(self, new_state: SlideshowState) -> None:
        """切换状态，并同步随之而来的定时器与工具条外观"""
        if self.state == new_state:
            self._sync_toolbar()
            return

        self.state = new_state
        if new_state == SlideshowState.PLAYING:
            self._start_auto_timer()
        else:
            self._auto_timer.stop()
        self._sync_toolbar()

    def _start_auto_timer(self) -> None:
        """按当前间隔（重新）启动自动翻页定时器"""
        self._auto_timer.stop()
        self._auto_timer.setInterval(max(1, self._interval_sec) * 1000)
        self._auto_timer.start()

    def _restart_auto_timer(self) -> None:
        """手动翻页后重启定时器，避免刚翻页就被定时器立刻翻走"""
        if self.state == SlideshowState.PLAYING:
            self._start_auto_timer()

    # ══════════════════════════════════════════════════════════
    #  生命周期：进入 / 退出
    # ══════════════════════════════════════════════════════════

    def start(self, start_page: Optional[int] = None) -> bool:
        """进入放映

        Args:
            start_page: 起始页号（0-based）；None 表示从当前页开始

        Returns:
            bool: 是否成功进入放映
        """
        if self.is_active():
            return False
        if self.main_window is None:
            return False
        if self.total_pages() <= 0:
            return False

        # 进入前重新读一次配置，保证与"放映设置"的最新结果一致
        self._auto_advance = self._config_auto_advance()
        self._config_auto_seen = self._auto_advance
        self._interval_sec = self._config_interval()
        self._loop = self._config_loop()

        self._mouse_ref_pos = None
        try:
            self._save_window_state()
            self._build_overlays()
            self._install_global_filter()
            self._enter_fullscreen()
            self._apply_slideshow_view(start_page)
            self._set_state(
                SlideshowState.PLAYING if self._auto_advance
                else SlideshowState.MANUAL)
            self._reset_idle_timer()
            _log("进入放映: 共 %d 页, 起始页 %d, 自动翻页=%s, 循环=%s, 日志=%s"
                 % (self.total_pages(), self.current_page(),
                    self._auto_advance, self._loop, SLIDESHOW_LOG_PATH))
            return True
        except Exception as e:
            print(f"进入放映失败: {e}")
            import traceback
            traceback.print_exc()
            # 失败时尽最大努力还原现场，绝不留下半截放映态
            try:
                self.stop()
            except Exception:
                pass
            return False

    def stop(self) -> None:
        """退出放映并完整还原进入前的窗口状态（可重入、幂等）"""
        if not self.is_active():
            # 即便不在放映中也清理一次，防止异常路径残留浮层
            self._teardown_overlays()
            return

        # 1) 停掉全部定时器 —— "不留悬挂定时器"的关键
        self._auto_timer.stop()
        self._idle_timer.stop()
        self._thumb_timer.stop()
        # 鼠标参考点归位，下次进入放映重新建立基准
        self._mouse_ref_pos = None
        _log("退出放映: 停在 %d / %d 页" % (self.current_page() + 1,
                                           self.total_pages()))

        # 2) 摘掉全局事件过滤器
        self._remove_global_filter()

        # 3) 取消缩略图加载
        self._cancel_thumbnails()

        # 4) 销毁浮层
        self._teardown_overlays()

        # 5) 状态归位
        self.state = SlideshowState.IDLE

        # 6) 还原窗口外观与页面显示
        try:
            self._exit_fullscreen()
            self._restore_window_state()
        except Exception as e:
            print(f"还原放映前的窗口状态失败: {e}")
            import traceback
            traceback.print_exc()

        self._sync_main_window_page_list()

        # 放映子进程钩子：退出放映后由调用方决定后续行为
        # （例如放映子进程借它结束整个进程）。主进程不设置 on_stop，无副作用。
        if callable(self.on_stop):
            try:
                self.on_stop()
            except Exception:
                pass

    def toggle_play(self) -> None:
        """切换自动翻页的播放 / 暂停（仅运行时生效，不写回配置）"""
        if not self.is_active():
            return
        if self.state == SlideshowState.PLAYING:
            self._set_state(SlideshowState.PAUSED)
        else:
            # MANUAL / PAUSED 都进入 PLAYING
            self._auto_advance = True
            self._set_state(SlideshowState.PLAYING)

    def toggle_quick_view(self) -> None:
        """开关快速视图面板"""
        if not self.is_active() or self.quick_view is None:
            return
        if self.quick_view.isVisible():
            self._hide_quick_view()
        else:
            self._show_quick_view()
        self._reposition_overlays()
        self._reset_idle_timer()

    # ══════════════════════════════════════════════════════════
    #  放映批注
    # ══════════════════════════════════════════════════════════

    def toggle_annotation(self) -> None:
        """切换批注模式开关"""
        self.set_annotation_active(not self.annotation_active)

    def set_annotation_active(self, on: bool) -> None:
        """开启 / 关闭批注模式

        开启：批注层开始捕获鼠标 / 笔绘制，顶部调色板出现；
        关闭：批注层恢复鼠标透明（事件交回渲染视图以便平移 / 缩放），
        但已绘制批注保持可见，调色板隐藏。
        """
        if not self.is_active():
            return
        self.annotation_active = bool(on)
        if self.annotation_layer is not None:
            try:
                self.annotation_layer.set_active(self.annotation_active)
                self.annotation_layer.set_page(self.current_page())
            except Exception:
                pass
        if self.annotation_toolbar is not None:
            try:
                self.annotation_toolbar.setVisible(self.annotation_active)
                if self.annotation_active:
                    self._sync_annotation_geometry()
                    self.annotation_toolbar.raise_()
            except Exception:
                pass
        if self.toolbar is not None:
            try:
                self.toolbar.set_annotation_checked(self.annotation_active)
            except Exception:
                pass
        self._reposition_overlays()
        self._reset_idle_timer()

    def _annotation_set_tool(self, tool: str) -> None:
        """切换批注工具（画笔 / 荧光笔 / 橡皮）并同步调色板高亮"""
        if self.annotation_layer is None:
            return
        try:
            self.annotation_layer.set_tool(tool)
            if tool == "pen":
                self.annotation_layer.set_width(PEN_WIDTH)
            elif tool == "highlighter":
                self.annotation_layer.set_width(HIGHLIGHTER_WIDTH)
            if self.annotation_toolbar is not None:
                self.annotation_toolbar.set_current_tool(tool)
        except Exception:
            pass

    def _annotation_set_color(self, color) -> None:
        if self.annotation_layer is None:
            return
        try:
            self.annotation_layer.set_color(color)
            self.annotation_layer.set_tool("pen")
            if self.annotation_toolbar is not None:
                self.annotation_toolbar.set_current_tool("pen")
                self.annotation_toolbar.set_current_color(color)
        except Exception:
            pass

    def _annotation_undo(self) -> None:
        if self.annotation_layer is not None:
            try:
                self.annotation_layer.undo()
            except Exception:
                pass

    def _annotation_clear_page(self) -> None:
        if self.annotation_layer is not None:
            try:
                self.annotation_layer.clear_page()
            except Exception:
                pass

    def _annotation_clear_all(self) -> None:
        if self.annotation_layer is not None:
            try:
                self.annotation_layer.clear_all()
            except Exception:
                pass

    def _sync_annotation_geometry(self) -> None:
        """让批注层几何与渲染视图视口重合（窗口尺寸变化 / 进入放映时调用）"""
        if self.annotation_layer is not None:
            try:
                self.annotation_layer.sync_geometry()
            except Exception:
                pass

    def show_settings_dialog(self) -> bool:
        """弹出放映设置对话框；保存成功后重载运行时参数

        Returns:
            bool: 用户是否保存了设置
        """
        config = self.config
        if config is None:
            try:
                from utils.config import AppConfig as _AppConfig
                config = _AppConfig()
                self.config = config
            except Exception as e:
                print(f"无法加载放映设置所需的配置对象: {e}")
                return False

        dialog = SlideshowSettingsDialog(config, parent=self.main_window)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        if accepted and dialog.saved:
            self.reload_config()
            return True
        return False

    # ══════════════════════════════════════════════════════════
    #  翻页
    # ══════════════════════════════════════════════════════════

    def total_pages(self) -> int:
        """当前文档总页数（无文档时为 0）"""
        renderer = getattr(self.main_window, "pdf_renderer", None)
        if renderer is not None:
            try:
                count = int(renderer.get_page_count())
                if count >= 0:
                    return count
            except Exception:
                pass
        try:
            return int(getattr(self.main_window, "total_pages", 0) or 0)
        except Exception:
            return 0

    def current_page(self) -> int:
        """当前页号（0-based）"""
        renderer = getattr(self.main_window, "pdf_renderer", None)
        if renderer is not None:
            try:
                return int(renderer.get_current_page())
            except Exception:
                pass
        try:
            return int(getattr(self.main_window, "current_page", 0) or 0)
        except Exception:
            return 0

    def next_page(self) -> bool:
        """下一页；已到末页且不循环时暂停自动翻页

        Returns:
            bool: 是否真的翻了页
        """
        target = resolve_next_page(self.current_page(), self.total_pages(), self._loop)
        if target is None:
            # 播到底且未开循环：停表，停在末页
            if self.state == SlideshowState.PLAYING:
                self._set_state(SlideshowState.PAUSED)
            return False
        return self.go_to_page(target, keep_playing=True)

    def prev_page(self) -> bool:
        """上一页；已在首页且不循环时什么都不做

        Returns:
            bool: 是否真的翻了页
        """
        target = resolve_prev_page(self.current_page(), self.total_pages(), self._loop)
        if target is None:
            return False
        return self.go_to_page(target, keep_playing=True)

    def go_to_page(self, page_index: int, keep_playing: bool = False) -> bool:
        """跳转到指定页

        Args:
            page_index: 目标页号（0-based）
            keep_playing: True 时若正在播放则重启定时器（手动翻页用）

        Returns:
            bool: 跳转是否成功
        """
        total = self.total_pages()
        if total <= 0:
            return False
        index = max(0, min(int(page_index), total - 1))

        renderer = getattr(self.main_window, "pdf_renderer", None)
        if renderer is not None:
            try:
                if not renderer.go_to_page(index):
                    return False
            except Exception as e:
                print(f"放映跳转页面失败: {e}")
                return False

        self.main_window.current_page = index
        self._sync_after_page_change()

        if keep_playing:
            self._restart_auto_timer()
        return True

    def _on_auto_tick(self) -> None:
        """自动翻页定时器到点"""
        if not self.is_active():
            self._auto_timer.stop()
            return
        self.next_page()

    # ══════════════════════════════════════════════════════════
    #  键盘
    # ══════════════════════════════════════════════════════════

    def handle_key(self, event) -> bool:
        """放映态下的按键处理（由主窗口 keyPressEvent 调用）

        必须在主窗口 keyPressEvent 的**最前面**调用。返回 True 表示事件已被
        放映消费，主窗口不应再按常态处理一次，从而避免重复翻页。

        Args:
            event: QKeyEvent

        Returns:
            bool: 是否消费了该按键
        """
        if not self.is_active():
            return False

        try:
            key = event.key()
        except Exception:
            return False

        if key in SWALLOWED_KEYS:
            self._reset_idle_timer()
            return True

        if key == Qt.Key.Key_Escape:
            self.stop()
            return True

        if key in NEXT_KEYS:
            self.next_page()
            self._reset_idle_timer()
            return True

        if key in PREV_KEYS:
            self.prev_page()
            self._reset_idle_timer()
            return True

        if key == Qt.Key.Key_Home:
            self.go_to_page(0, keep_playing=True)
            self._reset_idle_timer()
            return True

        if key == Qt.Key.Key_End:
            self.go_to_page(max(0, self.total_pages() - 1), keep_playing=True)
            self._reset_idle_timer()
            return True

        if key == Qt.Key.Key_P:
            self.toggle_play()
            self._reset_idle_timer()
            return True

        if key == Qt.Key.Key_G:
            self.toggle_quick_view()
            return True

        if key == Qt.Key.Key_A:
            self.toggle_annotation()
            return True

        # 批注模式下的工具 / 操作快捷键
        if self.annotation_active:
            if key == Qt.Key.Key_B:
                self._annotation_set_tool("pen")
                return True
            if key == Qt.Key.Key_H:
                self._annotation_set_tool("highlighter")
                return True
            if key == Qt.Key.Key_E:
                self._annotation_set_tool("eraser")
                return True
            if key == Qt.Key.Key_Z:
                self._annotation_undo()
                return True
            if key in (Qt.Key.Key_X, Qt.Key.Key_Delete):
                self._annotation_clear_page()
                return True

        return False

    # ══════════════════════════════════════════════════════════
    #  全局事件过滤器：鼠标翻页 / 空闲检测 / 浮层跟随尺寸
    # ══════════════════════════════════════════════════════════

    def _install_global_filter(self) -> None:
        """在放映期间安装应用级事件过滤器"""
        if self._filter_installed:
            return
        app = QApplication.instance()
        if app is None:
            return
        app.installEventFilter(self)
        self._app = app
        self._filter_installed = True

    def _remove_global_filter(self) -> None:
        """移除应用级事件过滤器"""
        if not self._filter_installed:
            return
        try:
            target = self._app if self._app is not None else QApplication.instance()
            if target is not None:
                target.removeEventFilter(self)
        except Exception as e:
            print(f"移除放映事件过滤器失败: {e}")
        finally:
            self._app = None
            self._filter_installed = False

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 约定的方法名
        """应用级事件过滤：鼠标翻页 + 空闲检测 + 浮层重定位"""
        if not self.is_active():
            return False
        try:
            event_type = event.type()

            # 主窗口尺寸变化 → 浮层跟随。限定 obj 为主窗口本身，
            # 因此浮层自己的 Resize 不会回头触发重排。
            if obj is self.main_window and event_type == QEvent.Type.Resize:
                self._reposition_overlays()
                return False

            # 只认真实用户输入；Qt 内部事件一律放过（见 USER_INPUT_EVENTS 注释）
            if event_type not in USER_INPUT_EVENTS:
                return False

            # 关键：只处理发给 QWidget 的事件。
            #
            # 平台鼠标事件是先派发给顶层 QWindow（QWidgetWindow），由它再转发给
            # 真正的 QWidget。应用级过滤器因此会把同一次物理点击看到两次：
            #   1) obj = QWindow —— 不是 QWidget，必须放行
            #   2) obj = QWidget —— 真正的目标控件
            # 若不在开头挡掉非 QWidget，第 1 次就会走到 _on_global_mouse_press()
            # 并返回 True（吞掉事件），后果是：
            #   * 点工具条"上一页"/"退出"/"播放"按钮完全没反应（点击被翻页逻辑吃掉）
            #   * 点"上一页"时先被翻到"下一页"，表现为"上一页实际上是下一页"
            #   * 一次左键还会触发两次 next_page()，表现为"点一下翻两页"
            if not isinstance(obj, QWidget):
                return False

            if isinstance(obj, QWidget) and self._is_overlay_descendant(obj):
                # 浮层上的交互不触发翻页，但仍要阻止工具条隐藏
                self._reset_idle_timer()
                return False

            if event_type == QEvent.Type.MouseMove:
                self._on_mouse_move(event)
                return False

            if event_type == QEvent.Type.MouseButtonPress:
                return self._on_global_mouse_press(event)

            if event_type == QEvent.Type.KeyPress:
                # 在应用级过滤里处理按键：不依赖焦点最终冒泡到主窗口的
                # keyPressEvent。放映时焦点通常在 PDF 视图（QGraphicsView）上，
                # 方向键/PageUp/PageDown 会被它当作滚动消费掉，根本到不了主窗口，
                # 于是 Esc 退不出、←/→ 也不翻页。这里先于任何控件拿到事件。
                if self.handle_key(event):
                    return True
                self._reset_idle_timer()
                return False

            # Wheel / KeyRelease
            self._reset_idle_timer()
            return False
        except Exception as e:
            # 过滤器里的任何异常都不能拖垮主程序，一律放行
            print(f"放映事件过滤器异常: {e}")
            return False

        return False

    def _is_overlay_descendant(self, widget: QWidget) -> bool:
        """判断控件是否是工具条 / 快速视图 / 批注层 / 批注调色板本身或其子控件"""
        node: Optional[QWidget] = widget
        guard = 0
        while node is not None and guard < 32:
            if (node is self.toolbar or node is self.quick_view
                    or node is self.annotation_layer
                    or node is self.annotation_toolbar):
                return True
            node = node.parentWidget()
            guard += 1
        return False

    def _on_mouse_move(self, event) -> None:
        """鼠标移动：只有"真位移"才唤醒工具条

        浮层显隐会让系统补发坐标完全相同的 MouseMove（用来刷新 hover）。
        若把这些合成事件也当成用户输入，就会形成
        "隐藏 → 补发 MouseMove → 立刻重新显示"的死循环，工具条永远藏不掉。

        判定方式是"与上次唤醒点的距离"而不是"与上一事件的距离"：
        后者会让缓慢拖动（每帧只移动 1px）永远达不到阈值，工具条在用户
        正在操作的时候就自己消失了。
        """
        pos = self._event_global_pos(event)
        if pos is None:
            return
        if self._mouse_ref_pos is None:
            self._mouse_ref_pos = pos
            return
        dx = pos.x() - self._mouse_ref_pos.x()
        dy = pos.y() - self._mouse_ref_pos.y()
        if (dx * dx + dy * dy) < (MOUSE_MOVE_THRESHOLD_PX * MOUSE_MOVE_THRESHOLD_PX):
            return
        self._mouse_ref_pos = pos
        self._reset_idle_timer()

    @staticmethod
    def _event_global_pos(event) -> Optional[QPointF]:
        """取事件的全局坐标；取不到时返回 None"""
        pos = None
        try:
            pos = event.globalPosition()      # Qt6
        except Exception:
            try:
                pos = QPointF(event.globalPos())  # Qt5 兜底
            except Exception:
                pos = None
        if pos is None or pos.isNull():
            return None
        return pos

    def _on_global_mouse_press(self, event) -> bool:
        """放映中的鼠标点击翻页

        左键 → 下一页；右键 / 后退键 → 上一页；中键 → 播放 / 暂停。

        关键守卫：点击落在浮层（工具条 / 快速视图）几何范围内时，一定不能翻页、
        也不能吞掉事件，必须交还给浮层自身处理（按钮点击、勾选等）。否则会出现：
          * 点"退出"被当成翻页吃掉，表现为"退出无法退出"；
          * 点"上一页"被翻到下一页，表现为"上一页实际上是下一页"；
          * 点工具条任意按钮毫无反应（点击被翻页逻辑吞掉）。
        用"光标全局坐标是否落在浮层矩形内"判定，比依赖事件派发的 obj 身份更可靠——
        平台可能先把 MouseButtonPress 派发给主窗口（QWidget 而非浮层后代），
        此时仅靠 _is_overlay_descendant(obj) 会漏判，必须靠几何位置兜底。
        """
        # 几何判定优先：光标在浮层上 → 交给浮层，本函数完全不介入
        if self._cursor_over_overlay():
            return False
        # 批注模式下左键用于画线，绝不能再被放映控制器当成「点击翻页」。
        # 事件通常已由批注层自身接收（_is_overlay_descendant 提前放行），
        # 这里再兜一层，防止平台把点击派发给主窗口 QWidget 而绕过该判断。
        if self.annotation_active:
            return False
        try:
            button = event.button()
        except Exception:
            return False

        if button == Qt.MouseButton.LeftButton:
            self.next_page()
            self._reset_idle_timer()
            return True
        if button in (Qt.MouseButton.RightButton, Qt.MouseButton.BackButton):
            self.prev_page()
            self._reset_idle_timer()
            return True
        if button == Qt.MouseButton.MiddleButton:
            self.toggle_play()
            self._reset_idle_timer()
            return True
        return False

    # ══════════════════════════════════════════════════════════
    #  工具条自动隐藏
    # ══════════════════════════════════════════════════════════

    def _reset_idle_timer(self) -> None:
        """任何交互都让工具条重新浮现，并重启空闲倒计时

        带重入保护：调整浮层的过程中 Qt 可能同步派发事件再次进入本方法，
        此时只续期倒计时，绝不再次动浮层（否则会递归）。
        """
        if not self.is_active() or self.toolbar is None:
            return
        if self._ui_sync_depth > 0:
            self._idle_timer.start(TOOLBAR_HIDE_DELAY_MS)
            return
        self._ui_sync_depth += 1
        try:
            self._show_toolbar()
        finally:
            self._ui_sync_depth -= 1
        self._idle_timer.start(TOOLBAR_HIDE_DELAY_MS)

    def _on_idle_timeout(self) -> None:
        """空闲到点：只有光标不在浮层上时才隐藏"""
        if not self.is_active() or self.toolbar is None:
            return
        over_overlay = self._cursor_over_overlay()
        _log("空闲到点: 光标在浮层上=%s, 工具条可见=%s → %s"
             % (over_overlay, self.toolbar.isVisible(),
                "再等一轮" if over_overlay else "隐藏"))
        if over_overlay:
            # 光标停在工具条 / 快速视图上 —— 再等一轮，不隐藏
            self._idle_timer.start(TOOLBAR_HIDE_DELAY_MS)
            return
        self._hide_toolbar()

    def _cursor_over_overlay(self) -> bool:
        """光标是否悬停在任一浮层（含批注调色板）上。

        批注调色板必须参与几何判定：平台可能把 MouseButtonPress 派发给主窗口
        QWidget 而非浮层后代，此时仅靠 ``_is_overlay_descendant(obj)`` 会漏判，
        导致点「画笔 / 撤销 / 退出批注」时被当成放映翻页。
        """
        try:
            if self.toolbar is not None and self.toolbar.contains_cursor():
                return True
            if (self.quick_view is not None and self.quick_view.isVisible()
                    and self.quick_view.contains_cursor()):
                return True
            if (self.annotation_toolbar is not None
                    and self.annotation_toolbar.isVisible()
                    and self.annotation_toolbar.rect().contains(
                        self.annotation_toolbar.mapFromGlobal(QCursor.pos()))):
                return True
        except Exception:
            return False
        return False

    def _show_toolbar(self) -> None:
        """淡入显示工具条（已完全显示时不做任何工作）"""
        if self.toolbar is None:
            return
        if not self.toolbar.isVisible():
            self._reposition_overlays()
            self.toolbar.setVisible(True)
            self.toolbar.raise_()
            self._fade(self.toolbar, 1.0)
            return
        if self._effect_opacity(self.toolbar) < 0.99:
            self._fade(self.toolbar, 1.0)

    def _hide_toolbar(self) -> None:
        """淡出隐藏工具条（动画结束后真正 hide，避免空浮层挡住鼠标）"""
        if self.toolbar is None:
            return
        self._fade(self.toolbar, 0.0, hide_after=True)

    @staticmethod
    def _effect_opacity(widget: QWidget) -> float:
        """读取控件当前的透明度效果值（无效果时视为 1.0）"""
        effect = widget.graphicsEffect()
        if effect is None:
            return 1.0
        try:
            return float(effect.opacity())
        except Exception:
            return 1.0

    def _fade(self, widget: QWidget, target: float, hide_after: bool = False) -> None:
        """对控件做透明度动画

        一个控件只保留**一个** QPropertyAnimation，finished 也只连一次。
        原先每次调用都新建动画并 connect 一个 setVisible(False) 回调：
        旧动画虽然被 stop() 了不会误触发，但它作为控件的子对象不会被销毁，
        于是控件上会堆积一堆永不释放的历史回调（既泄漏，也让"到底会不会
        被隐藏"变得难以推断）。

        Args:
            widget: 目标控件
            target: 目标透明度（0.0 ~ 1.0）
            hide_after: 动画结束后是否隐藏控件
        """
        try:
            effect = widget.graphicsEffect()
            if effect is None:
                effect = QGraphicsOpacityEffect(widget)
                widget.setGraphicsEffect(effect)

            animation = getattr(widget, "_fade_anim", None)
            if animation is None:
                animation = QPropertyAnimation(effect, b"opacity", widget)
                animation.setDuration(TOOLBAR_FADE_MS)
                animation.finished.connect(lambda: self._on_fade_finished(widget))
                widget._fade_anim = animation  # type: ignore[attr-defined]

            # 本次动画结束后是否隐藏（由 finished 回调读取）
            widget._fade_hide_after = bool(hide_after)  # type: ignore[attr-defined]

            # stop() 不会触发 finished，因此这里不会误隐藏
            animation.stop()
            animation.setStartValue(float(effect.opacity()))
            animation.setEndValue(float(target))
            animation.start()
        except Exception as e:
            # 动画不可用时退化为瞬时显隐，保证功能本身可用
            print(f"放映浮层淡入淡出失败，退化为瞬时显隐: {e}")
            widget.setVisible(not hide_after)

    def _on_fade_finished(self, widget: QWidget) -> None:
        """淡出动画结束：真正隐藏控件，避免空浮层挡住鼠标"""
        try:
            hide = bool(getattr(widget, "_fade_hide_after", False))
            widget._fade_hide_after = False  # type: ignore[attr-defined]
        except Exception:
            hide = False
        if hide:
            widget.setVisible(False)
            _log("工具条淡出完成，已 setVisible(False)")

    # ══════════════════════════════════════════════════════════
    #  浮层：构建 / 销毁 / 定位 / 同步
    # ══════════════════════════════════════════════════════════

    def _build_overlays(self) -> None:
        """创建工具条与快速视图（挂在全屏窗口之上）"""
        parent = self.main_window

        if self.toolbar is None:
            self.toolbar = SlideshowToolbar(parent)
            self.toolbar.prev_requested.connect(self.prev_page)
            self.toolbar.next_requested.connect(self.next_page)
            self.toolbar.toggle_play_requested.connect(self.toggle_play)
            self.toolbar.quick_view_requested.connect(self.toggle_quick_view)
            self.toolbar.annotation_toggled.connect(self.set_annotation_active)
            self.toolbar.exit_requested.connect(self.stop)
            effect = QGraphicsOpacityEffect(self.toolbar)
            effect.setOpacity(0.0)
            self.toolbar.setGraphicsEffect(effect)
            self.toolbar.setVisible(False)

        if self.quick_view is None:
            self.quick_view = QuickViewPanel(parent)
            self.quick_view.page_selected.connect(self._on_quick_view_page_selected)
            panel_effect = QGraphicsOpacityEffect(self.quick_view)
            panel_effect.setOpacity(0.0)
            self.quick_view.setGraphicsEffect(panel_effect)
            self.quick_view.setVisible(False)

        # 批注层：覆盖在渲染视图视口之上（鼠标可透明穿透；开启后捕获绘制）
        if AnnotationLayer is not None and self.annotation_layer is None:
            renderer = getattr(self.main_window, "pdf_renderer", None)
            if renderer is not None:
                # PDFRenderer 是容器 QWidget，真正的 GraphicsView 是 renderer.view；
                # viewport() 必须取自 GraphicsView，而非渲染器本身（否则 AttributeError）。
                gview = getattr(renderer, "view", None)
                vp = (gview.viewport()
                      if (gview is not None and hasattr(gview, "viewport"))
                      else renderer)
                # 关键：AnnotationLayer 内部用 mapToScene / mapFromScene /
                # viewport() 做视口↔场景坐标换算，这些接口只存在于
                # QGraphicsView（renderer.view）上；传 PDFRenderer 容器会导致
                # 「按下即 AttributeError」且 sync_geometry 静默失败（批注层
                # 尺寸为默认小矩形，画线完全不可用）。故这里必须传 gview。
                self.annotation_layer = AnnotationLayer(
                    gview if gview is not None else renderer, vp)
                self.annotation_layer.set_page(self.current_page())
                self.annotation_layer.setVisible(True)
                self._sync_annotation_geometry()

        # 批注工具调色板：批注模式开启时才显示
        if AnnotationToolbar is not None and self.annotation_toolbar is None:
            self.annotation_toolbar = AnnotationToolbar(parent)
            self.annotation_toolbar.tool_selected.connect(
                self._annotation_set_tool)
            self.annotation_toolbar.color_selected.connect(
                self._annotation_set_color)
            self.annotation_toolbar.undo_requested.connect(
                self._annotation_undo)
            self.annotation_toolbar.clear_page_requested.connect(
                self._annotation_clear_page)
            self.annotation_toolbar.clear_all_requested.connect(
                self._annotation_clear_all)
            self.annotation_toolbar.close_requested.connect(
                lambda: self.set_annotation_active(False))
            effect = QGraphicsOpacityEffect(self.annotation_toolbar)
            effect.setOpacity(1.0)
            self.annotation_toolbar.setGraphicsEffect(effect)
            self.annotation_toolbar.setVisible(False)
            self.annotation_toolbar.raise_()
            # 初始工具 / 颜色高亮与批注层默认值保持一致
            self.annotation_toolbar.set_current_tool("pen")
            if self.annotation_layer is not None:
                self.annotation_toolbar.set_current_color(
                    self.annotation_layer.color)

        # 让主工具条 / 批注调色板始终位于批注层之上（批注层在渲染视图内部）
        if self.toolbar is not None:
            self.toolbar.raise_()
        if self.annotation_toolbar is not None:
            self.annotation_toolbar.raise_()

        self.quick_view.populate(self.total_pages(), self.current_page())
        self._reposition_overlays()
        self._sync_toolbar()

    def _teardown_overlays(self) -> None:
        """销毁浮层并释放其动画对象"""
        for widget in (self.toolbar, self.quick_view,
                       self.annotation_toolbar, self.annotation_layer):
            if widget is None:
                continue
            try:
                animation = getattr(widget, "_fade_anim", None)
                if animation is not None:
                    animation.stop()
                    widget._fade_anim = None  # type: ignore[attr-defined]
                widget.setGraphicsEffect(None)
                widget.setVisible(False)
                widget.setParent(None)
                widget.deleteLater()
            except Exception as e:
                print(f"销毁放映浮层失败: {e}")
        self.toolbar = None
        self.quick_view = None
        self.annotation_toolbar = None
        self.annotation_layer = None
        self.annotation_active = False

    def _reposition_overlays(self) -> None:
        """把浮层摆到主窗口底部居中 / 左侧"""
        if self.main_window is None:
            return
        try:
            rect = self.main_window.rect()
        except Exception:
            return

        if self.toolbar is not None:
            hint = self.toolbar.sizeHint()
            width = max(hint.width(), 320)
            height = max(hint.height(), 36)
            x = max(0, (rect.width() - width) // 2)
            y = max(0, rect.height() - height - TOOLBAR_BOTTOM_MARGIN)
            self.toolbar.setGeometry(x, y, width, height)

        if self.quick_view is not None:
            height = max(200, rect.height() - 2 * QUICK_VIEW_MARGIN)
            self.quick_view.setGeometry(
                QUICK_VIEW_MARGIN, QUICK_VIEW_MARGIN, QUICK_VIEW_WIDTH, height)

        # 批注调色板：屏幕顶部居中（仅批注模式开启时可见）
        if self.annotation_toolbar is not None:
            if self.annotation_toolbar.isVisible():
                hint = self.annotation_toolbar.sizeHint()
                width = max(hint.width(), 380)
                height = max(hint.height(), 36)
                x = max(0, (rect.width() - width) // 2)
                y = ANNOT_TOOLBAR_TOP_MARGIN
                self.annotation_toolbar.setGeometry(x, y, width, height)

        # 批注层几何跟随渲染视图视口
        self._sync_annotation_geometry()

    def _sync_toolbar(self) -> None:
        """把状态同步到工具条的文案与页码"""
        if self.toolbar is None:
            return
        try:
            self.toolbar.set_page_text(self.current_page(), self.total_pages())
            self.toolbar.set_playing(self.state == SlideshowState.PLAYING)
            self.toolbar.set_quick_view_checked(
                self.quick_view is not None and self.quick_view.isVisible())
        except Exception as e:
            print(f"同步放映工具条失败: {e}")

    def _sync_after_page_change(self) -> None:
        """翻页后同步所有相关 UI"""
        self._sync_toolbar()
        if self.quick_view is not None:
            try:
                self.quick_view.set_current_page(self.current_page())
            except Exception:
                pass
        # 批注层随翻页切换当前页（笔画按页保存，自动保留）
        if self.annotation_layer is not None:
            try:
                self.annotation_layer.set_page(self.current_page())
            except Exception:
                pass
        try:
            self.main_window._update_status_bar()
        except Exception:
            pass
        self._sync_main_window_page_list()

    def _sync_main_window_page_list(self) -> None:
        """同步主窗口左侧页面列表的选中项（退出后能立刻看到所在页）"""
        page_list = getattr(self.main_window, "page_list", None)
        if page_list is None:
            return
        try:
            index = self.current_page()
            if 0 <= index < page_list.count():
                item = page_list.item(index)
                if item is not None:
                    page_list.setCurrentItem(item)
                    page_list.scrollToItem(
                        item, QAbstractItemView.ScrollHint.EnsureVisible)
        except Exception:
            pass

    # ══════════════════════════════════════════════════════════
    #  快速视图：显示 / 隐藏 / 缩略图
    # ══════════════════════════════════════════════════════════

    def _show_quick_view(self) -> None:
        """显示快速视图并启动缩略图加载"""
        if self.quick_view is None:
            return
        total = self.total_pages()
        self.quick_view.populate(total, self.current_page())
        self.quick_view.setVisible(True)
        self.quick_view.raise_()
        self._fade(self.quick_view, 1.0)
        self._sync_toolbar()
        self._start_thumbnail_loading(total)

    def _hide_quick_view(self) -> None:
        """隐藏快速视图并停止缩略图加载"""
        if self.quick_view is None:
            return
        self._cancel_thumbnails()
        self._fade(self.quick_view, 0.0, hide_after=True)
        self._sync_toolbar()

    def _on_quick_view_page_selected(self, page_index: int) -> None:
        """快速视图点击缩略图 → 跳转"""
        self.go_to_page(page_index, keep_playing=True)
        self._reset_idle_timer()

    def _get_thumbnail_thread_cls(self):
        """惰性导入主窗口模块里的 ThumbnailThread（避免循环导入）"""
        if self._thumbnail_thread_cls is not None:
            return self._thumbnail_thread_cls

        thread_cls = None
        try:
            try:
                from .lake_view import ThumbnailThread
                thread_cls = ThumbnailThread
            except ImportError:
                from lake_view import ThumbnailThread
                thread_cls = ThumbnailThread
        except Exception as e:
            print(f"无法复用 ThumbnailThread，快速视图将只显示页码: {e}")
            thread_cls = None

        self._thumbnail_thread_cls = thread_cls
        return thread_cls

    def _start_thumbnail_loading(self, total_pages: int) -> None:
        """把待生成缩略图的页号排进队列，按节拍分批加载"""
        self._cancel_thumbnails()
        if total_pages <= 0:
            return
        self._thumb_queue = list(range(min(total_pages, THUMB_MAX_PAGES)))
        if self._thumb_queue:
            self._thumb_timer.start(THUMB_TICK_MS)

    def _cancel_thumbnails(self) -> None:
        """停止缩略图加载并回收线程"""
        self._thumb_timer.stop()
        self._thumb_queue = []
        for thread in self._thumb_threads:
            try:
                if thread.isRunning():
                    thread.quit()
                    thread.wait(500)
            except Exception:
                pass
        self._thumb_threads = []

    def _load_thumbnail_batch(self) -> None:
        """一次处理若干页缩略图，避免大文档把主线程卡住"""
        if not self.is_active() or self.quick_view is None:
            self._thumb_timer.stop()
            self._thumb_queue = []
            return

        if not self._thumb_queue:
            self._thumb_timer.stop()
            # 顺手回收已结束但还没清理的线程引用
            self._thumb_threads = [t for t in self._thumb_threads
                                   if self._thread_alive(t)]
            return

        thread_cls = self._get_thumbnail_thread_cls()
        if thread_cls is None:
            self._thumb_queue = []
            self._thumb_timer.stop()
            return

        for _ in range(min(THUMB_BATCH_SIZE, len(self._thumb_queue))):
            page_index = self._thumb_queue.pop(0)
            image_data = self._render_thumbnail_data(page_index)
            if not image_data:
                continue
            try:
                thread = thread_cls(image_data, page_index)
                thread.thumbnail_ready.connect(self._on_thumbnail_ready)
                thread.start()
                self._thumb_threads.append(thread)
            except Exception as e:
                print(f"启动缩略图线程失败(第 {page_index + 1} 页): {e}")

        # 清理已结束的线程引用，避免列表无限增长
        self._thumb_threads = [t for t in self._thumb_threads
                               if self._thread_alive(t)]

    @staticmethod
    def _thread_alive(thread) -> bool:
        """线程是否仍在运行（异常时保守地认为已结束）"""
        try:
            return bool(thread.isRunning())
        except Exception:
            return False

    def _on_thumbnail_ready(self, page_index: int, icon: QIcon) -> None:
        """缩略图生成完毕 → 设置到快速视图"""
        if self.quick_view is None:
            return
        try:
            self.quick_view.set_page_icon(int(page_index), icon)
        except Exception:
            pass

    def _render_thumbnail_data(self, page_index: int) -> Optional[bytes]:
        """用 PyMuPDF 生成某一页的 PNG 字节，供 ThumbnailThread 转成 QIcon

        只在主线程里同步访问渲染器持有的 fitz 文档；ThumbnailThread 本身不碰
        文档，只把字节流解码成 QIcon，因此不存在跨线程访问文档的问题。

        Args:
            page_index: 页号（0-based）

        Returns:
            Optional[bytes]: PNG 字节流；失败返回 None
        """
        renderer = getattr(self.main_window, "pdf_renderer", None)
        doc = getattr(renderer, "doc", None)
        if doc is None:
            return None
        try:
            import pymupdf as fitz  # 局部导入：本模块不强依赖 PyMuPDF
        except Exception:
            return None

        try:
            page = doc[page_index]
            rect = page.rect
            width_pt = max(float(rect.width), 1.0)
            height_pt = max(float(rect.height), 1.0)
            zoom = min(THUMB_MAX_EDGE_PX / width_pt,
                       THUMB_MAX_EDGE_PX / height_pt, 1.0)
            pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            return pixmap.tobytes("png")
        except Exception as e:
            print(f"生成第 {page_index + 1} 页缩略图数据失败: {e}")
            return None

    # ══════════════════════════════════════════════════════════
    #  全屏切换与状态保存 / 还原
    # ══════════════════════════════════════════════════════════

    def _save_window_state(self) -> None:
        """记录进入放映前所有可还原的状态"""
        mw = self.main_window
        renderer = getattr(mw, "pdf_renderer", None)
        menubar = mw.menuBar()
        statusbar = getattr(mw, "status_bar", None)
        nav_panel = getattr(mw, "nav_panel", None)
        tab_widget = getattr(mw, "tab_widget", None)
        splitter = getattr(mw, "main_splitter", None)
        fit_action = getattr(mw, "fit_to_window_action", None)

        self._saved_state = {
            "geometry": QByteArray(mw.saveGeometry()),
            "was_fullscreen": bool(mw.isFullScreen()),
            "menubar_visible": bool(menubar.isVisible()) if menubar is not None else True,
            "statusbar_visible": bool(statusbar.isVisible()) if statusbar is not None else True,
            "nav_panel_visible": bool(nav_panel.isVisible()) if nav_panel is not None else True,
            "nav_panel_visible_flag": bool(getattr(mw, "nav_panel_visible", True)),
            "tabbar_visible": (bool(tab_widget.tabBar().isVisible())
                               if tab_widget is not None and tab_widget.tabBar() is not None
                               else True),
            "splitter_state": (QByteArray(splitter.saveState())
                               if splitter is not None else None),
            "auto_fit_on_resize": bool(getattr(mw, "auto_fit_on_resize", True)),
            "fit_action_checked": (bool(fit_action.isChecked())
                                   if fit_action is not None else True),
            "main_current_zoom": int(getattr(mw, "current_zoom", 100) or 100),
            "renderer_display_zoom": (int(renderer.get_zoom())
                                      if renderer is not None else 100),
            "renderer_fit_mode": (bool(getattr(renderer, "_fit_mode", True))
                                  if renderer is not None else True),
            "entry_page": self.current_page(),
        }

    def _enter_fullscreen(self) -> None:
        """隐藏所有常态 UI 并进入全屏"""
        mw = self.main_window

        menubar = mw.menuBar()
        if menubar is not None:
            menubar.setVisible(False)

        statusbar = getattr(mw, "status_bar", None)
        if statusbar is not None:
            statusbar.setVisible(False)

        nav_panel = getattr(mw, "nav_panel", None)
        if nav_panel is not None:
            nav_panel.setVisible(False)
            mw.nav_panel_visible = False

        tab_widget = getattr(mw, "tab_widget", None)
        if tab_widget is not None and tab_widget.tabBar() is not None:
            tab_widget.tabBar().setVisible(False)

        # 放映期间允许随窗口尺寸变化重新适应，保证整页可见
        mw.auto_fit_on_resize = True

        if not mw.isFullScreen():
            mw.showFullScreen()
        mw.raise_()
        mw.activateWindow()

    def _apply_slideshow_view(self, start_page: Optional[int]) -> None:
        """进入放映后把页面按"整页可见"的方式显示出来"""
        mw = self.main_window
        renderer = getattr(mw, "pdf_renderer", None)

        total = self.total_pages()
        if start_page is None:
            index = self.current_page()
        else:
            index = max(0, min(int(start_page), max(total - 1, 0)))
        mw.current_page = index

        if renderer is not None:
            try:
                renderer.go_to_page(index)
            except Exception:
                pass
            try:
                # 走渲染器自身的适配逻辑（渲染倍率 = 目标实际倍率 x DPR），
                # 不会退化成低分辨率位图被拉伸。
                renderer.fit_to_window()
            except Exception:
                pass

        self._sync_after_page_change()

    def _exit_fullscreen(self) -> None:
        """退出全屏（几何与窗口状态在 _restore_window_state 中还原）"""
        mw = self.main_window
        if mw.isFullScreen():
            mw.showNormal()

    def _restore_window_state(self) -> None:
        """还原进入放映前的窗口外观、面板可见性与缩放"""
        mw = self.main_window
        saved = self._saved_state

        menubar = mw.menuBar()
        if menubar is not None:
            menubar.setVisible(bool(saved.get("menubar_visible", True)))

        statusbar = getattr(mw, "status_bar", None)
        if statusbar is not None:
            statusbar.setVisible(bool(saved.get("statusbar_visible", True)))

        tab_widget = getattr(mw, "tab_widget", None)
        if tab_widget is not None and tab_widget.tabBar() is not None:
            tab_widget.tabBar().setVisible(bool(saved.get("tabbar_visible", True)))

        nav_panel = getattr(mw, "nav_panel", None)
        if nav_panel is not None:
            # 放映期间若标签页已切到非 PDF/图片，禁止按旧状态恢复侧栏。
            allowed = (mw._page_list_allowed()
                       if hasattr(mw, "_page_list_allowed") else False)
            restore = allowed and bool(saved.get("nav_panel_visible", True))
            if hasattr(mw, "_set_nav_panel_visible"):
                mw._set_nav_panel_visible(restore)
            else:
                nav_panel.setVisible(restore)
                mw.nav_panel_visible = restore

        splitter = getattr(mw, "main_splitter", None)
        splitter_state = saved.get("splitter_state")
        if splitter is not None and splitter_state is not None:
            try:
                splitter.restoreState(splitter_state)
            except Exception:
                pass

        geometry = saved.get("geometry")
        if geometry is not None and not saved.get("was_fullscreen", False):
            try:
                mw.restoreGeometry(geometry)
            except Exception:
                pass

        # 先还原自动适配开关，避免还原缩放时被 resizeEvent 再次改写
        mw.auto_fit_on_resize = bool(saved.get("auto_fit_on_resize", True))

        # 还原缩放：适应窗口模式 → fit_to_window()；自由缩放 → set_zoom()
        renderer = getattr(mw, "pdf_renderer", None)
        if renderer is not None:
            try:
                if saved.get("renderer_fit_mode", True):
                    renderer.fit_to_window()
                    mw.current_zoom = int(renderer.get_zoom())
                else:
                    display_zoom = int(saved.get("renderer_display_zoom", 100))
                    renderer.set_zoom(display_zoom)
                    mw.current_zoom = display_zoom
            except Exception:
                mw.current_zoom = int(saved.get("main_current_zoom", 100))
        else:
            mw.current_zoom = int(saved.get("main_current_zoom", 100))

        fit_action = getattr(mw, "fit_to_window_action", None)
        if fit_action is not None:
            fit_action.setChecked(bool(saved.get("fit_action_checked", True)))

        # 退出放映后停在放映期间所在的页（与 PowerPoint 一致），
        # 并同步主窗口的页码镜像字段。
        mw.current_page = self.current_page()

        try:
            mw._update_status_bar()
        except Exception:
            pass

        self._saved_state = {}
