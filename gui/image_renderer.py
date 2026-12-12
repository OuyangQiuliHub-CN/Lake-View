# -*- coding: utf-8 -*-
"""图片查看渲染器（M 版特性）。

支持常见图片格式（png/jpg/jpeg/bmp/gif/tiff/webp/tga/svg/ico/xpm/jfif/heic/heif 等），
基于 QScrollArea + QLabel 显示。打开某图片时，自动把**同一文件夹**下的其他
图片收集为“页面”列表，供左侧栏浏览（缩略图 + 文件名）；点击即切换到该图片。

媒体能力（2026-12 新增）：
    * **动图**：GIF / APNG / WebP 多帧用 ``QMovie`` 播放（受菜单
      「查看 → 播放实况照片」开关控制），超大/超长动图自动降级为静态首帧；
    * **HEIF/HEIC**：Qt 原生不认，走 ``utils.image_decode``（Pillow + pillow_heif）；
    * **实况照片**：``.heic`` 同目录同名 ``.mov`` 视为 Live Photo，
      由 ``QMediaPlayer + QVideoWidget`` 播放（默认静音）。

与 PDFRenderer / MarkdownRenderer / HTMLRenderer 共用主窗口调用的一套统一
接口（鸭子类型），因此必须镜像 PDFRenderer 的公共方法签名。
"""

import os

from gui._qt_compat import (
    QWidget, QVBoxLayout, QScrollArea, QLabel,
    QSizePolicy, Qt, pyqtSignal, QImage, QPixmap,
    QSize, QMovie, QUrl, QTimer,
)

# 统一图片解码（HEIF 回退 Pillow）。不可用时退回旧行为（QPixmap.load）。
try:  # pragma: no cover - 仅在裁剪环境缺失
    from utils import image_decode  # type: ignore
except Exception:  # pragma: no cover
    image_decode = None  # type: ignore[assignment]

# GL 视口工厂：Qt6 里 QOpenGLWidget 搬到 QtOpenGLWidgets 模块（Qt5 仍在 QtWidgets）。
# 导入失败时置 None，`set_gpu_rendering(True)` 会安全地返回 False（保持 CPU 路径）。
try:  # pragma: no cover - 依赖运行环境
    from utils.qt_binding import qt_module as _qt_module  # type: ignore
    # qt_module() 取不到模块时返回 None（其 .QOpenGLWidget 会抛 AttributeError），
    # 这里显式判空，保证「缺 QtOpenGLWidgets」时优雅降级到 CPU 渲染而非导入失败。
    _ogl_mod = _qt_module("OpenGLWidgets")  # type: ignore
    QOpenGLWidget = getattr(_ogl_mod, "QOpenGLWidget", None) if _ogl_mod else None  # type: ignore
except ImportError:  # pragma: no cover - PyQt5 兜底
    try:
        from PyQt5.QtWidgets import QOpenGLWidget  # type: ignore
    except ImportError:
        QOpenGLWidget = None  # type: ignore[assignment]

from utils.qt_safe import is_deleted  # noqa: E402 - 必须在可选导入之后

# 与 lake_view._IMAGE_EXTS 保持一致（避免跨模块循环导入，此处本地副本）。
_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tiff", ".tif",
    ".webp", ".tga", ".svg", ".ico", ".xpm", ".jfif",
    ".pbm", ".pgm", ".ppm", ".wbmp",
    ".heic", ".heif",
}

# 可能是多帧动图的扩展名（QMovie 支持 gif/webp；APNG 由 Qt 的 gif 插件按 png 处理，
# 实际能否动取决于 Qt 构建，这里只在「frameCount>1」时才认定为动图）。
_ANIMATED_EXTS = {".gif", ".apng", ".webp"}

# 实况照片：iPhone 拍摄的 .heic 会在同目录留下同名 .mov
_LIVE_EXTS = {".heic", ".heif"}

# 大动图保护阈值：帧数过多 / 单帧像素过大时只显示首帧，避免解码把界面卡死
MAX_MOVIE_FRAMES = 500
MAX_MOVIE_PIXELS = 4000 * 4000

# QMovie 状态枚举：Qt6 收进 ``QMovie.MovieState``，Qt5 挂在 ``QMovie`` 顶层
_MOVIE_STATE = getattr(QMovie, "MovieState", QMovie)
_MOVIE_RUNNING = getattr(_MOVIE_STATE, "Running")
_MOVIE_PAUSED = getattr(_MOVIE_STATE, "Paused")


def has_live_video(path) -> str:
    """判断是否为「实况照片」（HEIC + 同目录同名 MOV）。

    Args:
        path: 图片路径。

    Returns:
        str: 同名 MOV 的绝对路径；不是实况照片或找不到 MOV 时返回空串。
    """
    try:
        text = str(path or "")
        if os.path.splitext(text)[1].lower() not in _LIVE_EXTS:
            return ""
        abspath = os.path.abspath(text)
        folder = os.path.dirname(abspath)
        stem = os.path.splitext(os.path.basename(abspath))[0]
        for suffix in (".mov", ".MOV", ".Mov"):
            candidate = os.path.join(folder, stem + suffix)
            if os.path.exists(candidate):
                return candidate
        # 大小写混写（如 .mOv）或扩展名不同大小写：退化为目录枚举
        try:
            for name in os.listdir(folder):
                name_stem, name_ext = os.path.splitext(name)
                if (name_stem.lower() == stem.lower()
                        and name_ext.lower() == ".mov"):
                    return os.path.join(folder, name)
        except OSError:
            pass
        return ""
    except Exception:  # noqa: BLE001 - 路径判空绝不抛
        return ""


class _ImageScrollArea(QScrollArea):
    """图片查看的滚动容器：拦截滚轮事件实现 Ctrl/⌘+滚轮缩放。

    ImageRenderer 本身是 QWidget，滚轮事件会先发往其内部的 QScrollArea 子控件，
    而非 ImageRenderer 自身，因此必须把 wheelEvent 放在本子类上，由它转发给
    ImageRenderer._on_wheel：缩放时拦截（accept），否则交回默认滚动。
    """

    def __init__(self, renderer):
        super().__init__(renderer)
        self._renderer = renderer

    def wheelEvent(self, event):  # noqa: N802 - Qt 约定的方法名
        if self._renderer._on_wheel(event):
            event.accept()
        else:
            super().wheelEvent(event)


class ImageRenderer(QWidget):
    """图片查看渲染器 - 基于 QScrollArea + QLabel。"""

    # 与主窗口保持一致的信号接口（PDFRenderer 也定义了这些）
    zoom_changed = pyqtSignal(float)       # 真实缩放百分比
    fit_mode_changed = pyqtSignal(bool)     # 进入/退出"适应窗口"
    first_page_rendered = pyqtSignal()      # 首屏渲染完成（供启动画面关闭）

    MIN_ZOOM = 0.05
    MAX_ZOOM = 16.0
    ZOOM_STEP = 1.25

    def __init__(self, parent=None):
        super().__init__(parent)
        self.doc_path = None
        self._folder_images = []        # 同文件夹图片绝对路径列表（"页面"）
        self._current_index = 0
        # 「打开图片时显示同文件夹下的所有图片」开关（设置对话框「通用」页）。
        # 关闭时只把当前图片作为唯一一页，get_page_count() 与侧栏都返回 1 项。
        self.image_show_folder = True
        self._original = QPixmap()      # 当前图片原始位图
        self._zoom = 1.0                # 绝对缩放（相对原始像素）
        self._fit_mode = True
        self.zoom_enabled = True
        self.hand_mode = True
        self._first_emitted = False
        # GPU 渲染状态：True 表示滚动区视口已替换为 QOpenGLWidget。
        self._gpu_rendering = False
        # ── 动图（GIF/APNG/WebP 多帧）──
        self._movie = None               # QMovie 实例；None 表示当前是静态图
        self._animation_enabled = True   # 由主窗口按 config「播放实况照片」注入
        self._movie_static_reason = ""   # 降级为静态首帧的原因（诊断用）
        # ── 实况照片（HEIC + 同名 MOV）──
        self._live_video = None          # QMediaPlayer
        self._live_audio = None          # QAudioOutput（volume=0）
        self._live_widget = None         # QVideoWidget
        self._live_active = False        # 视频是否正在显示
        self._live_gpu_state = False     # play_live 前临时关掉的 GPU 视口状态

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._scroll = _ImageScrollArea(self)
        self._scroll.setWidgetResizable(False)
        self._scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label = QLabel(self)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._scroll.setWidget(self._label)
        layout.addWidget(self._scroll)

    # ── 文件夹扫描 ──

    @staticmethod
    def _is_image_file(file_path):
        """仅图片扩展名允许进入文件夹扫描链路（PDF / MD / TXT / HTML 一律拒绝）。"""
        return os.path.splitext(file_path)[1].lower() in _IMAGE_EXTS

    @staticmethod
    def _scan_folder_images(file_path):
        """收集与当前图片同文件夹下所有图片（按文件名排序）。

        非图片路径绝不扫描目录：这是「打开 MD/PDF 时误列同文件夹文件」的源头守卫。
        """
        if not ImageRenderer._is_image_file(file_path):
            return [os.path.abspath(file_path)]
        folder = os.path.dirname(os.path.abspath(file_path))
        try:
            entries = os.listdir(folder)
        except OSError:
            return [os.path.abspath(file_path)]
        imgs = []
        for name in entries:
            ext = os.path.splitext(name)[1].lower()
            if ext in _IMAGE_EXTS:
                imgs.append(os.path.join(folder, name))
        imgs.sort(key=lambda p: os.path.basename(p).lower())
        if not imgs:
            imgs = [os.path.abspath(file_path)]
        return imgs

    # ── 公开接口（镜像 PDFRenderer）──

    def open_file(self, file_path):
        """打开图片；仅图片扩展名才扫描同文件夹其他图片。返回 True/False。"""
        try:
            if not os.path.exists(file_path):
                return False
            if not self._is_image_file(file_path):
                return False
            abspath = os.path.abspath(file_path)
            if self.image_show_folder:
                self._folder_images = self._scan_folder_images(file_path)
            else:
                # 只显示当前图片：页数与侧栏都收敛为 1 项
                self._folder_images = [abspath]
            target = os.path.normcase(abspath)
            self._current_index = 0
            for i, p in enumerate(self._folder_images):
                if os.path.normcase(os.path.abspath(p)) == target:
                    self._current_index = i
                    break
            self._load_current()
            self._fit_mode = True
            self._apply_zoom()
            return True
        except Exception as e:
            print("打开图片失败: %s" % e)
            return False

    def set_image_show_folder(self, enabled):
        """运行中切换「显示同文件夹所有图片」并重建页面列表。

        保持当前显示的文件不变，重新计算页码与索引，供主窗口同步 1/N 与侧栏。
        """
        self.image_show_folder = bool(enabled)
        current = self.doc_path
        if not current or not os.path.exists(current):
            return
        if self.image_show_folder and self._is_image_file(current):
            self._folder_images = self._scan_folder_images(current)
        else:
            self._folder_images = [os.path.abspath(current)]
        target = os.path.normcase(os.path.abspath(current))
        self._current_index = 0
        for i, p in enumerate(self._folder_images):
            if os.path.normcase(os.path.abspath(p)) == target:
                self._current_index = i
                break
        self._load_current()
        self._apply_zoom()

    def _decode_image(self, path):
        """解码一张图为 QImage（Qt 优先，HEIF 走 Pillow 回退）。

        Args:
            path: 图片绝对路径。

        Returns:
            QImage: 失败返回空 QImage（调用方走占位图）。
        """
        if image_decode is not None:
            try:
                return image_decode.load_qimage(path)
            except Exception as exc:  # noqa: BLE001 - 解码失败绝不影响界面
                print("[image] 解码失败 %s: %r" % (os.path.basename(path), exc))
                return QImage()
        image = QImage()
        try:
            if image.load(path):
                return image
        except Exception:  # noqa: BLE001
            pass
        return QImage()

    @staticmethod
    def _placeholder_pixmap():
        """解码彻底失败时使用的 400×300 深灰占位图（保持既有行为）。"""
        pm = QPixmap(400, 300)
        try:
            color = Qt.GlobalColor.darkGray
        except AttributeError:  # pragma: no cover - Qt5
            color = Qt.darkGray
        try:
            pm.fill(color)
        except Exception:  # noqa: BLE001
            pass
        return pm

    def _try_movie(self, path, first_frame):
        """尝试为当前图片创建 QMovie；不需要/不适合动图时返回 None。

        Args:
            path: 图片路径。
            first_frame: 已解码的首帧 QImage（用于判断尺寸）。

        Returns:
            QMovie | None: 成功时返回已 ``jumpToFrame(0)`` 的 QMovie；静态图、
            单帧图、超大/超长动图一律返回 None（并清理临时对象）。
        """
        ext = os.path.splitext(path)[1].lower()
        if ext not in _ANIMATED_EXTS:
            return None
        movie = None
        try:
            movie = QMovie(path)
            if not movie.isValid():
                raise RuntimeError("QMovie 不支持该文件")
            frame_count = int(movie.frameCount())
            # 单帧 / 未知帧数：按静态图处理（未知帧数的动图仍尝试，见下）
            if frame_count == 1:
                raise RuntimeError("只有 1 帧")
            width = int(first_frame.width()) if not first_frame.isNull() else 0
            height = int(first_frame.height()) if not first_frame.isNull() else 0
            too_many = frame_count > MAX_MOVIE_FRAMES
            too_big = width * height > MAX_MOVIE_PIXELS
            if too_many or too_big:
                self._movie_static_reason = (
                    "帧数 %s / 尺寸 %dx%d 超出上限" % (frame_count, width, height))
                print("[image] 动图过大，只显示首帧（%s）"
                      % self._movie_static_reason)
                raise RuntimeError("大动图保护")
            movie.jumpToFrame(0)
            if not self._animation_enabled:
                movie.setPaused(True)
            return movie
        except Exception as exc:  # noqa: BLE001
            if movie is not None:
                try:
                    movie.stop()
                    movie.deleteLater()
                except Exception:  # noqa: BLE001
                    pass
            if str(exc) not in ("QMovie 不支持该文件", "只有 1 帧",
                                "大动图保护"):
                print("[image] 创建动图失败（按静态图显示）: %r" % (exc,))
            return None

    def _stop_movie(self):
        """停止并销毁当前 QMovie（切图 / 关闭文件 / 清理时必调，防泄漏）。"""
        movie = self._movie
        self._movie = None
        if movie is None:
            return
        try:
            movie.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            movie.setPaused(True)
        except Exception:  # noqa: BLE001
            pass
        # QLabel.setMovie 不接管所有权：先清空 label 的引用再 deleteLater，
        # 否则 label 会继续持有已销毁的 QMovie 指针（绘制时崩溃）。
        try:
            self._label.clear()
        except Exception:  # noqa: BLE001
            pass
        try:
            movie.deleteLater()
        except Exception:  # noqa: BLE001
            pass

    def _load_current(self):
        """把当前索引指向的图片载入 ``_original``（动图则同时准备 QMovie）。"""
        path = self._folder_images[self._current_index]
        self._stop_movie()
        self.stop_live()
        self._movie_static_reason = ""
        image = self._decode_image(path)
        movie = self._try_movie(path, image)
        if movie is not None:
            self._movie = movie
            frame = movie.currentPixmap()
            if (frame is None or frame.isNull()) and not image.isNull():
                frame = QPixmap.fromImage(image)
            self._original = frame if frame is not None else QPixmap()
        elif not image.isNull():
            self._original = QPixmap.fromImage(image)
        else:
            pm = QPixmap()
            if image_decode is not None:
                try:
                    pm = image_decode.load_qpixmap(path)
                except Exception:  # noqa: BLE001
                    pm = QPixmap()
            if pm.isNull():
                pm = self._placeholder_pixmap()
            self._original = pm
        if self._original.isNull():
            self._original = self._placeholder_pixmap()
        self.doc_path = path

    def _apply_zoom(self):
        """按当前 fit_mode / _zoom 重算并在标签上显示缩放后的位图 / 动图。"""
        # ⚠️ 标签可能已被析构：窗口关闭 / 切换标签页时父控件先析构子控件，
        #    而本对象的 Python wrapper 还活着，事件队列里的 resizeEvent
        #    投递过来就会抛
        #    `RuntimeError: wrapped C/C++ object of type QLabel has been deleted`
        #    （2026-12-12 真机崩溃报告：resizeEvent → _apply_zoom）。
        label = getattr(self, "_label", None)
        if label is None or is_deleted(label):
            # 标签被连带销毁（典型原因：换 GL 视口时旧视口连同子控件一起被删）
            # → 重建标签并重新贴图，**绝不静默留下黑屏**。
            if not self._rebuild_image_label():
                return
            label = self._label
        if self._original.isNull():
            return
        iw = self._original.width()
        ih = self._original.height()
        if iw <= 0 or ih <= 0:
            return
        if self._fit_mode:
            vw = self._scroll.viewport().width()
            vh = self._scroll.viewport().height()
            if vw <= 0 or vh <= 0:
                self._zoom = 1.0
            else:
                self._zoom = min(vw / iw, vh / ih)
        scale = max(self.MIN_ZOOM, min(self.MAX_ZOOM, self._zoom))
        w = max(1, int(iw * scale))
        h = max(1, int(ih * scale))
        if self._movie is not None:
            # 动图：把目标尺寸交给 QMovie，由它逐帧缩放后交给 label 绘制
            try:
                self._movie.setScaledSize(QSize(w, h))
                label.setMovie(self._movie)
                label.resize(w, h)
                # QLabel.setMovie() 不负责启动播放，必须显式 start()，
                # 否则动图会静止在第一帧（看起来像静态图）。
                self._ensure_movie_started()
                if self._live_active:
                    self._sync_live_geometry()
                return
            except Exception as exc:  # noqa: BLE001 - 失败退回静态首帧
                print("[image] 动图缩放失败，退回静态首帧: %r" % (exc,))
                self._stop_movie()
        pm = self._original.scaled(
            w, h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        if is_deleted(label):
            return
        label.setPixmap(pm)
        label.resize(w, h)
        if self._live_active:
            self._sync_live_geometry()

    def resizeEvent(self, event):
        """窗口/控件尺寸变化：适应窗口模式下自动重算。"""
        super().resizeEvent(event)
        # 标签可能已随父控件析构（见 _apply_zoom 注释）→ 重建并重新贴图，
        # 而不是静默跳过（跳过 = 视图区永远停在黑块）。
        if is_deleted(getattr(self, "_label", None)):
            if is_deleted(self):
                return
            self._apply_zoom()
            return
        if self._fit_mode:
            self._apply_zoom()

    # ── 滚轮缩放（与 PDF 查看器一致的交互：Ctrl/⌘+滚轮以光标为中心缩放，
    #    普通滚轮交由 QScrollArea 默认滚动/平移）──
    # 注意：滚轮事件实际发往子 QScrollArea（见 _ImageScrollArea），由其转发至此。
    def _on_wheel(self, event):
        """处理滚轮：返回 True 表示已缩放并拦截（不再滚动），False 交给默认滚动。

        * 普通滚轮：返回 False → QScrollArea 默认滚动/平移（阅读手感）。
        * Ctrl/⌘+滚轮：以光标为中心缩放，返回 True 拦截滚动。
        * 缩放开关关闭：返回 False → 退化为默认滚动。
        """
        try:
            if not self.zoom_enabled:
                return False
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta = event.angleDelta().y()
                if delta == 0:
                    delta = event.angleDelta().x()
                if delta == 0:
                    return False
                factor = self.ZOOM_STEP if delta > 0 else (1.0 / self.ZOOM_STEP)
                self._zoom_around_cursor(factor, event.position())
                return True
            return False
        except Exception:
            # 任何异常都退回默认行为，绝不让滚轮把界面卡死
            return False

    def _zoom_around_cursor(self, factor, pos):
        """以光标位置为锚点缩放：缩放后让光标下的同一内容点仍停留在光标处。

        内容原点与滚动条 0 对齐（图片大于视口时成立）；从“适应窗口”首次缩放时
        因居中留白会有轻微偏差，后续缩放即精准，体验可接受。
        """
        if self._original.isNull():
            return
        vp = self._scroll.viewport()
        hbar = self._scroll.horizontalScrollBar()
        vbar = self._scroll.verticalScrollBar()
        if vp is None or hbar is None or vbar is None:
            self._set_zoom(self._zoom * factor)
            return
        cx = int(pos.x()) if pos is not None else vp.width() // 2
        cy = int(pos.y()) if pos is not None else vp.height() // 2
        # 缩放前：光标对应的内容坐标
        content_x = hbar.value() + cx
        content_y = vbar.value() + cy
        self._set_zoom(self._zoom * factor)
        # 缩放后：把同一内容坐标重新对齐到光标
        hbar.setValue(int(content_x * factor - cx))
        vbar.setValue(int(content_y * factor - cy))

    def start_rendering(self):
        """首屏渲染完成信号（主窗口连接信号后通过 QTimer 调用本方法）。"""
        if not self._first_emitted:
            self._first_emitted = True
            self.first_page_rendered.emit()

    def get_page_count(self):
        return len(self._folder_images)

    def get_current_page(self):
        return self._current_index

    def get_folder_images(self):
        """返回同文件夹图片路径列表（供左侧栏构建）。"""
        return list(self._folder_images)

    def get_current_file(self):
        """当前显示图片的绝对路径（供主窗口同步 current_file / 标题）。"""
        return self.doc_path

    def go_to_page(self, page_index):
        """切换到同文件夹第 page_index 张图片。"""
        if 0 <= page_index < len(self._folder_images):
            self._current_index = page_index
            self._load_current()
            self._apply_zoom()
            return True
        return False

    def fit_to_window(self):
        """适应窗口：按视口尺寸缩放图片（保持比例）。"""
        self._fit_mode = True
        self._apply_zoom()
        self.fit_mode_changed.emit(True)
        self.zoom_changed.emit(self.zoom_percent())

    def set_hand_mode(self, enabled):
        self.hand_mode = bool(enabled)

    def set_zoom_enabled(self, enabled):
        self.zoom_enabled = bool(enabled)

    # ── 动图 / 实况照片（菜单「查看 → 播放实况照片」接线）──────────────

    def set_animation_playing(self, playing):
        """播放/暂停动图（静态图时为无操作）。

        Args:
            playing: True 开始/继续播放；False 暂停在当前帧（视觉上等同静态图，
                切回 True 会从当前帧继续，不会重置到首帧）。
        """
        self._animation_enabled = bool(playing)
        if self._movie is None:
            return
        self._ensure_movie_started()

    def _ensure_movie_started(self):
        """按 ``_animation_enabled`` 把动图置为播放 / 暂停（幂等，绝不抛）。"""
        movie = self._movie
        if movie is None:
            return
        try:
            if self._animation_enabled:
                if movie.state() != _MOVIE_RUNNING:
                    movie.start()
            else:
                if movie.state() != _MOVIE_PAUSED:
                    movie.setPaused(True)
        except Exception as exc:  # noqa: BLE001
            print("[image] 切换动图播放状态失败: %r" % (exc,))

    def is_animated(self) -> bool:
        """当前显示的是否为动图（有 QMovie 且多帧）。"""
        return self._movie is not None

    def animation_playing(self) -> bool:
        """动图当前是否在播放（非动图返回 False）。"""
        if self._movie is None:
            return False
        try:
            return self._movie.state() == _MOVIE_RUNNING
        except Exception:  # noqa: BLE001
            return False

    def live_video_path(self) -> str:
        """当前图片若是实况照片，返回同名 MOV 路径；否则空串。"""
        return has_live_video(self.doc_path)

    def is_live_playing(self) -> bool:
        """实况照片的视频是否正在播放。"""
        return bool(self._live_active)

    def _attach_live_widget(self):
        """把视频控件挂到当前滚动视口上（GPU 视口会被整体替换，需重挂）。

        ``QScrollArea.setViewport()`` 会销毁旧 viewport，随之销毁挂在它下面的
        视频控件；因此每次播放前都确认父子关系，父控件不是当前 viewport
        时重新 ``setParent``。
        """
        if self._live_widget is None:
            return
        parent = self._label.parentWidget() or self
        if self._live_widget.parent() is parent:
            return
        self._live_widget.setParent(parent)
        self._live_widget.hide()

    def _ensure_live_player(self) -> bool:
        """惰性创建 QMediaPlayer + QAudioOutput + QVideoWidget。

        Returns:
            bool: True 表示播放器已就绪；QtMultimedia 不可用/实例化失败返回 False
            （调用方保持静态图，不崩）。
        """
        if self._live_video is not None and self._live_widget is not None:
            try:
                self._attach_live_widget()
                return True
            except RuntimeError:
                # 视频控件随旧 viewport 一起被销毁（C++ 对象已释放）：全部重建
                self._live_video = None
                self._live_audio = None
                self._live_widget = None
        try:
            from utils.qt_binding import qt_module as _qt_module
            _mm = _qt_module("Multimedia")
            _mmw = _qt_module("MultimediaWidgets")
            QMediaPlayer = _mm.QMediaPlayer
            QAudioOutput = _mm.QAudioOutput
            QVideoWidget = _mmw.QVideoWidget
        except Exception:  # noqa: BLE001 - PyQt5 / 缺插件 / 冻结缺 DLL
            try:
                from PyQt5.QtMultimedia import QMediaPlayer, QAudioOutput  # type: ignore
                from PyQt5.QtMultimediaWidgets import QVideoWidget  # type: ignore
            except Exception as exc:  # noqa: BLE001
                print("[media] QtMultimedia 不可用，实况照片只显示静态帧: %r"
                      % (exc,))
                return False
        try:
            # 视频控件挂在 label 的父级（= QScrollArea 的 viewport）里，
            # 与 label 同级，几何跟随 label 的显示区域。
            parent = self._label.parentWidget() or self
            video_widget = QVideoWidget(parent)
            video_widget.hide()
            player = QMediaPlayer(self)
            audio = QAudioOutput(self)
            # 实况照片默认静音：iPhone 实况带环境音，自动播放会突然出声
            try:
                audio.setVolume(0.0)
            except Exception:  # noqa: BLE001
                pass
            player.setAudioOutput(audio)
            player.setVideoOutput(video_widget)
            player.mediaStatusChanged.connect(self._on_live_status_changed)
            self._live_video = player
            self._live_audio = audio
            self._live_widget = video_widget
            return True
        except Exception as exc:  # noqa: BLE001
            print("[media] 创建实况播放器失败: %r" % (exc,))
            self._live_video = None
            self._live_audio = None
            self._live_widget = None
            return False

    def _sync_live_geometry(self):
        """让视频控件覆盖当前图片显示区域（label 的几何）。"""
        if self._live_widget is None:
            return
        try:
            self._live_widget.setGeometry(self._label.geometry())
        except Exception:  # noqa: BLE001
            pass

    def play_live(self) -> bool:
        """播放实况照片的视频（静音）。

        GPU 视口开启时会先临时换回普通 QWidget（QVideoWidget 与 GL 视口叠加
        会黑屏/闪烁），停止时再恢复。

        Returns:
            bool: True 表示已开始播放；非实况照片 / 播放器不可用 / 失败返回 False。
        """
        movie_path = has_live_video(self.doc_path)
        if not movie_path:
            return False
        if not self._ensure_live_player():
            return False
        self._stop_movie()
        saved_gpu = bool(self._gpu_rendering)
        if saved_gpu:
            if not self.set_gpu_rendering(False):
                print("[media] 无法临时关闭 GPU 视口，实况照片只显示静态帧")
                return False
        try:
            self._sync_live_geometry()
            self._live_widget.show()
            self._live_widget.raise_()
            self._live_video.setSource(QUrl.fromLocalFile(movie_path))
            try:
                self._live_audio.setVolume(0.0)
            except Exception:  # noqa: BLE001
                pass
            self._live_video.play()
            self._live_active = True
            self._live_gpu_state = saved_gpu
            return True
        except Exception as exc:  # noqa: BLE001
            print("[media] 播放实况照片失败: %r" % (exc,))
            self.stop_live()
            return False

    def stop_live(self):
        """停止实况视频并回到静态图（幂等）。"""
        was_active = bool(self._live_active)
        self._live_active = False
        player = self._live_video
        if player is not None:
            try:
                player.stop()
            except Exception:  # noqa: BLE001
                pass
        if self._live_widget is not None:
            try:
                self._live_widget.hide()
            except Exception:  # noqa: BLE001
                pass
            try:
                # 脱离 viewport：下面恢复 GPU 视口会替换（并销毁）当前 viewport，
                # 视频控件若还挂在它下面就随之一块被销毁，下次播放会拿到野指针。
                self._live_widget.setParent(None)
            except Exception:  # noqa: BLE001
                pass
        # 恢复 play_live 前临时关掉的 GPU 视口
        if self._live_gpu_state:
            self._live_gpu_state = False
            try:
                self.set_gpu_rendering(True)
            except Exception:  # noqa: BLE001
                pass
        if was_active:
            # 回到静态帧（动图则按当前开关恢复播放/暂停）
            try:
                self._apply_zoom()
            except Exception:  # noqa: BLE001
                pass

    def _on_live_status_changed(self, status):
        """播放结束（EndOfMedia）时自动回到静态帧。"""
        try:
            holder = getattr(self._live_video, "MediaStatus", None)
            end_value = getattr(holder, "EndOfMedia", 7) \
                if holder is not None else 7
            if int(status) == int(end_value):
                self.stop_live()
        except Exception:  # noqa: BLE001
            pass

    # ── GPU 渲染（云母 / GPU 加速开关）─────────────────────────────────

    def _rebuild_image_label(self):
        """滚动控件被连带销毁后重建（QLabel + 重新挂回滚动区）。

        背景：``QScrollArea.setViewport()`` 会删除旧视口，而滚动控件是旧视口的
        子控件 → 旧视口被删时 QLabel 一起没了。此后所有绘制都无处落地，
        视图区变成一整块黑。这里重建标签并让 :meth:`_apply_zoom` 重新贴图。

        Returns:
            bool: 是否重建成功。
        """
        scroll = getattr(self, "_scroll", None)
        if scroll is None or is_deleted(scroll) or is_deleted(self):
            return False
        try:
            label = QLabel(scroll)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._label = label
            scroll.setWidget(label)
            # setWidget 会把 sizePolicy 复位成 Preferred，这里恢复成 Ignored
            # （与构造时一致：图片按需自行 resize，不由 sizeHint 决定）
            label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                QSizePolicy.Policy.Ignored)
            return True
        except Exception as exc:  # noqa: BLE001 - 重建失败也不能抛
            print("[image] 重建图片标签失败: %r" % (exc,))
            return False

    def _swap_viewport(self, new_viewport):
        """替换滚动区视口，并**保住滚动控件（QLabel）**。

        为什么必须这么做
        ----------------
        ``QScrollArea.setViewport()`` 会 **删除旧视口**；而
        ``QScrollArea.setWidget()`` 会把滚动控件 reparent 到视口之下 ——
        于是「换视口」会连带把 QLabel 一起销毁，滚动区随即没有滚动控件，
        视图区变成一整块黑（打包版 GPU 路径必现；回退到 CPU 视口同样会删）。

        实测（真机探针 ``_qa_probe_scrollarea_viewport.py``）：
            before: label deleted? = False
            after : label deleted? = True
            after : scroll.widget() = None

        这里先把 QLabel 从旧视口摘下来，再换视口，最后挂回新视口。

        Args:
            new_viewport: 新的视口控件（普通 QWidget 或 QOpenGLWidget）。

        Returns:
            bool: 视口是否替换成功且滚动控件仍然存活。
        """
        scroll = getattr(self, "_scroll", None)
        label = getattr(self, "_label", None)
        if scroll is None or label is None:
            return False
        if is_deleted(scroll) or is_deleted(label):
            return False
        try:
            policy = label.sizePolicy()
            was_visible = label.isVisible()
            # ① 先脱离旧视口：否则旧视口被 setViewport 删除时会把 QLabel 一起带走
            label.hide()
            label.setParent(None)
        except RuntimeError:
            return False
        try:
            scroll.setViewport(new_viewport)
        except Exception as exc:  # noqa: BLE001
            print("[image] 替换滚动视口失败: %r" % (exc,))
            try:
                label.setParent(scroll.viewport())
                label.setSizePolicy(policy)
                if was_visible:
                    label.show()
            except RuntimeError:
                pass
            return False
        try:
            viewport = scroll.viewport()
            # ② 挂回新视口（与 QScrollArea.setWidget 的父子关系保持一致）
            label.setParent(viewport)
            label.setSizePolicy(policy)
            try:
                label.setFocusProxy(viewport)
            except Exception:  # noqa: BLE001 - 旧焦点代理可能已失效，忽略
                pass
            if was_visible:
                label.show()
        except RuntimeError as exc:  # noqa: BLE001
            print("[image] 滚动控件重新挂载失败: %r" % (exc,))
            return False
        return not is_deleted(label)

    def _restore_cpu_viewport(self):
        """强制回到普通 QWidget 视口（GPU 不可用时的兜底路径）。

        Returns:
            bool: 是否已处于普通 QWidget 视口且滚动控件存活。
        """
        scroll = getattr(self, "_scroll", None)
        if scroll is None or is_deleted(scroll):
            return False
        try:
            viewport = scroll.viewport()
            is_gl = (QOpenGLWidget is not None
                     and isinstance(viewport, QOpenGLWidget))
        except RuntimeError:
            is_gl = True
        if not is_gl:
            # 普通视口，但滚动控件可能已经被删（历史遗留）→ 重建
            label = getattr(self, "_label", None)
            if label is None or is_deleted(label):
                if not self._rebuild_image_label():
                    return False
                try:
                    self._apply_zoom()
                except Exception:  # noqa: BLE001
                    pass
            return True
        if not self._swap_viewport(QWidget()):
            return False
        try:
            self._apply_zoom()
        except Exception:  # noqa: BLE001
            pass
        return True

    @staticmethod
    def _gl_context_available():
        """当前环境能否真正创建 OpenGL 上下文。

        打包版在部分机器（无显卡驱动 / 远程桌面 / 虚拟机）上创建不了 GL 上下文，
        此时 ``QOpenGLWidget`` 视口会**画不出任何东西**（整块黑）。这里在装
        GL 视口**之前**先探一次，探不到就直接留在 CPU 渲染路径。

        Returns:
            bool: True 表示可以创建上下文（或探测能力不可用，保持旧行为）。
        """
        context_cls = None
        for module_name in ("PyQt6.QtGui", "PyQt5.QtGui"):
            try:
                module = __import__(module_name, fromlist=["QOpenGLContext"])
                context_cls = getattr(module, "QOpenGLContext", None)
            except Exception:  # noqa: BLE001
                context_cls = None
            if context_cls is not None:
                break
        if context_cls is None:
            return True     # 探测不了就不拦（保持既有行为）
        try:
            ctx = context_cls()
            if not ctx.create():
                return False
            ok = bool(ctx.isValid())
            try:
                ctx.doneCurrent()
            except Exception:  # noqa: BLE001
                pass
            return ok
        except Exception:  # noqa: BLE001 - 探测异常不拦（保持既有行为）
            return True

    @staticmethod
    def _is_mostly_black(qimage, step=0.3):
        """采样判断一张 QImage 是否「基本全黑」（用于区分"没画出来"与"图上就是黑"）。"""
        try:
            w, h = qimage.width(), qimage.height()
            if w < 8 or h < 8:
                return False
            pts = (0.3, 0.5, 0.7)
            blackish = total = 0
            for fy in pts:
                for fx in pts:
                    c = qimage.pixelColor(int(w * fx), int(h * fy))
                    total += 1
                    if c.red() < 12 and c.green() < 12 and c.blue() < 12:
                        blackish += 1
            return total > 0 and blackish == total
        except Exception:  # noqa: BLE001
            return False

    def _gl_renders_content(self, gl):
        """抓一次 GL 视口像素，判断它是否**真的画出了内容**。

        ⚠️ 为什么不能只看 ``gl.isValid()``：上下文有效只代表 GL 初始化成功，
        **不代表合成到了屏幕上**。2026-12-12 真机实测：PySide6 打包版里
        ``isValid()`` 返回 True，但视口是一整块纯黑（图像完全没出来）；
        关掉 GPU 加速改用 CPU 视口后立即正常显示。

        Returns:
            bool: True 表示（可能）画出了内容，或无法判断（不误判）；
                  False 表示确定是空黑屏，应当回退。
        """
        label = getattr(self, "_label", None)
        if label is None or is_deleted(label):
            return True
        try:
            pm_src = label.pixmap()
            if pm_src is None or pm_src.isNull():
                return True                      # 没有图可对照，不判断
            src = pm_src.toImage()
            if self._is_mostly_black(src):
                return True                      # 原图本身就是黑的，不能据此判失败
            shot = gl.grab()
            if shot is None or shot.isNull():
                return False
            return not self._is_mostly_black(shot.toImage())
        except Exception:  # noqa: BLE001 - 判断失败按"正常"处理，避免误回退
            return True

    def _schedule_gl_health_check(self, gl):
        """GL 视口装上后核对它**是否真的渲染出了内容**；否则自动回退 CPU。

        两级检查：
          1. ``gl.isValid()`` —— 上下文是否创建成功；
          2. **像素自检** —— 抓一次视口，若「图片本身不是黑的、而视口是纯黑」
             则判定合成失败。

        ⚠️ 第 2 级必不可少：PySide6 打包版实测 ``isValid()==True`` 但整块纯黑，
        只靠第 1 级会把黑屏误判为健康（用户看到的就是"图片没有渲染"）。

        Args:
            gl: 已安装的 QOpenGLWidget 视口。
        """
        def _check():
            try:
                if not getattr(self, "_gpu_rendering", False):
                    return
                if is_deleted(self) or is_deleted(gl):
                    return
                if not gl.isVisible():
                    return          # 还没显示，等下一次检查
                if not gl.isValid():
                    print("[image] OpenGL 上下文不可用，自动回退到 CPU 渲染")
                    self.set_gpu_rendering(False)
                    return
                if not self._gl_renders_content(gl):
                    print("[image] OpenGL 视口未渲染出内容（纯黑），自动回退到 CPU 渲染")
                    self.set_gpu_rendering(False)
            except Exception:  # noqa: BLE001 - 健康检查绝不抛
                pass

        # 多档延时：首帧合成可能还没完成，给足机会再判定
        for delay in (400, 1000, 2000, 3500):
            try:
                QTimer.singleShot(delay, _check)
            except Exception:  # noqa: BLE001
                pass

    @property
    def gpu_rendering(self) -> bool:
        """当前是否已把滚动区视口替换为 OpenGL 视口。"""
        return bool(self._gpu_rendering)

    def set_gpu_rendering(self, enabled):
        """启用 / 关闭 GPU 渲染（滚动区视口换成 QOpenGLWidget）。

        说明（诚实边界）：图片解码仍在侧栏线程池里由 CPU 完成（JPEG/PNG 解码无法
        GPU 化）；这里换视口改变的是**缩放采样与重绘合成**的路径——QPainter 在
        OpenGL 表面上画 QPixmap 时由 Qt 上传为纹理、由 GPU 完成缩放与合成。

        失败语义（本次修复重点）：换视口会连带销毁滚动控件，进而让整个视图区
        变成黑块。因此这里**换完必须自检**：滚动控件存活且图片仍在位图上，
        否则立即自动回退到普通 QWidget 视口并重新贴图——**绝不静默黑屏**。

        Args:
            enabled: True 换 GL 视口；False 恢复普通 QWidget 视口。

        Returns:
            True 表示当前状态与请求一致（已启用 / 已恢复）；False 表示无法启用
            （QtOpenGLWidgets 不可用或替换视口抛异常），此时保持 CPU 路径不变。
        """
        enabled = bool(enabled)
        if enabled == self._gpu_rendering:
            return True
        scroll = getattr(self, "_scroll", None)
        if scroll is None:
            return False
        if enabled:
            if QOpenGLWidget is None:
                return False
            # ⚠️ PySide6 下**暂不启用** OpenGL 视口：真机实测显示合成不可靠 ——
            #    isValid() 返回 True、gl.grab() 也能抓到正确内容（走 FBO 重绘），
            #    但**屏幕上是纯黑**，即合成阶段失败；而 CPU 视口完全正常。
            #    grab() 抓不到合成失败，所以像素自检也救不了这类黑屏。
            #    图片查看用 CPU 缩放完全够用（Qt 的 SmoothTransformation 已足够快），
            #    可靠性优先，待 GL 合成问题单独排查后再放开。
            try:
                from utils.qt_binding import IS_PYSIDE6
                if IS_PYSIDE6:
                    print("[image] PySide6 下不启用 OpenGL 视口（合成不可靠），"
                          "使用 CPU 渲染")
                    # ⚠️ 这里**不要**调 _restore_cpu_viewport()：当前根本没装 GL
                    #    视口，再去"恢复"会白白调一次 setViewport，把正常工作的
                    #    视口换掉、连带销毁 QLabel（正是那个经典陷阱的再现），
                    #    真机表现为「程序直接退出」。直接返回即可。
                    return False
            except Exception:  # noqa: BLE001 - 判定失败则按原逻辑继续
                pass
            # 装 GL 视口前先探一次上下文：探不到就别装（否则整块黑）
            if not self._gl_context_available():
                print("[image] 无法创建 OpenGL 上下文，保持 CPU 渲染")
                self._restore_cpu_viewport()
                return False
            try:
                gl = QOpenGLWidget()
            except Exception:
                return False
            if not self._swap_viewport(gl):
                try:
                    gl.deleteLater()
                except Exception:  # noqa: BLE001
                    pass
                # 视口换不掉：回到普通视口，保证界面可用（不留黑屏）
                self._restore_cpu_viewport()
                return False
            self._gpu_rendering = True
            self._schedule_gl_health_check(gl)
        else:
            if not self._swap_viewport(QWidget()):
                self._restore_cpu_viewport()
                return False
            self._gpu_rendering = False
        # 视口尺寸/设备像素比可能变化：按当前缩放模式重算一次，避免图片错位
        try:
            self._apply_zoom()
        except Exception:  # noqa: BLE001
            pass
        # 自检：滚动控件必须还活着，否则回退（绝不留黑屏）
        label = getattr(self, "_label", None)
        if label is None or is_deleted(label):
            print("[image] 视口切换后滚动控件丢失，自动回退到 CPU 渲染")
            self._gpu_rendering = False
            self._restore_cpu_viewport()
            return False
        return True

    def zoom_in(self):
        if not self.zoom_enabled:
            return
        self._set_zoom(self._zoom * self.ZOOM_STEP)

    def zoom_out(self):
        if not self.zoom_enabled:
            return
        self._set_zoom(self._zoom / self.ZOOM_STEP)

    def _set_zoom(self, z):
        new = max(self.MIN_ZOOM, min(self.MAX_ZOOM, float(z)))
        if abs(new - self._zoom) < 1e-4:
            return
        self._fit_mode = False
        self._zoom = new
        self._apply_zoom()
        self.fit_mode_changed.emit(False)
        self.zoom_changed.emit(self.zoom_percent())

    def set_zoom_percent(self, percent):
        self._set_zoom(float(percent) / 100.0)

    def unfreeze_zoom(self):
        self._fit_mode = False
        self.fit_mode_changed.emit(False)
        self.zoom_changed.emit(self.zoom_percent())

    def zoom_percent(self):
        return float(self._zoom * 100.0)

    def get_zoom(self):
        return float(self._zoom * 100.0)

    def clear(self):
        """关闭文件：停掉动图与实况视频并清空状态（可重复调用）。"""
        self._stop_movie()
        self.stop_live()
        self._original = QPixmap()
        label = getattr(self, "_label", None)
        if label is not None and not is_deleted(label):
            try:
                label.clear()
            except RuntimeError:
                pass
        self._folder_images = []
        self._current_index = 0
        self.doc_path = None

    def render_page_pixmap(self, page_index, scale=2.0):
        # 图片查看当前即以位图显示，无需额外导出
        return None
