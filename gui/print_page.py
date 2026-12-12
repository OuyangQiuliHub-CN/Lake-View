# -*- coding: utf-8 -*-
"""应用内独立打印页面（对话框）。

让用户在当前文档上配置打印选项（打印机、页码范围、份数、方向、彩色/黑白），
带逐页预览，点「提交打印」后通过 QPrinter + QPainter 把 PDF 页渲染成打印任务。
全程在应用内完成，不调用系统原生打印对话框。

布局：左侧为选项，右侧为逐页预览（滚动）。预览在对话框打开时才渲染，
每页的基础渲染（纵向、彩色）缓存到临时文件，切换方向/颜色时仅做内存变换，
不再重新渲染 PDF；更改页码范围则复用已缓存的页。

打印设置（打印机 / 范围 / 份数 / 方向 / 颜色）通过 AppConfig 跨会话记住，下次打开自动预填。

预览与真实出纸严格对齐：均按所选纸张方向对页面内容做「需要时旋转 90° + 等比适配居中」
处理，预览里的白边即页边距示意，所见即所得。
"""

import os
import tempfile

import pymupdf as fitz  # PyMuPDF：仅用于把 PDF 页渲染成位图

try:  # PyQt6 / PyQt5 双兼容
    from PyQt6.QtWidgets import (
        QDialog, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
        QLabel, QComboBox, QSpinBox, QLineEdit, QPushButton,
        QRadioButton, QButtonGroup, QGroupBox, QScrollArea, QMessageBox,
    )
    from PyQt6.QtGui import QPainter, QImage, QPixmap, QPageSize, QTransform, QPageLayout
    from PyQt6.QtCore import Qt, QPoint, QRect
    from PyQt6.QtPrintSupport import QPrinter, QPrinterInfo
except ImportError:  # PyQt5
    from PyQt5.QtWidgets import (
        QDialog, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
        QLabel, QComboBox, QSpinBox, QLineEdit, QPushButton,
        QRadioButton, QButtonGroup, QGroupBox, QScrollArea, QMessageBox,
    )
    from PyQt5.QtGui import QPainter, QImage, QPixmap, QPageSize, QTransform, QPageLayout
    from PyQt5.QtCore import Qt, QPoint, QRect
    from PyQt5.QtPrintSupport import QPrinter, QPrinterInfo

try:
    from utils.config import AppConfig
except ImportError:  # 直接运行时
    from .config import AppConfig


def _safe_name(renderer):
    path = getattr(renderer, "doc_path", None)
    if not path:
        return "未命名文档"
    return os.path.basename(path)


def _rgb888():
    """PyQt5/6 双兼容的 RGB888 像素格式（作用域枚举，两版均支持）。"""
    return QImage.Format.Format_RGB888


def _grayscale_format():
    """PyQt5/6 双兼容的灰度像素格式（作用域枚举，两版均支持）。"""
    return QImage.Format.Format_Grayscale8


def _to_grayscale(pm):
    img = pm.toImage()
    return QPixmap.fromImage(img.convertToFormat(_grayscale_format()))


def _apply_orientation(printer, landscape):
    """PyQt5/6 双兼容地设置纸张方向。

    PyQt6 移除了 QPrinter.setOrientation / QPrinter.Orientation，
    改用 QPrinter.setPageOrientation(QPageLayout.Orientation)。
    经实测 PyQt5 与 PyQt6 都支持 setPageOrientation + QPageLayout.Orientation，
    因此统一走这条路，不再依赖被移除的 setOrientation。
    """
    orient = (QPageLayout.Orientation.Landscape
              if landscape else QPageLayout.Orientation.Portrait)
    printer.setPageOrientation(orient)


class PrintPage(QDialog):
    """应用内打印设置页（独立对话框）。左侧选项 / 右侧逐页预览。"""

    def __init__(self, renderer, current_page, parent=None, config=None):
        super().__init__(parent)
        self.setWindowTitle("打印")
        # 显式设置窗口图标：父窗口（主窗口）已设图标，但部分 Windows 环境下
        # 子对话框不会稳定继承，导致标题栏/任务栏显示默认图标。
        # 这里直接加载 Lake View 图标并应用到本对话框，确保打印窗口也显示正确图标。
        try:
            from utils.resources import set_window_icon
            set_window_icon(self, "app")
        except Exception:
            pass
        self._renderer = renderer
        self._total = renderer.get_page_count() if renderer else 0
        self._current = current_page if 0 <= current_page < self._total else 0
        self._config = config or AppConfig()
        self._printer_name = ""
        self._preview_cache = {}   # page_index -> 临时文件(基础纵向彩色渲染)
        self._temp_files = []      # 临时文件清单，关闭时清理
        self._preview_initialized = False
        self._setup_ui()
        self._apply_settings_to_ui()

    # ── UI ──────────────────────────────────────────────
    def _setup_ui(self):
        main = QHBoxLayout(self)

        # 左：选项
        left = QWidget()
        left.setMinimumWidth(300)
        left.setMaximumWidth(400)
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel(
            "文档：%s　共 %d 页" % (_safe_name(self._renderer), self._total)))
        left_layout.addWidget(self._hline())

        # 打印机
        printer_row = QHBoxLayout()
        printer_row.addWidget(QLabel("打印机："))
        self._printer_combo = QComboBox()
        try:
            names = [p.printerName() for p in QPrinterInfo.availablePrinters()]
        except Exception:
            names = []
        if not names:
            names = ["（系统默认打印机）"]
        self._printer_combo.addItems(names)
        def_printer = ""
        try:
            dp = QPrinterInfo.defaultPrinter()
            def_printer = dp.printerName() if dp else ""
        except Exception:
            def_printer = ""
        if def_printer and def_printer in names:
            self._printer_combo.setCurrentText(def_printer)
        self._printer_name = self._printer_combo.currentText()
        self._printer_combo.currentTextChanged.connect(
            lambda t: setattr(self, "_printer_name", t))
        printer_row.addWidget(self._printer_combo, 1)
        left_layout.addLayout(printer_row)

        # 页码范围
        range_group = QGroupBox("页码范围")
        rg_layout = QVBoxLayout(range_group)
        self._range_all = QRadioButton("全部")
        self._range_current = QRadioButton("当前页（第 %d 页）" % (self._current + 1))
        self._range_custom = QRadioButton("自定义：")
        self._range_all.setChecked(True)
        self._range_button_group = QButtonGroup(self)
        for b in (self._range_all, self._range_current, self._range_custom):
            self._range_button_group.addButton(b)
        rg_layout.addWidget(self._range_all)
        rg_layout.addWidget(self._range_current)
        custom_row = QHBoxLayout()
        custom_row.addWidget(self._range_custom)
        self._range_edit = QLineEdit()
        self._range_edit.setPlaceholderText("例如 1-3,5,8-10")
        custom_row.addWidget(self._range_edit, 1)
        rg_layout.addLayout(custom_row)
        self._range_warn_label = QLabel("")
        self._range_warn_label.setStyleSheet("color:#c0392b;")
        self._range_warn_label.setVisible(False)
        rg_layout.addWidget(self._range_warn_label)
        left_layout.addWidget(range_group)

        # 份数 / 方向 / 颜色
        opt_layout = QFormLayout()
        self._copies_spin = QSpinBox()
        self._copies_spin.setRange(1, 999)
        self._copies_spin.setValue(1)
        opt_layout.addRow("份数：", self._copies_spin)

        self._orient_combo = QComboBox()
        self._orient_combo.addItems(["纵向", "横向"])
        opt_layout.addRow("方向：", self._orient_combo)

        self._color_combo = QComboBox()
        self._color_combo.addItems(["彩色", "黑白"])
        opt_layout.addRow("颜色：", self._color_combo)
        left_layout.addLayout(opt_layout)

        # 实时汇总：将打印 N 页 × M 份
        self._summary_label = QLabel("将打印 0 页 × 1 份")
        self._summary_label.setStyleSheet("font-weight:bold;color:#2c3e50;")
        left_layout.addWidget(self._hline())
        left_layout.addWidget(self._summary_label)

        # 任务结果状态（替代弹窗提示，避免打断操作）
        self._task_status_label = QLabel("")
        self._task_status_label.setStyleSheet("color:#c0392b;")
        self._task_status_label.setVisible(False)
        left_layout.addWidget(self._task_status_label)

        left_layout.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self._submit_btn = QPushButton("提交打印")
        self._submit_btn.clicked.connect(self._on_submit)
        self._cancel_btn = QPushButton("取消")
        self._cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self._submit_btn)
        btn_row.addWidget(self._cancel_btn)
        left_layout.addLayout(btn_row)

        main.addWidget(left, 0)

        # 右：逐页预览
        right = QGroupBox("预览（每一页，白边＝页边距示意）")
        right_layout = QVBoxLayout(right)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._preview_container = QWidget()
        self._preview_flow = QVBoxLayout(self._preview_container)
        scroll.setWidget(self._preview_container)
        right_layout.addWidget(scroll)
        main.addWidget(right, 1)

        # 选项变更 -> 刷新预览与汇总
        self._range_button_group.buttonClicked.connect(
            lambda _=None: self._refresh())
        self._range_edit.textChanged.connect(
            lambda _=None: self._refresh())
        self._orient_combo.currentTextChanged.connect(
            lambda _=None: self._refresh())
        self._color_combo.currentTextChanged.connect(
            lambda _=None: self._refresh())
        self._copies_spin.valueChanged.connect(
            lambda _=None: self._update_summary())

        self.resize(860, 600)

    @staticmethod
    def _hline():
        line = QLabel()
        line.setFixedHeight(1)
        line.setStyleSheet("background:#e0e0e0;")
        return line

    # ── 设置持久化 ───────────────────────────────────────
    def _apply_settings_to_ui(self):
        """用上次保存的打印设置预填控件。"""
        s = self._config.get_print_settings()
        name = s.get("printer", "")
        if name and self._printer_combo.findText(name) >= 0:
            self._printer_combo.setCurrentText(name)
        self._printer_name = self._printer_combo.currentText()

        mode = s.get("range_mode", "all")
        if mode == "current":
            self._range_current.setChecked(True)
        elif mode == "custom":
            self._range_custom.setChecked(True)
            self._range_edit.setText(s.get("range_text", ""))
        else:
            self._range_all.setChecked(True)

        try:
            self._copies_spin.setValue(int(s.get("copies", 1)))
        except (TypeError, ValueError):
            self._copies_spin.setValue(1)

        self._orient_combo.setCurrentText(
            "横向" if s.get("orientation") == "landscape" else "纵向")
        self._color_combo.setCurrentText(
            "黑白" if s.get("color") == "gray" else "彩色")

    def _save_settings(self):
        """把当前控件选择写入配置（仅提交成功时调用）。"""
        mode = ("current" if self._range_current.isChecked()
                else "custom" if self._range_custom.isChecked() else "all")
        printer = (self._printer_combo.currentText()
                   if self._printer_combo.currentText() not in ("（系统默认打印机）",)
                   else "")
        self._config.set_print_setting("printer", printer)
        self._config.set_print_setting("range_mode", mode)
        self._config.set_print_setting("range_text", self._range_edit.text())
        self._config.set_print_setting("copies", self._copies_spin.value())
        self._config.set_print_setting(
            "orientation",
            "landscape" if self._orient_combo.currentText() == "横向" else "portrait")
        self._config.set_print_setting(
            "color",
            "gray" if self._color_combo.currentText() == "黑白" else "color")

    # ── 页码解析 ───────────────────────────────────────
    def _parse_page_range(self, text):
        """把 '1-3,5' 解析成 0 基、去重、排序、已裁剪到 [0,total-1] 的索引列表。

        返回 (pages, has_error, invalid_tokens)：
        - pages: 合法页码对应的索引列表
        - has_error: 是否存在无法解析的非法片段（如 'abc'、'1-x'）
        - invalid_tokens: 被忽略的非法片段文本
        """
        total = self._total
        pages = set()
        invalid = []
        if not text or not text.strip():
            return [], False, invalid
        for part in text.split(','):
            part = part.strip()
            if not part:
                continue
            if '-' in part:
                a, b = part.split('-', 1)
                try:
                    lo, hi = int(a) - 1, int(b) - 1
                except ValueError:
                    invalid.append(part)
                    continue
                if lo > hi:
                    lo, hi = hi, lo
                for x in range(lo, hi + 1):
                    if 0 <= x < total:
                        pages.add(x)
            else:
                try:
                    x = int(part) - 1
                except ValueError:
                    invalid.append(part)
                    continue
                if 0 <= x < total:
                    pages.add(x)
        return sorted(pages), bool(invalid), invalid

    def _selected_pages(self):
        if self._range_current.isChecked():
            return [self._current] if 0 <= self._current < self._total else []
        if self._range_custom.isChecked():
            pages, _, _ = self._parse_page_range(self._range_edit.text())
            return pages
        return list(range(self._total))

    def _page_is_landscape(self, idx):
        """该 PDF 页本身是否为横向（用于决定是否需要旋转内容匹配所选纸张方向）。"""
        try:
            doc = self._renderer.doc
            if doc is None:
                return False
            r = doc[idx].rect
            return r.width > r.height
        except Exception:
            return False

    # ── 刷新（预览 + 汇总）─────────────────────────────
    def _refresh(self):
        self._update_preview()
        self._update_summary()

    def _update_summary(self):
        pages = self._selected_pages()
        copies = self._copies_spin.value()
        n = len(pages)
        if n == 0:
            self._summary_label.setText("无可打印页码")
            self._summary_label.setStyleSheet("color:#c0392b;font-weight:bold;")
            self._submit_btn.setEnabled(False)
        else:
            self._summary_label.setText("将打印 %d 页 × %d 份" % (n, copies))
            self._summary_label.setStyleSheet("color:#2c3e50;font-weight:bold;")
            self._submit_btn.setEnabled(True)

        # 自定义范围的非法输入提示
        msg = ""
        if self._range_custom.isChecked():
            text = self._range_edit.text().strip()
            if not text:
                msg = "请填写页码范围，例如 1-3,5"
            else:
                _, has_error, invalid = self._parse_page_range(text)
                if has_error:
                    msg = "已忽略无效项：%s" % ", ".join(invalid)
        self._range_warn_label.setText(msg)
        self._range_warn_label.setVisible(bool(msg))

    # ── 预览 ───────────────────────────────────────────
    def _clear_preview_widgets(self):
        while self._preview_flow.count():
            item = self._preview_flow.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _get_base_pixmap(self, idx):
        """第 idx 页的基础预览（纵向、彩色），优先复用临时文件缓存。"""
        if idx in self._preview_cache:
            path = self._preview_cache[idx]
            if os.path.exists(path):
                pm = QPixmap(path)
                if not pm.isNull():
                    return pm
        pm = self._renderer.render_page_pixmap(idx, scale=1.0)
        if pm is None or pm.isNull():
            return None
        fd, path = tempfile.mkstemp(suffix=".png", prefix="lakeview_preview_")
        os.close(fd)
        if pm.save(path):
            self._preview_cache[idx] = path
            self._temp_files.append(path)
        return pm

    def _make_paper_pixmap(self, pm, need_rotate, landscape_chosen, max_w):
        """把一页内容画到所选方向的「纸张」上（白底 + 等比居中），预览与打印同逻辑。"""
        ratio = 1.41421356  # A4 长宽比
        if landscape_chosen:
            pw, ph = int(max_w * ratio), int(max_w)
        else:
            pw, ph = int(max_w), int(max_w * ratio)
        paper = QPixmap(pw, ph)
        paper.fill(Qt.GlobalColor.white)
        if pm is None or pm.isNull():
            return paper
        src = pm
        if need_rotate:
            src = src.transformed(QTransform().rotate(90))
        scaled = src.scaled(pw, ph,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        p = QPainter(paper)
        p.drawPixmap((pw - scaled.width()) // 2,
                     (ph - scaled.height()) // 2, scaled)
        p.end()
        return paper

    def _update_preview(self):
        self._clear_preview_widgets()
        pages = self._selected_pages()
        if not pages or self._renderer is None:
            self._preview_flow.addWidget(QLabel("（无可预览页面）"))
            return
        landscape = (self._orient_combo.currentText() == "横向")
        gray = (self._color_combo.currentText() == "黑白")
        max_w = 200
        for idx in pages:
            base = self._get_base_pixmap(idx)
            if base is None:
                self._preview_flow.addWidget(
                    QLabel("第 %d 页：预览生成失败" % (idx + 1)))
                continue
            pm = base.copy()
            if gray:
                pm = _to_grayscale(pm)
            need_rotate = (landscape != self._page_is_landscape(idx))
            paper = self._make_paper_pixmap(pm, need_rotate, landscape, max_w)
            cell = QWidget()
            cell_layout = QVBoxLayout(cell)
            title = QLabel("第 %d 页" % (idx + 1))
            title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            img_label = QLabel()
            img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            img_label.setPixmap(paper)
            cell_layout.addWidget(title)
            cell_layout.addWidget(img_label)
            self._preview_flow.addWidget(cell)

    # ── 打印核心 ───────────────────────────────────────
    def _build_printer(self):
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        if self._printer_name and self._printer_name not in ("（系统默认打印机）",):
            printer.setPrinterName(self._printer_name)
        try:
            printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        except Exception:
            pass
        landscape = (self._orient_combo.currentText() == "横向")
        _apply_orientation(printer, landscape)
        printer.setColorMode(
            QPrinter.ColorMode.GrayScale
            if self._color_combo.currentText() == "黑白"
            else QPrinter.ColorMode.Color)
        printer.setCopyCount(self._copies_spin.value())
        return printer

    def _do_print(self, printer):
        """用 QPainter 把所选 PDF 页渲染到 printer。返回 True/False。"""
        doc = self._renderer.doc if self._renderer is not None else None
        if doc is None:
            return False
        pages = self._selected_pages()
        if not pages:
            return False
        gray = (self._color_combo.currentText() == "黑白")
        landscape = (self._orient_combo.currentText() == "横向")
        try:
            painter = QPainter(printer)
            if not painter.isActive():
                return False
            # PyQt6 的 pageRect() 必须传 Unit 参数，PyQt5 也接受；
            # 结果在 PyQt6 是 QRectF、PyQt5 是 QRect，统一转成 QRect 以兼容两版。
            _rect = printer.pageRect(QPrinter.Unit.DevicePixel)
            target = QRect(int(_rect.x()), int(_rect.y()),
                          int(_rect.width()), int(_rect.height()))
            for i, idx in enumerate(pages):
                if i > 0:
                    printer.newPage()
                page = doc[idx]
                zoom = float(printer.resolution()) / 72.0
                mat = fitz.Matrix(zoom, zoom)
                pix = page.get_pixmap(matrix=mat, alpha=False)
                img = QImage(pix.samples, pix.width, pix.height,
                             pix.stride, _rgb888()).copy()
                if gray:
                    img = img.convertToFormat(_grayscale_format())
                pm = QPixmap.fromImage(img)
                # 与预览一致：仅当「所选方向 ≠ 页面原生方向」时才旋转内容
                if landscape != self._page_is_landscape(idx):
                    pm = pm.transformed(QTransform().rotate(90))
                scaled = pm.scaled(target.size(),
                                   Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
                x = (target.width() - scaled.width()) // 2
                y = (target.height() - scaled.height()) // 2
                # 注意：scaled 是 QPixmap，必须用 drawPixmap；
                # drawImage 只接受 QImage，传 QPixmap 会在 PyQt6/PyQt5 下抛 TypeError，
                # 被外层 except 吞掉导致打印静默失败（"提交失败"）。
                painter.drawPixmap(QPoint(x, y), scaled)
            painter.end()
            return True
        except Exception as e:
            print("打印失败: %s" % e)
            return False

    def _on_submit(self):
        pages = self._selected_pages()
        if not pages:
            self._set_task_status("没有可打印的页码。")
            return
        printer = self._build_printer()
        if self._do_print(printer):
            self._show_parent_status(
                "已提交打印任务（%d 页 × %d 份）。" % (len(pages), self._copies_spin.value()))
            self.accept()
        else:
            self._set_task_status("提交失败：请检查打印机状态。")

    def _set_task_status(self, msg):
        """在对话框内底部状态标签显示任务结果（替代弹窗）。"""
        self._task_status_label.setText(msg)
        self._task_status_label.setVisible(bool(msg))

    def _show_parent_status(self, msg):
        """把结果回写到主窗口底部状态栏（打印对话框关闭后可见）。"""
        p = self.parent()
        try:
            if p is not None and hasattr(p, "_set_status"):
                p._set_status(msg)
                return
        except Exception:
            pass
        # 主窗口不可达时回退到对话框内状态标签
        self._set_task_status(msg)

    # ── 清理 ───────────────────────────────────────────
    def _cleanup_temp(self):
        for p in self._temp_files:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        self._temp_files = []
        self._preview_cache = {}

    def showEvent(self, event):
        super().showEvent(event)
        # 打开（显示）时才渲染预览，而非构造时
        if not self._preview_initialized:
            self._preview_initialized = True
            self._refresh()

    def accept(self):
        self._save_settings()
        self._cleanup_temp()
        super().accept()

    def reject(self):
        self._cleanup_temp()
        super().reject()
