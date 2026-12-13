#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「发现新版本」对话框。

设计要点：

* **构建号与更新类型从 Release body 解析**（``publish_release.py`` 自动写入
  头部 ``**构建号**：26H13 ｜ **更新类型**：功能更新``）。这样不用为了显示
  一个构建号再下载 0.6 MB 的 manifest.json；旧 Release 没有头部时显示 ``—``。
* **更新类型用产品语言**（热更新 / 补充更新 / 质量更新 / 功能更新 / 其他），
  而不是对用户暴露 ``hotfix`` / ``quality`` 这类内部枚举值。
* 日志用**只读纯文本**展示 markdown 原文：不做 markdown 渲染（依赖 QtWebEngine，
  为了一个提示框启动整个 web 引擎不值得），保留换行与列表符号即可读。
"""
from __future__ import annotations

import re
from typing import Optional

from gui._qt_compat import (
    QDialog,
    QDialogButtonBox,
    QFont,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    Qt,
)

#: 内部枚举 -> 产品语言（用户要求「热更新 / 补充更新 / 质量更新 / 其他」）
UPDATE_TYPE_LABELS = {
    "hotfix": "热更新",
    "supplement": "补充更新",
    "patch": "补充更新",
    "quality": "质量更新",
    "security": "安全更新",
    "feature": "功能更新",
    "other": "其他更新",
}

#: ⚠️ body 里是 markdown 粗体（`**构建号**：26H13`），\`**\` 夹在标签与冒号之间，
#:    正则必须允许它，否则永远解析不出来（首版就是这样：显示「—」）。
_BUILD_RE = re.compile(r"构建号\**\s*[：:]\s*([0-9A-Za-z_.\-]+)")
_TYPE_RE = re.compile(r"更新类型\**\s*[：:]\s*([^\s|｜\n*]+)")


def parse_release_meta(info) -> tuple:
    """从 ``UpdateInfo.notes`` 解析 ``(build_code, update_type_label)``。

    解析不到时返回 ``("", "")``——界面显示 ``—``，绝不抛异常（这是纯展示
    信息，不值得让检查更新失败）。
    """
    notes = str(getattr(info, "notes", "") or "")
    build = ""
    match = _BUILD_RE.search(notes)
    if match:
        build = match.group(1).strip()
    type_label = ""
    match = _TYPE_RE.search(notes)
    if match:
        raw = match.group(1).strip()
        # body 里可能直接写中文（产品语言）或内部枚举
        type_label = UPDATE_TYPE_LABELS.get(raw.lower(), raw)
    return build, type_label


def _strip_meta_header(notes: str) -> str:
    """去掉 body 头部的「构建号 / 更新类型」行，只留日志正文。"""
    lines = str(notes or "").splitlines()
    kept = [ln for ln in lines
            if not (ln.startswith("**构建号") or ln.startswith("构建号")
                    or ln.startswith("**更新类型") or ln.startswith("更新类型"))]
    # 压掉开头多余的空行与分隔线
    while kept and kept[0].strip() in ("", "---", "***"):
        kept.pop(0)
    return "\n".join(kept).strip()


class UpdateAvailableDialog(QDialog):
    """「发现新版本」：版本 + 构建号 + 更新类型 + 更新日志 + 确定/取消。"""

    def __init__(self, info, parent=None):
        super().__init__(parent)
        # 窗口图标（标题栏左上角）：与主程序/更新包安装器同一套图标加载
        try:
            from gui.lkp_install_dialog import apply_app_icon
            apply_app_icon(self)
        except Exception:  # noqa: BLE001 - 图标失败不影响对话框
            pass
        self.setWindowTitle("发现新版本")
        self.setModal(True)
        self.resize(560, 460)
        self._info = info

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        latest = str(getattr(info, "latest_version", "") or "")
        build, type_label = parse_release_meta(info)

        title = QLabel("Lake View %s" % latest, self)
        font = title.font()
        font.setPointSize(max(13, font.pointSize() + 5))
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)

        meta_bits = []
        if build:
            meta_bits.append("构建号：%s" % build)
        meta_bits.append("更新类型：%s" % (type_label or "—"))
        published = str(getattr(info, "published_at", "") or "")
        if published:
            meta_bits.append("发布时间：%s" % published[:10])
        meta = QLabel("　·　".join(meta_bits), self)
        meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     if hasattr(Qt, "TextInteractionFlag")
                                     else Qt.TextSelectableByMouse)
        layout.addWidget(meta)

        notes_label = QLabel("更新日志", self)
        notes_label.setStyleSheet("font-weight:600;")
        layout.addWidget(notes_label)

        notes = _strip_meta_header(getattr(info, "notes", "") or "")
        if not notes:
            notes = "此版本未提供更新说明。"
        view = QPlainTextEdit(self)
        view.setReadOnly(True)
        view.setPlainText(notes)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth
                             if hasattr(QPlainTextEdit, "LineWrapMode")
                             else QPlainTextEdit.WidgetWidth)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        view.setFont(mono)
        layout.addWidget(view, 1)

        buttons = QDialogButtonBox(self)
        ok = buttons.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        if ok is not None:
            ok.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def show_update_available(info, parent=None) -> bool:
    """弹出窗口；返回 ``True`` 表示用户点「确定」（要去更新）。"""
    try:
        dialog = UpdateAvailableDialog(info, parent)
        return dialog.exec() == QDialog.DialogCode.Accepted
    except Exception:  # noqa: BLE001 - 弹窗失败不应影响更新流程
        return False
