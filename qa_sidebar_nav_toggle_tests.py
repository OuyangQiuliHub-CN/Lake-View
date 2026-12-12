# -*- coding: utf-8 -*-
"""QA — 图片侧栏定位/缩略图（任务 B）+ PgUp/PgDn 翻页开关（任务 C）offscreen 验证。

**无显示器、无真实用户配置写入**：
  * 强制 ``QT_QPA_PLATFORM=offscreen``，不起真实窗口；
  * 主窗口构造时用 ``FakeConfig`` 注入，菜单勾选态从 FakeConfig 读取，
    切换开关只写 FakeConfig（**绝不碰 ~/.lake_view/config.json**）；
  * 缩略图解码入口 ``_submit_image_thumb`` 被替换为记录器，避免线程池解码；
  * 临时目录只用于端到端用例（3 张 1×1 PNG），结束后用 ``mv`` 语义清理。

覆盖：
  B1/B2  945 项图片列表：当前行 = 当前图片，滚动到视口居中，可视区控件+缩略图已请求
  B3     setCurrentRow 不触发 _on_page_click（不递归切图）
  B4     大列表不退化：控件数量 ≈ 可视区，未全量建控件
  B5     端到端：真实 ImageRenderer + 3 张 PNG，打开即定位 / PgDn 切换后重新定位
  C1/C2  菜单项「通过按键切换页（项）」位置、可勾选、勾选态与快捷键联动
  C3     状态持久化：启动读 FakeConfig；切换立即写回；写失败只打印
  C4     图片=张：PgDn 在图片模式下翻下一张，total_pages 正确
  C5     只影响 PgUp/PgDn：左右键 / 空格 / Home / End 不受开关影响

运行：
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_sidebar_nav_toggle_tests.py
"""

import os
import shutil
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import (  # noqa: E402
    QApplication, QEvent, QKeyEvent, Qt, QSize,
)
import gui.lake_view as lv  # noqa: E402

_RESULTS = []
APP = None


# ────────────────────────── 测试替身 ──────────────────────────


class FakeConfig:
    """AppConfig 最小替身：全部内存，绝不落盘。"""

    def __init__(self, keyboard_page_nav=True):
        self._values = {
            "auto_fit_on_resize": True,
            "save_recent_files": True,
            "image_show_folder": True,
            "keyboard_page_nav": bool(keyboard_page_nav),
            "file_associations": {},
        }
        self.saved_keyboard_nav = []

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
        self.saved_keyboard_nav.append(bool(enabled))

    def get_recent_files(self):
        return []

    def add_recent_file(self, path):
        pass


class FakeImageRenderer:
    """镜像 ImageRenderer 公共接口的最小假件（不加载任何图片）。"""

    def __init__(self, images, cur=0):
        self._images = list(images)
        self._cur = int(cur)
        self.doc_path = self._images[self._cur] if self._images else None
        self.zoom_changed = _FakeSignal()
        self.fit_mode_changed = _FakeSignal()
        self.first_page_rendered = _FakeSignal()
        self.go_to_page_calls = []

    # 统一接口
    def get_page_count(self):
        return len(self._images)

    def get_current_page(self):
        return self._cur

    def get_folder_images(self):
        return list(self._images)

    def get_current_file(self):
        return self.doc_path

    def go_to_page(self, index):
        if 0 <= index < len(self._images):
            self._cur = index
            self.doc_path = self._images[index]
            self.go_to_page_calls.append(index)
            return True
        return False

    def get_zoom(self):
        return 100.0

    def zoom_percent(self):
        return 100.0

    def set_zoom_enabled(self, enabled):
        pass

    def set_hand_mode(self, enabled):
        pass

    def set_image_show_folder(self, enabled):
        pass


class _FakeSignal:
    """无参信号替身：connect 只记录，emit 无副作用。"""

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args, **kwargs):
        for slot in self.slots:
            slot(*args, **kwargs)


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


def pump(ms=200):
    """跑事件循环，让 QTimer.singleShot(0/60) 真实触发。"""
    APP.processEvents()
    APP.processEvents()
    import time
    deadline = time.time() + ms / 1000.0
    while time.time() < deadline:
        APP.processEvents()
        time.sleep(0.005)
    APP.processEvents()


def make_viewer(config=None):
    """构造主窗口：隔离子进程/线程池，注入 FakeConfig。

    ``AppConfig`` 是在 ``LakeViewViewer.__init__`` 内部按需
    ``from utils.config import AppConfig`` 取的，因此必须替换
    ``utils.config.AppConfig``（模块属性）而不是 ``gui.lake_view.AppConfig``。
    """
    import utils.config as ucfg

    fake = config or FakeConfig()
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: fake        # 构造期读的就是 FakeConfig
    try:
        viewer = lv.LakeViewViewer(defer_show=True)
    finally:
        ucfg.AppConfig = saved
    viewer.config = fake                 # 之后所有写回都落在 FakeConfig
    viewer._settings_dialog = None
    viewer.resize(1000, 700)
    viewer.show()
    viewer.nav_panel.resize(180, 600)
    viewer.page_list.resize(180, 580)
    pump(50)
    return viewer


def view_menu_of(viewer):
    for action in viewer.menuBar().actions():
        if action.text() == "查看":
            return action.menu()
    return None


def menu_texts(menu):
    return [a.text() for a in menu.actions()]


def prepare_image_state(viewer, count=945, cur=500):
    """把窗口置于「图片模式 + count 张图片 + 当前第 cur 张」状态。"""
    viewer.config = FakeConfig()
    viewer.keyboard_page_nav_action.setChecked(True)
    viewer._apply_keyboard_page_nav(True, persist=False)
    images = [r"C:\fake\dir\img_%04d.png" % i for i in range(count)]
    viewer.current_doc_kind = "image"
    viewer.current_file = images[cur]
    viewer.pdf_renderer = FakeImageRenderer(images, cur)
    viewer.total_pages = count
    viewer.current_page = cur
    # 缩略图解码入口换成记录器（不解码、不起线程池）。
    # ⚠️ 必须同步写 _image_thumb_state，否则去重逻辑失效会让同一项被反复提交，
    # 记录数就不再等于「可视区项数」。
    submitted = []

    def _record(index, gen):
        submitted.append(index)
        viewer._image_thumb_state[index] = "pending"

    viewer._submit_image_thumb = _record
    viewer._image_thumb_state = {}
    viewer._update_page_list()
    return images, submitted


def expected_in_view(viewer):
    """按与实现相同的规则独立算出「可视区 + 上下各一屏」的项集合。"""
    pl = viewer.page_list
    rect = pl.viewport().rect()
    top, bottom = rect.top(), rect.bottom()
    buffer_h = rect.height()
    result = set()
    for i in range(pl.count()):
        item = pl.item(i)
        r = pl.visualItemRect(item)
        if r.isEmpty():
            if i < 16:
                result.add(i)
        elif r.bottom() >= top - buffer_h and r.top() <= bottom + buffer_h:
            result.add(i)
    return result



# ────────────────────────── 任务 B 用例 ──────────────────────────


def test_b1_current_row_and_center():
    """945 项：当前行 = 当前图片，且滚动到视口居中。"""
    viewer = make_viewer()
    try:
        images, submitted = prepare_image_state(viewer, 945, 500)
        pump(250)
        pl = viewer.page_list
        eq(pl.count(), 945, "侧栏项数应等于图片张数")
        eq(pl.currentRow(), 500, "当前行应为当前图片所在行")
        item = pl.item(500)
        rect = pl.visualItemRect(item)
        viewport = pl.viewport().rect()
        ok(not rect.isEmpty(), "当前项应已布局（rect 非空）：%r" % (rect,))
        item_center = rect.center().y()
        viewport_center = viewport.center().y()
        slot = lv.LakeViewViewer._IMG_SLOT.height()
        ok(abs(item_center - viewport_center) <= slot,
           "当前项应位于视口居中附近（项中心 %d，视口中心 %d，容差 %d）"
           % (item_center, viewport_center, slot))
        ok(rect.top() >= viewport.top() - slot
           and rect.bottom() <= viewport.bottom() + slot,
           "当前项应落在视口内（rect=%r viewport=%r）" % (rect, viewport))
        ok(pl.verticalScrollBar().value() > 0,
           "列表应已从顶部滚动开（scrollbar=%d）"
           % pl.verticalScrollBar().value())
        # 描边：当前项控件已创建且为选中态
        widget = pl.itemWidget(item)
        ok(widget is not None, "当前项应有缩略图控件（描边载体）")
        eq(getattr(widget, "_selected", None), True,
           "当前项控件应为选中态（描边生效）")
        # 缩略图：当前项已被请求解码
        ok(500 in submitted, "当前图片的缩略图应已被请求（实际请求 %r）"
           % (submitted[:12],))
    finally:
        viewer.close()


def test_b2_thumbnails_visible_only():
    """B2/B4：只为可视区建控件，未退化成 945 个控件或全量解码。"""
    viewer = make_viewer()
    try:
        _images, submitted = prepare_image_state(viewer, 945, 500)
        pump(250)
        expect = expected_in_view(viewer)
        print("     [info] viewport=%r 可视区集合大小=%d 提交=%d 控件=%d"
              % (viewer.page_list.viewport().rect(), len(expect),
                 len(submitted), len(viewer._image_thumb_widgets)))
        eq(set(submitted), expect,
           "提交的缩略图应恰好等于「可视区 + 上下各一屏」")
        eq(len(viewer._image_thumb_widgets), len(expect),
           "控件数应等于可视区项数（未全量建控件）")
        eq(len(submitted) < 945 // 4, True,
           "请求数应远小于 945（实际 %d）" % len(submitted))
        ok(500 in viewer._image_thumb_widgets,
           "当前图片必须有控件（否则看不到描边与预览）")
        eq(viewer._image_thumb_state.get(500), "pending",
           "当前图片的缩略图应已提交解码")
    finally:
        viewer.close()


def test_b3_no_recursive_page_switch():
    """B3：setCurrentRow 只刷描边，不得触发 _on_page_click 切图。"""
    viewer = make_viewer()
    try:
        images, _submitted = prepare_image_state(viewer, 50, 10)
        pump(120)
        calls = []
        original = viewer._on_page_click
        viewer._on_page_click = lambda item: calls.append(item)
        # itemClicked 才切图；setCurrentRow 不应走到这里
        viewer.page_list.setCurrentRow(30)
        pump(30)
        eq(calls, [], "setCurrentRow 不应触发 _on_page_click")
        eq(viewer.current_page, 10, "当前页码不应被 setCurrentRow 改动")
        eq(viewer.pdf_renderer.get_current_page(), 10,
           "渲染器索引不应被 setCurrentRow 改动")
        viewer._on_page_click = original
        ok(len(images) == 50, "假图片列表长度应为 50")
    finally:
        viewer.close()


def test_b5_end_to_end_real_renderer():
    """B5：真实 ImageRenderer + 3 张 PNG，打开即定位；PgDn 切图后重新定位。"""
    tmp = tempfile.mkdtemp(prefix="lakeview_qa_")
    viewer = make_viewer(FakeConfig())
    try:
        paths = _write_tiny_pngs(tmp, 3)
        viewer._submit_image_thumb = lambda index, gen: None
        viewer._display_document(paths[1], tab_index=viewer.tab_widget.currentIndex())
        pump(300)
        eq(viewer.current_doc_kind, "image", "应进入图片模式")
        eq(viewer.total_pages, 3, "图片模式 total_pages 应等于同文件夹图片张数")
        eq(viewer.current_page, 1,
           "打开第 2 张时 current_page 应与渲染器索引一致（1，即显示 2/3）")
        eq(viewer.page_list.count(), 3, "侧栏项数应为 3")
        eq(viewer.page_list.currentRow(), 1, "打开第 2 张时应选中第 2 行")
        item = viewer.page_list.item(1)
        rect = viewer.page_list.visualItemRect(item)
        ok(rect.top() < viewer.page_list.viewport().height(),
           "第 2 项应落在视口内：%r" % (rect,))
        # 键盘 PgDn：翻到第 3 张，并同步侧栏与标题
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_PageDown,
                                       Qt.KeyboardModifier.NoModifier))
        pump(120)
        eq(viewer.current_page, 2, "PgDn 应翻到第 3 张")
        eq(viewer.pdf_renderer.get_current_page(), 2,
           "渲染器索引应为第 3 张")
        eq(os.path.basename(viewer.current_file), os.path.basename(paths[2]),
           "current_file 应跟随当前图片")
        eq(viewer.page_list.currentRow(), 2,
           "侧栏应跟随到第 3 行（PgDn 后重新定位）")
        ok(viewer.tab_widget.tabText(viewer.tab_widget.currentIndex())
           == os.path.splitext(os.path.basename(paths[2]))[0],
           "标签标题应跟随当前图片")
    finally:
        viewer.close()
        _trash_dir(tmp)


# ────────────────────────── 任务 C 用例 ──────────────────────────


def shortcut_key(action):
    """取 QAction 快捷键的**具体键值**（空 / Key_unknown 都返回 None）。

    为什么不再用 ``shortcut().isEmpty()``：``QKeySequence("PageUp")`` 的 isEmpty()
    是 False、count() 是 1，但 ``key()`` 解析成 **Qt.Key_unknown (0x1FFFFFF)**，
    菜单不显示快捷键、按键也永不触发。旧断言对 Key_unknown 一样成立，是漏检根因。
    """
    ks = action.shortcut()
    if ks.isEmpty() or ks.count() == 0:
        return None
    key = ks[0].key()
    if int(key) == int(Qt.Key.Key_unknown):
        return None
    return key


def test_c1_menu_item_text_and_position():
    """C1：文案精确、可勾选、位于首页/上一页/下一页/尾页 — 跳转到页 之间。"""
    viewer = make_viewer()
    try:
        menu = view_menu_of(viewer)
        ok(menu is not None, "应有「查看」菜单")
        texts = menu_texts(menu)
        ok("通过按键切换页（项）" in texts,
           "菜单应含「通过按键切换页（项）」，实际 %r" % (texts[:14],))
        idx = texts.index("通过按键切换页（项）")
        eq(texts.index("尾页") < idx, True, "应位于「尾页」之后")
        eq(idx < texts.index("跳转到页..."), True,
           "应位于「跳转到页...」之前")
        action = viewer.keyboard_page_nav_action
        eq(action.isCheckable(), True, "菜单项应可勾选")
        eq(action.isChecked(), True, "默认应为勾选（配置默认 True）")
        eq(action.text(), "通过按键切换页（项）", "文案必须完全一致")
    finally:
        viewer.close()


def test_c2_toggle_off_disables_both_paths():
    """C2：取消勾选后 QAction 快捷键清空 + keyPressEvent 不再翻页；菜单点击仍可用。"""
    viewer = make_viewer()
    try:
        viewer.config = FakeConfig()
        # 打开一份「图片模式」状态，方便验证翻页有没有发生
        images, _s = prepare_image_state(viewer, 10, 3)
        pump(80)
        pl = viewer.page_list
        # 断言具体键值，而不是「空不空」：Key_unknown 也算「非空」但不工作
        eq(shortcut_key(viewer.prev_page_action), Qt.Key.Key_PageUp,
           "默认状态下「上一页」快捷键必须是 Key_PageUp（不是 Key_unknown）")
        eq(shortcut_key(viewer.next_page_action), Qt.Key.Key_PageDown,
           "默认状态下「下一页」快捷键必须是 Key_PageDown")
        eq(viewer.prev_page_action.shortcut().toString(), "PgUp",
           "菜单里应显示 PgUp（Key_unknown 时 toString 为空串）")
        eq(viewer.next_page_action.shortcut().toString(), "PgDown",
           "菜单里应显示 PgDown")

        # 取消勾选
        viewer.keyboard_page_nav_action.setChecked(False)
        viewer._toggle_keyboard_page_nav(False)
        eq(shortcut_key(viewer.prev_page_action), None,
           "关闭后「上一页」的 QAction 快捷键必须清空")
        eq(shortcut_key(viewer.next_page_action), None,
           "关闭后「下一页」的 QAction 快捷键必须清空")
        before = viewer.current_page
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_PageDown,
                                       Qt.KeyboardModifier.NoModifier))
        pump(60)
        eq(viewer.current_page, before, "关闭后 PgDn 不应翻页")
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_PageUp,
                                       Qt.KeyboardModifier.NoModifier))
        pump(60)
        eq(viewer.current_page, before, "关闭后 PgUp 不应翻页")
        # 菜单点击（QAction 触发）仍然可用——在 PDF 模式下验证：
        # 图片模式下「上一页/下一页」菜单项本来就是置灰的（仅 PDF 启用，
        # 与本次开关无关，属既有产品行为）。
        viewer.current_doc_kind = "pdf"
        viewer._update_menu_states()
        eq(viewer.next_page_action.isEnabled(), True,
           "PDF 模式下「下一页」菜单项应可用")
        before_pdf = viewer.current_page
        viewer.next_page_action.trigger()
        pump(60)
        eq(viewer.current_page, before_pdf + 1,
           "关闭键盘翻页后，菜单「下一页」点击仍应可用")
        viewer.current_doc_kind = "image"
        viewer._update_menu_states()
        before = viewer.current_page
        # 重新勾选：快捷键恢复，键盘再次生效
        viewer.keyboard_page_nav_action.setChecked(True)
        viewer._toggle_keyboard_page_nav(True)
        eq(shortcut_key(viewer.prev_page_action), Qt.Key.Key_PageUp,
           "重新勾选后应恢复 PgUp 快捷键")
        eq(shortcut_key(viewer.next_page_action), Qt.Key.Key_PageDown,
           "重新勾选后应恢复 PgDn 快捷键")
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_PageDown,
                                       Qt.KeyboardModifier.NoModifier))
        pump(60)
        eq(viewer.current_page, before + 1, "重新勾选后 PgDn 应翻页")
        eq(pl.currentRow(), viewer.current_page,
           "翻页后侧栏当前行应跟随")
    finally:
        viewer.close()


def test_c3_config_persistence():
    """C3：启动读取勾选态；切换立即写回；写失败只打印不影响运行。"""
    # 1) 启动读取：配置为 False 时菜单未勾选且快捷键已清空
    cfg = FakeConfig(keyboard_page_nav=False)
    viewer = make_viewer(cfg)
    try:
        eq(viewer.keyboard_page_nav_action.isChecked(), False,
           "配置为关闭时菜单项应为未勾选")
        eq(shortcut_key(viewer.prev_page_action), None,
           "配置为关闭时启动即应清空 PgUp 快捷键")
        eq(shortcut_key(viewer.next_page_action), None,
           "配置为关闭时启动即应清空 PgDn 快捷键")
        eq(cfg.saved_keyboard_nav, [],
           "构造阶段不应写配置（persist=False）")
        # 2) 切换立即写回
        viewer.keyboard_page_nav_action.setChecked(True)
        viewer._toggle_keyboard_page_nav(True)
        eq(cfg.saved_keyboard_nav, [True], "勾选应立即写回配置")
        viewer.keyboard_page_nav_action.setChecked(False)
        viewer._toggle_keyboard_page_nav(False)
        eq(cfg.saved_keyboard_nav, [True, False], "取消勾选应立即写回配置")

        # 3) 写失败只打印
        class _BrokenConfig(FakeConfig):
            def set_keyboard_page_nav(self, enabled):
                raise OSError("磁盘只读（测试注入）")

        viewer.config = _BrokenConfig()
        viewer.keyboard_page_nav_action.setChecked(True)
        viewer._toggle_keyboard_page_nav(True)   # 不得抛异常
        eq(shortcut_key(viewer.prev_page_action), Qt.Key.Key_PageUp,
           "写盘失败也必须先把开关状态应用到位（快捷键恢复）")
    finally:
        viewer.close()


def test_c4_image_mode_page_count_and_nav():
    """C4：图片模式 total_pages 正确，PgUp/PgDn 可前后切换。"""
    viewer = make_viewer()
    try:
        _images, _s = prepare_image_state(viewer, 5, 2)
        pump(80)
        eq(viewer.total_pages, 5, "total_pages 应等于图片张数")
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_PageDown,
                                       Qt.KeyboardModifier.NoModifier))
        pump(40)
        eq(viewer.current_page, 3, "PgDn 应切到下一张")
        eq(viewer.pdf_renderer.get_current_page(), 3, "渲染器索引应为 3")
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_PageUp,
                                       Qt.KeyboardModifier.NoModifier))
        pump(40)
        eq(viewer.current_page, 2, "PgUp 应切回上一张")
        # 边界：首页再按 PgUp 不动；末张再按 PgDn 不动
        viewer.current_page = 0
        viewer.pdf_renderer.go_to_page(0)
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_PageUp,
                                       Qt.KeyboardModifier.NoModifier))
        eq(viewer.current_page, 0, "首张再按 PgUp 不应越界")
        viewer.current_page = 4
        viewer.pdf_renderer.go_to_page(4)
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_PageDown,
                                       Qt.KeyboardModifier.NoModifier))
        eq(viewer.current_page, 4, "末张再按 PgDn 不应越界")
    finally:
        viewer.close()


def test_c5_other_keys_unaffected():
    """C5：开关只管 PgUp/PgDn，箭头/空格/Home/End 一律不受影响。"""
    viewer = make_viewer()
    try:
        _images, _s = prepare_image_state(viewer, 8, 4)
        pump(60)
        viewer.keyboard_page_nav_action.setChecked(False)
        viewer._toggle_keyboard_page_nav(False)
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_Right,
                                       Qt.KeyboardModifier.NoModifier))
        eq(viewer.current_page, 5, "右箭头应仍然翻页")
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_Space,
                                       Qt.KeyboardModifier.NoModifier))
        eq(viewer.current_page, 6, "空格应仍然翻页")
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_Left,
                                       Qt.KeyboardModifier.NoModifier))
        eq(viewer.current_page, 5, "左箭头应仍然翻页")
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_Home,
                                       Qt.KeyboardModifier.NoModifier))
        eq(viewer.current_page, 0, "Home 应仍然回首页")
        viewer.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                       Qt.Key.Key_End,
                                       Qt.KeyboardModifier.NoModifier))
        eq(viewer.current_page, 7, "End 应仍然到尾页")
    finally:
        viewer.close()


# ────────────────────────── 工具 ──────────────────────────


def test_c6_focus_in_page_list_still_pages():
    """C6：焦点在侧栏列表时 PgDn 仍翻页（QAction 快捷键优先于 QListWidget）。

    这是 P1 修复的验收点：旧实现用 ``QKeySequence("PageUp/PageDown")``，解析成
    Key_unknown，QAction 根本不抢键，按键被 QListWidget 吃掉（渲染器索引不动）。
    修复后 QAction 快捷键在事件分发到列表之前就被 Qt 消费，列表的 keyPressEvent
    拿不到这个键。注意：**QAction 被置灰时快捷键同样不生效**，因此本用例必须先
    ``_update_menu_states()`` 让「下一页」在图片模式下可用（任务 D 已放开）。
    """
    try:
        from PyQt6.QtTest import QTest
    except Exception as exc:  # noqa: BLE001 - 无 QtTest 环境则跳过
        print("    (skip: QtTest 不可用 %r)" % (exc,))
        return
    viewer = make_viewer()
    try:
        _images, _s = prepare_image_state(viewer, 8, 3)
        # 菜单状态必须刷新：QAction 被置灰时快捷键不生效（不是按键路径的问题）
        viewer._update_menu_states()
        pump(60)
        pl = viewer.page_list
        pl.setFocus()
        pump(20)
        eq(pl.hasFocus(), True, "侧栏列表应拿到焦点（用于验证按键不被它吃掉）")
        eq(viewer.next_page_action.isEnabled(), True,
           "图片模式下「下一页」菜单项应启用（否则快捷键不生效）")
        before = int(viewer.pdf_renderer.get_current_page())
        QTest.keyClick(pl, Qt.Key.Key_PageDown)
        pump(60)
        after = int(viewer.pdf_renderer.get_current_page())
        print("     [info] 焦点在 page_list：PgDn 索引 %r -> %r，侧栏当前行=%r"
              % (before, after, pl.currentRow()))
        eq(after, before + 1,
           "焦点在侧栏时 PgDn 应翻到下一页（%r -> %r）" % (before, after))
        eq(pl.currentRow(), after, "侧栏当前行应跟随到 %r" % (after,))
        QTest.keyClick(pl, Qt.Key.Key_PageUp)
        pump(60)
        eq(int(viewer.pdf_renderer.get_current_page()), before,
           "焦点在侧栏时 PgUp 应翻回上一页")
        # 关闭开关后，同一路径不得再翻页
        viewer.keyboard_page_nav_action.setChecked(False)
        viewer._toggle_keyboard_page_nav(False)
        base = int(viewer.pdf_renderer.get_current_page())
        QTest.keyClick(pl, Qt.Key.Key_PageDown)
        pump(60)
        eq(int(viewer.pdf_renderer.get_current_page()), base,
           "关闭开关后焦点在侧栏时 PgDn 不应再翻页")
    finally:
        viewer.close()


def _write_tiny_pngs(folder, count):
    """用 Qt 生成 count 张 1×1 PNG（仅测试用临时文件）。"""
    from gui._qt_compat import QImage, QColor
    paths = []
    colors = [0x112233, 0x445566, 0x778899, 0xAAEEFF]
    for i in range(count):
        path = os.path.join(folder, "qa_img_%02d.png" % i)
        img = QImage(2, 2, QImage.Format.Format_RGB32)
        img.fill(QColor(colors[i % len(colors)]))
        ok(img.save(path, "PNG"), "应能写出测试 PNG：%s" % path)
        paths.append(path)
    return paths


def _trash_dir(path):
    """清理测试临时目录：优先 mv 进 build_trash（禁止 rmtree）。"""
    trash = os.path.join(ROOT, "build_trash")
    try:
        os.makedirs(trash, exist_ok=True)
        target = os.path.join(trash, "qa_sidebar_%s" % os.path.basename(path))
        if os.path.exists(target):
            target = target + "_b"
        try:
            shutil.move(path, target)
        except Exception:
            pass
    except Exception:
        pass


def main():
    global APP
    APP = QApplication.instance() or QApplication([])
    print("=" * 72)
    print("offscreen 验证：图片侧栏定位/缩略图 + PgUp/PgDn 开关")
    print("=" * 72)

    run("B1 当前行 + 视口居中 + 描边", test_b1_current_row_and_center)
    run("B2/B4 仅可视区建控件/解码", test_b2_thumbnails_visible_only)
    run("B3 setCurrentRow 不递归切图", test_b3_no_recursive_page_switch)
    run("B5 端到端（真实 ImageRenderer）",
        test_b5_end_to_end_real_renderer)
    run("C1 菜单项文案/位置/可勾选", test_c1_menu_item_text_and_position)
    run("C2 关闭后两条路径均失效", test_c2_toggle_off_disables_both_paths)
    run("C3 状态持久化（含写失败兜底）", test_c3_config_persistence)
    run("C4 图片模式翻页与页数", test_c4_image_mode_page_count_and_nav)
    run("C5 其它按键不受影响", test_c5_other_keys_unaffected)
    run("C6 焦点在侧栏时 PgDn 仍翻页", test_c6_focus_in_page_list_still_pages)

    failed = [r for r in _RESULTS if not r[1]]
    print("\n==== 汇总: %d/%d 通过 ====" % (len(_RESULTS) - len(failed),
                                            len(_RESULTS)))
    if failed:
        for name, _ok_, msg in failed:
            print("  - %s : %s" % (name, msg))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
