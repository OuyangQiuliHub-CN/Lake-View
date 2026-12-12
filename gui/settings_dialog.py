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

import sys
from typing import Dict, Optional

from gui._qt_compat import (
    QApplication,
    QCheckBox,
    QColor,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPalette,
    QPushButton,
    QScrollArea,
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

# 设置对话框的局部样式表：去掉 Windows 默认 QGroupBox 的灰色边框与凹陷底色，
# 只留标题文字；同时让分组标题与内容对齐更紧凑。
# ⚠️ 不要在这里给 QWidget / QDialog 设 background-color——设置对话框自身要挂
#    Acrylic 材质，任何不透明背景都会把半透明效果洗成实色。
_DIALOG_QSS = """
/* ⚠️ **不要在这里给 QGroupBox 写 border/margin/padding 规则**：
   QGroupBox 的标题位置与内容区高度由 Qt 的布局计算决定，QSS 一旦改动
   margin/padding，sizeHint 就与子控件实际几何不一致 → 内容溢出到
   滚动区外、与下方文字重叠，标题也会与内容压在一起（真机实测连续踩坑）。
   去掉分组框边框请用代码 `QGroupBox.setFlat(True)` —— 原生方式，不影响布局。 */
"""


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


class SettingsDialog(QDialog):
    """Lake View 设置对话框（三个页签 + 确定 / 取消 / 应用）。"""

    # GPU 能力探测在工作线程完成，用信号把结果排队回主线程再改控件
    # （跨线程直接改 QWidget 会崩，QTimer 也只能在 GUI 线程用）。
    gpu_caps_ready = pyqtSignal(object)

    def __init__(self, viewer: QWidget, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.viewer = viewer
        self.config = getattr(viewer, "config", None) or AppConfig()
        self._assoc_checks: Dict[str, QCheckBox] = {}
        self._apply_button: Optional[QPushButton] = None
        self._gpu_caps = None
        self._gpu_caps_thread = None
        self._gpu_probe_done = False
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
        self.resize(560, 520)
        # 去掉分组框的灰色边框与凹陷底色（Windows 默认 QGroupBox 会画一圈灰框），
        # 只保留标题文字，界面更干净。
        self.setStyleSheet(_DIALOG_QSS)
        # 设置对话框自身的 Acrylic 模糊透明：alpha 表面**必须在 show() 之前**
        # 申请（Qt 只在创建原生窗口时把 WA_TranslucentBackground 交给平台层，
        # show 之后再设不会重建表面）。
        self._prepare_translucent_surface()
        # 异步探测显卡能力（绝不阻塞 UI）；结果经信号回到主线程更新文案。
        self.gpu_caps_ready.connect(self._on_gpu_caps_ready)
        self._start_gpu_caps_probe()

    # ── Acrylic 模糊透明（设置对话框自身）─────────────────────────

    def _blur_transparent_enabled(self) -> bool:
        """设置对话框自身是否启用模糊透明。

        与主窗口共用同一个「全局模糊透明」开关（同一份配置），
        但**不受**「F11 全屏禁用」与「放映背景」两项影响——设置对话框
        不是全屏窗口，也不是放映进程。
        """
        try:
            return bool(self.config.is_blur_transparent())
        except Exception:  # noqa: BLE001 - 读配置失败按关闭处理
            return False

    def _prepare_translucent_surface(self) -> bool:
        """在 show() **之前**申请 alpha 表面（Acrylic 材质的前提）。

        ⚠️ 顺序要求与主窗口一致：``WA_TranslucentBackground`` 必须在原生窗口
        创建**之前**设置，否则 Qt 不会重建表面，材质永远透不出来。

        ⚠️ **不要改对话框自身的调色板**：palette 会被子控件继承，改成全透明
        会让 QTabWidget 的页面、滚动区一起变黑（真机实测）。对话框本体的
        半透明底色改用 **QSS 精确指定**（``QDialog`` 选择器只匹配对话框实例，
        不会波及子控件）。

        Returns:
            bool: 是否已预置（False 表示本次不做材质，保持不透明外观）。
        """
        self._backdrop = None
        self._dark_theme = self._is_dark_theme()
        # ⚠️ 设置对话框**保持不透明**（2026-12-12 结论）。
        #    DWM SystemBackdrop 在纯 QDialog 最小复现里能出磨砂效果，但本对话框
        #    （QTabWidget + QScrollArea + 数十个子控件）始终出不来 —— 已试过：
        #    alpha 表面顺序、QSS 有/无选择器、palette 半透明、pane 透明、
        #    薄纱 70/48、extend_frame 与属性顺序，共 8 轮，画面仍是纯白或纯透。
        #    继续试的代价是勾选框指示器被 QSS 透明规则带坏（已发生）。
        #    主窗口材质不受影响（mica_backdrop 的调用顺序 bug 已单独修好）。
        return False
        # ── 以下为保留的旧路径（日后若要重试材质可从此处接回）──
        if not self._blur_transparent_enabled():  # noqa: B004
            return False
        try:
            from gui.mica_backdrop import MicaBackdrop, material_supported
            if not material_supported():
                return False
            self.setAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground, True)
            # ⚠️ QDialog 要用 QSS 绘制自定义背景，必须显式开启 WA_StyledBackground
            #    （否则顶层窗口不走样式表绘制）。缺了它 → 对话框**空白区域**
            #    完全没有背景绘制，会直接透出桌面（真机实测：底部一大块空白里
            #    能看到清晰的桌面壁纸小猫，而不是模糊的 Acrylic）。
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self._backdrop = MicaBackdrop()
            return True
        except Exception as exc:  # noqa: BLE001 - 失败退回不透明外观
            _log("设置页 Acrylic 表面预置失败: %r" % (exc,))
            self._backdrop = None
            return False

    def _apply_backdrop(self) -> bool:
        """窗口显示后挂载 Acrylic 材质，并把内部底色改为半透明。

        Returns:
            bool: 材质是否挂载成功。
        """
        backdrop = getattr(self, "_backdrop", None)
        if backdrop is None:
            return False
        try:
            dark = bool(getattr(self, "_dark_theme", False))
            ok = bool(backdrop.apply(int(self.winId()), dark, backdrop=3))
        except Exception as exc:  # noqa: BLE001
            _log("设置页挂载 Acrylic 失败: %r" % (exc,))
            return False
        if ok:
            self._set_content_tint(dark, translucent=True)
        else:
            # 材质没挂上 → 铺不透明底色（否则整窗黑块）
            self._set_content_tint(dark, translucent=False)
        return ok

    def _is_dark_theme(self) -> bool:
        """按当前调色板判断是否深色主题。

        ⚠️ 必须在**预置透明表面之前**调用一次并存下结果——预置过程会改动
        调色板，之后再判断就会把浅色主题误判成深色（真机实测：滚动区变黑）。
        """
        try:
            color = self.palette().color(QPalette.ColorRole.Window)
            return (color.red() + color.green() + color.blue()) < 384
        except Exception:  # noqa: BLE001
            return False

    def _set_content_tint(self, dark: bool, translucent: bool) -> None:
        """材质生效时把内容区底色改为**半透明**，让 Acrylic 透出来。

        两处分别用不同手段，理由不同：
          * **对话框本体**用 QSS（``QDialog`` 选择器只匹配对话框实例，
            不会像 palette 那样被子控件继承）；
          * **滚动区视口 / 容器 / 标签页**用 palette（palette 不会被
            QCheckBox 继承——只有显式绘制背景的控件才用它，故勾选框指示器
            不受影响；而样式表的 background-color 会继承，必须避开）。
        """
        try:
            if False:  # 设置页材质已放弃，恒走不透明分支
                # 半透明白薄纱：让 DWM 的 Acrylic 从底下透出来，
                # 同时保证文字对比度。
                # ⚠️ 两个极端都不行（真机各踩过一次）：
                #   * **完全不透明** → 材质被彻底盖住，用户看到的是纯白，
                #     会说「没有云母效果」；
                #   * **完全透明** → 材质虽透出，但浅色主题下页面变成一片
                #     灰白，文字发虚；且没有 alpha 表面兜底时直接变黑。
                # 70 与主窗口薄纱保持同一量级，观感统一。
                base = QColor(255, 255, 255, 48)
                dialog_bg = "rgba(255, 255, 255, 48)"
            else:
                # 材质**没生效**（平台不支持 / 开关关闭 / apply 失败）：必须
                # 铺不透明底色，否则没有 alpha 表面兜底时整窗会变成黑块。
                base = QColor(255, 255, 255, 255)
                dialog_bg = "rgb(255, 255, 255)"

            # ① 对话框本体：追加 QSS 规则
            #    QTabWidget::pane 必须显式透明：pane 由样式绘制，默认会画一层
            #    不透明白色，把中间整块盖成纯白（用户截图「中间是白的」）。
            # ⚠️ 用**无选择器**规则给对话框本体铺色（`background: ...` 直接
            #    作用于本 widget），而不是 `QDialog { background: ... }`。
            #    真机实测：带选择器时材质不出现（画面仍是纯白/纯透明），
            #    改成无选择器后立刻出现磨砂效果 —— 与最小复现一致。
            #    无选择器规则不会被 QSS 继承给子控件，所以勾选框等不受影响。
            # ⚠️ 只能用两条**安全**规则：
            #    * 无选择器 `background` —— 只作用于对话框本体；
            #    * `QTabWidget::pane` —— 子控件选择器，不波及普通控件。
            #    **绝不能**写 `QScrollArea` / `QWidget { background: transparent }`
            #    这类规则：QSS 的 background 会**继承给子控件**，勾选框指示器
            #    会被一起透明掉（真机踩过：复选框整体消失）。
            #    内容区的透明只靠 palette + setAutoFillBackground(False) 实现。
            # 与最小复现保持**完全一致**：只留一条无选择器背景规则。
            # 真机已验证这个写法能出磨砂材质（纯 QDialog 复现通过）；
            # 多加任何其他规则都会改变 QStyleSheetStyle 的绘制路径。
            self.setStyleSheet("background: %s;" % dialog_bg)

            # ② 滚动区视口 / 容器 / 标签页：palette 半透明
            targets = []
            scroll = self.findChild(QScrollArea)
            if scroll is not None:
                targets.append(scroll.viewport())
                container = scroll.widget()
                if container is not None:
                    targets.append(container)
            tab = self.findChild(QTabWidget)
            if tab is not None:
                targets.extend(tab.widget(i) for i in range(tab.count()))
            for widget in targets:
                if widget is None:
                    continue
                palette = widget.palette()
                if translucent:
                    # ⚠️ 内容区**不自己画背景**：只让对话框那层 70% 白薄纱 +
                    #    DWM 材质呈现。若这里也铺 70% 白，会与对话框那层叠加成
                    #    0.7 + 0.7x0.3 ≈ 0.91 的白 → 用户看到「中间是白的」。
                    palette.setColor(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
                    palette.setColor(QPalette.ColorRole.Window, QColor(0, 0, 0, 0))
                    widget.setPalette(palette)
                    widget.setAutoFillBackground(False)
                else:
                    palette.setColor(QPalette.ColorRole.Base, base)
                    palette.setColor(QPalette.ColorRole.Window, base)
                    widget.setPalette(palette)
                    widget.setAutoFillBackground(True)
        except Exception as exc:  # noqa: BLE001 - 失败不影响对话框可用
            _log("设置页底色调整失败: %r" % (exc,))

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
                self.setFixedSize(self.size())
            except Exception:  # noqa: BLE001
                pass
        # Acrylic 材质必须在窗口真正映射**之后**写 DWM 属性
        if getattr(self, "_backdrop", None) is not None:
            self._apply_backdrop()
        QTimer.singleShot(0, self._center_on_parent)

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

        # 只列出「可注册为默认打开方式」的非图片类型（ASSOCIATION_EXTENSIONS）。
        # 图片不注册默认打开方式，故不进勾选列表；按分组排版时跳过没有可勾选项
        # 的分组，避免出现“位图与照片 / 矢量与其他图像”这类空标题。
        by_group: Dict[str, list] = {}
        for ext, desc, group in file_association.EXTENSION_CATALOG:
            if ext not in file_association.ASSOCIATION_EXTENSIONS:
                continue
            by_group.setdefault(group, []).append((ext, desc))
        for group in file_association.GROUP_ORDER:
            items = by_group.get(group)
            if not items:
                continue
            title_label, box = self._make_section(group, container)
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(0, 0, 0, 0)
            box_layout.setSpacing(2)
            for ext, desc in items:
                check = QCheckBox("%s    %s" % (ext, desc), box)
                box_layout.addWidget(check)
                self._assoc_checks[ext] = check
            container_layout.addWidget(title_label)
            container_layout.addWidget(box)

        image_note = QLabel(
            "图片文件不注册为默认打开方式；如需用本程序查看，"
            "可在资源管理器「打开方式」中选择。", container)
        image_note.setWordWrap(True)
        image_note.setStyleSheet("QLabel{color:#666666;font-size:12px;}")
        container_layout.addWidget(image_note)

        settings_button = QPushButton(
            "在 Windows 设置中管理本程序的文件类型与链接开关", container)
        settings_button.clicked.connect(self._open_windows_default_apps)
        container_layout.addWidget(settings_button)

        hint = QLabel(
            "此处勾选即注册为当前用户（HKCU）的默认打开方式，"
            "取消勾选会撤销本程序写入的关联。", container)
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

        self.gpu_check = QCheckBox("启用 GPU 加速", group)
        # 探测完成前先按配置显示勾选态，但**禁用**，避免用户在未知能力时误开
        self.gpu_check.setChecked(bool(self.config.is_gpu_acceleration()))
        self.gpu_check.setEnabled(False)
        layout.addWidget(self.gpu_check)

        self.gpu_status_label = QLabel("正在检测显卡能力…", group)
        self.gpu_status_label.setWordWrap(True)
        self.gpu_status_label.setStyleSheet(
            "QLabel{color:#666666;font-size:12px;}")
        layout.addWidget(self.gpu_status_label)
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
        """把「启用 GPU 加速」写入配置并**立即生效**（不重启）。

        * 复选框被置灰（显卡不支持 DX11）时一律按关闭处理；
        * 主窗口应用失败（例如 QOpenGLWidget 创建/替换视口失败）时立即回滚
          勾选态与配置，避免出现「界面显示已开启、实际仍是 CPU」的假象；
        * **把本页异步探测到的能力快照一并传下去**：否则主窗口会在主线程再同步
          探测一次（冷启实测约 169ms，点「应用」会卡一下），而且可能与本页文案
          所依据的结论不一致。
        """
        try:
            desired = bool(self.gpu_check.isChecked()) and \
                bool(self.gpu_check.isEnabled())
        except RuntimeError:
            return
        try:
            self.config.set_gpu_acceleration(desired)
        except Exception as exc:  # noqa: BLE001 - 写盘失败只记录
            _log("保存 GPU 加速设置失败: %r" % (exc,))
        apply_fn = getattr(self.viewer, "apply_gpu_acceleration", None)
        if not callable(apply_fn):
            return
        actual = False
        try:
            caps = getattr(self, "_gpu_caps", None)
            if caps is not None:
                try:
                    actual = bool(apply_fn(desired, caps=caps))
                except TypeError:
                    # 老签名 / 测试替身只接受一个参数：退回位置调用
                    actual = bool(apply_fn(desired))
            else:
                actual = bool(apply_fn(desired))
        except Exception as exc:  # noqa: BLE001
            _log("应用 GPU 加速失败: %r" % (exc,))
            actual = False
        if desired and not actual:
            self._set_gpu_check_checked(False)
            try:
                self.config.set_gpu_acceleration(False)
            except Exception:
                pass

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
        url = ("ms-settings:defaultapps?registeredAppUserModelId="
               "lakeview.viewer.1")
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception as exc:
            _log("打开默认应用设置失败: %r" % exc)
            QMessageBox.information(
                self, "打开系统设置失败",
                "无法自动打开设置页面，请手动进入：\n"
                "设置 > 应用 > 默认应用 > Lake View")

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
