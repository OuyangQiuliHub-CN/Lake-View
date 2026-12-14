# -*- coding: utf-8 -*-
"""设置对话框：通用 / 系统（文件关联与协议） / 关于 三个页签。

设计要点
--------
* 纯平面 2D 原生控件，无阴影、渐变、动画等特效。
* **所有配置写入都集中在 :meth:`SettingsDialog.apply_changes`**：只有点
  「应用」或「确定」才落盘；切换页签、点「取消」或直接关闭窗口均不写入。
* 文件关联的注册表写入统一交给
  ``utils.file_association.build_association_plan``（纯函数）+ ``apply_association_plan``
  （唯一写 HKCU 的入口）。验证阶段可对后者做 mock，不产生系统级变更。
* 本模块只依赖 ``gui._qt_compat``，与 PyQt5 / PyQt6 双兼容。
"""

from __future__ import annotations

import os
import sys
from typing import Dict, List, Optional

from gui._qt_compat import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QColor,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QThread,
    QMessageBox,
    QPalette,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTimer,
    QVBoxLayout,
    QWidget,
    Qt,
    pyqtSignal,
)

from utils import file_association
from utils.config import AppConfig
from utils.version import VERSION_STRING

# 打开「Windows 设置 > 默认应用」中本程序的开关页。
# 绑定由 utils.qt_binding 统一选定；QUrl 在 QtCore、QDesktopServices 在 QtGui
# （实测 PySide6 与 PyQt6 的模块归属完全一致）。
from utils.qt_binding import qt_core as _qbc, qt_gui as _qbg

QUrl = _qbc.QUrl
QDesktopServices = _qbg.QDesktopServices

# Qt6 把标准按钮 / 消息框按钮收进子枚举；Qt5 挂在类顶层，统一取一次。
try:
    _BB = QDialogButtonBox.StandardButton
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _BB = QDialogButtonBox
try:
    _MB = QMessageBox.StandardButton
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _MB = QMessageBox

# Qt6 把 QPalette.ColorRole 收进子枚举（QPalette.ColorRole.Window）；Qt5 直接挂
# 在 QPalette 顶层（QPalette.Window）。统一取一次「Window」角色，供系统页背景填充，
# 兼容两套运行环境。
try:
    _PAL_WINDOW = QPalette.ColorRole.Window
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _PAL_WINDOW = QPalette.Window

# Base 角色 = 页面实际底色（浅色主题 #ffffff），滚动区填充用它才不会
# 与页面产生色差（用 Window 角色会画出灰块）。
try:
    _PAL_BASE = QPalette.ColorRole.Base
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _PAL_BASE = QPalette.Base

#: 兜底界面语言（BCP-47 源语言；v2 §0 起不再用 zh_CN 下划线写法）
_LANG_FALLBACK = "zh-CN"

# ── 更新页文案（规格 §7.3 / §7.4，**原文照抄，不要改写**）────────────
EARLY_ACCESS_LABEL = "当更新发布时立即获取"
EARLY_ACCESS_HINT = ("当更新发布时，作为第一批获取这种更新的人员，"
                     "即便是正式版更新，也可能携带不稳定。")
BETA_WARN_TITLE = "切换到测试版频道？"
BETA_WARN_TEXT = ("测试版包含尚未充分验证的新功能与修复，可能不稳定、"
                  "可能丢失数据。\n建议仅在非关键设备上升级。")
BETA_WARN_CONTINUE = "继续切换"
BETA_WARN_CANCEL = "取消"
BETA_OK_TITLE = "已切换到测试版频道"
METERED_LABEL = "使用按流量计费的网络安装更新"
METERED_HINT = ("勾选后，即使当前连接是按流量计费的网络（如手机热点）"
                "也会下载更新。")
BETA_OK_TEXT = "测试更新仅对 beta 频道可见"

#: 状态列配色（可安装绿 / 待应用蓝 / 其余灰 / 需新版橙）
STATUS_COLORS = {
    "可安装": "#107c10",
    "已下载待应用": "#005a9e",
    "已是最新": "#666666",
    "需要更高程序版本": "#a06000",
    "用户拒绝": "#666666",
}

# ── Qt5 / Qt6 枚举差异（语言包表格用）──────────────────────────────
try:  # Qt6
    _SEL_ROWS = QAbstractItemView.SelectionBehavior.SelectRows
    _SEL_SINGLE = QAbstractItemView.SelectionMode.SingleSelection
    _NO_EDIT = QAbstractItemView.EditTrigger.NoEditTriggers
    _HV_STRETCH = QHeaderView.ResizeMode.Stretch
    _HV_CONTENTS = QHeaderView.ResizeMode.ResizeToContents
    _USER_ROLE = Qt.ItemDataRole.UserRole
    _ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _SEL_ROWS = QAbstractItemView.SelectRows
    _SEL_SINGLE = QAbstractItemView.SingleSelection
    _NO_EDIT = QAbstractItemView.NoEditTriggers
    _HV_STRETCH = QHeaderView.Stretch
    _HV_CONTENTS = QHeaderView.ResizeToContents
    _USER_ROLE = Qt.UserRole
    _ALIGN_CENTER = Qt.AlignCenter

#: 语言包表格的单元格只读标志（Qt6 / Qt5 的 ItemFlag 嵌套位置不同）
try:
    _READONLY_FLAG = Qt.ItemFlag.ItemIsEditable
except AttributeError:  # pragma: no cover - PyQt5
    _READONLY_FLAG = Qt.ItemIsEditable

#: 复选框单元格（更新列表的「勾选」列）：Qt6 / Qt5 的枚举嵌套位置不同
try:  # Qt6
    _CHECKABLE = Qt.ItemFlag.ItemIsUserCheckable
    _CHECKED = Qt.CheckState.Checked
    _UNCHECKED = Qt.CheckState.Unchecked
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _CHECKABLE = Qt.ItemIsUserCheckable
    _CHECKED = Qt.Checked
    _UNCHECKED = Qt.Unchecked

#: QDialog.Accepted（两套绑定都是 1，但用枚举更清晰）
try:
    _DLG_ACCEPTED = QDialog.DialogCode.Accepted
except AttributeError:  # pragma: no cover - PyQt5
    _DLG_ACCEPTED = QDialog.Accepted

# 设置对话框的局部样式表：去掉 Windows 默认 QGroupBox 的灰色边框与凹陷底色，
# 只留标题文字；同时让分组标题与内容对齐更紧凑。
# ⚠️ 不要在这里给 QWidget / QDialog 设 background-color——设置对话框自身要挂
#    Acrylic 材质，任何不透明背景都会把半透明效果洗成实色。



def _log(message):
    """写文件日志（绝不向 stdout 输出，绝不抛异常）。

    与 ``gui/thumbnail_service.py`` 的 ``_log`` 同一套约定：windowed 打包下
    stdout 可能为 None，调试文本一律走 ``utils.boot_log.write_log`` 落盘。
    """
    try:
        from utils.boot_log import write_log
        write_log("[settings] %s" % message)
    except Exception:
        pass


class _UpdateCheckThread(QThread):
    """后台拉取补丁索引 ``index.xml``（规格 §7.1 / §7.2）。

    为什么必须走线程：索引是网络请求，在主线程等待会让整个设置页卡死。
    灰度过滤也在**这里**做（复用 ``utils.update_service.visible_packages``，
    与后台服务同一套判定，不会出现"列表能看到、服务不下载"）。

    ``run`` **绝不抛异常**：结果统一是 dict，失败只填 ``error``。
    """

    done = pyqtSignal(object)

    def __init__(self, current_version: str, channel: str, proxy: str,
                 early_access: bool = False, parent=None):
        super().__init__(parent)
        self._current = current_version
        self._channel = channel
        self._proxy = proxy
        self._early = bool(early_access)

    def run(self) -> None:  # noqa: D401 - 线程入口
        result = {"packages": [], "error": "", "current": self._current,
                  "channel": self._channel, "early_access": self._early}
        try:
            from utils import update_service
            packages, error = update_service.fetch_index_packages()
            if error:
                result["error"] = error
            else:
                result["packages"] = update_service.visible_packages(
                    packages, early_access=self._early, channel=self._channel)
                result["total"] = len(packages)
        except Exception as exc:  # noqa: BLE001 - 兜底，绝不崩线程
            result["error"] = "检查更新异常：%r" % (exc,)
        self.done.emit(result)


class _LangPackJobThread(QThread):
    """后台执行一次语言包网络操作（拉索引 / 下载包），结果经信号回主线程。

    为什么必须走线程：两者都是网络请求，在主线程等待会让整个设置页卡死。
    ``job`` 本身也只允许出错时抛异常，这里再兜一层转成 ``{"error": ...}``，
    保证线程绝不会带着未捕获异常结束（那会让 QThread 直接崩进程）。
    """

    done = pyqtSignal(object)

    def __init__(self, job, parent=None):
        super().__init__(parent)
        self._job = job

    def run(self) -> None:  # noqa: D401 - 线程入口
        try:
            result = self._job()
        except Exception as exc:  # noqa: BLE001 - 兜底，绝不崩线程
            result = {"error": repr(exc)}
        if not isinstance(result, dict):
            result = {"result": result}
        self.done.emit(result)


def _show_log_box(parent, text: str) -> None:
    """展示「本版更新日志」——**按 Markdown 渲染**（CHANGELOG 是 Markdown）。

    为什么不用 QMessageBox：``setText`` 只做纯文本，用户看到的是
    ``## [1.8.2]`` ``**加粗**`` 原样输出（2026-12-13 用户截图反馈）。
    改用 ``QTextBrowser.setMarkdown()``（Qt 5.14+）按标题/列表/代码渲染；
    解析失败回退纯文本，绝不因渲染问题让对话框打不开。
    """
    from gui._qt_compat import QDialog, QTextBrowser, QVBoxLayout, QPushButton

    dialog = QDialog(parent)
    dialog.setWindowTitle("本版更新日志")
    dialog.resize(640, 560)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(12, 12, 12, 10)
    layout.setSpacing(8)

    browser = QTextBrowser(dialog)
    browser.setOpenExternalLinks(True)
    try:
        browser.setMarkdown(text)
    except Exception:  # noqa: BLE001 - 老版本 Qt 没有 setMarkdown
        browser.setPlainText(text)
    layout.addWidget(browser, 1)

    close_btn = QPushButton("确定", dialog)
    close_btn.clicked.connect(dialog.accept)
    layout.addWidget(close_btn)
    dialog.exec()


class SettingsDialog(QDialog):
    """Lake View 设置对话框（三个页签 + 确定 / 取消 / 应用）。"""

    # GPU 能力探测在工作线程完成，用信号把结果排队回主线程再改控件
    # （跨线程直接改 QWidget 会崩，QTimer 也只能在 GUI 线程用）。
    gpu_caps_ready = pyqtSignal(object)

    def __init__(self, viewer: QWidget, parent: Optional[QWidget] = None):
        super().__init__(parent)
        # ⚠️ 不要给本对话框设 WA_OpaquePaintEvent / autoFillBackground：
        #    2026-12-13 曾这样治「两组按钮」，结果根窗口画成不透明白底、
        #    tabs 内部仍透明 → 出现白边 + 桌面图案透出，且 showEvent 里的
        #    setFixedSize 按旧尺寸锁死，底部「确定/取消」被挤出可视区。
        #    残影改用下面 showEvent 的「显示后强制重绘」处理。
        self.viewer = viewer
        self.config = getattr(viewer, "config", None) or AppConfig()
        self._assoc_checks: Dict[str, QCheckBox] = {}
        self._apply_button: Optional[QPushButton] = None
        self._gpu_caps = None
        self._gpu_caps_thread = None
        self._gpu_probe_done = False
        try:
            import datetime as _dt, os as _os
            _folder = _os.path.join(_os.path.expanduser("~"), ".lake_view")
            _os.makedirs(_folder, exist_ok=True)
            with open(_os.path.join(_folder, "ui_trace.log"), "a", encoding="utf-8") as _fh:
                _fh.write("%s [%d] SettingsDialog 实例创建 id=%x parent=%r\n" % (
                    _dt.datetime.now().strftime("%H:%M:%S.%f")[:-3],
                    _os.getpid(), id(self), type(parent).__name__))
        except Exception:  # noqa: BLE001 - 诊断日志不影响界面
            pass
        self._build_ui()
        self._load_settings()
        # 系统页初始勾选态快照：只有与快照存在差异时才生成关联计划并写 HKCU，
        # 用户仅改「通用」页时完全不触碰注册表。应用成功后刷新快照。
        self._assoc_snapshot = self._association_state()
        # 在 _load_settings 之后连接信号：避免载入初始勾选态时误触发
        # _on_setting_changed 把「应用」按钮提前置为可用（初始应禁用）。
        self._connect_setting_signals()
        self.setWindowTitle("设置")
        self.setMinimumSize(520, 460)
        # ⚠️ 尺寸必须在 **show 之前**定稿。
        #    原来是硬编码 resize(560, 520)，而布局真实尺寸只有约 533x505：
        #    首帧按 560x520 画（底部按钮在 y≈355），showEvent 里再 adjustSize
        #    缩到 533x505（按钮跳到 y≈315）→ DWM 没清首帧 → 用户看到**两组**
        #    「确定/取消/应用」，挪一下窗口才消失（2026-12-13 截图实测）。
        #    这里先 adjustSize() 取真实尺寸、兜住 minimumSize，再 setFixedSize，
        #    首帧即为最终尺寸，不存在"重排帧"，残影从根上消失。
        try:
            self.adjustSize()
            self.resize(max(self.size().width(), 520),
                        max(self.size().height(), 460))
            self.setFixedSize(self.size())
        except Exception:  # noqa: BLE001 - 尺寸失败退化为原来的固定尺寸
            self.resize(560, 520)
        # **不设任何样式表**：空 QSS 也会让 Qt 挂上 QStyleSheetStyle 接管绘制，
        # 观感就偏离系统默认了。分组框的边框用 QGroupBox.setFlat(True) 处理
        # （原生方式，不影响布局）。
        # 设置对话框**使用系统默认窗口样式**（不申请 alpha 表面、不挂 DWM 材质）。
        # 2026-12-12 定案：材质在本对话框上始终无法稳定呈现（8 轮尝试均失败，
        # 详见 _prepare_translucent_surface 的说明），且尝试过程会连带破坏
        # 复选框指示器等控件。保持系统默认最稳。
        # 异步探测显卡能力（绝不阻塞 UI）；结果经信号回到主线程更新文案。
        self.gpu_caps_ready.connect(self._on_gpu_caps_ready)
        # GPU 加速开关已移除，无需再探测显卡能力（省掉一次工作线程）

    # ── 分组（无边框）────────────────────────────────────────

    def _make_section(self, title: str, parent: QWidget):
        """构造一个**没有边框**的分组：标题标签 + 普通容器。

        为什么不直接用 QGroupBox：QGroupBox 自带一圈 frame，去掉它只能靠
        QSS 改 border/margin，而 QSS 一旦改动 margin/padding，它的 sizeHint
        就与子控件实际几何不一致 → 内容溢出容器、标题与内容压在一起
        （真机实测连续踩坑：文字重叠、条目画到区外）。``setFlat(True)`` 虽不
        影响布局，却会在标题后留下一条横杠。

        这里用「普通 QLabel 当标题 + 普通 QWidget 当内容容器」，布局计算
        完全由标准控件规则决定，既没有边框，也不与布局纠缠。

        Returns:
            tuple: ``(标题 QLabel, 内容 QWidget)``。
        """
        label = QLabel(title, parent)
        label.setObjectName("sectionTitle")
        label.setStyleSheet(
            "color: #4a4a4f; font-weight: 600; padding: 2px 0 4px 0;")
        body = QWidget(parent)
        body.setAutoFillBackground(False)
        return label, body

    # ── 窗口定位 ──────────────────────────────────────────────

    def showEvent(self, event):
        """显示时按**父窗口中心**定位，并夹取到屏幕可视区内。

        为什么必须显式定位：``QDialog`` 带 parent 时由窗口管理器自行决定位置，
        在 Windows 上经常把对话框丢到屏幕下方或边缘（用户报"设置页打开总是朝下"）。
        这里按父窗口中心对齐，再用 ``availableGeometry()`` 夹取，保证：
          * 父窗口在屏幕中央 → 对话框也在中央；
          * 父窗口贴边/最小化 → 对话框仍完整落在可视区内，不被裁掉。

        注意用 ``frameGeometry()``（含窗口边框）而不是 ``geometry()``（客户区）：
        Qt 的 ``QDialog::adjustPosition()`` 夹的是**客户区**，按客户区算会让
        frame 溢出屏幕 2px。

        ⚠️ 必须**延后一拍**再定位：``QDialog::adjustPosition()`` 会在 show
        期间自行调整一次位置，那一刻 ``frameGeometry()`` 还没稳定（边框尺寸、
        阴影都未定），立即用它算「边框与客户区的偏移」会算错——真机实测
        中心偏差 29px、底部溢出可用区 12px。延到事件循环下一拍，窗口尺寸与
        边框已定，再定位才准确。
        """
        super().showEvent(event)
        # ── 锁定窗口尺寸（不可用鼠标拖动改变大小）────────────────────
        # ⚠️ **必须在这里锁，不能在 __init__ 里锁**：__init__ 时布局尚未计算，
        #    resize() 给的尺寸不是内容真正需要的尺寸；在高 DPI（150%）下会
        #    锁出一个比内容高的窗口，底部多出的区域没有任何控件绘制 →
        #    出现一块**黑色矩形**（用户真机截图）。
        #    到 showEvent 时 Qt 已按布局的 sizeHint 调整过，size() 正好贴合
        #    内容；此时 setFixedSize 尺寸不变，不会触发 resize、不会闪烁。
        if not getattr(self, "_size_locked", False):
            self._size_locked = True
            try:
                # ⚠️ **必须先 adjustSize()**：此刻 self.size() 还是 Windows 给
                #    QDialog 的默认尺寸（640x480），布局算出的真实内容只有
                #    ~560x370。直接 setFixedSize(self.size()) 会把窗口锁成
                #    480 高 —— 内容在上方、底部留 ~110px 空白，随后 Qt 重排，
                #    底部按钮从 y≈355 跳到 y≈315；DWM 没清首帧，于是看到
                #    **两组「确定/取消/应用」**（截图实测，挪窗口才消失）。
                #    adjustSize() 让窗口一次就到真实尺寸，从根上消除"重排帧"。
                self.adjustSize()
                self.setFixedSize(self.size())
            except Exception:  # noqa: BLE001
                pass
        QTimer.singleShot(0, self._center_on_parent)
        # 清首次显示的旧帧（DWM 合成残影）：
        # 现象（2026-12-13 实测）：首次显示时底部出现**两组**「确定/取消/应用」，
        # **拖动窗口即消失**；ui_trace.log 证明只有 1 个实例、0 次重入、1 个顶层
        # 窗口 → 是透明 owned window 的上一帧没被 DWM 清掉，不是控件重复。
        # 显示后（布局已定）主动把整窗与所有子控件重绘一次即可，无需改绘制属性。
        QTimer.singleShot(40, self._clear_first_frame_ghost)

    def _clear_first_frame_ghost(self) -> None:
        """强制整窗重绘，清掉首次显示残留的旧帧（按钮区「两组」的成因）。

        为什么只 update() 不够：透明窗口在 DWM 里由独立合成层承载，
        Qt 认为"没有变化"时不会重新提交 surface；必须 repaint() 走同步
        绘制，再把每个子控件标记为脏，合成层才会整块重交。
        失败**静默**——清理残影是体验优化，不能影响设置页使用。
        """
        try:
            import ctypes
            for widget in self.findChildren(QWidget):
                widget.update()
            self.update()
            self.repaint()
            # 仅 repaint() 不够：非客户区/阴影由 DWM 单独合成，Qt 重绘不会
            # 让它重交 surface。SWP_FRAMECHANGED 强制重算窗口 frame，DWM 随之
            # 整块重新合成 —— 与"手动拖动窗口"效果等价（拖动后残影必消失）。
            hwnd = int(self.winId())
            ctypes.windll.user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                0x0002 | 0x0001 | 0x0004 | 0x0020)  # NOMOVE|NOSIZE|NOZORDER|FRAMECHANGED
        except Exception:  # noqa: BLE001
            pass

    def _center_on_parent(self) -> None:
        """把对话框对齐到父窗口中心，并夹取进屏幕可用区域。"""
        try:
            avail = self.screen().availableGeometry()
        except Exception:  # noqa: BLE001 - 拿不到屏幕就用父窗口所在屏幕兜底
            try:
                avail = QApplication.primaryScreen().availableGeometry()
            except Exception:  # noqa: BLE001
                return
        parent = self.parentWidget()
        if parent is not None:
            anchor = parent.frameGeometry().center()
        else:
            anchor = avail.center()

        # 第一次粗定位，再按 frame 与客户区的偏移精确校正
        self.move(anchor.x(), anchor.y())
        try:
            QApplication.processEvents()
        except Exception:  # noqa: BLE001 - 无事件循环时忽略
            pass

        frame = self.frameGeometry()
        width = frame.width()
        height = frame.height()
        # 期望中心 = 父窗口中心，按可用区夹取（保证 frame 完整可见）
        target_x = min(max(anchor.x(), avail.left() + width // 2),
                       avail.right() - width // 2)
        target_y = min(max(anchor.y(), avail.top() + height // 2),
                       avail.bottom() - height // 2)
        # frame 左上角与客户区左上角的偏移（窗口边框宽度）
        offset_x = frame.x() - self.geometry().x()
        offset_y = frame.y() - self.geometry().y()
        self.move(target_x - width // 2 - offset_x,
                  target_y - height // 2 - offset_y)
        try:
            QApplication.processEvents()
        except Exception:  # noqa: BLE001
            pass
        # 二次校正：move 之后 frame 可能又被 WM 微调，再按实际 frame 对齐一次
        frame2 = self.frameGeometry()
        dx = frame2.center().x() - target_x
        dy = frame2.center().y() - target_y
        if dx or dy:
            self.move(self.x() - dx, self.y() - dy)

    # ── 界面构建 ──────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_general_tab(), "通用")
        self.tabs.addTab(self._build_system_tab(), "系统")
        self.tabs.addTab(self._build_update_tab(), "更新")
        self.tabs.addTab(self._build_about_tab(), "关于")
        root.addWidget(self.tabs, 1)

        buttons = QDialogButtonBox(
            _BB.Ok | _BB.Cancel | _BB.Apply, Qt.Orientation.Horizontal, self)
        apply_btn = buttons.button(_BB.Apply)
        self._apply_button = apply_btn
        if apply_btn is not None:
            apply_btn.setText("应用")
            apply_btn.clicked.connect(self.apply_changes)
            # 初始禁用：未改动任何设置前「应用」不可用；任一控件变化后由
            # _on_setting_changed 启用，应用成功后由 apply_changes 重新置灰。
            apply_btn.setEnabled(False)
        ok_btn = buttons.button(_BB.Ok)
        if ok_btn is not None:
            ok_btn.setText("确定")
        cancel_btn = buttons.button(_BB.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        buttons.accepted.connect(self._on_accepted)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _build_general_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        self.auto_fit_check = QCheckBox("窗口变化时自动调整页面大小", page)
        self.save_recent_check = QCheckBox("保存历史文件记录", page)
        self.image_folder_check = QCheckBox(
            "打开图片时显示同文件夹下的所有图片", page)
        layout.addWidget(self.auto_fit_check)
        layout.addWidget(self.save_recent_check)
        layout.addWidget(self.image_folder_check)

        # ── 语言包管理（规格 §6）──────────────────────────────
        # 原「界面语言」下拉改为**语言包列表**：数据源是扫描两个目录得到的
        # `.lag`（+ 永远存在的内置简体中文）。点行即选中该语言，点「卸载」删
        # 用户包；「应用/确定」时才把所选语言写进 config（切换仍需重启）。
        lang_title = QLabel("语言包", page)
        lang_title.setObjectName("sectionTitle")
        lang_title.setStyleSheet(
            "color: #4a4a4f; font-weight: 600; padding: 2px 0 4px 0;")
        layout.addWidget(lang_title)

        self._pending_language = str(self.config.get_ui_language() or _LANG_FALLBACK)
        self._lang_rows: Dict[str, Dict[str, object]] = {}
        self._lang_filling = False
        self.lang_table = QTableWidget(0, 4, page)
        self.lang_table.setHorizontalHeaderLabels(["名称", "代码", "类型", "操作"])
        self.lang_table.verticalHeader().setVisible(False)
        self.lang_table.setSelectionBehavior(_SEL_ROWS)
        self.lang_table.setSelectionMode(_SEL_SINGLE)
        self.lang_table.setEditTriggers(_NO_EDIT)
        self.lang_table.setShowGrid(False)
        self.lang_table.setAlternatingRowColors(False)
        header = self.lang_table.horizontalHeader()
        header.setSectionResizeMode(0, _HV_STRETCH)
        for _col in (1, 2, 3):
            header.setSectionResizeMode(_col, _HV_CONTENTS)
        self.lang_table.setMinimumHeight(132)
        self.lang_table.setMaximumHeight(160)
        self.lang_table.currentCellChanged.connect(
            self._on_lang_current_cell_changed)
        layout.addWidget(self.lang_table)

        lang_row = QHBoxLayout()
        lang_row.setContentsMargins(0, 2, 0, 0)
        lang_row.setSpacing(8)
        self.import_lang_button = QPushButton("导入语言包…", page)
        self.import_lang_button.clicked.connect(self._import_language_pack)
        lang_row.addWidget(self.import_lang_button)
        self.current_lang_label = QLabel("当前语言：简体中文", page)
        lang_row.addWidget(self.current_lang_label, 1)
        layout.addLayout(lang_row)

        self._refresh_language_packs()

        lang_note = QLabel("切换界面语言后需重启程序生效。", page)
        lang_note.setWordWrap(True)
        lang_note.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        layout.addWidget(lang_note)

        clear_button = QPushButton("删除已记录的历史文件列表", page)
        clear_button.setFixedWidth(220)
        clear_button.clicked.connect(self._clear_recent_files)
        layout.addWidget(clear_button)

        note = QLabel(
            "关闭「保存历史文件记录」后，开始页不再显示最近打开的文件；\n"
            "「打开图片时显示同文件夹下的所有图片」关闭后，图片只作为单独一页显示。",
            page)
        note.setWordWrap(True)
        note.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        layout.addWidget(note)
        # 不加 stretch：页面高度由内容决定（加了会撑高对话框，底部留一大块
        # 空白——Acrylic 生效时那块会整片透出桌面，很突兀）
        return page

    # ── 语言包管理 ────────────────────────────────────────────

    def _lang_names(self) -> Dict[str, str]:
        """code → 显示名（供「当前语言：X」文案）。"""
        return {code: name for code, name, _builtin in self._lang_list()}

    @staticmethod
    def _lang_list():
        try:
            from utils.i18n import installed_languages
            return installed_languages()
        except Exception:  # noqa: BLE001 - 扫描失败至少给内置简中
            return [(_LANG_FALLBACK, "简体中文", True)]

    def _refresh_language_packs(self, select_code: str = "") -> None:
        """重建语言包表格（内置包无「卸载」按钮，用户包可卸载）。

        Args:
            select_code: 需要高亮的语言代码；空串时沿用当前待应用语言。
        """
        langs = self._lang_list()
        codes = [code for code, _n, _b in langs]
        target = select_code or self._pending_language
        if target not in codes:
            target = _LANG_FALLBACK if _LANG_FALLBACK in codes else (codes[0] if codes else "")

        self._lang_filling = True
        try:
            self._lang_rows = {}
            self.lang_table.setRowCount(len(langs))
            for row, (code, name, builtin) in enumerate(langs):
                name_item = QTableWidgetItem(name)
                name_item.setData(_USER_ROLE, code)
                code_item = QTableWidgetItem(code)
                type_item = QTableWidgetItem("内置" if builtin else "用户")
                for item in (name_item, code_item, type_item):
                    item.setFlags(item.flags() & ~_READONLY_FLAG)
                self.lang_table.setItem(row, 0, name_item)
                self.lang_table.setItem(row, 1, code_item)
                self.lang_table.setItem(row, 2, type_item)
                self.lang_table.setCellWidget(
                    row, 3, self._make_lang_action_cell(code, name, builtin))
                self._lang_rows[code] = {
                    "name": name, "builtin": builtin, "row": row}

            row_to_select = codes.index(target) if target in codes else 0
            if self.lang_table.rowCount():
                self.lang_table.setCurrentCell(row_to_select, 0)
                self.lang_table.selectRow(row_to_select)
        finally:
            self._lang_filling = False
        self._pending_language = target or _LANG_FALLBACK
        self._update_current_language_label()

    def _make_lang_action_cell(self, code: str, name: str,
                               builtin: bool) -> QWidget:
        """「操作」列：内置 → 不可卸载；用户 → 卸载按钮。"""
        cell = QWidget(self.lang_table)
        cell_layout = QHBoxLayout(cell)
        cell_layout.setContentsMargins(2, 0, 2, 0)
        button = QPushButton("不可卸载" if builtin else "卸载", cell)
        button.setEnabled(not builtin)  # 内置包永不可卸载（规格 L05）
        if not builtin:
            button.clicked.connect(
                lambda *_a, c=code, n=name: self._uninstall_language(c, n))
        cell_layout.addWidget(button)
        return cell

    def _update_current_language_label(self) -> None:
        names = self._lang_names()
        code = self._pending_language or _LANG_FALLBACK
        self.current_lang_label.setText(
            "当前语言：%s" % names.get(code, code))

    def _on_lang_current_cell_changed(self, row: int, column: int,
                                      _prev_row: int, _prev_col: int) -> None:
        """点行即设为待应用语言；点「操作」列（卸载按钮）不改变选择。"""
        if self._lang_filling or row < 0 or column not in (0, 1, 2):
            return
        item = self.lang_table.item(row, 1)
        if item is None:
            return
        code = item.text()
        if code == self._pending_language:
            return
        self._pending_language = code
        self._update_current_language_label()
        self._on_setting_changed()

    def _import_language_pack(self) -> None:
        """「导入语言包…」→ 选择 `.lag` → 打开安装器 → 成功后刷新列表。"""
        try:
            from gui.lang_pack_install import LangPackInstallerDialog
        except Exception as exc:  # noqa: BLE001 - 组件缺失时明确报错
            QMessageBox.warning(self, "无法导入", "语言包安装器不可用：%r" % (exc,))
            return
        path, _selected = QFileDialog.getOpenFileName(
            self, "导入语言包", "",
            "Lake View 语言包 (*.lag);;所有文件 (*)")
        if not path:
            return
        dialog = LangPackInstallerDialog(self, path)
        try:
            dialog.exec()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法导入", "打开安装器失败：%r" % (exc,))
            return
        info = getattr(dialog, "_info", None)
        # 安装器只有安装成功才会 accept()：取消/失败一律不刷新选中项
        if info is not None and dialog.result() == _DLG_ACCEPTED:
            new_code = info.code
            try:
                from utils.i18n import reload_tables
                reload_tables()
            except Exception:  # noqa: BLE001
                pass
            self._refresh_language_packs(select_code=new_code)
            return
        self._refresh_language_packs()

    def _uninstall_language(self, code: str, name: str) -> None:
        """卸载用户语言包（内置包无此入口；卸载当前语言则回退简体中文）。"""
        try:
            from utils.lang_pack import normalize_code
            code = normalize_code(code) or str(code)
        except Exception:  # noqa: BLE001 - 归一化失败按原值继续
            pass
        info = self._lang_rows.get(code) or {}
        if info.get("builtin"):
            return
        answer = QMessageBox.question(
            self, "卸载语言包",
            "确定卸载「%s」（%s）吗？\n卸载后界面将回到内置简体中文译法。"
            % (name, code),
            _MB.Yes | _MB.No, _MB.No)
        if answer != _MB.Yes:
            return
        try:
            from utils import lang_pack
            removed = lang_pack.uninstall_pack(code)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "卸载失败", "删除语言包失败：%r" % (exc,))
            return
        if not removed:
            QMessageBox.warning(
                self, "卸载失败",
                "未找到用户目录下的语言包文件（%s）。" % code)
        try:
            from utils.i18n import reload_tables
            reload_tables()
        except Exception:  # noqa: BLE001
            pass
        if str(self.config.get_ui_language()) == code:
            # 当前语言被卸载：立即落盘回 zh_CN，避免下次启动查不到表
            try:
                self.config.set_ui_language(_LANG_FALLBACK)
            except Exception as exc:  # noqa: BLE001
                _log("回退界面语言失败: %r" % (exc,))
            self._pending_language = _LANG_FALLBACK
            self._refresh_language_packs(select_code=_LANG_FALLBACK)
        else:
            # ⚠️ 卸载的**不是**当前语言时也必须刷新——此前只在上面的分支里刷新，
            #    导致卸载 en-US 后列表里那行还在（用户 2026-12-13 反馈）。
            self._refresh_language_packs()

        # 卸载完成后**自动重启**重载语言包（用户 2026-12-13 要求，不再让用户
        # 自己关掉再打开）。重启走项目既有通道：先释放单实例锁再 spawn，
        # 且带 --relaunch-wait 等旧进程退出；关掉本设置窗后立即退出当前进程。
        try:
            answer = QMessageBox.question(
                self, "语言包已卸载",
                "「%s」（%s）已卸载。\n重启程序后生效，现在重启吗？"
                % (name, code),
                _MB.Yes | _MB.No, _MB.Yes)
            if answer == _MB.Yes:
                from utils.relaunch import spawn_restart
                try:
                    from utils.single_instance import release_active_lock
                except Exception:  # noqa: BLE001
                    release_active_lock = None
                self.reject()
                if spawn_restart(release_lock=release_active_lock):
                    import sys as _sys
                    _sys.exit(0)
        except Exception as exc:  # noqa: BLE001 - 重启失败不影响卸载结果
            _log("卸载后重启失败: %r" % (exc,))
            QMessageBox.information(
                self, "已切回简体中文",
                "已卸载当前界面语言，程序已切回简体中文，请重启程序生效。")
            return
        self._refresh_language_packs()

    def _build_system_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # 整个系统页放进**一个**滚动区：图形组 + 视觉效果组 + 文件关联列表 +
        # 按钮 + 提示文字。
        # ⚠️ 文件关联列表**不再单独套滚动区**：嵌套滚动区的高度约束会让
        #    布局算错位置（真机实测：列表溢出区外、标题与提示文字重叠）。
        #    只有一个滚动区时，内容长就整页滚，绝不重叠。
        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{border: none;}")
        # 滚动区与容器的底色必须用 **Base 角色**（页面实际底色，浅色主题 #ffffff），
        # **不能用 Window 角色**（#efefef）——后者会画出一块与页面不一致的灰块
        # （用户报的"分组框灰色背景框"）。
        # 仍用 palette 方案而非样式表 background-color：样式表会**向下继承**给
        # 滚动区内的每个 QCheckBox，把勾选框指示器染成浅灰、几乎不可见；
        # palette 不继承，深浅主题也能自动跟随。
        scroll.viewport().setAutoFillBackground(True)
        scroll.viewport().setBackgroundRole(_PAL_BASE)
        container = QWidget(scroll)
        container.setAutoFillBackground(True)
        container.setBackgroundRole(_PAL_BASE)
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(12, 12, 12, 12)
        container_layout.setSpacing(10)
        # 容器高度必须**至少**容纳全部子控件，否则子控件会画到滚动区外。
        container_layout.setSizeConstraint(
            QVBoxLayout.SizeConstraint.SetMinimumSize)

        for section in (self._build_gpu_group(container),
                        self._build_visual_group(container)):
            title_label, body = section
            container_layout.addWidget(title_label)
            container_layout.addWidget(body)

        # ── 文件类型管理：**不再提供复选框列表**（2026-12-12 用户要求）──
        # 理由：安装器已完全不碰扩展名关联（删掉了 4 个「使用 Lake View 打开」
        # 勾选项与全部 .ext 写入），统一由「Windows 设置 > 默认应用」管理——
        # 那里能给 PDF / Markdown / 文本 / 网页 / 图片（26 种）分配本程序，
        # 而且 Windows 会正确处理 UserChoice 的哈希校验，比程序自己写更可靠。
        # 设置页保留唯一入口：下面的跳转按钮。
        # 原来那 33 个复选框（19 项扩展名 × 分组）已全部移除。
        note = QLabel(
            "文件类型的默认打开方式请在 Windows 设置里管理。"
            "安装程序不会改动任何文件关联；本程序是否出现在列表里，"
            "取决于安装时登记的「可处理文件类型」能力（26 种：PDF / Markdown / "
            "文本 / 网页 / 各类图片）。", container)
        note.setWordWrap(True)
        note.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        container_layout.addWidget(note)

        settings_button = QPushButton(
            "在 Windows 设置中管理本程序的文件类型与链接开关", container)
        settings_button.clicked.connect(self._open_windows_default_apps)
        container_layout.addWidget(settings_button)

        hint = QLabel(
            "点击打开系统设置后，选择某个扩展名 → 选择默认应用 → 选中 Lake View。"
            "Windows 可能要求你逐个扩展名指定，这是系统的设计（防止程序静默抢占）。",
            container)
        hint.setWordWrap(True)
        hint.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        container_layout.addWidget(hint)

        scroll.setWidget(container)
        layout.addWidget(scroll)
        return page

    def _build_gpu_group(self, page: QWidget) -> QWidget:
        """构建「图形」分组：GPU 加速复选框 + 能力状态说明。

        说明文案由异步探测结果驱动（检测中 / 不支持 DX11 / 支持 DX11 但无云母 /
        全部可用），探测期间显示「正在检测显卡能力…」，绝不阻塞界面。

        「启用 GPU 加速」与「视觉效果」分组里的模糊透明开关**相互独立**：
        前者只管 OpenGL 视口渲染，后者只管窗口背景材质。
        """
        title_label, group = self._make_section("图形", page)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self._section_title = title_label

        # 2026-12-12 用户要求：**移除「启用 GPU 加速」开关**。
        # 原因：PySide6 下 QOpenGLWidget 视口的屏幕合成不可靠（isValid() 为 True、
        # grab() 也有内容，但画面纯黑），已在 gui/image_renderer 里禁用 GL 视口，
        # 统一走 CPU 渲染（看图完全够用）。开关留着只会让用户勾了却没效果。
        # 这里不再创建复选框与探测文案，仅保留分组标题下的说明文字。
        note = QLabel(
            "图片渲染固定使用 CPU 路径（缩放由 Qt 平滑完成）。"
            "此前基于 OpenGL 视口的 GPU 加速在部分环境下无法正确合成，已移除。",
            group)
        note.setWordWrap(True)
        note.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        layout.addWidget(note)
        return title_label, group

    def _build_visual_group(self, page: QWidget) -> QWidget:
        """构建「视觉效果」分组：全局 / 放映 / 查看视图 三处模糊透明开关。

        三个开关彼此独立，但**「全局模糊透明」是总开关**——它关闭时，另两项
        失去意义（灰显）。放映模式另有一条硬约束：**放映背景恒定无任何透明
        模糊效果**（由放映子进程的材质守卫负责），故「放映背景模糊透明」
        只在用户显式开启时才生效。
        """
        title_label, group = self._make_section("视觉效果", page)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.blur_check = QCheckBox("全局模糊透明", group)
        self.blur_check.setChecked(bool(self.config.is_blur_transparent()))
        # 该开关与 GPU 探测结果无关（材质只需 Win11 + dwmapi），故**始终可用**
        self.blur_check.setEnabled(True)
        self.blur_check.setToolTip(
            "为窗口挂载 DWM 背景材质（Acrylic）。\n"
            "与「启用 GPU 加速」相互独立：关闭 GPU 加速不影响本项。")
        layout.addWidget(self.blur_check)

        self.fullscreen_blur_check = QCheckBox(
            "在全屏模式下禁用模糊透明效果", group)
        self.fullscreen_blur_check.setChecked(
            bool(self.config.is_disable_blur_in_fullscreen()))
        self.fullscreen_blur_check.setEnabled(True)
        self.fullscreen_blur_check.setToolTip(
            "窗口最大化时关掉背景材质（最大化后客户区被拉满，材质反而显得脏）。\n"
            "注意：这里的「全屏」指 **F11 全屏 / 菜单「查看 → 全屏」**，"
            "不是放映模式。")
        layout.addWidget(self.fullscreen_blur_check)

        self.slideshow_blur_check = QCheckBox(
            "放映背景模糊透明", group)
        self.slideshow_blur_check.setChecked(
            bool(self.config.is_slideshow_blur_transparent()))
        self.slideshow_blur_check.setEnabled(True)
        self.slideshow_blur_check.setToolTip(
            "放映（PPT 式全屏）时也给窗口背景挂材质。\n"
            "默认关闭：放映背景默认是纯色、无任何效果。")
        layout.addWidget(self.slideshow_blur_check)

        self.view_blur_check = QCheckBox(
            "查看视图背景模糊透明", group)
        self.view_blur_check.setChecked(
            bool(self.config.is_view_blur_transparent()))
        self.view_blur_check.setEnabled(True)
        self.view_blur_check.setToolTip(
            "文档视图区的空白处透出窗口材质。\n"
            "页面本身自带背景，不受影响。")
        layout.addWidget(self.view_blur_check)

        # 「全局模糊透明」关闭时，另两项灰显（联动）
        self.blur_check.toggled.connect(self._sync_visual_group_state)
        self._sync_visual_group_state(self.blur_check.isChecked())
        return title_label, group

    def _sync_visual_group_state(self, blur_on: bool) -> None:
        """全局模糊透明关闭时，灰显其余三项。"""
        for widget in (self.fullscreen_blur_check, self.slideshow_blur_check,
                        self.view_blur_check):
            try:
                widget.setEnabled(bool(blur_on))
            except RuntimeError:
                pass

    def _start_gpu_caps_probe(self) -> None:
        """异步探测显卡能力；任何异常都降级为「不可用」，不影响对话框。"""
        try:
            from utils.gpu_caps import detect_async
        except Exception as exc:  # noqa: BLE001
            _log("导入 GPU 能力探测失败: %r" % (exc,))
            self._on_gpu_caps_ready(None)
            return
        try:
            # 回调在工作线程执行：只做 emit（Qt 会自动排队到主线程槽）
            self._gpu_caps_thread = detect_async(
                lambda caps: self._emit_gpu_caps(caps))
        except Exception as exc:  # noqa: BLE001
            _log("启动 GPU 能力探测失败: %r" % (exc,))
            self._on_gpu_caps_ready(None)

    def _emit_gpu_caps(self, caps) -> None:
        """工作线程回调：把结果用信号送回主线程（对象已删除时静默丢弃）。"""
        try:
            self.gpu_caps_ready.emit(caps)
        except Exception:
            # 对话框已销毁（RuntimeError: wrapped C/C++ object deleted）
            pass

    def _is_alive(self) -> bool:
        """对话框的 C++ 对象是否仍然存在（销毁后禁止再碰控件）。

        ⚠️ 这处曾是**独立于 utils.qt_safe 的 sip 直连**，迁移到 PySide6 时
        必须单独改：PySide6 的对应物是 ``shiboken6.isValid``，且语义相反
        （返回「有效」而非「已删除」）。统一交给 utils.qt_binding 处理。
        """
        try:
            from utils.qt_binding import is_deleted
            return not is_deleted(self)
        except Exception:
            pass
        try:
            from PyQt5 import sip  # type: ignore[no-redef]
            return not sip.isdeleted(self)
        except Exception:
            return True

    def _on_gpu_caps_ready(self, caps) -> None:
        """主线程槽：按能力结果更新复选框可用性与说明文案。"""
        if not self._is_alive():
            return
        self._gpu_probe_done = True
        self._gpu_caps = caps
        try:
            self._apply_gpu_caps_to_ui(caps)
        except RuntimeError:
            # 控件已被销毁（对话框正在关闭）：忽略
            pass

    def _set_gpu_check_checked(self, checked: bool) -> None:
        """程序化改写 GPU 复选框勾选态（屏蔽 toggled，避免误标 dirty）。"""
        try:
            self.gpu_check.blockSignals(True)
            try:
                self.gpu_check.setChecked(bool(checked))
            finally:
                self.gpu_check.blockSignals(False)
        except RuntimeError:
            pass

    def _apply_gpu_caps_to_ui(self, caps) -> None:
        """把能力快照映射为「复选框可用性 + 一行说明」（四态文案）。"""
        # ⚠️ PySide6 下 GPU 加速（OpenGL 视口）**暂不可用**：真机实测视口合成
        #    不可靠（isValid()=True 但屏幕纯黑），已在 image_renderer 里禁用。
        #    这里必须**如实灰显**，不能让用户勾了却无效（那比没有开关更糟）。
        try:
            from utils.qt_binding import IS_PYSIDE6
            if IS_PYSIDE6:
                self.gpu_check.setEnabled(False)
                self._set_gpu_check_checked(False)
                self.gpu_status_label.setText(
                    "当前版本使用 CPU 渲染：PySide6 迁移后 OpenGL 视口的"
                    "屏幕合成尚不可靠，GPU 加速暂不可用（不影响查看与缩放）")
                self.gpu_status_label.setToolTip(
                    "图片查看已由 CPU 平滑缩放完成；GPU 视口待合成问题解决后再开放。")
                return
        except Exception:  # noqa: BLE001 - 判定失败则走原有能力映射
            pass
        if caps is None:
            # 探测失败 / 模块不可用：明确告知降级，禁止勾选（保持 CPU 渲染）
            self.gpu_check.setEnabled(False)
            self._set_gpu_check_checked(False)
            self.gpu_status_label.setText(
                "无法检测当前显卡能力，GPU 加速不可用（继续使用 CPU 渲染）")
            self.gpu_status_label.setToolTip("")
            return
        d3d_ok = bool(getattr(caps, "d3d11_ok", False))
        mica_ok = bool(getattr(caps, "mica_ok", False))
        level = getattr(caps, "d3d11_text", None) or "未知"
        build = getattr(caps, "win_build_text", None) or "未知"
        reason = getattr(caps, "reason", "") or ""
        if not d3d_ok:
            # 不支持 DX11：置灰 + 保持未勾选，并给出具体 feature level
            self.gpu_check.setEnabled(False)
            self._set_gpu_check_checked(False)
            self.gpu_status_label.setText(
                "当前显卡不支持 DirectX 11（检测到 feature level %s），"
                "无法启用 GPU 加速" % level)
        elif not mica_ok:
            self.gpu_check.setEnabled(True)
            self.gpu_status_label.setText(
                "已支持 DirectX %s；云母效果需要 DirectX 12 与 Windows 11，"
                "当前不可用，仅启用 GPU 渲染" % level)
        else:
            self.gpu_check.setEnabled(True)
            self.gpu_status_label.setText(
                "DirectX %s / DirectX 12 / Windows 11 build %s："
                "GPU 加速与云母效果均可用" % (level, build))
        # 探测详情（含失败原因）放进 tooltip，不污染规定文案
        try:
            self.gpu_status_label.setToolTip(reason)
        except RuntimeError:
            pass

    def _apply_gpu_setting(self) -> None:
        """GPU 加速开关已移除（2026-12-12）——固定关闭，并把主窗口切回 CPU 渲染。

        移除理由：PySide6 下 QOpenGLWidget 视口无法可靠合成（isValid() 为 True、
        grab() 也有内容，但屏幕上是纯黑），已在 gui/image_renderer 禁用 GL 视口。
        开关留着只会让用户勾了却没效果，故整项去掉。

        这里仍显式写一次 False：老配置文件里可能残留 gpu_acceleration=True，
        不主动切回会让主窗口继续尝试挂 GL 视口。
        """
        try:
            self.config.set_gpu_acceleration(False)
        except Exception as exc:  # noqa: BLE001 - 写盘失败只记录
            _log("保存 GPU 加速设置失败: %r" % (exc,))
        apply_fn = getattr(self.viewer, "apply_gpu_acceleration", None)
        if callable(apply_fn):
            try:
                apply_fn(False)
            except Exception as exc:  # noqa: BLE001
                _log("切回 CPU 渲染失败: %r" % (exc,))



    def _apply_blur_settings(self) -> None:
        """把「视觉效果」分组的开关写入配置并让主窗口立即生效（不重启）。

        四个开关：
          * 「全局模糊透明」→ 开关式：开 = 挂材质，关 = 撤材质（总开关）；
          * 「在全屏模式下禁用模糊透明效果」→ 状态式：影响 F11 全屏时的材质；
          * 「放映背景模糊透明」→ 放映子进程的背景材质；
          * 「查看视图背景模糊透明」→ 文档视图区空白处透出材质。
        """
        try:
            blur = bool(self.blur_check.isChecked())
            fullscreen = bool(self.fullscreen_blur_check.isChecked())
            slideshow = bool(self.slideshow_blur_check.isChecked())
            view_blur = bool(self.view_blur_check.isChecked())
        except RuntimeError:
            return
        for setter, value, label in (
                (self.config.set_blur_transparent, blur, "全局模糊透明"),
                (self.config.set_disable_blur_in_fullscreen, fullscreen,
                 "全屏禁用模糊透明"),
                (self.config.set_slideshow_blur_transparent, slideshow,
                 "放映背景模糊透明"),
                (self.config.set_view_blur_transparent, view_blur,
                 "查看视图背景模糊透明")):
            try:
                setter(value)
            except Exception as exc:  # noqa: BLE001 - 写盘失败只记录
                _log("保存%s设置失败: %r" % (label, exc))
        apply_fn = getattr(self.viewer, "apply_blur_transparent", None)
        if not callable(apply_fn):
            return
        try:
            apply_fn(blur)
        except Exception as exc:  # noqa: BLE001
            _log("应用模糊透明设置失败: %r" % (exc,))

    def _open_windows_default_apps(self) -> None:
        """打开 Windows 设置中本程序的默认应用页（文件类型 + 链接类型开关）。

        使用显式 AUMID 深链，避免用户自己在设置里翻找；系统页面的开关由用户
        自行控制，本程序不写 UserChoice（该键带哈希校验，强写会被 Windows 重置）。
        """
        # ⚠️ 必须用 registeredAppMachine（对应
        #    HKLM\SOFTWARE\RegisteredApplications 里的 ValueName），
        #    而不是 registeredAppUserModelId：
        #    后者走 UWP 的 AUMID 定位机制，本程序只注册了 ActivatableClasses，
        #    系统设置页**根本列不出它** → 用户点了按钮看到的是空白页
        #    （真机反馈「默认应用里没有」）。
        #    安装器现在会写 RegisteredApplications + Capabilities\FileAssociations，
        #    用 registeredAppMachine 才能直达本程序的默认应用页。
        url = "ms-settings:defaultapps?registeredAppMachine=Lake View"
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception as exc:
            _log("打开默认应用设置失败: %r" % exc)
            QMessageBox.information(
                self, "打开系统设置失败",
                "无法自动打开设置页面，请手动进入：\n"
                "设置 > 应用 > 默认应用 > Lake View")

    # ── 更新页 ───────────────────────────────────────────────────

    def _build_update_tab(self) -> QWidget:
        """更新页：通道 / 代理服务器 / 代理认证 / 立即检查。"""
        from utils.version import VERSION
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        container = QWidget(scroll)
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(18, 18, 18, 18)
        container_layout.setSpacing(10)
        container_layout.setSizeConstraint(
            QVBoxLayout.SizeConstraint.SetMinimumSize)

        # ① 版本
        title, group = self._make_section("当前版本", container)
        ver = QLabel("Lake View %s" % VERSION, group)
        ver.setStyleSheet("QLabel{font-size:15px;font-weight:600;}")
        QVBoxLayout(group).addWidget(ver)
        container_layout.addWidget(title)
        container_layout.addWidget(group)

        # ② 更新通道
        title, group = self._make_section("更新通道", container)
        g_layout = QVBoxLayout(group)
        g_layout.setContentsMargins(0, 0, 0, 0)
        g_layout.setSpacing(4)
        self.update_channel_combo = QComboBox(group)
        self.update_channel_combo.addItem("正式版（Release）", "release")
        self.update_channel_combo.addItem("测试版（Beta）", "beta")
        idx = 1 if self.config.is_update_channel() == "beta" else 0
        self.update_channel_combo.setCurrentIndex(idx)

        # 启动后自动检查更新（默认开；关掉后只能手动「立即检查更新」）
        self.auto_check_check = QCheckBox("启动时自动检查更新", group)
        self.auto_check_check.setToolTip(
            "启动后 8 秒在后台检查一次，之后每 24 小时最多一次；"
            "发现新版本只在状态栏提示，不会自动下载安装包。")
        self.auto_check_check.setChecked(self.config.is_auto_check_update())
        self.auto_check_check.toggled.connect(self._on_setting_changed)
        group.layout().addWidget(self.auto_check_check)
        g_layout.addWidget(self.update_channel_combo)
        ch_hint = QLabel(
            "正式版稳定；测试版含新功能，可能有问题。",
            group)
        ch_hint.setWordWrap(True)
        ch_hint.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        g_layout.addWidget(ch_hint)

        # 「当更新发布时立即获取」（规格 §7.3）：跳过灰度，**不改频道**
        self.early_access_check = QCheckBox(EARLY_ACCESS_LABEL, group)
        try:
            self.early_access_check.setChecked(self.config.get_early_access())
        except Exception:  # noqa: BLE001 - 老配置无此键时默认不勾
            self.early_access_check.setChecked(False)
        self.early_access_check.toggled.connect(self._on_setting_changed)
        g_layout.addWidget(self.early_access_check)
        early_hint = QLabel(EARLY_ACCESS_HINT, group)
        early_hint.setWordWrap(True)
        early_hint.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        g_layout.addWidget(early_hint)

        # 从 release 切到 beta：必须确认（规格 §7.4）；切回 release 不确认
        self._last_channel = self.update_channel_combo.currentData() or "release"
        try:
            self.update_channel_combo.currentIndexChanged.connect(
                self._on_update_channel_changed)
        except Exception:  # noqa: BLE001
            pass
        container_layout.addWidget(title)
        container_layout.addWidget(group)

        # ③ 代理服务器（**勾选后才显示**输入框：用户 2026-12-13 要求）
        title, group = self._make_section("代理服务器", container)
        p_layout = QVBoxLayout(group)
        p_layout.setContentsMargins(0, 0, 0, 0)
        p_layout.setSpacing(6)

        self.proxy_enable_check = QCheckBox(
            "使用代理服务器（HTTP / SOCKS4 / SOCKS5）", group)
        self.proxy_enable_check.setChecked(
            bool(str(self.config.get_update_proxy() or "").strip()))
        p_layout.addWidget(self.proxy_enable_check)

        # 输入区整体显隐：未勾选时**不占位、不显示**，避免一堆空白框
        self.proxy_box = QWidget(group)
        box_layout = QVBoxLayout(self.proxy_box)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_layout.setSpacing(6)

        type_row = QHBoxLayout()
        type_row.setSpacing(6)
        type_row.addWidget(QLabel("类型：", self.proxy_box))
        self.proxy_type_combo = QComboBox(self.proxy_box)
        self.proxy_type_combo.addItem("HTTP / HTTPS", "http")
        self.proxy_type_combo.addItem("SOCKS5", "socks5")
        self.proxy_type_combo.addItem("SOCKS4", "socks4")
        idx = self.proxy_type_combo.findData(self.config.get_update_proxy_type())
        self.proxy_type_combo.setCurrentIndex(idx if idx >= 0 else 0)
        type_row.addWidget(self.proxy_type_combo, 1)
        box_layout.addLayout(type_row)

        self.update_proxy_edit = QLineEdit(self.proxy_box)
        self.update_proxy_edit.setPlaceholderText("127.0.0.1:7890")
        self.update_proxy_edit.setText(self.config.get_update_proxy())
        box_layout.addWidget(self.update_proxy_edit)

        auth_row = QHBoxLayout()
        auth_row.setSpacing(6)
        self.update_proxy_user_edit = QLineEdit(self.proxy_box)
        self.update_proxy_user_edit.setPlaceholderText("用户名（可选）")
        self.update_proxy_user_edit.setText(self.config.get_update_proxy_user())
        self.update_proxy_pass_edit = QLineEdit(self.proxy_box)
        self.update_proxy_pass_edit.setPlaceholderText("密码（可选）")
        self.update_proxy_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.update_proxy_pass_edit.setText(
            self.config.get_update_proxy_password())
        auth_row.addWidget(self.update_proxy_user_edit, 1)
        auth_row.addWidget(self.update_proxy_pass_edit, 1)
        box_layout.addLayout(auth_row)
        p_layout.addWidget(self.proxy_box)

        self.proxy_box.setVisible(self.proxy_enable_check.isChecked())
        self.proxy_enable_check.toggled.connect(self.proxy_box.setVisible)
        self.proxy_enable_check.toggled.connect(self._on_setting_changed)
        try:
            self.proxy_type_combo.currentIndexChanged.connect(self._on_setting_changed)
        except Exception:  # noqa: BLE001
            pass

        proxy_hint = QLabel(
            "支持 HTTP / HTTPS 与 SOCKS4 / SOCKS5。"
            "若代理地址里已写成 user:pass@host:port，上面的用户名密码留空即可，"
            "程序不会再叠加认证。", group)
        proxy_hint.setWordWrap(True)
        proxy_hint.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        p_layout.addWidget(proxy_hint)
        container_layout.addWidget(title)
        container_layout.addWidget(group)

        # ④ 检查更新 + 可用更新列表（规格 §7.1，Windows Update 式）
        title, group = self._make_section("检查更新", container)
        c_layout = QVBoxLayout(group)
        c_layout.setContentsMargins(0, 0, 0, 0)
        c_layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.update_check_btn = QPushButton("立即检查更新", group)
        self.update_check_btn.clicked.connect(self._on_check_update_clicked)
        top_row.addWidget(self.update_check_btn)
        # 本版更新日志（读取安装目录 _internal/CHANGELOG.md，不联网）
        self.this_version_log_btn = QPushButton("查看本版更新日志", group)
        self.this_version_log_btn.clicked.connect(self._show_this_version_log)
        top_row.addWidget(self.this_version_log_btn)
        top_row.addStretch(1)
        c_layout.addLayout(top_row)

        # 按流量计费的网络（规格 §7.8）：默认不下载，用户勾选才允许
        self.metered_check = QCheckBox(METERED_LABEL, group)
        try:
            self.metered_check.setChecked(self.config.get_update_on_metered())
        except Exception:  # noqa: BLE001 - 老配置无此键时默认不勾
            self.metered_check.setChecked(False)
        self.metered_check.toggled.connect(self._on_setting_changed)
        c_layout.addWidget(self.metered_check)
        metered_hint = QLabel(METERED_HINT, group)
        metered_hint.setWordWrap(True)
        metered_hint.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        c_layout.addWidget(metered_hint)

        # 上次检查时间（自动检查会更新它，用户能确认「多久没查了」）
        self.last_check_label = QLabel(self._last_check_text(), group)
        self.last_check_label.setStyleSheet(
            "QLabel{color:#666666;font-size:12px;}")
        c_layout.addWidget(self.last_check_label)

        self.update_status_label = QLabel("尚未检查", group)
        self.update_status_label.setWordWrap(True)
        self.update_status_label.setStyleSheet(
            "QLabel{color:#555555;font-size:12px;}")
        c_layout.addWidget(self.update_status_label)

        # ── 列表：勾选 · 级别 · 标题 · 类型 · 大小 · 状态 · 操作 ──
        self.update_table = QTableWidget(0, 7, group)
        self.update_table.setHorizontalHeaderLabels(
            ["", "级别", "标题", "类型", "大小", "状态", "操作"])
        self.update_table.verticalHeader().setVisible(False)
        self.update_table.setSelectionMode(_SEL_SINGLE)
        self.update_table.setEditTriggers(_NO_EDIT)
        self.update_table.setShowGrid(False)
        self.update_table.setMinimumHeight(160)
        self.update_table.setVisible(False)
        _uhdr = self.update_table.horizontalHeader()
        _uhdr.setSectionResizeMode(0, _HV_CONTENTS)
        _uhdr.setSectionResizeMode(1, _HV_CONTENTS)
        _uhdr.setSectionResizeMode(2, _HV_STRETCH)
        _uhdr.setSectionResizeMode(3, _HV_CONTENTS)
        _uhdr.setSectionResizeMode(4, _HV_CONTENTS)
        _uhdr.setSectionResizeMode(5, _HV_CONTENTS)
        _uhdr.setSectionResizeMode(6, _HV_CONTENTS)
        c_layout.addWidget(self.update_table)
        #: 列表当前展示的包（顺序与表格行一一对应）
        self._avail_packages: List[Dict] = []
        #: 用户拒绝过 EULA 的版本（列表状态显示「用户拒绝」）
        self._refused_versions: set = set()

        # 批量操作区（按钮行 + 说明）**整体显隐**：没有任何可安装项时必须收起来，
        # 否则检查失败/已是最新时页面下方仍挂着一排空按钮（2026-12-14 截图）。
        self.update_actions = QWidget(group)
        actions_layout = QVBoxLayout(self.update_actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(6)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.install_selected_btn = QPushButton("安装选中", group)
        self.install_selected_btn.clicked.connect(
            self._on_install_selected_clicked)
        self.install_selected_btn.setEnabled(False)
        btn_row.addWidget(self.install_selected_btn)
        self.select_all_btn = QPushButton("全选", group)
        self.select_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        btn_row.addWidget(self.select_all_btn)
        self.clear_all_btn = QPushButton("清空", group)
        self.clear_all_btn.clicked.connect(lambda: self._set_all_checked(False))
        btn_row.addWidget(self.clear_all_btn)
        btn_row.addStretch(1)
        actions_layout.addLayout(btn_row)

        upd_hint = QLabel(
            "重要更新默认勾选，可选与测试更新需自行勾选。"
            "安装会把更新包暂存到本机，程序退出时由独立更新器替换文件；"
            "同一时刻只保留**最新一个**待应用更新（后装的覆盖先装的）。",
            group)
        upd_hint.setWordWrap(True)
        upd_hint.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        actions_layout.addWidget(upd_hint)
        self.update_actions.setVisible(False)
        c_layout.addWidget(self.update_actions)
        container_layout.addWidget(title)
        container_layout.addWidget(group)

        # ⑤ 语言包更新（规格 §11）：与程序差异更新是**两条独立链路**
        title, group = self._make_section("语言包更新", container)
        lang_layout = QVBoxLayout(group)
        lang_layout.setContentsMargins(0, 0, 0, 0)
        lang_layout.setSpacing(6)
        lang_row = QHBoxLayout()
        lang_row.setSpacing(6)
        self.lang_update_btn = QPushButton("检查语言包更新", group)
        self.lang_update_btn.clicked.connect(self._on_check_lang_update_clicked)
        lang_row.addWidget(self.lang_update_btn)
        lang_row.addStretch(1)
        lang_layout.addLayout(lang_row)

        self.lang_update_status = QLabel("尚未检查", group)
        self.lang_update_status.setWordWrap(True)
        self.lang_update_status.setStyleSheet(
            "QLabel{color:#555555;font-size:12px;}")
        lang_layout.addWidget(self.lang_update_status)

        self.lang_update_table = QTableWidget(0, 4, group)
        self.lang_update_table.setHorizontalHeaderLabels(
            ["代码", "名称", "版本", "操作"])
        self.lang_update_table.verticalHeader().setVisible(False)
        self.lang_update_table.setSelectionMode(_SEL_SINGLE)
        self.lang_update_table.setEditTriggers(_NO_EDIT)
        self.lang_update_table.setShowGrid(False)
        self.lang_update_table.setMinimumHeight(0)
        self.lang_update_table.setMaximumHeight(110)
        self.lang_update_table.setVisible(False)
        _hdr = self.lang_update_table.horizontalHeader()
        _hdr.setSectionResizeMode(0, _HV_CONTENTS)
        _hdr.setSectionResizeMode(1, _HV_STRETCH)
        _hdr.setSectionResizeMode(2, _HV_CONTENTS)
        _hdr.setSectionResizeMode(3, _HV_CONTENTS)
        lang_layout.addWidget(self.lang_update_table)
        self._lang_updates: Dict[str, dict] = {}

        two_channel_hint = QLabel(
            "语言包有**两条**更新通道：<br>"
            "① 程序差异更新（上一组）会顺带更新随包分发的语言包——"
            "构建时 `langs/*.lag` 已纳入 install_manifest.json，"
            "所以新版程序自然带上新译法；<br>"
            "② 这里的是**独立通道**：语言包只有 KB 级，不必等程序版本就能"
            "单独修译法。下载后会校验 sha256 与大小，再走同一个扩展包安装器"
            "（同样要阅读并同意许可条款）。", group)
        two_channel_hint.setWordWrap(True)
        two_channel_hint.setTextFormat(Qt.TextFormat.RichText)
        two_channel_hint.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        lang_layout.addWidget(two_channel_hint)
        container_layout.addWidget(title)
        container_layout.addWidget(group)
        container_layout.addStretch(1)

        scroll.setWidget(container)
        layout.addWidget(scroll)
        return page

    def _on_check_update_clicked(self) -> None:
        """后台拉补丁索引（灰度与频道过滤在子线程里做，规格 §7.2）。"""
        from utils.version import VERSION
        channel = self.update_channel_combo.currentData() or "release"
        early = bool(self.early_access_check.isChecked())
        proxy = self.config.build_update_proxy_url()
        self.update_status_label.setText("正在检查…")
        self.update_check_btn.setEnabled(False)
        self._update_thread = _UpdateCheckThread(
            VERSION, channel, proxy, early, self)
        self._update_thread.done.connect(self._on_update_checked)
        self._update_thread.start()

    def _on_update_checked(self, result) -> None:
        """检查结果回到主线程：刷新状态行与更新列表（规格 §7.1）。"""
        self.update_check_btn.setEnabled(True)
        # 手动检查同样要写「上次检查」时间：原来只有自动检查写，用户点完
        # 「立即检查更新」仍看到「上次检查：8 小时前」（2026-12-13 用户反馈）。
        try:
            import time as _time
            self.config.set_last_update_check(_time.time())
            if hasattr(self, "last_check_label"):
                self.last_check_label.setText(self._last_check_text())
        except Exception:  # noqa: BLE001 - 时间记录失败不影响检查结果
            pass
        payload = result if isinstance(result, dict) else {}
        error = str(payload.get("error") or "")
        if error:
            self.update_status_label.setText("检查失败：%s" % error)
            self._avail_packages = []
            self.update_table.setRowCount(0)
            self.update_table.setVisible(False)
            # 批量操作区一并收起（没有列表时它没有意义）
            if hasattr(self, "update_actions"):
                self.update_actions.setVisible(False)
            self._update_install_button_state()
            return
        packages = list(payload.get("packages") or [])
        self._fill_update_table(packages, payload)

    # ── 更新列表（规格 §7.1）────────────────────────────────────

    @staticmethod
    def _fmt_size(value) -> str:
        """字节 → ``157 MB`` / ``1.2 GB``（显示用）。"""
        try:
            size = int(value or 0)
        except (TypeError, ValueError):
            size = 0
        if size <= 0:
            return "—"
        for unit, step in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
            if size >= step:
                return ("%.1f %s" % (size / float(step), unit)).replace(".0 ", " ")
        return "%d B" % size

    @staticmethod
    def _type_label(kind: str) -> str:
        """``quality`` → 质量更新（复用「发现新版本」对话框的同一张表）。"""
        try:
            from gui.update_available_dialog import UPDATE_TYPE_LABELS
            return UPDATE_TYPE_LABELS.get(str(kind or "").lower(),
                                          str(kind or "其他更新"))
        except Exception:  # noqa: BLE001 - 导入失败也不影响列表
            return str(kind or "其他更新")

    def _pending_version(self) -> str:
        """本地 ``pending_update`` 里的版本（没有就是空串）。"""
        try:
            from utils import lkp_package
            return str(lkp_package.read_ready().get("version") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _status_text(self, package: Dict) -> str:
        """状态列文案：用户拒绝优先，其余按 rollout.status_of 计算。"""
        from utils import rollout
        version = str((package or {}).get("version") or "")
        if version and version in self._refused_versions:
            return "用户拒绝"
        return rollout.status_of(package, self._current_version(),
                                 self._pending_version())

    @staticmethod
    def _current_version() -> str:
        try:
            from utils.version import VERSION
            return str(VERSION)
        except Exception:  # noqa: BLE001
            return ""

    def _fill_update_table(self, packages: List[Dict], meta: Optional[Dict] = None) -> None:
        """填充更新列表：勾选框 / 级别 / 标题 / 类型 / 大小 / 状态 / 操作。"""
        from utils import rollout
        meta = meta or {}
        self._avail_packages = list(packages or [])
        total = int(meta.get("total") or len(self._avail_packages))
        hidden = max(0, total - len(self._avail_packages))
        channel = str(meta.get("channel") or "release")
        visible_count = len(self._avail_packages)
        if visible_count:
            text = "当前 %s · 通道 %s · 可见更新 %d 个" % (
                self._current_version(), channel, visible_count)
        else:
            text = "当前 %s · 通道 %s · 暂无可用更新" % (
                self._current_version(), channel)
        if hidden:
            text += "（另有 %d 个因灰度或频道不可见）" % hidden
        if meta.get("early_access"):
            text += " · 已开启「立即获取」"
        self.update_status_label.setText(text)

        self.update_table.setRowCount(visible_count)
        for row, package in enumerate(self._avail_packages):
            check_item = QTableWidgetItem("")
            check_item.setFlags(check_item.flags() | _CHECKABLE)
            check_item.setFlags(check_item.flags() & ~_READONLY_FLAG)
            check_item.setCheckState(
                _CHECKED if rollout.default_checked(package) else _UNCHECKED)
            self.update_table.setItem(row, 0, check_item)

            level = rollout.level_of(package)
            level_item = QTableWidgetItem(rollout.level_label(level))
            level_item.setForeground(QColor(rollout.level_color(level)))
            level_item.setFlags(level_item.flags() & ~_READONLY_FLAG)
            self.update_table.setItem(row, 1, level_item)

            version = str(package.get("version") or "")
            title_text = ("Lake View %s" % version) if version else str(
                package.get("file") or "?")
            title_item = QTableWidgetItem(title_text)
            title_item.setToolTip(str(package.get("file") or ""))
            title_item.setFlags(title_item.flags() & ~_READONLY_FLAG)
            self.update_table.setItem(row, 2, title_item)

            type_item = QTableWidgetItem(self._type_label(package.get("type")))
            type_item.setFlags(type_item.flags() & ~_READONLY_FLAG)
            self.update_table.setItem(row, 3, type_item)

            size_item = QTableWidgetItem(self._fmt_size(package.get("size")))
            size_item.setFlags(size_item.flags() & ~_READONLY_FLAG)
            self.update_table.setItem(row, 4, size_item)

            status_item = QTableWidgetItem(self._status_text(package))
            status_item.setForeground(
                QColor(STATUS_COLORS.get(status_item.text(), "#666666")))
            status_item.setFlags(status_item.flags() & ~_READONLY_FLAG)
            self.update_table.setItem(row, 5, status_item)

            btn = QPushButton("安装", self.update_table)
            btn.clicked.connect(
                lambda *_a, r=row: self._on_install_row_clicked(r))
            self.update_table.setCellWidget(row, 6, btn)
        self.update_table.setVisible(bool(visible_count))
        if hasattr(self, "update_actions"):
            self.update_actions.setVisible(bool(visible_count))
        self._refresh_update_statuses()

    def _refresh_update_statuses(self) -> None:
        """只重算状态列与操作按钮可用性（安装后 pending 变了要刷新）。"""
        from utils import rollout
        pending_version = self._pending_version()
        for row, package in enumerate(self._avail_packages):
            status = self._status_text(package)
            item = self.update_table.item(row, 5)
            if item is not None:
                item.setText(status)
                item.setForeground(QColor(STATUS_COLORS.get(status, "#666666")))
            btn = self.update_table.cellWidget(row, 6)
            if isinstance(btn, QPushButton):
                btn.setEnabled(status == rollout.STATUS_INSTALLABLE)
        self._update_install_button_state()
        _ = pending_version

    def _set_all_checked(self, checked: bool) -> None:
        """全选 / 清空（只影响勾选列，不改变状态）。"""
        state = _CHECKED if checked else _UNCHECKED
        for row in range(self.update_table.rowCount()):
            item = self.update_table.item(row, 0)
            if item is not None:
                item.setCheckState(state)
        self._update_install_button_state()

    def _checked_rows(self) -> List[int]:
        rows: List[int] = []
        for row in range(self.update_table.rowCount()):
            item = self.update_table.item(row, 0)
            if item is not None and item.checkState() == _CHECKED:
                rows.append(row)
        return rows

    def _update_install_button_state(self) -> None:
        """「安装选中」只在至少勾了一行时可用。"""
        if not hasattr(self, "install_selected_btn"):
            return
        self.install_selected_btn.setEnabled(bool(self._checked_rows()))

    def _on_install_row_clicked(self, row: int) -> None:
        """单行「安装」：等同只勾这一行后点「安装选中」。"""
        if 0 <= row < len(self._avail_packages):
            self._start_install([self._avail_packages[row]])

    def _on_install_selected_clicked(self) -> None:
        rows = self._checked_rows()
        packages = [self._avail_packages[r] for r in rows
                    if 0 <= r < len(self._avail_packages)]
        if not packages:
            QMessageBox.information(self, "没有可安装的更新",
                                    "请先勾选状态为「可安装」的更新。")
            return
        self._start_install(packages)

    def _start_install(self, packages: List[Dict]) -> None:
        """批量安装：先下载+校验（后台），再逐个校验并落 pending（主线程）。"""
        from utils import lkp_package, rollout
        pending_version = str(lkp_package.read_ready().get("version") or "")
        usable = [p for p in packages
                  if rollout.status_of(p, self._current_version(), pending_version)
                  == rollout.STATUS_INSTALLABLE]
        skipped = len(packages) - len(usable)
        if not usable:
            QMessageBox.information(
                self, "没有可安装的更新",
                "选中的更新都已是最新或已下载待应用，无需重复安装。")
            return

        import tempfile
        dest = tempfile.mkdtemp(prefix="lakeview-updates-")
        self.update_check_btn.setEnabled(False)
        if hasattr(self, "install_selected_btn"):
            self.install_selected_btn.setEnabled(False)
        self.update_status_label.setText("正在下载 %d 个更新…" % len(usable))

        # 下载进度：工作线程只写这个 dict，GUI 线程用定时器轮询刷新。
        # ⚠️ 不能用 qt_safe.defer —— 它内部是 QTimer.singleShot，而
        #    QThread.run() 里没有事件循环，定时器根本不会触发（进度会静默消失）。
        progress_text = {"value": "正在下载更新…"}
        ticker = QTimer(self)
        ticker.setInterval(120)
        ticker.timeout.connect(
            lambda: self.update_status_label.setText(progress_text["value"]))

        def job():
            from utils import update_service
            opener = update_service.config_opener()
            results = []
            for index, package in enumerate(usable, 1):
                name = str(package.get("file") or package.get("version") or "?")
                progress_text["value"] = ("正在下载第 %d/%d 个更新（%s）…"
                                          % (index, len(usable), name))
                path, error = update_service.download_package(
                    package, dest, opener=opener)
                results.append({"package": package, "path": path, "error": error})
            return {"results": results, "dest": dest, "skipped": skipped}

        self._install_thread = _LangPackJobThread(job, self)
        self._install_thread.done.connect(self._on_packages_downloaded)
        try:
            self._install_thread.finished.connect(ticker.stop)
        except Exception:  # noqa: BLE001
            pass
        ticker.start()
        self._install_thread.start()

    def _on_packages_downloaded(self, result) -> None:
        """下载完成：逐个校验 → （需要时）EULA 确认 → 暂存到 pending。"""
        self.update_check_btn.setEnabled(True)
        payload = result if isinstance(result, dict) else {}
        results = list(payload.get("results") or [])
        installed: List[str] = []
        failed: List[str] = []
        refused: List[str] = []
        for item in results:
            package = item.get("package") or {}
            label = str(package.get("version") or package.get("file") or "?")
            if item.get("error"):
                failed.append("%s：%s" % (label, item["error"]))
                continue
            ok, reason, was_refused = self._install_one_package(
                str(item.get("path") or ""))
            if ok:
                installed.append(label)
            elif was_refused:
                refused.append(label)
                self._refused_versions.add(str(package.get("version") or ""))
            else:
                failed.append("%s：%s" % (label, reason))

        self._refresh_update_statuses()
        self.update_status_label.setText(
            "安装完成：已准备 %d 个，拒绝 %d 个，失败 %d 个"
            % (len(installed), len(refused), len(failed)))
        lines = []
        if installed:
            lines.append("已准备 %d 个更新：%s\n程序退出后自动应用"
                         "（同一时刻只保留最新一个待应用更新，后装的会覆盖先装的）。"
                         % (len(installed), "、".join(installed)))
        if refused:
            lines.append("已跳过 %d 个（未同意许可条款）：%s"
                         % (len(refused), "、".join(refused)))
        if failed:
            lines.append("失败 %d 个：\n%s" % (len(failed), "\n".join(failed)))
        if not lines:
            lines.append("没有安装任何更新。")
        QMessageBox.information(self, "安装更新", "\n\n".join(lines))

    def _install_one_package(self, path: str):
        """校验 → （``requires_ack`` 时）弹协议确认 → 暂存。

        Returns:
            ``(ok, reason, refused)``；``refused=True`` 表示用户拒绝许可条款
            （**只跳过这一个包**，规格 §7.1）。
        """
        from utils import lkp_package
        if not path or not os.path.isfile(path):
            return (False, "更新包文件不存在", False)
        try:
            info = lkp_package.read_lkp(path)
            lkp_package.validate_lkp(info)
        except lkp_package.LkpError as exc:
            return (False, str(exc), False)
        except Exception as exc:  # noqa: BLE001
            return (False, "无法读取更新包：%r" % (exc,), False)

        if info.requires_ack:
            # 复用更新包安装器的 EULA 区与同意勾选（不另做一套，规格 §7.1）
            try:
                from gui.lkp_install_dialog import LkpInstallerDialog
                dialog = LkpInstallerDialog(self, path, final_message=False)
                accepted = dialog.exec() == _DLG_ACCEPTED
            except Exception as exc:  # noqa: BLE001 - 弹框失败按"拒绝"处理
                return (False, "无法显示许可条款：%r" % (exc,), True)
            if not (accepted and getattr(dialog, "staged_ok", False)):
                return (False, "未同意许可条款", True)
            return (True, "", False)

        # 复用安装器的进度窗口：244 MB 的解包在主线程会冻结整个设置页
        try:
            from gui.lkp_install_dialog import stage_with_progress
            status, _target, reason = stage_with_progress(self, info)
        except Exception as exc:  # noqa: BLE001
            return (False, "写入待应用目录失败：%r" % (exc,), False)
        if status == "ok":
            return (True, "", False)
        if status == "cancelled":
            return (False, "已取消安装", True)
        return (False, reason or "暂存失败", False)

    # ── 频道切换（规格 §7.4）────────────────────────────────────

    def _on_update_channel_changed(self, _index=None) -> None:
        """release → beta 必须确认；取消则**回滚下拉且不写配置**。"""
        new_channel = self.update_channel_combo.currentData() or "release"
        previous = getattr(self, "_last_channel", "release")
        if new_channel == previous:
            return
        if new_channel == "beta" and previous == "release":
            if not self._confirm_switch_to_beta():
                # 回滚：blockSignals 防止再次触发本槽
                self.update_channel_combo.blockSignals(True)
                try:
                    self.update_channel_combo.setCurrentIndex(
                        self.update_channel_combo.findData("release"))
                finally:
                    self.update_channel_combo.blockSignals(False)
                return
            try:
                self.config.set_update_channel("beta")
            except Exception as exc:  # noqa: BLE001 - 写盘失败只记录
                _log("写入测试版频道失败: %r" % (exc,))
            self._last_channel = "beta"
            QMessageBox.information(self, BETA_OK_TITLE, BETA_OK_TEXT)
        else:
            # 切回 release：降风险方向，不需要确认，直接落盘
            # （与「继续切换到 beta」对称，避免界面 release 而配置仍是 beta）
            try:
                self.config.set_update_channel(new_channel)
            except Exception as exc:  # noqa: BLE001 - 写盘失败只记录
                _log("写回正式版频道失败: %r" % (exc,))
            self._last_channel = new_channel
        self._on_setting_changed()

    def _confirm_switch_to_beta(self) -> bool:
        """「切换到测试版频道？」确认框；点「继续切换」返回 True。"""
        box = QMessageBox(self)
        try:
            box.setIcon(QMessageBox.Icon.Warning)
        except AttributeError:  # pragma: no cover - PyQt5
            box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(BETA_WARN_TITLE)
        box.setText(BETA_WARN_TEXT)
        proceed = box.addButton(BETA_WARN_CONTINUE, QMessageBox.ButtonRole.AcceptRole)
        box.addButton(BETA_WARN_CANCEL, QMessageBox.ButtonRole.RejectRole)
        try:
            box.exec()
        except Exception:  # noqa: BLE001 - 弹框失败按取消处理（保守）
            return False
        return box.clickedButton() is proceed

    # ── 语言包更新（独立通道，规格 §11）────────────────────────

    def _on_check_lang_update_clicked(self) -> None:
        """后台拉 `langs/index.json` 并比对本地版本（绝不阻塞 UI）。"""
        proxy = self.config.build_update_proxy_url()
        self.lang_update_status.setText("正在检查语言包…")
        self.lang_update_btn.setEnabled(False)

        def job():
            from utils import lang_pack, langpack_sync
            index = langpack_sync.fetch_index(proxy=proxy)
            updates = langpack_sync.check_updates(
                index, lang_pack.installed_pack_details())
            return {"index": index, "updates": updates,
                    "error": "" if index else langpack_sync.last_error()}

        self._lang_check_thread = _LangPackJobThread(job, self)
        self._lang_check_thread.done.connect(self._on_lang_updates_checked)
        self._lang_check_thread.start()

    def _on_lang_updates_checked(self, result) -> None:
        """检查结果回到主线程：更新状态行 + 填充可更新列表。"""
        self.lang_update_btn.setEnabled(True)
        error = str(result.get("error") or "")
        updates = list(result.get("updates") or [])
        installed_count = len(self._lang_list())
        if error:
            self.lang_update_status.setText("检查失败：%s" % error)
            self.lang_update_table.setVisible(False)
            return
        self.lang_update_status.setText(
            "已安装 %d 个语言包，可用更新 %d 个"
            % (installed_count, len(updates)))
        self._lang_updates = {}
        for item in updates:
            code = str(item.get("code") or "")
            if code:
                self._lang_updates[code.lower()] = item

        self.lang_update_table.setRowCount(len(updates))
        for row, item in enumerate(updates):
            code = str(item.get("code") or "")
            name = QTableWidgetItem(str(item.get("name") or code))
            name.setData(_USER_ROLE, code)
            code_item = QTableWidgetItem(code)
            local = str(item.get("local_version") or "") or "0.0.0"
            remote = str(item.get("remote_version") or "")
            version_item = QTableWidgetItem("%s → %s" % (local, remote))
            for it in (name, code_item, version_item):
                it.setFlags(it.flags() & ~_READONLY_FLAG)
            self.lang_update_table.setItem(row, 0, code_item)
            self.lang_update_table.setItem(row, 1, name)
            self.lang_update_table.setItem(row, 2, version_item)
            btn = QPushButton("更新", self.lang_update_table)
            if not item.get("compatible", True):
                btn.setText("需要 %s" % (item.get("min_app") or "更新程序"))
                btn.setEnabled(False)
            else:
                btn.clicked.connect(
                    lambda *_a, c=code: self._on_update_lang_pack_clicked(c))
            self.lang_update_table.setCellWidget(row, 3, btn)
        self.lang_update_table.setVisible(bool(updates))

    def _on_update_lang_pack_clicked(self, code: str) -> None:
        """下载单个语言包（后台）→ 校验 sha256/size → 打开安装器。"""
        entry = self._lang_updates.get(str(code).lower())
        if not entry:
            return
        proxy = self.config.build_update_proxy_url()
        self.lang_update_btn.setEnabled(False)
        self.lang_update_status.setText(
            "正在下载 %s…" % (entry.get("name") or code))
        import tempfile
        dest_dir = tempfile.mkdtemp(prefix="lakeview-langpack-")

        def job():
            from utils import langpack_sync
            path = langpack_sync.download_pack(entry, dest_dir, proxy=proxy)
            return {"path": path or "",
                    "error": "" if path else langpack_sync.last_error()}

        self._lang_download_thread = _LangPackJobThread(job, self)
        self._lang_download_thread.done.connect(
            lambda result, c=code: self._on_lang_pack_downloaded(c, result))
        self._lang_download_thread.start()

    def _on_lang_pack_downloaded(self, code: str, result) -> None:
        """下载完成后走**同一个**扩展包安装器（EULA 与确认流程不绕过）。"""
        self.lang_update_btn.setEnabled(True)
        path = str(result.get("path") or "")
        if not path:
            self.lang_update_status.setText(
                "下载失败：%s" % (result.get("error") or "未知原因"))
            return
        self.lang_update_status.setText("下载完成，请阅读许可条款后安装。")
        try:
            from gui.lang_pack_install import LangPackInstallerDialog
        except Exception as exc:  # noqa: BLE001
            self.lang_update_status.setText("安装器不可用：%r" % (exc,))
            return
        dialog = LangPackInstallerDialog(self, path)
        try:
            dialog.exec()
        except Exception as exc:  # noqa: BLE001
            self.lang_update_status.setText("打开安装器失败：%r" % (exc,))
            return
        info = getattr(dialog, "_info", None)
        if info is not None and dialog.result() == _DLG_ACCEPTED:
            try:
                from utils.i18n import reload_tables
                reload_tables()
            except Exception:  # noqa: BLE001
                pass
            self._refresh_language_packs(select_code=info.code)
            self.lang_update_status.setText(
                "已安装 %s（切换语言请在「通用」页选择，重启后生效）"
                % info.name)
        else:
            self.lang_update_status.setText("已取消安装（未写入任何文件）")

    def _last_check_text(self) -> str:
        """上次检查时间的可读描述。"""
        try:
            import time
            last = self.config.get_last_update_check()
            if not last:
                return "上次检查：从未"
            delta = max(0, int(time.time() - last))
            if delta < 60:
                rel = "刚刚"
            elif delta < 3600:
                rel = "%d 分钟前" % (delta // 60)
            elif delta < 86400:
                rel = "%d 小时前" % (delta // 3600)
            else:
                rel = "%d 天前" % (delta // 86400)
            return "上次检查：%s" % rel
        except Exception:  # noqa: BLE001
            return "上次检查：—"

    def _show_this_version_log(self) -> None:
        """显示当前版本的更新日志（读安装目录 _internal/CHANGELOG.md）。"""
        import os
        text = ""
        # ① 优先读「随更新下载缓存」的日志（发现新版本时落盘，离线可见）
        try:
            from utils.update_cache import load_notes
            from utils.version import VERSION as _V
            text = load_notes(_V)
        except Exception:  # noqa: BLE001 - 缓存模块缺失时走内置 CHANGELOG
            text = ""
        if text:
            _show_log_box(self, text)
            return
        try:
            from utils.version import VERSION
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            for base in (os.path.join(root, "_internal"),
                         os.path.join(os.path.dirname(os.__file__), "..", "_internal"),
                         root):
                path = os.path.join(base, "CHANGELOG.md")
                if not os.path.isfile(path):
                    continue
                with open(path, "r", encoding="utf-8") as fh:
                    content = fh.read()
                marker = "## [%s]" % VERSION
                start = content.find(marker)
                if start < 0:
                    continue
                nxt = content.find("\n## [", start + 5)
                text = content[start:nxt if nxt > 0 else None].strip()
                break
        except Exception as exc:  # noqa: BLE001
            text = ""
            _log("读取 CHANGELOG 失败: %r" % (exc,))
        from gui.update_available_dialog import _strip_meta_header  # noqa: F401
        if not text:
            text = "当前版本未附带更新日志（CHANGELOG.md 缺失）。"
        _show_log_box(self, text)

    def _apply_update_settings(self) -> None:
        try:
            self.config.set_update_channel(
                self.update_channel_combo.currentData() or "release")
            # 未勾选 = 清空代理（直连）；勾选才落盘地址与类型
            enabled = bool(self.proxy_enable_check.isChecked())
            self.config.set_update_proxy(
                self.update_proxy_edit.text() if enabled else "")
            self.config.set_update_proxy_type(
                self.proxy_type_combo.currentData() or "http")
            self.config.set_update_proxy_user(
                self.update_proxy_user_edit.text())
            self.config.set_update_proxy_password(
                self.update_proxy_pass_edit.text())
            try:
                self.config.set_auto_check_update(self.auto_check_check.isChecked())
            except Exception:  # noqa: BLE001 - 老配置无此控件时忽略
                pass
            # 「当更新发布时立即获取」（规格 §7.3）：只影响灰度可见性，不改频道
            try:
                self.config.set_early_access(
                    bool(self.early_access_check.isChecked()))
            except Exception:  # noqa: BLE001 - 老配置无此控件时忽略
                pass
            # 计费网络（规格 §7.8）：默认 False，勾了才在手机热点下也下载
            try:
                self.config.set_update_on_metered(
                    bool(self.metered_check.isChecked()))
            except Exception:  # noqa: BLE001 - 老配置无此控件时忽略
                pass
        except Exception as exc:  # noqa: BLE001 - 写盘失败只记录
            _log("保存更新设置失败: %r" % (exc,))

    def _build_about_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 18, 18, 18)
        label = QLabel(
            "<h3>Lake View</h3>"
            "<p>%s</p>"
            "<p>桌面文档查看器，支持 PDF、Markdown、TXT 文本文档、HTML/MHTML 网页"
            "以及 PNG/JPEG/BMP/GIF/TIFF/WebP/SVG/ICO/HEIC 等常见图片格式；"
            "GIF/APNG/WebP 动图可直接播放，iPhone 实况照片（HEIC 同名 MOV）"
            "可在「查看 → 播放实况照片」中播放。</p>"
            "<p>© 2026 OuyangQiuli</p>"
            "<p><b>文件关联</b><br>"
            "在「系统」页勾选需要由本程序打开的文档类型；"
            "勾选后写入当前用户（HKCU）的默认打开方式，取消勾选即撤销。</p>"
            % VERSION_STRING, page)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(label)
        return page

    # ── 读取 / 应用 ────────────────────────────────────────────

    def _load_settings(self) -> None:
        """只读地把配置载入控件；本方法绝不写盘。"""
        self.auto_fit_check.setChecked(self.config.is_auto_fit_on_resize())
        self.save_recent_check.setChecked(self.config.is_save_recent_files())
        self.image_folder_check.setChecked(self.config.is_image_show_folder())
        self.blur_check.setChecked(bool(self.config.is_blur_transparent()))
        self.fullscreen_blur_check.setChecked(
            bool(self.config.is_disable_blur_in_fullscreen()))
        associations = self.config.get_file_associations()
        # 只读快照：各扩展名**实际生效**的默认程序是否指向本程序（含 Win10/11 的
        # UserChoice）。config 里没有记录的扩展名（例如早于「加入 TXT」那次写入的
        # 旧配置字典）以它为准，否则「已由本程序打开、只是 ProgID 是
        # Applications\view.exe」的扩展名会被错误显示为未勾选。
        # 注意：应用设置时会把全部扩展名写进 config，因此「config 缺某个键」确实
        # 只表示该类型尚未被本页决策过，用生效态初始化是正确且无损的。
        # 只读一次，避免逐项重复读注册表。
        effective_state: Dict[str, bool] = {}
        if any(ext not in associations for ext in self._assoc_checks):
            try:
                effective_state = file_association.read_effective_associations()
                # 一个都没有指向我们 => 没走安装向导，按默认勾选处理
                if not any(effective_state.values()):
                    effective_state = {}
            except Exception:
                effective_state = {}
        for ext, check in self._assoc_checks.items():
            if ext in associations:
                checked = bool(associations[ext])
            elif associations:
                checked = bool(effective_state.get(ext, False))
            else:
                checked = bool(effective_state.get(
                    ext, ext in file_association.DEFAULT_ENABLED_EXTENSIONS))
            check.setChecked(checked)

    def apply_changes(self) -> None:
        """把控件状态写入配置并同步到主窗口（唯一落盘路径）。

        应用成功后重置 dirty 标记：重新禁用「应用」按钮，直到下次再有设置
        变化才会再次启用。不改变注册表写入逻辑（仍只在确有差异时写 HKCU）。
        """
        self._apply_general_settings()
        self._apply_association_settings()
        self._apply_gpu_setting()
        self._apply_blur_settings()
        self._apply_update_settings()
        if self._apply_button is not None:
            self._apply_button.setEnabled(False)

    def _connect_setting_signals(self) -> None:
        """把全部设置控件连到 :meth:`_on_setting_changed`。

        必须在 ``_load_settings`` 之后调用：载入初始勾选态会给控件赋值并触发
        ``toggled``，若先连接会把「应用」按钮提前置为可用（初始应禁用）。

        任一控件变化即视为「脏」，启用「应用」；点「应用 / 确定」落盘后由
        ``apply_changes`` 重新置灰。
        """
        targets = [
            self.auto_fit_check,
            self.save_recent_check,
            self.image_folder_check,
        ]
        gpu_check = getattr(self, "gpu_check", None)
        if gpu_check is not None:
            targets.append(gpu_check)
        blur_check = getattr(self, "blur_check", None)
        if blur_check is not None:
            targets.append(blur_check)
        fullscreen_blur_check = getattr(self, "fullscreen_blur_check", None)
        if fullscreen_blur_check is not None:
            targets.append(fullscreen_blur_check)
        targets.extend(self._assoc_checks.values())
        for widget in targets:
            try:
                widget.toggled.connect(self._on_setting_changed)
            except Exception:
                pass

    def _on_setting_changed(self, *_args) -> None:
        """任一设置控件变化（dirty 标记）：启用「应用」按钮。"""
        if self._apply_button is not None:
            self._apply_button.setEnabled(True)

    def _apply_general_settings(self) -> None:
        # 界面语言（重启生效）：取语言包列表里选中的那一行
        try:
            code = (getattr(self, "_pending_language", "")
                    or self.config.get_ui_language() or _LANG_FALLBACK)
            self.config.set_ui_language(str(code))
        except Exception as exc:  # noqa: BLE001 - 写盘失败只记录
            _log("保存界面语言失败: %r" % (exc,))

        auto_fit = bool(self.auto_fit_check.isChecked())
        self.config.set_auto_fit_on_resize(auto_fit)
        self.viewer.auto_fit_on_resize = auto_fit
        action = getattr(self.viewer, "fit_to_window_auto_action", None)
        if action is not None:
            action.blockSignals(True)
            try:
                action.setChecked(auto_fit)
            finally:
                action.blockSignals(False)

        save_recent = bool(self.save_recent_check.isChecked())
        self.config.set_save_recent_files(save_recent)
        if not save_recent:
            self._refresh_start_pages()

        show_folder = bool(self.image_folder_check.isChecked())
        self.config.set_image_show_folder(show_folder)
        self._apply_image_folder_setting(show_folder)

    def _association_state(self):
        """返回系统页当前勾选态快照 ``(扩展名字典, 协议开关)``。"""
        associations = {ext: bool(check.isChecked())
                        for ext, check in self._assoc_checks.items()}
        # 第二个元素是历史遗留的「协议开关」占位：自定义 URL 协议已于
        # 2026-12 移除，恒为 False（保持元组形状，调用方无需改动）。
        return (associations, False)

    def _apply_association_settings(self) -> None:
        """同步系统页到 HKCU：快照收敛 + 只读一致性检查自愈。

        * 界面有变化 → 直接生成计划并应用（不额外依赖只读检查）。
        * 界面无变化 → 先只读核对注册表实际态：全部一致则 0 次写入；
          存在漂移（上次写入失败 / 外部程序改回 / 手改 config）则生成
          计划自愈，避免「config 说已关联、注册表其实没有」永远修不回来。
        * 计划项按「期望 != 实际」过滤，避免无谓写入；
          ``read_own_associations()`` / ``read_protocol_registered()`` /
          ``read_userchoice_progid()`` 均为只读。
        * 若某扩展名的 UserChoice 仍是本程序自己写的旧值（如
          ``Applications\\view.exe``），计划里会带上 ``delete_key`` 清理它；
          Win10/11 上不清理 UserChoice，写 ``Software\\Classes\\<ext>`` 无效。
        * 应用成功且无错误后调用 ``notify_shell_assoc_changed()`` 刷新图标缓存。
        """
        current = self._association_state()
        associations, register_protocol = current
        ui_changed = current != self._assoc_snapshot

        # 只读 HKCU，绝不写入。读取失败时保守视为「与期望不一致」，
        # 保证自愈能力不被跳过（不因读不到就 return）。
        try:
            actual = file_association.read_own_associations()
        except Exception:
            actual = None
        try:
            protocol_registered = bool(
                file_association.read_protocol_registered())
        except Exception:
            protocol_registered = False

        # Win10/11 的 UserChoice 优先级最高：应用前把所有扩展名的 UserChoice
        # 只读快照一次，交给 plan 判断是否需要清理（否则写了也白写，图标不变）。
        userchoice: Dict[str, Optional[str]] = {}
        for ext in file_association.all_extensions():
            try:
                userchoice[ext] = file_association.read_userchoice_progid(ext)
            except Exception:
                userchoice[ext] = None

        # 本次「未勾选 → 勾选」的扩展名：用户显式选择本程序，允许覆盖其它程序
        # 写下的 UserChoice（force_clear）；没有显式勾选则绝不抢占别人的关联。
        previous, _previous_protocol = self._assoc_snapshot
        force_clear = {ext for ext in file_association.ASSOCIATION_EXTENSIONS
                       if bool(associations.get(ext, False))
                       and not bool(previous.get(ext, False))}

        # 只对「可注册默认打开方式」的非图片类型做漂移检测：
        # 图片不出现在勾选列表里，也不允许被写成默认值（启动自愈另有一套逻辑）。
        changed = {}
        for ext in file_association.ASSOCIATION_EXTENSIONS:
            desired = bool(associations.get(ext, False))
            is_owned = (False if actual is None
                        else bool(actual.get(ext, False)))
            if desired != is_owned:
                changed[ext] = desired

        # 协议期望注册但无法确认已注册 → 需要刷新；期望不注册时当前 API
        # 不做注销，不因此强制刷新。
        protocol_need_write = bool(register_protocol
                                   and not protocol_registered)

        if not ui_changed and not changed and not protocol_need_write:
            # 界面无变化 + 只读检查一致：0 次计划、0 次注册表写入
            return

        self.config.set_file_associations(associations)
        self.config.set("lakeview_protocol", register_protocol)

        # build_association_plan 仍是纯函数；apply_association_plan 仍是唯一
        # 写 HKCU 的入口，备份 / 恢复 / 只删自己 ProgID 的逻辑保持不变。
        plan = file_association.build_association_plan(
            changed, executable=sys.executable,
            register_protocol=protocol_need_write,
            userchoice=userchoice, force_clear=force_clear)
        applied, errors = file_association.apply_association_plan(plan)
        if errors:
            QMessageBox.warning(
                self, "文件关联",
                "部分关联未能写入（仅影响当前用户设置）：\n%s"
                % "\n".join(errors[:8]))
        else:
            # 应用成功后刷新快照：连续点两次「应用」不会重复写注册表
            self._assoc_snapshot = current
            # 注册表已改：通知外壳刷新关联 / 图标缓存，否则 Explorer 可能
            # 继续显示旧的通用图标（函数内部吞掉所有异常，非 Windows 直接返回）。
            file_association.notify_shell_assoc_changed()
        if applied:
            self.viewer._set_status(
                "已更新 %d 项系统关联设置。" % applied)

    def _apply_image_folder_setting(self, enabled: bool) -> None:
        """切换图片「同文件夹浏览」后，同步页数 / 侧栏 / 状态栏，保证 1/N 一致。"""
        viewer = self.viewer
        renderer = getattr(viewer, "pdf_renderer", None)
        if renderer is None or getattr(viewer, "current_doc_kind", "pdf") != "image":
            return
        setter = getattr(renderer, "set_image_show_folder", None)
        if not callable(setter):
            return
        setter(enabled)
        try:
            viewer.total_pages = renderer.get_page_count()
            viewer.current_page = renderer.get_current_page()
            viewer._update_page_list()
            viewer._select_current_page_in_list()
            viewer._update_status_bar()
        except Exception as exc:
            # 只写文件日志：windowed 打包下 stdout 被重定向，调试输出会污染
            # 启动日志（也不符合本模块"纯平面、无调试输出"的整洁契约）。
            _log("同步图片侧栏失败: %s" % exc)

    def _clear_recent_files(self) -> None:
        answer = QMessageBox.question(
            self, "确认删除",
            "确定要删除所有已记录的历史文件吗？此操作不可撤销。",
            _MB.Yes | _MB.No, _MB.No)
        if answer != _MB.Yes:
            return
        self.config.clear_recent_files()
        self._refresh_start_pages()
        self.viewer._set_status("已删除历史文件记录。")

    def _refresh_start_pages(self) -> None:
        for tab_data in getattr(self.viewer, "tabs", {}).values():
            start_page = tab_data.get("start_page") if isinstance(tab_data, dict) else None
            if start_page is None:
                continue
            refresh = getattr(start_page, "refresh_recent", None)
            if callable(refresh):
                try:
                    refresh()
                except RuntimeError:
                    pass

    def _on_accepted(self) -> None:
        self.apply_changes()
        self.accept()
