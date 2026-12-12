# -*- coding: utf-8 -*-
"""QA — 第二批媒体能力 offscreen 验证（动图 / HEIC / 实况照片 / 菜单开关）。

**无显示器、无真实用户配置写入**：
  * 强制 ``QT_QPA_PLATFORM=offscreen``；
  * 主窗口构造用 ``FakeConfig`` 注入（``utils.config.AppConfig`` 被临时替换），
    切换开关只写 FakeConfig，**绝不碰 ~/.lake_view/config.json**；
  * 所有测试临时文件写到 tempfile 目录，结束时 ``mv`` 进 ``build_trash/``
    （禁止 ``rmtree``）。

覆盖：
  M1  3 帧 GIF：``is_animated()`` True、``frameCount() >= 3``、
      ``set_animation_playing(False)`` 后 ``state() == Paused``、再开恢复播放
  M2  静态 PNG：``is_animated()`` False、``_movie is None``（不误判为动图）
  M3  HEIC：``pillow_heif`` 写出的 .heic 经 ``image_decode.load_qimage`` 解出
      正确尺寸（Qt 原生不认，证明 Pillow 回退链路可用）+ ``is_heif`` 判定
  M4  实况照片探测：``x.heic`` + 同名 ``x.mov`` → 返回 mov 路径；无 mov → 空串；
      非 HEIC 扩展名即使有 mov 也不算实况
  M5  菜单「查看 → 播放实况照片」：文案精确、可勾选、默认勾选、位于
      「通过按键切换页（项）」之后、「跳转到页...」之前、切换立即写回配置
  M6  扩展名一致性：``.gif/.heic/.heif`` 同时出现在 ``lake_view._IMAGE_EXTS``、
      ``image_renderer._IMAGE_EXTS`` 与文件关联的 ``IMAGE_EXTENSIONS``；
      ``.md`` 绝不进图片类
  M7  大动图保护：帧数上限 / 单帧像素上限命中时降级为首帧，
      ``_movie is None`` 且 ``_movie_static_reason`` 有说明
  M8  缺 QtMultimedia：``_ensure_live_player()`` 返回 False、
      ``play_live()`` 返回 False 且**不抛异常**；非实况图 ``play_live()`` 直接 False

运行：
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_media_playback_tests.py
"""

import os
import shutil
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import QApplication, QSize  # noqa: E402
import gui.image_renderer as ir  # noqa: E402
import gui.lake_view as lv  # noqa: E402
from utils import image_decode  # noqa: E402

_RESULTS = []
APP = None

_GIF_FRAMES = 3
_PNG_SIZE = (37, 23)
_HEIC_SIZE = (64, 48)


# ────────────────────────── 测试替身 ──────────────────────────


class FakeConfig:
    """AppConfig 最小替身：全部内存，绝不落盘。"""

    def __init__(self, play_live_photos=True):
        self._values = {
            "auto_fit_on_resize": True,
            "save_recent_files": True,
            "image_show_folder": True,
            "keyboard_page_nav": True,
            "play_live_photos": bool(play_live_photos),
            "file_associations": {},
        }
        self.saved_play_live = []

    # 被主窗口调用到的接口
    def is_auto_fit_on_resize(self):
        return bool(self._values["auto_fit_on_resize"])

    def is_save_recent_files(self):
        return True

    def is_image_show_folder(self):
        return bool(self._values["image_show_folder"])

    def is_keyboard_page_nav(self):
        return bool(self._values["keyboard_page_nav"])

    def set_keyboard_page_nav(self, enabled):
        self._values["keyboard_page_nav"] = bool(enabled)

    def is_play_live_photos(self):
        return bool(self._values["play_live_photos"])

    def set_play_live_photos(self, enabled):
        self._values["play_live_photos"] = bool(enabled)
        self.saved_play_live.append(bool(enabled))

    def get_recent_files(self):
        return []

    def add_recent_file(self, path):
        pass


# ────────────────────────── 断言工具 ──────────────────────────


def ok(cond, msg):
    assert cond, msg


def eq(actual, expected, msg):
    assert actual == expected, "%s (期望 %r, 实际 %r)" % (msg, expected, actual)


def run(name, fn):
    try:
        fn()
        _RESULTS.append((name, True, ""))
        print("[PASS] %s" % name)
    except AssertionError as exc:
        _RESULTS.append((name, False, str(exc)))
        print("[FAIL] %s : %s" % (name, exc))
    except Exception as exc:  # noqa: BLE001
        _RESULTS.append((name, False, repr(exc)))
        print("[FAIL] %s : %r" % (name, exc))


def pump(ms=150):
    """跑事件循环，让 QMovie 定时器 / QTimer.singleShot 真实触发。"""
    import time
    APP.processEvents()
    deadline = time.time() + ms / 1000.0
    while time.time() < deadline:
        APP.processEvents()
        time.sleep(0.005)
    APP.processEvents()


def make_viewer(config=None):
    """构造主窗口：注入 FakeConfig（``utils.config.AppConfig`` 临时替换）。"""
    import utils.config as ucfg

    fake = config or FakeConfig()
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: fake
    try:
        viewer = lv.LakeViewViewer(defer_show=True)
    finally:
        ucfg.AppConfig = saved
    viewer.config = fake
    return viewer


def view_menu_of(viewer):
    for action in viewer.menuBar().actions():
        if action.text() == "查看":
            return action.menu()
    return None


# ────────────────────────── 素材生成 ──────────────────────────


def _make_animated_gif(path, frames=_GIF_FRAMES, size=(24, 18)):
    """用 Pillow 写一个多帧 GIF（纯色轮换），返回帧数。"""
    from PIL import Image
    images = []
    for i in range(frames):
        color = (30 * i % 256, 90, 200 - (20 * i) % 160)
        images.append(Image.new("RGB", size, color))
    images[0].save(path, format="GIF", save_all=True,
                   append_images=images[1:], duration=120, loop=0)
    return frames


def _make_png(path, size=_PNG_SIZE):
    """用 Pillow 写一张静态 PNG。"""
    from PIL import Image
    Image.new("RGB", size, (12, 34, 56)).save(path, format="PNG")
    return size


def _make_heic(path, size=_HEIC_SIZE):
    """用 pillow_heif 写一张 HEIC；不可用时返回 None。"""
    try:
        import pillow_heif
        from PIL import Image
        pillow_heif.register_heif_opener()
        Image.new("RGB", size, (200, 40, 90)).save(path, format="HEIF")
        return size
    except Exception as exc:  # noqa: BLE001 - 环境缺库则跳过该用例
        print("     [skip] 无法生成 HEIC 样本: %r" % (exc,))
        return None


def _touch(path, data=b"not-a-real-mov"):
    """写一个占位文件（用于「同名 .mov 是否存在」判定，不实际解码）。"""
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def _trash_dir(path):
    """清理测试临时目录：mv 进 build_trash（禁止 rmtree）。

    QMovie 可能仍持有 GIF 文件句柄，Windows 下移动目录会 PermissionError，
    因此先让 DeferredDelete 事件落地，失败时重试一次。
    """
    trash = os.path.join(ROOT, "build_trash")
    try:
        os.makedirs(trash, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        print("     [warn] 无法创建 build_trash: %r" % (exc,))
        return
    target = os.path.join(trash, "qa_media_%s" % os.path.basename(path))
    if os.path.exists(target):
        target = target + "_b"
    for attempt in (1, 2):
        try:
            from gui._qt_compat import QEvent
            APP.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
            APP.processEvents()
            shutil.move(path, target)
            return
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                print("     [warn] 临时目录清理失败（保留原处）: %r" % (exc,))
            else:
                pump(120)


# ────────────────────────── M1 动图 ──────────────────────────


def test_m1_gif_animation_play_pause():
    """M1：3 帧 GIF 被识别为动图；暂停→Paused；恢复→Running。"""
    tmp = tempfile.mkdtemp(prefix="lakeview_media_")
    try:
        path = os.path.join(tmp, "qa_anim.gif")
        _make_animated_gif(path, _GIF_FRAMES)
        renderer = ir.ImageRenderer()
        renderer.set_animation_playing(True)
        ok(renderer.open_file(path), "应能打开 GIF：%s" % path)
        pump(200)
        eq(renderer.is_animated(), True, "3 帧 GIF 应被识别为动图")
        ok(renderer._movie is not None, "应有 QMovie 实例")
        frames = int(renderer._movie.frameCount())
        ok(frames >= _GIF_FRAMES,
           "QMovie.frameCount() 应 >= %d，实际 %d" % (_GIF_FRAMES, frames))
        eq(renderer.animation_playing(), True, "开关开启时应正在播放")
        # 暂停
        renderer.set_animation_playing(False)
        pump(60)
        state = renderer._movie.state()
        eq(state, ir._MOVIE_PAUSED, "关闭开关后应为 Paused 状态 (实际 %r)" % (state,))
        eq(renderer.animation_playing(), False, "暂停后 animation_playing() 应为 False")
        # 恢复
        renderer.set_animation_playing(True)
        pump(60)
        eq(renderer._movie.state(), ir._MOVIE_RUNNING,
           "重新开启后应恢复 Running")
        eq(renderer.animation_playing(), True, "恢复后 animation_playing() 应为 True")
        # 缩放不打断播放（setScaledSize + setMovie 后仍 Running）
        renderer.fit_to_window()
        pump(60)
        eq(renderer.animation_playing(), True, "缩放后动图应继续播放")
        renderer.clear()
        pump(30)
        eq(renderer._movie, None, "clear() 后应释放 QMovie")
    finally:
        _trash_dir(tmp)


# ────────────────────────── M2 静态图 ──────────────────────────


def test_m2_static_png_not_animated():
    """M2：静态 PNG 不是动图，且不创建 QMovie。"""
    tmp = tempfile.mkdtemp(prefix="lakeview_media_")
    try:
        path = os.path.join(tmp, "qa_static.png")
        _make_png(path, _PNG_SIZE)
        renderer = ir.ImageRenderer()
        ok(renderer.open_file(path), "应能打开 PNG：%s" % path)
        pump(80)
        eq(renderer.is_animated(), False, "PNG 不应被识别为动图")
        eq(renderer._movie, None, "静态图不应创建 QMovie")
        eq(renderer._movie_static_reason, "", "静态图不应有降级原因")
        eq(renderer.get_page_count(), 1, "临时目录只有 1 张图片")
        renderer.clear()
    finally:
        _trash_dir(tmp)


# ────────────────────────── M3 HEIC ──────────────────────────


def test_m3_heic_decodes_via_pillow():
    """M3：HEIC 经 Pillow(+pillow_heif) 解码成功，尺寸正确。"""
    if not image_decode.pillow_heif_available():
        print("     [skip] pillow_heif 不可用，跳过 HEIC 解码用例")
        return
    tmp = tempfile.mkdtemp(prefix="lakeview_media_")
    try:
        path = os.path.join(tmp, "qa_photo.heic")
        size = _make_heic(path, _HEIC_SIZE)
        if size is None:
            return
        ok(image_decode.is_heif(path), ".heic 应被判为 HEIF 系格式")
        eq(image_decode.is_heif(os.path.join(tmp, "a.png")), False,
           ".png 不应被判为 HEIF")
        image = image_decode.load_qimage(path)
        ok(not image.isNull(), "HEIC 应能解出非空 QImage")
        eq((image.width(), image.height()), _HEIC_SIZE,
           "解码尺寸应与写入尺寸一致")
        pixmap = image_decode.load_qpixmap(path)
        ok(not pixmap.isNull(), "load_qpixmap 也应成功")
        eq((pixmap.width(), pixmap.height()), _HEIC_SIZE, "QPixmap 尺寸应一致")
        # 经 ImageRenderer 打开：能进图片模式且不落占位图尺寸
        renderer = ir.ImageRenderer()
        ok(renderer.open_file(path), "应能打开 HEIC")
        pump(80)
        eq((renderer._original.width(), renderer._original.height()), _HEIC_SIZE,
           "渲染器载入的原始位图尺寸应与 HEIC 一致（非占位图）")
        renderer.clear()
        # 坏文件：绝不抛，返回空 QImage
        bad = os.path.join(tmp, "qa_broken.heic")
        _touch(bad, b"\x00\x01\x02")
        ok(image_decode.load_qimage(bad).isNull(), "坏 HEIC 应返回空 QImage")
    finally:
        _trash_dir(tmp)


# ────────────────────────── M4 实况照片探测 ──────────────────────────


def test_m4_live_photo_detection():
    """M4：同目录同名 .mov 存在才算实况照片。"""
    tmp = tempfile.mkdtemp(prefix="lakeview_media_")
    try:
        heic = _touch(os.path.join(tmp, "IMG_0001.heic"), b"heic")
        mov = _touch(os.path.join(tmp, "IMG_0001.mov"), b"mov")
        eq(ir.has_live_video(heic), mov, "有同名 MOV 时应返回 MOV 路径")
        # 移走 MOV（禁止删除：统一 mv 到子目录），再断言探测为空
        parked = os.path.join(tmp, "_parked")
        os.makedirs(parked, exist_ok=True)
        shutil.move(mov, os.path.join(parked, "IMG_0001.mov"))
        eq(ir.has_live_video(heic), "", "缺 MOV 时应返回空串")
        # 大写扩展名 .MOV：由目录枚举兜底命中
        _touch(os.path.join(tmp, "IMG_0001.MOV"), b"mov")
        got = ir.has_live_video(heic)
        ok(os.path.basename(got).upper() == "IMG_0001.MOV",
           "大小写不同的 .MOV 也应被识别（实际 %r）" % (got,))
        # 非 HEIC 扩展名：即使有 mov 也不算实况
        png = _touch(os.path.join(tmp, "shot.png"), b"png")
        _touch(os.path.join(tmp, "shot.mov"), b"mov")
        eq(ir.has_live_video(png), "", "PNG + 同名 MOV 不算实况照片")
        eq(ir.has_live_video(""), "", "空路径应返回空串")
        eq(ir.has_live_video(None), "", "None 应返回空串且不抛")
        # 渲染器侧接口一致
        renderer = ir.ImageRenderer()
        renderer.doc_path = heic
        ok(renderer.live_video_path() != "", "live_video_path() 应返回 MOV 路径")
        renderer.doc_path = png
        eq(renderer.live_video_path(), "", "PNG 的 live_video_path() 应为空")
        eq(renderer.is_live_playing(), False, "未播放时 is_live_playing() 为 False")
    finally:
        _trash_dir(tmp)


# ────────────────────────── M5 菜单开关 ──────────────────────────


def test_m5_menu_action_text_position_and_persist():
    """M5：菜单项文案/位置/可勾选/默认值/写回 全部正确。"""
    viewer = make_viewer(FakeConfig(play_live_photos=True))
    try:
        menu = view_menu_of(viewer)
        ok(menu is not None, "应有「查看」菜单")
        texts = [a.text() for a in menu.actions()]
        ok("播放实况照片" in texts, "菜单应含「播放实况照片」，实际 %r" % (texts,))
        idx = texts.index("播放实况照片")
        nav_idx = texts.index("通过按键切换页（项）")
        ok(nav_idx < idx, "应位于「通过按键切换页（项）」之后（%d < %d）"
           % (nav_idx, idx))
        ok(texts[nav_idx + 1] == "", "两者之间应有分隔线（空文案动作），实际 %r"
           % (texts[nav_idx + 1],))
        ok(idx < texts.index("跳转到页..."), "应位于「跳转到页...」之前")
        action = viewer.play_live_photos_action
        eq(action.text(), "播放实况照片", "文案必须完全一致")
        eq(action.isCheckable(), True, "菜单项应可勾选")
        eq(action.isChecked(), True, "配置默认 True 时应勾选")
        eq(viewer.config.saved_play_live, [],
           "构造阶段不应写配置（persist=False）")
        # 取消勾选：立即写回 False
        action.setChecked(False)
        viewer._toggle_play_live_photos(False)
        eq(viewer.config.saved_play_live, [False], "取消勾选应立即写回配置")
        eq(viewer._play_live_photos_enabled(), False, "内部状态应同步为关闭")
        # 重新勾选
        action.setChecked(True)
        viewer._toggle_play_live_photos(True)
        eq(viewer.config.saved_play_live, [False, True], "重新勾选应立即写回配置")
        eq(viewer._play_live_photos_enabled(), True, "内部状态应同步为开启")
        # 放映模式一律不播放（不写配置、不改勾选态）
        viewer._slideshow_mode = True
        try:
            eq(viewer._play_live_photos_enabled(), False,
               "放映模式下不应启用动图/实况播放")
        finally:
            viewer._slideshow_mode = False
        # 配置为关闭时启动：勾选态应为 False
        viewer2 = make_viewer(FakeConfig(play_live_photos=False))
        try:
            eq(viewer2.play_live_photos_action.isChecked(), False,
               "配置为关闭时菜单项应未勾选")
        finally:
            viewer2.close()
        # 写盘失败只打印，不抛
        class _BrokenConfig(FakeConfig):
            def set_play_live_photos(self, enabled):
                raise OSError("磁盘只读（测试注入）")

        viewer.config = _BrokenConfig()
        viewer.play_live_photos_action.setChecked(False)
        viewer._toggle_play_live_photos(False)   # 不得抛异常
        eq(viewer._play_live_photos_enabled(), False,
           "写盘失败也必须先把开关状态应用到位")
    finally:
        viewer.close()


# ────────────────────────── M6 扩展名一致性 ──────────────────────────


def test_m6_extension_catalog_consistency():
    """M6：HEIC/HEIF 进入图片类；动图扩展名齐全；.md 不进图片类。"""
    from utils import file_association as fa

    for ext in (".gif", ".heic", ".heif"):
        ok(ext in lv._IMAGE_EXTS, "%s 应出现在 lake_view._IMAGE_EXTS" % ext)
        ok(ext in ir._IMAGE_EXTS, "%s 应出现在 image_renderer._IMAGE_EXTS" % ext)
        ok(ext in fa.IMAGE_EXTENSIONS,
           "%s 应出现在 file_association.IMAGE_EXTENSIONS" % ext)
    ok(".md" not in lv._IMAGE_EXTS, ".md 不得进图片类（否则会误扫描目录）")
    ok(".md" not in ir._IMAGE_EXTS, ".md 不得进 ImageRenderer 图片类")
    ok(".pdf" not in ir._IMAGE_EXTS, ".pdf 不得进 ImageRenderer 图片类")
    # 分类函数：HEIC 走图片渲染器
    eq(lv._classify_doc_kind("C:/tmp/a.heic"), "image", ".heic 应判为 image")
    eq(lv._classify_doc_kind("C:/tmp/a.heif"), "image", ".heif 应判为 image")
    eq(lv._classify_doc_kind("C:/tmp/a.gif"), "image", ".gif 应判为 image")
    eq(lv._classify_doc_kind("C:/tmp/a.md"), "markdown", ".md 仍应为 markdown")
    eq(lv._classify_doc_kind("C:/tmp/a.pdf"), "pdf", ".pdf 仍应为 pdf")
    # 动图 / 实况扩展名集合与「需要 Pillow」集合的关系
    ok(".gif" in ir._ANIMATED_EXTS, ".gif 应属动图候选")
    ok(".heic" in ir._LIVE_EXTS, ".heic 应属实况照片候选")
    ok(".heic" in image_decode.HEIF_EXTS, ".heic 应属 HEIF 解码候选")


# ────────────────────────── M7 大动图保护 ──────────────────────────


def test_m7_large_movie_fallback():
    """M7：帧数 / 像素超上限时降级为首帧（不创建 QMovie）。"""
    tmp = tempfile.mkdtemp(prefix="lakeview_media_")
    try:
        path = os.path.join(tmp, "qa_big.gif")
        _make_animated_gif(path, 6, (40, 30))
        # 1) 帧数上限：把阈值压到 1，6 帧即超限
        saved_frames = ir.MAX_MOVIE_FRAMES
        saved_pixels = ir.MAX_MOVIE_PIXELS
        try:
            ir.MAX_MOVIE_FRAMES = 1
            renderer = ir.ImageRenderer()
            ok(renderer.open_file(path), "应能打开 GIF")
            pump(80)
            eq(renderer.is_animated(), False, "帧数超限时应降级为静态首帧")
            eq(renderer._movie, None, "降级时不应保留 QMovie")
            ok(renderer._movie_static_reason != "", "应记录降级原因（诊断用）")
            ok("帧数" in renderer._movie_static_reason,
               "降级原因应含帧数信息，实际 %r" % (renderer._movie_static_reason,))
            ok(renderer._original.width() > 0, "仍应显示首帧位图")
            renderer.clear()
            # 2) 单帧像素上限：阈值压到 1，任何尺寸都超限
            ir.MAX_MOVIE_FRAMES = saved_frames
            ir.MAX_MOVIE_PIXELS = 1
            renderer2 = ir.ImageRenderer()
            ok(renderer2.open_file(path), "应能再次打开 GIF")
            pump(80)
            eq(renderer2._movie, None, "像素超限时也应降级为静态首帧")
            ok(renderer2._movie_static_reason != "", "应记录像素降级原因")
            renderer2.clear()
        finally:
            ir.MAX_MOVIE_FRAMES = saved_frames
            ir.MAX_MOVIE_PIXELS = saved_pixels
        # 3) 阈值恢复后同一文件应正常播放
        renderer3 = ir.ImageRenderer()
        ok(renderer3.open_file(path), "阈值恢复后应能打开 GIF")
        pump(80)
        eq(renderer3.is_animated(), True, "阈值恢复后应恢复动图播放")
        renderer3.clear()
    finally:
        _trash_dir(tmp)


# ────────────────────────── M8 缺 QtMultimedia ──────────────────────────


def test_m8_missing_multimedia_is_safe():
    """M8：QtMultimedia 缺失时 play_live 安全降级（不抛、返回 False）。"""
    tmp = tempfile.mkdtemp(prefix="lakeview_media_")
    saved = {}
    keys = ("PyQt6.QtMultimedia", "PyQt6.QtMultimediaWidgets",
            "PyQt5.QtMultimedia", "PyQt5.QtMultimediaWidgets")
    try:
        heic = _touch(os.path.join(tmp, "IMG_0002.heic"), b"heic")
        _touch(os.path.join(tmp, "IMG_0002.mov"), b"mov")
        renderer = ir.ImageRenderer()
        renderer.doc_path = heic
        # 让 import 抛 ImportError：sys.modules 里置 None 即「该模块不可用」
        for key in keys:
            saved[key] = sys.modules.get(key, "__absent__")
            sys.modules[key] = None
        try:
            eq(renderer._ensure_live_player(), False,
               "缺 QtMultimedia 时 _ensure_live_player() 应返回 False")
            eq(renderer._live_video, None, "不应残留播放器实例")
            eq(renderer._live_widget, None, "不应残留视频控件")
            eq(renderer.play_live(), False, "play_live() 应返回 False 且不抛")
            eq(renderer.is_live_playing(), False, "未播放时 is_live_playing() 为 False")
        finally:
            for key in keys:
                old = saved[key]
                if old == "__absent__":
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = old
        # 非实况照片：直接返回 False（不尝试建播放器）
        png = os.path.join(tmp, "plain.png")
        _make_png(png)
        renderer.doc_path = png
        eq(renderer.play_live(), False, "非实况照片 play_live() 应为 False")
        renderer.stop_live()   # 幂等，不得抛
    finally:
        _trash_dir(tmp)


# ────────────────────────── 入口 ──────────────────────────


def main():
    global APP
    APP = QApplication.instance() or QApplication([])
    print("=" * 72)
    print("offscreen 验证：动图 / HEIC / 实况照片 / 「查看 → 播放实况照片」")
    print("=" * 72)

    run("M1 GIF 动图播放/暂停/恢复", test_m1_gif_animation_play_pause)
    run("M2 静态 PNG 不误判动图", test_m2_static_png_not_animated)
    run("M3 HEIC 经 Pillow 解码", test_m3_heic_decodes_via_pillow)
    run("M4 实况照片探测", test_m4_live_photo_detection)
    run("M5 菜单项文案/位置/写回", test_m5_menu_action_text_position_and_persist)
    run("M6 扩展名与分类一致性", test_m6_extension_catalog_consistency)
    run("M7 大动图降级首帧", test_m7_large_movie_fallback)
    run("M8 缺 QtMultimedia 安全降级", test_m8_missing_multimedia_is_safe)

    failed = [r for r in _RESULTS if not r[1]]
    print("\n==== 汇总: %d/%d 通过 ====" % (len(_RESULTS) - len(failed),
                                            len(_RESULTS)))
    if failed:
        for name, _ok, msg in failed:
            print("  - %s : %s" % (name, msg))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
