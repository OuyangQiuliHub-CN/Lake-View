# -*- coding: utf-8 -*-
"""「Lake Update 更新程序」安装进度窗口（Windows Update 风格）。

为什么需要它：``stage_lkp`` 要解包上百 MB 并逐文件算 sha256，跑在 GUI 主线程
时事件循环被堵死，窗口变「未响应」。本窗口只做展示：真正的解包在
:func:`gui.lkp_install_dialog.stage_with_progress` 的后台线程里跑，进度经
``utils.qt_safe.defer`` 回到 GUI 线程刷新。

    ┌────────────────────────────────────┐
    │ Lake Update 更新程序               │
    ├────────────────────────────────────┤
    │  正在安装 KB2612135.lkp             │
    │  [██████████░░░░░░░░░░░░░░░░░] 42%  │
    │  _internal/qt6/bin/Qt6Core.dll      │
    ├────────────────────────────────────┤
    │                            [取消]   │
    └────────────────────────────────────┘

三条约束（都是踩过的坑）
------------------------
1. **尺寸在 show 之前定稿**：``adjustSize`` + ``setFixedSize``（照抄
   ``settings_dialog`` 的做法），否则首帧按旧尺寸画、showEvent 再缩，会看到
   残影/跳动。
2. **运行中不允许 X 关闭**：``closeEvent`` 走取消流程并 ``ignore()``，
   避免"关掉窗口但后台还在解包"的幽灵状态。
3. **完成后不自动关**：先切到完成态（100% + 「安装完成，正在准备应用…」），
   由调用方决定何时关闭——用户能看见"确实装完了"。
"""
from __future__ import annotations

import html
import threading

from gui._qt_compat import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
    Qt,
)

__all__ = [
    "DIALOG_TITLE",
    "STATUS_CANCELLING",
    "STATUS_DONE",
    "LakeUpdateProgressDialog",
    "elide_middle",
]

DIALOG_TITLE = "Lake Update 更新程序"
STATUS_READING = "正在读取更新包…"
STATUS_CANCELLING = "正在取消…"
STATUS_DONE = "安装完成，正在准备应用…"

COLOR_DETAIL = "#666666"
COLOR_ERROR = "#C42B1C"


def elide_middle(text: str, limit: int = 64) -> str:
    """中间省略过长路径：``a/b/…/Qt6Core.dll``（像资源管理器那样）。

    相对路径的**尾部文件名**才是有信息量的部分，省略中间能在固定宽度里
    同时保住前缀目录与文件名。
    """
    value = str(text or "")
    if len(value) <= limit or limit < 12:
        return value
    keep = limit - 1
    head = max(4, keep // 3)
    tail = keep - head
    return value[:head] + "…" + value[-tail:]


class LakeUpdateProgressDialog(QDialog):
    """安装进度窗口（应用级模态）。

    Attributes:
        cancel_event: 传给 ``stage_lkp(stop_event=…)`` 的取消信号。
        done_ok: 是否已经成功完成（调用方据此决定后续流程）。
    """

    def __init__(self, parent: QWidget = None, filename: str = "",
                 version: str = "", title_suffix: str = ""):
        super().__init__(parent)
        self._finished = False
        self.done_ok = False
        self.cancel_event = threading.Event()
        self._base_status = self._compose_status(filename, version)
        self._last_rel = ""

        self.setWindowTitle(DIALOG_TITLE)
        try:
            self.setWindowModality(Qt.WindowModality.ApplicationModal)
        except AttributeError:  # pragma: no cover - PyQt5
            self.setWindowModality(Qt.ApplicationModal)
        try:
            from gui.lkp_install_dialog import apply_app_icon
            apply_app_icon(self)
        except Exception:  # noqa: BLE001 - 图标失败不影响进度
            pass

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        self.status_label = QLabel(self._base_status, self)
        self.status_label.setWordWrap(True)
        _font = self.status_label.font()
        try:
            _font.setPointSize(max(11, _font.pointSize() + 1))
            _font.setBold(True)
            self.status_label.setFont(_font)
        except Exception:  # noqa: BLE001
            pass
        root.addWidget(self.status_label)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setTextVisible(True)
        root.addWidget(self.progress_bar)

        self.detail_label = QLabel("", self)
        self.detail_label.setWordWrap(False)
        self.detail_label.setStyleSheet("QLabel{color:%s;font-size:12px;}"
                                        % COLOR_DETAIL)
        root.addWidget(self.detail_label)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch(1)
        self.cancel_button = QPushButton("取消", self)
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        row.addWidget(self.cancel_button)
        root.addLayout(row)

        # 尺寸在 show 前定稿（照 settings_dialog 的做法，避免首帧跳变）
        self.setMinimumWidth(480)
        try:
            self.adjustSize()
            self.setFixedSize(max(self.size().width(), 480),
                              self.size().height())
        except Exception:  # noqa: BLE001 - 尺寸失败退化为固定尺寸
            self.setFixedSize(480, 150)

    # ── 文案 ─────────────────────────────────────────────────

    @staticmethod
    def _compose_status(filename: str, version: str) -> str:
        name = str(filename or "").strip()
        ver = str(version or "").strip()
        if name and ver:
            return "正在安装 %s（Lake View %s）" % (name, ver)
        if name:
            return "正在安装 %s" % name
        return "正在安装更新…"

    # ── 状态更新（GUI 线程调用）──────────────────────────────

    def set_status(self, text: str) -> None:
        """改状态行（读取/取消等阶段性文案）。"""
        self._base_status = str(text or "")
        try:
            self.status_label.setText(self._base_status)
        except Exception:  # noqa: BLE001
            pass

    def update_progress(self, done: int, total: int, rel: str = "") -> None:
        """按**字节**刷新进度条与当前文件（进度回调经 defer 回到 GUI 线程）。"""
        if self._finished:
            return
        try:
            total = max(int(total or 0), 0)
            done = max(int(done or 0), 0)
            percent = 100 if total <= 0 and done > 0 else (
                int(done * 100 / total) if total > 0 else 0)
            percent = max(0, min(100, percent))
            self.progress_bar.setValue(percent)
            text = elide_middle(str(rel or ""), 64)
            if text and text != self._last_rel:
                self._last_rel = text
                self.detail_label.setText(html.escape(text))
        except Exception:  # noqa: BLE001 - 刷新失败不影响安装
            pass

    def set_error(self, message: str) -> None:
        """失败态：红字原因、进度条停在当前位置、取消按钮变「关闭」。"""
        self._finished = True
        self.done_ok = False
        try:
            self.status_label.setText("安装失败")
            self.status_label.setStyleSheet("QLabel{color:%s;}" % COLOR_ERROR)
            self.detail_label.setText(html.escape(elide_middle(str(message), 88)))
            self.cancel_button.setText("关闭")
            self.cancel_button.setEnabled(True)
            try:
                self.cancel_button.clicked.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self.cancel_button.clicked.connect(self.reject)
        except Exception:  # noqa: BLE001
            pass

    def finish_ok(self) -> None:
        """完成态：100% + 「安装完成，正在准备应用…」（**不自动关闭**）。"""
        self._finished = True
        self.done_ok = True
        try:
            self.progress_bar.setValue(100)
            self.status_label.setText(STATUS_DONE)
            self.cancel_button.setEnabled(False)
        except Exception:  # noqa: BLE001
            pass

    def is_cancelled(self) -> bool:
        return bool(self.cancel_event.is_set())

    # ── 取消 / 关闭 ──────────────────────────────────────────

    def _on_cancel_clicked(self) -> None:
        """取消：置位事件、改文案、禁用按钮（**不接受再次点击**）。"""
        if self._finished:
            return
        self.cancel_event.set()
        try:
            self.status_label.setText(STATUS_CANCELLING)
            self.cancel_button.setEnabled(False)
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """运行中的 X 关闭 = 取消（不是偷偷退出）。"""
        if not self._finished:
            self._on_cancel_clicked()
            try:
                event.ignore()
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            super().closeEvent(event)
        except Exception:  # noqa: BLE001
            pass
