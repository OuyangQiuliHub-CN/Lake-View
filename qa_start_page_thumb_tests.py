# -*- coding: utf-8 -*-
"""QA（严过关）—「开始页最近打开：侧栏 URL 链接列表（无缩略图）」独立重测套件。

【2026-11-28 按新需求重写】旧版套件先验证“缩略图磁盘缓存 + 后台 worker”，
后改为“类型图标卡片”；最新需求改为：最近打开以 **file:// URL 链接** 在
开始页左侧栏列出，**不显示任何图标/缩略图**。本套件据此重写断言。

覆盖：
  * gui/start_page.py      —— 无 _RecentThumbWorker / thumb_cache / 后台线程 /
                              缓存读写；最近项为纯文本 URL 链接，无 pixmap。
  * gui/html_renderer.py   —— 无 thumb_cache 导入与 _capture_first_frame。
  * utils/thumb_cache.py   —— 文件可保留（其它缩略图链路可能引用），但开始页与
                              HTML 均不得调用；本套件以“模块未被导入/调用”为准。

运行（隔离、只读、offscreen）：
    QT_QPA_PLATFORM=offscreen D:/App/Python/3.13.3/python.exe qa_start_page_thumb_tests.py
退出码 0 = 全部 PASS；非 0 = 存在 FAIL。
"""

import os
import sys
import tempfile
import shutil

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import QApplication, QPushButton, QLabel, Qt  # noqa: E402

from gui import start_page, html_renderer  # noqa: E402


# ───────────────────────────── 测试基础设施 ─────────────────────────────
_RESULTS = []
_TMP = tempfile.mkdtemp(prefix="qa_start_page_")


def run(name, fn):
    try:
        fn()
        _RESULTS.append((name, True, ""))
        print("[PASS] %s" % name)
    except AssertionError as e:
        _RESULTS.append((name, False, str(e)))
        print("[FAIL] %s\n       断言失败: %s" % (name, e))
    except Exception as e:  # noqa: BLE001
        _RESULTS.append((name, False, "EXC: %r" % e))
        print("[FAIL] %s\n       异常: %r" % (name, e))


def eq(a, b, msg):
    assert a == b, "%s (期望 %r, 实际 %r)" % (msg, b, a)


def ok(cond, msg):
    assert cond, msg


def src(path):
    with open(os.path.join(ROOT, path), "r", encoding="utf-8") as fh:
        return fh.read()


def tmp_file(suffix, content=None):
    fd, path = tempfile.mkstemp(suffix=suffix, prefix="qa_recent_", dir=_TMP)
    os.close(fd)
    if content is not None:
        with open(path, "wb") as fh:
            fh.write(content)
    return os.path.abspath(path)


class FakeConfig:
    def __init__(self, files):
        self._files = files

    def get_recent_files(self):
        return list(self._files)


def _make_widget(recent):
    return start_page.StartPageWidget(config=FakeConfig(recent))


def find_open_button(widget):
    for btn in widget.findChildren(QPushButton):
        if btn.text() == "打开文件":
            return btn
    return None


# ───────────────────────────── 无缩略图链路 ─────────────────────────────
def test_source_no_thumb_chain():
    sp = src("gui/start_page.py")
    for token in ("_RecentThumbWorker", "thumb_cache", "QThread",
                  "thumbnail_ready", "_on_thumbnail_ready", "save_thumbnail",
                  "get_thumbnail", ".start()", ".wait(", "QPixmap",
                  "_fallback_pixmap", "_letterbox_pixmap"):
        ok(token not in sp, "start_page.py 不应含缩略图/图标链路符号: %s" % token)
    hr = src("gui/html_renderer.py")
    for token in ("thumb_cache", "_capture_first_frame", "save_thumbnail",
                  "_first_frame_captured"):
        ok(token not in hr, "html_renderer.py 不应含缩略图抓取符号: %s" % token)


def test_no_worker_class():
    ok(not hasattr(start_page, "_RecentThumbWorker"),
       "start_page 不应定义 _RecentThumbWorker")
    ok(not hasattr(html_renderer.HTMLRenderer, "_capture_first_frame"),
       "HTMLRenderer 不应有 _capture_first_frame")


def test_thumb_cache_not_loaded_by_start_page():
    ok("utils.thumb_cache" not in sys.modules,
       "开始页/HTML 渲染器不应导入 utils.thumb_cache")


# ───────────────────────────── 侧栏 URL 链接列表 ─────────────────────────────
def test_empty_recent_shows_placeholder():
    w = _make_widget([])
    eq(len(w._recent_links), 0, "无最近文件不应有链接")
    found = any(
        (w._recent_layout.itemAt(i).widget() is not None
         and w._recent_layout.itemAt(i).widget().text() == "暂无最近文件")
        for i in range(w._recent_layout.count()))
    ok(found, "应显示『暂无最近文件』")


def test_links_built_for_existing_files():
    files = [tmp_file(".txt") for _ in range(3)]
    w = _make_widget(files)
    eq(len(w._recent_links), 3, "3 个存在文件应建 3 条链接")
    eq([p for p, _ in w._recent_links], files, "链接顺序应与配置一致")


def test_max_recents_cap():
    files = [tmp_file(".txt") for _ in range(12)]
    w = _make_widget(files)
    eq(len(w._recent_links), start_page._MAX_RECENTS,
       "超过上限应只显示 _MAX_RECENTS 条")


def test_nonexistent_files_skipped():
    existing = tmp_file(".txt")
    missing = os.path.abspath(os.path.join(_TMP, "no_such_recent_9999.txt"))
    w = _make_widget([existing, missing])
    eq(len(w._recent_links), 1, "缺失文件应被跳过")


def test_links_are_flat_buttons_without_file_url():
    """2026-12 改版：条目是扁平按钮（无 file:/// 前缀、无下划线、无蓝字）。"""
    for suffix in (".png", ".pdf", ".md", ".txt"):
        f = tmp_file(suffix)
        w = _make_widget([f])
        eq(len(w._recent_links), 1, "应建 1 条链接")
        path, btn = w._recent_links[0]
        ok(isinstance(btn, QPushButton), "最近项应为 QPushButton（按钮式链接）")
        ok(not isinstance(btn, QLabel), "最近项不再是 QLabel 富文本")
        ok("<a href=" not in btn.text(), "不得再用 <a href> 富文本（会被染成蓝字+下划线）")
        ok("file:///" not in btn.text(), "条目文本不得出现 file:/// 前缀")
        ok("file://" not in btn.text(), "条目文本不得出现 file:// 前缀")
        shown = start_page.StartPageWidget._local_display_path(path)
        if btn.text() == shown:
            pass                                    # 未超宽：原样显示
        else:
            ok("…" in btn.text(), "超宽时必须是中间省略：%r" % (btn.text(),))
            ok(shown.startswith(btn.text().split("…")[0]),
               "省略后仍应保留盘符与开头：%r vs %r" % (btn.text(), shown))
        ok(btn.isFlat() is True, "按钮必须 flat（无边框、无凸起）")
        ok(btn.focusPolicy() == Qt.FocusPolicy.NoFocus,
           "按钮必须 NoFocus（点完不留虚线/黑框焦点框）")
        ok(btn.height() == start_page._RECENT_LINK_H, "条目高度应为 26px")
        ok(btn.toolTip() == path, "工具提示应为本地绝对路径")
        ok(btn.accessibleName() == path, "辅助功能名应为完整路径")
        ok(btn.cursor().shape() == Qt.CursorShape.PointingHandCursor,
           "条目应显示手型光标")


def test_display_path_has_no_url_scheme():
    """带空格 / 中文 / 正斜杠的路径都要规范成 C:\\... 且不含 file:///。"""
    name = "带 空格 的报告 final.pdf"
    target = os.path.join(_TMP, name)
    with open(target, "w", encoding="utf-8") as fh:
        fh.write("x")
    w = _make_widget([target])
    _p, btn = w._recent_links[0]
    shown = start_page.StartPageWidget._local_display_path(target)
    ok("file://" not in shown, "规范后的显示路径不得含 file://：%r" % (shown,))
    ok(shown == os.path.normpath(target),
       "应为 normpath 后的本地绝对路径：%r" % (shown,))
    ok("\\" in shown, "Windows 路径应使用反斜杠：%r" % (shown,))
    # 传正斜杠 / 混合分隔符也要规范成反斜杠
    mixed = target.replace(os.sep, "/")
    shown2 = start_page.StartPageWidget._local_display_path(mixed)
    ok("file://" not in shown2 and "\\" in shown2,
       "正斜杠输入也应规范成反斜杠路径：%r" % (shown2,))
    ok(btn.text().startswith("C:") or btn.text().startswith(
        os.path.splitdrive(target)[0]),
       "条目文本应以盘符开头：%r" % (btn.text(),))


def test_no_black_frame_around_recent_list():
    """去黑框：无边框 + 视口不自动填背景 + 容器半透明 + QSS 全透明。"""
    from gui._qt_compat import QFrame
    w = _make_widget([tmp_file(".pdf")])
    ok(w._recent_scroll.frameShape() == QFrame.Shape.NoFrame,
       "最近列表 QScrollArea 必须 NoFrame（否则深色主题就是黑框）")
    ok(w._recent_scroll.viewport().autoFillBackground() is False,
       "滚动区视口不得自绘不透明背景")
    ok(w._recent_container.testAttribute(
        Qt.WidgetAttribute.WA_TranslucentBackground) is True,
       "内层容器必须半透明")
    qss = w._recent_scroll.styleSheet()
    ok("background:transparent" in qss, "滚动区 QSS 必须透明：%r" % (qss,))
    ok("border:none" in qss, "滚动区 QSS 必须无边框：%r" % (qss,))
    ok("QScrollArea > QWidget > QWidget" in qss,
       "必须清掉内层 viewport 的背景（Qt 只认这条选择器）")


def test_object_name_for_mica():
    """云母样式按 QWidget#start_page_root 选择，objectName 必须存在。"""
    w = _make_widget([])
    eq(w.objectName(), "start_page_root",
       "开始页根控件 objectName 必须为 start_page_root")


def test_recent_qss_never_blue_or_underline():
    """条目配色：浅色 #2b2b2b / 深色 #dcdcdc；永不带下划线、不用蓝色。"""
    light = start_page._recent_link_qss(False)
    dark = start_page._recent_link_qss(True)
    ok("#2b2b2b" in light, "浅色文字应为 #2b2b2b：%r" % (light,))
    ok("#dcdcdc" in dark, "深色文字应为 #dcdcdc：%r" % (dark,))
    for qss in (light, dark):
        low = qss.lower()
        ok("underline" not in low, "条目 QSS 不得带下划线：%r" % (qss,))
        ok("blue" not in low, "条目 QSS 不得使用蓝色：%r" % (qss,))
        ok("#0000ff" not in low, "条目 QSS 不得使用纯蓝：%r" % (qss,))
        ok("text-align:left" in low, "条目应左对齐：%r" % (qss,))
        ok("border:none" in low, "条目应无边框：%r" % (qss,))
        ok("background:transparent" in low, "条目默认背景透明：%r" % (qss,))


def test_theme_switch_updates_every_link():
    """apply_theme 要真的改到每个条目 / 标题 / 空态文案。"""
    files = [tmp_file(".pdf"), tmp_file(".txt")]
    w = _make_widget(files)
    w.apply_theme(False)
    for _p, btn in w._recent_links:
        ok("#2b2b2b" in btn.styleSheet(), "浅色主题条目应用浅色文字")
    ok("#1c1c1c" in w._title_label.styleSheet(), "浅色主题标题应为深字")
    eq(w.is_dark, False, "is_dark 应为 False")
    w.apply_theme(True)
    for _p, btn in w._recent_links:
        ok("#dcdcdc" in btn.styleSheet(), "深色主题条目应用浅色文字")
    ok("#f0f0f0" in w._title_label.styleSheet(), "深色主题标题应为浅字")
    eq(w.is_dark, True, "is_dark 应为 True")
    # 空态文案也要跟着变
    w2 = _make_widget([])
    w2.apply_theme(True)
    ok("#8a8a8a" in w2._empty_label.styleSheet(),
       "深色主题空态文案应为 #8a8a8a：%r" % (w2._empty_label.styleSheet(),))


def test_eight_entries_fit_without_scrollbars():
    """8 条（上限）在 360px 侧栏内不产生横向滚动条、也不触发竖向滚动条。"""
    files = [tmp_file(".pdf") for _ in range(8)]
    w = _make_widget(files)
    w.resize(1000, 560)
    w.show()
    for _ in range(20):
        app.processEvents()
    sa = w._recent_scroll
    ok(sa.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
       "横向滚动条必须被关闭（文本已省略，不需要它）")
    ok(not sa.horizontalScrollBar().isVisible(), "8 条不应出现横向滚动条")
    ok(not sa.verticalScrollBar().isVisible(), "8 条不应出现竖向滚动条")
    ok(w._recent_container.width() <= sa.viewport().width(),
       "容器宽度不得超出视口（%r > %r）"
       % (w._recent_container.width(), sa.viewport().width()))
    w.close()


def test_no_thumbnail_written_to_disk():
    png = tmp_file(".png")
    cache_dir = os.path.join(os.path.expanduser("~"), ".lake_view", "thumbnails")
    before = set(os.listdir(cache_dir)) if os.path.isdir(cache_dir) else set()
    _make_widget([png])
    app.processEvents()
    after = set(os.listdir(cache_dir)) if os.path.isdir(cache_dir) else set()
    eq(after, before, "构造最近链接不应落盘任何缩略图缓存")


def test_link_click_emits_open_file_requested():
    f = tmp_file(".txt")
    w = _make_widget([f])
    spy = []
    w.open_file_requested.connect(lambda p: spy.append(p))
    w._recent_links[0][1].click()          # 真实的 QPushButton 点击链路
    eq(len(spy), 1, "点击条目应恰好触发一次打开请求")
    eq(spy[0], f, "打开请求路径应与条目记录一致")
    # 缺失文件点击不得 emit（保持既有语义）
    missing = os.path.abspath(os.path.join(_TMP, "gone_9998.txt"))
    btn = start_page.RecentLinkButton(missing, "gone_9998.txt")
    spy2 = []
    w.open_file_requested.connect(lambda p: spy2.append(p))
    btn.open_requested.connect(w._on_link_clicked)
    btn.click()
    eq(spy2, [], "文件已不存在时不得发出打开请求")


def test_open_button_emits_dialog_requested():
    w = _make_widget([tmp_file(".txt")])
    spy = []
    w.open_file_dialog_requested.connect(lambda: spy.append(1))
    btn = find_open_button(w)
    ok(btn is not None, "应能找到『打开文件』按钮")
    btn.click()
    eq(len(spy), 1, "点击『打开文件』应触发打开对话框请求")


def test_elide_middle():
    w = _make_widget([])
    long_path = "D:\\" + ("very-long-segment\\" * 12) + "document.pdf"
    elided = w._elide(long_path, start_page._RECENT_LINK_W)
    ok(elided != long_path, "超长路径应被省略")
    ok("…" in elided, "省略应包含省略号")
    ok(elided.startswith(long_path[:3]), "应保留盘符等首字符")
    ok(elided.rstrip("…").endswith(long_path[-1]), "应保留尾字符（文件名结尾）")


# ───────────────────────────── 主流程 ─────────────────────────────
def main():
    global app
    app = QApplication([])

    print("=" * 72)
    print("QA 独立重测：开始页最近打开 → 侧栏 URL 链接列表（无缩略图）")
    print("=" * 72)

    run("source.no_thumb_chain", test_source_no_thumb_chain)
    run("source.no_worker_class", test_no_worker_class)
    run("source.thumb_cache_not_loaded", test_thumb_cache_not_loaded_by_start_page)

    run("links.empty_shows_placeholder", test_empty_recent_shows_placeholder)
    run("links.built_for_existing_files", test_links_built_for_existing_files)
    run("links.max_cap", test_max_recents_cap)
    run("links.nonexistent_skipped", test_nonexistent_files_skipped)
    run("links.flat_button_no_file_url", test_links_are_flat_buttons_without_file_url)
    run("links.display_path_no_scheme", test_display_path_has_no_url_scheme)
    run("frame.no_black_frame", test_no_black_frame_around_recent_list)
    run("frame.object_name_root", test_object_name_for_mica)
    run("theme.qss_not_blue_no_underline", test_recent_qss_never_blue_or_underline)
    run("theme.apply_to_all_links", test_theme_switch_updates_every_link)
    run("layout.eight_fit_no_scrollbars", test_eight_entries_fit_without_scrollbars)
    run("links.no_thumbnail_written", test_no_thumbnail_written_to_disk)
    run("links.click_emits_open", test_link_click_emits_open_file_requested)
    run("open_button.emits_dialog", test_open_button_emits_dialog_requested)
    run("util.elide_middle", test_elide_middle)

    # 遵守「禁止 rm / rmtree」：临时目录移入 build_trash/，不删除
    trash = os.path.join(ROOT, "build_trash")
    os.makedirs(trash, exist_ok=True)
    try:
        shutil.move(_TMP, os.path.join(trash, "qa_start_page_tmp"))
    except Exception as exc:  # noqa: BLE001
        print("[info] 临时目录移动失败（保留原处）：%r" % (exc,))
    total = len(_RESULTS)
    passed = sum(1 for _, good, _ in _RESULTS if good)
    print("=" * 72)
    print("结果: %d/%d PASS" % (passed, total))
    if passed != total:
        for name, good, detail in _RESULTS:
            if not good:
                print("  - %s : %s" % (name, detail))
    print("=" * 72)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
