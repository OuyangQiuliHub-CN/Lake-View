#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
崩溃/错误报告处理模块

统一对话框模板（_BaseReportDialog 基类）：
  - CrashDialog    : 严重错误/崩溃 → 红色(#c0392b) → 关闭=结束程序
  - ErrorReportDialog : 运行时错误 → 黄色(#F57C00) → 关闭=仅关窗口

两个窗口均支持：
  - 在独立 QApplication 实例中运行（确保崩溃时仍能弹出）
  - 导出 HTML/TXT 错误报告
  - 复制错误摘要到剪贴板
  - 可折叠详细信息面板
"""

import sys
import os
import traceback
import threading
import queue
from gui._qt_compat import (QApplication, QDialog, QMessageBox, QFileDialog,
                              QPushButton, QLabel, QTextEdit, QFrame, QGroupBox,
                              QVBoxLayout, QHBoxLayout, QScrollArea, QWidget,
                              QCheckBox)
from gui._qt_compat import Qt, QTimer
from gui._qt_compat import QFont, QColor, QGuiApplication, QClipboard
from gui._qt_compat import set_high_dpi
from datetime import datetime
from typing import Optional

COLOR_CRASH = "#c0392b"
COLOR_ERROR = "#F57C00"
COLOR_SUCCESS = "#27ae60"
COLOR_TEXT_DIM = "#666666"

try:
    from utils.resources import set_window_icon as set_icon
except ImportError:
    set_icon = None

# sip 守卫：判断控件 C++ 对象是否已被销毁（延迟回调点必须用）。
# 不可用时退化为「永不算删除」，不阻断功能（调用处另有 RuntimeError 兜底）。
try:
    from utils.qt_safe import is_deleted as sip_deleted
except Exception:  # pragma: no cover - 仅在 utils 不可导入时触发
    def sip_deleted(_obj) -> bool:
        """sip 不可用时的占位实现：保守认为对象仍存在。"""
        return False

_main_window_ref = None
_main_thread_app = None
_crash_queue = queue.Queue()


def set_main_window_ref(window):
    global _main_window_ref
    _main_window_ref = window


def set_main_thread_app(app):
    global _main_thread_app
    _main_thread_app = app


def _html_escape(text: str) -> str:
    """HTML 转义（报告生成失败时的兜底路径也要能安全输出）。"""
    try:
        return (str(text).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))
    except Exception:  # noqa: BLE001
        return ""


def _get_scaling() -> float:
    try:
        from ctypes import windll
        hdc = windll.user32.GetDC(0)
        dpi = windll.gdi32.GetDeviceCaps(hdc, 88)
        windll.user32.ReleaseDC(0, hdc)
        return max(1.0, min(dpi / 96.0, 1.5))
    except Exception:
        return 1.0


class _BaseReportDialog:
    _dialog_mode: str = "error"
    _title_text: str = "程序出现异常"
    _hint_text: str = "程序在执行过程中遇到了错误。"
    _color: str = COLOR_ERROR
    _brief_text: str = ""
    _detail_text: str = ""
    _report_title: str = "错误报告"
    _copy_brief_text: str = ""
    _window_title_suffix: str = "Lake View"

    def __init__(self, parent: Optional[QWidget] = None, standalone: bool = False):
        self._parent = parent
        self._own_app = False
        self.scaling = _get_scaling()
        self._detail_visible = False
        self._text_widget = None
        self._copy_status_label = None
        # 「已复制到剪贴板」提示的隐藏定时器：**必须是 dialog 的子对象**
        # （QTimer(dialog)），对话框销毁时 Qt 一并销毁定时器 → 定时器自动取消，
        # 绝不会在控件已析构后再去 setVisible（旧写法用 QTimer.singleShot +
        # lambda 捕获 QLabel，3 秒内关掉对话框就会二次崩溃）。
        self._copy_hide_timer = None
        self._app = None
        # True 表示 _show() 正通过 dialog.exec() 阻塞等待用户操作，
        # 此时退出动作必须等 exec() 返回后统一处理，不能在 Qt 槽函数里 sys.exit()
        self._blocking = False

        if not getattr(self, '_detail_text', '') or not self._detail_text:
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            self._detail_text = f"时间: {now_str}\n{getattr(self, '_brief_text', '')}"

        self._show(standalone=standalone)

    @staticmethod
    def _close_splash_if_exists():
        """关闭启动画面（当前版本无启动画面模块，保留空实现作为扩展点）"""
        pass

    def _load_icon_fallback(self, dialog):
        try:
            script_dir = os.path.dirname(os.path.abspath(__file__))
            icon_path = os.path.normpath(os.path.join(script_dir, "..", "assets", "crash_icon.png"))
            if os.path.exists(icon_path):
                from gui._qt_compat import QIcon
                dialog.setWindowIcon(QIcon(icon_path))
        except Exception:
            pass

    def _auto_save_log(self):
        pass

    @staticmethod
    def _spawn_restart():
        """以与当前进程相同的参数启动一个新实例。

        修复要点（详见 ``utils/relaunch.py`` 模块文档）：

        1. 冻结包下 ``sys.executable`` 与 ``sys.argv[0]`` 是同一个 ``view.exe``，
           直接 ``Popen([sys.executable] + sys.argv)`` 会变成
           ``view.exe view.exe ...`` —— 第二个 exe 被当成待打开文件，
           扩展名不支持 → 新进程立刻 ``sys.exit(1)``（「重启无效」根因一）；
        2. 旧进程还持有单实例互斥量 → 新进程被判成第二实例并退出（根因二）。
           因此 Popen **之前**先释放单实例锁，并给新进程传
           ``--relaunch-wait <旧 pid>``；
        3. 不再在 UI 线程 ``time.sleep``；用 DETACHED_PROCESS 让新进程脱离父进程。

        Returns:
            bool: 是否成功拉起新进程（失败已 print + 写 restart_failure.log）。
        """
        release_hook = None
        try:
            from utils.single_instance import release_active_lock
            release_hook = release_active_lock
        except Exception:
            release_hook = None
        try:
            from utils.relaunch import spawn_restart
        except Exception as exc:  # 极端裁剪环境下退回最小可用实现
            print(f"重启失败（无从加载 relaunch 模块）: {exc}")
            try:
                import subprocess
                args = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
                subprocess.Popen([sys.executable] + list(args),
                                 creationflags=0x00000008 | 0x00000200,
                                 close_fds=True)
                return True
            except Exception as inner:
                print(f"重启失败: {inner}")
                return False
        ok = spawn_restart(release_lock=release_hook)
        if not ok:
            print("重启失败：新进程未能拉起（详见 restart_failure.log）")
        return ok

    def _show(self, standalone: bool = False):
        self._close_splash_if_exists()
        self._auto_save_log()

        color = self._color
        mode = self._dialog_mode

        try:
            if self._parent is not None and not standalone:
                self._app = QApplication.instance()
                if self._app is None:
                    set_high_dpi()
                    self._app = QApplication([])
                dialog = QDialog(self._parent)
                dialog.setModal(True)
                self._own_app = False
            else:
                self._app = QApplication.instance()
                if self._app is None:
                    set_high_dpi()
                    self._app = QApplication([])
                    self._own_app = True
                dialog = QDialog()
        except Exception:
            print(f"\n{'='*60}")
            print(f"[{mode.upper()}] {self._title_text}")
            print(f"{self._brief_text}")
            if self._detail_text:
                print(f"\n--- 详情 ---\n{self._detail_text}")
            print(f"{'='*60}\n")
            sys.exit(1 if mode == "crash" else 0)

        self.dialog = dialog
        dialog.setWindowTitle(f"{self._report_title} - {self._window_title_suffix}")
        dialog.setMinimumSize(450, 350)

        if set_icon:
            icon_type = "crash" if self._dialog_mode == "crash" else "error"
            set_icon(dialog, icon_type)
        else:
            self._load_icon_fallback(dialog)

        w = min(int(520 * self.scaling), 650)
        h = min(int(420 * self.scaling), 550)
        dialog.resize(w, h)

        screen = self._app.primaryScreen()
        if screen:
            screen_geo = screen.geometry()
            x = (screen_geo.width() - w) // 2
            y = (screen_geo.height() - h) // 2
            dialog.move(x, y)

        main = QWidget(dialog)
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(15, 15, 15, 15)

        title_label = QLabel(f"⚠ {self._title_text}")
        title_font = QFont("Microsoft YaHei UI")
        title_font.setPointSize(12)
        title_font.setBold(True)
        title_label.setFont(title_font)
        title_label.setStyleSheet(f"color: {color};")
        title_label.setWordWrap(True)
        main_layout.addWidget(title_label)

        hint_label = QLabel(self._hint_text)
        hint_font = QFont("Microsoft YaHei UI")
        hint_font.setPointSize(9)
        hint_label.setFont(hint_font)
        hint_label.setStyleSheet(f"color: {COLOR_TEXT_DIM};")
        hint_label.setWordWrap(True)
        main_layout.addWidget(hint_label)

        brief_group = QGroupBox("错误摘要")
        brief_layout = QVBoxLayout()

        brief_display = (self._brief_text or "")[:300]
        if len(self._brief_text or "") > 300:
            brief_display += "..."

        brief_label = QLabel(brief_display)
        brief_font = QFont("Consolas")
        brief_font.setPointSize(9)
        brief_label.setFont(brief_font)
        brief_label.setStyleSheet(f"color: {color}; background-color: #f5f5f5; padding: 5px;")
        brief_label.setWordWrap(True)
        brief_layout.addWidget(brief_label)
        brief_group.setLayout(brief_layout)
        main_layout.addWidget(brief_group)

        self._detail_toggle_btn = QPushButton("▶ 显示详细信息")
        self._detail_toggle_btn.clicked.connect(self._toggle_detail)
        main_layout.addWidget(self._detail_toggle_btn)

        self._detail_container = QWidget()
        self._detail_layout = QVBoxLayout(self._detail_container)
        self._detail_layout.setContentsMargins(0, 0, 0, 0)
        self._detail_container.setVisible(False)

        detail_scroll = QScrollArea()
        detail_scroll.setWidgetResizable(True)
        detail_scroll.setFrameShape(QFrame.Shape.NoFrame)

        detail_text = QTextEdit()
        detail_text.setReadOnly(True)
        detail_text.setPlainText(self._detail_text)
        # 使用等宽字体，兼容中文显示
        font = QFont()
        font.setFamily("Consolas")
        font.setPointSize(9)
        # 备用中文字体
        font.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
        detail_text.setFont(font)
        detail_text.setStyleSheet("background-color: #f8f8f8; border: none; color: #333;")
        detail_scroll.setWidget(detail_text)
        self._detail_layout.addWidget(detail_scroll)
        main_layout.addWidget(self._detail_container)

        self._copy_status_label = QLabel("")
        self._copy_status_label.setStyleSheet(f"color: {COLOR_SUCCESS};")
        self._copy_status_label.setFont(QFont("Microsoft YaHei UI", 8))
        self._copy_status_label.setVisible(False)
        main_layout.addWidget(self._copy_status_label)

        btn_frame = QWidget()
        btn_layout = QHBoxLayout(btn_frame)
        btn_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.addWidget(btn_frame)

        self._build_buttons(btn_layout)

        main_layout.addStretch()

        dialog.setLayout(main_layout)
        dialog.finished.connect(self._on_dialog_finished)

        # 复制状态提示的隐藏定时器：绑定为 dialog 的子对象（单次）。
        # 子对象随 dialog 销毁而销毁，定时器不会再触发 → 无 RuntimeError。
        try:
            self._copy_hide_timer = QTimer(dialog)
            self._copy_hide_timer.setSingleShot(True)
            self._copy_hide_timer.setInterval(3000)
            self._copy_hide_timer.timeout.connect(self._hide_copy_status)
        except Exception:
            self._copy_hide_timer = None

        if self._own_app:
            # 我们自己创建的 QApplication：自己驱动事件循环
            dialog.show()
            self._app.exec()
            try:
                dialog.close()
            except Exception:
                pass
            if self._dialog_mode == "crash":
                should_restart = getattr(self, '_should_restart', False)
                if should_restart:
                    # 顺序不可交换：必须先 spawn（成功与否都已记录），再退出本进程。
                    # spawn 内部已在 Popen 之前释放单实例锁并传 --relaunch-wait。
                    self._exit_after_restart()
                sys.exit(0 if should_restart else 1)
            return

        if self._dialog_mode == "crash":
            # 崩溃对话框必须阻塞：QApplication 可能已存在但事件循环尚未启动
            # （典型场景：run_viewer 创建了 QApplication 之后主窗口构造失败），
            # 此时若走非模态的 dialog.show()，函数会立刻返回，调用方随即
            # sys.exit() 导致窗口一闪即没、用户完全看不到错误信息。
            # 这里改用模态 exec()，它自带独立的事件循环，无论外层循环是否
            # 运行都能正常显示并等待用户操作。
            self._blocking = True
            dialog.exec()
            should_restart = getattr(self, '_should_restart', False)
            if should_restart:
                # spawn 先于 sys.exit：新进程已拉起、旧锁已释放后再退出，
                # 否则旧进程先死会让新进程在 --relaunch-wait 上白等 15 秒。
                self._exit_after_restart()
            # 崩溃 = 终止程序；_exit()/_restart() 已在 exec() 返回前确定去向
            sys.exit(0 if should_restart else 1)

        # 运行时错误对话框：非模态显示，不打断调用方
        dialog.show()

    def _toggle_detail(self):
        self._detail_visible = not self._detail_visible
        self._detail_container.setVisible(self._detail_visible)
        if self._detail_visible:
            self._detail_toggle_btn.setText("▼ 隐藏详细信息")
        else:
            self._detail_toggle_btn.setText("▶ 显示详细信息")

    def _export_report(self):
        try:
            default_name = f"{self._report_title.lower().replace(' ', '_')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            path, _ = QFileDialog.getSaveFileName(
                self.dialog,
                f"保存{self._report_title}",
                default_name,
                "HTML 文件 (*.html);;文本文件 (*.txt)"
            )
            if not path:
                return

            if path.endswith(".html"):
                html = self._build_html_report()
                with open(path, "w", encoding="utf-8") as f:
                    f.write(html)
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(self._build_text_report())

            QMessageBox.information(self.dialog, "完成", f"报告已保存到:\n{path}")
        except Exception as e:
            QMessageBox.critical(self.dialog, "导出失败", str(e))

    def _build_html_report(self) -> str:
        """渲染 HTML 报告（信息收集与排版交给 utils.crash_report）。"""
        color = self._color
        try:
            from utils.crash_report import build_html_report
            info = getattr(self, "_crash_info", None)
            if info is None:
                info = {"summary": self._brief_text or "",
                        "frames": [], "chain": [], "locals": [],
                        "context": {}, "environment": {},
                        "log_tail": [], "traceback_text": self._detail_text or "",
                        "location": "（未知）",
                        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            html_text = build_html_report(info, title=self._report_title)
        except Exception as exc:  # noqa: BLE001 - 报告生成失败也不能崩
            brief_esc = _html_escape(self._brief_text or "")
            detail_esc = _html_escape(self._detail_text or "")
            html_text = (
                "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='UTF-8'>"
                "<title>%s - Lake View</title></head><body>"
                "<h1 style='color:%s'>⚠ %s</h1>"
                "<p><b>%s</b></p><pre>%s</pre>"
                "<p style='color:#888'>（详细报告生成失败：%s）</p>"
                "</body></html>"
                % (_html_escape(self._report_title), color,
                   _html_escape(self._report_title), brief_esc, detail_esc,
                   _html_escape(str(exc))))
        return html_text

    def _build_text_report(self) -> str:
        """渲染纯文本报告。"""
        try:
            from utils.crash_report import build_text_report
            info = getattr(self, "_crash_info", None)
            if info is None:
                return "%s\n\n%s\n\n%s" % (self._report_title,
                                          self._brief_text or "",
                                          self._detail_text or "")
            return build_text_report(info, title=self._report_title)
        except Exception:  # noqa: BLE001
            return "%s\n\n%s\n\n%s" % (self._report_title,
                                      self._brief_text or "",
                                      self._detail_text or "")

    def _copy_brief(self):
        """把错误摘要写入剪贴板，并用**绑定 dialog 的单次定时器**隐藏提示。

        旧实现 ``QTimer.singleShot(3000, lambda: label.setVisible(False))`` 把
        QLabel 捕获进 lambda：对话框在 3 秒内被关闭 / 销毁后，回调仍会触发，
        访问已删除的 C++ 对象抛 ``RuntimeError: wrapped C/C++ object of type
        QLabel has been deleted``——崩溃对话框里这就是二次崩溃。
        现改为 dialog 的子对象 QTimer + 带 sip 守卫的槽，双向消除该隐患。
        """
        label = self._copy_status_label
        copy_text = self._copy_brief_text or self._brief_text or ""
        try:
            clipboard = QGuiApplication.clipboard()
            clipboard.setText(copy_text)
        except Exception as exc:
            self._show_copy_status("✗ 复制失败: %s" % exc)
            return
        self._show_copy_status("✓ 错误摘要已复制到剪贴板")
        timer = self._copy_hide_timer
        if timer is not None:
            try:
                timer.start(3000)
            except RuntimeError:
                # 定时器已随对话框销毁：什么都不用做（提示本来也不会再显示）
                pass

    def _show_copy_status(self, text: str) -> None:
        """安全地显示复制状态提示（控件已销毁时静默跳过）。"""
        label = self._copy_status_label
        if label is None or sip_deleted(label):
            return
        try:
            label.setText(text)
            label.setVisible(True)
        except RuntimeError:
            pass

    def _hide_copy_status(self) -> None:
        """定时器槽：隐藏「已复制」提示（对象已销毁时静默返回）。"""
        label = self._copy_status_label
        # 三重守卫：None / sip 已删除 / 调用时已删除（RuntimeError），
        # 任意一层命中都不会把异常抛进 Qt 事件循环。
        if label is None or sip_deleted(label):
            return
        try:
            label.setVisible(False)
        except RuntimeError:
            pass

    def _build_buttons(self, btn_layout: QHBoxLayout):
        raise NotImplementedError

    def _on_close(self):
        raise NotImplementedError

    def _on_dialog_finished(self):
        self._on_close()


class CrashDialog(_BaseReportDialog):
    _dialog_mode = "crash"
    _color = COLOR_CRASH
    _window_title_suffix = "Lake View (严重错误)"

    def __init__(self, exc_type, exc_value, exc_tb, parent=None):
        self.exc_type = exc_type
        self.exc_value = exc_value
        self.exc_tb = exc_tb
        self.tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        # 完整信息（栈帧 / 异常链 / 局部变量 / 运行时上下文 / 日志尾部）
        # 供 HTML 与文本报告复用；采集失败绝不影响崩溃对话框本身。
        try:
            from utils.crash_report import collect_crash_info
            self._crash_info = collect_crash_info(
                exc_type, exc_value, exc_tb,
                main_window=_main_window_ref)
        except Exception:  # noqa: BLE001
            self._crash_info = None
        self._should_restart = False
        # 用户是否已明确做出选择（点"关闭程序"/"重新启动程序"），
        # 用于区分"点标题栏 X 被动关闭"与"已做出选择后对话框结束"，
        # 避免 finished 信号把 _should_restart 又改回 False
        self._decided = False

        self._title_text = "程序遇到了严重错误"
        self._hint_text = "程序遇到了无法恢复的错误。\n您可以导出错误报告或重新启动程序。"
        self._brief_text = f"{exc_type.__name__}: {exc_value}"
        if len(self._brief_text) > 200:
            self._brief_text = self._brief_text[:200] + "..."
        self._detail_text = self.tb_text
        self._report_title = "程序崩溃报告"
        self._copy_brief_text = f"{exc_type.__name__}: {exc_value}"

        self._hide_main_window()

        standalone = parent is None
        super().__init__(parent=parent, standalone=standalone)

    def _hide_main_window(self):
        global _main_window_ref
        if _main_window_ref:
            try:
                _main_window_ref.hide()
            except Exception:
                pass

    def _build_buttons(self, btn_layout: QHBoxLayout):
        export_btn = QPushButton("导出错误报告")
        export_btn.clicked.connect(self._export_report)
        btn_layout.addWidget(export_btn)

        copy_btn = QPushButton("复制错误摘要")
        copy_btn.clicked.connect(self._copy_brief)
        btn_layout.addWidget(copy_btn)

        btn_layout.addStretch()

        restart_btn = QPushButton("重新启动程序")
        restart_btn.clicked.connect(self._restart)
        btn_layout.addWidget(restart_btn)

        close_btn = QPushButton("关闭程序")
        close_btn.clicked.connect(self._exit)
        btn_layout.addWidget(close_btn)

    def _restart(self):
        self._decided = True
        self._should_restart = True
        self._do_exit_or_restart()

    def _exit(self):
        self._decided = True
        self._should_restart = False
        self._do_exit_or_restart()

    def _do_exit_or_restart(self):
        """
        处理"关闭程序" / "重新启动程序"。

        _blocking=True 时（_show() 正通过 dialog.exec() 阻塞），这里只负责关闭
        对话框让 exec() 返回，真正的重启与 sys.exit() 由 _show() 在 exec() 返回
        后执行 —— 在 Qt 槽函数内直接 sys.exit() 会抛出 SystemExit 并冲进 Qt 的
        C++ 事件循环，导致进程异常终止。
        """
        if self._own_app:
            self._app.quit()
            return

        self.dialog.close()

        if self._blocking:
            return

        if self._should_restart:
            # 非阻塞路径：spawn 成功 / 失败都已记录，随后退出本进程
            self._exit_after_restart()
        sys.exit(0 if self._should_restart else 1)

    def _exit_after_restart(self):
        """拉起新进程（失败也要记录），返回后调用方继续 ``sys.exit``。

        集中到一个方法的原因：``_show()`` 的两条退出路径（自有 QApplication /
        阻塞 exec）与 :meth:`_do_exit_or_restart` 的非阻塞路径必须用同一套
        「先 spawn 后退出」顺序，避免三处各写一遍而漂移。
        """
        ok = self._spawn_restart()
        if not ok:
            # 提示用户：不给任何反馈的「点了没反应」是最差体验
            print("重新启动程序失败：请手动重新打开 Lake View。")
            try:
                self._write_failure_hint()
            except Exception:
                pass

    def _write_failure_hint(self):
        """把重启失败追加到崩溃日志（与 relaunch 的 restart_failure.log 同目录）。"""
        try:
            base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
            log_dir = os.path.join(base, "LakeView")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "restart_failure.log"),
                      "a", encoding="utf-8") as handle:
                handle.write("[%s] 崩溃对话框：重新启动程序失败\n"
                             % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        except Exception:
            pass

    def _on_close(self):
        # 用户尚未明确选择（例如点了标题栏的 X）时，按"关闭程序"处理
        if not self._decided:
            self._exit()

    @staticmethod
    def show_crash_dialog(exc_type, exc_value, exc_tb, parent=None):
        """
        兼容 run_viewer 调用的崩溃对话框入口（会阻塞直到用户关闭）。

        直接复用模块级的 show_crash_dialog_safe()，它带有防重入保护以及
        "对话框本身失败时降级为控制台输出"的兜底逻辑。

        Args:
            exc_type: 异常类型
            exc_value: 异常实例
            exc_tb: 异常 traceback 对象
            parent: 可选的父窗口，用于对话框归属与居中；无父窗口时对话框独立运行
        """
        show_crash_dialog_safe(exc_type, exc_value, exc_tb, parent=parent)


class ErrorReportDialog(_BaseReportDialog):
    _dialog_mode = "error"
    _color = COLOR_ERROR

    def __init__(self, title: str = "程序出现异常", error_msg: str = "",
                 detail_text: str = "", parent: Optional[QWidget] = None):
        self._report_title = title
        self._title_text = title
        self._hint_text = "程序在执行过程中遇到了错误。\n您可以导出错误报告或复制错误摘要以供排查。"
        self._brief_text = error_msg
        display_msg = error_msg
        if len(display_msg) > 300:
            display_msg = display_msg[:300] + "..."
        self._display_brief = display_msg
        self._detail_text = detail_text or f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n{error_msg}"
        self._copy_brief_text = error_msg

        super().__init__(parent=parent, standalone=False)

    def _build_buttons(self, btn_layout: QHBoxLayout):
        export_btn = QPushButton("导出错误报告")
        export_btn.clicked.connect(self._export_report)
        btn_layout.addWidget(export_btn)

        copy_btn = QPushButton("复制错误摘要")
        copy_btn.clicked.connect(self._copy_brief)
        btn_layout.addWidget(copy_btn)

        btn_layout.addStretch()

        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self._on_close)
        btn_layout.addWidget(close_btn)

    def _on_close(self):
        try:
            self.dialog.close()
        except Exception:
            pass


def install_crash_handler():
    """安装全局异常处理器"""
    original_excepthook = sys.excepthook

    def _gui_excepthook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            original_excepthook(exc_type, exc_value, exc_tb)
            return

        # 落盘：windowed 模式下用户看不到控制台，日志是唯一的可追溯手段
        try:
            from utils.boot_log import log_exception
            log_exception(exc_type, exc_value, exc_tb, prefix="未捕获异常（GUI 处理器）")
        except Exception:
            pass

        # 检查是否已经有一个CrashDialog在运行
        global _is_showing_dialog
        if _is_showing_dialog:
            return
        
        try:
            _is_showing_dialog = True
            CrashDialog(exc_type, exc_value, exc_tb)
        except Exception as e:
            # 如果CrashDialog也失败了，至少打印错误
            try:
                import traceback
                tb_str = ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))
                print(f"\n{'='*60}")
                print(f"[CRITICAL ERROR] {exc_type.__name__}: {exc_value}")
                print(f"\n--- Traceback ---\n{tb_str}")
                print(f"{'='*60}\n")
            except Exception:
                pass
            original_excepthook(exc_type, exc_value, exc_tb)
        finally:
            _is_showing_dialog = False

    sys.excepthook = _gui_excepthook

    if hasattr(threading, "excepthook"):
        original_thread_hook = threading.excepthook

        def _thread_excepthook(args):
            if args.exc_type and not issubclass(args.exc_type, KeyboardInterrupt):
                # 在线程中发生异常时，尝试在主线程中显示对话框
                if _main_thread_app:
                    try:
                        def show_crash_dialog():
                            """主线程回调：弹出崩溃对话框（已销毁的 QApplication 上静默跳过）。"""
                            try:
                                CrashDialog(
                                    args.exc_type, args.exc_value, args.exc_tb,
                                    parent=None,
                                )
                            except Exception as e:
                                import traceback
                                print(f"线程异常对话框显示失败: {e}")
                                print(traceback.format_exc())

                        # 绑定 _main_thread_app 的生命周期：应用已销毁时不再回调，
                        # 避免在已析构的 QApplication 上创建对话框（RuntimeError）。
                        try:
                            from utils.qt_safe import safe_call as _safe_call
                            QTimer.singleShot(0, lambda: _safe_call(
                                _main_thread_app, show_crash_dialog))
                        except Exception:
                            QTimer.singleShot(0, show_crash_dialog)
                    except Exception:
                        original_thread_hook(args)
                else:
                    try:
                        CrashDialog(args.exc_type, args.exc_value, args.exc_tb)
                    except Exception:
                        original_thread_hook(args)
            else:
                original_thread_hook(args)

        threading.excepthook = _thread_excepthook


# 全局标志，防止重复显示对话框
_is_showing_dialog = False


def show_error_dialog(title: str, error_msg: str, detail_text: str = ""):
    """
    显示错误报告对话框
    
    Args:
        title: 对话框标题
        error_msg: 错误摘要信息
        detail_text: 详细错误信息
    """
    try:
        dialog = ErrorReportDialog(title, error_msg, detail_text)
        return dialog
    except Exception as e:
        import traceback
        print(f"显示错误对话框失败: {e}")
        print(traceback.format_exc())
        return None


def show_crash_dialog_safe(exc_type, exc_value, exc_tb, parent=None):
    """
    安全地显示崩溃对话框（崩溃模式下会阻塞，直到用户关闭或选择重启）
    
    Args:
        exc_type: 异常类型
        exc_value: 异常值
        exc_tb: 异常堆栈
        parent: 可选的父窗口；为 None 时对话框独立运行
    """
    global _is_showing_dialog
    
    if _is_showing_dialog:
        return
    
    try:
        _is_showing_dialog = True
        CrashDialog(exc_type, exc_value, exc_tb, parent=parent)
    except Exception as e:
        import traceback
        tb_str = ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))
        print(f"\n{'='*60}")
        print(f"[CRITICAL ERROR] {exc_type.__name__}: {exc_value}")
        print(f"\n--- Traceback ---\n{tb_str}")
        print(f"{'='*60}\n")
    finally:
        _is_showing_dialog = False
