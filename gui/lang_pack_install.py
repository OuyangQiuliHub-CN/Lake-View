# -*- coding: utf-8 -*-
"""Lake View 扩展包安装器（``.lag`` 语言包）。

结构与 VirtualBox 扩展包安装器同构（规格 ``docs/语言包格式.md`` §5）：

    ┌ 即将安装：繁體中文（zh_TW） ─────────────────────┐
    │ 语言包 · 153 条 · 作者 OuyangQiuli · 版本 1.0     │
    ├──────────────────────────────────────────────────┤
    │ EULA.txt 全文（等宽、只读、可滚动）               │
    ├──────────────────────────────────────────────────┤
    │ [ ] 我已阅读并同意上述条款        [安装] [取消]   │
    └──────────────────────────────────────────────────┘

设计约定
--------
* **只有**点「安装」才写文件；「取消」直接关窗，不留任何痕迹（L11）。
* 点「安装」时**重新校验**一次文件（双击前的结果可能已过期：文件能被替换）。
* 校验 / 写入逻辑全在 :mod:`utils.lang_pack`，本模块只做界面与确认流程。
* 纯原生控件，不加 QSS（跟随系统样式，避免与设置页的 Acrylic 主题打架）。
"""
from __future__ import annotations

import html

from gui._qt_compat import (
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

from utils import lang_pack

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
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _RICH_TEXT = Qt.RichText
    _HORIZONTAL = Qt.Horizontal
    _NO_WRAP = QPlainTextEdit.NoWrap

EULA_PLACEHOLDER = "此语言包未附带许可条款。"
AGREE_TEXT = "我已阅读并同意上述条款"
DIALOG_TITLE = "Lake View 扩展包安装器"

#: Toast 询问文案的 4 个 key（规格 §10：用**新装语言包自己的语言**显示，
#: 缺失时逐条回退简体原文）
TOAST_KEYS = ("语言包已安装", "是否立即切换界面语言？", "应用", "稍后")


def toast_texts(info) -> dict:
    """从语言包译表取 Toast 文案；缺失项回退简体原文（规格 §10）。"""
    table = getattr(info, "table", None) or {}
    return {key: (table.get(key) or key) for key in TOAST_KEYS}


def notify_installed(code: str, info=None) -> bool:
    """安装成功后发 Windows Toast 询问「是否立即切换界面语言？」（规格 §10）。

    两个硬前提，缺任一 Toast 会**静默丢弃**（``show()`` 返回成功、不报错）：
      ① 本进程 AUMID = ``lakeview.viewer.1``（viewer.py 启动时已设置）；
      ② 开始菜单快捷方式带 ``AppUserModelID: "lakeview.viewer.1"``
         （``LakeViewInstaller.iss`` 的 ``[Icons]`` 已加）。

    文案走 :func:`toast_texts`（**新装语言包自己的语言**，缺失回退简体）。
    点「应用」→ 写 ``config.ui_language`` + 弹确认框询问是否重启。

    ⚠️ WinRT 的 Activated 回调跑在**通知线程**，必须经 ``qt_safe.defer``
       回主线程才能碰 Qt 控件与配置；否则会在非 GUI 线程动 QMessageBox 崩溃。

    Returns:
        bool: 是否成功提交；失败只记录，**绝不影响安装结果**（调用点已 try）。
    """
    try:
        from utils.toast import show_langpack_toast
    except Exception:  # noqa: BLE001 - winrt 未打包时整体降级
        return False

    texts = toast_texts(info)
    name = str(getattr(info, "name", "") or code)

    def _on_action(lang_code: str, action: str) -> None:
        """Toast 回调：仅「应用」需要动作。"""
        if action != "apply":
            return

        def _apply() -> None:
            try:
                from utils.config import AppConfig
                AppConfig().set_ui_language(str(lang_code))
            except Exception:  # noqa: BLE001 - 写盘失败不阻塞
                pass
            try:
                from gui._qt_compat import QMessageBox
                box = QMessageBox()
                box.setIcon(QMessageBox.Icon.Information)
                box.setWindowTitle(texts["语言包已安装"])
                box.setText("%s\n%s" % (texts["是否立即切换界面语言？"],
                                       "重启程序后生效。现在重启吗？"))
                yes = box.addButton("立即重启", QMessageBox.ButtonRole.AcceptRole)
                box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
                box.exec()
                if box.clickedButton() is yes:
                    # 用项目已有的重启通道：utils/relaunch.spawn_restart 内部
                    # **先释放单实例锁再 spawn**（顺序是修复的一部分），并带
                    # --relaunch-wait 让新进程等旧进程退出。不要自己写 Popen。
                    try:
                        from utils.relaunch import spawn_restart
                        try:
                            from utils.single_instance import release_active_lock
                        except Exception:  # noqa: BLE001
                            release_active_lock = None
                        spawn_restart(release_lock=release_active_lock)
                        import sys as _sys
                        _sys.exit(0)
                    except Exception:  # noqa: BLE001 - 重启失败只提示
                        pass
            except Exception:  # noqa: BLE001
                pass

        # Toast 回调线程 -> 主线程（没有 Qt 事件循环时直接执行）
        try:
            from utils.qt_safe import defer
            defer(_apply)
        except Exception:  # noqa: BLE001
            _apply()

    return show_langpack_toast(
        code, name,
        texts["语言包已安装"], texts["是否立即切换界面语言？"],
        texts["应用"], texts["稍后"],
        on_action=_on_action)


def _version_tuple(value) -> tuple:
    import re
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(p) for p in parts) if parts else (0,)


def _compat_note(info) -> str:
    """``manifest.compat``（最低程序版本，v2 可选）高于当前版本时的提示。

    只提示、不阻断安装：语言包可能只用到旧特性，硬拒绝反而挡路。
    """
    compat = str(getattr(info, "compat", "") or "")
    if not compat:
        return ""
    try:
        from utils.version import VERSION_STRING
        if _version_tuple(compat) > _version_tuple(VERSION_STRING):
            return " · 需要 Lake View %s 或更高" % compat
    except Exception:  # noqa: BLE001
        pass
    return ""


def _monospace_font() -> QFont:
    """等宽字体（EULA 用）；取不到等宽族时退回系统默认。"""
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


class LangPackInstallerDialog(QDialog):
    """语言包安装确认对话框（模态）。

    Signals:
        installed(str): 安装成功后携带语言代码（设置页据此刷新列表）。
    """

    installed = pyqtSignal(str)

    def __init__(self, parent: QWidget = None, path: str = ""):
        super().__init__(parent)
        self._path = str(path or "")
        self._info = None          # 当前包信息（校验通过才有值）
        self._error = ""           # 打开时的校验失败原因
        self.setWindowTitle(DIALOG_TITLE)
        self.setModal(True)
        self.resize(560, 420)
        self.setMinimumSize(480, 340)
        self._build_ui()
        self.load_pack(self._path)

    # ── 界面 ──────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self.title_label = QLabel(self)
        self.title_label.setWordWrap(True)
        self.title_label.setTextFormat(_RICH_TEXT)
        root.addWidget(self.title_label)

        self.meta_label = QLabel(self)
        self.meta_label.setWordWrap(True)
        self.meta_label.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        root.addWidget(self.meta_label)

        self.eula_view = QPlainTextEdit(self)
        self.eula_view.setReadOnly(True)
        self.eula_view.setFont(_monospace_font())
        self.eula_view.setLineWrapMode(_NO_WRAP)
        root.addWidget(self.eula_view, 1)

        self.agree_check = QCheckBox(AGREE_TEXT, self)
        self.agree_check.setChecked(False)  # 默认不勾：未勾时「安装」禁用
        root.addWidget(self.agree_check)

        self.buttons = QDialogButtonBox(
            _BB.Ok | _BB.Cancel, _HORIZONTAL, self)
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

    def load_pack(self, path: str) -> None:
        """校验并展示包信息；校验失败时把原因显示在对话框里（不写文件）。"""
        self._path = str(path or "")
        self._info = None
        self._error = ""
        try:
            info = lang_pack.validate_pack(self._path)
        except lang_pack.LangPackError as exc:
            self._show_error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 打不开文件等
            self._show_error("无法读取语言包：%r" % (exc,))
            return

        self._info = info
        self.title_label.setText(
            "即将安装：<b>%s</b>（<code>%s</code>）"
            % (html.escape(info.name), html.escape(info.code)))
        self.meta_label.setText(html.escape(lang_pack.describe(info))
                                + _compat_note(info))
        eula = (info.eula or "").strip()
        self.eula_view.setPlainText(eula or EULA_PLACEHOLDER)
        self.agree_check.setEnabled(True)
        self._on_agree_toggled(self.agree_check.isChecked())

    def _show_error(self, reason: str) -> None:
        self._error = reason
        self.title_label.setText("无法安装此语言包")
        self.meta_label.setText(reason)
        self.eula_view.setPlainText("")
        self.agree_check.setChecked(False)
        self.agree_check.setEnabled(False)
        if self.install_button is not None:
            self.install_button.setEnabled(False)

    # ── 安装 ─────────────────────────────────────────────────

    def install(self) -> bool:
        """执行安装；成功返回 True 并关闭对话框。

        步骤严格按规格 §5：**重新校验** → 处理同 code 冲突 → 原子写入 →
        成功提示。
        """
        # 1) 重新校验（不信双击前的结论：文件可能已被替换）
        try:
            info = lang_pack.validate_pack(self._path)
        except lang_pack.LangPackError as exc:
            QMessageBox.warning(self, "无法安装", "%s" % exc)
            self._show_error(str(exc))
            return False
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法安装", "无法读取语言包：%r" % (exc,))
            return False

        code = info.code

        # 2) 同 code 已存在的处理
        try:
            if lang_pack.has_user_pack(code):
                answer = QMessageBox.question(
                    self, "已安装同名语言包",
                    "已安装同名语言包「%s」（%s），是否覆盖？"
                    % (info.name, code),
                    _MB.Yes | _MB.No, _MB.No)
                if answer != _MB.Yes:
                    return False
            elif lang_pack.has_builtin_pack(code):
                QMessageBox.information(
                    self, "将覆盖内置译法",
                    "「%s」是随程序发布的内置语言包。安装后将用此包的译法"
                    "覆盖内置版本（内置文件不会被修改，卸载此用户包即恢复）。"
                    % code)
        except Exception:  # noqa: BLE001 - 探测失败不阻塞安装
            pass

        # 3) 写入（临时文件 + 原子改名，失败不留残余）
        try:
            info, target = lang_pack.install_pack(self._path)
        except lang_pack.LangPackError as exc:
            QMessageBox.critical(self, "安装失败", "%s" % exc)
            return False
        except Exception as exc:  # noqa: BLE001 - 磁盘错误
            QMessageBox.critical(self, "安装失败", "写入文件失败：%r" % (exc,))
            return False

        # 安装/卸载后同进程也要能看到新包（译表缓存失效）
        try:
            from utils.i18n import reload_tables
            reload_tables()
        except Exception:  # noqa: BLE001
            pass

        # 4) 成功提示
        # §10 的 Toast（询问「是否立即切换语言」）唯一调用点；未实现时返回 False，
        # 失败绝不影响安装结果。
        try:
            notify_installed(info.code, info)
        except Exception:  # noqa: BLE001
            pass
        QMessageBox.information(
            self, "安装成功",
            "已安装 %s。切换到该语言需在设置中操作，并重启程序生效。"
            % info.name)
        self._info = info
        self._path = target
        try:
            self.installed.emit(code)
        except Exception:  # noqa: BLE001
            pass
        self.accept()
        return True
