# -*- coding: utf-8 -*-
"""「更新已完成」摘要窗口（Windows Update 风格，主程序启动时弹一次）。

数据来源：``%ProgramData%/LakeView/applied.json``（服务自动安装或退出时更新器
应用成功后写）。界面刻意做得很轻：一句结论 + 一行细节 + 两个按钮，
「查看更新内容」才展开 Markdown 原文（永久落盘，不是临时 toast）。

弹出后**立即删除** ``applied.json``；删不掉就写 ``shown: true`` 兜底，
避免每次启动都弹同一个窗口（磁盘只读 / 被占用时才会走到这条路）。

图标复用 :func:`gui.lkp_install_dialog.load_app_icon`（``view_icon.ico`` →
``view_icon.png`` → 内嵌字节，冻结时从 ``sys.executable`` 推导路径）。
"""
from __future__ import annotations

import html
import os

from gui._qt_compat import (
    QApplication,
    QDialog,
    QFont,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
    Qt,
)

__all__ = [
    "DIALOG_TITLE",
    "APPLIED_TITLE",
    "UpdateSummaryDialog",
    "show_applied_summary",
    "describe_applied",
]

DIALOG_TITLE = "更新已完成"
APPLIED_TITLE = "Lake View 已更新到"

#: 与安装器一致的状态色（绿 = 一切正常）
COLOR_OK = "#107C10"
COLOR_DETAIL = "#666666"

#: 类型枚举 → 产品语言（与「发现新版本」对话框同一张表）
_TYPE_LABELS = {
    "hotfix": "热更新",
    "supplement": "补充更新",
    "patch": "补充更新",
    "quality": "质量更新",
    "security": "安全更新",
    "feature": "功能更新",
    "annual": "年度更新",
    "other": "其他更新",
}


def _type_label(kind: str) -> str:
    raw = str(kind or "").strip().lower()
    return _TYPE_LABELS.get(raw, "更新")


def _applied_time(value: str) -> str:
    """``2026-12-13T21:40:05`` → ``2026-12-13 21:40``（只留到分钟）。"""
    text = str(value or "").strip().replace("T", " ")
    return text[:16] if len(text) >= 16 else (text or "—")


def describe_applied(data) -> str:
    """一行细节：``更新时间 … · 更新了 2,946 个文件 · 功能更新``。"""
    payload = data or {}
    bits = ["更新时间 %s" % _applied_time(payload.get("applied_at"))]
    applied = int(payload.get("files_applied") or 0)
    removed = int(payload.get("files_removed") or 0)
    text = "更新了 %s 个文件" % format(applied, ",")
    if removed:
        text += "（清理 %s 个）" % format(removed, ",")
    bits.append(text)
    bits.append(_type_label(payload.get("type")))
    return " · ".join(bits)


def _notes_dialog(parent, notes: str, title: str) -> None:
    """「查看更新内容」：Markdown 原文用 QTextBrowser 显示（不引 QtWebEngine）。"""
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(560, 460)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    browser = QTextBrowser(dialog)
    mono = QFont("Consolas")
    try:
        mono.setStyleHint(QFont.StyleHint.Monospace)
    except AttributeError:  # pragma: no cover - PyQt5
        try:
            mono.setStyleHint(QFont.Monospace)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass
    try:
        mono.setPointSize(10)
    except Exception:  # noqa: BLE001
        pass
    browser.setFont(mono)
    browser.setPlainText(str(notes or ""))
    layout.addWidget(browser, 1)
    close = QPushButton("关闭", dialog)
    close.clicked.connect(dialog.accept)
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(close)
    layout.addLayout(row)
    try:
        from gui.lkp_install_dialog import apply_app_icon
        apply_app_icon(dialog)
    except Exception:  # noqa: BLE001
        pass
    try:
        dialog.exec()
    except Exception:  # noqa: BLE001 - 弹窗失败不影响主流程
        pass


class UpdateSummaryDialog(QDialog):
    """更新完成摘要：标题 + 一行细节 + 「查看更新内容」/「关闭」。"""

    def __init__(self, data, parent: QWidget = None):
        super().__init__(parent)
        self._data = dict(data or {})
        self._notes = str(self._data.get("notes") or "").strip()
        self.setWindowTitle(DIALOG_TITLE)
        self.setModal(True)
        self.setMinimumWidth(520)
        try:
            from gui.lkp_install_dialog import apply_app_icon
            apply_app_icon(self)
        except Exception:  # noqa: BLE001 - 图标失败不影响对话框
            pass
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(12)
        icon_label = QLabel(self)
        icon_label.setFixedSize(40, 40)
        try:
            from gui.lkp_install_dialog import HEADER_ICON_SIZE, load_app_icon
            icon = load_app_icon()
            if icon is not None and not icon.isNull():
                pixmap = icon.pixmap(HEADER_ICON_SIZE, HEADER_ICON_SIZE)
                if not pixmap.isNull():
                    icon_label.setPixmap(pixmap)
        except Exception:  # noqa: BLE001
            pass
        head.addWidget(icon_label)

        text_box = QVBoxLayout()
        text_box.setSpacing(4)
        self.title_label = QLabel(DIALOG_TITLE, self)
        _font = self.title_label.font()
        try:
            _font.setPointSize(max(13, _font.pointSize() + 4))
            _font.setBold(True)
            self.title_label.setFont(_font)
        except Exception:  # noqa: BLE001
            pass
        self.title_label.setStyleSheet("QLabel{color:%s;}" % COLOR_OK)
        text_box.addWidget(self.title_label)

        version = str(self._data.get("version") or "?")
        build = str(self._data.get("build") or "").strip()
        head_line = "%s %s" % (APPLIED_TITLE, version)
        if build:
            head_line += "（%s）" % build
        self.message_label = QLabel(html.escape(head_line), self)
        self.message_label.setWordWrap(True)
        text_box.addWidget(self.message_label)

        self.detail_label = QLabel(html.escape(describe_applied(self._data)), self)
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet("QLabel{color:%s;font-size:12px;}"
                                        % COLOR_DETAIL)
        text_box.addWidget(self.detail_label)
        head.addLayout(text_box, 1)
        root.addLayout(head)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        buttons.addStretch(1)
        self.notes_button = QPushButton("查看更新内容", self)
        self.notes_button.setEnabled(bool(self._notes))
        self.notes_button.clicked.connect(self._show_notes)
        buttons.addWidget(self.notes_button)
        self.close_button = QPushButton("关闭", self)
        self.close_button.clicked.connect(self.accept)
        buttons.addWidget(self.close_button)
        root.addLayout(buttons)

    def _show_notes(self) -> None:
        _notes_dialog(self, self._notes, "更新内容")


def show_applied_summary(parent: QWidget = None) -> bool:
    """按 ``applied.json`` 决定是否弹摘要；弹完即删（或写 ``shown`` 兜底）。

    * 没有文件 → False（什么都没发生）
    * ``version`` 与当前版本不一致 → 不弹（旧记录，删掉）
    * ``shown == True`` → 不弹，尽力删掉
    * 否则弹窗，然后删除；删除失败则写回 ``shown: true``，下次不再弹

    Returns:
        bool: 是否真的弹了窗口。
    """
    try:
        from utils import update_service
        data = update_service.read_applied()
    except Exception:  # noqa: BLE001
        return False
    if not data:
        return False

    try:
        from utils.version import VERSION
        current = str(VERSION or "")
    except Exception:  # noqa: BLE001
        current = ""

    version = str(data.get("version") or "")
    # 旧版本留下的记录（比如用户回退了版本）→ 直接清掉，不弹
    if current and version and version != current:
        update_service.discard_applied()
        return False
    if data.get("shown"):
        update_service.discard_applied()
        return False

    shown = False
    try:
        dialog = UpdateSummaryDialog(data, parent)
        dialog.exec()
        shown = True
    except Exception as exc:  # noqa: BLE001 - 摘要弹窗失败不能影响主程序
        print("[update] 无法显示更新摘要: %r" % (exc,))

    if not update_service.discard_applied():
        data["shown"] = True
        update_service.write_applied(data)
    return shown
