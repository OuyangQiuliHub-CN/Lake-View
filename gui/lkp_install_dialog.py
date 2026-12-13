# -*- coding: utf-8 -*-
"""Lake View 更新包安装器（``.lkp``，程序本体更新）。

界面形态：**Windows Update 风格**（用户 2026-12-13 给定版式）

    ┌──────────────────────────────────────────────┐
    │ [图标]  Lake View 更新                       │
    │         KB2612131.lkp                        │
    ├──────────────────────────────────────────────┤
    │  ● 可安装 1.8.2                              │  ← 大字 + 状态色
    │  版本 1.8.2 · 构建 26H12 · 功能更新           │  ← 灰字
    │  大小 244.3 MB · 2,946 个文件                 │
    ├──────────────────────────────────────────────┤
    │  更新内容   [只读、可滚动]                    │
    │  许可条款   [只读、可滚动]                    │
    │  [ ] 我已阅读并同意上述条款                    │
    ├──────────────────────────────────────────────┤
    │                            [安装]  [取消]     │
    └──────────────────────────────────────────────┘

三条设计约定（都是踩过的坑）
----------------------------
1. **内容永远先填**：``notes`` 与 ``EULA.txt`` 在解析成功后就写进文本框，
   「无需更新」也照常显示——它是这个版本的说明，有参考价值。曾经因为
   「无需更新」分支提前 return，把两个框留在空白，看起来像"包坏了"。
2. **「无需更新」不是错误**：``validate_lkp`` 抛的 ``LkpError(no_update=True)``
   走**正常状态**（绿色「当前已是最新」+ 单个「关闭」按钮），只有真正的
   校验失败才用红色错误样式。
3. **勾选只在可安装时出现**：无需更新 / 错误状态下隐藏同意行，按钮只留
   「关闭」，不放一个永远禁用的「安装」。
"""
from __future__ import annotations

import html
import os
import sys
import tempfile
import threading

from gui._qt_compat import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFont,
    QFrame,
    QHBoxLayout,
    QIcon,
    QLabel,
    QMessageBox,
    QPixmap,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
    Qt,
    pyqtSignal,
)

from utils import lkp_package

# Qt6 把标准按钮 / 文本格式 / 方向收进子枚举；Qt5 挂在类顶层，统一取一次。
try:
    _BB = QDialogButtonBox.StandardButton
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _BB = QDialogButtonBox
try:
    _MB = QMessageBox.StandardButton
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _MB = QMessageBox
try:
    _RICH_TEXT = Qt.TextFormat.RichText
    _HORIZONTAL = Qt.Orientation.Horizontal
    _NO_WRAP = QPlainTextEdit.LineWrapMode.NoWrap
    _WRAP = QPlainTextEdit.LineWrapMode.WidgetWidth
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _RICH_TEXT = Qt.RichText
    _HORIZONTAL = Qt.Horizontal
    _NO_WRAP = QPlainTextEdit.NoWrap
    _WRAP = QPlainTextEdit.WidgetWidth
try:  # Qt6：QFrame.Shape.HLine
    _HLINE = QFrame.Shape.HLine
    _SUNKEN = QFrame.Shadow.Sunken
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _HLINE = QFrame.HLine
    _SUNKEN = QFrame.Sunken

EULA_PLACEHOLDER = lkp_package.EULA_PLACEHOLDER
NOTES_PLACEHOLDER = "此版本未提供更新说明。"
AGREE_TEXT = "我已阅读并同意上述条款"
DIALOG_TITLE = "Lake View 更新"
BAD_PACKAGE_TITLE = "无法安装此更新包"
NO_UPDATE_TITLE = "无需更新"

#: 状态机（界面据此切换按钮/勾选行/配色）
STATE_INSTALLABLE = "installable"
STATE_NO_UPDATE = "no_update"
STATE_ERROR = "error"

#: 状态色（用户指定：可安装/最新 绿，错误 红）
COLOR_OK = "#107C10"
COLOR_ERROR = "#C42B1C"
COLOR_DETAIL = "#666666"

READY_TEXT = ("更新包已准备就绪。\n\n"
              "程序本体文件正在使用中，无法在运行时替换；"
              "新版本将在程序退出后自动应用（需要重启一次）。")
RESTART_BUTTON = "立即重启应用"
LATER_BUTTON = "稍后"

#: 头部图标尺寸（标题栏 2 倍，够清晰又不抢戏）
HEADER_ICON_SIZE = 40


# ── 图标（与主程序 _load_app_icon 同一优先级链）─────────────────────


def load_app_icon():
    """加载多尺寸应用图标（``QIcon``）；失败返回 ``None``。

    顺序（与 ``gui.lake_view._load_app_icon`` 一致）：

    1. ``view_icon.ico``（Qt 的 ICO 插件保留全部尺寸，标题栏/任务栏都不糊）；
    2. ``view_icon.png``（Ⅰ 缺失时的位图回退）；
    3. 内嵌字节写临时 ``.ico`` 再加载（冻结包内没带图标文件时兜底）。

    路径推导交给 :func:`utils.resources._get_resource_path`：**冻结时从
    ``sys.executable`` 所在目录推导**（含 ``_internal``），开发时用仓库根，
    绝不用 ``__file__``（PyInstaller 解包目录会随进程消失）。
    """
    candidates = ("view_icon.ico", "view_icon.png", "app.ico", "icon.ico")
    try:
        from utils.resources import _get_resource_path
        for name in candidates:
            path = _get_resource_path(name)
            if not (path and os.path.exists(path)):
                continue
            icon = QIcon(path)
            if not icon.isNull():
                return icon
    except Exception:  # noqa: BLE001 - 资源模块不可用时走内嵌兜底
        pass

    try:
        from utils.embedded_icons import get_app_icon_data
        raw = get_app_icon_data()
        if raw:
            fd, tmp = tempfile.mkstemp(suffix=".ico")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                icon = QIcon(tmp)
                if not icon.isNull():
                    return icon
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    except Exception:  # noqa: BLE001 - 兜底失败就当没有图标
        pass
    return None


def apply_app_icon(widget) -> bool:
    """给对话框设置窗口图标（标题栏左上角）；失败返回 False，绝不抛异常。"""
    try:
        icon = load_app_icon()
        if icon is None or icon.isNull():
            return False
        widget.setWindowIcon(icon)
        return True
    except Exception:  # noqa: BLE001 - 图标失败不影响对话框可用
        return False


def _monospace_font() -> QFont:
    """等宽字体（更新日志 / 许可条款用）；取不到等宽族时退回系统默认。"""
    font = QFont("Consolas")
    try:
        font.setStyleHint(QFont.StyleHint.Monospace)  # Qt6
    except AttributeError:  # pragma: no cover - PyQt5
        try:
            font.setStyleHint(QFont.Monospace)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass
    try:
        font.setPointSize(10)
    except Exception:  # noqa: BLE001
        pass
    return font


def _fmt_size(value) -> str:
    """字节 → ``244.3 MB`` / ``1.2 GB`` / ``812 KB``（一位小数）。"""
    try:
        size = int(value or 0)
    except (TypeError, ValueError):
        size = 0
    if size <= 0:
        return "—"
    for unit, step in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if size >= step:
            text = "%.1f %s" % (size / float(step), unit)
            return text
    return "%d B" % size


def _detail_text(info) -> str:
    """状态行下方的灰字详情（两行：版本信息 / 体积与文件数）。"""
    version = str(getattr(info, "version", "") or "?")
    build = str(getattr(info, "build_code", "") or "").strip()
    parts = ["版本 %s" % version]
    if build:
        parts.append("构建 %s" % build)
    parts.append(info.type_label())
    current = lkp_package.current_version()
    if current:
        parts.append("从 %s 升级" % current)
    head = " · ".join(parts)
    tail_bits = ["大小 %s" % _fmt_size(info.total_size),
                 "%s 个文件" % format(info.file_count, ",")]
    return "%s\n%s" % (head, " · ".join(tail_bits))


class LkpInstallerDialog(QDialog):
    """更新包安装确认对话框（模态，Windows Update 风格）。

    Signals:
        staged(str): 成功后携带暂存目录（``~/.lake_view/pending_update``）。
    """

    staged = pyqtSignal(str)

    def __init__(self, parent: QWidget = None, path: str = "",
                 final_message: bool = True):
        """Args:
            path: ``.lkp`` 路径。
            final_message: 安装成功后是否弹「已准备就绪 + 立即重启应用」。
                设置页多选安装时传 **False**（它自己在最后统一提示一次，
                逐个弹框会打断批量安装）。
        """
        super().__init__(parent)
        self._path = str(path or "")
        self._info = None           # 通过解析才有值
        self._error = ""            # 失败原因 / 无需更新的原因
        #: 当前界面状态：installable / no_update / error
        self._state = STATE_ERROR
        #: 用户点了「立即重启应用」：调用方应在 exec() 返回后立刻退出进程，
        #: 否则独立更新器会一直等本进程释放文件锁。
        self.restart_requested = False
        #: 是否真的完成了暂存（设置页据此判断「接受并安装成功」）
        self.staged_ok = False
        #: 是否正在解包（防重入）
        self._installing = False
        self._final_message = bool(final_message)
        self.setWindowTitle(DIALOG_TITLE)
        # 标题栏图标（用户明确要求）：与主程序/发现新版本对话框同一套图标链
        apply_app_icon(self)
        self.setModal(True)
        self.resize(620, 560)
        self.setMinimumSize(560, 460)
        self._build_ui()
        self.load_package(self._path)

    # ── 界面 ──────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        # ① 头部：图标 + 产品名 + 文件名
        header = QHBoxLayout()
        header.setSpacing(12)
        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(HEADER_ICON_SIZE, HEADER_ICON_SIZE)
        icon = load_app_icon()
        if icon is not None and not icon.isNull():
            pixmap = icon.pixmap(HEADER_ICON_SIZE, HEADER_ICON_SIZE)
            if isinstance(pixmap, QPixmap) and not pixmap.isNull():
                self.icon_label.setPixmap(pixmap)
        header.addWidget(self.icon_label)

        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.title_label = QLabel("Lake View 更新", self)
        _title_font = self.title_label.font()
        try:
            _title_font.setPointSize(max(13, _title_font.pointSize() + 4))
            _title_font.setBold(True)
            self.title_label.setFont(_title_font)
        except Exception:  # noqa: BLE001
            pass
        title_box.addWidget(self.title_label)
        # 文件名**原样**显示（KB2612135.lkp / 27H1.lkp 两种命名都能认出来）
        self.file_label = QLabel(self)
        self.file_label.setWordWrap(True)
        self.file_label.setStyleSheet("QLabel{color:%s;font-size:12px;}"
                                      % COLOR_DETAIL)
        try:
            self.file_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
        except AttributeError:  # pragma: no cover - PyQt5 兜底
            try:
                self.file_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            except Exception:  # noqa: BLE001
                pass
        title_box.addWidget(self.file_label)
        header.addLayout(title_box, 1)
        root.addLayout(header)
        root.addWidget(self._separator())

        # ② 状态：大字 + 状态色，下面两行灰字详情
        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(_RICH_TEXT)
        _status_font = self.status_label.font()
        try:
            _status_font.setPointSize(max(11, _status_font.pointSize() + 2))
            _status_font.setBold(True)
            self.status_label.setFont(_status_font)
        except Exception:  # noqa: BLE001
            pass
        root.addWidget(self.status_label)

        self.detail_label = QLabel("", self)
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet("QLabel{color:%s;font-size:12px;}"
                                        % COLOR_DETAIL)
        root.addWidget(self.detail_label)
        root.addWidget(self._separator())

        # ③ 更新内容 / 许可条款（两个等宽只读框，比例 1:1）
        self.notes_title = QLabel("更新内容", self)
        self.notes_title.setStyleSheet("font-weight:600;")
        root.addWidget(self.notes_title)
        self.notes_view = QPlainTextEdit(self)
        self.notes_view.setReadOnly(True)
        self.notes_view.setFont(_monospace_font())
        self.notes_view.setLineWrapMode(_WRAP)
        root.addWidget(self.notes_view, 1)

        self.eula_title = QLabel("许可条款", self)
        self.eula_title.setStyleSheet("font-weight:600;")
        root.addWidget(self.eula_title)
        self.eula_view = QPlainTextEdit(self)
        self.eula_view.setReadOnly(True)
        self.eula_view.setFont(_monospace_font())
        self.eula_view.setLineWrapMode(_WRAP)
        root.addWidget(self.eula_view, 1)

        self.agree_check = QCheckBox(AGREE_TEXT, self)
        self.agree_check.setChecked(False)  # 默认不勾：未勾时「安装」禁用
        root.addWidget(self.agree_check)

        # ④ 按钮：可安装 → [安装][取消]；无需更新/错误 → [关闭]
        self.buttons = QDialogButtonBox(
            _BB.Ok | _BB.Cancel, _HORIZONTAL, self)
        self.install_button = self.buttons.button(_BB.Ok)
        if self.install_button is not None:
            self.install_button.setText("安装")
            self.install_button.setEnabled(False)
            # 用 lambda 吃掉 clicked 的 checked 参数（两套绑定都稳）
            self.install_button.clicked.connect(lambda *_a: self._on_primary_clicked())
        self.cancel_button = self.buttons.button(_BB.Cancel)
        if self.cancel_button is not None:
            self.cancel_button.setText("取消")
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

        self.agree_check.toggled.connect(self._on_agree_toggled)
        self.agree_check.setVisible(False)

    @staticmethod
    def _separator() -> QFrame:
        line = QFrame()
        line.setFrameShape(_HLINE)
        line.setFrameShadow(_SUNKEN)
        return line

    def _on_agree_toggled(self, checked: bool) -> None:
        """未勾选同意时「安装」禁用；包不合法/无需更新时永远禁用。"""
        if self.install_button is None:
            return
        self.install_button.setEnabled(
            bool(checked) and self._state == STATE_INSTALLABLE)

    def _on_primary_clicked(self) -> None:
        """主按钮：可安装 → 安装；其它状态 → 关闭（等同取消）。"""
        if self._state == STATE_INSTALLABLE:
            self.install()
        else:
            self.reject()

    # ── 载入与展示 ────────────────────────────────────────────

    def load_package(self, path: str) -> None:
        """解析 + 校验并展示。

        解析成功就**先把内容填进两个文本框**（「无需更新」也照常显示），
        再按校验结果切状态——这样任何分支都不会留下空框。
        """
        self._path = str(path or "")
        self._info = None
        self._error = ""
        self._set_filename(self._path)
        self.notes_view.setPlainText("")
        self.eula_view.setPlainText("")

        try:
            info = lkp_package.read_lkp(self._path)
        except lkp_package.LkpError as exc:
            self._set_state(STATE_ERROR, message=str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 打不开文件等
            self._set_state(STATE_ERROR, message="无法读取更新包：%r" % (exc,))
            return

        self._info = info
        self._fill_content(info)

        try:
            lkp_package.validate_lkp(info)
        except lkp_package.LkpError as exc:
            if exc.no_update:
                # 版本不高于当前：**正常状态**，不是错误（用户已明确要求）
                self._set_state(STATE_NO_UPDATE, message=exc.message)
            else:
                self._set_state(STATE_ERROR, message=str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self._set_state(STATE_ERROR, message="校验更新包失败：%r" % (exc,))
            return

        self._set_state(STATE_INSTALLABLE)

    def _set_filename(self, path: str) -> None:
        name = os.path.basename(str(path or "")) or "（未提供路径）"
        self.file_label.setText(html.escape(name))

    def _fill_content(self, info) -> None:
        """把 ``notes`` 与 ``EULA.txt`` 真正写进文本框（绝不写空串占位）。"""
        notes = str(getattr(info, "notes", "") or "").strip()
        self.notes_view.setPlainText(notes or NOTES_PLACEHOLDER)
        eula = str(getattr(info, "eula", "") or "").strip()
        self.eula_view.setPlainText(eula or EULA_PLACEHOLDER)

    def _set_state(self, state: str, message: str = "") -> None:
        """切换界面状态：状态行文案/配色、勾选行显隐、按钮文案。"""
        self._state = state
        if state == STATE_INSTALLABLE:
            info = self._info
            self.status_label.setText(
                "● 可安装 %s" % html.escape(str(getattr(info, "version", "") or "")))
            self.status_label.setStyleSheet("QLabel{color:%s;}" % COLOR_OK)
            self.detail_label.setText(html.escape(_detail_text(info)))
            self.detail_label.setVisible(True)
            self.notes_title.setVisible(True)
            self.notes_view.setVisible(True)
            self.eula_title.setVisible(True)
            self.eula_view.setVisible(True)
            self.agree_check.setVisible(True)
            self.agree_check.setEnabled(True)
            self.agree_check.setChecked(False)
            if self.install_button is not None:
                self.install_button.setText("安装")
                self.install_button.setEnabled(False)
            if self.cancel_button is not None:
                self.cancel_button.setText("取消")
                self.cancel_button.setVisible(True)
            return

        if state == STATE_NO_UPDATE:
            # 「无需更新」= 正常结果：绿色状态行 + 内容照常显示 + 单个「关闭」
            self._error = message
            current = lkp_package.current_version() or "?"
            self.status_label.setText("● 当前已是最新（%s）" % html.escape(current))
            self.status_label.setStyleSheet("QLabel{color:%s;}" % COLOR_OK)
            detail = message or "目标版本不高于当前版本，无需更新。"
            self.detail_label.setText(html.escape(detail))
            self.detail_label.setVisible(True)
            self._show_content(state)
            self.agree_check.setVisible(False)
            if self.install_button is not None:
                self.install_button.setText("关闭")
                self.install_button.setEnabled(True)
            if self.cancel_button is not None:
                self.cancel_button.setVisible(False)
            return

        # STATE_ERROR
        self._error = message
        self.status_label.setText("● %s" % BAD_PACKAGE_TITLE)
        self.status_label.setStyleSheet("QLabel{color:%s;}" % COLOR_ERROR)
        self.detail_label.setText(html.escape(message))
        self.detail_label.setVisible(True)
        if self._info is None:
            self._show_content(state, keep=False)
        else:
            self._show_content(state)
        self.agree_check.setVisible(False)
        if self.install_button is not None:
            self.install_button.setText("关闭")
            self.install_button.setEnabled(True)
        if self.cancel_button is not None:
            self.cancel_button.setVisible(False)

    def _show_content(self, state: str, keep: bool = True) -> None:
        """内容区显隐；``keep=False`` 时清空（解析阶段就失败的包没内容可显示）。"""
        visible = True
        if not keep:
            self.notes_view.setPlainText("")
            self.eula_view.setPlainText("")
            visible = False
        self.notes_title.setVisible(visible)
        self.notes_view.setVisible(visible)
        self.eula_title.setVisible(visible)
        self.eula_view.setVisible(visible)

    # ── 安装 ─────────────────────────────────────────────────

    def install(self) -> bool:
        """重新校验 → 带进度窗口暂存 → 提示「程序退出后应用」。

        **解包不在 GUI 线程**：244 MB 的包要逐文件算 sha256，之前直接在主线程
        跑会把窗口卡成"未响应"（用户 2026-12-13 反馈）。现在：同步做秒级校验 →
        弹进度窗口 → 后台线程跑 ``stage_lkp`` → 回调经 ``qt_safe.defer`` 刷新。
        """
        if self._state != STATE_INSTALLABLE:
            # 「无需更新」/错误状态没有安装动作（按钮此时是「关闭」）
            return False
        if getattr(self, "_installing", False):
            # 防重入：进度窗口是应用级模态，正常点不到这里；留作保险
            return False

        # 1) 轻量同步校验（不读载荷，秒级；失败直接报错，不弹进度窗）
        try:
            info = lkp_package.read_lkp(self._path)
            # 只做结构校验（秒级）；逐字节 sha256 交给后面带进度窗口的解包
            lkp_package.validate_lkp(info, verify_payload=False)
        except lkp_package.LkpError as exc:
            QMessageBox.warning(self, "无法安装", "%s" % exc)
            if exc.no_update:
                if self._info is not None:
                    self._fill_content(self._info)
                self._set_state(STATE_NO_UPDATE, message=exc.message)
            else:
                self._set_state(STATE_ERROR, message=str(exc))
            return False
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法安装", "无法读取更新包：%r" % (exc,))
            return False

        # 2) 带进度窗口的后台解包（含逐文件 sha256 复核、原子落位）
        #    安装期间禁用主对话框：进度窗是应用级模态，双保险防重入
        self._installing = True
        try:
            self.setEnabled(False)
            status, target, reason = stage_with_progress(self, info)
        finally:
            self._installing = False
            try:
                self.setEnabled(True)
            except Exception:  # noqa: BLE001
                pass
        if status != "ok":
            if status == "cancelled":
                self._notify_gray("已取消安装（可重试）")
            else:
                QMessageBox.critical(self, "安装失败", reason)
                self._set_state(STATE_ERROR, message=reason)
                # 保持可重试：状态行报错，但按钮仍可用
                self._state = STATE_INSTALLABLE
                self.install_button.setText("安装")
                self.install_button.setEnabled(
                    self.agree_check.isChecked())
            return False

        self._info = info
        self.staged_ok = True
        try:
            self.staged.emit(target)
        except Exception:  # noqa: BLE001
            pass

        if not self._final_message:
            # 批量安装：不逐个弹框，由调用方统一提示
            self.accept()
            return True

        # 3) 提示「退出后应用」，并给「立即重启应用」
        box = QMessageBox(self)
        apply_app_icon(box)
        try:
            box.setIcon(QMessageBox.Icon.Information)
        except AttributeError:  # pragma: no cover - PyQt5
            box.setIcon(QMessageBox.Information)
        box.setWindowTitle("已准备就绪")
        box.setText(READY_TEXT)
        box.setInformativeText("目标版本 %s\n暂存位置：%s"
                               % (info.version, target))
        restart = box.addButton(RESTART_BUTTON, QMessageBox.ButtonRole.AcceptRole)
        box.addButton(LATER_BUTTON, QMessageBox.ButtonRole.RejectRole)
        try:
            box.exec()
        except Exception:  # noqa: BLE001 - 弹窗失败也要把暂存结果交回去
            box = None
        if box is not None and restart is not None and box.clickedButton() is restart:
            self._restart_to_apply()
        self.accept()
        return True

    def _notify_gray(self, text: str) -> None:
        """中性提示（取消）：灰字状态行，安装按钮保持可点（允许重试）。"""
        try:
            self.status_label.setText("● %s" % text)
            self.status_label.setStyleSheet("QLabel{color:%s;}" % COLOR_DETAIL)
            if self.install_button is not None:
                self.install_button.setText("安装")
                self.install_button.setEnabled(self.agree_check.isChecked())
        except Exception:  # noqa: BLE001
            pass

    # ── 重启 ─────────────────────────────────────────────────

    def _restart_to_apply(self) -> None:
        """释放单实例锁 → 拉起独立更新器（等本进程退出后替换文件并启动新版）。

        为什么不直接用「重启程序」：单纯重启**不会**应用待更新载荷。
        规格 §1 第 5 步要求由独立更新器替换文件，因此这里优先
        ``utils.updater.spawn_self_updater``（它自带
        ``--apply-update-wait-pid``，会等本进程退出、替换、再拉起新版本）。

        更新器拉不起来时退回 ``utils.relaunch.spawn_restart``：至少完成重启，
        载荷仍留在 ``pending_update/``，由主程序退出时的兜底逻辑应用。
        """
        release_lock = None
        try:
            from utils.single_instance import release_active_lock as release_lock
        except Exception:  # noqa: BLE001
            release_lock = None

        pending = lkp_package.pending_dir()
        spawned = False
        try:
            from utils import updater
            spawned = updater.spawn_self_updater(
                sys.executable, pending,
                extra_args=[updater.APPLY_UPDATE_WAIT_FLAG, str(os.getpid())])
        except Exception as exc:  # noqa: BLE001 - 更新器不可用时退回重启
            print("[lkp] 拉起独立更新器失败: %r" % (exc,))
            spawned = False

        if not spawned:
            try:
                from utils.relaunch import spawn_restart
                if release_lock is not None:
                    spawn_restart(release_lock=release_lock)
                else:
                    spawn_restart()
            except Exception as exc:  # noqa: BLE001
                print("[lkp] 重启程序失败: %r" % (exc,))
                return

        # 更新器在等本进程退出：立即释放锁并让调用方结束进程
        if release_lock is not None:
            try:
                release_lock()
            except Exception:  # noqa: BLE001
                pass
        self.restart_requested = True


# ── 入口（--install-package <path>）────────────────────────────────


def stage_with_progress(parent, info, *, filename: str = "",
                        version: str = "") -> tuple:
    """带进度窗口的后台暂存（安装器与设置页批量安装共用）。

    流程：弹 :class:`LakeUpdateProgressDialog`（应用级模态）→ 后台线程跑
    ``lkp_package.stage_lkp(progress=…, stop_event=…)`` → 主线程用 ``QTimer``
    **轮询**共享状态刷新进度 → 成功后切"完成态"再关闭。

    ⚠️ 为什么用轮询而不是 ``qt_safe.defer``：``defer`` 内部是
    ``QTimer.singleShot``，而工作线程**没有事件循环**，从线程里登记定时器
    不会触发（回调静默丢失 → 窗口永远不关，2026-12-13 实测踩到）。
    工作线程只写一个加锁的 dict（不碰任何 Qt 对象），由 GUI 线程的定时器消费。

    Returns:
        ``("ok", target_path, "")`` / ``("cancelled", "", 原因)`` /
        ``("error", "", 原因)``。**绝不向调用方抛异常**。
    """
    from gui._qt_compat import QTimer
    from gui.update_progress_dialog import LakeUpdateProgressDialog

    dialog = LakeUpdateProgressDialog(
        parent,
        filename=filename or os.path.basename(str(getattr(info, "path", "") or "")),
        version=str(getattr(info, "version", "") or ""))
    total = int(getattr(info, "total_size", 0) or 0)
    state = {"done": 0, "total": total, "rel": "", "status": "running",
             "path": "", "reason": ""}
    lock = threading.Lock()

    def _on_progress(done, total_bytes, rel):
        # 后台线程：只写普通数据（Qt 对象一律不碰）
        with lock:
            state["done"] = int(done)
            state["total"] = int(total_bytes)
            state["rel"] = str(rel or "")

    def _worker():
        try:
            target = lkp_package.stage_lkp(
                info, progress=_on_progress, stop_event=dialog.cancel_event)
            with lock:
                state.update({"status": "ok", "path": target})
        except lkp_package.LkpCancelled as exc:
            with lock:
                state.update({"status": "cancelled", "reason": str(exc)})
        except lkp_package.LkpError as exc:
            with lock:
                state.update({"status": "error", "reason": str(exc)})
        except Exception as exc:  # noqa: BLE001 - 磁盘错误等
            with lock:
                state.update({"status": "error",
                              "reason": "写入文件失败：%r" % (exc,)})

    poll = QTimer(dialog)
    poll.setInterval(60)

    def _tick():
        """GUI 线程：按共享状态刷新界面，并在终态时关闭模态窗口。"""
        with lock:
            snapshot = dict(state)
        if snapshot["status"] == "running":
            dialog.update_progress(snapshot["done"], snapshot["total"],
                                   snapshot["rel"])
            return
        poll.stop()
        if snapshot["status"] == "ok":
            dialog.update_progress(snapshot["total"], snapshot["total"],
                                   snapshot["rel"])
            dialog.finish_ok()
            # 让"完成态"可见一小会儿再关（用户能看到确实装完了）
            QTimer.singleShot(400, dialog.accept)
        elif snapshot["status"] == "cancelled":
            dialog.accept()
        else:
            dialog.set_error(str(snapshot["reason"] or "安装失败"))
            QTimer.singleShot(1200, dialog.accept)

    poll.timeout.connect(_tick)
    poll.start()
    worker = threading.Thread(target=_worker, name="lkp-stage", daemon=True)
    try:
        worker.start()
        dialog.exec()            # 模态：主线程继续跑事件循环，不再"未响应"
        worker.join(5.0)         # 兜底：等后台真正收尾（正常情况下已结束）
    except Exception as exc:  # noqa: BLE001 - 进度窗本身失败也不能丢结果
        with lock:
            state.update({"status": "error",
                          "reason": "进度窗口异常：%r" % (exc,)})
    finally:
        try:
            poll.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            dialog.deleteLater()
        except Exception:  # noqa: BLE001
            pass
    with lock:
        return (state["status"], state["path"], state["reason"])


def run_package_installer(path: str) -> bool:
    """``--install-package`` 的完整流程：起 Qt → 弹更新包安装器。

    与 :func:`gui.lake_view.run_lang_pack_installer` 同构：不创建主窗口、
    不启动缩略图服务、不打开文档、不写最近文件。

    Args:
        path: ``.lkp`` 路径（存在性由调用方先校验，这里仍会再判一次）。

    Returns:
        bool: 安装器是否正常显示并结束（不代表已安装成功）。
    """
    if not path or not os.path.isfile(path):
        print("更新包文件不存在: %s" % (path or "（未提供路径）"))
        return False

    app = QApplication.instance()
    created = False
    if app is None:
        try:
            from gui._qt_compat import set_high_dpi
            set_high_dpi()
        except Exception:  # noqa: BLE001
            pass
        app = QApplication(sys.argv)
        created = True
    # 独立安装器进程：应用级图标也要设（任务栏/任务管理器分组）
    try:
        icon = load_app_icon()
        if icon is not None and not icon.isNull():
            app.setWindowIcon(icon)
    except Exception:  # noqa: BLE001
        pass
    try:
        from gui.app_style import apply_global_style
    except ImportError:  # pragma: no cover - 裁剪环境兜底
        apply_global_style = None
    if apply_global_style is not None:
        try:
            apply_global_style(app)
        except Exception as exc:  # noqa: BLE001 - 样式失败不阻塞
            print("应用全局样式失败（保留原生风格）: %r" % (exc,))
    try:
        from utils.config import AppConfig
        from utils.i18n import set_language
        set_language(AppConfig().get_ui_language())
    except Exception as exc:  # noqa: BLE001
        print("应用界面语言失败: %r" % (exc,))

    ok = True
    dialog = None
    try:
        dialog = LkpInstallerDialog(None, path)
        dialog.exec()
    except Exception as exc:  # noqa: BLE001
        print("打开更新包安装器失败: %r" % (exc,))
        try:
            QMessageBox.critical(None, "无法打开更新包",
                                 "打开更新包安装器失败：\n%r" % (exc,))
        except Exception:  # noqa: BLE001
            pass
        ok = False
    if created:
        try:
            app.quit()
        except Exception:  # noqa: BLE001
            pass
    if dialog is not None and getattr(dialog, "restart_requested", False):
        # 独立更新器已拉起并在等待本进程退出：正常返回让调用方 sys.exit
        return True
    return ok
