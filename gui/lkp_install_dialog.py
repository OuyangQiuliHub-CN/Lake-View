# -*- coding: utf-8 -*-
"""Lake View 更新包安装器（``.lkp``，程序本体更新）。

与 :mod:`gui.lang_pack_install`（``.lag`` 扩展包安装器）**同构**：EULA 只读框 +
同意勾选 + 安装/取消，只有点「安装」才写文件。差别只有三处：

1. 顶部摘要行是**版本信息**：
   ``Lake View 1.8.2（26H14）· 功能更新 · 从 1.8.1 升级 · 1234 个文件``；
2. 中间多一个「更新日志」只读框（规格 ``docs/更新包与服务.md`` §1 安装流程
   第 1 步要求展示更新日志）；
3. 点「安装」不是装完就能用，而是把载荷**暂存**到
   ``~/.lake_view/pending_update/``，然后提示「将在程序退出后应用」，
   并提供「立即重启应用」。

设计约定
--------
* 本模块**只做界面与确认流程**：校验、解包、sha256 复核全在
  :mod:`utils.lkp_package`（同一套规则被三条入口共用，不会漂移）；
* 点「安装」时**重新校验并重新解析**（双击到点安装之间文件可能被换掉）；
* 同版本或更低版本：明确显示「无需更新」并禁用「安装」，
  **一个字节都不写**（规格 U03）；
* 纯原生控件，不加 QSS（与语言包安装器一致，跟随系统样式）。
"""
from __future__ import annotations

import html
import os
import sys

from gui._qt_compat import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFont,
    QLabel,
    QMessageBox,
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

EULA_PLACEHOLDER = lkp_package.EULA_PLACEHOLDER
NOTES_PLACEHOLDER = "此版本未提供更新说明。"
AGREE_TEXT = "我已阅读并同意上述条款"
DIALOG_TITLE = "Lake View 更新包安装器"
BAD_PACKAGE_TITLE = "无法安装此更新包"
NO_UPDATE_TITLE = "无需更新"

READY_TEXT = ("更新包已准备就绪。\n\n"
              "程序本体文件正在使用中，无法在运行时替换；"
              "新版本将在**程序退出后**自动应用（需要重启一次）。")
RESTART_BUTTON = "立即重启应用"
LATER_BUTTON = "稍后"


def _monospace_font() -> QFont:
    """等宽字体（日志 / EULA 用）；取不到等宽族时退回系统默认。"""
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


class LkpInstallerDialog(QDialog):
    """更新包安装确认对话框（模态）。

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
        self._info = None           # 通过校验才有值
        self._error = ""            # 打开时的失败原因
        #: 用户点了「立即重启应用」：调用方应在 exec() 返回后立刻退出进程，
        #: 否则独立更新器会一直等本进程释放文件锁。
        self.restart_requested = False
        #: 是否真的完成了暂存（设置页据此判断「接受并安装成功」）
        self.staged_ok = False
        self._final_message = bool(final_message)
        self.setWindowTitle(DIALOG_TITLE)
        self.setModal(True)
        self.resize(620, 520)
        self.setMinimumSize(540, 420)
        self._build_ui()
        self.load_package(self._path)

    # ── 界面 ──────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self.title_label = QLabel(self)
        self.title_label.setWordWrap(True)
        self.title_label.setTextFormat(_RICH_TEXT)
        root.addWidget(self.title_label)

        # 文件名**原样**显示（KB2612135.lkp / 27H1.lkp 两种命名都能认出来）
        self.file_label = QLabel(self)
        self.file_label.setWordWrap(True)
        self.file_label.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        try:
            self.file_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
        except AttributeError:  # pragma: no cover - PyQt5 兜底
            try:
                self.file_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            except Exception:  # noqa: BLE001
                pass
        root.addWidget(self.file_label)

        self.meta_label = QLabel(self)
        self.meta_label.setWordWrap(True)
        self.meta_label.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        root.addWidget(self.meta_label)

        self.notes_label = QLabel("更新日志", self)
        self.notes_label.setStyleSheet("font-weight:600;")
        root.addWidget(self.notes_label)

        self.notes_view = QPlainTextEdit(self)
        self.notes_view.setReadOnly(True)
        self.notes_view.setLineWrapMode(_WRAP)
        root.addWidget(self.notes_view, 1)

        self.eula_label = QLabel("许可条款", self)
        self.eula_label.setStyleSheet("font-weight:600;")
        root.addWidget(self.eula_label)

        self.eula_view = QPlainTextEdit(self)
        self.eula_view.setReadOnly(True)
        self.eula_view.setFont(_monospace_font())
        self.eula_view.setLineWrapMode(_NO_WRAP)
        root.addWidget(self.eula_view, 2)

        self.agree_check = QCheckBox(AGREE_TEXT, self)
        self.agree_check.setChecked(False)  # 默认不勾：未勾时「安装」禁用
        root.addWidget(self.agree_check)

        self.buttons = QDialogButtonBox(_BB.Ok | _BB.Cancel, _HORIZONTAL, self)
        self.install_button = self.buttons.button(_BB.Ok)
        if self.install_button is not None:
            self.install_button.setText("安装")
            self.install_button.setEnabled(False)
            # 用 lambda 吃掉 clicked 的 checked 参数（两套绑定都稳）
            self.install_button.clicked.connect(lambda *_a: self.install())
        cancel_button = self.buttons.button(_BB.Cancel)
        if cancel_button is not None:
            cancel_button.setText("取消")
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

        self.agree_check.toggled.connect(self._on_agree_toggled)

    def _on_agree_toggled(self, checked: bool) -> None:
        """未勾选同意时「安装」禁用；包不合法时永远禁用。"""
        if self.install_button is None:
            return
        self.install_button.setEnabled(bool(checked) and self._info is not None)

    # ── 载入与展示 ────────────────────────────────────────────

    def load_package(self, path: str) -> None:
        """解析 + 校验并展示；失败时把原因写进对话框（**不写任何文件**）。"""
        self._path = str(path or "")
        self._info = None
        self._error = ""
        try:
            info = lkp_package.read_lkp(self._path)
        except lkp_package.LkpError as exc:
            self._show_error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 打不开文件等
            self._show_error("无法读取更新包：%r" % (exc,))
            return

        try:
            lkp_package.validate_lkp(info)
        except lkp_package.LkpError as exc:
            # 同版本 / 更低版本：不是「坏包」，是「不需要装」（规格 U03）
            if exc.no_update:
                self._show_no_update(str(exc))
            else:
                self._show_error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self._show_error("校验更新包失败：%r" % (exc,))
            return

        self._info = info
        self.title_label.setText(
            "即将安装：<b>Lake View %s</b>"
            % html.escape(info.display_version()))
        self.meta_label.setText(html.escape(lkp_package.describe(info)))
        self.file_label.setText("文件：%s" % html.escape(
            os.path.basename(str(info.path or "")) or "（未知）"))
        notes = str(info.notes or "").strip()
        self.notes_view.setPlainText(notes or NOTES_PLACEHOLDER)
        self.eula_view.setPlainText((info.eula or "").strip() or EULA_PLACEHOLDER)
        self.agree_check.setEnabled(True)
        self._on_agree_toggled(self.agree_check.isChecked())

    def _show_error(self, reason: str) -> None:
        self._error = reason
        self.title_label.setText(BAD_PACKAGE_TITLE)
        self.file_label.setText("文件：%s" % html.escape(
            os.path.basename(str(self._path or "")) or "（未提供路径）"))
        self.meta_label.setText(reason)
        self.notes_view.setPlainText("")
        self.eula_view.setPlainText("")
        self.agree_check.setChecked(False)
        self.agree_check.setEnabled(False)
        if self.install_button is not None:
            self.install_button.setEnabled(False)

    def _show_no_update(self, reason: str) -> None:
        """同版本或更低版本：明确说「无需更新」，不留任何可操作入口。"""
        self._error = reason
        self.title_label.setText(NO_UPDATE_TITLE)
        self.file_label.setText("文件：%s" % html.escape(
            os.path.basename(str(self._path or "")) or "（未提供路径）"))
        self.meta_label.setText(reason + "\n当前已是最新版本，未写入任何文件。")
        self.notes_view.setPlainText("")
        self.eula_view.setPlainText("")
        self.agree_check.setChecked(False)
        self.agree_check.setEnabled(False)
        if self.install_button is not None:
            self.install_button.setEnabled(False)

    # ── 安装 ─────────────────────────────────────────────────

    def install(self) -> bool:
        """重新校验 → 暂存 → 提示「程序退出后应用」。成功返回 True。"""
        # 1) 重新校验（不信双击时的结论：文件可能已被替换）
        try:
            info = lkp_package.read_lkp(self._path)
            lkp_package.validate_lkp(info)
        except lkp_package.LkpError as exc:
            QMessageBox.warning(self, "无法安装", "%s" % exc)
            if exc.no_update:
                self._show_no_update(str(exc))
            else:
                self._show_error(str(exc))
            return False
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法安装", "无法读取更新包：%r" % (exc,))
            return False

        # 2) 解包 + 逐文件 sha256 复核 + 原子落位（任一不过一个字节都不写）
        try:
            target = lkp_package.stage_lkp(info)
        except lkp_package.LkpError as exc:
            QMessageBox.critical(self, "安装失败", "%s" % exc)
            return False
        except Exception as exc:  # noqa: BLE001 - 磁盘错误
            QMessageBox.critical(self, "安装失败", "写入文件失败：%r" % (exc,))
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
        try:
            box.setIcon(QMessageBox.Icon.Information)
        except AttributeError:  # pragma: no cover - PyQt5
            box.setIcon(QMessageBox.Information)
        box.setWindowTitle("已准备就绪")
        box.setText(READY_TEXT.replace("**", ""))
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
