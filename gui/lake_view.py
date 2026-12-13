#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lake View - PDF查看器主界面
基于PyMuPDF的高质量PDF文件查看
"""

import sys
import os
import ctypes
import traceback
import webbrowser

from gui._qt_compat import (
    QApplication, QMainWindow, QFileDialog, QMessageBox, QInputDialog,
    QSplitter, QMenuBar, QToolBar, QStatusBar, QTabWidget,
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox,
    QSpinBox, QGroupBox, QPushButton, QDialog, QProgressBar,
    QFormLayout, QDialogButtonBox,
    QScrollArea, QGraphicsView, QGraphicsScene, QGraphicsPixmapItem,
    QListWidget, QListWidgetItem, QSizePolicy, QStackedWidget, QMenu
)
from gui._qt_compat import (
    Qt, QThread, pyqtSignal, QTimer, QSettings, QSize, QRectF, QEvent, QT_VERSION,
    QThreadPool, QRunnable
)
from gui._qt_compat import (
    QIcon, QKeySequence, QPixmap, QFont, QColor, QAction, QPainter, QImage,
    QImageReader, QLinearGradient, QRect, QByteArray, QPen,
    QMouseEvent, QWheelEvent, QPalette, QPointF,
    QGuiApplication,  # 窗口默认尺寸按屏幕可用区域自适应时用
)

from gui._qt_compat import set_high_dpi
from gui._qt_compat import event_type_value, window_state_flag
from utils.qt_binding import qt_core as _qbind_core
QObject = _qbind_core.QObject

# Qt 延迟回调守卫（防 "wrapped C/C++ object ... has been deleted"）。
# 不可导入时退化为下方的最小兜底实现，保证调用点无需到处写 None 判断。
try:
    from utils import qt_safe
except Exception:  # pragma: no cover - 仅在 utils 缺失的裁剪环境下触发
    class _QtSafeFallback:
        """``utils.qt_safe`` 不可用时的最小兜底：只保留 RuntimeError 吞掉。"""

        @staticmethod
        def is_deleted(_obj):
            """无法判定，保守返回 False。"""
            return False

        @staticmethod
        def safe_call(owner, fn, *args):
            """调用 fn(*args)，吞掉 RuntimeError / 其余异常。"""
            if fn is None or not callable(fn):
                return False
            try:
                fn(*args)
                return True
            except Exception:
                return False

        @staticmethod
        def defer(delay_ms, owner, fn, *args):
            """退化为裸单次定时器（无 sip 守卫，但不会外抛异常）。"""
            def _run():
                try:
                    fn(*args)
                except Exception:
                    pass
            QTimer.singleShot(int(delay_ms), _run)
            return True

    qt_safe = _QtSafeFallback()

# GPU 加速用的 OpenGL 视口：Qt6 把 QOpenGLWidget 移到 QtOpenGLWidgets 模块，
# Qt5 仍在 QtWidgets。两者都取不到时置 None，GPU 加速会安全降级为 CPU 路径。
try:
    from utils.qt_binding import qt_module as _qt_module  # noqa: N814
    _ogl = _qt_module("OpenGLWidgets")
    # ⚠️ qt_module() 在该绑定下取不到模块时返回 **None**，此时 `.QOpenGLWidget`
    #    抛的是 **AttributeError**（不是 ImportError）。曾因只捕 ImportError，
    #    打包漏掉 QtOpenGLWidgets.pyd 时异常穿透 => 整个 gui.lake_view 导入失败
    #    => viewer.py 拿不到 _IMAGE_EXTS => 图片被误判为"不支持的文件格式"。
    _GLViewport = _ogl.QOpenGLWidget if _ogl is not None else None
except (ImportError, AttributeError):  # pragma: no cover - PyQt5 兜底
    try:
        from PyQt5.QtWidgets import QOpenGLWidget as _GLViewport  # noqa: N814
    except ImportError:
        _GLViewport = None  # type: ignore[assignment]

try:
    from .crash_dialog import (
        CrashDialog,
        install_crash_handler,
        set_main_window_ref,
        set_main_thread_app,
    )
    from .pdf_renderer import PDFRenderer
    from .markdown_renderer import MarkdownRenderer, TextRenderer
    from .slideshow import SlideshowController
except ImportError:
    from crash_dialog import (
        CrashDialog,
        install_crash_handler,
        set_main_window_ref,
        set_main_thread_app,
    )
    from pdf_renderer import PDFRenderer
    from markdown_renderer import MarkdownRenderer, TextRenderer
    from slideshow import SlideshowController

# 阅读模式批注（M 版特性）：导入失败时降级为 None，主窗口仍可正常查看文档。
try:
    from gui.annotation import (
        AnnotationLayer, AnnotationToolbar, ANNOTATION_COLORS)
except Exception:
    try:
        from annotation import (  # type: ignore[no-redef]
            AnnotationLayer, AnnotationToolbar, ANNOTATION_COLORS)
    except Exception:
        AnnotationLayer = None       # type: ignore[assignment]
        AnnotationToolbar = None     # type: ignore[assignment]
        ANNOTATION_COLORS = []       # type: ignore[assignment]

# 跨版本取「队列连接」枚举（Qt6 收进 ConnectionType，Qt5 挂在 Qt 顶层）
try:
    _QUEUED_CONNECTION = Qt.ConnectionType.QueuedConnection
except AttributeError:  # pragma: no cover - PyQt5 兜底
    _QUEUED_CONNECTION = Qt.QueuedConnection


# ── 文档类型扩展名（用于 doc_kind 判定与打开入口）────────────────────
_HTML_EXTS = {".html", ".htm", ".xhtml", ".mhtml"}
_TEXT_EXTS = {".txt"}
_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tiff", ".tif",
    ".webp", ".tga", ".svg", ".ico", ".xpm", ".jfif",
    ".pbm", ".pgm", ".ppm", ".wbmp",
    # HEIF/HEIC：Qt 原生不支持，由 gui.image_renderer 经 utils.image_decode
    # （Pillow + pillow_heif）解码；扩展名归入图片类，故打开时按图片查看。
    ".heic", ".heif",
}


_THUMB_SLOT_W = 116
_THUMB_SLOT_H = 96
_PLACEHOLDER_CACHE = {}
# 当前主题缓存：侧栏可能一次创建上千个缩略图卡片，避免每项都去查一次
# 系统主题（styleHints / 注册表）。主题切换时由 _apply_side_panel_theme 刷新。
_CURRENT_DARK_MODE = None

# 系统背景材质：默认 Acrylic（DWMSBT_TRANSIENTWINDOW=3）。
# 用户明确要求"能透出壁纸纹理的毛玻璃"；Mica(2) 高度模糊后趋近纯色，
# 实测浅色主题下采样结果恒为 #D3D3D3/纯白，纹理不可见。Acrylic 采样更直接。
# 想切回 Mica 只需把这里改成 2（无需改其他代码，probe/apply 都读这个值）。
_BACKDROP_TYPE = 3


def _current_theme_dark():
    """返回当前主题是否深色（带缓存，避免海量缩略图重复查询系统主题）。"""
    global _CURRENT_DARK_MODE
    if _CURRENT_DARK_MODE is None:
        _CURRENT_DARK_MODE = bool(_is_dark_mode())
    return _CURRENT_DARK_MODE


def _placeholder_pixmap(w, h, dark=None, failed=False):
    """返回共享的占位位图（按尺寸 + 主题缓存一次）。

    945 张图片目录会创建 945 个侧栏项；若每项都各自 new 一个 QPixmap 并用
    QPainter 描边，主线程要多做近千次位图分配。这里改为按尺寸共享同一张
    只读位图（QPixmap 隐式共享、写入时复制），大幅降低内存与创建耗时。
    缓存 key 加入深浅主题标记，避免系统切到浅色主题后仍复用深灰占位图。

    Args:
        w: 位图宽。
        h: 位图高。
        dark: 深色主题为 True；None 表示按当前系统主题。
        failed: True 表示「**确实拿不到**缩略图」（与「还在加载」区分），
            画一个对角叉，避免整排白块看起来像加载中。

    Returns:
        QPixmap: 占位位图（共享，只读）。
    """
    if dark is None:
        dark = _current_theme_dark()
    key = (w, h, bool(dark), bool(failed))
    pm = _PLACEHOLDER_CACHE.get(key)
    if pm is None:
        pm = QPixmap(w, h)
        if failed:
            pm.fill(QColor("#3a3a3a" if dark else "#e4e4e4"))
            try:
                p = QPainter(pm)
                pen = QPen(QColor("#6e6e6e" if dark else "#a8a8a8"))
                pen.setWidth(2)
                p.setPen(pen)
                m = max(6, min(w, h) // 6)
                p.drawLine(m, m, w - m, h - m)
                p.drawLine(w - m, m, m, h - m)
                p.end()
            except Exception:
                pass
        else:
            pm.fill(QColor("#2b2b2b" if dark else "#f5f5f5"))
            try:
                p = QPainter(pm)
                p.setPen(QColor("#3a3a3a" if dark else "#d0d0d0"))
                p.drawRect(0, 0, w - 1, h - 1)
                p.end()
            except Exception:
                pass
        _PLACEHOLDER_CACHE[key] = pm
    return pm


def _decode_thumbnail(path, max_w=232, max_h=192):
    """把图片**按目标尺寸缩放解码**为小 QImage，返回 None 表示失败。

    关键：绝不使用 ``QImage.load(path)`` 全尺寸解码。相机原图常见
    4000×3000~6000×4000，单张解码后 RGBA 即 ~48~96MB；首屏几十张就是
    数 GB 内存并长时间阻塞主线程（表现为「左侧栏一片空白、连文件名都
    画不出来」）。QImageReader.setScaledSize 让解码器直接产出 232×192 的
    小图，耗时与内存都降低两个数量级，且跨线程传输 QImage 安全。

    兜底链（任一环节失败自动降级，全部失败才返回 None）：
        1. ``QImageReader`` + ``setScaledSize``（首选，缩放解码，最省内存）；
        2. ``QImageReader`` 原尺寸读入后自己缩放（部分解码器不支持缩放输出）；
        3. ``utils.image_decode.load_qimage``（Qt 原生 + Pillow/HEIF 兜底），
           覆盖 HEIC/HEIF/AVIF 与缺 imageformats 插件的打包环境。
    """
    if not path:
        return None
    # ① 首选：QImageReader 缩放解码
    try:
        reader = QImageReader(path)
        reader.setAutoTransform(True)   # 尊重照片 EXIF 方向
        src = reader.size()
        if src.isValid() and src.width() > 0 and src.height() > 0:
            ratio = min(max_w / float(src.width()), max_h / float(src.height()), 1.0)
            tw = max(1, int(src.width() * ratio))
            th = max(1, int(src.height() * ratio))
        else:
            tw, th = max_w, max_h
        reader.setScaledSize(QSize(tw, th))
        img = reader.read()
        if img is not None and not img.isNull():
            return img
    except Exception:
        pass
    # ② 兜底：原尺寸读入后自行缩放
    try:
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        img = reader.read()
        if img is not None and not img.isNull():
            if img.width() > max_w or img.height() > max_h:
                img = img.scaled(max_w, max_h,
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            return img
    except Exception:
        pass
    # ③ 兜底：统一解码入口（Qt 原生 + Pillow/HEIF）
    try:
        from utils import image_decode as _image_decode  # type: ignore
        img = _image_decode.load_qimage(path)
        if img is not None and not img.isNull():
            if img.width() > max_w or img.height() > max_h:
                img = img.scaled(max_w, max_h,
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            return img
    except Exception:
        pass
    return None


def _diag_trace(tag):
    """诊断日志：记录 image/缩略图路径的关键异常（如"已删除对象"）到临时文件，
    供真机复现定位。windowed 模式下 stdout 可能为 None，故写文件而非 print。"""
    try:
        import tempfile
        _p = os.path.join(tempfile.gettempdir(), "lakeview_trace.log")
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write("[%s] %s\n" % (tag, traceback.format_exc()))
    except Exception:
        pass


def _classify_doc_kind(file_path):
    """按扩展名判定文档类型：pdf / markdown / text / html / image / None。"""
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".md":
        return "markdown"
    if ext in _TEXT_EXTS:
        return "text"
    if ext in _HTML_EXTS:
        return "html"
    if ext in _IMAGE_EXTS:
        return "image"
    return None


def _build_side_panel_stylesheet(dark=True, translucent=False):
    """按系统深浅主题生成左侧栏样式。

    Args:
        dark: True 用原有深色配色；False 用浅色配色。
        translucent: True 时背景改用半透明 rgba（云母生效时使用），文字颜色
            仍保持当前主题的高对比前景色——**绝不允许出现「半透明背景 + 同色
            文字」导致内容不可读**。

    Returns:
        ``(nav_panel_css, page_list_css)`` 二元组。集中在一处生成，构造时
        与主题切换时都调用它，避免两套颜色在代码里各写一份而漂移。
    """
    if dark:
        panel = "#2b2b2b"
        palette = {
            "list_bg": "#2d2d30", "text": "#cccccc", "hover": "#3e3e42",
            "sb_bg": "#2d2d30", "handle": "#5a5a5a",
            "handle_hover": "#6a6a6a",
        }
        if translucent:
            panel = "rgba(32,32,32,70)"
            palette["list_bg"] = "rgba(32,32,32,64)"
            palette["sb_bg"] = "rgba(32,32,32,64)"
            palette["hover"] = "rgba(96,96,96,90)"
    else:
        panel = "#f3f3f3"
        palette = {
            "list_bg": "#ffffff", "text": "#222222", "hover": "#e6e6e6",
            "sb_bg": "#ffffff", "handle": "#c0c0c0",
            "handle_hover": "#a0a0a0",
        }
        if translucent:
            panel = "rgba(248,248,248,70)"
            palette["list_bg"] = "rgba(248,248,248,64)"
            palette["sb_bg"] = "rgba(248,248,248,64)"
            palette["hover"] = "rgba(200,200,200,90)"
    nav_css = "QWidget#nav_panel { background-color: %s; }" % panel
    list_css = """
        QListWidget#page_list {
            background-color: %(list_bg)s;
            border: none;
            color: %(text)s;
            font-size: 12px;
            min-height: 200px;
            outline: none;
        }
        QListWidget#page_list::item {
            background-color: transparent; padding: 0; margin: 0;
            border: none; outline: none;
        }
        QListWidget#page_list::item:hover { background-color: %(hover)s; }
        QListWidget#page_list::item:selected {
            background-color: transparent; border: none;
        }
        QListWidget#page_list QScrollBar:vertical {
            background-color: %(sb_bg)s; width: 8px; padding: 0;
        }
        QListWidget#page_list QScrollBar::handle:vertical {
            background-color: %(handle)s; border-radius: 4px; min-height: 20px;
        }
        QListWidget#page_list QScrollBar::handle:vertical:hover {
            background-color: %(handle_hover)s;
        }
        QListWidget#page_list QScrollBar::add-line:vertical,
        QListWidget#page_list QScrollBar::sub-line:vertical {
            background: none; height: 0;
        }
        QListWidget#page_list QScrollBar::add-page:vertical,
        QListWidget#page_list QScrollBar::sub-page:vertical {
            background: none;
        }
        QListWidget#page_list QScrollBar:horizontal {
            background-color: %(sb_bg)s; height: 8px; padding: 0;
        }
        QListWidget#page_list QScrollBar::handle:horizontal {
            background-color: %(handle)s; border-radius: 4px; min-width: 20px;
        }
        QListWidget#page_list QScrollBar::handle:horizontal:hover {
            background-color: %(handle_hover)s;
        }
        QListWidget#page_list QScrollBar::add-line:horizontal,
        QListWidget#page_list QScrollBar::sub-line:horizontal {
            background: none; width: 0;
        }
        QListWidget#page_list QScrollBar::add-page:horizontal,
        QListWidget#page_list QScrollBar::sub-page:horizontal {
            background: none;
        }
    """ % palette
    return (nav_css, list_css)


def _theme_event_values():
    """主题变化相关事件值集合（跨 Qt 版本）。

    Qt 6.5+ 有 ``QStyleHints.colorSchemeChanged`` 信号；但 Qt 6.11 的 PyQt6
    绑定**未暴露** ``QEvent.Type.ThemeChange``（原生值 210），因此
    ``changeEvent`` 兜底还需要覆盖 ``ApplicationPaletteChange`` /
    ``PaletteChange`` / ``StyleChange`` 与原生数值 210。
    """
    holder = getattr(QEvent, "Type", QEvent)
    values = {210}
    for name in ("ThemeChange", "ApplicationPaletteChange",
                 "PaletteChange", "StyleChange"):
        value = getattr(holder, name, None)
        if value is not None:
            try:
                values.add(int(value))
            except (TypeError, ValueError):
                pass
    return values


_THEME_EVENT_VALUES = _theme_event_values()

# 窗口最大化状态变化事件（跨 Qt 版本取值；取不到时为 -1 = 永不触发）
_WINDOW_STATE_CHANGE_VALUE = event_type_value("WindowStateChange")


def _thumb_item_apply_theme(widget, dark):
    """把深浅主题应用到侧栏缩略图卡片（槽底色 + 页码/文件名文字色）。"""
    if widget is None:
        return
    slot = "#1e1e1e" if dark else "#efefef"
    text = "#bdbdbd" if dark else "#333333"
    try:
        thumb = getattr(widget, "_thumb", None)
        if thumb is not None:
            thumb.setStyleSheet("background-color: %s; border: none;" % slot)
    except RuntimeError:
        return
    label = getattr(widget, "_num", None)
    font_size = "11px"
    if label is None:
        label = getattr(widget, "_name", None)
        font_size = "10px"
    if label is not None:
        try:
            label.setStyleSheet(
                "color: %s; font-size: %s; background: transparent; border: none;"
                % (text, font_size))
        except RuntimeError:
            return
    draw = getattr(widget, "_draw_placeholder", None)
    if callable(draw):
        try:
            draw()
        except RuntimeError:
            pass


class ThumbnailThread(QThread):
    """后台线程生成缩略图"""
    thumbnail_ready = pyqtSignal(int, QIcon)
    
    def __init__(self, image_data, page_index):
        super().__init__()
        self.image_data = image_data
        self.page_index = page_index
    
    def run(self):
        """在后台生成缩略图"""
        try:
            pixmap = QPixmap()
            if pixmap.loadFromData(self.image_data):
                image = pixmap.toImage()
                if image.format() != QImage.Format.Format_RGB32:
                    image = image.convertToFormat(QImage.Format.Format_RGB32)
                pixmap = QPixmap.fromImage(image)
                
                thumb = pixmap.scaled(120, 160, Qt.AspectRatioMode.KeepAspectRatio, 
                                    Qt.TransformationMode.SmoothTransformation)
                icon = QIcon(thumb)
                print(f"缩略图生成成功: 第 {self.page_index + 1} 页")
                self.thumbnail_ready.emit(self.page_index, icon)
            else:
                print(f"缩略图加载失败: 第 {self.page_index + 1} 页")
        except Exception as e:
            print(f"缩略图生成失败: 第 {self.page_index + 1} 页, 错误: {e}")


class _PageImageSaveWorker(QThread):
    """后台线程：把指定 PDF 页按倍率渲染并保存为图片。

    把 1500 DPI 级别的高分辨率渲染 + 编码放到后台执行，避免阻塞 UI 事件循环
    导致 Windows 把程序标记为「未响应」。线程内自行 fitz.open 独立文档，不与主线程
    持有的 pdf_renderer.doc 共享，规避跨线程访问 Document 的竞争。

    注意：本类必须位于模块顶层（不能插在 LakeViewViewer 类体中间，
    否则会截断该类，使其后的方法全部被并入本类）。
    """
    saved = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, pdf_path, page_index, scale, save_path, is_jpeg, parent=None):
        super().__init__(parent)
        self.pdf_path = pdf_path
        self.page_index = page_index
        self.scale = scale
        self.save_path = save_path
        self.is_jpeg = is_jpeg

    def run(self):
        """渲染 + 编码（非 GUI 线程）。

        QImage / QImageWriter 在非 GUI 线程可用；关键是 ``pix.samples`` 属于
        fitz 的 Pixmap，必须在 ``doc.close()`` 之前用 ``.copy()`` 把像素复制成
        独立 QImage。任何异常都只通过 ``failed`` 信号回传，绝不向线程外抛出。
        """
        import fitz
        doc = None
        try:
            try:
                doc = fitz.open(self.pdf_path)
            except Exception as e:
                self.failed.emit(f"保存失败：无法打开文件 {self.pdf_path}（{e}）")
                return
            if not (0 <= self.page_index < doc.page_count):
                self.failed.emit("保存失败：页码超出范围。")
                return
            page = doc[self.page_index]
            # 高倍率渲染可能内存不足；先试 1500，失败回退 500（与原逻辑一致）
            img = None
            last_err = None
            for sc in (self.scale, 500 / 72.0):
                pix = None
                try:
                    mat = fitz.Matrix(sc, sc)
                    pix = page.get_pixmap(matrix=mat, alpha=False)
                    candidate = QImage(
                        pix.samples, pix.width, pix.height, pix.stride,
                        QImage.Format.Format_RGB888).copy()
                    if candidate.isNull():
                        raise RuntimeError("QImage 构造失败")
                    img = candidate
                    break
                except Exception as e:  # 超大页渲染失败，尝试更低倍率
                    last_err = e
                    img = None
                finally:
                    # 尽快释放高分辨率渲染缓冲，降低大页内存峰值
                    pix = None
            if img is None:
                self.failed.emit(f"保存失败：渲染当前页为图片时出错（{last_err}）")
                return
            if self.is_jpeg:
                # JPEG 不支持透明通道，转成标准 RGB 再编码
                img = img.convertToFormat(QImage.Format.Format_RGB888)
                ok = img.save(self.save_path, "JPEG", 92)
            else:
                ok = img.save(self.save_path, "PNG")
            if ok:
                self.saved.emit(f"当前页已保存为图片：{self.save_path}")
            else:
                self.failed.emit(f"保存失败：无法写入文件 {self.save_path}")
        except Exception as e:
            try:
                self.failed.emit(f"保存失败：{e}")
            except Exception:
                pass
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass


def parent_of(widget) -> str:
    """诊断用：当前进程的可见顶层窗口数量与类型（判断是否叠了多个）。"""
    try:
        from PySide6.QtWidgets import QApplication as _App
        tops = [w for w in _App.topLevelWidgets() if w.isVisible()]
        return "%d个顶层:%s" % (len(tops), ",".join(type(w).__name__ for w in tops[:4]))
    except Exception:  # noqa: BLE001 - PyQt5 环境或调用过早
        try:
            from PyQt5.QtWidgets import QApplication as _App5
            tops = [w for w in _App5.topLevelWidgets() if w.isVisible()]
            return "%d个顶层:%s" % (len(tops), ",".join(type(w).__name__ for w in tops[:4]))
        except Exception:
            return "未知"


def _trace(msg: str) -> None:
    """界面诊断日志：写 ``~/.lake_view/ui_trace.log``（安装目录在 Program Files
    不可写，必须落用户目录）。带时间戳与 PID，便于对多次启动的窗口排序。

    只在排查「两个设置窗口」这类重入问题时用，量很小（每次操作一行）。
    """
    try:
        import datetime as _dt
        import os as _os
        folder = _os.path.join(_os.path.expanduser("~"), ".lake_view")
        _os.makedirs(folder, exist_ok=True)
        path = _os.path.join(folder, "ui_trace.log")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s [%d] %s\n" % (
                _dt.datetime.now().strftime("%H:%M:%S.%f")[:-3],
                _os.getpid(), msg))
    except Exception:  # noqa: BLE001 - 诊断日志绝不能影响界面
        pass


def _system_langpack_code() -> str:
    """Windows 系统 UI 语言 → 语言包代码（BCP-47）。

    为什么不用 QLocale：程序启动时把进程默认区域**强制成 zh_CN**（历史决定，
    源码里 QLocale.setDefault(...Chinese, China)），所以 QLocale 读不到用户真实
    系统语言。这里直接问 Windows，GetUserDefaultUILanguage 返回的是用户界面
    语言 LANGID（2052 简中 / 1028 繁中 / 1033 en-US / 2057 en-GB）。
    """
    try:
        import ctypes
        langid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage()) & 0xFFFF
    except Exception:  # noqa: BLE001
        return ""
    return {
        0x0804: "zh-CN",
        0x0404: "zh-TW",
        0x0C04: "zh-HK",
        0x0409: "en-US",
        0x0809: "en-GB",
    }.get(langid, "")


class LakeViewViewer(QMainWindow):
    """Lake View主窗口"""

    # 启动时 GPU 能力探测在工作线程完成，用信号把结果排队回主线程再应用
    # （跨线程直接改控件 / 直接建 QTimer 都不安全）。
    gpu_caps_ready = pyqtSignal(object)

    MIN_ZOOM_DISPLAY = 10
    MAX_ZOOM_DISPLAY = 100
    MIN_ZOOM_ACTUAL = 75
    MAX_ZOOM_ACTUAL = 500

    # "指定放大倍率"对话框允许输入的真实百分比区间（100% = 页面原始尺寸）
    MIN_ZOOM_PERCENT = 25
    MAX_ZOOM_PERCENT = 400
    
    @staticmethod
    def display_to_actual(display_zoom):
        """将显示倍率转换为实际倍率"""
        return LakeViewViewer.MIN_ZOOM_ACTUAL + (display_zoom - LakeViewViewer.MIN_ZOOM_DISPLAY) * \
               (LakeViewViewer.MAX_ZOOM_ACTUAL - LakeViewViewer.MIN_ZOOM_ACTUAL) / \
               (LakeViewViewer.MAX_ZOOM_DISPLAY - LakeViewViewer.MIN_ZOOM_DISPLAY)
    
    @staticmethod
    def actual_to_display(actual_zoom):
        """将实际倍率转换为显示倍率"""
        return LakeViewViewer.MIN_ZOOM_DISPLAY + (actual_zoom - LakeViewViewer.MIN_ZOOM_ACTUAL) * \
               (LakeViewViewer.MAX_ZOOM_DISPLAY - LakeViewViewer.MIN_ZOOM_DISPLAY) / \
               (LakeViewViewer.MAX_ZOOM_ACTUAL - LakeViewViewer.MIN_ZOOM_ACTUAL)
    
    def __init__(self, defer_show=False):
        super().__init__()
        # 启动画面场景下为 True：主窗口延迟到 splash 关闭后再显示（避免主窗口先弹）
        self._defer_show = bool(defer_show)
        # 主窗口是否已在 splash 之后亮出（被 splash 盖住、获取真实视口用），防重复 reveal
        self._reveal_done = False

        # 文件状态
        self.current_file = None
        self.current_page = 0
        self.total_pages = 0
        self.current_doc_kind = "pdf"   # 当前文档类型：pdf / markdown
        self.current_zoom = 100
        # 渲染器上报的真实缩放百分比（100% = 页面原始尺寸），用于状态栏显示
        self.current_zoom_percent = None
        self.nav_panel_visible = True
        self.auto_fit_on_resize = True
        self.zoom_enabled = True     # 全局缩放开关（菜单「缩放模式」控制）
        # ── GPU 加速 / 云母（默认全部关闭，构造后由 apply_gpu_acceleration 应用）──
        self._gpu_enabled = False            # GPU 渲染是否真正生效（含回滚后的权威状态）
        self._gpu_viewport_installed = False  # 文档/图片视图是否已换成 GL 视口
        self._gpu_mica_active = False        # 云母是否已成功应用
        self._mica_backdrop = None           # gui.mica_backdrop.MicaBackdrop 实例
        self._mica_style_backup = {}         # 云母前的样式/属性备份（用于恢复）
        # ── 模糊透明（云母材质）效果：与「GPU 加速」**相互独立** ──
        # 抑制标志：_rollback_mica_surface() / _recreate_for_mica() 内部会
        # hide→show，而 show 会触发 showEvent → _apply_mica_after_show()；
        # 若不抑制，刚回滚的材质会被立刻又挂回来（死循环 / 状态错乱）。
        self._suppress_mica_reapply = False
        # 窗口最大化状态跟踪（用于「最大化 → 还原」时恢复材质）
        self._was_maximized = False
        # 窗口状态变化处理的重入保护：_recreate_for_mica() 内部会
        # setWindowState()，那又会产生一次 WindowStateChange → 必须挡住。
        self._in_window_state_change = False
        # ── 云母「alpha 表面」（必须在 show() **之前**申请，真机探针 V5 结论）──
        self._mica_surface_prepared = False  # translucent/palette/central 是否已预置
        self._mica_surface_shown = False     # 窗口是否已按「预置后的表面」显示过
        self._mica_surface_backup = {}       # 预置前的原始属性/样式（回滚用）
        self._last_gpu_caps = None           # 最近一次能力快照（show 后挂 DWM 用）
        # 启动期异步探测状态：探测回来（或超时）之前一律保持 CPU 路径
        self._gpu_probe_pending = False      # 是否还有一次探测在等结果
        self._gpu_probe_seq = 0              # 探测序号（超时回调据此判断是否过期）
        self._gpu_probe_done = False         # 探测是否已结束（含超时）
        self._gpu_probe_signal_linked = False  # 信号是否已连到槽（只连一次）

        # 阅读模式批注（仅 PDF 可用，数据只存内存、跨页保留）
        self.annotation_layer = None
        self.annotation_toolbar = None
        self.annotation_active = False
        self._annotation_viewport = None
        # 每个 PDFGraphicsView 独立一个批注层：多标签页之间笔画互不串扰
        self._annotation_layers = {}
        # 左侧栏主题（None = 尚未应用过）
        self._side_panel_dark = None
        # 保存图片后台线程：列表持有强引用，直到 finished 才释放
        self._save_worker = None
        self._save_workers = []
        self._settings_dialog = None

        # UI组件
        self.page_list = None
        self.nav_panel = None
        self.main_splitter = None
        self.nav_panel_visible = True
        
        # 缩略图预读服务（Phase 2：独立子进程，懒启动）
        self._thumb_service = None
        self._doc_id_counter = 1
        self._current_doc_id = 0
        self._slideshow_mode = False
        
        # 标签页管理
        self.tabs = {}
        # 每个标签页持有独立的 PDFRenderer 实例，按标签页内容控件(稳定身份)映射，
        # 避免按索引存储因关闭/移动标签导致错位（这是"切换标签页左侧页不更新"的根因）
        self._tab_renderers = {}
        
        # 缩略图生成线程池
        self.thumbnail_threads = []

        # PPT 式放映控制器（在 _setup_ui() 之后创建，需要用到已建好的控件）
        self.slideshow = None
        
        from utils.config import AppConfig
        self.config = AppConfig()
        # 「窗口变化时自动调整页面大小」由设置对话框与查看菜单双向同步，
        # 启动初值以配置为准（此处覆盖上面的硬编码默认值）
        self.auto_fit_on_resize = bool(self.config.is_auto_fit_on_resize())

        # 设置窗口基本属性
        self.setWindowTitle("Lake View")
        
        # ── 初始窗口尺寸（依据 Qt 官方 High DPI 文档 + 窗口几何规范）──────
        # 1) Qt 6 默认 **Per-Monitor DPI Awareness V2**，会按系统缩放自动把逻辑
        #    像素换算成设备像素（本机 125% → DPR 1.25）。所以**代码里一律用
        #    逻辑像素**，绝不能自己再乘 devicePixelRatio，否则会双重缩放。
        # 2) 尺寸取「设计值」与「屏幕可用区域」的**较小者**。
        #    QScreen.availableGeometry() 已扣除任务栏等系统保留区，是官方
        #    推荐的可视区域来源（不要用 geometry() 或物理分辨率）。
        # 3) ⚠️ **最小尺寸同样不得超出可用区域**：官方窗口几何规范明确
        #    「不能继续用超过可用区的旧最小值撑大窗口」。本机可用区仅
        #    1536x816，旧的 min 940x700 配上设计高 860 会把窗口顶出屏幕，
        #    表现就是「窗口缩放有问题」。
        # 4) 不用 88% 这类比例魔法：按设计值铺开，只有放不下时才收敛。
        # 设计值（逻辑像素）：1150x760。1280 宽在本机 1536 可用区上占 83%，
        # 看起来"顶满屏幕"（用户反馈"窗口适应有点大了"）；1000x700 又偏小。
        # 1150x760 → 物理 1437x950，约占 71%，阅读面积充足且留白舒服。
        _DESIGN_W, _DESIGN_H = 1150, 760
        _MIN_W, _MIN_H = 900, 640
        # resize() 设的是**客户区**尺寸，实际外框还要加上标题栏与边框，
        # 因此可用区要留一点余量，否则窗口会紧贴任务栏边缘被裁。
        _FRAME = 24
        _avail = None
        try:
            _scr = QGuiApplication.primaryScreen()
            if _scr is not None:
                _avail = _scr.availableGeometry()
        except Exception:  # noqa: BLE001 - 取不到就退回设计值
            _avail = None
        if _avail is not None and _avail.width() > 0 and _avail.height() > 0:
            _aw, _ah = _avail.width(), _avail.height()
            _usable_w, _usable_h = max(320, _aw - _FRAME), max(240, _ah - _FRAME)
            _min_w, _min_h = min(_MIN_W, _usable_w), min(_MIN_H, _usable_h)
            self.setMinimumSize(_min_w, _min_h)
            self.resize(max(_min_w, min(_DESIGN_W, _usable_w)),
                        max(_min_h, min(_DESIGN_H, _usable_h)))
        else:
            self.setMinimumSize(_MIN_W, _MIN_H)
            self.resize(_DESIGN_W, _DESIGN_H)
        
        # 设置窗口图标
        self._setup_app_icon()
        # 平板 / 多屏支持：监听屏幕方向与几何变化（竖屏自动收起侧栏、
        # 翻转后自动恢复并重新适应页面）
        self._init_orientation_watch()
        # 触摸设备（平板）支持：显式接受触摸事件，否则触摸点击不会被派发
        try:
            self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
        except Exception:
            pass
        # 窗口级 AUMID 在窗口真正显示后再设置（见 _reveal_behind_splash /
        # _reveal_deferred_window）：__init__ 阶段 HWND 尚未完全就绪，
        # 过早设置会导致真机 apply_window_aumid ok=False。

        # 设置Windows系统的AppUserModelID（须与 viewer.py 中启动时设置的一致，
        # 否则任务栏分组/跳转列表会按不同 ID 分裂，图标也可能错位）
        if sys.platform == 'win32':
            try:
                import ctypes
                myappid = 'lakeview.viewer.1'
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
            except AttributeError:
                pass
        
        # 先设置UI
        self._setup_ui()
        # 构造时按系统主题应用一次左侧栏配色，并监听后续主题切换
        self._init_side_panel_theme()

        # 放映控制器依赖 _setup_ui() 建好的控件，因此放在其后创建
        try:
            self.slideshow = SlideshowController(self, self.config)
        except Exception as e:
            print(f"初始化放映控制器失败: {e}")
            self.slideshow = None
        # 放映子进程句柄：用于防止重复拉起 + 退出时清理孤儿进程
        self._slideshow_proc = None

        self._update_menu_states()

        # 初始化右下角缩放说明（文案随模式更新，见 _update_zoom_hint）
        self._update_zoom_hint()

        # 启动画面场景下，主窗口先在后台就绪、暂不显示；
        # 待首屏渲染完成（_close_startup_splash）才居中并显示，实现"先启动画面→后主窗口"
        if not self._defer_show:
            # 确保窗口在屏幕中央
            self._defer(100, self._center_window)
            # 云母的 alpha 表面必须在 show() **之前**申请：Qt 只在创建原生窗口
            # 时把 WA_TranslucentBackground 传给平台层，show 之后再设无效
            # （真机探针 V1–V4 全在 show 后设置，云母始终透不出来；V5 前置才透出）
            self._prepare_mica_surface_if_eligible()
            # 显示窗口
            self.show()
            QApplication.processEvents()
            # HWND 已就绪：写窗口级 AUMID + WM_SETICON（任务栏图标兜底）
            self._apply_window_aumid()

    def _defer(self, delay_ms, fn, *args):
        """登记一个「绑定本窗口生命周期」的单次延迟调用。

        为什么不用裸 ``QTimer.singleShot(delay, lambda: self.xxx())``：
        定时器不随窗口销毁而取消，窗口/标签页在这段时间内被关闭后回调仍会
        触发，访问已删除的 C++ 对象 → ``RuntimeError: wrapped C/C++ object
        ... has been deleted``。这里统一走 ``utils.qt_safe.defer``：触发时先
        用 ``sip.isdeleted(self)`` 判定，已销毁则静默跳过。

        Args:
            delay_ms: 延迟毫秒数。
            fn: 待调用对象（通常是 ``self`` 或某个子控件的方法）。
            *args: 传给 ``fn`` 的位置参数。
        """
        try:
            from utils.qt_safe import defer as _qt_defer
        except Exception:  # utils 不可导入时退回旧行为（至少不丢功能）
            QTimer.singleShot(int(delay_ms), lambda: fn(*args))
            return
        _qt_defer(int(delay_ms), self, fn, *args)

    def _setup_app_icon(self):
        """设置应用图标（任务栏 / 任务管理器 / 标题栏）

        关键：图标必须从**保留全部尺寸**的来源加载（见 _load_app_icon 说明）。
        同时设置 QApplication.setWindowIcon()（任务栏/任务管理器分组生效）
        与窗口图标（标题栏生效），两者都要设。
        """
        try:
            icon = _load_app_icon()
            if icon is None or icon.isNull():
                return False

            # 应用级图标 → 任务栏 / 任务管理器分组统一生效
            app = QApplication.instance()
            if app is not None:
                app.setWindowIcon(icon)
            # 窗口级图标 → 标题栏生效
            self.setWindowIcon(icon)
            self._app_icon = icon
            return True
        except Exception as e:
            print(f"设置图标失败: {e}")
            return False
    
    def _center_window(self):
        """将窗口居中显示"""
        screen = QApplication.primaryScreen().availableGeometry()
        frame = self.frameGeometry()
        frame.moveCenter(screen.center())
        self.move(frame.topLeft())
    
    def _init_orientation_watch(self):
        """安装屏幕方向/几何变化监听（平板竖屏与翻转自适应）。

        实现在模块级 :func:`_install_orientation_watch`（置于文件末尾，避免把
        大量布局自适应逻辑塞进主窗口类）。
        """
        try:
            _install_orientation_watch(self)
        except Exception as e:
            print(f"安装屏幕方向监听失败: {e}")

    def _page_list_allowed(self):
        """当前文档是否允许出现左侧栏：仅 PDF（页码）与图片（同文件夹图片）。

        所有侧栏显示 / 菜单开关路径都必须经此统一判定，避免切换标签、开始页
        返回、方向恢复、放映退出等旁路把 Markdown / TXT / HTML 的侧栏唤出。
        """
        if not getattr(self, "current_file", None):
            return False
        return getattr(self, "current_doc_kind", "pdf") in ("pdf", "image")

    def _update_menu_states(self):
        """更新菜单状态"""
        has_file = self.current_file is not None
        kind = getattr(self, "current_doc_kind", "pdf")
        # 仅 PDF 支持放映 / 放映设置 / 打印 / 将当前页保存为图片
        only_pdf = kind == "pdf"
        # 翻页（首页/上一页/下一页/尾页）：PDF 与图片**同文件夹逐张**都支持，
        # 因此与 PgUp/PgDn 的可用范围保持一致（图片模式不再置灰）。
        page_nav_ok = kind in ("pdf", "image")
        # 侧栏仅在 PDF（页码缩略图）与图片（同文件夹图片）下有内容可用
        has_page_list = self._page_list_allowed()

        if hasattr(self, 'first_page_action'):
            self.first_page_action.setEnabled(has_file and page_nav_ok)
            self.prev_page_action.setEnabled(has_file and page_nav_ok)
            self.next_page_action.setEnabled(has_file and page_nav_ok)
            self.last_page_action.setEnabled(has_file and page_nav_ok)
            self.goto_page_action.setEnabled(has_file and page_nav_ok)
            self.zoom_in_action.setEnabled(has_file and self.zoom_enabled)
            self.zoom_out_action.setEnabled(has_file and self.zoom_enabled)
            self.zoom_custom_action.setEnabled(has_file and self.zoom_enabled)
            self.fit_to_window_action.setEnabled(has_file)
            self.interaction_hand_action.setEnabled(has_file)
            self.interaction_select_action.setEnabled(has_file)
        if hasattr(self, 'zoom_reset_action'):
            self.zoom_reset_action.setEnabled(has_file and self.zoom_enabled)
        if hasattr(self, 'slideshow_action'):
            self.slideshow_action.setEnabled(has_file and only_pdf)
        # 放映设置同样仅对 PDF 有意义，其余类型一并置灰
        if hasattr(self, 'slideshow_settings_action'):
            self.slideshow_settings_action.setEnabled(has_file and only_pdf)
        # C 版（PyQt5 / 旧系统）始终禁用放映，覆盖“打开文件后由 has_file 重新启用”的路径
        if QT_VERSION == 5 and hasattr(self, 'slideshow_action'):
            self.slideshow_action.setEnabled(False)
            self.slideshow_settings_action.setEnabled(False)
        # “将当前页保存为图片”仅 PDF 可用
        if hasattr(self, 'save_page_image_action'):
            self.save_page_image_action.setEnabled(has_file and only_pdf)
        if QT_VERSION == 5 and hasattr(self, 'save_page_image_action'):
            self.save_page_image_action.setEnabled(False)
        # 打印仅 PDF 可用
        if hasattr(self, 'print_action'):
            self.print_action.setEnabled(has_file and only_pdf)
        if QT_VERSION == 5 and hasattr(self, 'print_action'):
            self.print_action.setEnabled(False)
        # 阅读模式批注仅 PDF 可用；切到非 PDF 文档时自动退出批注模式
        if hasattr(self, 'annotation_action'):
            self.annotation_action.setEnabled(has_file and only_pdf
                                              and AnnotationLayer is not None)
        if (getattr(self, 'annotation_active', False)
                and not (has_file and only_pdf)):
            self._set_annotation_active(False)
        # 侧栏开关仅 PDF / 图片可用；Markdown / TXT / HTML 下置灰，
        # 同时由 _update_page_list 隐藏侧栏，不再列出同文件夹文件。
        if hasattr(self, 'toggle_page_list_action'):
            self.toggle_page_list_action.setEnabled(has_page_list)
    
    def _zoom_text(self):
        """状态栏用的缩放文案：优先显示渲染器上报的真实百分比"""
        if self.current_zoom_percent:
            return "%d%%" % int(round(self.current_zoom_percent))
        return "%d%%" % int(round(self.current_zoom))

    def _update_status_bar(self):
        """更新状态栏（同时把批注层同步到当前页 / 当前标签页渲染器）。"""
        # 所有翻页、跳转、切标签页路径都会调本方法，作为批注同步的唯一钩子
        self._sync_annotation_page()
        if hasattr(self, 'status_label'):
            if self.current_file:
                file_name = os.path.basename(self.current_file) if self.current_file else '未命名'
                self.status_label.setText(f"已打开: {file_name} | 缩放: {self._zoom_text()} | 页码: {self.current_page + 1}/{self.total_pages}")
            else:
                self.status_label.setText("就绪")
    
    def _set_status(self, message):
        """设置状态栏消息"""
        if hasattr(self, 'status_label'):
            if self.current_file:
                file_name = os.path.basename(self.current_file) if self.current_file else '未命名'
                self.status_label.setText(f"{message} | 已打开: {file_name} | 缩放: {self._zoom_text()} | 页码: {self.current_page + 1}/{self.total_pages}")
            else:
                self.status_label.setText(message)
    
    def _setup_ui(self):
        """设置界面"""
        menubar = self.menuBar()
        
        # 文件菜单
        file_menu = menubar.addMenu("文件")
        
        open_action = QAction("打开", self)
        open_action.setShortcut(QKeySequence("Ctrl+O"))
        open_action.triggered.connect(self.open_file_dialog)
        file_menu.addAction(open_action)
        
        new_tab_action = QAction("新建标签页", self)
        new_tab_action.setShortcut(QKeySequence("Ctrl+T"))
        new_tab_action.triggered.connect(self.add_new_tab)
        file_menu.addAction(new_tab_action)

        self.save_page_image_action = QAction("将当前页保存为图片...", self)
        self.save_page_image_action.setShortcut(QKeySequence("Ctrl+Shift+E"))
        self.save_page_image_action.triggered.connect(self._save_current_page_as_image)
        file_menu.addAction(self.save_page_image_action)

        print_action = QAction("打印...", self)
        print_action.setShortcut(QKeySequence("Ctrl+P"))
        print_action.triggered.connect(self._open_print_page)
        file_menu.addAction(print_action)
        self.print_action = print_action

        settings_action = QAction("设置...", self)
        settings_action.setShortcut(QKeySequence("Ctrl+,"))
        settings_action.triggered.connect(self._open_settings)
        file_menu.addAction(settings_action)
        self.settings_action = settings_action

        file_menu.addSeparator()

        exit_action = QAction("退出", self)
        exit_action.setShortcut(QKeySequence("Ctrl+Q"))
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        # 「关于」菜单项已移除（2026-12-12 用户要求）：关于信息保留在
        # 「设置 > 关于」页与安装包中，不需要在文件菜单里重复出现。

        # 查看菜单
        view_menu = menubar.addMenu("查看")
        
        self.toggle_page_list_action = QAction("显示/隐藏页列表栏", self)
        self.toggle_page_list_action.setShortcut(QKeySequence("Ctrl+L"))
        self.toggle_page_list_action.setCheckable(True)
        self.toggle_page_list_action.setChecked(True)
        self.toggle_page_list_action.triggered.connect(self._toggle_page_list)
        view_menu.addAction(self.toggle_page_list_action)
        
        view_menu.addSeparator()
        
        self.fit_to_window_auto_action = QAction("窗口变化时自动调整页面", self)
        self.fit_to_window_auto_action.setCheckable(True)
        self.fit_to_window_auto_action.setChecked(
            bool(self.config.is_auto_fit_on_resize()))
        self.fit_to_window_auto_action.triggered.connect(self._toggle_auto_fit_on_resize)
        view_menu.addAction(self.fit_to_window_auto_action)
        
        self.fit_to_window_action = QAction("适应窗口", self)
        self.fit_to_window_action.setShortcut(QKeySequence("F"))
        self.fit_to_window_action.setCheckable(True)
        self.fit_to_window_action.setChecked(True)
        self.fit_to_window_action.triggered.connect(self._toggle_fit_to_window)
        view_menu.addAction(self.fit_to_window_action)
        
        view_menu.addSeparator()
        
        self.first_page_action = QAction("首页", self)
        self.first_page_action.setShortcut(QKeySequence("Home"))
        self.first_page_action.triggered.connect(self._go_to_first_page)
        view_menu.addAction(self.first_page_action)
        
        self.prev_page_action = QAction("上一页", self)
        # ⚠️ 必须用 PgUp/PgDown：QKeySequence("PageUp") 在 Qt6 里会解析成
        # Key_unknown（0x1FFFFFF），菜单不显示快捷键、按键也永不触发。
        self._prev_page_shortcut = QKeySequence("PgUp")
        self.prev_page_action.setShortcut(self._prev_page_shortcut)
        self.prev_page_action.triggered.connect(self._go_to_prev_page)
        view_menu.addAction(self.prev_page_action)
        
        self.next_page_action = QAction("下一页", self)
        self._next_page_shortcut = QKeySequence("PgDown")
        self.next_page_action.setShortcut(self._next_page_shortcut)
        self.next_page_action.triggered.connect(self._go_to_next_page)
        view_menu.addAction(self.next_page_action)
        
        self.last_page_action = QAction("尾页", self)
        self.last_page_action.setShortcut(QKeySequence("End"))
        self.last_page_action.triggered.connect(self._go_to_last_page)
        view_menu.addAction(self.last_page_action)

        view_menu.addSeparator()

        # PageUp/PageDown 翻页开关（可勾选，默认开启）。
        # 关闭时两条路径同时失效：QAction 快捷键被清空 + keyPressEvent 不再处理
        # 这两个键（交回默认行为，例如侧栏/内容区滚动）。菜单里「上一页/下一页」
        # 的点击不受影响——那只是菜单动作，不是键盘。
        self.keyboard_page_nav_action = QAction("通过按键切换页（项）", self)
        self.keyboard_page_nav_action.setCheckable(True)
        self.keyboard_page_nav_action.setChecked(
            bool(self.config.is_keyboard_page_nav()))
        self.keyboard_page_nav_action.triggered.connect(
            self._toggle_keyboard_page_nav)
        view_menu.addAction(self.keyboard_page_nav_action)
        # 构造阶段先把快捷键状态与勾选态对齐（配置里默认开启，此处等价于无操作，
        # 但当用户上次关闭过时，必须在这里就把 QAction 快捷键清掉）。
        self._apply_keyboard_page_nav(
            self.keyboard_page_nav_action.isChecked(), persist=False)

        view_menu.addSeparator()

        # 动图 / 实况照片播放开关（checkable，默认开启）。
        # 关闭时：动图只停在当前帧、实况照片只显示静态帧；解码能力不受影响。
        self.play_live_photos_action = QAction("播放实况照片", self)
        self.play_live_photos_action.setCheckable(True)
        try:
            _default_play_live = bool(self.config.is_play_live_photos())
        except Exception:
            # 极旧配置文件 / 测试替身缺该接口：按产品默认值（开启）处理
            _default_play_live = True
        self.play_live_photos_action.setChecked(_default_play_live)
        self.play_live_photos_action.triggered.connect(
            self._toggle_play_live_photos)
        view_menu.addAction(self.play_live_photos_action)
        # 构造阶段对齐状态（放映模式下渲染器还没建，persist=False 只做内存同步）
        self._apply_play_live_photos(
            self.play_live_photos_action.isChecked(), persist=False)

        view_menu.addSeparator()

        # 「查看视图背景模糊透明」：文档视图区空白处透出窗口材质。
        # 与设置页「视觉效果 → 查看视图背景模糊透明」是同一个开关，两处保持同步。
        self.view_blur_action = QAction("查看视图背景模糊透明", self)
        self.view_blur_action.setCheckable(True)
        try:
            _default_view_blur = bool(self.config.is_view_blur_transparent())
        except Exception:
            _default_view_blur = True
        self.view_blur_action.setChecked(_default_view_blur)
        self.view_blur_action.triggered.connect(
            self._toggle_view_blur_transparent)
        view_menu.addAction(self.view_blur_action)

        view_menu.addSeparator()

        self.goto_page_action = QAction("跳转到页...", self)
        self.goto_page_action.setShortcut(QKeySequence("Ctrl+G"))
        self.goto_page_action.triggered.connect(self._goto_page)
        view_menu.addAction(self.goto_page_action)

        view_menu.addSeparator()

        # 阅读模式批注：checkable 开关，快捷键 A 不与现有快捷键冲突
        self.annotation_action = QAction("批注模式\tA", self)
        self.annotation_action.setShortcut(QKeySequence("A"))
        self.annotation_action.setCheckable(True)
        self.annotation_action.setChecked(False)
        self.annotation_action.triggered.connect(self._toggle_annotation)
        view_menu.addAction(self.annotation_action)

        view_menu.addSeparator()
        
        interaction_submenu = view_menu.addMenu("交互模式")
        self.interaction_hand_action = QAction("手型工具", self)
        self.interaction_hand_action.setCheckable(True)
        self.interaction_hand_action.setChecked(True)
        self.interaction_hand_action.triggered.connect(self._set_hand_interaction)
        interaction_submenu.addAction(self.interaction_hand_action)
        
        self.interaction_select_action = QAction("选择工具", self)
        self.interaction_select_action.setCheckable(True)
        self.interaction_select_action.triggered.connect(self._set_select_interaction)
        interaction_submenu.addAction(self.interaction_select_action)

        interaction_submenu.addSeparator()

        # 全局缩放开关：关闭后任何模式都不能缩放（滚轮/菜单/快捷键全部失效）
        self.zoom_mode_action = QAction("缩放模式", self)
        self.zoom_mode_action.setCheckable(True)
        self.zoom_mode_action.setChecked(True)
        self.zoom_mode_action.setToolTip("关闭后手型模式与选择模式均无法缩放")
        self.zoom_mode_action.triggered.connect(self._toggle_zoom_mode)
        interaction_submenu.addAction(self.zoom_mode_action)

        view_menu.addSeparator()
        
        # 用内嵌 \t 文本强制在菜单中显示快捷键提示（setShortcut 仅注册键盘、部分环境下不显示），
        # 同时保留 setShortcut 让键盘快捷键仍然可用。
        self.zoom_in_action = QAction("放大\tCtrl++", self)
        self.zoom_in_action.setShortcut(QKeySequence("Ctrl++"))
        self.zoom_in_action.triggered.connect(self._zoom_in)
        view_menu.addAction(self.zoom_in_action)

        self.zoom_out_action = QAction("缩小\tCtrl+-", self)
        self.zoom_out_action.setShortcut(QKeySequence("Ctrl+-"))
        self.zoom_out_action.triggered.connect(self._zoom_out)
        view_menu.addAction(self.zoom_out_action)

        self.zoom_custom_action = QAction("指定放大倍率...\tCtrl+M", self)
        self.zoom_custom_action.setShortcut(QKeySequence("Ctrl+M"))
        self.zoom_custom_action.triggered.connect(self._set_custom_zoom)
        view_menu.addAction(self.zoom_custom_action)

        self.zoom_reset_action = QAction("重置为适应窗口\tCtrl+0", self)
        self.zoom_reset_action.setShortcut(QKeySequence("Ctrl+0"))
        self.zoom_reset_action.triggered.connect(self._zoom_reset)
        view_menu.addAction(self.zoom_reset_action)

        view_menu.addSeparator()
        
        self.fullscreen_action = QAction("全屏", self)
        self.fullscreen_action.setShortcut(QKeySequence("F11"))
        self.fullscreen_action.triggered.connect(self._toggle_fullscreen)
        view_menu.addAction(self.fullscreen_action)
        
        # 放映菜单（PPT 式全屏放映）
        slideshow_menu = menubar.addMenu("放映")

        # 「帮助」菜单已按需求移除（更新入口在 设置 → 更新，关于在 设置 → 关于）。
        
        self.slideshow_action = QAction("开始放映", self)
        self.slideshow_action.setShortcut(QKeySequence("F5"))
        self.slideshow_action.triggered.connect(self._start_slideshow)
        slideshow_menu.addAction(self.slideshow_action)
        
        self.slideshow_settings_action = QAction("放映设置", self)
        self.slideshow_settings_action.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self.slideshow_settings_action.triggered.connect(self._show_slideshow_settings)
        slideshow_menu.addAction(self.slideshow_settings_action)
        
        # 状态栏
        self.status_bar = QStatusBar()
        self.status_bar.setObjectName("statusBar")
        self.setStatusBar(self.status_bar)
        
        self.status_label = QLabel("就绪")
        self.status_bar.addWidget(self.status_label)

        # 提示缩放入口：文案随交互模式 / 缩放开关动态更新（见 _update_zoom_hint）
        self.zoom_hint_label = QLabel("")
        self.zoom_hint_label.setObjectName("zoomHintLabel")
        self.status_bar.addPermanentWidget(self.zoom_hint_label)

        # C 版（PyQt5 / 旧操作系统）限制：移除打印、保存为图片、放映功能，并提示升级
        # QT_VERSION == 5 即 C 版（PyQt5）；M 版为 PyQt6（QT_VERSION == 6），不受影响
        if QT_VERSION == 5:
            self.save_page_image_action.setEnabled(False)
            print_action.setEnabled(False)
            self.slideshow_action.setEnabled(False)
            self.slideshow_settings_action.setEnabled(False)
            self._upgrade_hint_label = QLabel(
                '你正在过时的操作系统上使用产品。请升级到Microsoft支持的Windows操作系统，要继续了解，请点击'
                '<a href="https://www.microsoft.com/zh-cn/windows/end-of-support">查看详情</a>。')
            self._upgrade_hint_label.setObjectName("upgradeHintLabel")
            self._upgrade_hint_label.setOpenExternalLinks(True)
            self.status_bar.addPermanentWidget(self._upgrade_hint_label)
        
        # 主布局
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        
        self.installEventFilter(self)
        central_widget.installEventFilter(self)
        
        # 使用QSplitter实现可调整宽度的左侧面板
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setHandleWidth(5)
        self.main_splitter.setChildrenCollapsible(False)
        
        self.nav_panel = QWidget()
        self.nav_panel.setMinimumWidth(100)
        self.nav_panel.setObjectName("nav_panel")
        # 初始样式由主题构造函数生成；_init_side_panel_theme() 会在构造完成后
        # 再按当前系统主题应用一次并接上主题切换刷新。
        self.nav_panel.setStyleSheet(
            _build_side_panel_stylesheet(_current_theme_dark())[0])
        
        nav_layout = QVBoxLayout(self.nav_panel)
        nav_layout.setContentsMargins(2, 2, 0, 2)
        nav_layout.setSpacing(0)
        
        self.page_list = QListWidget()
        self.page_list.setViewMode(QListWidget.ViewMode.ListMode)
        self.page_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.page_list.setSpacing(2)
        self.page_list.itemClicked.connect(self._on_page_click)
        self.page_list.currentRowChanged.connect(self._on_page_list_current_changed)
        self.page_list.setObjectName("page_list")
        self.page_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.page_list.setWordWrap(False)
        self.page_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.page_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.page_list.setMinimumWidth(0)
        # 深浅两套配色统一由 _build_side_panel_stylesheet() 生成，主题切换时刷新
        self.page_list.setStyleSheet(
            _build_side_panel_stylesheet(_current_theme_dark())[1])
        nav_layout.addWidget(self.page_list)
        self.page_list.show()

        # —— 图片缩略图懒加载（按侧栏滚动位置按需解码，避免同文件夹海量图片同步卡死）——
        self._image_paths = []            # 当前图片文件夹路径列表（与 item index 一一对应）
        self._image_thumb_gen = 0         # 代际计数：切换文档/文件夹时自增，丢弃过期回调
        self._image_thumb_state = {}      # index -> "pending" / "loaded"
        self._image_thumb_widgets = {}    # index -> 已创建的 ImageThumbItem（仅可视区）
        self._image_thumb_pool = QThreadPool.globalInstance()
        self._image_thumb_signals = ThumbSignals()
        self._image_thumb_signals.finished.connect(self._on_image_thumb_ready)
        self.page_list.verticalScrollBar().valueChanged.connect(self._on_page_list_scrolled)
        self.page_list.installEventFilter(self)
        
        # 初始化时添加默认提示项
        default_item = QListWidgetItem("打开文件后显示页面列表")
        default_item.setData(Qt.ItemDataRole.UserRole, -1)
        self.page_list.addItem(default_item)
        
        self.main_splitter.addWidget(self.nav_panel)
        
        self.tab_widget = QTabWidget()
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.setMovable(True)
        self.tab_widget.tabCloseRequested.connect(self.close_tab)
        self.tab_widget.tabBar().tabMoved.connect(self._on_tab_moved)
        self.tab_widget.currentChanged.connect(self._on_tab_changed)
        self.main_splitter.addWidget(self.tab_widget)
        
        self.main_splitter.setSizes([150, 850])
        
        main_layout.addWidget(self.main_splitter)
        
        # 初始无文件：统一走格式门控隐藏侧栏并置灰开关，
        # 禁止构造阶段先把侧栏亮出来再靠后续回调补救。
        self._set_nav_panel_visible(False)

        # 阅读模式批注工具条：作为主窗口子控件悬浮在内容区顶部（无布局接管），
        # 默认隐藏；开启批注时才显示，关闭后事件穿透逻辑由 AnnotationLayer 负责。
        if AnnotationToolbar is not None:
            self.annotation_toolbar = AnnotationToolbar(self)
            self.annotation_toolbar.setVisible(False)
            self.annotation_toolbar.tool_selected.connect(
                self._annotation_set_tool)
            self.annotation_toolbar.color_selected.connect(
                self._annotation_set_color)
            self.annotation_toolbar.undo_requested.connect(
                self._annotation_undo)
            self.annotation_toolbar.clear_page_requested.connect(
                self._annotation_clear_page)
            self.annotation_toolbar.clear_all_requested.connect(
                self._annotation_clear_all)
            self.annotation_toolbar.close_requested.connect(
                lambda: self._set_annotation_active(False))
            self.annotation_toolbar.set_current_tool("pen")
            if ANNOTATION_COLORS:
                self.annotation_toolbar.set_current_color(ANNOTATION_COLORS[0])
            self.annotation_toolbar.raise_()

        self.add_new_tab()

    def add_new_tab(self):
        """添加新标签页（空白标签页显示「开始」页，类似 VS Code 空工作区）"""
        tab_content = QWidget()
        layout = QVBoxLayout(tab_content)
        layout.setContentsMargins(0, 0, 0, 0)

        from gui.start_page import StartPageWidget
        start_page = StartPageWidget(parent=tab_content, config=self.config,
                                     dark=bool(_is_dark_mode()))
        # 开始页的「打开文件」入口与主按钮：直接复用主窗口既有打开逻辑
        start_page.open_file_dialog_requested.connect(self.open_file_dialog)
        start_page.open_file_requested.connect(self.open_file)
        layout.addWidget(start_page)

        index = self.tab_widget.addTab(tab_content, "开始")
        self.tabs[index] = {
            "file_path": None,
            "content": tab_content,
            "start_page": start_page,
        }

        self.tab_widget.setCurrentIndex(index)
        return index
    
    def _on_tab_moved(self, from_index, to_index):
        """标签页移动后的处理"""
        new_tabs = {}
        for i in range(self.tab_widget.count()):
            widget = self.tab_widget.widget(i)
            for old_idx, tab_data in self.tabs.items():
                if tab_data.get("content") == widget:
                    new_tabs[i] = tab_data
                    break
        self.tabs = new_tabs

    def _on_tab_changed(self, index):
        """标签页切换处理

        每个标签页持有独立的 PDFRenderer 实例，self.pdf_renderer 必须指向
        当前激活标签页的渲染器，否则左侧页面列表、翻页、缩放都会操作到
        上一个打开的文件（即"切换标签页左侧页不更新"的根因）。
        用标签页内容控件身份（而非索引）来取渲染器，索引因关闭/移动而位移时仍稳定。
        """
        if index < 0 or index >= self.tab_widget.count():
            return

        widget = self.tab_widget.widget(index)
        tab_data = self.tabs.get(index, {})
        renderer = self._tab_renderers.get(widget)
        file_path = getattr(renderer, 'doc_path', None) or tab_data.get("file_path")

        if renderer and file_path:
            self.pdf_renderer = renderer
            self.current_file = file_path
            # 还原该标签页的文档类型，供 _update_page_list 判断页码栏可见性
            self.current_doc_kind = tab_data.get("doc_kind", "pdf")
            # 还原文档 id，供缩略图预读服务对应当前标签页
            self._current_doc_id = tab_data.get("doc_id", 0)
            # 还原该标签页自己的阅读位置与缩放状态
            try:
                self.current_page = renderer.get_current_page()
                self.total_pages = renderer.get_page_count()
                self.current_zoom = renderer.get_zoom()
                self.current_zoom_percent = renderer.zoom_percent()
            except Exception:
                pass
            # 同步"适应窗口"菜单勾选状态
            try:
                self.fit_to_window_action.setChecked(bool(getattr(renderer, '_fit_mode', False)))
            except Exception:
                pass
            # 同步全局缩放模式开关（跨标签页保持一致）
            try:
                renderer.set_zoom_enabled(self.zoom_enabled)
            except Exception:
                pass

            # 用当前标签页自己的渲染器刷新左侧页面列表
            self._update_page_list()
            self._select_current_page_in_list()

            self._update_menu_states()
            self._update_zoom_hint()
            self._update_status_bar()
        else:
            # 空白标签页（开始页）：清空共享渲染器引用与状态，并刷新最近文件列表
            self.current_file = None
            self.current_doc_kind = "none"
            self.pdf_renderer = None
            self.current_page = 0
            self.total_pages = 0
            self._update_page_list()          # 开始页会隐藏侧栏
            sp = tab_data.get("start_page")
            if sp is not None:
                try:
                    sp.refresh_recent()
                except Exception:
                    pass
            self._update_menu_states()
            self._update_status_bar()

    def close_tab(self, index):
        """关闭标签页

        两种情形：
        - 还有多个标签页：移除该页并以「控件身份」重建索引映射；期间屏蔽
          currentChanged 信号，避免 removeTab 触发的切页回调读到旧映射而错位。
        - 仅剩这一个标签页（通常是最后一个文件被关）：原地把它替换成「开始」页，
          而不是 add+remove 舞蹈——后者会在 removeTab 时触发 currentChanged 并用
          旧映射把开始页误判成文件页，导致 current_file 残留、侧栏不隐藏。
        """
        if index < 0 or index >= self.tab_widget.count():
            return

        closed_widget = self.tab_widget.widget(index)
        # 通知缩略图服务关闭该文档（回收子进程中的 fitz 文档与缓存）
        closed_doc_id = self.tabs.get(index, {}).get("doc_id")
        svc = getattr(self, "_thumb_service", None)
        if svc is not None and closed_doc_id is not None:
            svc.close_doc(closed_doc_id)
        self._tab_renderers.pop(closed_widget, None)

        if self.tab_widget.count() > 1:
            self.tab_widget.blockSignals(True)
            self.tab_widget.removeTab(index)
            # 以「控件身份」重建 tabs 索引映射，消除 removeTab 后的索引漂移
            new_tabs = {}
            for i in range(self.tab_widget.count()):
                w = self.tab_widget.widget(i)
                matched = None
                for old_idx, td in self.tabs.items():
                    if td.get("content") == w:
                        matched = td
                        break
                new_tabs[i] = matched if matched is not None \
                    else {"file_path": None, "content": w}
            self.tabs = new_tabs
            self.tab_widget.blockSignals(False)
            # 主动同步一次当前激活页（removeTab 触发的 currentChanged 已被屏蔽）
            self._on_tab_changed(self.tab_widget.currentIndex())
        else:
            # 仅剩这一个标签页：原地替换为「开始」页
            self._replace_tab_with_start_page(index)

    def _replace_tab_with_start_page(self, index):
        """把 index 处的标签页原地替换为「开始」页（关闭最后一个文件 tab 时复用该 tab）。"""
        from gui.start_page import StartPageWidget

        tab_content = QWidget()
        layout = QVBoxLayout(tab_content)
        layout.setContentsMargins(0, 0, 0, 0)
        start_page = StartPageWidget(parent=tab_content, config=self.config,
                                     dark=bool(_is_dark_mode()))
        # 开始页的「打开文件」入口与主按钮：直接复用主窗口既有打开逻辑
        start_page.open_file_dialog_requested.connect(self.open_file_dialog)
        start_page.open_file_requested.connect(self.open_file)
        layout.addWidget(start_page)

        self.tab_widget.blockSignals(True)
        self.tab_widget.removeTab(index)                 # 移除旧（文件）控件
        self.tab_widget.insertTab(index, tab_content, "开始")  # 同位置插入开始页
        self.tab_widget.blockSignals(False)

        self.tabs[index] = {
            "file_path": None,
            "content": tab_content,
            "start_page": start_page,
        }
        self.tab_widget.setCurrentIndex(index)

        # 同步共享状态：回到无文件的开始态
        self.current_file = None
        self.current_doc_kind = "none"
        self.pdf_renderer = None
        self.current_page = 0
        self.total_pages = 0
        self._update_page_list()      # 开始页：隐藏侧栏、禁用页码开关
        self._update_menu_states()
        self._update_status_bar()
    
    def _save_current_page_as_image(self):
        """将当前（选定）页保存为图片。

        不询问分辨率，固定以 1500 输出（失败回退 500）。输出格式严格按用户在
        保存对话框选择的类型（PNG / JPEG）决定，并规范扩展名、对 JPEG 转 RGB 编码。
        渲染 + 编码放到后台线程（_PageImageSaveWorker）执行，UI 全程保持响应；
        进度与结果直接显示在底部状态条，不弹任何提示框。
        """
        if not getattr(self, 'pdf_renderer', None) or not getattr(self, 'current_file', None):
            self._set_status("请先打开一个 PDF 文件。")
            return
        if getattr(self, "current_doc_kind", "pdf") != "pdf":
            self._set_status("仅 PDF 文档支持将当前页保存为图片。")
            return
        if not (0 <= self.current_page < self.pdf_renderer.get_page_count()):
            self._set_status("当前页无效，无法保存。")
            return

        base = os.path.splitext(os.path.basename(self.current_file))[0]
        suggested = f"{base}_page{self.current_page + 1:03d}.png"
        file_path, selected_filter = QFileDialog.getSaveFileName(
            self, "保存当前页为图片",
            suggested,
            "PNG 图片 (*.png);;JPEG 图片 (*.jpg *.jpeg)")
        if not file_path:
            return

        # 依据用户选择的过滤器决定输出格式（不依赖扩展名推断，避免写出非标准文件）
        is_jpeg = ("jpg" in selected_filter.lower()) or ("jpeg" in selected_filter.lower())
        # 规范扩展名：手输无扩展名或与所选格式不符时，按格式补齐/纠正
        root, suf = os.path.splitext(file_path)
        suf_l = suf.lower()
        if is_jpeg:
            if suf_l not in (".jpg", ".jpeg"):
                file_path = root + ".jpg"
        else:
            if suf_l != ".png":
                file_path = root + ".png"

        scale = 1500 / 72.0
        # parent=None：线程对象完全由 Python 侧列表持有，避免 QMainWindow 析构时
        # 作为 QObject 子对象回收一个仍在 run() 的 QThread 而触发进程 abort。
        worker = _PageImageSaveWorker(
            self.current_file, self.current_page, scale, file_path, is_jpeg)
        self._save_worker = worker
        self._save_workers.append(worker)

        # 直接在底部状态条提示，不弹任何对话框（后台线程执行，UI 保持响应）
        self._set_status("正在保存图片…")

        # 三个信号全部用 QueuedConnection 接到主窗口的 QObject 方法：
        # 闭包 / 普通函数在 PyQt 里会直接在发射线程（worker 线程）执行，
        # 从非 GUI 线程碰 QLabel 会崩溃；绑定方法 + 队列连接保证回主线程。
        worker.saved.connect(self._on_save_succeeded, _QUEUED_CONNECTION)
        worker.failed.connect(self._on_save_failed, _QUEUED_CONNECTION)
        worker.finished.connect(self._on_save_worker_finished,
                                _QUEUED_CONNECTION)
        worker.start()

    def _on_save_succeeded(self, msg):
        """保存成功（主线程）：仅刷新状态条，不动线程引用。"""
        self._set_status(msg)

    def _on_save_failed(self, msg):
        """保存失败（主线程）：仅刷新状态条，不动线程引用。"""
        self._set_status(msg)

    def _on_save_worker_finished(self):
        """QThread.finished（主线程队列回调）：此时才可安全释放线程对象。

        绝不能在 saved / failed 回调里把引用置 None —— 那两个信号在 run()
        返回之前发出，线程仍在运行，PyQt 一旦回收就会打印
        "QThread: Destroyed while thread is still running" 并直接 abort 进程。
        """
        for worker in list(self._save_workers):
            try:
                if not worker.isFinished():
                    continue
                self._save_workers.remove(worker)
                worker.deleteLater()
            except (ValueError, RuntimeError):
                pass
        self._save_worker = (self._save_workers[-1]
                             if self._save_workers else None)

    def _open_print_page(self):
        """打开应用内独立打印页（对话框）。"""
        if not getattr(self, 'pdf_renderer', None) or not getattr(self, 'current_file', None):
            QMessageBox.warning(self, "无法打印", "请先打开一个 PDF 文件。")
            return
        from gui.print_page import PrintPage
        dlg = PrintPage(self.pdf_renderer, self.current_page, self, self.config)
        dlg.exec()

    def _auto_install_system_langpack(self) -> None:
        """首次启动按**系统主语言**下载并安装语言包（安装包不再自带）。

        为什么这样做（用户 2026-12-13 要求）：
          * 安装包里只留内置简中兜底，包体积不再随语言数量膨胀；
          * 用户系统是繁中/英文时，启动后自动装上对应语言包，无需手动找；
          * 只尝试**一次**（``langpack_autoload_done`` 落盘），失败也不再每次
            启动重下——用户可在设置里手动「从 GitHub 获取」。

        后台线程下载（KB 级），完成后只在状态栏提示，不打断用户。
        """
        try:
            from utils.config import AppConfig
            cfg = AppConfig()
            if cfg.is_langpack_autoload_done():
                return
            cfg.set_langpack_autoload_done(True)
            code = _system_langpack_code()
            if not code or code.lower() == "zh-cn":
                return
            import threading
            proxy = ""
            try:
                proxy = cfg.build_update_proxy_url()
            except Exception:  # noqa: BLE001
                proxy = ""

            def _work() -> None:
                try:
                    from utils import lang_pack, langpack_sync
                    installed = {c.lower() for c, _n, _b in lang_pack.installed_languages()}
                    if code.lower() in installed:
                        return
                    index = langpack_sync.fetch_index(proxy=proxy)
                    entry = next((p for p in index
                                  if str(p.get("code", "")).lower() == code.lower()), None)
                    if not entry:
                        return
                    tmp = langpack_sync.download_pack_to_temp(entry, proxy=proxy)
                    if not tmp:
                        return
                    info, _path = lang_pack.install_pack(tmp)
                    name = str(getattr(info, "name", "") or code)

                    def _announce() -> None:
                        self._set_status("已按系统语言安装「%s」— 设置 → 通用 可切换" % name)

                    from utils.qt_safe import defer
                    defer(_announce)
                except Exception:  # noqa: BLE001 - 自动装载失败静默，不打扰启动
                    pass

            threading.Thread(target=_work, daemon=True).start()
        except Exception:  # noqa: BLE001
            pass

    def _auto_check_update(self) -> None:
        """启动后自动检查更新：遵守间隔、后台线程、失败静默（设置 → 更新 可关）。

        为什么不在这里下载：安装包 166 MB，自动下载会占满带宽且用户可能正在
        看文档；发现新版本只在状态栏提示，由用户决定何时去「设置 → 更新」。
        """
        try:
            import time
            from utils.config import AppConfig
            cfg = AppConfig()
            if not cfg.is_auto_check_update():
                return
            now = time.time()
            last = cfg.get_last_update_check()
            interval = cfg.get_update_check_interval_hours() * 3600
            if last and (now - last) < interval:
                return
            # 先记录时间：网络失败时不要每次启动都重试，等下一个间隔
            cfg.set_last_update_check(now)
            from utils.version import VERSION_STRING
            from gui.settings_dialog import _UpdateCheckThread
            thread = _UpdateCheckThread(
                VERSION_STRING, cfg.is_update_channel(),
                cfg.build_update_proxy_url(), self)
            thread.done.connect(self._on_auto_update_result)
            # 必须持有引用：QThread 被 GC 会直接崩溃（"QThread: Destroyed while thread is still running"）
            self._auto_update_thread = thread
            thread.start()
        except Exception:  # noqa: BLE001 - 自动检查绝不影响启动
            pass

    def _on_auto_update_result(self, info) -> None:
        """自动检查结果：有更新则弹「发现新版本」（版本/构建号/类型/日志/确定取消）。

        用户点「确定」= 现在去更新（打开设置 → 更新页）；「取消」只是这次不更新，
        状态栏仍留一行提示，下次启动到间隔后才会再检查。
        """
        try:
            if info is None or not getattr(info, "available", False):
                return
            self._set_status("发现新版本 %s — 设置 → 更新"
                             % getattr(info, "latest_version", ""))
            # 更新日志随更新下载缓存：把 Release notes 落到
            # ~/.lake_view/update_cache/<版本>.md；更新到该版本后设置页
            # 「查看本版更新日志」优先读它（不联网也能看到新版本说明）。
            try:
                from utils.update_cache import save_notes
                save_notes(str(getattr(info, "latest_version", "") or ""),
                           str(getattr(info, "notes", "") or ""))
            except Exception:  # noqa: BLE001 - 缓存失败不影响提示
                pass
            from gui.update_available_dialog import show_update_available
            if show_update_available(info, self):
                self._open_settings_update()
        except Exception:  # noqa: BLE001 - 弹窗失败不影响使用
            pass

    def _show_settings(self, tab_index=None) -> None:
        """打开设置对话框（**唯一入口**）。

        Args:
            tab_index: 需要切到的页签（通用 0 / 系统 1 / 更新 2 / 关于 3）。

        ⚠️ 为什么需要 ``_settings_open`` 这把显式锁：
            ``exec()`` 是模态但会**开嵌套事件循环**——自动检查在回调里弹完
            「发现新版本」后立刻调本方法时，用户若同时点「设置…」，第二个
            ``exec()`` 仍会进入，于是出现两个设置窗口叠在一起（截图里底部
            两组「确定/取消/应用」，2026-12-13 反复出现）。仅检查
            ``_settings_dialog`` 挡不住这种重入，必须在**进入前**置位。
        """
        _trace("_show_settings 进入 tab=%r open=%r dialog=%r parent=%r"
               % (tab_index, getattr(self, "_settings_open", False),
                  getattr(self, "_settings_dialog", None), parent_of(self)))
        if getattr(self, "_settings_open", False):
            dialog = getattr(self, "_settings_dialog", None)
            _trace("_show_settings 被锁拦住（已有一个在显示）")
            if dialog is not None:
                try:
                    dialog.raise_()
                    dialog.activateWindow()
                    if tab_index is not None:
                        dialog.tabs.setCurrentIndex(tab_index)
                except RuntimeError:
                    pass
            return
        self._settings_open = True
        try:
            from gui.settings_dialog import SettingsDialog
            _trace("_show_settings 创建 SettingsDialog")
            dialog = SettingsDialog(self, self)
            _trace("_show_settings 创建完成 id=%x" % id(dialog))
            self._settings_dialog = dialog
            try:
                if tab_index is not None:
                    dialog.tabs.setCurrentIndex(tab_index)
                dialog.exec()
            finally:
                self._settings_dialog = None
        except Exception as e:  # noqa: BLE001 - 入口失败只提示
            self._set_status("打开设置失败：%s" % e)
        finally:
            self._settings_open = False

    def _open_settings_update(self):
        """打开设置并切到「更新」页（自动检查结果 / 发现新版本窗口的「确定」）。"""
        self._show_settings(2)

    def _open_settings(self):
        """打开设置（文件菜单「设置…」）。对话框内「应用 / 确定」才写配置。"""
        self._show_settings()

    def open_file_dialog(self):
        """打开文件对话框（默认定位到桌面）"""
        initial_dir = _get_desktop_dir()
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择文件",
            initial_dir,
            "受支持的所有文件 (*.pdf *.md *.txt *.html *.htm *.xhtml *.mhtml "
            "*.png *.jpg *.jpeg *.bmp *.gif *.tiff *.tif *.webp *.tga *.svg *.ico *.xpm *.jfif);;"
            "PDF 文件 (*.pdf);;"
            "Markdown 文件 (*.md);;"
            "文本文件 (*.txt);;"
            "HTML 文件 (*.html *.htm *.xhtml *.mhtml);;"
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.gif *.tiff *.tif *.webp *.tga *.svg *.ico *.xpm *.jfif)"
        )
        if file_path:
            self.open_file(file_path)
    
    def _normalize_file_path(self, file_path):
        """归一化路径用于比较：转绝对路径 + 大小写不敏感（Windows）。"""
        try:
            return os.path.normcase(os.path.abspath(file_path))
        except Exception:
            return file_path

    def _find_open_tab_for_file(self, file_path):
        """返回已打开该文件的标签页索引；未找到返回 None。"""
        target = self._normalize_file_path(file_path)
        for idx, tab_data in self.tabs.items():
            fp = tab_data.get("file_path")
            if fp and self._normalize_file_path(fp) == target:
                return idx
        return None

    def open_file(self, file_path):
        """打开PDF文件"""
        try:
            if not os.path.exists(file_path):
                self._close_startup_splash()
                QMessageBox.warning(self, "文件不存在", f"无法找到文件: {file_path}")
                return
            
            file_ext = os.path.splitext(file_path)[1].lower()
            if file_ext not in (".pdf", ".md") and file_ext not in _TEXT_EXTS \
                    and file_ext not in _HTML_EXTS and file_ext not in _IMAGE_EXTS:
                self._close_startup_splash()
                QMessageBox.warning(
                    self, "不支持的文件类型",
                    "仅支持 PDF、Markdown (.md)、TXT 文本文档、HTML (.html/.htm) 与常见图片格式")
                return

            # 同一文件已在某标签页打开：不再重复打开，直接切到该标签页并置顶+闪烁任务栏
            existing_idx = self._find_open_tab_for_file(file_path)
            if existing_idx is not None:
                self.tab_widget.setCurrentIndex(existing_idx)
                self._activate_window(flash=True)
                return

            # 检查当前标签页是否是空白标签页
            current_index = self.tab_widget.currentIndex()
            current_tab_data = self.tabs.get(current_index, {})
            is_empty_tab = current_tab_data.get("file_path") is None
            
            if is_empty_tab and self.tab_widget.count() == 1:
                new_index = current_index
            else:
                new_index = self.add_new_tab()
            
            self._display_document(file_path, new_index)
            # 记录到最近文件（开始页「最近」列表数据源）；无论后续渲染成败都记，
            # 因为用户意图就是打开它。「保存历史文件记录」关闭时完全不写入。
            try:
                if self.config.is_save_recent_files():
                    self.config.add_recent_file(file_path)
            except Exception:
                pass
        
        except Exception as e:
            self._close_startup_splash()
            self._handle_error(e)
            if self.tab_widget.count() > 1:
                self.close_tab(self.tab_widget.currentIndex())
    
    def open_file_from_other_instance(self, file_path):
        """
        处理来自另一个进程（单实例 IPC）的打开文件请求。

        由 IPC 服务端在主线程中调用（QLocalServer 信号 → 主线程槽 → 本方法），
        因此可以安全地进行 Qt 界面操作。

        ``.lag`` 语言包**不是文档**：走扩展包安装器，绝不进标签页/最近文件。
        （规格 §4：已有实例在跑时双击 .lag，必须弹安装器而不是静默退出。）
        """
        if str(file_path or "").lower().endswith(".lag"):
            self.open_lang_pack(file_path)
            return
        self.open_file(file_path)
        self._activate_window()

    def open_lang_pack(self, file_path) -> bool:
        """打开语言包安装器（``.lag`` 双击 / 单实例转发）。

        Returns:
            bool: 对话框是否成功弹出（文件不存在时返回 False）。
        """
        if not file_path or not os.path.exists(file_path):
            self._close_startup_splash()
            QMessageBox.warning(
                self, "找不到语言包文件",
                "无法找到语言包文件: %s" % file_path)
            return False
        try:
            from gui.lang_pack_install import LangPackInstallerDialog
        except ImportError:  # pragma: no cover - 裁剪环境兜底
            from lang_pack_install import LangPackInstallerDialog  # type: ignore
        # 启动画面可能还挂在屏幕上：先收掉，避免模态框被它遮住
        try:
            self._close_startup_splash()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._activate_window()
        except Exception:  # noqa: BLE001
            pass
        dialog = LangPackInstallerDialog(self, file_path)
        dialog.exec()
        return True
    
    def _activate_window(self, flash=False):
        """把主窗口提到前台：取消最小化、置顶并请求激活。

        flash=True 时额外闪烁任务栏按钮（QApplication.alert），用于
        "同一文件已打开，请到对应标签页查看"这类需要吸引注意的场景。
        """
        try:
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()
            if flash:
                try:
                    QApplication.alert(self, 0)
                except Exception:
                    pass
        except Exception as e:
            print(f"激活窗口失败: {e}")

    def _on_first_page_rendered(self, *args):
        """首屏（隐藏态兜底倍率）渲染完成信号回调。

        此时窗口仍隐藏、视口为 0，渲染出的是兜底倍率页——若直接收掉 splash，
        主窗口会以空白/兜底倍率视图先出现、再异步 fit_to_window 重渲染，形成白屏跳变。
        因此这里先把主窗口亮到启动画面之后（被其盖住、得以获得真实视口），
        触发真实尺寸重渲染，待真实渲染完成（_on_real_render_ready）才收掉 splash。
        """
        self._reveal_behind_splash()
        renderer = getattr(self, "pdf_renderer", None)
        # Markdown / TXT / 图片为同步渲染、HTML 在 loadFinished 后 emit first_page_rendered，
        # 这几类首屏即就绪，直接收掉启动画面
        if getattr(self, "current_doc_kind", "pdf") in ("markdown", "text", "image", "html"):
            self._close_startup_splash()
            return
        if renderer is not None and getattr(renderer, "doc", None) is not None:
            try:
                renderer.fit_to_window()   # 真实视口尺寸重渲染（异步）
            except Exception:
                pass
        # 真实渲染完成（当前页 page_rendered）后再关闭启动画面
        if renderer is not None:
            try:
                renderer.page_rendered.connect(self._on_real_render_ready)
            except Exception:
                pass
        # 兜底：约 2.5s 后无论真实渲染回调是否触发都关闭启动画面，
        # 避免极端情况下卡在“正在打开 / 正在准备放映”。（幂等，安全重复调用）
        self._defer(2500, self._close_startup_splash)

    def _on_real_render_ready(self, page_index, pixmap):
        """真实视口尺寸的当前页渲染完成：断开自身并收掉启动画面，露出已就绪的主窗口。"""
        renderer = getattr(self, "pdf_renderer", None)
        if renderer is None or page_index != renderer.current_page:
            return
        try:
            renderer.page_rendered.disconnect(self._on_real_render_ready)
        except Exception:
            pass
        self._close_startup_splash()

    def _reveal_behind_splash(self):
        """启动画面仍可见时先把主窗口 show 出来（置于 splash 之后、被其盖住），

        使其获得真实视口尺寸，供 fit_to_window 渲染真实倍率。仅执行一次。
        主窗口刚 show 可能抢到前层，故随后把 splash 重新抬到最前盖住它。
        """
        if getattr(self, "_reveal_done", False):
            return
        self._reveal_done = True
        self._defer_show = False
        # 放映子进程：主窗口此时已被 SlideshowController 置为全屏，必须保持
        # 全屏显示 —— 若按普通模式"居中 + show"，全屏态会被打回普通窗口，
        # 表现为"放映不去全屏"。
        # 云母表面同样必须在 show 之前预置（详见 _prepare_mica_surface）
        self._prepare_mica_surface_if_eligible()
        if getattr(self, "_slideshow_mode", False):
            self.showFullScreen()
        else:
            self._center_window()
            self.show()
        self.raise_()
        self.activateWindow()
        QApplication.processEvents()
        # 窗口已显示：此时 HWND 完全就绪，再设置窗口级 AUMID（兜底，
        # 真正图标由安装器注册表保证）
        self._apply_window_aumid()
        # 主窗口刚 show 可能抢到前层，把启动画面重新抬到最前盖住它
        splash = getattr(self, "_startup_splash", None)
        if splash is not None:
            try:
                splash.raise_()
                splash.activateWindow()
            except Exception:
                pass

    def _close_startup_splash(self):
        """关闭并销毁启动窗口（幂等，可重复调用）

        启动窗口在 run_viewer 中创建并挂到 ``self._startup_splash``，
        文档首屏渲染完成 / 打开失败 / 超时兜底时都会调用本方法。

        若主窗口因启动画面而延迟显示（``_defer_show`` 为真），此处才真正
        居中并显示主窗口——实现"先启动画面、文件打开后启动画面消失、主窗口出现"。
        """
        splash = getattr(self, "_startup_splash", None)
        deferred = bool(getattr(self, "_defer_show", False))

        if splash is None:
            # 没有 splash 但仍可能是延迟显示被直接触发（如超时兜底）
            if deferred:
                self._reveal_deferred_window()
            return

        self._startup_splash = None
        # 先让主窗口就位（延迟显示场景），再收掉 splash，避免出现空白闪烁
        if deferred:
            self._reveal_deferred_window()
        try:
            splash.close()
        except Exception:
            pass

    def _reveal_deferred_window(self):
        """延迟显示场景下：居中并真正显示主窗口（只执行一次）"""
        if not getattr(self, "_defer_show", False):
            return
        self._defer_show = False
        # 放映子进程：主窗口此时已被 SlideshowController 置为全屏，必须保持
        # 全屏显示 —— 若按普通模式"居中 + show"，全屏态会被打回普通窗口，
        # 表现为"放映不去全屏"。
        # 云母表面必须在 show 之前预置（详见 _prepare_mica_surface）
        self._prepare_mica_surface_if_eligible()
        if getattr(self, "_slideshow_mode", False):
            self.showFullScreen()
        else:
            self._center_window()
            self.show()
        self.raise_()
        self.activateWindow()
        QApplication.processEvents()
        # 窗口已显示：此时 HWND 完全就绪，再设置窗口级 AUMID（兜底，
        # 真正图标由安装器注册表保证）
        self._apply_window_aumid()
        # 窗口此时才有真实视口尺寸；首屏渲染是在隐藏状态下做的（视口可能为 0/兜底），
        # 显示后重新适应窗口，让 PDF 按实际窗口大小正确渲染一次
        renderer = getattr(self, "pdf_renderer", None)
        if renderer is not None and getattr(renderer, "doc", None) is not None:
            try:
                renderer.fit_to_window()
            except Exception:
                pass

    def _display_document(self, file_path, tab_index=None):
        """显示文档（PDF / Markdown / TXT / HTML / 图片），按扩展名选择渲染器。"""
        if tab_index is None:
            tab_index = self.tab_widget.currentIndex()

        self.current_file = file_path
        self.current_page = 0
        self.current_zoom = 100
        
        tab_content = self.tab_widget.widget(tab_index)
        layout = tab_content.layout()
        
        while layout.count():
            child = layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        
        # 按扩展名选择渲染器：pdf / markdown / text / html / image 五型
        kind = _classify_doc_kind(file_path)
        if kind == "markdown":
            self.current_doc_kind = "markdown"
            self.pdf_renderer = MarkdownRenderer()
        elif kind == "text":
            self.current_doc_kind = "text"
            self.pdf_renderer = TextRenderer()
        elif kind == "html":
            self.current_doc_kind = "html"
            from gui.html_renderer import HTMLRenderer
            self.pdf_renderer = HTMLRenderer()
        elif kind == "image":
            self.current_doc_kind = "image"
            from gui.image_renderer import ImageRenderer
            self.pdf_renderer = ImageRenderer()
            # 设置「打开图片时显示同文件夹下的所有图片」：open_file 前设好，
            # 使 get_page_count() 与侧栏页数从一开始就保持一致
            try:
                self.pdf_renderer.set_image_show_folder(
                    bool(self.config.is_image_show_folder()))
            except Exception:
                pass
            # 「查看 → 播放实况照片」：必须在 open_file 之前注入，动图是否自动
            # 播放是在载入图片（创建 QMovie）时就决定的。
            try:
                self.pdf_renderer.set_animation_playing(
                    self._play_live_photos_enabled())
            except Exception:
                pass
        else:
            self.current_doc_kind = "pdf"
            self.pdf_renderer = PDFRenderer()
        # 新标签页继承当前的缩放模式开关状态
        self.pdf_renderer.set_zoom_enabled(self.zoom_enabled)
        # 「查看视图背景模糊透明」：新渲染器建好后立即按当前开关应用，
        # 否则菜单里勾了但打开文档仍是不透明背景。
        try:
            self._apply_view_blur_transparent(
                bool(self.view_blur_action.isChecked())
                if getattr(self, "view_blur_action", None) is not None
                else bool(self.config.is_view_blur_transparent()))
        except Exception:
            pass
        if self.pdf_renderer.open_file(file_path):
            self.total_pages = self.pdf_renderer.get_page_count()
            # 图片模式：打开的是文件夹里的第 N 张时，渲染器索引是 N，
            # 但本方法的开头把 current_page 复位成了 0。不同步会让状态栏
            # 显示「1/N」却正在看第 N 张，且 PgDn/PgUp 会先跳回上一张。
            if self.current_doc_kind == "image":
                try:
                    self.current_page = int(self.pdf_renderer.get_current_page())
                except (AttributeError, TypeError, ValueError):
                    self.current_page = 0
                # 实况照片（HEIC + 同目录同名 MOV）：提示可播放，不自动播放
                try:
                    from gui.image_renderer import has_live_video
                    if has_live_video(file_path):
                        self._set_status("实况照片，可播放")
                except Exception:
                    pass
            # 缩放状态以渲染器为准：滚轮、菜单、快捷键都经这里回显到状态栏
            self.pdf_renderer.zoom_changed.connect(self._on_renderer_zoom_changed)
            self.pdf_renderer.fit_mode_changed.connect(self._on_renderer_fit_mode_changed)
            # 启动窗口：首页渲染完成后关闭（仅在启动时挂了 splash 的情况下连接）。
            # 注意：首屏信号来自 PDFRenderer.first_page_rendered（RenderThread 的
            # page_rendered 是线程内部信号，不会冒泡到渲染器上，故此处不能用后者）。
            if getattr(self, "_startup_splash", None) is not None:
                try:
                    self.pdf_renderer.first_page_rendered.connect(self._on_first_page_rendered)
                except Exception:
                    pass
            layout.addWidget(self.pdf_renderer)
            # GPU 加速已开启：新文档/新图片的渲染器要立即换成 GL 视口，
            # 否则切换文件后会悄悄退回 CPU 渲染（开关还显示为开）。
            self._apply_gpu_to_new_renderer()
            self.pdf_renderer.setFocus()
            
            # 标签页标题：去除扩展名 + 省略显示
            file_name = os.path.splitext(os.path.basename(file_path))[0]
            max_length = 15
            if len(file_name) > max_length:
                file_name = file_name[:max_length - 3] + "..."
            self.tab_widget.setTabText(tab_index, file_name)
            
            self.tabs[tab_index]["file_path"] = file_path
            self.tabs[tab_index]["doc_kind"] = self.current_doc_kind
            # 记录该标签页独立的渲染器（按内容控件身份映射，索引变化时仍稳定）
            self._tab_renderers[tab_content] = self.pdf_renderer

            # 分配文档 id：用于缩略图预读服务区分不同打开的文档 / 标签页。
            # 同一标签页再次打开文件时，旧 id 先通知服务关闭（回收 fitz 文档）。
            prev_doc_id = self.tabs[tab_index].get("doc_id")
            doc_id = self._doc_id_counter
            self._doc_id_counter += 1
            self.tabs[tab_index]["doc_id"] = doc_id
            self._current_doc_id = doc_id
            if prev_doc_id and prev_doc_id != doc_id:
                svc = getattr(self, "_thumb_service", None)
                if svc is not None:
                    svc.close_doc(prev_doc_id)
            
            self._set_hand_interaction()
            self._update_page_list()
            self._update_menu_states()
            self._update_status_bar()
            # 新渲染器有新的视口：批注开启时立刻重挂，保证层覆盖正确
            if self.annotation_active:
                self._attach_annotation_layer()

            # 第一次显示默认适应窗口
            if not self.fit_to_window_action.isChecked():
                self.fit_to_window_action.setChecked(True)
            # 启动画面：进入首页渲染阶段，状态更新为“正在处理...”
            if getattr(self, "_startup_splash", None) is not None:
                try:
                    self._startup_splash.set_status("正在处理：%s" % os.path.basename(file_path))
                except Exception:
                    pass
            # 延迟到布局完成后开始渲染
            self._defer(50, self.pdf_renderer.start_rendering)
        else:
            # 打开失败：无论如何先收掉启动窗口，避免卡在"正在打开"界面
            self._close_startup_splash()
            QMessageBox.warning(self, "读取失败", "无法打开PDF文件")
    
    def _fit_to_window(self):
        """适应窗口大小"""
        if hasattr(self, 'pdf_renderer'):
            self.pdf_renderer.fit_to_window()
            self._sync_zoom_from_renderer()
            self._update_status_bar()

    def _zoom_in(self):
        """放大"""
        if not self.current_file:
            return
        if hasattr(self, 'pdf_renderer'):
            # 倍率由渲染器独占维护，主窗口不再各加一次，否则两边会互相打架
            self.pdf_renderer.zoom_in()
            self._sync_zoom_from_renderer()
        self._update_status_bar()

    def _zoom_out(self):
        """缩小"""
        if not self.current_file:
            return
        if hasattr(self, 'pdf_renderer'):
            self.pdf_renderer.zoom_out()
            self._sync_zoom_from_renderer()
        self._update_status_bar()

    def _zoom_reset(self):
        """重置为适应窗口（Ctrl+0）"""
        if not self.current_file:
            return
        if hasattr(self, 'zoom_reset_action') and not self.fit_to_window_action.isChecked():
            self.fit_to_window_action.setChecked(True)
        self._fit_to_window()

    def _sync_zoom_from_renderer(self):
        """从渲染器读回当前缩放，保持状态栏与"指定放大倍率"对话框同步"""
        if not hasattr(self, 'pdf_renderer') or not self.pdf_renderer:
            return
        try:
            self.current_zoom = self.pdf_renderer.get_zoom()
            self.current_zoom_percent = self.pdf_renderer.zoom_percent()
        except Exception:
            pass

    def _on_renderer_zoom_changed(self, percent):
        """渲染器缩放变化 → 同步状态栏（滚轮/按钮/菜单走的是同一条路）"""
        # 忽略非当前激活标签页渲染器发出的陈旧信号
        if self.sender() is not getattr(self, 'pdf_renderer', None):
            return
        self.current_zoom_percent = float(percent)
        self._sync_zoom_from_renderer()
        self._update_status_bar()

    def _on_renderer_fit_mode_changed(self, fit_mode):
        """渲染器进入/退出适应窗口 → 同步菜单勾选状态

        不这么做的话，用户滚轮放大后"适应窗口"仍是勾选状态，
        窗口一被 resize 就会把他刚放大的页面拉回适应窗口。
        """
        # 忽略非当前激活标签页渲染器发出的陈旧信号
        if self.sender() is not getattr(self, 'pdf_renderer', None):
            return
        if hasattr(self, 'fit_to_window_action'):
            self.fit_to_window_action.setChecked(bool(fit_mode))

    def _set_custom_zoom(self):
        """设置自定义缩放比例（真实百分比，100% 表示页面按原始尺寸显示）"""
        if not self.current_file:
            return
        if not hasattr(self, 'pdf_renderer') or not self.pdf_renderer:
            return

        current = int(round(self.current_zoom_percent or 100))
        current = max(self.MIN_ZOOM_PERCENT, min(self.MAX_ZOOM_PERCENT, current))
        zoom, ok = QInputDialog.getInt(
            self,
            "设置缩放比例",
            "请输入缩放比例（%）:",
            current,
            self.MIN_ZOOM_PERCENT,
            self.MAX_ZOOM_PERCENT,
            5
        )

        if ok:
            self.pdf_renderer.set_zoom_percent(zoom)
            self._sync_zoom_from_renderer()
            self._update_status_bar()

    def _toggle_fit_to_window(self):
        """适应窗口"""
        if self.fit_to_window_action.isChecked():
            self._fit_to_window()
        else:
            if hasattr(self, 'pdf_renderer'):
                # 退出适应窗口时保持当前视觉倍率，而不是跳到 current_zoom 对应的倍率
                self.pdf_renderer.unfreeze_zoom()
    
    def _toggle_auto_fit_on_resize(self):
        """切换窗口变化时自动调整页面（菜单与设置对话框双向同步）。"""
        self.auto_fit_on_resize = self.fit_to_window_auto_action.isChecked()
        try:
            self.config.set_auto_fit_on_resize(self.auto_fit_on_resize)
        except Exception as e:
            print(f"保存自动调整页面设置失败: {e}")

    def resizeEvent(self, event):
        """窗口大小变化时自动调整页面，并同步批注层 / 工具条几何。"""
        super().resizeEvent(event)
        self._sync_annotation_geometry()
        if self.auto_fit_on_resize and self.current_file and self.fit_to_window_action.isChecked():
            self._defer(50, self._fit_to_window)
    
    # ── 键盘翻页开关（「查看 → 通过按键切换页（项）」）──────────────────

    def _apply_keyboard_page_nav(self, enabled, persist=True):
        """应用「通过按键切换页（项）」开关：两条路径同时生效 / 同时失效。

        PageUp/PageDown 有两条独立的触发路径，必须一起处理：

        1. ``prev_page_action`` / ``next_page_action`` 的 **QAction 快捷键**——
           它们会在事件分发到 ``keyPressEvent`` 之前就被 Qt 消费掉，所以只加
           一个开关而不清快捷键，是关不掉的；
        2. ``keyPressEvent`` 里的 ``Key_PageUp`` / ``Key_PageDown`` 分支。

        关闭后这两个键交回默认行为（例如侧栏 / 内容区滚动）；菜单里
        「上一页 / 下一页」的**点击**不受影响（那只是 QAction 触发，不是键盘）。

        Args:
            enabled: True=键盘 PageUp/PageDown 可翻页；False=完全不翻页。
            persist: 是否立即写回配置。构造阶段传 False，只做状态对齐，
                避免启动时无意义的落盘。
        """
        enabled = bool(enabled)
        self._keyboard_page_nav = enabled
        prev_action = getattr(self, "prev_page_action", None)
        next_action = getattr(self, "next_page_action", None)
        try:
            if enabled:
                if prev_action is not None:
                    prev_action.setShortcut(getattr(
                        self, "_prev_page_shortcut", QKeySequence("PgUp")))
                if next_action is not None:
                    next_action.setShortcut(getattr(
                        self, "_next_page_shortcut", QKeySequence("PgDown")))
            else:
                # 空 QKeySequence = 移除快捷键（菜单里也不再显示快捷键提示）
                if prev_action is not None:
                    prev_action.setShortcut(QKeySequence())
                if next_action is not None:
                    next_action.setShortcut(QKeySequence())
        except (RuntimeError, AttributeError) as exc:
            # 控件已销毁 / 兼容层差异：不影响主流程
            print(f"应用键盘翻页快捷键失败: {exc}")
        if persist:
            try:
                self.config.set_keyboard_page_nav(enabled)
            except Exception as exc:  # 写盘失败只打印，不影响运行
                print(f"保存键盘翻页设置失败: {exc}")

    def _keyboard_page_nav_enabled(self):
        """键盘 PageUp/PageDown 当前是否翻页（以菜单勾选态为唯一状态源）。"""
        action = getattr(self, "keyboard_page_nav_action", None)
        if action is not None:
            try:
                return bool(action.isChecked())
            except RuntimeError:
                pass
        return bool(getattr(self, "_keyboard_page_nav", True))

    def _toggle_keyboard_page_nav(self, checked=False):
        """菜单「通过按键切换页（项）」槽：切换开关并立即写回配置。"""
        action = getattr(self, "keyboard_page_nav_action", None)
        if action is not None:
            enabled = bool(action.isChecked())
        else:
            enabled = bool(checked)
        self._apply_keyboard_page_nav(enabled)

    # ── 动图 / 实况照片播放开关（「查看 → 播放实况照片」）───────────────

    def _play_live_photos_enabled(self):
        """动图 / 实况照片当前是否允许播放（放映模式一律不播放）。

        以菜单勾选态为唯一状态源（与「通过按键切换页（项）」一致的约定），
        勾选态不可读时回退到构造期缓存的 ``_play_live_photos``。
        """
        if getattr(self, "_slideshow_mode", False):
            return False
        action = getattr(self, "play_live_photos_action", None)
        if action is not None:
            try:
                return bool(action.isChecked())
            except RuntimeError:
                pass
        return bool(getattr(self, "_play_live_photos", True))

    def _apply_play_live_photos(self, enabled, persist=True):
        """应用「播放实况照片」开关：动图播放 + 实况视频 + 写回配置。

        Args:
            enabled: True=允许动图播放 / 实况视频播放；False=只显示静态帧。
            persist: 是否立即写回配置。构造阶段传 False，避免启动即落盘。
        """
        enabled = bool(enabled)
        self._play_live_photos = enabled
        action = getattr(self, "play_live_photos_action", None)
        if action is not None:
            try:
                if bool(action.isChecked()) != enabled:
                    action.setChecked(enabled)
            except RuntimeError:
                pass
        renderer = getattr(self, "pdf_renderer", None)
        if renderer is not None and hasattr(renderer, "set_animation_playing"):
            try:
                renderer.set_animation_playing(enabled)
            except Exception as exc:  # noqa: BLE001 - 切换失败不影响查看
                print(f"切换动图播放状态失败: {exc}")
        if not enabled and renderer is not None and hasattr(renderer, "stop_live"):
            # 关闭开关时立刻停止正在播放的实况视频（回到静态帧）
            try:
                renderer.stop_live()
            except Exception as exc:  # noqa: BLE001
                print(f"停止实况照片播放失败: {exc}")
        if persist:
            try:
                self.config.set_play_live_photos(enabled)
            except Exception as exc:  # 写盘失败只打印，不影响运行
                print(f"保存实况照片播放设置失败: {exc}")

    def _toggle_play_live_photos(self, checked=False):
        """菜单「播放实况照片」槽：切换开关并立即写回配置。"""
        action = getattr(self, "play_live_photos_action", None)
        if action is not None:
            enabled = bool(action.isChecked())
        else:
            enabled = bool(checked)
        self._apply_play_live_photos(enabled)

    def _toggle_view_blur_transparent(self, checked=False):
        """菜单「查看视图背景模糊透明」槽：切换开关、写回配置并立即生效。

        与设置页「视觉效果 → 查看视图背景模糊透明」是同一个开关：
        两处任一改动都会写同一份配置，另一处下次打开时按配置对齐。
        """
        action = getattr(self, "view_blur_action", None)
        if action is not None:
            enabled = bool(action.isChecked())
        else:
            enabled = bool(checked)
        try:
            self.config.set_view_blur_transparent(enabled)
        except Exception as exc:  # noqa: BLE001 - 写盘失败只记录
            print("[gpu] 保存查看视图背景模糊透明设置失败: %r" % (exc,))
        self._apply_view_blur_transparent(enabled)

    def _apply_view_blur_transparent(self, enabled):
        """把「视图区背景透出材质」应用到文档视图。

        实现方式：文档视图的**背景**改为透明（页面自身的白底不受影响），
        这样 Acrylic 材质能从页面以外的空白处透出来。

        ⚠️ **透明必须有 alpha 表面兜底**：视口调色板设成全透明后，若窗口没有
        alpha 表面（材质未挂 / DWM 调用失败 / 已禁用），透明区域会直接显示为
        **纯黑** —— 用户会认为「图片没有渲染」（2026-12-12 真机踩过）。
        因此这里先确认材质确实已挂上，否则强制按不透明处理。
        """
        if enabled and not getattr(self, "_gpu_mica_active", False):
            # 材质没挂 → 不做透明（保持不透明背景，图片照常显示）
            enabled = False
        try:
            from gui.view_bg import find_viewport, set_viewport_transparent
            for name in ("pdf_renderer", "image_renderer", "markdown_renderer",
                         "text_renderer", "html_renderer"):
                renderer = getattr(self, name, None)
                if renderer is None:
                    continue
                viewport = find_viewport(renderer)
                if viewport is not None:
                    set_viewport_transparent(viewport, bool(enabled))
        except Exception as exc:  # noqa: BLE001 - 失败不影响主流程
            print("[gpu] 应用查看视图背景模糊透明失败: %r" % (exc,))

    def _go_to_first_page(self):
        """跳转到首页"""
        if not self.current_file:
            return
        self.current_page = 0
        if hasattr(self, 'pdf_renderer'):
            self.pdf_renderer.go_to_page(0)
        self._sync_image_view_after_page_change()
        self._update_status_bar()
    
    def _go_to_prev_page(self):
        """跳转到上一页"""
        if not self.current_file or self.current_page <= 0:
            return
        self.current_page -= 1
        if hasattr(self, 'pdf_renderer'):
            self.pdf_renderer.go_to_page(self.current_page)
        self._sync_image_view_after_page_change()
        self._update_status_bar()
    
    def _go_to_next_page(self):
        """跳转到下一页"""
        if not self.current_file or self.current_page >= self.total_pages - 1:
            return
        self.current_page += 1
        if hasattr(self, 'pdf_renderer'):
            self.pdf_renderer.go_to_page(self.current_page)
        self._sync_image_view_after_page_change()
        self._update_status_bar()
    
    def _go_to_last_page(self):
        """跳转到尾页"""
        if not self.current_file:
            return
        self.current_page = self.total_pages - 1
        if hasattr(self, 'pdf_renderer'):
            self.pdf_renderer.go_to_page(self.current_page)
        self._sync_image_view_after_page_change()
        self._update_status_bar()
    
    def _goto_page(self):
        """跳转到指定页"""
        if not self.current_file:
            return
        
        page, ok = QInputDialog.getInt(
            self,
            "跳转到页",
            "请输入页码:",
            self.current_page + 1,
            1,
            self.total_pages
        )
        
        if ok:
            self.current_page = page - 1
            if hasattr(self, 'pdf_renderer'):
                self.pdf_renderer.go_to_page(self.current_page)
            self._update_status_bar()
    
    def _update_page_list(self):
        """更新左侧栏（按当前打开的文档格式决定内容与可用性）

        PDF：页码缩略图；图片：同文件夹图片（缩略图 + 文件名，点击切换）；
        Markdown / TXT / HTML：既无页码也不做同文件夹文件列表，隐藏侧栏并禁用开关。
        """
        # ⚠️ 不能用 `not self.page_list`：PyQt6 里空的 QListWidget 布尔值为 False，
        # 会导致空列表时整段更新（含隐藏侧栏/置灰开关）被跳过。
        if not hasattr(self, 'page_list') or self.page_list is None:
            return

        # 开始页 / 空白标签页：没有页码也没有文件列表可显示，隐藏侧栏并禁用开关
        if not getattr(self, "current_file", None):
            self._set_nav_panel_visible(False)
            if hasattr(self, 'toggle_page_list_action'):
                self.toggle_page_list_action.setEnabled(False)
            return

        kind = getattr(self, "current_doc_kind", "pdf")

        # 切换文档/类型前：取消仍在途的图片缩略图异步任务，避免过期回调污染新列表
        self._cancel_image_thumbs()

        self.page_list.clear()

        # 侧栏仅 PDF / 图片可用：其它格式不列页码也不做同文件夹搜索，
        # 隐藏侧栏并禁用开关，避免展示与当前文档无关的内容。
        if kind not in ("pdf", "image"):
            self._set_nav_panel_visible(False)
            if hasattr(self, 'toggle_page_list_action'):
                self.toggle_page_list_action.setEnabled(False)
            return

        if kind == "image":
            # 图片：列出同文件夹图片（缩略图 + 文件名），点击切换
            self._fill_image_page_list()
            # 先启用开关再同步勾选态（_set_nav_panel_visible 只在 enabled 时同步勾选）
            if hasattr(self, 'toggle_page_list_action'):
                self.toggle_page_list_action.setEnabled(True)
            self._set_nav_panel_visible(True)
            return

        if hasattr(self, 'pdf_renderer') and self.pdf_renderer:
            count = self.pdf_renderer.get_page_count()
            for i in range(count):
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, i)
                item.setToolTip(f"第 {i + 1} 页")
                self.page_list.addItem(item)
                widget = PageThumbItem(i + 1)
                self.page_list.setItemWidget(item, widget)
                item.setSizeHint(widget.sizeHint())
            # 为当前 PDF 请求缩略图（独立预读子进程；放映模式跳过）
            self._request_thumbnails_for_current_doc(count)
            # 同步选中态边框（与当前页一致）
            self._on_page_list_current_changed(self.current_page)
        else:
            default_item = QListWidgetItem("打开文件后显示页面列表")
            default_item.setData(Qt.ItemDataRole.UserRole, -1)
            default_item.setToolTip("打开文件后显示页面列表")
            self.page_list.addItem(default_item)

        # PDF 分支：显式启用开关后再显示，保证勾选态与面板一致
        if hasattr(self, 'toggle_page_list_action'):
            self.toggle_page_list_action.setEnabled(True)
        self._set_nav_panel_visible(True)

    def _set_nav_panel_visible(self, visible):
        """统一设置左侧导航面板可见性（格式门控的唯一出口）。

        非 PDF / 图片格式（含开始页）无条件隐藏并置灰菜单开关，任何调用方
        传入 True 都不会让侧栏出现。
        """
        allowed = self._page_list_allowed()
        actual = bool(visible) and allowed
        if self.nav_panel is not None:
            self.nav_panel.setVisible(actual)
            self.nav_panel_visible = actual
        if hasattr(self, 'toggle_page_list_action'):
            self.toggle_page_list_action.setEnabled(allowed)
            self.toggle_page_list_action.setChecked(actual)

    # 侧栏项尺寸：与 ImageThumbItem.sizeHint() 保持一致。
    _IMG_SLOT = QSize(136, 136)

    def _fill_image_page_list(self):
        """用同文件夹图片填充左侧栏（缩略图 + 文件名，点击切换）。

        性能架构（针对 945 张真实照片目录）：
        1. **一次性建全部轻量数据项**：实测 945 个 QListWidgetItem 仅 0.003s。
           每项带文件名文字兜底，因此列表瞬间完整、绝不空白。
        2. **仅为可视区创建控件**：慢的是逐项 setItemWidget（O(n²)，945 项
           要 3.6s），改为滚动到哪才为哪几项建 ImageThumbItem（见
           _ensure_image_thumb_widget），控件总数恒定在一屏左右。
        3. **主线程绝不解码图片**：缩略图全部交线程池，且用 QImageReader
           缩放解码直接产出 232×192 小图，不全尺寸 decode。

        定位语义（本次修复的核心）：填完列表后必须把**当前图片所在行**设为
        当前行并滚动到视口居中，否则侧栏会停在列表顶部——当前图片既不在视野内、
        也没有选中描边。
        """
        if not hasattr(self, 'pdf_renderer') or not self.pdf_renderer:
            return
        folder_images = self.pdf_renderer.get_folder_images()
        cur = self.pdf_renderer.get_current_page()
        # 页码（1/N）以渲染器内部索引为准：图片模式下它才是「第几张」
        try:
            self.current_page = int(cur)
        except (TypeError, ValueError):
            cur = int(getattr(self, "current_page", 0))
        self._image_paths = folder_images
        self._image_thumb_state.clear()
        self._image_thumb_widgets = {}
        pl = self.page_list
        for i, path in enumerate(folder_images):
            base = os.path.basename(path)
            item = QListWidgetItem(base)   # 文件名文字兜底：无控件时也能看见
            item.setData(Qt.ItemDataRole.UserRole, i)
            item.setToolTip(base)
            item.setSizeHint(self._IMG_SLOT)
            pl.addItem(item)
        # 1) 立刻刷一遍描边（此时除当前项外都还没有控件，开销可忽略）
        self._on_page_list_current_changed(cur)
        # 2) 把当前图片行设为当前行 + 滚动到视口居中。
        #    setCurrentRow 只触发 currentRowChanged（→ 刷新描边），
        #    不会触发 itemClicked（→ _on_page_click），因此不会递归切图。
        self._center_image_page_row(cur)
        # 3) 布局 / 面板显示稳定后再校正一次位置，并为可视区建控件加载缩略图。
        #    侧栏刚由 _set_nav_panel_visible(True) 显示时视口尺寸可能还是 0，
        #    首次 scrollToItem 的落点会不准，故用两次单发定时器兜底（与既有
        #    缩略图刷新节奏一致）。
        # 两次单发兜底同样绑定窗口生命周期：标签页在 0/60ms 内被关闭时
        # 回调会被 sip 守卫拦下，不会再访问已删除的控件。
        self._defer(0, self._refresh_image_page_list_view)
        self._defer(60, self._refresh_image_page_list_view)

    def _center_image_page_row(self, index=None):
        """把侧栏「当前图片」行设为当前行并滚动到视口居中。

        Args:
            index: 目标行号；None 时按 ``current_page`` / 渲染器当前索引推断。

        Returns:
            定位成功返回 True；列表为空 / 索引越界 / 控件已销毁返回 False。

        说明：``setCurrentRow`` 只发出 ``currentRowChanged``（连接的是
        :meth:`_on_page_list_current_changed`，仅重绘描边），而切换图片走的是
        ``itemClicked`` → :meth:`_on_page_click`，因此这里不会递归切图。
        """
        if getattr(self, "current_doc_kind", "pdf") != "image":
            return False
        pl = getattr(self, "page_list", None)
        if pl is None or not getattr(self, "_image_paths", None):
            return False
        count = pl.count()
        if count <= 0 or count != len(self._image_paths):
            return False
        if index is None:
            renderer = getattr(self, "pdf_renderer", None)
            if renderer is not None and hasattr(renderer, "get_current_page"):
                try:
                    index = int(renderer.get_current_page())
                except (TypeError, ValueError):
                    index = int(getattr(self, "current_page", 0))
            else:
                index = int(getattr(self, "current_page", 0))
        try:
            index = int(index)
        except (TypeError, ValueError):
            return False
        if not (0 <= index < count):
            return False
        item = pl.item(index)
        if item is None:
            return False
        try:
            # 当前行 = 当前项：既让选中描边生效，也让键盘/无障碍焦点跟随
            if pl.currentRow() != index:
                pl.setCurrentRow(index)
            # 视口居中：保证 945 张图片目录下当前图片必然出现在视野中央
            pl.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)
        except (RuntimeError, AttributeError):
            return False
        return True

    def _refresh_image_page_list_view(self):
        """重新居中当前图片行，并为可视区创建控件 / 加载缩略图。

        由 :meth:`_fill_image_page_list` 的单发定时器（0ms / 60ms）调用，
        也可在侧栏从隐藏切回可见时复用：此时视口尺寸才真正可用。
        """
        self._center_image_page_row()
        self._update_visible_image_thumbnails()

    def _sync_image_view_after_page_change(self):
        """图片模式下翻页（首页/上一页/下一页/尾页、PgUp/PgDn）后的界面同步。

        * ``current_page`` 与渲染器内部索引对齐（图片模式 total_pages = 图片张数）；
        * ``current_file`` / 标签标题跟随当前图片（状态栏 1/N 与文件名才正确）；
        * 侧栏把新当前图片行居中并加载其缩略图。
        """
        if getattr(self, "current_doc_kind", "pdf") != "image":
            return
        renderer = getattr(self, "pdf_renderer", None)
        if renderer is None:
            return
        try:
            index = int(renderer.get_current_page())
            self.current_page = index
        except (AttributeError, TypeError, ValueError):
            index = int(getattr(self, "current_page", 0))
        new_file = getattr(renderer, "doc_path", None)
        if new_file and new_file != self.current_file:
            self.current_file = new_file
            try:
                self._set_current_tab_title(new_file)
            except RuntimeError:
                pass
        self._center_image_page_row(index)

    def _ensure_image_thumb_widget(self, index):
        """为某个 item 按需创建缩略图控件（仅可视区调用），返回控件。

        控件创建后缓存起来，滚动时不会重复构造；同时用文件名文字占位项
        切换为「缩略图 + 文件名」卡片，视觉连续。
        """
        widgets = getattr(self, "_image_thumb_widgets", None)
        if widgets is None:
            widgets = {}
            self._image_thumb_widgets = widgets
        w = widgets.get(index)
        if w is not None:
            return w
        pl = self.page_list
        item = pl.item(index)
        if item is None or index >= len(self._image_paths):
            return None
        base = os.path.basename(self._image_paths[index])
        try:
            w = ImageThumbItem(base)
            pl.setItemWidget(item, w)
            # 控件自带文件名 QLabel，清掉 item 的文字避免同一项重复绘制
            item.setText("")
            item.setSizeHint(self._IMG_SLOT)
            w.set_selected(index == getattr(self, "current_page", 0))
            widgets[index] = w
        except RuntimeError:
            _diag_trace("ensure_image_thumb_widget")
            return None
        return w

    # ── 图片缩略图懒加载（按侧栏滚动位置按需解码，避免 945 张同步卡死）──
    def _on_page_list_scrolled(self, value):
        """侧栏纵向滚动：重新计算可视区域，加载新进入视野的缩略图。"""
        self._update_visible_image_thumbnails()

    def _cancel_image_thumbs(self):
        """切换文档/文件夹前：自增代际、清空状态与路径。

        必须同时清空 ``_image_paths``：否则从 945 张图片目录切到 PDF 后，
        侧栏滚动 / Resize 仍会按旧路径继续提交图片解码任务，白白占满线程池
        并干扰 PDF 缩略图服务的回包（真机反馈「PDF 没有缩略图」的诱因之一）。
        """
        self._image_thumb_gen += 1
        self._image_thumb_state.clear()
        self._image_paths = []
        self._image_thumb_widgets = {}

    def _update_visible_image_thumbnails(self):
        """只加载「可视区域上下各扩展一屏」内的缩略图，其余保持占位。

        用 visualItemRect 判断每个 item 是否与视口相交（无需 QPoint），
        item 尚未布局时（首屏 QTimer 触发过早）退化为加载前若干项。
        """
        if not getattr(self, "_image_paths", None):
            return
        pl = self.page_list
        if pl.count() == 0 or pl.count() > len(self._image_paths):
            return
        vp = pl.viewport()
        vp_rect = vp.rect()
        top = vp_rect.top()
        bottom = vp_rect.bottom()
        buffer = vp_rect.height()  # 上下各预加载一屏，滚动时无缝
        gen = self._image_thumb_gen
        for i in range(pl.count()):
            item = pl.item(i)
            r = pl.visualItemRect(item)
            if r.isEmpty():
                # 布局未就绪：兜底处理首屏若干项，布局稳定后二次刷新补全
                in_view = i < 16
            else:
                in_view = (r.bottom() >= top - buffer and
                           r.top() <= bottom + buffer)
            if not in_view:
                continue
            # 只为可视区建控件（避免 945 个 QWidget）
            self._ensure_image_thumb_widget(i)
            st = self._image_thumb_state.get(i)
            # "failed" 是终态：不无限重试（否则坏文件会把线程池刷爆）
            if st not in ("pending", "loaded", "failed"):
                self._submit_image_thumb(i, gen)

    def _submit_image_thumb(self, index, gen):
        if index < 0 or index >= len(self._image_paths):
            return
        path = self._image_paths[index]
        self._image_thumb_state[index] = "pending"
        task = ImageThumbTask(index, path, gen, self._image_thumb_signals)
        self._image_thumb_pool.start(task)

    def _on_image_thumb_ready(self, index, gen, img):
        """缩略图解码完成：过期代际直接丢弃；否则写入对应占位控件。

        ``img`` 为 None 表示**确实解不出来**（损坏文件 / 缺解码器）：此时把
        该项标成「失败」占位（带对角叉），而不是留一块看不出所以然的白色方块。
        """
        if gen != self._image_thumb_gen:
            return
        pl = self.page_list
        if index < 0 or index >= pl.count():
            return
        item = pl.item(index)
        if item is None:
            return
        widget = pl.itemWidget(item)
        if isinstance(widget, ImageThumbItem):
            try:
                if img is None:
                    widget.set_failed()
                    self._image_thumb_state[index] = "failed"
                    return
                pm = QPixmap.fromImage(img)
                widget.set_thumbnail(pm)
                self._image_thumb_state[index] = "loaded"
            except RuntimeError:
                # 控件已被删除（clear 后挂起回调）——静默忽略
                _diag_trace("on_image_thumb_ready")

    # ── 缩略图预读服务（Phase 2：独立子进程 + 空闲 EcoQoS）──────────────
    # 单个主进程共享一个 ThumbnailService（懒启动），由它对每个文档维护
    # 独立的 doc_id，子进程崩溃时自动回退进程内渲染。
    _THUMB_MAX_PAGES = 300

    def _get_thumb_service(self):
        """懒创建并连接缩略图预读服务（仅创建一次）。"""
        if getattr(self, "_thumb_service", None) is None:
            try:
                from gui.thumbnail_service import ThumbnailService
                self._thumb_service = ThumbnailService(parent=self)
                self._thumb_service.thumbnail_ready.connect(
                    self._on_thumbnail_ready)
            except Exception as e:
                print("创建缩略图预读服务失败，左侧栏将无缩略图: %s" % e)
                self._thumb_service = None
        return self._thumb_service

    def _request_thumbnails_for_current_doc(self, count):
        """为当前打开的 PDF 请求各页缩略图（交给独立预读子进程）。

        放映子进程、Markdown 文档、非法页数均直接跳过。

        按"距当前页的距离"排序后**分批**下发：当前页附近的缩略图最先出现
        （原来是从第 1 页按序慢慢爬，首屏迟迟没有缩略图）。
        """
        if getattr(self, "_slideshow_mode", False):
            return
        if getattr(self, "current_doc_kind", "pdf") != "pdf":
            return
        if not (isinstance(count, int) and count > 0):
            return
        path = getattr(self, "current_file", None)
        if not path:
            return
        svc = self._get_thumb_service()
        if svc is None:
            return
        doc_id = self._current_doc_id
        svc.open_doc(doc_id, path, count)
        cap = min(count, self._THUMB_MAX_PAGES)
        try:
            current = int(getattr(self, "current_page", 0) or 0)
        except Exception:
            current = 0
        order = sorted(range(cap), key=lambda p: (abs(p - current), p))
        batch = 16
        for i in range(0, len(order), batch):
            svc.request_pages(doc_id, order[i:i + batch])
        # 兜底：若 1.5s 后首屏附近页面仍无回包（子进程静默失败/中文路径
        # 编码问题等），自动转进程内渲染，避免侧栏永远停在占位框。
        if hasattr(svc, "fallback_if_missing"):
            svc.fallback_if_missing(doc_id, order[:min(12, len(order))])

    def _on_thumbnail_ready(self, doc_id, page, png_bytes, pw=0, ph=0):
        """缩略图就绪（可能来自子进程或进程内回退）：写入左侧页码栏对应项。

        pw/ph 为 worker 回传的实际像素尺寸：据此设置 QPixmap 的
        devicePixelRatio，让缩略图在高 DPI 屏上按 1:1 显示而不被拉伸模糊。

        这里只入队，由 :meth:`_flush_pending_thumbs` 统一批量应用，避免数百页
        连续到达时反复重绘列表（重绘风暴是"预览读起来卡"的主因之一）。
        """
        # 只应用当前文档的缩略图（标签页切换后旧文档的回包应丢弃）
        if doc_id != getattr(self, "_current_doc_id", 0):
            return
        pending = getattr(self, "_pending_thumbs", None)
        if pending is None:
            pending = {}
            self._pending_thumbs = pending
        pending[page] = (png_bytes, pw, ph)
        self._schedule_thumb_flush()

    def _schedule_thumb_flush(self):
        """安排一次（40ms 内的）批量刷新，避免逐页重绘。"""
        timer = getattr(self, "_thumb_flush_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(40)
            timer.timeout.connect(self._flush_pending_thumbs)
            self._thumb_flush_timer = timer
        if not timer.isActive():
            timer.start()

    def _flush_pending_thumbs(self):
        """把待应用的缩略图批量写入页码栏对应项。"""
        pending = getattr(self, "_pending_thumbs", None)
        if not pending:
            return
        self._pending_thumbs = {}
        try:
            for page, (png_bytes, pw, ph) in pending.items():
                if not (0 <= page < self.page_list.count()):
                    continue
                pm = QPixmap()
                if not pm.loadFromData(QByteArray(png_bytes)):
                    continue
                # 不再手动设置 devicePixelRatio：worker 已按 2 倍倍率渲染（请求
                # 尺寸 ×2），下面的 set_thumbnail 会按 QLabel 逻辑尺寸等比缩放，
                # 所见即整页缩略图；源为 2 倍分辨率，缩到逻辑尺寸后在高 DPI 屏上
                # 仍清晰。此前的 dpr=pw/THUMB_W 写法在 DPR≈1.5 等高分屏上会导致
                # 缩略图被二次换算而裁剪/空白（用户机即 Redmi Book DPR≈1.5）。
                item = self.page_list.item(page)
                if item is None:
                    continue
                widget = self.page_list.itemWidget(item)
                if widget is not None:
                    widget.set_thumbnail(pm)
        except Exception as e:
            print("应用缩略图失败: %s" % e)

    def _on_page_list_current_changed(self, row):
        """当前页变化 / 选择变化时刷新各预览项的选中边框。"""
        # ⚠️ PyQt6 中空 QListWidget 的 bool() 为 False，不能用 `not self.page_list`。
        if not hasattr(self, 'page_list') or self.page_list is None:
            return
        for i in range(self.page_list.count()):
            item = self.page_list.item(i)
            if item is None:
                continue
            widget = self.page_list.itemWidget(item)
            if widget is not None:
                widget.set_selected(i == row)

    def _select_current_page_in_list(self):
        """在左侧页面列表中高亮当前页"""
        # ⚠️ PyQt6 中空 QListWidget 的 bool() 为 False，不能用 `not self.page_list`。
        if not hasattr(self, 'page_list') or self.page_list is None:
            return
        if 0 <= self.current_page < self.page_list.count():
            self.page_list.setCurrentRow(self.current_page)
        
    def _set_current_tab_title(self, file_path):
        """按文件路径刷新当前标签页标题（去扩展名 + 省略显示）。"""
        idx = self.tab_widget.currentIndex()
        if idx < 0:
            return
        name = os.path.splitext(os.path.basename(file_path))[0]
        max_length = 15
        if len(name) > max_length:
            name = name[:max_length - 3] + "..."
        self.tab_widget.setTabText(idx, name)

    def _on_page_click(self, item):
        """页面列表点击：仅按页码 / 图片索引切换，不再打开同文件夹其它文件。"""
        role = item.data(Qt.ItemDataRole.UserRole)
        # 仅接受非负整数页码；旧版「同文件夹文件条目」哨兵已彻底移除。
        if role is None:
            return
        try:
            page_index = int(role)
        except (TypeError, ValueError):
            return
        if page_index < 0:
            return
        self.current_page = page_index
        if hasattr(self, 'pdf_renderer') and self.pdf_renderer is not None:
            self.pdf_renderer.go_to_page(page_index)
        # 图片查看：点击切到同文件夹另一张图，需同步 current_file / 标题 / 状态栏
        if getattr(self, "current_doc_kind", "pdf") == "image":
            new_file = getattr(self.pdf_renderer, "doc_path", None)
            if new_file and new_file != self.current_file:
                self.current_file = new_file
                self._set_current_tab_title(new_file)
        self._update_status_bar()

    def _toggle_page_list(self, *args):
        """显示/隐藏页面列表（非 PDF / 图片一律强制隐藏，任何入口都不可唤出）。"""
        if not self._page_list_allowed():
            self._set_nav_panel_visible(False)
            return
        if self.nav_panel is not None:
            self._set_nav_panel_visible(not self.nav_panel.isVisible())
    
    def _set_hand_interaction(self):
        """设置手型工具"""
        if getattr(self, 'pdf_renderer', None) is not None:
            self.pdf_renderer.set_hand_mode(True)
        self.interaction_hand_action.setChecked(True)
        self.interaction_select_action.setChecked(False)
        self._update_zoom_hint()

    def _set_select_interaction(self):
        """设置选择工具"""
        if getattr(self, 'pdf_renderer', None) is not None:
            self.pdf_renderer.set_hand_mode(False)
        self.interaction_select_action.setChecked(True)
        self.interaction_hand_action.setChecked(False)
        self._update_zoom_hint()

    def _toggle_zoom_mode(self):
        """缩放模式开关：关闭后手型模式与选择模式均无法缩放（滚轮/菜单/快捷键全失效）"""
        self.zoom_enabled = bool(self.zoom_mode_action.isChecked())
        if hasattr(self, 'pdf_renderer') and self.pdf_renderer is not None:
            self.pdf_renderer.set_zoom_enabled(self.zoom_enabled)
        self._update_menu_states()
        self._update_zoom_hint()

    def _update_zoom_hint(self):
        """右下角缩放说明随当前交互模式 / 缩放开关更新

        文案必须与 ``pdf_renderer.PDFGraphicsView.wheelEvent`` 的真实行为保持一致：

        * **缩放禁用** (``zoom_enabled=False``)：任何模式下滚轮都退化为
          默认平移/滚动（``super().wheelEvent``），绝不缩放。
        * **手型模式** (``hand_mode=True``)：普通滚轮平移/滚动页面；
          仅 ``Ctrl/⌘+滚轮`` 才以光标为中心缩放。
        * **选择模式** (``hand_mode=False``)：滚轮始终以光标为中心缩放
          （按不按 Ctrl 无差别）。
        """
        if not hasattr(self, 'zoom_hint_label'):
            return
        if not self.zoom_enabled:
            self.zoom_hint_label.setText("缩放已禁用（菜单「缩放模式」可开启）")
            return
        if self.interaction_hand_action.isChecked():
            self.zoom_hint_label.setText("手型模式：滚轮平移页面，Ctrl+滚轮 缩放")
        else:
            self.zoom_hint_label.setText("选择模式：滚轮以光标为中心缩放")

    # ══════════════════════════════════════════════════════════
    #  阅读模式批注（主窗口）
    # ══════════════════════════════════════════════════════════

    def _annotation_available(self):
        """当前是否具备批注条件：仅 PDF + 渲染视图存在 + 批注模块可用。"""
        return bool(
            AnnotationLayer is not None
            and AnnotationToolbar is not None
            and self.current_file
            and getattr(self, "current_doc_kind", "pdf") == "pdf"
            and getattr(self, "pdf_renderer", None) is not None
            and getattr(self.pdf_renderer, "view", None) is not None)

    def _toggle_annotation(self, checked):
        """菜单「批注模式」开关（checkable action 会传入勾选态）。"""
        self._set_annotation_active(bool(checked))

    def _set_annotation_active(self, on):
        """开启 / 关闭阅读模式批注。

        开启：把 AnnotationLayer 覆盖到 PDFGraphicsView 视口、捕获鼠标/笔事件，
              顶部显示批注工具条；关闭：隐藏工具条、层恢复鼠标透明，
              但已绘制笔画仍可见，事件穿透回渲染视图（缩放/平移/翻页不受影响）。
        """
        on = bool(on)
        if on and not self._annotation_available():
            self._set_status("批注仅支持 PDF 文档。")
            on = False
        self.annotation_active = on

        layer = (self._attach_annotation_layer() if on
                 else getattr(self, "annotation_layer", None))
        if layer is not None:
            try:
                layer.set_active(on)
                layer.set_page(max(0, int(getattr(self, "current_page", 0) or 0)))
                layer.sync_geometry()
                layer.raise_()
            except RuntimeError:
                self._detach_annotation_layer()

        toolbar = getattr(self, "annotation_toolbar", None)
        if toolbar is not None:
            toolbar.setVisible(on)
            if on:
                self._sync_annotation_toolbar_geometry()
                toolbar.raise_()

        action = getattr(self, "annotation_action", None)
        if action is not None:
            action.blockSignals(True)
            try:
                action.setChecked(on)
            finally:
                action.blockSignals(False)

    def _attach_annotation_layer(self):
        """确保当前 PDF 标签页有覆盖在视口上的批注层，并返回它。

        每个 PDFGraphicsView 各持有一个层（``self._annotation_layers``），
        因此多标签页切换时笔画不会串到别的文档；层以视口为父控件，几何与
        视口完全重合，用 ``mapToScene / mapFromScene`` 存场景坐标。
        """
        if not self._annotation_available():
            self._detach_annotation_layer()
            return None
        gview = self.pdf_renderer.view
        try:
            vp = gview.viewport()
        except RuntimeError:
            return None
        if vp is None:
            return None

        # 清理已被 Qt 销毁的旧层（关闭标签页后其视口不复存在）
        for key, old_layer in list(self._annotation_layers.items()):
            try:
                old_layer.parent()
            except RuntimeError:
                self._annotation_layers.pop(key, None)

        layer = self._annotation_layers.get(gview)
        if layer is not None:
            try:
                if layer.parent() is vp:
                    self.annotation_layer = layer
                    self._annotation_viewport = vp
                    layer.sync_geometry()
                    layer.raise_()
                    return layer
            except RuntimeError:
                self._annotation_layers.pop(gview, None)

        old_vp = getattr(self, "_annotation_viewport", None)
        if old_vp is not None and old_vp is not vp:
            try:
                old_vp.removeEventFilter(self)
            except RuntimeError:
                pass

        layer = AnnotationLayer(gview, vp)
        layer.set_page(max(0, int(getattr(self, "current_page", 0) or 0)))
        layer.set_active(bool(getattr(self, "annotation_active", False)))
        layer.setVisible(True)
        layer.sync_geometry()
        layer.raise_()
        self._annotation_layers[gview] = layer
        self.annotation_layer = layer
        self._annotation_viewport = vp
        try:
            vp.installEventFilter(self)
        except RuntimeError:
            pass
        return layer

    def _detach_annotation_layer(self):
        """断开当前批注层引用（不删除各标签页自己的层对象）。"""
        vp = getattr(self, "_annotation_viewport", None)
        if vp is not None:
            try:
                vp.removeEventFilter(self)
            except RuntimeError:
                pass
        self.annotation_layer = None
        self._annotation_viewport = None

    def _sync_annotation_page(self):
        """切页 / 切标签页时同步批注层：重挂到当前视口并切换到当前页。"""
        if getattr(self, "annotation_layer", None) is None:
            return
        layer = self._attach_annotation_layer()
        if layer is not None:
            try:
                layer.set_page(max(0, int(getattr(self, "current_page", 0) or 0)))
            except RuntimeError:
                self._detach_annotation_layer()

    def _sync_annotation_toolbar_geometry(self):
        """同步批注工具条几何。

        * ``dock_mode == "top"``（默认）：停靠在**文档标签页栏下方**居中
          —— 标签页栏（``self.tab_widget``）的底部 + 8px 间距，而不是
          「内容区顶部 + 12」（那会压在标签页栏上 / 显得割裂）。
        * ``dock_mode == "free"``：用户拖走后的位置**保持不动**，只在越出
          窗口可视范围时夹回（``clamp_into_window``），不再被拉回停靠位。

        不占布局、不影响页面视口。
        """
        toolbar = getattr(self, "annotation_toolbar", None)
        if toolbar is None or not toolbar.isVisible():
            return
        try:
            # 自由拖动模式：保留用户拖到的位置，只做越界夹取
            if getattr(toolbar, "dock_mode", "top") == "free":
                clamp = getattr(toolbar, "clamp_into_window", None)
                if callable(clamp):
                    clamp()
                toolbar.raise_()
                return

            cw = self.centralWidget()
            base = cw.geometry() if cw is not None else self.rect()
            hint = toolbar.sizeHint()
            width = max(int(hint.width()), 380)
            height = max(int(hint.height()), 36)
            x = base.x() + max(0, (base.width() - width) // 2)
            # 停靠基线：文档标签页栏底部 + 8px（标签页栏不可见时退回内容区顶部）
            y = base.y() + 12
            tabs = getattr(self, "tab_widget", None)
            if tabs is not None:
                try:
                    if tabs.isVisible():
                        # tab_widget 的底部（相对主窗口）→ 转成 centralWidget 坐标
                        tabs_bottom = tabs.mapTo(cw, QPointF(0, tabs.height())).y()
                        y = tabs_bottom + 8
                except RuntimeError:
                    pass
            toolbar.setGeometry(x, y, width, height)
            toolbar.raise_()
        except RuntimeError:
            pass

    def _sync_annotation_geometry(self):
        """窗口 / 视口尺寸变化时同步批注层与工具条几何。"""
        self._sync_annotation_toolbar_geometry()
        layer = getattr(self, "annotation_layer", None)
        if layer is None:
            return
        try:
            layer.sync_geometry()
            layer.raise_()
        except RuntimeError:
            self._detach_annotation_layer()

    def _annotation_set_tool(self, tool):
        layer = getattr(self, "annotation_layer", None)
        if layer is None:
            return
        try:
            layer.set_tool(tool)
        except RuntimeError:
            return
        toolbar = getattr(self, "annotation_toolbar", None)
        if toolbar is not None:
            toolbar.set_current_tool(tool)

    def _annotation_set_color(self, color):
        layer = getattr(self, "annotation_layer", None)
        if layer is None:
            return
        try:
            layer.set_color(color)
        except RuntimeError:
            return
        toolbar = getattr(self, "annotation_toolbar", None)
        if toolbar is not None:
            toolbar.set_current_color(color)

    def _annotation_undo(self):
        layer = getattr(self, "annotation_layer", None)
        if layer is not None:
            try:
                layer.undo()
            except RuntimeError:
                pass

    def _annotation_clear_page(self):
        layer = getattr(self, "annotation_layer", None)
        if layer is not None:
            try:
                layer.clear_page()
            except RuntimeError:
                pass

    def _annotation_clear_all(self):
        layer = getattr(self, "annotation_layer", None)
        if layer is not None:
            try:
                layer.clear_all()
            except RuntimeError:
                pass

    # ══════════════════════════════════════════════════════════
    #  左侧栏深浅主题
    # ══════════════════════════════════════════════════════════

    def _init_side_panel_theme(self):
        """构造时应用一次主题样式，并接上 Qt6.5+ 的主题切换信号。"""
        self._apply_side_panel_theme(force=True)
        try:
            app = QApplication.instance()
            hints = app.styleHints() if app is not None else None
            if hints is not None and hasattr(hints, "colorSchemeChanged"):
                hints.colorSchemeChanged.connect(
                    lambda *_args: self._apply_side_panel_theme())
        except Exception as e:
            print(f"监听系统主题变化失败: {e}")

    def _apply_side_panel_theme(self, force=False):
        """按当前系统主题刷新侧栏 / 列表 / 缩略图卡片配色。

        云母生效时（``_gpu_mica_active``）背景改用半透明配色，并在主题切换时
        同步刷新 MicaBackdrop 的深浅色（不重复设置窗口半透明属性）。
        """
        global _CURRENT_DARK_MODE
        dark = bool(_is_dark_mode())
        _CURRENT_DARK_MODE = dark
        nav = getattr(self, "nav_panel", None)
        page_list = getattr(self, "page_list", None)
        if nav is None or page_list is None:
            return
        translucent = bool(getattr(self, "_gpu_mica_active", False))
        if (not force and not translucent
                and getattr(self, "_side_panel_dark", None) == dark
                and getattr(self, "_side_panel_translucent", None) == translucent):
            return
        self._side_panel_dark = dark
        self._side_panel_translucent = translucent
        try:
            nav_css, list_css = _build_side_panel_stylesheet(dark, translucent)
            nav.setStyleSheet(nav_css)
            page_list.setStyleSheet(list_css)
            for i in range(page_list.count()):
                item = page_list.item(i)
                widget = page_list.itemWidget(item) if item is not None else None
                if widget is not None:
                    _thumb_item_apply_theme(widget, dark)
            for widget in list(
                    getattr(self, "_image_thumb_widgets", {}).values()):
                _thumb_item_apply_theme(widget, dark)
        except RuntimeError:
            pass
        # 开始页（「最近打开」按钮式条目 / 标题 / 空态文案）同样跟随主题，
        # 否则切到深色后开始页仍是「浅色底 + 深色字」的错配。
        for _index, _data in list(getattr(self, "tabs", {}).items()):
            page = _data.get("start_page")
            if page is None:
                continue
            try:
                page.apply_theme(dark)
            except (RuntimeError, AttributeError):
                pass
        # 云母：主题深浅变了要同步 DWM 的深浅色属性（apply 幂等，失败不影响运行）
        if translucent:
            backdrop = getattr(self, "_mica_backdrop", None)
            if backdrop is not None:
                try:
                    hwnd = int(backdrop.hwnd or self.winId())
                    if hwnd:
                        backdrop.apply(hwnd, dark, backdrop=_BACKDROP_TYPE)
                except Exception:
                    pass
            # 薄纱配色（菜单栏 / 状态栏 / 标签页 / 开始页根背景）也要跟着换，
            # 否则深色主题下这些区域仍是浅色薄纱（只改侧栏是不够的）。
            try:
                self._apply_mica_veil(dark)
            except Exception:
                pass

    def changeEvent(self, event):
        """系统主题 / 调色板 / 样式变化的兜底刷新（无 colorSchemeChanged 时生效）。

        同时处理**窗口最大化状态变化**（``WindowStateChange``）：按设置项
        「在全屏模式下禁用模糊透明效果」在「最大化 → 还原」之间切换材质。

        延迟一拍执行并用重入标记防抖：应用样式表本身会派发 StyleChange /
        PaletteChange，若同步再改样式会形成事件回环。
        """
        super().changeEvent(event)
        try:
            event_type = int(event.type())
        except Exception:  # noqa: BLE001
            return
        if event_type == _WINDOW_STATE_CHANGE_VALUE:
            self._handle_window_state_change()
            return
        try:
            if event_type not in _THEME_EVENT_VALUES:
                return
            if getattr(self, "_theme_refresh_pending", False):
                return
            self._theme_refresh_pending = True
            self._defer(0, self._deferred_theme_refresh)
        except Exception:
            pass

    def _handle_window_state_change(self):
        """F11 全屏 / 退出全屏 → 按设置切换模糊透明材质。

        语义（设置项「在全屏模式下禁用模糊透明效果」）：
          * 全屏 + 开关开 → 回滚材质（不透明背景，无任何透明效果）；
          * 退出全屏 + 开关开 → 重新挂上材质；
          * 开关关 → 两种状态都**不动**材质。

        ⚠️ 这里的「全屏」= **F11 全屏 / 菜单「查看 → 全屏」**
        （``showFullScreen()``，判定用 ``isFullScreen()``），
        **不是**窗口最大化（``isMaximized()``）——用户 2026-12-12 澄清过。
        放映模式恒定不显示任何透明模糊效果（由 ``_slideshow_mode`` 守卫负责）。
        """
        if getattr(self, "_slideshow_mode", False):
            return
        if getattr(self, "_in_window_state_change", False):
            return              # 重入（_recreate_for_mica 内部 setWindowState）
        try:
            if not self.config.is_disable_blur_in_fullscreen():
                return          # 开关关闭 → 两种状态都不动材质
        except Exception:  # noqa: BLE001 - 读配置失败按“不处理”处理
            return
        fullscreen = bool(self.isFullScreen()) or bool(
            self.windowState() & window_state_flag("WindowFullScreen"))
        previous = bool(getattr(self, "_was_fullscreen", False))
        if fullscreen == previous:
            return              # 状态未变 → 不动材质
        self._in_window_state_change = True
        self._was_fullscreen = fullscreen
        try:
            if fullscreen:
                # 全屏：撤掉材质 + 表面（回滚为不透明）
                self._rollback_mica_surface()
            else:
                # 退出全屏：重新预置表面并挂上材质
                self._recreate_for_mica(True, caps=getattr(
                    self, "_last_gpu_caps", None))
        except Exception as exc:  # noqa: BLE001 - 绝不因状态变化拖垮窗口
            print("[gpu] 窗口全屏状态变化处理失败: %r" % (exc,))
        finally:
            self._in_window_state_change = False

    def _deferred_theme_refresh(self):
        self._theme_refresh_pending = False
        # 不加 force：_side_panel_dark 未变时直接跳过，天然打断回环
        self._apply_side_panel_theme()

    def _mouse_in_viewer(self):
        """鼠标是否位于 PDF 视图窗口内（用于限定上下键翻页的作用范围）"""
        r = getattr(self, 'pdf_renderer', None)
        if r is not None and hasattr(r, 'view') and r.view is not None:
            try:
                return bool(r.view.underMouse())
            except Exception:
                return False
        return False
    
    def _toggle_fullscreen(self):
        """切换全屏"""
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
    
    def _start_slideshow(self):
        """进入 PPT 式全屏放映（拉起独立的放映子进程）

        放映在独立进程运行（AUMID=Lake View 放映进程），主进程不进入全屏；
        放映子进程退出即结束，互不干扰。子进程拉起失败则降级为当前进程内放映。
        """
        if getattr(self, "current_doc_kind", "pdf") != "pdf":
            self.status_bar.showMessage("仅 PDF 文档支持放映。", 3000)
            return
        if QT_VERSION == 5:
            self.status_bar.showMessage("放映功能仅在 M 版（Windows 11 25H2+）提供，请升级。", 5000)
            return
        if not self.current_file:
            return
        # 防止重复拉起多个放映进程：已有放映进程在运行则不再新建
        proc = getattr(self, "_slideshow_proc", None)
        if proc is not None:
            if proc.poll() is None:
                self.status_bar.showMessage("放映已在运行中。", 2000)
                return
            self._slideshow_proc = None
        # 以独立进程放映：把当前文档与所在页交给放映子进程全屏播放
        if not self._launch_slideshow_process(self.current_file, self.current_page):
            # 子进程拉起失败（如解释器缺失）：降级为当前进程内放映，保证可用
            slideshow = getattr(self, 'slideshow', None)
            if slideshow is not None and not slideshow.is_active():
                if not slideshow.start():
                    self.status_bar.showMessage("无法进入放映：请先打开一个 PDF 文件", 3000)

    def _launch_slideshow_process(self, filepath, start_page=0):
        """拉起独立的放映子进程全屏播放指定文档。

        命令行：``[sys.executable] [viewer脚本] --slideshow <file> --page <n>``
        打包后 sys.executable 即 view.exe，不需要脚本路径。

        Returns:
            bool: 子进程是否成功启动（启动成功不代表放映一定成功，
                  放映中的异常由子进程自行处理）
        """
        try:
            import subprocess
        except Exception:
            return False
        try:
            page = int(start_page or 0)
        except (TypeError, ValueError):
            page = 0
        try:
            if getattr(sys, "frozen", False):
                # 打包：view.exe --slideshow ...
                cmd = [sys.executable, "--slideshow", filepath,
                       "--page", str(page)]
            else:
                # 开发：python <viewer.py> --slideshow ...
                main_file = getattr(sys.modules.get("__main__"), "__file__", None)
                if not main_file:
                    return False
                cmd = [sys.executable, main_file, "--slideshow", filepath,
                       "--page", str(page)]
            # 后台独立进程；Windows 下隐藏可能弹出的控制台窗口
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._slideshow_proc = subprocess.Popen(
                cmd, close_fds=True, creationflags=creationflags)
            return True
        except Exception as e:
            print(f"启动放映子进程失败: {e}")
            return False

    def _show_slideshow_settings(self):
        """显示放映设置对话框（自动翻页 / 间隔 / 循环）"""
        if QT_VERSION == 5:
            self.status_bar.showMessage("放映功能仅在 M 版（Windows 11 25H2+）提供，请升级。", 5000)
            return
        slideshow = getattr(self, 'slideshow', None)
        if slideshow is None:
            QMessageBox.critical(self, "放映设置", "放映功能未初始化")
            return
        if slideshow.show_settings_dialog():
            self.status_bar.showMessage("放映设置已保存", 3000)
    
    def showEvent(self, event):
        """窗口显示事件：云母的 DWM 属性只在此之后写才有效。

        两段式时序（真机探针 V5 定案）：
            * ``WA_TranslucentBackground`` + palette/central 透明必须在
              ``show()`` **之前**设置（Qt 只在创建原生窗口时把 alpha 表面
              申请给 DWM）；
            * ``DwmSetWindowAttribute(38, 2)`` + ``DwmExtendFrameIntoClientArea(-1)``
              必须在窗口真正映射之后写，所以放在这里。

        这里**同步**调用 :meth:`_apply_mica_after_show`（不再延迟到事件循环）：
        DWM 属性写入是微秒级，而 0 延迟定时器仍要等事件循环转一圈 —— 那一圈
        里窗口已经被绘制出来，用户看到的就是「半透明但无材质」的**黑帧**
        （现象：先 Mica → 再黑一次 → 最后才是透明模糊）。

        Args:
            event: Qt 的 ``QShowEvent``；``spontaneous()`` 为真表示是系统触发的
                重绘/还原，不是我们主动 show，此时不重复挂 DWM。
        """
        super().showEvent(event)
        # 首次显示时把窗口居中到**屏幕可用区**（不是整屏）：
        # Qt 默认按整屏几何放置，而任务栏占据可用区底部，导致窗口视觉偏下
        # （2026-12-12 真机反馈「位置偏下」）。可用区已扣除任务栏，
        # 以它居中才会看起来在正中。只做一次，之后尊重用户拖动。
        if not getattr(self, "_initial_centered", False):
            self._initial_centered = True
            try:
                _scr = QGuiApplication.primaryScreen()
                if _scr is not None:
                    _avail = _scr.availableGeometry()
                    _fg = self.frameGeometry()
                    _fg.moveCenter(_avail.center())
                    # 略微上移：视觉重心在上方更舒服（且避开任务栏视觉重量）
                    _top = max(_avail.top(), _fg.top() - int(_avail.height() * 0.03))
                    self.move(_fg.left(), _top)
            except Exception as _exc:  # noqa: BLE001 - 定位失败不影响启动
                print("[ui] 窗口居中失败: %r" % (_exc,))
        if event.spontaneous():
            return
        # PySide6：不申请 alpha 表面（材质 DWM 调用不可靠），背景由样式绘制；
        # 若样式不绘制背景就会整窗纯黑 —— 这里显式铺一层不透明底色兜底。
        try:
            from utils.qt_binding import IS_PYSIDE6
            # 只在「材质没挂上」时才铺不透明底色 —— 材质生效时铺底色会把
            # 磨砂效果整片盖住（用户看到的就是纯白/纯灰，等于没有云母）。
            if (IS_PYSIDE6 and not getattr(self, "_gpu_mica_active", False)
                    and not getattr(self, "_opaque_bg_applied", False)):
                self._opaque_bg_applied = True
                from gui._qt_compat import QColor as _QC, QPalette as _QP
                _light = _QC(0xF3, 0xF3, 0xF3)
                for _w in (self, self.centralWidget()):
                    if _w is None:
                        continue
                    _pal = _w.palette()
                    _pal.setColor(_QP.ColorRole.Window, _light)
                    _pal.setColor(_QP.ColorRole.Base, _QC(0xFF, 0xFF, 0xFF))
                    _w.setPalette(_pal)
                    _w.setAutoFillBackground(True)
                # ⚠️ 光设窗口/central 底色还不够：本环境 baseStyle 是 QCommonStyle
                #    （抽象基类），它**不绘制 QMenuBar / QTabBar 的背景** → 顶部
                #    菜单栏与标签栏空白处直接透出桌面（真机截图确认）。
                #    这里用**控件级** QSS 只补这几个区域的底色与交互反馈；
                #    绝不挂 app 级样式表（那会让全部控件偏离原生观感，且会洗白
                #    滚动条与勾选框）。选择器限死 QMenuBar / QTabBar / QPushButton。
                self.setStyleSheet("""
                QMenuBar { background-color: #F3F3F3; }
                QMenuBar::item { padding: 4px 10px; border-radius: 4px; background: transparent; }
                QMenuBar::item:selected { background-color: #E3E7ED; }
                QMenuBar::item:pressed { background-color: #D5DAE3; }
                QTabBar { background-color: #F3F3F3; }
                QTabBar::tab { background-color: #F3F3F3; padding: 5px 12px; }
                QTabBar::tab:hover { background-color: #E8ECF2; }
                QTabBar::tab:selected { background-color: #FFFFFF; }
                QPushButton { padding: 4px 14px; border-radius: 4px; }
                QPushButton:hover { background-color: #E3E7ED; }
                QPushButton:pressed { background-color: #D5DAE3; }
                """)
        except Exception as _exc:  # noqa: BLE001 - 兜底失败不影响启动
            print("[gpu] 铺不透明底色失败: %r" % (_exc,))
        if not getattr(self, "_mica_surface_prepared", False):
            return
        self._mica_surface_shown = True
        if getattr(self, "_suppress_mica_reapply", False):
            return          # 正在做表面重建（hide→show），由调用方显式挂载
        # 自动检查更新：首次显示后 8 秒起一次后台检查（静默、失败不影响使用）
        # 清理"已应用过"的 pending_update（新版本启动时 READY 版本 ≤ 当前版本）。
        # 不做这一步，更新应用后 pending 会一直留着，主程序反复提示"有更新"。
        if not getattr(self, "_pending_cleaned", False):
            self._pending_cleaned = True
            try:
                from utils.lkp_package import cleanup_applied_pending
                removed = cleanup_applied_pending()
                if removed:
                    _trace("已清理过期 pending_update: %r" % (removed,))
            except Exception:  # noqa: BLE001 - 清理失败不影响启动
                pass

        # 语言包自动装载：安装包只带内置简中，首次启动按系统主语言下载
        if not getattr(self, "_langpack_scheduled", False):
            self._langpack_scheduled = True
            QTimer.singleShot(15000, self._auto_install_system_langpack)

        if not getattr(self, "_auto_update_scheduled", False):
            self._auto_update_scheduled = True
            try:
                from PySide6.QtCore import QTimer as _Timer
                _Timer.singleShot(8000, self._auto_check_update)
            except Exception:  # noqa: BLE001 - PyQt5 环境同样有 QTimer，失败只是不自动查
                try:
                    from PyQt5.QtCore import QTimer as _Timer5
                    _Timer5.singleShot(8000, self._auto_check_update)
                except Exception:
                    pass

        # 多语言：界面构建完毕、窗口已显示后统一替换静态 UI 文本。
        # 必须放在 showEvent（不是 __init__）：菜单/工具栏/页签都已创建，
        # 且此时控件未释放。简体中文是源语言，函数内部会直接返回。
        try:
            from utils.i18n import translate_widget_tree
            translate_widget_tree(self)
        except Exception:  # noqa: BLE001 - 翻译失败不影响使用
            pass

        if self._apply_mica_after_show():
            self._gpu_mica_active = True
            # ⚠️ 材质刚挂上 → 必须**补应用一次视图透明**。
            #    带文件启动时 `_display_document` 早于 showEvent 执行，那时
            #    `_gpu_mica_active` 仍是 False，_apply_view_blur_transparent
            #    的守卫会把它强制成不透明；若不在这里补一次，用户看到的
            #    永远是实心灰背景（2026-12-12 截图为证）。
            try:
                self._apply_view_blur_transparent(
                    bool(self.view_blur_action.isChecked())
                    if getattr(self, "view_blur_action", None) is not None
                    else bool(self.config.is_view_blur_transparent()))
            except Exception:  # noqa: BLE001 - 不影响启动
                pass

    def closeEvent(self, event):
        """关闭窗口前先退出放映，确保定时器与浮层不残留"""
        try:
            slideshow = getattr(self, 'slideshow', None)
            if slideshow is not None:
                slideshow.stop()
        except Exception as e:
            print(f"关闭窗口时退出放映失败: {e}")
        # 终止仍在运行的放映子进程，避免残留孤儿进程
        sp = getattr(self, "_slideshow_proc", None)
        if sp is not None:
            try:
                if sp.poll() is None:
                    sp.terminate()
            except Exception:
                pass
        # 关闭缩略图预读子进程（命令其退出并回收资源）
        svc = getattr(self, "_thumb_service", None)
        if svc is not None:
            try:
                svc.shutdown()
            except Exception as e:
                print(f"关闭缩略图预读服务失败: {e}")
        # 等待仍在运行的「保存为图片」后台线程结束，避免
        # "QThread: Destroyed while thread is still running" 直接 abort 进程
        for worker in list(getattr(self, "_save_workers", []) or []):
            try:
                if worker.isRunning():
                    worker.wait(10000)
            except RuntimeError:
                pass
        self._save_workers = []
        self._save_worker = None
        self._detach_annotation_layer()
        self._annotation_layers.clear()
        super().closeEvent(event)
    
    def _handle_error(self, error):
        """处理错误"""
        error_msg = f"发生错误: {str(error)}\n\n{traceback.format_exc()}"
        QMessageBox.critical(self, "错误", error_msg)
    
    def eventFilter(self, obj, event):
        """事件过滤器：侧栏尺寸/显示刷新缩略图与当前行定位 / 视口同步批注层几何。"""
        if obj is self.page_list and event.type() == QEvent.Type.Resize:
            self._defer(0, self._update_visible_image_thumbnails)
        if obj is self.page_list and event.type() == QEvent.Type.Show:
            # 侧栏从隐藏切回可见时视口尺寸才真正可用：重新把当前图片行居中，
            # 并补建可视区缩略图控件（否则滚动位置/缩略图会停在隐藏前的状态）。
            if getattr(self, "current_doc_kind", "pdf") == "image":
                self._defer(0, self._refresh_image_page_list_view)
        vp = getattr(self, "_annotation_viewport", None)
        if vp is not None and obj is vp and event.type() == QEvent.Type.Resize:
            layer = getattr(self, "annotation_layer", None)
            if layer is not None:
                try:
                    layer.sync_geometry()
                except RuntimeError:
                    self._detach_annotation_layer()
        # 事件一律放行：批注层自身用 WA_TransparentForMouseEvents 控制穿透
        return super().eventFilter(obj, event)
    
    def keyPressEvent(self, event):
        """键盘事件
        
        放映态必须**优先**在这里分支处理：handle_key() 返回 True 表示事件已被
        放映消费，直接 return，不再走下面的常态分支，从而避免同一按键被
        两套逻辑各处理一次（表现为按一次翻两页）。
        """
        slideshow = getattr(self, 'slideshow', None)
        if slideshow is not None and slideshow.handle_key(event):
            return
        
        if event.key() == Qt.Key.Key_Escape:
            if self.isFullScreen():
                self.showNormal()
        elif event.key() == Qt.Key.Key_Right or event.key() == Qt.Key.Key_Space:
            self._go_to_next_page()
        elif event.key() == Qt.Key.Key_Left:
            self._go_to_prev_page()
        elif event.key() == Qt.Key.Key_Down:
            # 仅当鼠标位于查看器窗口内时，上下键才翻页；否则交回默认行为
            if self._mouse_in_viewer():
                self._go_to_next_page()
            else:
                super().keyPressEvent(event)
        elif event.key() == Qt.Key.Key_Up:
            if self._mouse_in_viewer():
                self._go_to_prev_page()
            else:
                super().keyPressEvent(event)
        elif event.key() == Qt.Key.Key_Home:
            self._go_to_first_page()
        elif event.key() == Qt.Key.Key_End:
            self._go_to_last_page()
        elif event.key() == Qt.Key.Key_PageDown:
            # 「查看 → 通过按键切换页（项）」关闭时，PgDn 交回默认行为
            # （例如侧栏 / 内容区滚动），不再翻页。
            if self._keyboard_page_nav_enabled():
                self._go_to_next_page()
            else:
                super().keyPressEvent(event)
        elif event.key() == Qt.Key.Key_PageUp:
            if self._keyboard_page_nav_enabled():
                self._go_to_prev_page()
            else:
                super().keyPressEvent(event)
        else:
            super().keyPressEvent(event)

    def _apply_window_aumid(self):
        """窗口显示后写窗口级 AUMID，并直接给 HWND 设置任务栏 / 标题栏图标。

        放映子进程已通过 run_viewer 在进程级设置 lakeview.viewer.slideshow.1，
        此处不再覆盖（逐窗口覆盖会把放映窗口错误归入主 AUMID 分组）；仅主进程需要。
        """
        if getattr(self, "_slideshow_mode", False):
            return
        try:
            hwnd = int(self.winId())
            ok = _set_hwnd_app_user_model_id(hwnd, 'lakeview.viewer.1')
            _icon_debug("apply_window_aumid(main) ok=%s hwnd=%s" % (ok, hwnd))
            # Qt 的 setWindowIcon 在部分 Windows 配置下不足以让任务栏按钮拿到
            # 图标，再用 WM_SETICON 直接给 HWND 设置大/小图标兜底。
            ok_icon = _apply_window_icon_win32(hwnd)
            _icon_debug("apply_window_icon(main) ok=%s" % ok_icon)
        except Exception as e:
            _icon_debug("apply_window_aumid(main) EXC: %r" % (e,))

    # ══════════════════════════════════════════════════════════
    #  GPU 加速 + 云母背景
    # ══════════════════════════════════════════════════════════

    @property
    def gpu_acceleration_enabled(self):
        """GPU 渲染当前是否真正生效（回滚后为 False）。"""
        return bool(getattr(self, "_gpu_enabled", False))

    @property
    def mica_active(self):
        """云母背景当前是否生效。"""
        return bool(getattr(self, "_gpu_mica_active", False))

    # ── 启动期异步探测（绝不阻塞首屏）──────────────────────────────

    def start_gpu_acceleration_async(self, timeout_ms=2000):
        """按配置在**工作线程**里探测显卡能力，探测完成后再应用 GPU / 云母。

        为什么必须异步：``detect_gpu_caps()`` 会真的调用 ``D3D11CreateDevice`` /
        ``D3D12CreateDevice`` / 加载 d3d11.dll，冷启实测约 168ms；直接在主线程
        同步跑会把首屏（启动画面关闭、窗口首次绘制）往后推。

        行为约定：
            * 配置为关（或放映子进程 / 非主界面）→ 立即返回 False，零开销；
            * 配置为开 → 立刻返回 True，**探测期间保持 CPU 路径、无云母**；
            * 探测结果经 :attr:`gpu_caps_ready` 信号回到主线程后才
              ``apply_gpu_acceleration(True, caps=caps)``；
            * 超过 ``timeout_ms`` 仍未回来 → 视为不可用，保持 CPU 路径（不重试、
              不阻塞、不报错弹窗）。

        Args:
            timeout_ms: 等待探测结果的上限（毫秒）。超时后放弃本次探测。

        Returns:
            bool: 是否已发起探测（False = 按关闭处理，无需等待）。
        """
        if getattr(self, "_slideshow_mode", False):
            return False
        try:
            enabled = bool(self.config.is_gpu_acceleration())
        except Exception as exc:  # noqa: BLE001 - 读配置失败按关闭处理
            print("[gpu] 读取 GPU 加速配置失败，保持 CPU 渲染: %r" % (exc,))
            enabled = False
        if not enabled:
            self._gpu_probe_pending = False
            self._gpu_probe_done = True
            return False
        try:
            from utils.gpu_caps import detect_async
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 无法导入能力探测模块，保持 CPU 渲染: %r" % (exc,))
            self._gpu_probe_done = True
            return False
        # 只连一次信号（重复调用 start_gpu_acceleration_async 不重复连接）
        if not self._gpu_probe_signal_linked:
            try:
                self.gpu_caps_ready.connect(self._on_gpu_caps_ready)
                self._gpu_probe_signal_linked = True
            except Exception as exc:  # noqa: BLE001
                print("[gpu] 连接 GPU 探测信号失败: %r" % (exc,))
                self._gpu_probe_done = True
                return False
        self._gpu_probe_seq = int(getattr(self, "_gpu_probe_seq", 0)) + 1
        seq = self._gpu_probe_seq
        self._gpu_probe_pending = True
        self._gpu_probe_done = False
        try:
            detect_async(lambda caps: self._emit_gpu_caps(caps))
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 启动 GPU 能力探测失败，保持 CPU 渲染: %r" % (exc,))
            self._gpu_probe_pending = False
            self._gpu_probe_done = True
            return False
        try:
            # 绑定窗口生命周期：窗口销毁后超时回调不再执行（旧的 lambda 会访问
            # 已删除的 QMainWindow 而抛 RuntimeError）。
            self._defer(int(timeout_ms), self._on_gpu_probe_timeout, seq)
        except Exception:  # noqa: BLE001
            pass
        return True

    def _emit_gpu_caps(self, caps):
        """工作线程回调：只做 emit（Qt 自动排队到主线程槽）。"""
        try:
            self.gpu_caps_ready.emit(caps)
        except Exception:
            # 窗口已销毁 / 无事件循环：当作没探测过，保持 CPU 路径
            pass

    def _on_gpu_caps_ready(self, caps):
        """主线程槽：探测结果到达后才真正应用 GPU 加速。"""
        if not getattr(self, "_gpu_probe_pending", False):
            return                          # 已超时放弃 / 已被更新的探测取代
        self._gpu_probe_pending = False
        self._gpu_probe_done = True
        try:
            self.apply_gpu_acceleration(True, caps=caps)
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 应用 GPU 加速失败，保持 CPU 渲染: %r" % (exc,))

    def _on_gpu_probe_timeout(self, seq):
        """超时兜底：放弃本次探测，保持 CPU 路径与不透明背景。"""
        if int(seq) != int(getattr(self, "_gpu_probe_seq", 0)):
            return                          # 这是旧一次探测的超时，忽略
        if not getattr(self, "_gpu_probe_pending", False):
            return
        self._gpu_probe_pending = False
        self._gpu_probe_done = True
        print("[gpu] 显卡能力探测超时，保持 CPU 渲染")
        # 兜底：若表面已预置、但材质始终没挂上（apply 失败 / DWM 拒绝），
        # 此时窗口处于「alpha 表面 + 无材质」的中间态 —— 用户看到的是黑窗。
        # 这里回滚为不透明，绝不留黑窗。
        try:
            if (getattr(self, "_mica_surface_prepared", False)
                    and not getattr(self, "_gpu_mica_active", False)):
                self._rollback_mica_surface()
        except Exception:  # noqa: BLE001 - 兜底失败也不能抛
            pass

    def apply_gpu_acceleration(self, enabled, caps=None):
        """启用 / 关闭 GPU 加速（含云母背景），失败即整体回滚到 CPU 路径。

        生效范围（诚实边界）：
            * **文档视图 / 图片视图**：视口换成 ``QOpenGLWidget``，缩放采样与重绘合成
              由 GPU 完成（QPainter 在 GL 表面上绘制时位图上传为纹理）；
            * **侧栏缩略图**：JPEG/PNG 解码与预缩放仍在线程池里由 CPU 完成
              （解码无法 GPU 化），不在此伪装成 GPU；
            * **云母背景**：需要 Win11 + DX12（``GpuCaps.mica_ok``），且仅在 GPU
              加速开启时生效。

        Args:
            enabled: 用户期望的状态（设置页复选框）。
            caps: 可选的能力快照（测试注入用）；None 时调用
                ``utils.gpu_caps.detect_gpu_caps()``（带缓存，绝不抛异常）。

        Returns:
            bool: GPU 渲染最终是否生效。任何一步失败都会把状态回滚为「全关」，
            保证界面可用（绝不留下黑窗 / 半透明无文字的状态）。
        """
        enabled = bool(enabled)
        # 放映 / 缩略图子进程一律不应用（云母与 GL 视口都只对主界面有意义）
        if getattr(self, "_slideshow_mode", False):
            self._force_cpu_path()
            return False
        try:
            if caps is None:
                from utils.gpu_caps import detect_gpu_caps
                caps = detect_gpu_caps()
            if enabled and not getattr(caps, "d3d11_ok", False):
                print("[gpu] 当前显卡不支持 DirectX 11.x（%s），保持 CPU 渲染"
                      % getattr(caps, "reason", "未知原因"))
                enabled = False
        except Exception as exc:  # noqa: BLE001 - 探测失败按不可用处理
            print("[gpu] 能力探测失败，保持 CPU 渲染: %r" % (exc,))
            enabled = False
            caps = None

        # ① 视口：PDF 的 QGraphicsView + 图片的 QScrollArea 都切到 GL
        wants_gpu = bool(enabled)      # 用户期望（回滚判定用）
        was_enabled = bool(getattr(self, "_gpu_enabled", False))
        if wants_gpu:
            try:
                viewport_ok = self._set_gpu_viewports(True)
            except Exception as exc:  # noqa: BLE001
                print("[gpu] 切换 OpenGL 视口失败，回滚 CPU 路径: %r" % (exc,))
                viewport_ok = False
            if not viewport_ok:
                enabled = False
        # 关闭 / 回滚只走一次：只有「期望开」「之前是开」「视口目前是 GL」三种
        # 情况下才需要动视图，避免启动或重复关闭时白做 setViewport（重建有成本）。
        if not enabled and (wants_gpu or was_enabled
                            or getattr(self, "_gpu_viewport_installed",
                                       False)):
            try:
                self._set_gpu_viewports(False)
            except Exception:
                pass

        # ② 云母：表面（show 前预置 / 运行时重建）与 DWM 属性（show 后写）两段式。
        #    失败只丢云母，不影响 GL 渲染；且失败即回滚为不透明（绝不留黑窗）。
        #
        #    「是否挂材质」由**模糊透明开关**（与 GPU 加速相互独立）决定，
        #    **不再依赖 caps**：材质挂载与 GPU 能力探测解耦后，探测失败/
        #    超时都不应把已经挂好的材质关掉（那会造成「先有材质 → 又变灰」的
        #    视觉回退）。真正的失败（apply 返回 False）才回滚为不透明。
        self._last_gpu_caps = caps
        want_mica = self._blur_effect_allowed()
        mica_ok = False
        try:
            mica_ok = self._recreate_for_mica(want_mica, caps=caps)
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 启用云母失败，回滚为不透明背景: %r" % (exc,))
            try:
                self._rollback_mica_surface()
            except Exception:
                pass
            mica_ok = False

        self._gpu_enabled = bool(enabled)
        self._gpu_mica_active = bool(mica_ok)
        return bool(enabled)

    def _force_cpu_path(self):
        """无条件下线 GPU 加速与云母（放映子进程 / 异常回滚用）。"""
        try:
            self._set_gpu_viewports(False)
        except Exception:
            pass
        try:
            self._restore_mica()
        except Exception:
            pass
        self._gpu_enabled = False
        self._gpu_viewport_installed = False
        self._gpu_mica_active = False

    def _make_gl_viewport(self):
        """构造一个 OpenGL 视口；不可用 / 构造失败返回 None。"""
        if _GLViewport is None:
            return None
        try:
            return _GLViewport()
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 创建 QOpenGLWidget 失败: %r" % (exc,))
            return None

    def _set_gpu_viewports(self, enabled):
        """把当前 PDF / 图片视图的视口切换为 GL（或恢复普通 QWidget）。

        Args:
            enabled: True 启用 GL 视口；False 恢复 CPU 视口。

        Returns:
            bool: 是否全部成功。任何一个视图切换失败都会回滚**所有**视图并
            返回 False（避免一半 GL 一半 raster 的混合状态）。
        """
        renderer = getattr(self, "pdf_renderer", None)
        if renderer is None:
            # 还没有打开任何文档：只记录期望状态，等 _display_document 时再应用
            self._gpu_viewport_installed = False
            return True

        view = getattr(renderer, "view", None)
        is_graphics_view = isinstance(view, QGraphicsView)
        has_image_hook = callable(getattr(renderer, "set_gpu_rendering", None))

        if not enabled:
            ok = True
            if is_graphics_view:
                try:
                    view.setViewport(QWidget())
                except Exception as exc:  # noqa: BLE001
                    print("[gpu] 恢复文档视图视口失败: %r" % (exc,))
                    ok = False
            if has_image_hook:
                try:
                    renderer.set_gpu_rendering(False)
                except Exception as exc:  # noqa: BLE001
                    print("[gpu] 恢复图片视图视口失败: %r" % (exc,))
                    ok = False
            self._gpu_viewport_installed = False
            return ok

        # 启用路径
        if is_graphics_view:
            gl = self._make_gl_viewport()
            if gl is None:
                return False
            try:
                view.setViewport(gl)
            except Exception as exc:  # noqa: BLE001
                print("[gpu] 文档视图切换 GL 视口失败: %r" % (exc,))
                try:
                    gl.deleteLater()
                except Exception:
                    pass
                try:
                    view.setViewport(QWidget())
                except Exception:
                    pass
                return False
        if has_image_hook and not is_graphics_view:
            try:
                if not renderer.set_gpu_rendering(True):
                    # 图片视图开了却只有它成功：回滚文档视图
                    if is_graphics_view:
                        try:
                            view.setViewport(QWidget())
                        except Exception:
                            pass
                    return False
            except Exception as exc:  # noqa: BLE001
                print("[gpu] 图片视图切换 GL 视口失败: %r" % (exc,))
                if is_graphics_view:
                    try:
                        view.setViewport(QWidget())
                    except Exception:
                        pass
                return False
        self._gpu_viewport_installed = bool(is_graphics_view
                                            or has_image_hook)
        return True

    def _apply_gpu_to_new_renderer(self):
        """新文档/新图片渲染器创建后，按当前 GPU 状态重新应用视口。"""
        if not getattr(self, "_gpu_enabled", False):
            self._gpu_viewport_installed = False
            return
        try:
            if not self._set_gpu_viewports(True):
                print("[gpu] 新文档切换 GL 视口失败，回滚为 CPU 渲染")
                self._set_gpu_viewports(False)
                self._gpu_enabled = False
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 新文档应用 GPU 视口异常: %r" % (exc,))
            try:
                self._set_gpu_viewports(False)
            except Exception:
                pass
            self._gpu_enabled = False

    # ── 云母：apply / 恢复 + 半透明样式 ──────────────────────────────

    def _mica_module(self):
        """惰性导入 ``gui.mica_backdrop``；不可用时返回 None。"""
        if getattr(self, "_mica_module_ref", None) is None:
            try:
                from gui import mica_backdrop as _mb
                self._mica_module_ref = _mb
            except Exception:
                try:
                    import mica_backdrop as _mb  # type: ignore[no-redef]
                    self._mica_module_ref = _mb
                except Exception:
                    self._mica_module_ref = None
        return getattr(self, "_mica_module_ref", None)

    # ══════════════════════════════════════════════════════════
    #  云母 alpha 表面（必须 show 之前预置）+ DWM 属性（show 之后写）
    # ══════════════════════════════════════════════════════════

    def _mica_eligible_pre_show(self):
        """show 之前能否预置云母表面：模糊透明开关开启 + Win11 22621+。

        首道守卫是**「启用模糊透明效果」开关**（``blur_transparent``），与
        「启用 GPU 加速」**相互独立**：GPU 加速只管 OpenGL 视口，模糊透明
        只管 DWM 材质。

        只做低成本判断，**不探测 D3D**（D3D 探测在 show 之后异步做，冷启约
        168ms，放到 show 前会拖慢首屏；探测失败时回滚为不透明即可）。

        Returns:
            bool: True 表示可在 show 前预置 alpha 表面。
        """
        try:
            if not self.config.is_blur_transparent():
                return False
        except Exception:  # noqa: BLE001 - 读配置失败按关闭处理
            return False
        if getattr(self, "_slideshow_mode", False):
            return False
        try:
            from utils.gpu_caps import _windows_build
            return int(_windows_build() or 0) >= 22621
        except Exception:  # noqa: BLE001
            return False

    def _prepare_mica_surface_if_eligible(self):
        """启动路径统一入口：符合条件才预置表面（幂等，绝不抛异常）。

        Returns:
            bool: 是否已预置（或本来就已经预置）。
        """
        try:
            if getattr(self, "_mica_surface_prepared", False):
                return True
            if not self._mica_eligible_pre_show():
                return False
            return self._prepare_mica_surface()
        except Exception as exc:  # noqa: BLE001 - 预置失败绝不拖崩启动
            print("[gpu] 预置云母表面失败（保持不透明背景）: %r" % (exc,))
            return False

    def _prepare_mica_surface(self):
        """在 ``show()`` **之前**申请 alpha 表面并铺全链路透明底。

        为什么必须前置：``WA_TranslucentBackground`` 只在创建原生窗口时被
        传给平台层（形成 per-pixel alpha 的 DWM 表面）。show 之后再设，窗口
        已经有不透明表面，DWM 的 system backdrop 永远透不出来 —— 这是
        V1–V4 四个变体全部失败的共同原因，V5「show 前设置」才真正出云母。

        所有被改动的属性/样式都会在 :attr:`_mica_surface_backup` 里备份原值，
        供 :meth:`_reset_mica_surface` 精确还原。

        Returns:
            bool: True 表示表面已就绪。
        """
        if getattr(self, "_mica_surface_prepared", False):
            return True
        palette = self.palette()
        central = self.centralWidget()
        backup = {
            "translucent": bool(self.testAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground)),
            "autofill": bool(self.autoFillBackground()),
            "window_color": palette.color(QPalette.ColorRole.Window),
            "base_color": palette.color(QPalette.ColorRole.Base),
            "central_autofill": (bool(central.autoFillBackground())
                                 if central is not None else False),
            "central_css": central.styleSheet() if central is not None else "",
            "menubar": None,
            "statusbar": None,
        }
        for key, widget in (("menubar", self.menuBar()),
                            ("statusbar", getattr(self, "status_bar", None))):
            if widget is not None:
                try:
                    backup[key] = widget.styleSheet()
                except RuntimeError:
                    backup[key] = None
        self._mica_surface_backup = backup

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        palette.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.transparent)
        palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.transparent)
        self.setPalette(palette)
        if central is not None:
            try:
                central.setAutoFillBackground(False)
                central.setStyleSheet("background: transparent;")
            except RuntimeError:
                pass
        if self.menuBar() is not None:
            self.menuBar().setStyleSheet("QMenuBar{background:transparent;}")
        status = getattr(self, "status_bar", None)
        if status is not None:
            try:
                status.setStyleSheet("QStatusBar{background:transparent;}")
            except RuntimeError:
                pass
        # 表面刚预置、尚未按新表面显示过：等 showEvent 再挂 DWM 属性
        self._mica_surface_shown = False
        self._mica_surface_prepared = True
        return True

    def _reset_mica_surface(self):
        """还原 :meth:`_prepare_mica_surface` 做过的所有改动（幂等）。

        必须是「恢复备份」而不是「猜一个系统色」：备份是在预置之前读的真实
        调色板与样式，恢复后与未启用云母时逐字节一致。
        """
        backup = getattr(self, "_mica_surface_backup", None) or {}
        try:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground,
                              bool(backup.get("translucent", False)))
            # 这里**恒置 True**（而不是还原备份值）：QMainWindow 默认
            # autoFillBackground=False，若原样还原，退出云母后就可能出现
            # 「窗口不画背景」的花屏。调色板已还原成原色，因此外观与原来一致。
            self.setAutoFillBackground(True)
            if "window_color" in backup:
                palette = self.palette()
                palette.setColor(QPalette.ColorRole.Window,
                                 backup["window_color"])
                palette.setColor(QPalette.ColorRole.Base, backup["base_color"])
                self.setPalette(palette)
        except Exception:  # noqa: BLE001
            pass
        central = self.centralWidget()
        if central is not None:
            try:
                central.setAutoFillBackground(
                    bool(backup.get("central_autofill", False)))
                central.setStyleSheet(backup.get("central_css") or "")
            except RuntimeError:
                pass
        for key, widget in (("menubar", self.menuBar()),
                            ("statusbar", getattr(self, "status_bar", None))):
            if widget is None:
                continue
            try:
                widget.setStyleSheet(backup.get(key) or "")
            except RuntimeError:
                pass
        self._mica_surface_backup = {}
        self._mica_surface_prepared = False
        self._mica_surface_shown = False

    def _rollback_mica_surface(self):
        """回滚到不透明表面（**任何失败路径都必须走这里，杜绝黑窗**）。

        失败时若只把 DWM 属性撤掉而保留 ``WA_TranslucentBackground=True``，
        就会得到「Qt 不画背景 + DWM 没有云母」的黑窗 / 文字与背景同色。

        做三件事：
          1. 撤掉 DWM 背景材质 + 恢复薄纱样式（:meth:`_restore_mica`）；
          2. 还原 alpha 表面属性（:meth:`_reset_mica_surface`）；
          3. hide→show 让平台层真正重建**不透明**表面（只有预置过表面时才做，
             否则白白闪一下）。

        内部 hide→show 会触发 ``showEvent`` → ``_apply_mica_after_show()``，
        若不抑制，刚回滚的材质会被**立刻又挂回来**（需求 3 的死循环陷阱），
        因此这里用 ``_suppress_mica_reapply`` 标志位切断这条回环。
        """
        visible = self.isVisible()
        had_surface = bool(getattr(self, "_mica_surface_prepared", False))
        geometry = self.geometry()
        state = self.windowState()
        try:
            if visible:
                self.hide()
        except Exception:  # noqa: BLE001
            visible = False
        self._restore_mica()
        if visible and had_surface:
            try:
                self._suppress_mica_reapply = True
                try:
                    self.show()
                    self.setGeometry(geometry)
                    if state != Qt.WindowState.WindowNoState:
                        self.setWindowState(state)
                finally:
                    self._suppress_mica_reapply = False
                self._apply_window_aumid()
            except Exception:  # noqa: BLE001
                pass
        return True

    def _apply_mica_after_show(self, caps=None, blur_enabled=None):
        """show 之后挂 DWM 云母（表面必须已在 show 前预置）。

        Args:
            caps: 能力快照（**不再参与材质判定**，只为兼容既有调用点；
                材质可用性由 :meth:`_apply_mica_backdrop` 的轻量判定决定）。
            blur_enabled: 是否允许挂材质；None 时按当前设置
                （「启用模糊透明效果」+「最大化禁用」规则）自动判定。

        Returns:
            bool: 云母是否真正生效。

        注意（启动黑帧修复）：这里**不再**因为「GPU 能力探测还没回来」
        而回滚表面。材质挂载与 GPU 探测**完全解耦**（DWM 材质只需要
        Win11 + dwmapi，与 DX12 无关），探测 pending 时保持已预置的
        alpha 表面即可；真正的失败（apply 失败）才回滚，绝不留黑窗。
        """
        if getattr(self, "_slideshow_mode", False):
            return False
        if getattr(self, "_suppress_mica_reapply", False):
            return False
        if not getattr(self, "_mica_surface_prepared", False):
            return False
        # ⚠️ 窗口**还没真正显示**时不要写 DWM 属性：`int(self.winId())` 会
        # **强制创建原生窗口**。GPU 探测约 170ms 就完成，而启动画面（splash）
        # 还要显示到首屏渲染就绪（最长 2.5s）——此时若在这里写 DWM 属性，
        # 会把窗口提前创建出来，打断「启动画面 → 主窗口」的过渡动画，
        # 表现为窗口动画消失；带文件启动时还会连带影响材质时序。
        # 正确的做法：此时**只把表面准备好**，等 showEvent 再挂 DWM。
        #
        # 判据用 ``windowHandle()``（窗口 show 之前为 None）而**不是**
        # ``isVisible()``：offscreen 等无头环境下 isVisible() 与真实可见性
        # 不一致，用它会把「已显示」的窗口误判成未显示，导致材质永不挂载。
        if self.windowHandle() is None:
            return False
        if blur_enabled is None:
            blur_enabled = self._blur_effect_allowed()
        if not bool(blur_enabled):
            # 当前不应显示材质（开关关闭 / 全屏禁用）：确保回到不透明
            self._restore_mica()
            return False
        ok = False
        try:
            ok = self._apply_mica_backdrop(True, caps)
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 挂载云母失败: %r" % (exc,))
            ok = False
        if not ok:
            self._rollback_mica_surface()
        return bool(ok)

    def _blur_effect_allowed(self) -> bool:
        """当前是否应当显示模糊透明（云母 / Acrylic）效果。

        判定顺序（任一不满足即关闭）：
          1. 放映模式：仅当「放映背景模糊透明」开关**显式开启**时才允许；
             默认（开关关闭）恒定不显示任何透明模糊效果；
          2. 「全局模糊透明」总开关关闭；
          3. 窗口已 F11 全屏，且「在全屏模式下禁用模糊透明效果」开启。

        Returns:
            bool: True 表示允许显示材质（仍需平台支持才能真正挂上）。
        """
        if getattr(self, "_slideshow_mode", False):
            # 放映：默认纯色无效果；用户显式开启「放映背景模糊透明」才放行
            try:
                if not self.config.is_slideshow_blur_transparent():
                    return False
            except Exception:  # noqa: BLE001 - 读配置失败按关闭处理
                return False
            return True
        try:
            if not self.config.is_blur_transparent():
                return False
        except Exception:  # noqa: BLE001 - 读配置失败按关闭处理
            return False
        try:
            if self.config.is_disable_blur_in_fullscreen():
                # 「全屏」= F11 全屏 / 菜单「查看 → 全屏」（showFullScreen），
                # **不是**窗口最大化——用户 2026-12-12 澄清。
                fullscreen = bool(self.isFullScreen()) or bool(
                    self.windowState() & window_state_flag("WindowFullScreen"))
                if fullscreen:
                    return False
        except Exception:  # noqa: BLE001
            return False
        return True

    def apply_blur_transparent(self, enabled):
        """运行时开关「全局模糊透明」（设置页点「应用」走这里，不需重启）。

        Args:
            enabled: True 挂载 DWM 背景材质；False 撤掉材质回到不透明背景。

        Returns:
            bool: True 表示材质状态已按期望应用。
        """
        try:
            if not enabled:
                self._restore_mica()
                self._gpu_mica_active = False
                return True
            return bool(self._recreate_for_mica(
                True, caps=getattr(self, "_last_gpu_caps", None)))
        except Exception as exc:  # noqa: BLE001 - 失败只回滚不抛
            print("[gpu] 应用模糊透明设置失败，回滚为不透明: %r" % (exc,))
            try:
                self._rollback_mica_surface()
            except Exception:
                pass
            self._gpu_mica_active = False
            return False

    def _recreate_for_mica(self, enabled, caps=None):
        """运行时开关云母：按需重建 alpha 表面（设置页点「应用」走这里）。

        时序与启动路径一致：**先隐藏 → 预置/还原表面 → 再显示 → 最后挂 DWM**。
        只有「真正从可见状态切换」时才做 hide/show，启动路径（表面已预置且
        已按该表面显示）直接挂 DWM，避免多闪一下。

        Args:
            enabled: True 预置 alpha 表面并挂云母；False 还原不透明。
            caps: 能力快照（透传给 :meth:`_apply_mica_after_show`）。

        Returns:
            bool: 云母是否生效（enabled=False 时恒为 False）。
        """
        enabled = bool(enabled)
        if getattr(self, "_slideshow_mode", False):
            return False
        visible = self.isVisible()
        geometry = self.geometry()
        state = self.windowState()
        try:
            if not enabled:
                had_surface = bool(getattr(self, "_mica_surface_prepared",
                                           False))
                self._restore_mica()
                if had_surface and visible:
                    self._suppress_mica_reapply = True
                    try:
                        self.hide()
                        self.show()
                        self.setGeometry(geometry)
                        if state != Qt.WindowState.WindowNoState:
                            self.setWindowState(state)
                    finally:
                        self._suppress_mica_reapply = False
                    self._apply_window_aumid()
                return False
            if (getattr(self, "_mica_surface_prepared", False)
                    and getattr(self, "_mica_surface_shown", False)):
                return self._apply_mica_after_show(caps=caps)
            if visible:
                self.hide()
            self._prepare_mica_surface()
            if visible:
                # 抑制 showEvent 里的自动挂载：本方法末尾会显式挂一次，
                # 否则会重复 apply（且掩盖真正的失败原因）。
                self._suppress_mica_reapply = True
                try:
                    self.show()
                    if state != Qt.WindowState.WindowNoState:
                        self.setWindowState(state)
                    else:
                        self.setGeometry(geometry)
                finally:
                    self._suppress_mica_reapply = False
                self._apply_window_aumid()
                # 诊断（不改行为）：hide/show 不保证平台层真的重建 alpha 表面。
                # alphaBufferSize<=0 说明格式没变，云母要到下次启动才可见 ——
                # 打印出来便于真机定位，绝不据此回滚（回滚会丢掉「下次启动生效」）。
                try:
                    handle = self.windowHandle()
                    if handle is not None:
                        alpha = int(handle.format().alphaBufferSize())
                        if alpha <= 0:
                            print("[gpu] 运行时重建未拿到 alpha 表面"
                                  "（alphaBufferSize=0）：云母可能需下次启动才可见")
                except Exception:  # noqa: BLE001
                    pass
            return self._apply_mica_after_show(caps=caps)
        except Exception as exc:  # noqa: BLE001 - 任何失败都不许留黑窗
            print("[gpu] 切换云母表面失败，回滚为不透明: %r" % (exc,))
            try:
                self._rollback_mica_surface()
            except Exception:
                pass
            return False

    def _apply_mica_backdrop(self, blur_enabled, caps=None):
        """按开关与平台能力启用云母；不满足条件时确保背景是不透明的。

        顺序（关键）：**先 apply 成功，再做半透明样式**。apply 失败时绝不设置
        ``WA_TranslucentBackground``——否则 Qt 不绘制窗口背景而 DWM 也没有云母，
        就会出现「黑窗 / 文字与背景同色」的不可用状态。

        Args:
            blur_enabled: 是否允许挂材质（「启用模糊透明效果」总开关与
                「最大化时禁用」规则的合并结果）。
            caps: 保留参数（历史 API）。**不再参与材质判定**：DWM 材质只需要
                Windows 11 + dwmapi，与 DX12 / GPU 能力探测毫无关系；真正的
                能力判定交给 :meth:`gui.mica_backdrop.MicaBackdrop.apply`
                自己完成（它检查系统版本与 DWM 的 HRESULT，失败返回 False
                并写 ``last_error``，绝不抛异常）。
        """
        if not blur_enabled:
            self._restore_mica()
            return False
        module = self._mica_module()
        if module is None:
            self._restore_mica()
            return False
        # 轻量能力判定：Windows 11 22621+（正式材质属性 38 需要）+ dwmapi 可加载。
        # **不依赖 GPU 能力探测**（caps）：DX12 是给 OpenGL 视口用的，与 DWM
        # 背景材质毫无关系；而 GPU 探测是异步的（冷启约 170ms），拿它当前提
        # 会让「材质挂载」被迫等待探测结果 → 启动黑帧。
        # 真正写不进去由 MicaBackdrop.apply() 自己判定（失败返回 False
        # 并写 last_error，绝不抛异常）。
        try:
            module = self._mica_module()
            checker = getattr(module, "material_supported", None)
            if callable(checker) and not checker():
                self._restore_mica()
                return False
        except Exception:  # noqa: BLE001 - 取不到能力判定按不支持处理
            self._restore_mica()
            return False
        try:
            if self._mica_backdrop is None:
                self._mica_backdrop = module.MicaBackdrop()
            hwnd = int(self.winId())
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 获取窗口句柄失败，跳过云母: %r" % (exc,))
            self._restore_mica()
            return False
        dark = bool(_current_theme_dark())
        try:
            ok = bool(self._mica_backdrop.apply(
                hwnd, dark, backdrop=_BACKDROP_TYPE))
        except Exception as exc:  # noqa: BLE001
            print("[gpu] 云母 apply 异常: %r" % (exc,))
            ok = False
        if not ok:
            print("[gpu] 云母不可用: %s"
                  % getattr(self._mica_backdrop, "last_error", ""))
            self._restore_mica()
            return False
        # apply 成功后才允许半透明背景 + 半透明样式
        self._apply_mica_styles(dark)
        return True

    def _restore_mica(self):
        """关闭云母并恢复不透明样式与不透明表面（幂等）。"""
        backdrop = getattr(self, "_mica_backdrop", None)
        if backdrop is not None:
            try:
                backdrop.remove()
            except Exception:
                pass
        self._restore_mica_styles()
        self._gpu_mica_active = False
        # 表面一起复原：只撤 DWM 属性却留着 translucent 就是黑窗
        self._reset_mica_surface()

    def _apply_mica_styles(self, dark):
        """云母生效后：菜单栏/状态栏/侧栏/开始页铺半透明「薄纱」。

        所有被改样式的控件都会在 :attr:`_mica_style_backup` 里备份原值，
        恢复时逐项还原，避免把侧栏主题、开始页配色等既有样式永久污染。

        注意：**本方法不再设置 ``WA_TranslucentBackground``**。alpha 表面由
        :meth:`_prepare_mica_surface` 在 ``show()`` 之前申请（show 之后设置
        不会重建表面，V1–V4 全部失败的原因）；这里只负责薄纱配色，
        ``translucent`` 仍记入备份字典，但只作基线记录、不由本类写回。
        """
        if not self._mica_style_backup:
            surface_backup = getattr(self, "_mica_surface_backup", None) or {}
            self._mica_style_backup = {
                "translucent": bool(surface_backup.get(
                    "translucent", False)),
                "menubar": None,
                "statusbar": None,
                "tabs": None,
                "start_pages": {},
            }
            for key, widget in (("menubar", self.menuBar()),
                                ("statusbar", getattr(self, "status_bar", None)),
                                ("tabs", getattr(self, "tab_widget", None))):
                if widget is None:
                    continue
                # 预置表面时菜单栏/状态栏被改成 transparent，真正基线在
                # _mica_surface_backup 里，优先用它，避免「恢复成透明」的死循环
                baseline = surface_backup.get(key)
                if isinstance(baseline, str):
                    self._mica_style_backup[key] = baseline
                    continue
                try:
                    self._mica_style_backup[key] = widget.styleSheet()
                except RuntimeError:
                    self._mica_style_backup[key] = None
            for index, data in getattr(self, "tabs", {}).items():
                page = data.get("start_page")
                if page is not None:
                    try:
                        self._mica_style_backup["start_pages"][index] = (
                            page.styleSheet())
                    except RuntimeError:
                        pass
        self._apply_mica_veil(bool(dark))
        # 侧栏：把半透明背景并入主题样式表（主题切换时会重新生成）。
        # ⚠️ 必须先把 _gpu_mica_active 置 True：_apply_side_panel_theme 以它为
        # 「是否半透明」的唯一判据，否则首次启用云母时侧栏仍是深色实底色。
        self._gpu_mica_active = True
        self._apply_side_panel_theme(force=True)

    def _apply_mica_veil(self, dark):
        """只刷新「云母薄纱」配色（菜单栏 / 状态栏 / 标签页 / 开始页根背景）。

        与 :meth:`_apply_mica_styles` 分开的原因：云母开启期间切换系统主题时，
        ``_apply_side_panel_theme`` 需要同步薄纱配色，但它内部不能再回调
        ``_apply_mica_styles``（后者会反过来调 ``_apply_side_panel_theme``，
        形成死循环）。本方法只写样式，不备份、不改窗口属性、不刷新侧栏。
        """
        dark = bool(dark)
        # alpha 由 120(47%) 降到 70(27%)：Acrylic 自身会把背景染成壁纸色，
        # 薄纱再厚就把纹理洗白了。实测 120 时客户区恒为 #F5F6F9 纯灰，
        # 降到 70 才能透出材质变化。文字仍用高对比色（深色 #222 / 浅色 #ddd）。
        veil = "rgba(32,32,32,70)" if dark else "rgba(248,248,248,70)"
        text = "#dddddd" if dark else "#222222"
        menubar = self.menuBar()
        if menubar is not None:
            menubar.setStyleSheet(
                "QMenuBar{background-color: %s;color: %s;}"
                "QMenuBar::item{background:transparent;color: %s;}"
                % (veil, text, text))
        status = getattr(self, "status_bar", None)
        if status is not None:
            status.setStyleSheet(
                "QStatusBar{background-color: %s;color: %s;}"
                "QStatusBar QLabel{background:transparent;color: %s;}"
                % (veil, text, text))
        tabs = getattr(self, "tab_widget", None)
        if tabs is not None:
            # ⚠️ pane 不能再铺一层 veil：start_page_root 已经铺了同样的
            # rgba(248,248,248,120)，两层 47% 白叠加会把 DWM 云母洗成接近
            # 纯白（实测客户区 #F5F6F9，而去掉这层后底层材质是 #D3D3D3）。
            # tab 容器只负责透明承载，材质色由各页面根节点自己铺一层。
            tabs.setStyleSheet(
                "QTabWidget::pane{background:transparent;border:none;}"
                "QTabWidget > QStackedWidget{background:transparent;}")
        for _index, data in getattr(self, "tabs", {}).items():
            page = data.get("start_page")
            if page is None:
                continue
            try:
                page.setStyleSheet(
                    "QWidget#start_page_root{background-color: %s;}"
                    % veil)
            except RuntimeError:
                pass

    def _restore_mica_styles(self):
        """恢复云母之前的样式（幂等，可重复调用）。

        注意：**不在这里写 ``WA_TranslucentBackground``**。表面生命周期由
        :meth:`_prepare_mica_surface` / :meth:`_reset_mica_surface` 独占；
        若在这里按备份写回，会因为「预置表面时已经把它设成 True，备份里就
        记成了 True」而把窗口留在「translucent=True 但没有云母」的黑窗状态。
        """
        backup = getattr(self, "_mica_style_backup", None) or {}
        targets = (("menubar", self.menuBar()),
                   ("statusbar", getattr(self, "status_bar", None)),
                   ("tabs", getattr(self, "tab_widget", None)))
        for key, widget in targets:
            if widget is None:
                continue
            try:
                widget.setStyleSheet(backup.get(key) or "")
            except RuntimeError:
                pass
        for index, data in getattr(self, "tabs", {}).items():
            page = data.get("start_page")
            if page is None:
                continue
            try:
                page.setStyleSheet(
                    backup.get("start_pages", {}).get(index) or "")
            except RuntimeError:
                pass
        self._mica_style_backup = {}
        # 侧栏样式回到主题默认（去掉半透明叠加）：同样先清标记再刷新
        self._gpu_mica_active = False
        self._apply_side_panel_theme(force=True)

    def _repair_legacy_file_associations(self):
        """启动自愈：修正「已由本程序打开但 ProgID 是应用级/旧通用值」的关联。

        Win10/11 的 ``UserChoice`` 优先级最高。用户曾通过「打开方式 → Lake View」
        选择本程序时，Windows 写入的是 ``Applications\\view.exe``，该 ProgID 只有
        一个 DefaultIcon，因此 TXT / 图片只能显示应用通用图标。本方法在启动后
        把这类扩展名升级为分组 ProgID（``Lake View.Text`` 等），再清掉 UserChoice。

        安全边界：只处理 UserChoice 属于本程序（``Applications\\view.exe`` /
        ``LakeView.Document``）的扩展名，绝不动别家程序的关联；只改 HKCU；
        任何异常静默忽略（启动路径不能因此失败）。
        """
        if getattr(self, "_slideshow_mode", False):
            return
        try:
            from utils import file_association
            # purge_legacy=True：顺带删掉旧通用 ProgID（DefaultIcon 指向通用图标，
            # 留着会在别家关联失效时回落成错误图标）。显式传参而非默认执行，
            # 保证测试 / 诊断等非用户主动路径绝不会清理真机键。
            repaired = file_association.repair_legacy_bindings(
                sys.executable, purge_legacy=True)
            if repaired:
                # RepairResult 仍是 int 子类，额外给出两类动作的明细
                _icon_debug("repair_legacy_bindings repaired=%d %r"
                            % (repaired, getattr(repaired, "as_dict",
                                                 lambda: {})()))
        except Exception as exc:  # 自愈失败不影响使用
            _icon_debug("repair_legacy_bindings EXC: %r" % (exc,))


def _start_instance_server(viewer) -> bool:
    """
    启动单实例 IPC 服务端，把后续实例传来的 PDF 交给主窗口打开。

    Args:
        viewer: LakeViewViewer 主窗口实例

    Returns:
        bool: 监听是否成功。失败时程序仍可正常运行，只是退化成
        "后续实例只激活窗口、不打开文件"的旧行为。
    """
    try:
        from utils.single_instance import start_instance_server
        return start_instance_server(viewer.open_file_from_other_instance)
    except Exception as e:
        print(f"启动单实例IPC服务端失败: {e}")
        return False


def run_lang_pack_installer(path: str) -> bool:
    """**没有**已运行实例时：直接弹扩展包安装器（``--install-lang <path>``）。

    与 :func:`run_viewer` 的区别：不创建主窗口、不启动缩略图服务、不申请
    DWM 材质——双击 ``.lag`` 只要一个安装器。规格 §4 要求此处必须能独立
    弹框（不能因为"不是文档"就静默退出）。

    Returns:
        bool: 安装器是否成功显示。
    """
    from gui.lang_pack_install import LangPackInstallerDialog

    app = QApplication.instance()
    created = False
    if app is None:
        try:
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
    try:
        dialog = LangPackInstallerDialog(None, path)
        dialog.exec()
    except Exception as exc:  # noqa: BLE001
        print("打开语言包安装器失败: %r" % (exc,))
        QMessageBox.critical(None, "无法打开语言包",
                            "打开语言包安装器失败：\n%r" % (exc,))
        ok = False
    if created:
        try:
            app.quit()
        except Exception:  # noqa: BLE001
            pass
    return ok


def _is_dark_mode():
    """返回系统是否处于深色模式（用于启动画面蓝色深浅）。

    Qt6.5+ 用 ``styleHints().colorScheme()``；旧版 Qt / 兜底用 Windows 注册表
    ``Themes\\Personalize\\AppsUseLightTheme``（0=深色，1=浅色）。
    """
    try:
        app = QApplication.instance()
        if app is not None:
            hints = app.styleHints()
            if hints is not None and hasattr(hints, "colorScheme"):
                scheme = hints.colorScheme()
                ColorScheme = getattr(Qt, "ColorScheme", None)
                if ColorScheme is not None:
                    if scheme == ColorScheme.Dark:
                        return True
                    if scheme == ColorScheme.Light:
                        return False
    except Exception:
        pass
    # 兜底：Windows 注册表
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        winreg.CloseKey(key)
        return val == 0
    except Exception:
        return False


def _load_viewer_icon(size=72):
    """加载查看器图标（view_icon.ico）原样返回（透明背景、保留原生配色）。

    加载失败返回空白 pixmap（调用方忽略即可）。
    """
    icon = QIcon()
    try:
        from utils.resources import _get_resource_path
        for name in ("view_icon.ico", "app.ico", "icon.ico"):
            p = _get_resource_path(name)
            if p and os.path.exists(p):
                icon = QIcon(p)
                break
    except Exception:
        icon = QIcon()
    if icon.isNull():
        return QPixmap(size, size)
    pm = icon.pixmap(QSize(size, size))
    if pm.isNull():
        return QPixmap(size, size)
    return pm


def _icon_debug(msg):
    """把图标加载诊断写入临时目录日志（%TEMP%/lakeview_icon.log）。

    用于排查"任务栏/标题栏图标丢失"：冻结包里 QIcon 能否真正读到 .ico、
    取到哪些尺寸，只有真实运行环境才能回答。日志很轻（仅启动时几行）。
    """
    try:
        import tempfile
        log = os.path.join(tempfile.gettempdir(), "lakeview_icon.log")
        with open(log, "a", encoding="utf-8") as f:
            f.write(msg.rstrip("\n") + "\n")
    except Exception:
        pass


def _load_app_icon():
    """加载应用图标（view_icon.ico，保留全部尺寸）为多尺寸 QIcon。

    顺序：优先从打包内嵌 / 开发目录的 .ico 文件直接加载（Qt 的 ICO 插件
    会保留其中所有尺寸，任务栏/任务管理器需要 16/32/48/256 多尺寸，单尺寸会空白）；
    文件缺失时回退到内嵌字节写临时 .ico 再加载（同样多尺寸）。

    返回多尺寸 QIcon；加载失败（文件与内嵌字节均不可用）返回 None。
    供 run_viewer 提前设置 QApplication 图标，以及 _setup_app_icon 复用，
    确保启动画面与主窗口都拿到正确图标。
    """
    try:
        from utils.resources import _get_resource_path
        for icon_name in ["view_icon.ico", "app.ico", "icon.ico"]:
            icon_path = _get_resource_path(icon_name)
            exists = bool(icon_path and os.path.exists(icon_path))
            _icon_debug("candidate %s -> %s (exists=%s)" % (icon_name, icon_path, exists))
            if exists:
                f_icon = QIcon(icon_path)
                sizes = [] if f_icon.isNull() else sorted(
                    {(s.width(), s.height()) for s in f_icon.availableSizes()},
                    reverse=True)
                _icon_debug("QIcon(%s) isNull=%s sizes=%s"
                            % (icon_name, f_icon.isNull(), sizes))
                if not f_icon.isNull():
                    return f_icon
    except Exception as e:
        _icon_debug("file load EXC: %r" % (e,))

    # 兜底：内嵌字节写临时 .ico 再加载（同样多尺寸）
    try:
        from utils.embedded_icons import get_app_icon_data
        import tempfile
        raw = get_app_icon_data()
        _icon_debug("embedded fallback: raw bytes=%s" % (len(raw) if raw else None))
        if raw:
            fd, tmp = tempfile.mkstemp(suffix=".ico")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
                t_icon = QIcon(tmp)
                sizes = [] if t_icon.isNull() else sorted(
                    {(s.width(), s.height()) for s in t_icon.availableSizes()},
                    reverse=True)
                _icon_debug("QIcon(tmp) isNull=%s sizes=%s" % (t_icon.isNull(), sizes))
                if not t_icon.isNull():
                    return t_icon
            finally:
                try:
                    os.remove(tmp)
                except Exception:
                    pass
    except Exception as e:
        _icon_debug("embedded EXC: %r" % (e,))

    _icon_debug("_load_app_icon -> None")
    return None


def _guid_from_string(guid_str):
    """把 ``{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}`` 解析为 16 字节 GUID 结构。"""
    import ctypes
    s = guid_str.strip().strip('{}').replace('-', '')
    d1 = int(s[0:8], 16)
    d2 = int(s[8:12], 16)
    d3 = int(s[12:16], 16)
    d4 = (ctypes.c_ubyte * 8)(*bytes.fromhex(s[16:32]))
    return _GUID(d1, d2, d3, d4)


# 手动定义 GUID（本环境 ctypes 未提供 ctypes.GUID），布局与 Windows GUID 完全一致
class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _apply_window_icon_win32(hwnd):
    """用 ``WM_SETICON`` 直接给窗口 HWND 设置大 / 小图标（仅 Windows）。

    任务栏按钮图标取自窗口的 ``ICON_BIG`` / ``ICON_SMALL``。Qt 的
    ``setWindowIcon`` 只保证标题栏与 QApplication 图标，在部分 Windows
    配置（尤其免安装 / 便携运行、AUMID 未注册 DefaultIcon 时）不足以让
    任务栏按钮拿到图标，因此这里从 .ico 资源直接 ``LoadImageW`` 并发送
    ``WM_SETICON`` 兜底。任何失败都只写日志，绝不抛异常。
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        import ctypes
        from utils.resources import _get_resource_path

        icon_path = ""
        for name in ("view_icon.ico", "app.ico", "icon.ico"):
            candidate = _get_resource_path(name)
            if candidate and os.path.exists(candidate):
                icon_path = candidate
                break
        if not icon_path:
            _icon_debug("WM_SETICON: 未找到 .ico 资源")
            return False

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindow.argtypes = [ctypes.c_void_p]
        user32.IsWindow.restype = ctypes.c_int
        if not user32.IsWindow(ctypes.c_void_p(int(hwnd))):
            # offscreen / 窗口尚未就绪时 winId() 不是真实 HWND，直接跳过
            _icon_debug("WM_SETICON: 无效 HWND=%s，跳过" % hwnd)
            return False
        user32.LoadImageW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        image_icon = 1
        lr_load_from_file = 0x0010
        lr_default_size = 0x0040
        big = user32.LoadImageW(None, icon_path, image_icon, 0, 0,
                                lr_load_from_file | lr_default_size)
        small = user32.LoadImageW(None, icon_path, image_icon, 16, 16,
                                  lr_load_from_file)
        if not big and not small:
            _icon_debug("WM_SETICON: LoadImageW 失败 lastErr=%s path=%s"
                        % (ctypes.get_last_error(), icon_path))
            return False

        wm_seticon = 0x0080
        icon_big, icon_small = 1, 0
        hwnd_ptr = ctypes.c_void_p(int(hwnd))
        if big:
            user32.SendMessageW(hwnd_ptr, wm_seticon, icon_big,
                                ctypes.c_void_p(big))
        if small:
            user32.SendMessageW(hwnd_ptr, wm_seticon, icon_small,
                                ctypes.c_void_p(small))
        _icon_debug("WM_SETICON ok big=%s small=%s path=%s"
                    % (bool(big), bool(small), icon_path))
        return True
    except Exception as exc:
        _icon_debug("WM_SETICON EXC: %r" % (exc,))
        return False


def _set_hwnd_app_user_model_id(hwnd, app_id):
    """在窗口句柄上显式设置 AppUserModelID（等价于不可用的 PyQt6.QtWin.setAppUserModelId）。

    仅靠进程级 ``SetCurrentProcessExplicitAppUserModelID`` 在部分 Windows 配置下不足以让
    任务栏按钮图标正确跟随当前窗口图标——必须在窗口 HWND 的属性存储上写入
    ``PKEY_AppUserModel_ID``。本函数用 ctypes 直接调用 shell32 的属性存储接口实现，
    全程 try/except 包裹，**绝不抛异常影响启动**。

    Windows x64 下两处关键布局（旧实现因此恒失败 / 有内存越界风险）：
      * ``PROPVARIANT`` 必须按 24 字节完整声明（8 字节头 + 16 字节联合体），
        只写到 ``pwszVal`` 的 16 字节定义会让 ``SetValue`` 读到未初始化尾部。
      * ``ppv`` 指向 COM 对象，**对象首字段才是虚表指针**：必须先
        ``ctypes.cast(ppv, POINTER(c_void_p))[0]`` 解引用拿到虚表地址，
        再按 ``[6]=SetValue / [7]=Commit / [2]=Release`` 取函数
        （IPropertyStore 虚表前三项为 IUnknown，其后依次是 GetCount、
         GetAt、GetValue、SetValue、Commit，故 SetValue / Commit 分别
         位于第 6、7 项；Release 为第 2 项）。旧实现把对象内存直接当成
         虚表数组，又使用了错误的函数索引，取到的全是无效函数指针。

    Returns:
        bool: 是否成功设置（失败写 ``lakeview_icon.log`` 含 hr / GetLastError）。
    """
    if not hwnd or not app_id or sys.platform != "win32":
        return False
    hwnd = int(hwnd)
    try:
        import ctypes

        hresult = ctypes.c_long
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindow.argtypes = [ctypes.c_void_p]
        user32.IsWindow.restype = ctypes.c_int
        if not user32.IsWindow(ctypes.c_void_p(hwnd)):
            _icon_debug("AUMID: 无效 HWND=%s，跳过" % hwnd)
            return False
        try:
            # Qt 主线程通常已是 STA；重复初始化返回 S_FALSE，属正常情况
            ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        except Exception:
            pass

        class PROPERTYKEY(ctypes.Structure):
            _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]

        # x64: 8 字节头 + 16 字节联合体 = 24；x86: 8 + 8 = 16。
        # 联合体尺寸取 DECIMAL(16/8)，保证与 Windows 的 PROPVARIANT 完全一致。
        ptr_size = ctypes.sizeof(ctypes.c_void_p)
        body_size = 16 if ptr_size == 8 else 8

        class _PropVariantBody(ctypes.Union):
            _fields_ = [("pwszVal", ctypes.c_wchar_p),
                        ("_raw", ctypes.c_ubyte * body_size)]

        class PROPVARIANT(ctypes.Structure):
            _fields_ = [
                ("vt", ctypes.c_ushort),
                ("wReserved1", ctypes.c_ushort),
                ("wReserved2", ctypes.c_ushort),
                ("wReserved3", ctypes.c_ushort),
                ("body", _PropVariantBody),
            ]

        iid_property_store = _guid_from_string(
            '{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}')
        pkey_app_user_model_id = _guid_from_string(
            '{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}')

        shell32.SHGetPropertyStoreForWindow.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHGetPropertyStoreForWindow.restype = hresult

        ppv = ctypes.c_void_p(0)
        hr = shell32.SHGetPropertyStoreForWindow(
            ctypes.c_void_p(hwnd),
            ctypes.byref(iid_property_store),
            ctypes.byref(ppv))
        if hr < 0 or not ppv:
            _icon_debug("AUMID SHGetPropertyStoreForWindow hr=0x%08X lastErr=%s hwnd=%s"
                        % (hr & 0xFFFFFFFF, ctypes.get_last_error(), hwnd))
            return False
        vtbl = None
        try:
            # 先解引用 COM 对象首字段得到虚表地址，再取函数指针数组
            vtbl_ptr = ctypes.cast(ppv, ctypes.POINTER(ctypes.c_void_p))[0]
            if not vtbl_ptr:
                _icon_debug("AUMID vtbl_ptr is NULL hwnd=%s" % hwnd)
                return False
            vtbl = ctypes.cast(
                vtbl_ptr, ctypes.POINTER(ctypes.c_void_p * 8))[0]

            pkey = PROPERTYKEY(pkey_app_user_model_id, 5)
            propvar = PROPVARIANT()
            propvar.vt = 31  # VT_LPWSTR
            # 直接赋 str：ctypes 会把缓冲区挂在 propvar._objects 上，
            # 保证 SetValue / Commit 调用期间指针始终有效。
            propvar.body.pwszVal = app_id

            # IPropertyStore 虚表（IUnknown 占 0..2）：
            #   3=GetCount 4=GetAt 5=GetValue 6=SetValue 7=Commit
            # 旧实现按 4=SetValue / 5=Commit 取函数，实际调用的是 GetAt /
            # GetValue，返回 E_FAIL —— 这正是真机日志 apply_window_aumid ok=False
            # 的根因之一（另一处是未解引用 COM 对象首字段取虚表）。
            set_value = ctypes.WINFUNCTYPE(
                hresult, ctypes.c_void_p,
                ctypes.POINTER(PROPERTYKEY),
                ctypes.POINTER(PROPVARIANT))(vtbl[6])
            commit = ctypes.WINFUNCTYPE(hresult, ctypes.c_void_p)(vtbl[7])
            hr_set = set_value(ppv, ctypes.byref(pkey), ctypes.byref(propvar))
            if hr_set < 0:
                _icon_debug("AUMID SetValue hr=0x%08X lastErr=%s"
                            % (hr_set & 0xFFFFFFFF, ctypes.get_last_error()))
                return False
            hr_commit = commit(ppv)
            if hr_commit < 0:
                _icon_debug("AUMID Commit hr=0x%08X lastErr=%s"
                            % (hr_commit & 0xFFFFFFFF, ctypes.get_last_error()))
                return False
            _icon_debug("AUMID ok hwnd=%s id=%s pvsize=%s"
                        % (hwnd, app_id, ctypes.sizeof(PROPVARIANT)))
            return True
        finally:
            try:
                if vtbl is not None:
                    release = ctypes.WINFUNCTYPE(
                        ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
                    release(ppv)
            except Exception as exc:
                _icon_debug("AUMID Release EXC: %r" % (exc,))
    except Exception as exc:
        _icon_debug("AUMID EXC: %r" % (exc,))
        return False
    return False


class PageThumbItem(QWidget):
    """侧栏页面预览项：上方缩略图 + 下方页码（居中），选中时缩略图描浅蓝边框。

    替代原本“图标在左、文字在右”的列表项，匹配深色侧栏的缩略图浏览样式。
    控件本身负责绘制选中边框（不依赖 QListWidget 的 item 背景），因此把
    QListWidget 的 item 背景设为透明，避免双重边框。
    """

    THUMB_W = 116
    THUMB_H = 150
    BORDER_COLOR = QColor("#93b4f5")   # 选中态浅蓝边框（与参考截图一致）

    def __init__(self, page_number, parent=None):
        super().__init__(parent)
        self._selected = False
        # 已经拿到真实缩略图？（True 时主题刷新不得再画占位图覆盖它）
        self._thumb_loaded = False

        self._thumb = QLabel()
        self._thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._thumb.setFixedSize(self.THUMB_W, self.THUMB_H)

        self._num = QLabel(str(page_number))
        self._num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._num.setFixedHeight(16)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 4)
        layout.setSpacing(4)
        layout.addWidget(self._thumb, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._num, 0, Qt.AlignmentFlag.AlignHCenter)

        # 槽底色 / 页码文字色按系统深浅主题生成（浅色下用深色文字保证可读）
        _thumb_item_apply_theme(self, _current_theme_dark())

    def _draw_placeholder(self):
        """未拿到缩略图时显示共享占位位图（不再逐项分配 QPixmap）。

        ⚠️ 已加载缩略图时不再覆盖（主题刷新会重新调用本方法）。
        """
        if getattr(self, "_thumb_loaded", False):
            return
        self._thumb.setPixmap(_placeholder_pixmap(self.THUMB_W, self.THUMB_H))

    def set_thumbnail(self, pixmap):
        """把渲染好的页面位图填入缩略图区（保持比例、平滑缩放填满显示槽）。

        worker 侧已按 2 倍倍率渲染（请求尺寸的 2×），此处直接把位图按本 QLabel
        的逻辑尺寸（THUMB_W×THUMB_H）等比缩放到**显示槽内**，所见即整页缩略图；
        因源为 2 倍分辨率，缩到逻辑尺寸后在高 DPI 屏（如 DPR≈1.5 的 Redmi Book）
        上仍清晰。不再依赖 devicePixelRatio 做二次换算，避免高分屏下出现裁剪/空白。
        """
        try:
            if pixmap is None or pixmap.isNull():
                return
            scaled = pixmap.scaled(
                self.THUMB_W, self.THUMB_H,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            self._thumb_loaded = True
            self._thumb.setPixmap(scaled)
        except RuntimeError:
            # 控件已被 Qt 删除（clear() 后挂起的回调）——静默忽略
            _diag_trace("PageThumbItem.set_thumbnail")

    def set_selected(self, selected):
        try:
            if self._selected != selected:
                self._selected = selected
                self.update()
        except RuntimeError:
            # 控件已被 Qt 删除——静默忽略
            _diag_trace("PageThumbItem.set_selected")

    def paintEvent(self, event):
        try:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            # 选中态：在缩略图区域外缘画浅蓝圆角边框
            if self._selected:
                r = self._thumb.geometry()
                pen = QPen(self.BORDER_COLOR)
                pen.setWidth(2)
                painter.setPen(pen)
                painter.drawRoundedRect(
                    r.x() - 2, r.y() - 2, r.width() + 4, r.height() + 4, 3, 3)
            super().paintEvent(event)
        except RuntimeError:
            # 控件已被 Qt 删除（clear() 后挂起的 paint 事件）——静默忽略
            _diag_trace("PageThumbItem.paintEvent")
        except Exception:
            _diag_trace("PageThumbItem.paintEvent")


class ImageThumbItem(QWidget):
    """侧栏图片项：上方缩略图 + 下方文件名（居中）。选中时缩略图描浅蓝边框。

    用于图片查看模式：左侧栏列出**同文件夹**图片，点击即切换到该图片。
    """

    THUMB_W = 116
    THUMB_H = 96
    BORDER_COLOR = QColor("#93b4f5")   # 选中态浅蓝边框（与 PageThumbItem 一致）

    def __init__(self, file_name, parent=None):
        super().__init__(parent)
        self._selected = False
        # 已经拿到真实缩略图？（True 时主题刷新不得再画占位图覆盖它）
        self._thumb_loaded = False

        self._thumb = QLabel()
        self._thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._thumb.setFixedSize(self.THUMB_W, self.THUMB_H)

        self._name = QLabel(file_name)
        self._name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._name.setFixedHeight(28)
        self._name.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 4)
        layout.setSpacing(2)
        layout.addWidget(self._thumb, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._name, 0, Qt.AlignmentFlag.AlignHCenter)

        # 槽底色 / 文件名文字色按系统深浅主题生成
        _thumb_item_apply_theme(self, _current_theme_dark())

    def _draw_placeholder(self):
        """未拿到缩略图时显示共享占位位图（不再逐项分配 QPixmap）。

        ⚠️ **已加载缩略图时绝不再画占位图**：主题刷新（``_apply_side_panel_theme``
        → ``_thumb_item_apply_theme``）会重新调用本方法，若无条件覆盖，就会把
        已经解码好的缩略图抹成占位块 —— 表现为「侧栏整排白块」（真机复现：
        云母材质生效后主题被重新应用一次，白块即刻出现）。
        """
        if getattr(self, "_thumb_loaded", False):
            return
        self._thumb.setPixmap(_placeholder_pixmap(self.THUMB_W, self.THUMB_H))

    def set_thumbnail(self, pixmap):
        """把图片位图填入缩略图区（保持比例、平滑缩放填满显示槽）。"""
        try:
            if pixmap is None or pixmap.isNull():
                return
            scaled = pixmap.scaled(
                self.THUMB_W, self.THUMB_H,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            self._thumb_loaded = True
            self._thumb.setPixmap(scaled)
        except RuntimeError:
            # 控件已被 Qt 删除（page_list.clear() 后挂起的回调）——静默忽略
            _diag_trace("ImageThumbItem.set_thumbnail")

    def set_failed(self):
        """标记为「确实拿不到缩略图」：显示带对角叉的占位，避免看起来像还在加载。"""
        try:
            self._thumb_loaded = False
            self._thumb.setPixmap(_placeholder_pixmap(
                self.THUMB_W, self.THUMB_H, failed=True))
        except RuntimeError:
            _diag_trace("ImageThumbItem.set_failed")

    def set_selected(self, selected):
        try:
            if self._selected != selected:
                self._selected = selected
                self.update()
        except RuntimeError:
            # 控件已被 Qt 删除——静默忽略
            _diag_trace("ImageThumbItem.set_selected")

    def paintEvent(self, event):
        try:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self._selected:
                r = self._thumb.geometry()
                pen = QPen(self.BORDER_COLOR)
                pen.setWidth(2)
                painter.setPen(pen)
                painter.drawRoundedRect(
                    r.x() - 2, r.y() - 2, r.width() + 4, r.height() + 4, 3, 3)
            super().paintEvent(event)
        except RuntimeError:
            # 控件已被 Qt 删除（clear() 后挂起的 paint 事件）——静默忽略
            _diag_trace("ImageThumbItem.paintEvent")
        except Exception:
            _diag_trace("ImageThumbItem.paintEvent")


# ── 图片缩略图异步解码（按侧栏滚动位置懒加载）─────────────────────────
class ThumbSignals(QObject):
    """图片缩略图异步解码完成信号：index, gen, QImage。"""
    finished = pyqtSignal(int, int, object)


class ImageThumbTask(QRunnable):
    """后台解码单张图片为 QImage（QImage 可跨线程，QPixmap 不可）。"""

    def __init__(self, index, path, gen, signals):
        super().__init__()
        self.index = index
        self.path = path
        self.gen = gen
        self.signals = signals

    def run(self):
        # QImageReader 缩放解码：直接产出 232×192 小图，绝不全尺寸 decode。
        # 全尺寸 QImage 跨线程回传后还要在 GUI 线程 QPixmap.fromImage（同步、
        # 数十 MB/张），会卡死界面；小图则几乎零成本。
        img = _decode_thumbnail(self.path)
        try:
            # 窗口关闭时 signals 可能已被 Qt 销毁；线程池里的过期任务不应抛
            # "wrapped C/C++ object ... has been deleted" 污染退出日志。
            # 解码失败时回传 None：主进程据此把该项标成「失败」占位（带对角叉），
            # 而不是永远停在一块看不出所以然的白色方块。
            self.signals.finished.emit(self.index, self.gen, img)
        except RuntimeError:
            pass


class LakeSplash(QWidget):
    """Lake View 启动画面（自定义 QWidget，替代旧 QSplashScreen）。

    整个画面为蓝色背景——深色模式偏深蓝、浅色模式正常蓝；字体统一微软雅黑：
    左上角“Lake Office”，中部居中透明背景（保留原生配色）的查看器图标 + “Lake View”，
    图标与产品名下方为“未知进度”的滑动进度条；左下角状态文案、右下角版权信息。

    状态文案随加载阶段变化：``正在启动`` → ``正在打开：[文件名]`` → ``正在处理：[文件名]``。
    """

    def __init__(self, filepath=""):
        super().__init__()
        self._status = "正在启动"
        self._phase = 0.0              # 进度条动画相位 0..1（三角波）
        self._filepath = filepath

        dark = _is_dark_mode()
        if dark:
            self._bg_top = QColor("#0F2440")     # 深蓝（上）
            self._bg_bot = QColor("#16335E")     # 深蓝（下）
        else:
            self._bg_top = QColor("#2F66C4")     # 正常蓝（上）
            self._bg_bot = QColor("#3C78D8")     # 正常蓝（下）
        self._fg = QColor("#FFFFFF")
        self._sub = QColor(255, 255, 255, 217)   # 半透明白（次要文案）
        self._track = QColor(255, 255, 255, 64)  # 进度条轨道
        self._ind = QColor(255, 255, 255, 235)   # 进度条指示块

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.SplashScreen)
        self.resize(520, 320)

        # 居中到主屏
        try:
            screen = QApplication.primaryScreen()
            rect = screen.availableGeometry() if screen is not None else QRect(0, 0, 800, 600)
            self.move(rect.center() - self.rect().center())
        except Exception:
            pass

        # 图标只加载/染白一次，避免每帧重复
        self._icon = _load_viewer_icon(72)

        # 设置窗口图标：启动画面是首个顶层窗口，作为任务栏分组的"代表窗口"，
        # 若它自身没有窗口图标，任务栏会缓存空白图标（标题栏/任务管理器正常但任务栏空白的根因）。
        # 必须显式设置，与 exe 内嵌图标（view_icon.ico）保持一致。
        try:
            _app_icon = _load_app_icon()
            if _app_icon is not None and not _app_icon.isNull():
                self.setWindowIcon(_app_icon)
        except Exception:
            pass

        # “未知进度”滑动动画
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(28)

    def _tick(self):
        """推进进度条相位并请求重绘（三角波：0→1→0）。"""
        self._phase += 0.02
        if self._phase > 1.0:
            self._phase = 0.0
        self.update()

    def set_status(self, text):
        """外部更新左下角状态文案（如“正在打开：xxx”）。"""
        if text != self._status:
            self._status = text
            self.update()

    def set_file(self, filepath):
        self._filepath = filepath
        self.update()

    def closeEvent(self, event):
        try:
            self._timer.stop()
        except Exception:
            pass
        super().closeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        w, h = self.width(), self.height()

        # 背景：上深下浅一档的竖向渐变（同色系、无阴影无边框，仍是纯蓝长方形）
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0, self._bg_top)
        grad.setColorAt(1, self._bg_bot)
        painter.fillRect(0, 0, w, h, grad)

        def font(sz, bold=False):
            f = QFont("Microsoft YaHei", sz)
            f.setBold(bold)
            return f

        # 左上角：Lake Office
        painter.setPen(self._fg)
        painter.setFont(font(13, True))
        painter.drawText(22, 20, 260, 26,
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                         "Lake Office")

        # 中部居中：图标 + Lake View
        # 固定逻辑尺寸 icon_size，并用 5 参 drawPixmap 强制绘到 icon_size×icon_size
        # 目标矩形——避免高分屏下 QIcon.pixmap 返回带 devicePixelRatio 的 pixmap
        # 被 drawPixmap 放大（DPR=2 时会变成 144px），从而压到文字/进度条上。
        icon_size = 72
        ix = (w - icon_size) // 2
        iy = 74
        if not self._icon.isNull():
            painter.drawPixmap(ix, iy, icon_size, icon_size, self._icon)

        painter.setPen(self._fg)
        title_font = font(30, True)
        painter.setFont(title_font)
        title_h = painter.fontMetrics().height()
        title_y = iy + icon_size + 18
        painter.drawText(0, title_y, w, title_h,
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                         "Lake View")

        # 图标与产品名下方：未知进度滑动条（居中），与标题留出明确间距
        bar_w, bar_h = 300, 6
        bar_x = (w - bar_w) // 2
        bar_y = title_y + title_h + 26
        painter.setPen(QColor(0, 0, 0, 0))   # 无描边（透明笔，PyQt5/6 均安全）
        painter.setBrush(self._track)
        painter.drawRoundedRect(bar_x, bar_y, bar_w, bar_h, bar_h // 2, bar_h // 2)
        ind_w = int(bar_w * 0.35)
        pos = int((bar_w - ind_w) * self._phase)
        painter.setBrush(self._ind)
        painter.drawRoundedRect(bar_x + pos, bar_y, ind_w, bar_h,
                                bar_h // 2, bar_h // 2)

        # 左下角：状态文案（与右下角版权共用底部同一横带，左/右对齐互不重叠）
        st = self._status
        if self._filepath and self._status == "正在启动":
            st = "正在打开：%s" % os.path.basename(self._filepath)
        painter.setPen(self._sub)
        painter.setFont(font(11))
        painter.drawText(22, h - 40, w - 44, 28,
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, st)

        # 右下角：版权信息
        painter.setPen(self._sub)
        painter.setFont(font(10))
        painter.drawText(22, h - 40, w - 44, 28,
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                         "© OuyangQiuli")

        painter.end()


def _make_splash(filepath, aumid='lakeview.viewer.1'):
    """创建并显示 Lake View 启动画面（自定义 QWidget）。

    Args:
        filepath: 待打开的 PDF 路径（仅用于取 basename 作为提示文案）。
        aumid: 启动画面对应的 AppUserModelID。放映子进程的启动画面必须用
            独立 AUMID（lakeview.viewer.slideshow.1），否则它会以主程序
            的 AUMID 进入任务栏分组，污染主程序的图标/分组。
    """
    splash = LakeSplash(filepath)
    splash.show()
    # 在启动画面 HWND 上显式设置 AppUserModelID（它是首个顶层窗口，
    # 作为任务栏分组代表窗口时决定任务栏图标，故必须显式设置）
    try:
        ok = _set_hwnd_app_user_model_id(int(splash.winId()), aumid)
        _icon_debug("apply_window_aumid(splash) ok=%s aumid=%s" % (ok, aumid))
    except Exception as e:
        _icon_debug("apply_window_aumid(splash) EXC: %r" % (e,))
    return splash


def _get_desktop_dir():
    """返回桌面目录，用于"打开文件"对话框的默认定位。

    PyQt6 用作用域枚举 ``QStandardPaths.StandardLocation.DesktopLocation``，
    PyQt5 用旧式枚举 ``QStandardPaths.DesktopLocation``；两者都尝试，
    取不到时回退到 ``~/Desktop``，再不行返回空串（由系统决定默认目录）。
    """
    try:
        from gui._qt_compat import QStandardPaths
        loc = getattr(QStandardPaths.StandardLocation, "DesktopLocation", None)
        if loc is None:
            loc = getattr(QStandardPaths, "DesktopLocation", None)
        if loc is not None:
            d = QStandardPaths.writableLocation(loc)
            if d and os.path.isdir(d):
                return d
    except Exception:
        pass
    d = os.path.expanduser("~/Desktop")
    return d if os.path.isdir(d) else ""


def _windows_version():
    """返回真实 Windows 版本 (major, minor, build)，非 Windows 返回 None。

    使用 ntdll.RtlGetVersion 而非 GetVersionEx / sys.getwindowsversion：
    后者受应用程序 manifest 的“版本谎言”影响（未声明支持 Win10 时会
    谎报为 6.2/Win8），可能让真实 Win10 被误判为 Win8，触发错误的版本结论。
    RtlGetVersion 始终返回内核真实版本，不受 manifest 影响。
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class OSVERSIONINFOEXW(ctypes.Structure):
            _fields_ = [
                ("dwOSVersionInfoSize", wintypes.ULONG),
                ("dwMajorVersion", wintypes.ULONG),
                ("dwMinorVersion", wintypes.ULONG),
                ("dwBuildNumber", wintypes.ULONG),
                ("dwPlatformId", wintypes.ULONG),
                ("szCSDVersion", wintypes.WCHAR * 128),
                ("wServicePackMajor", wintypes.USHORT),
                ("wServicePackMinor", wintypes.USHORT),
                ("wSuiteMask", wintypes.USHORT),
                ("wProductType", wintypes.BYTE),
                ("wReserved", wintypes.BYTE),
            ]

        info = OSVERSIONINFOEXW()
        info.dwOSVersionInfoSize = ctypes.sizeof(info)
        # RtlGetVersion 返回 NTSTATUS；STATUS_SUCCESS == 0
        status = ctypes.windll.ntdll.RtlGetVersion(ctypes.byref(info))
        if status == 0:
            return (info.dwMajorVersion, info.dwMinorVersion, info.dwBuildNumber)
    except Exception:
        pass
    # 兜底
    try:
        v = sys.getwindowsversion()
        return (v.major, v.minor, v.build)
    except Exception:
        return None


def _check_os_compatibility():
    """按构建版本做系统版本检查（版本检查）。

    M 版（PyQt6 / QT_VERSION==6）面向 Windows 10 及以上；
    C 版（PyQt5 / QT_VERSION==5）面向 Windows 7–8.1。
    系统不匹配时给出明确提示，引导用户使用正确的版本。

    返回值：
        需要在启动后以非模态展示的提示文本（C 版运行于 Win10/11 时），
        无需提示时返回 None。阻塞型不兼容（critical + sys.exit）仍在
        本函数内直接处理。

    设置环境变量 LAKEVIEW_SKIP_OS_CHECK=1 可跳过本检查
    （仅供自动化测试 / 特殊环境使用）。
    """
    if os.environ.get("LAKEVIEW_SKIP_OS_CHECK") == "1":
        return

    from gui._qt_compat import QT_VERSION, QMessageBox

    ver = _windows_version()
    if ver is None:
        # 非 Windows 平台（理论不存在）：跳过检查
        return
    major, minor, build = ver
    win_label = f"Windows {major}.{minor}"

    # M 版：需要 Windows 10 及以上（major >= 10）
    if QT_VERSION == 6:
        if major < 10:
            QMessageBox.critical(
                None,
                "系统版本不兼容",
                f"当前安装的是 Lake View 的 Windows 10 及以上版本（M 版），\n"
                f"但检测到 {win_label}。\n\n"
                f"该版本基于 PyQt6，无法在 Windows 10 之前运行。\n"
                f"请改用适用于 Windows 7–8.1 的 C 版本。"
            )
            sys.exit(1)
        return

    # C 版：面向 Windows 7–8.1（major == 6，即 6.1 / 6.2 / 6.3）
    if major >= 10:
        # Windows 10/11：并非最佳选择，提示但不阻止。
        # 注意：不能在此处裸调 QMessageBox 弹模态框——C 版（PyQt5）在
        # Win10/11 上该启动时点弹原生模态对话框会触发原生层
        # access violation（QA 实证：启动约 2s 即崩，rc=139）。
        # 改为把提示文本返回给 run_viewer，待主窗口与事件循环就绪后
        # 以非模态方式延迟展示（见 _show_os_compat_hint）。
        return (
            f"当前安装的是 Lake View 的 Windows 7–8.1 版本（C 版），\n"
            f"但检测到 {win_label}。\n\n"
            f"该版本基于 PyQt5，在 Windows 10 及以上并非最佳选择。\n"
            f"建议使用适用于 Windows 10 及以上的 M 版本以获得更好体验。\n\n"
            f"如确需在此系统上使用，可点击“确定”关闭本提示继续使用。"
        )
    elif major < 6 or (major == 6 and minor < 1):
        # 低于 Windows 7（如 Vista / XP）不可用
        QMessageBox.critical(
            None,
            "系统版本不兼容",
            f"当前安装的是 Lake View 的 Windows 7–8.1 版本（C 版），\n"
            f"但检测到 {win_label}。\n\n"
            f"该版本需要 Windows 7 及以上。请升级系统或改用兼容版本。"
        )
        sys.exit(1)


def _show_os_compat_hint(message, parent=None):
    """以非模态方式展示系统版本提示（不阻塞、不泵嵌套事件循环）。

    供 run_viewer 在主窗口与事件循环就绪后延迟调用：用 QMessageBox
    的 show()（非模态）而非 warning()/exec()（模态），避免在 C 版
    （PyQt5/Win10+）上复现启动早期原生模态对话框的 access violation。
    """
    try:
        # PyQt6 仅暴露作用域枚举；PyQt5 两者皆可，作用域写法双绑定通吃
        try:
            icon = QMessageBox.Icon.Warning
            ok_btn = QMessageBox.StandardButton.Ok
        except AttributeError:
            icon = QMessageBox.Warning
            ok_btn = QMessageBox.Ok
        try:
            delete_on_close = Qt.WidgetAttribute.WA_DeleteOnClose
        except AttributeError:
            delete_on_close = Qt.WA_DeleteOnClose
        box = QMessageBox(parent)
        box.setWindowTitle("版本提示")
        box.setText(message)
        box.setIcon(icon)
        box.setStandardButtons(ok_btn)
        box.setAttribute(delete_on_close)
        box.show()
    except Exception as e:
        print(f"显示系统版本提示失败: {e}")


def _chinese_translations_dir():
    """定位当前 Qt 绑定的 translations 目录（frozen / 开发环境均适用）。

    ⚠️ **两个绑定的目录层级不同**（这是迁移里最容易漏的一处，漏改会导致
    原生对话框（QFileDialog / QMessageBox 按钮）不回中文）：

        * PyQt6  ：``PyQt6/Qt6/translations``
        * PySide6: **``PySide6/translations``** ← 没有中间的 ``Qt6`` 一层
    """
    try:
        from utils.qt_binding import BACKEND as _BACKEND
    except Exception:
        return None
    if _BACKEND == "pyside6":
        rel = ("PySide6", "translations")
        dev_rel = ("translations",)
    else:
        rel = ("PyQt6", "Qt6", "translations")
        dev_rel = ("Qt6", "translations")
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
        cand = os.path.join(base, "_internal", *rel)
    else:
        try:
            import importlib
            pkg = importlib.import_module("PySide6" if _BACKEND == "pyside6"
                                          else "PyQt6")
            base = os.path.dirname(pkg.__file__)
            cand = os.path.join(base, *dev_rel)
        except Exception:
            return None
    return cand if os.path.isdir(cand) else None


# 保活中文翻译器，避免其被 GC 后翻译失效（Qt 不持有 Python 侧对象所有权）
_ZH_TRANSLATORS = []


def _install_chinese_qt_translations(app):
    """强制进程区域为简体中文，并加载 zh_CN 的 Qt 翻译（仅中文，非中文不加载）。

    本程序仅面向简体中文、繁体中文用户：原生对话框（打开文件、消息框按钮等）
    走中文；不加载任何其它语言翻译。
    """
    global _ZH_TRANSLATORS
    try:
        from utils.qt_binding import qt_core as _qbc
        QTranslator = _qbc.QTranslator
        QLocale = _qbc.QLocale
        QLocale.setDefault(QLocale(QLocale.Language.Chinese,
                                   QLocale.Country.China))
        td = _chinese_translations_dir()
        if not td:
            return
        for name in ("qt_zh_CN", "qtbase_zh_CN", "qtdeclarative_zh_CN"):
            tr = QTranslator(app)
            if tr.load(name, td) and not tr.isEmpty():
                app.installTranslator(tr)
                _ZH_TRANSLATORS.append(tr)
    except Exception as e:
        print("加载中文翻译失败（已忽略）: %s" % e)


def run_viewer(filepath="", slideshow_mode=False, start_page=0,
               open_settings=False):
    """运行查看器

    Args:
        filepath: 启动即打开的文档路径（空串表示不打开）
        slideshow_mode: True 时以"放映子进程"方式运行——独立 AUMID、
            窗口标题 "Lake View 放映"、不启动单实例 IPC 服务端、打开文档后
            自动进入全屏放映，退出放映即结束该进程。False 为常规查看器。
        start_page: 放映起始页（0-based），仅 slideshow_mode 生效
        open_settings: 为 True 时在事件循环就绪后自动打开设置对话框
            设置对话框（不在构造期弹模态框，避免阻塞启动画面/图标初始化）。
    """
    try:
        # 尽早安装全局异常处理器：它只替换 sys.excepthook / threading.excepthook，
        # 不依赖 QApplication，因此放在最前面即可覆盖后续所有初始化代码。
        try:
            install_crash_handler()
        except Exception as hook_error:
            print(f"安装崩溃处理器失败: {hook_error}")

        # 高分屏缩放：PyQt5 需要显式开启（PyQt6 默认开）；必须在 QApplication 创建前调用
        set_high_dpi()

        # 程序仅支持简体中文 / 繁体中文：在创建 QApplication 前强制进程默认区域为
        # 简体中文（zh_CN），使 Qt 本地化资源走中文、非中文语言不被加载/支持。
        try:
            from utils.qt_binding import qt_core as _qbc2
            QLocale = _qbc2.QLocale
            QLocale.setDefault(QLocale(QLocale.Language.Chinese,
                                       QLocale.Country.China))
        except Exception:
            pass

        # QtWebEngine 兼容：本程序对 WebEngine 采用懒导入（仅打开 HTML 时才
        # import PyQt6.QtWebEngineWidgets）。QtWebEngine 要求该模块在 QApplication
        # 创建前导入，否则打开 HTML 会抛
        # "QtWebEngineWidgets must be imported or Qt.AA_ShareOpenGLContexts must be
        # set before a QCoreApplication instance is created"。为保留懒导入优势，
        # 提前设置 AA_ShareOpenGLContexts，使后续再导入 WebEngine 也能成功。
        try:
            from utils.qt_binding import qt_core as _QtCore
            _share = getattr(_QtCore.ApplicationAttribute,
                            "AA_ShareOpenGLContexts", None)
            if _share is None:
                _share = getattr(_QtCore, "AA_ShareOpenGLContexts", None)
            if _share is not None:
                QApplication.setAttribute(_share, True)
        except Exception:
            pass

        app = QApplication(sys.argv)

        # 全局样式：Fusion 风格 + QSS。
        # Windows 原生风格（windowsvista / windows11）**不实现** QScrollBar 的
        # QSS subcontrol（::handle / ::add-line / ::sub-line ...），写在样式表里
        # 完全不生效 —— 滚动条永远是系统画的那条窄条。Fusion 是 Windows 上唯一
        # 完整支持 QScrollBar QSS 的内置风格，所以必须在这里（**任何控件创建
        # 之前**）换风格 + 挂样式表。
        try:
            from gui.app_style import apply_global_style
        except ImportError:  # pragma: no cover - 裁剪环境兜底
            from app_style import apply_global_style  # type: ignore[no-redef]
        try:
            apply_global_style(app)
        except Exception as exc:  # noqa: BLE001 - 换风格失败不阻塞启动
            print("应用全局样式失败（保留原生风格）: %r" % (exc,))

        # 应用自己的界面语言（简体中文 / 繁體中文 / English）。
        # 必须在**任何 UI 创建之前**设定：控件树翻译用当前语言查表。
        try:
            from utils.config import AppConfig as _Cfg
            from utils.i18n import set_language as _set_lang
            _set_lang(_Cfg().get_ui_language())
        except Exception as exc:  # noqa: BLE001 - 语言设置失败用默认简中
            print("应用界面语言失败: %r" % (exc,))

        # 加载 zh_CN 的 Qt 翻译（原生对话框走中文）
        _install_chinese_qt_translations(app)

        # 放映子进程：使用独立 AppUserModelID，任务栏独立显示为
        # "Lake View 放映进程"，不与主查看器进程合并分组。
        if slideshow_mode:
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "lakeview.viewer.slideshow.1")
            except Exception:
                pass

        # 尽早设置应用图标（必须在创建启动画面之前）：
        # 启动画面是进程的首个顶层窗口，若此时应用图标尚为空，
        # 它会继承空图标并成为 AUMID 任务栏分组的“代表窗口”，
        # 导致任务栏按钮显示空白图标。提前设置后，启动画面与主窗口都会拿到正确图标。
        _early_app_icon = None
        try:
            _icon_debug("---- run_viewer icon init ----")
            _icon_debug("frozen=%s exe=%s" % (
                getattr(sys, "frozen", False),
                sys.executable if getattr(sys, "frozen", False) else __file__))
            _early_app_icon = _load_app_icon()
            _icon_debug("early icon loaded=%s" % (_early_app_icon is not None))
            if _early_app_icon is not None:
                app.setWindowIcon(_early_app_icon)
        except Exception as _icon_err:
            print(f"预置应用图标失败: {_icon_err}")

        try:
            # 供崩溃处理器在 Qt 事件循环内弹出对话框
            set_main_thread_app(app)
        except Exception:
            pass

        # 系统版本检查：R 面向 Windows 10+，Re 面向 Windows 7–8.1
        # 返回非 None 时为 C 版运行于 Win10/11 的"提示但不阻止"文案，
        # 延迟到事件循环就绪后非模态展示（见下方 QTimer.singleShot）。
        os_compat_hint = _check_os_compatibility()

        # 启动窗口（Adobe 风格）：必须先于主窗口出现。
        # 打开文件时显示"正在打开：[文件名]"，首屏渲染完成 / 打开失败 / 超时兜底后自动关闭。
        startup_splash = None
        if filepath:
            try:
                # 放映子进程使用独立 AUMID，避免其启动画面与主程序在任务栏碰撞
                # （否则会污染主程序的任务栏图标分组，造成图标丢失/错乱）。
                if slideshow_mode:
                    startup_splash = _make_splash(
                        filepath, aumid='lakeview.viewer.slideshow.1')
                else:
                    startup_splash = _make_splash(filepath)
                # 启动画面作为首个顶层窗口，显式设置图标，
                # 避免其成为任务栏分组代表窗口时显示空白图标
                if startup_splash is not None and _early_app_icon is not None:
                    try:
                        startup_splash.setWindowIcon(_early_app_icon)
                    except Exception:
                        pass
                # 放映子进程：启动画面文案改为"正在准备放映"，不显示"正在打开"
                if slideshow_mode and startup_splash is not None:
                    startup_splash.set_status("正在准备放映")
                # 先让启动画面绘制出来，避免随后主窗口初始化期间它"迟到"
                QApplication.processEvents()
            except Exception as splash_err:
                print(f"创建启动窗口失败: {splash_err}")
                startup_splash = None

        # 有启动画面时，主窗口延迟到 splash 关闭后再显示（实现"先启动画面→后主窗口"）
        viewer = LakeViewViewer(defer_show=bool(startup_splash))
        try:
            # 崩溃时隐藏主窗口，避免半死的界面挡住崩溃对话框
            set_main_window_ref(viewer)
        except Exception:
            pass

        viewer._startup_splash = startup_splash
        # 记录是否放映子进程：放映模式下不需要左侧页码栏缩略图（其快速视图
        # 自有缩略图逻辑），避免无谓地拉起预读子进程。
        viewer._slideshow_mode = bool(slideshow_mode)
        # 需要自动打开设置对话框时（open_settings=True）：等事件循环跑起来再弹
        if open_settings and not slideshow_mode:
            qt_safe.defer(0, viewer, viewer._open_settings)

        # 放映子进程：独立窗口标题 + 独立 HWND 级 AUMID（覆盖构造函数里
        # 的 lakeview.viewer.1），任务栏显示为 "Lake View 放映进程"。
        if slideshow_mode:
            try:
                viewer.setWindowTitle("Lake View · 放映")
                _set_hwnd_app_user_model_id(
                    int(viewer.winId()), "lakeview.viewer.slideshow.1")
            except Exception:
                pass
            # 放映子进程不启动单实例 IPC 服务端（避免抢互斥量 / 监听端口冲突）
        else:
            # 成为单实例服务端：后续实例发来的 PDF 会在新标签页中打开
            _start_instance_server(viewer)

        # 启动自愈（仅主界面，非投影/缩略图子进程）：把「已由本程序打开、但
        # UserChoice 记的是 Applications\view.exe 或旧通用 ProgID」的扩展名
        # 升级为分组 ProgID，否则 TXT / 图片只能显示应用通用图标。
        # 延迟到事件循环空闲时执行，不阻塞首屏；函数内部吞掉所有异常。
        if not slideshow_mode:
            qt_safe.defer(300, viewer, viewer._repair_legacy_file_associations)

        # GPU 加速 / 云母：按用户配置在启动时应用。放到事件循环的第一个空闲拍，
        # 保证窗口（HWND）已创建、主界面已布局，且不阻塞启动画面关闭。
        # ⚠️ 探测走工作线程（冷启同步探测实测约 169ms，会推迟首屏）：探测期间保持
        # CPU 路径与不透明背景，结果回来后由 gpu_caps_ready 信号回到主线程再切 GPU；
        # 2s 未回则放弃（保持 CPU）。放映 / 缩略图子进程一律不应用（内部也有守卫）。
        if not slideshow_mode:
            qt_safe.defer(0, viewer, viewer.start_gpu_acceleration_async)

        if filepath:
            # 安全兜底：15s 后无论如何关闭启动窗口，避免极端情况下卡住
            qt_safe.defer(15000, viewer, viewer._close_startup_splash)

            def _open_with_status():
                # 进入“正在打开”阶段：状态栏/启动画面更新为正在打开文件名
                # （放映子进程已显示“正在准备放映”，不再覆盖为“正在打开”）
                if startup_splash is not None and not slideshow_mode:
                    try:
                        startup_splash.set_status(
                            "正在打开：%s" % os.path.basename(filepath))
                    except Exception:
                        pass
                viewer.open_file(filepath)
                # 放映子进程：文档打开后立即进入全屏放映
                if slideshow_mode:
                    qt_safe.defer(80, viewer, _enter_slideshow_mode,
                                  viewer, start_page)

            qt_safe.defer(200, viewer, _open_with_status)

        # C 版 Win10/11 的"提示但不阻止"：等事件循环跑起来、启动画面/
        # 主窗口稳定后再非模态展示（延迟 1200ms），绝不在启动早期弹原生模态框
        # （放映子进程为独立全屏场景，跳过该提示）
        if os_compat_hint and not slideshow_mode:
            qt_safe.defer(1200, viewer, _show_os_compat_hint,
                          os_compat_hint, viewer)

        # 空闲 EcoQoS：一段时间无用户输入后进入 EcoQoS（Windows 任务栏显示绿色叶子），
        # 一旦有输入立即退出。属于 M 版节能特性，失败静默降级，不影响主流程。
        try:
            from utils.eco_qos import IdleEcoController
            viewer._idle_eco = IdleEcoController(app, idle_ms=60000)
        except Exception as _eco_err:
            viewer._idle_eco = None
            print(f"初始化空闲 EcoQoS 失败: {_eco_err}")

        sys.exit(app.exec())
    except Exception as e:
        # 先固化原始异常的堆栈，避免后续兜底逻辑内的异常覆盖 format_exc()
        original_tb = traceback.format_exc()
        
        try:
            from gui.crash_dialog import CrashDialog
        except ImportError:
            try:
                from crash_dialog import CrashDialog
            except ImportError:
                CrashDialog = None
        
        try:
            CrashDialog.show_crash_dialog(type(e), e, e.__traceback__)
        except Exception:
            # 崩溃对话框不可用时的终极兜底
            try:
                QMessageBox.critical(
                    None,
                    "致命错误",
                    f"程序启动失败:\n{str(e)}\n\n{original_tb}"
                )
            except Exception:
                print(f"程序启动失败:\n{str(e)}\n\n{original_tb}", file=sys.stderr)
        sys.exit(1)


def _enter_slideshow_mode(viewer, start_page, attempt=0):
    """放映子进程：文档打开后进入全屏放映。

    退出放映（Esc）即结束整个放映子进程，避免残留一个孤儿查看器窗口。
    依赖 SlideshowController.on_stop 回调（slideshow.py 提供，未设置时
    行为不变，故主进程调用此函数前请先确认 on_stop 已就绪）。

    ``attempt`` 用于重试：文档尚未加载完成时页数为 0，``slideshow.start()``
    会直接返回 False（此前是静默失败，用户只看到"放映没反应/不去全屏"）。
    这里最多重试 20 次（约 5 秒），确保真正进入全屏。
    """
    slideshow = getattr(viewer, "slideshow", None)
    if slideshow is None:
        return
    # 退出放映后结束放映子进程（None 时 and 短路，安全）
    slideshow.on_stop = (
        lambda: QApplication.instance() and QApplication.instance().quit())
    ok = False
    try:
        ok = bool(slideshow.start(start_page))
    except Exception as e:
        print(f"进入放映失败: {e}")
        ok = False
    if ok:
        # 放映子进程：进入全屏后立刻收掉启动画面。启动画面带 WindowStaysOnTopHint，
        # 若留在全屏之上会盖住放映（用户观感是"点了放映只看到'正在准备放映'，迟迟
        # 不进全屏"），并且它本身也是一个独立的置顶窗口——必须关掉，确保放映子进程
        # 只剩一个全屏窗口，不残留普通/启动窗口。
        try:
            if getattr(viewer, "_startup_splash", None) is not None:
                viewer._close_startup_splash()
        except Exception:
            pass
        # 保险：启动画面关闭时的 show()、窗口状态还原等路径都可能把全屏打回
        # 普通窗口，这里再确认一次全屏
        try:
            if not viewer.isFullScreen():
                viewer.showFullScreen()
        except Exception:
            pass
        return
    # 未成功：文档可能尚未打开完（页数为 0），稍后重试
    if attempt < 20:
        # 重试同样绑定 viewer 生命周期：放映窗口已关闭时不再递归重试
        qt_safe.defer(250, viewer, _enter_slideshow_mode,
                      viewer, start_page, attempt + 1)


def _install_orientation_watch(window):
    """为窗口装上"屏幕方向 / 几何变化"监听（平板竖屏与翻转自适应）。

    监听项：
      * ``QScreen.orientationChanged`` —— 设备旋转（平板翻转）；
      * ``QScreen.geometryChanged`` / ``availableGeometryChanged`` —— 分辨率
        或系统缩放变化；
      * ``QScreen.logicalDotsPerInchChanged`` —— 跨不同 DPI 屏幕移动。

    全部包在 try/except 内，任何失败都不影响主流程。
    """
    try:
        screen = window.screen()
    except Exception:
        screen = None
    if screen is None:
        try:
            from utils.qt_binding import qt_gui as _qbg
            QGuiApplication = _qbg.QGuiApplication
            screen = QGuiApplication.primaryScreen()
        except Exception:
            screen = None
    if screen is None:
        return

    def _on_change(*_args):
        try:
            _on_window_orientation_changed(window)
        except Exception:
            pass

    for signal_name in ("orientationChanged", "geometryChanged",
                        "availableGeometryChanged",
                        "logicalDotsPerInchChanged"):
        signal = getattr(screen, signal_name, None)
        if signal is None:
            continue
        try:
            signal.connect(_on_change)
        except Exception:
            pass
    try:
        window._orientation_screen = screen
        window._last_portrait = _screen_is_portrait(window)
    except Exception:
        pass


def _on_window_orientation_changed(window):
    """屏幕方向/几何变化后的自适应处理。

    竖屏：宽度紧张，正文优先 —— 暂时收起左侧页码栏（记住用户原始偏好）；
    翻回横屏：恢复用户偏好。两种情况都让页面按新视口重新适应。
    """
    try:
        portrait = _screen_is_portrait(window)
    except Exception:
        return
    last = getattr(window, "_last_portrait", None)
    try:
        window._last_portrait = portrait
    except Exception:
        pass
    if last is not None and portrait == last:
        # 方向没变：只在页面已打开时重新适应一次
        try:
            renderer = getattr(window, "pdf_renderer", None)
            if renderer is not None and getattr(renderer, "doc", None) is not None:
                renderer.fit_to_window()
        except Exception:
            pass
        return

    nav = getattr(window, "nav_panel", None)
    if nav is not None and not getattr(window, "_slideshow_mode", False):
        try:
            if portrait:
                if not getattr(window, "_nav_panel_pref_saved", False):
                    window._nav_panel_pref_saved = True
                    window._nav_panel_pref = bool(
                        getattr(window, "nav_panel_visible", True))
                if nav.isVisible():
                    nav.setVisible(False)
                    window.nav_panel_visible = False
            else:
                if getattr(window, "_nav_panel_pref_saved", False):
                    window._nav_panel_pref_saved = False
                    # 只有 PDF / 图片才允许恢复侧栏；MD / TXT / HTML / 开始页
                    # 即便在竖屏前保存过偏好，横屏后也必须保持隐藏。
                    allowed = (window._page_list_allowed()
                               if hasattr(window, "_page_list_allowed") else False)
                    pref = allowed and bool(getattr(window, "_nav_panel_pref", True))
                    window._set_nav_panel_visible(pref)
        except Exception:
            pass

    # 竖屏时若窗口超出屏幕可用区域，缩回屏幕内
    if portrait:
        try:
            screen = window.screen()
            if screen is not None:
                geo = screen.availableGeometry()
                if geo.width() > 0 and (window.width() > geo.width()
                                        or window.height() > geo.height()):
                    window.resize(min(window.width(), geo.width()),
                                  min(window.height(), geo.height()))
        except Exception:
            pass

    # 页面按新视口重新适应
    try:
        renderer = getattr(window, "pdf_renderer", None)
        if renderer is not None and getattr(renderer, "doc", None) is not None:
            renderer.fit_to_window()
    except Exception:
        pass


def _screen_is_portrait(window):
    """判断窗口所在屏幕是否为竖屏（高 > 宽）。取不到信息时按 False 处理。"""
    screen = None
    try:
        screen = window.screen()
    except Exception:
        screen = None
    if screen is None:
        try:
            from utils.qt_binding import qt_gui as _qbg
            QGuiApplication = _qbg.QGuiApplication
            screen = QGuiApplication.primaryScreen()
        except Exception:
            screen = None
    if screen is None:
        return False
    try:
        geo = screen.availableGeometry()
        if geo.width() <= 0 or geo.height() <= 0:
            return False
        return geo.height() > geo.width()
    except Exception:
        return False


if __name__ == "__main__":
    filepath = sys.argv[1] if len(sys.argv) > 1 else ""
    run_viewer(filepath)
