# -*- coding: utf-8 -*-
"""QA（严过关）— 格式门控 / 同文件夹移除 / 最近缩略图移除 / 安装脚本 独立复核套件。

怀疑式独立验证，不信赖工程师自测结论。覆盖：
  A. 侧栏格式门控：pdf / image / markdown / text / html / 无文件 / 开始页(none)
     —— 侧栏可见性、开关 enabled/checked、page_list 内容；
     直接 _set_nav_panel_visible(True) / _toggle_page_list() 是否越权唤出；
     切换标签 / 开始页返回 / 方向恢复 / 放映退出恢复的旁路。
  B. 同文件夹读取彻底移除：_fill_folder_file_list 不存在；UserRole==-2 哨兵
     不打开任何文件；ImageRenderer.open_file 对非图片拒绝且不扫描目录。
  C. 最近文件缩略图：源码静态无 _RecentThumbWorker / thumb_cache / 缓存读写 /
     后台线程；开始页卡片仅类型回退图标；html_renderer 无抓取/缓存。
  D. 安装脚本静态一致性：24 项 Task、默认值、UsePreviousTasks、无强制重勾、
     Ext→Task/ProgID 映射与 [Registry] 对应、ApplySelectedAssociations 调用与
     勾选/未勾选分支、%1、lakeview:// HKCU 无条件注册、编译日志成功。
  E. 回归约束：放映/保存图片/打印仅 PDF；系统门槛/进程占用检查仍在；
     lakeview:// 入口解析 open/settings/slideshow。

运行环境（隔离、只读、offscreen，不触碰真实系统）：
    QT_QPA_PLATFORM=offscreen D:/App/Python/3.13.3/python.exe qa_format_gates_tests.py
退出码 0 = 全部 PASS；非 0 = 存在 FAIL。
"""

import os
import re
import sys
import tempfile
import shutil

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QLabel, QListWidgetItem, QPushButton, QWidget,
)
from PyQt6.QtCore import Qt  # noqa: E402

from gui import lake_view as lv  # noqa: E402
from gui.image_renderer import ImageRenderer  # noqa: E402
from gui import start_page, html_renderer  # noqa: E402
from utils import file_association as fa  # noqa: E402

# ───────────────────────────── 测试基础设施 ─────────────────────────────
_RESULTS = []          # (name, ok, detail)
_TMP = tempfile.mkdtemp(prefix="qa_format_gates_")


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


# ───────────────────────────── 假渲染器 ─────────────────────────────
class FakeRenderer:
    """镜像渲染器公共接口的最小假件，避免真实 fitz / WebEngine 解码。"""

    def __init__(self, pages=0, path=None, images=None, cur=0):
        self._pages = pages
        self.doc_path = path
        self._images = list(images or [])
        self._cur = cur
        self.doc = None               # 供 getattr(renderer, "doc", None) 判空
        self._fit_mode = False
        self.go_to_page_calls = []

    def get_page_count(self):
        return self._pages

    def get_current_page(self):
        return self._cur

    def get_zoom(self):
        return 100.0

    def zoom_percent(self):
        return 100.0

    def set_zoom_enabled(self, enabled):
        pass

    def get_folder_images(self):
        return list(self._images)

    def get_current_file(self):
        return self.doc_path

    def go_to_page(self, p):
        self.go_to_page_calls.append(p)
        self._cur = p
        return True

    def start_rendering(self):
        pass


_EXT = {
    "pdf": ".pdf", "image": ".png", "markdown": ".md",
    "text": ".txt", "html": ".html", "none": ".pdf",
}


def make_viewer():
    w = lv.LakeViewViewer(defer_show=True)
    # 隔离：禁止真实缩略图子进程 / 图片解码线程池（只读测试，不落盘、不起子进程）
    w._get_thumb_service = lambda: None
    w._update_visible_image_thumbnails = lambda: None
    return w


def apply_state(w, kind, renderer=None, has_file=True):
    """按格式注入当前文档状态并刷新侧栏（直接命中门控出口）。"""
    w.current_file = (os.path.join(_TMP, "doc" + _EXT.get(kind, ".pdf"))
                      if has_file else None)
    w.current_doc_kind = kind
    w.pdf_renderer = renderer
    w.current_page = 0
    w._update_page_list()
    w._update_menu_states()


def expect_gate(w, allowed, label):
    """断言侧栏可见性 + 开关 enabled/checked 与门控一致。

    offscreen + defer_show=True 下主窗口从未 show，QWidget.isVisible() 恒为
    False（祖先未显示）；源码出口显式调用 setVisible(actual) 并写 nav_panel_visible，
    因此用 isHidden() 取反 + 镜像 flag 作为“逻辑可见性”的可靠判据。
    """
    eq(w.nav_panel.isHidden(), not allowed, label + "：侧栏 isHidden")
    eq(w.nav_panel_visible, allowed, label + "：侧栏 nav_panel_visible 标志")
    eq(w.toggle_page_list_action.isEnabled(), allowed, label + "：开关 enabled")
    eq(w.toggle_page_list_action.isChecked(), allowed, label + "：开关 checked")


# ───────────────────────────── A. 侧栏格式门控 ─────────────────────────────
def a01_construction():
    w = make_viewer()
    expect_gate(w, False, "构造初始")
    eq(w.current_doc_kind, "none", "初始 doc_kind 应为 none")
    eq(w.current_file, None, "初始 current_file 应为空")


def a02_pdf():
    w = make_viewer()
    apply_state(w, "pdf", FakeRenderer(pages=3, path=w.current_file))
    expect_gate(w, True, "PDF")
    eq(w.page_list.count(), 3, "PDF 侧栏应有 3 个页码项")
    roles = [w.page_list.item(i).data(Qt.ItemDataRole.UserRole)
             for i in range(w.page_list.count())]
    eq(roles, [0, 1, 2], "PDF 页码项 UserRole 应为 0/1/2")


def a03_image():
    w = make_viewer()
    imgs = [os.path.join(_TMP, n) for n in ("a.png", "b.jpg")]
    apply_state(w, "image", FakeRenderer(path=imgs[0], images=imgs))
    expect_gate(w, True, "图片")
    eq(w.page_list.count(), len(imgs), "图片侧栏应列出同文件夹图片数")
    names = [w.page_list.item(i).text() for i in range(w.page_list.count())]
    eq(names, ["a.png", "b.jpg"], "图片侧栏项应为文件名")


def _disallowed_case(kind):
    def _case():
        w = make_viewer()
        apply_state(w, kind, FakeRenderer(pages=3))
        expect_gate(w, False, kind)
        eq(w.page_list.count(), 0, kind + "：侧栏内容应清空")
        # 越权尝试 1：直接调用唯一出口传 True
        w._set_nav_panel_visible(True)
        expect_gate(w, False, kind + " 后 _set_nav_panel_visible(True)")
        # 越权尝试 2：直接调用开关
        w._toggle_page_list()
        expect_gate(w, False, kind + " 后 _toggle_page_list()")
        # 越权尝试 3：勾选态被外部改动后菜单状态刷新应纠正回来
        w.toggle_page_list_action.setChecked(True)
        w._update_menu_states()
        eq(w.toggle_page_list_action.isEnabled(), False,
           kind + "：_update_menu_states 应置灰开关")
    return _case


def a04_no_file():
    w = make_viewer()
    apply_state(w, "pdf", FakeRenderer(pages=3), has_file=False)
    expect_gate(w, False, "无文件")
    w._set_nav_panel_visible(True)
    w._toggle_page_list()
    expect_gate(w, False, "无文件越权尝试后")


def a05_tab_switch():
    w = make_viewer()
    w.tab_widget.blockSignals(True)
    w.tab_widget.clear()
    w_md = QWidget()
    w_pdf = QWidget()
    w.tab_widget.addTab(w_md, "md")
    w.tab_widget.addTab(w_pdf, "pdf")
    w.tab_widget.blockSignals(False)
    md_path = os.path.join(_TMP, "doc.md")
    pdf_path = os.path.join(_TMP, "doc.pdf")
    w.tabs = {
        0: {"file_path": md_path, "doc_kind": "markdown", "content": w_md},
        1: {"file_path": pdf_path, "doc_kind": "pdf", "content": w_pdf},
    }
    w._tab_renderers = {
        w_md: FakeRenderer(path=md_path),
        w_pdf: FakeRenderer(pages=3, path=pdf_path),
    }
    w.tab_widget.setCurrentIndex(1)
    w._on_tab_changed(1)
    expect_gate(w, True, "切到 PDF 标签")
    w.tab_widget.setCurrentIndex(0)
    w._on_tab_changed(0)
    expect_gate(w, False, "切到 Markdown 标签")
    eq(w.current_doc_kind, "markdown", "切标签应还原 doc_kind")
    eq(w.page_list.count(), 0, "切到 MD 后侧栏内容应清空")


def a06_start_page_return():
    w = make_viewer()
    w.tab_widget.blockSignals(True)
    w.tab_widget.clear()
    w_start = QWidget()
    w_html = QWidget()
    w.tab_widget.addTab(w_start, "开始")
    w.tab_widget.addTab(w_html, "html")
    w.tab_widget.blockSignals(False)
    w.tabs = {
        0: {"file_path": None, "content": w_start},
        1: {"file_path": os.path.join(_TMP, "doc.html"),
            "doc_kind": "html", "content": w_html},
    }
    w._tab_renderers = {w_html: FakeRenderer(path=w.tabs[1]["file_path"])}
    # 先进入 HTML（隐藏），再回开始页（none），再重新进入 HTML（仍隐藏）
    w._on_tab_changed(1)
    expect_gate(w, False, "HTML 标签")
    w._on_tab_changed(0)
    eq(w.current_doc_kind, "none", "开始页 doc_kind 应为 none")
    eq(w.current_file, None, "开始页 current_file 应为空")
    expect_gate(w, False, "开始页返回")
    w._on_tab_changed(1)
    expect_gate(w, False, "开始页返回后再进入 HTML")


def a07_orientation_restore_gate():
    """方向恢复：竖屏前保存过偏好，横屏后 MD 也不得恢复侧栏。"""
    w = make_viewer()
    apply_state(w, "markdown", FakeRenderer(pages=3))
    w._nav_panel_pref_saved = True
    w._nav_panel_pref = True
    w._last_portrait = True
    orig = lv._screen_is_portrait
    try:
        lv._screen_is_portrait = lambda window: False   # 翻回横屏
        lv._on_window_orientation_changed(w)
    finally:
        lv._screen_is_portrait = orig
    expect_gate(w, False, "方向恢复→Markdown")


def a08_slideshow_restore_gate():
    """放映退出恢复：saved 中侧栏可见，但放映期间切到非 PDF 后不得恢复。"""
    w = make_viewer()
    apply_state(w, "html", FakeRenderer())
    fake = type("S", (), {})()
    fake.main_window = w
    fake.current_page = lambda: 0
    fake._saved_state = {
        "menubar_visible": True, "statusbar_visible": True,
        "tabbar_visible": True, "nav_panel_visible": True,
    }
    from gui.slideshow import SlideshowController
    SlideshowController._restore_window_state(fake)
    expect_gate(w, False, "放映退出恢复→HTML")


def a09_menu_pdf_only():
    """E 回归：放映/放映设置/保存图片/打印菜单仅 PDF 勾选。

    2026-12 修订（任务 D）：图片模式下**也**放开首页/上一页/下一页/尾页/跳转到页
    （图片按「页（项）」翻页），因此翻页类菜单的期望从「仅 PDF」改为
    「PDF 或图片」；放映/保存图片/打印仍仅 PDF。
    """
    w = make_viewer()
    pdf_only = ("slideshow_action", "slideshow_settings_action",
                "save_page_image_action", "print_action")
    page_nav = ("first_page_action", "goto_page_action")
    for kind in ("pdf", "markdown", "text", "html", "image"):
        apply_state(w, kind, FakeRenderer(pages=2))
        expect_pdf = (kind == "pdf")
        expect_nav = kind in ("pdf", "image")
        for attr in pdf_only:
            eq(getattr(w, attr).isEnabled(), expect_pdf,
               "%s 下 %s 应%s" % (kind, attr, "启用" if expect_pdf else "置灰"))
        for attr in page_nav:
            eq(getattr(w, attr).isEnabled(), expect_nav,
               "%s 下 %s 应%s" % (kind, attr, "启用" if expect_nav else "置灰"))


# ───────────────────────────── B. 同文件夹读取移除 ─────────────────────────────
def b01_no_folder_list_func():
    ok(not hasattr(lv.LakeViewViewer, "_fill_folder_file_list"),
       "LakeViewViewer 不应再有 _fill_folder_file_list")
    ok("_fill_folder_file_list" not in src("gui/lake_view.py"),
       "lake_view.py 源码不应含 _fill_folder_file_list")


def b02_sentinel_minus2():
    w = make_viewer()
    apply_state(w, "pdf", FakeRenderer(pages=3))
    opened = []
    w.open_file = lambda p: opened.append(p)
    item = QListWidgetItem("fake folder file")
    item.setData(Qt.ItemDataRole.UserRole, -2)
    before = w.current_page
    w._on_page_click(item)
    eq(opened, [], "UserRole==-2 条目不得打开任何文件")
    eq(w.current_page, before, "UserRole==-2 不得改变当前页")


def b03_image_reject_non_image():
    for ext in (".md", ".pdf", ".txt", ".html"):
        p = os.path.join(_TMP, "fake" + ext)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("x")
        r = ImageRenderer()
        before = list(r._folder_images)
        eq(r.open_file(p), False, "open_file(%s) 应返回 False" % ext)
        eq(r._folder_images, before, "%s 打开失败不应改变 _folder_images" % ext)
        eq(list(r._scan_folder_images(p)), [os.path.abspath(p)],
           "_scan_folder_images(%s) 不应扫描目录" % ext)


def b04_image_accept_image_only_lists_images():
    # 同目录放 2 张图片 + 1 个 md + 1 个 pdf
    sub = os.path.join(_TMP, "imgdir")
    os.makedirs(sub, exist_ok=True)
    from PyQt6.QtGui import QImage
    for name in ("a.png", "b.jpg"):
        QImage(4, 4, QImage.Format.Format_RGB32).save(os.path.join(sub, name))
    with open(os.path.join(sub, "note.md"), "w", encoding="utf-8") as fh:
        fh.write("x")
    with open(os.path.join(sub, "doc.pdf"), "w", encoding="utf-8") as fh:
        fh.write("x")
    r = ImageRenderer()
    eq(r.open_file(os.path.join(sub, "a.png")), True, "打开图片应成功")
    imgs = r.get_folder_images()
    eq(len(imgs), 2, "侧栏只应含 2 张图片")
    for p in imgs:
        ok(os.path.splitext(p)[1].lower() in lv._IMAGE_EXTS,
           "侧栏不得含非图片扩展名: %s" % p)


def b05_set_show_folder_reject_non_image():
    sub = os.path.join(_TMP, "imgdir")
    r = ImageRenderer()
    r.doc_path = os.path.join(sub, "note.md")   # 人为注入非图片当前路径
    r.set_image_show_folder(True)
    eq(r._folder_images, [os.path.abspath(r.doc_path)],
       "set_image_show_folder 对非图片路径不得扫描目录")


# ───────────────────────────── C. 最近缩略图移除 ─────────────────────────────
def c01_no_thumb_symbols():
    sp = src("gui/start_page.py")
    for token in ("_RecentThumbWorker", "thumb_cache", "QThread",
                  "thumbnail_ready", "_on_thumbnail_ready", "_gen",
                  "save_thumbnail", "get_thumbnail", ".start()", ".wait("):
        ok(token not in sp, "start_page.py 不应含 %s" % token)
    hr = src("gui/html_renderer.py")
    for token in ("thumb_cache", "_capture_first_frame",
                  "save_thumbnail", "_first_frame_captured"):
        ok(token not in hr, "html_renderer.py 不应含 %s" % token)


def c02_no_worker_attr():
    ok(not hasattr(start_page, "_RecentThumbWorker"),
       "start_page 模块不应定义 _RecentThumbWorker")
    ok(not hasattr(html_renderer.HTMLRenderer, "_capture_first_frame"),
       "HTMLRenderer 不应有 _capture_first_frame")


def c03_recent_url_links_no_thumbnail():
    """2026-12 改版：最近项改为「扁平按钮式链接」——不再用 <a href> 富文本，
    也不再显示 file:/// 前缀；但**仍然不显示任何图标/缩略图**（本用例核心语义）。"""
    class FakeConfig:
        def get_recent_files(self):
            return [os.path.join(_TMP, n) for n in ("a.png", "b.pdf", "c.md")]
    for name in ("a.png", "b.pdf", "c.md"):
        with open(os.path.join(_TMP, name), "w", encoding="utf-8") as fh:
            fh.write("x")
    w = start_page.StartPageWidget(config=FakeConfig())
    eq(len(w._recent_links), 3, "应生成 3 条最近文件条目")
    for path, item in w._recent_links:
        ok(isinstance(item, QPushButton), "最近项应为扁平按钮（按钮式链接）")
        ok("<a href=" not in item.text(), "不得再用富文本链接")
        ok("file:///" not in item.text(), "条目文本不得含 file:/// 前缀")
        ok(item.isFlat(), "按钮必须 flat（无边框、无凸起）")
        eq(item.toolTip(), path, "工具提示应为本地绝对路径")
        # 无图标 / 无缩略图：按钮本身不带 icon，也不存在任何 QLabel 显示 pixmap
        ok(item.icon().isNull(), "条目不得带任何图标")
    for lbl in w.findChildren(QLabel):
        ok(lbl.pixmap().isNull(), "开始页不得出现任何缩略图/图标 QLabel")
    # 不应产生任何缩略图缓存目录
    cache_dir = os.path.join(os.path.expanduser("~"), ".lake_view", "thumbnails")
    ok(not os.path.isdir(cache_dir) or not os.listdir(cache_dir),
       "最近条目不应落盘缩略图缓存")


# ───────────────────────────── D. 安装脚本静态一致性 ─────────────────────────────
_ISS = None
_LOG = None


def _iss():
    global _ISS
    if _ISS is None:
        _ISS = src("LakeViewInstaller.iss")
    return _ISS


def _iss_section(name):
    """返回 .iss 中某个段（如 Tasks / Registry）的正文；不存在返回空串。"""
    m = re.search(r"(?m)^\[%s\]\n(.*?)(?=^\[|\Z)" % name, _iss(), re.S)
    return m.group(1) if m else ""


def d01_four_assoc_tasks():
    """文件关联只保留 4 组：PDF/MD 默认勾选，TXT/网页默认不勾选（图片无任务）。"""
    iss = _iss()
    lines = [l for l in _iss_section("Tasks").splitlines()
             if l.strip().startswith("Name:")]
    names = [re.search(r'Name:\s*"([^"]+)"', l).group(1) for l in lines]
    eq(names, ["assoc_pdf", "assoc_md", "assoc_txt", "assoc_web",
               "desktopicon", "runafterinstall"],
       "[Tasks] 应为 4 组关联 + 桌面图标 + 完成后运行，实际 %r" % (names,))
    by_name = {re.search(r'Name:\s*"([^"]+)"', l).group(1): l for l in lines}
    for name in ("assoc_pdf", "assoc_md"):
        ok("Flags: unchecked" not in by_name[name],
           "%s 应默认勾选（不得带 unchecked）" % name)
    for name in ("assoc_txt", "assoc_web"):
        ok("Flags: unchecked" in by_name[name], "%s 应默认不勾选" % name)
    for name in ("assoc_pdf", "assoc_md", "assoc_txt", "assoc_web"):
        ok("checkedonce" not in by_name[name],
           "%s 不应带 checkedonce（升级沿用上次选择交由 UsePreviousTasks）" % name)
        ok('Description: "将' in by_name[name],
           "%s 描述应为「将 … 使用 Lake View 打开」" % name)
    # 图片类型不得有独立任务
    for ext in fa.IMAGE_EXTENSIONS:
        ok('assoc_%s"' % ext.lstrip(".") not in iss,
           "图片 %s 不应有安装任务" % ext)
    ok("TaskDescriptionAssoc" not in iss,
       "未使用的 TaskDescriptionAssoc* 消息常量不应保留")


def d02_no_forced_task_checks():
    ok("UsePreviousTasks=yes" in _iss(),
       "应有 UsePreviousTasks=yes（升级沿用上次勾选）")
    # CurPageChanged 段内不得强制勾选任务（默认勾选只由 [Tasks] 决定）
    m = re.search(r"procedure CurPageChanged.*?\nend;", _iss(), re.S)
    ok(m is not None, "应有 CurPageChanged 过程")
    ok(not re.search(r"WizardForm\.[^\n]*(Task|Check)|SetItemChecked|\.Checked\s*:=",
                     m.group(0)),
       "CurPageChanged 不应强制改写任务勾选")
    ok("WizardIsTaskSelected" not in m.group(0),
       "CurPageChanged 不应查询任务勾选")


def d03_registry_only_four_groups():
    """[Registry] = 5 个分组 ProgID 无条件定义 + 4 组（7 个扩展名）按 Tasks 写默认值。

    图片一律不写 ``.ext`` 默认值 / OpenWithProgIDs；但 ``Lake View.Image``
    ProgID 的**定义**（描述 / DefaultIcon / 打开命令）必须无条件存在，
    否则启动自愈把图片升级到该 ProgID 后图标只会是空白。
    """
    iss = _iss()
    allow = list(fa.ASSOCIATION_EXTENSIONS)
    # 7 个扩展名的默认值各 1 行，且绑定正确任务
    task_of = {".pdf": "assoc_pdf", ".md": "assoc_md", ".txt": "assoc_txt",
               ".html": "assoc_web", ".htm": "assoc_web",
               ".xhtml": "assoc_web", ".mhtml": "assoc_web"}
    for ext in allow:
        rows = [l for l in _iss_section("Registry").splitlines()
                if l.strip().startswith("Root:")
                and re.search(r'Subkey:\s*"%s";' % re.escape(ext), l)]
        eq(len(rows), 1, "%s 应恰好 1 条默认值写入" % ext)
        ok("Tasks: %s" % task_of[ext] in rows[0],
           "%s 默认值应绑定 Tasks: %s" % (ext, task_of[ext]))
        ok("ValueData: \"{#MyAppName}." in rows[0],
           "%s 默认值应指向分组 ProgID" % ext)
        ow = [l for l in _iss_section("Registry").splitlines()
              if 'Subkey: "%s\\OpenWithProgIDs"' % ext in l]
        eq(len(ow), 1, "%s 应有 1 条 OpenWithProgIDs 写入" % ext)
    # 图片扩展名一律不写任何注册表项
    for ext in fa.IMAGE_EXTENSIONS:
        ok(not re.search(r'Subkey:\s*"%s(\\)?' % re.escape(ext), _iss_section("Registry")),
           "图片 %s 不得写默认值/OpenWithProgIDs" % ext)
    # 5 个分组 ProgID 的**定义**必须无条件写入（不带 Tasks:）——它们是「图标字典」，
    # 不代表任何默认关联；只有 .ext 默认值 / OpenWithProgIDs 才按 Tasks 门控。
    prog_icons = {"PDF": "pdf_icon.ico", "MD": "md_icon.ico",
                  "Text": "txt_icon.ico", "Web": "web_icon.ico",
                  "Image": "image_icon.ico"}
    reg_lines = [l for l in _iss_section("Registry").splitlines()
                 if l.strip().startswith("Root:")]
    for prog, icon in prog_icons.items():
        prefix = 'Subkey: "{#MyAppName}.%s' % prog
        rows = [l for l in reg_lines if prefix in l]
        ok(len(rows) >= 4,
           "应无条件注册 {#MyAppName}.%s 的默认值/图标/命令，实际 %d 行"
           % (prog, len(rows)))
        for line in rows:
            ok("Tasks:" not in line,
               "%s ProgID 定义行不应绑定 Tasks:（否则取消勾选后 ProgID 键不存在，"
               "启动自愈修出来的图标只会是空白）：%s" % (prog, line[:90]))
        icons = [l for l in rows if r"\DefaultIcon" in l]
        eq(len(icons), 1, "%s 应恰好 1 条 DefaultIcon" % prog)
        ok(icon in icons[0], "%s 的 DefaultIcon 应指向 %s" % (prog, icon))
        ok("{app}" in icons[0], "%s 的 DefaultIcon 应位于 {app}\\ 下" % prog)
        cmds = [l for l in rows if r"shell\open\command" in l]
        eq(len(cmds), 1, "%s 应恰好 1 条 shell\\open\\command" % prog)
        ok("{#MyAppExeName}" in cmds[0],
           "%s 的打开命令应指向 {#MyAppExeName}" % prog)
    # SupportedTypes 应为 26 项且无条件写入
    # （2026-12 媒体批次：新增 .heic / .heif 两个 HEIF 扩展名，24 -> 26；
    #  安装器只把它们写进 SupportedTypes（「打开方式」可见），不写任何默认值。）
    supported = []
    for line in _iss_section("Registry").splitlines():
        if not line.strip().startswith("Root:"):
            continue
        m = re.search(r'Subkey:\s*"([^"]+)"', line)
        if not m or not m.group(1).endswith("SupportedTypes"):
            continue
        supported.append(m.group(1))
        ok("Tasks:" not in line,
           "SupportedTypes 行不应绑定 Tasks: %s" % line[:80])
    eq(len(supported), 26, "SupportedTypes 应有 26 项，实际 %d" % len(supported))
    for ext in (".heic", ".heif"):
        ok(('ValueName: "%s"' % ext) in _iss_section("Registry"),
           "SupportedTypes 应包含 %s 的可见性条目" % ext)
    for line in supported:
        ok("Applications" in line, "SupportedTypes 应挂在 Applications\\view.exe 下")


def d04_apply_selected_associations():
    iss = _iss()
    m = re.search(r"procedure CurStepChanged.*?\nend;", iss, re.S)
    ok(m is not None, "应有 CurStepChanged")
    body = m.group(0)
    ok("ApplySelectedAssociations;" in body,
       "ssPostInstall 应调用 ApplySelectedAssociations")
    ok("SHChangeNotify($08000000, $2000, 0, 0);" in body,
       "ssPostInstall 应调用一次 SHChangeNotify")
    ok("ChangesAssociations=yes" in iss,
       "ChangesAssociations=yes 应保留（卸载时刷新外壳）")

    fn = re.search(r"procedure ApplySelectedAssociations.*?\nend;", iss, re.S)
    ok(fn is not None, "应保留 ApplySelectedAssociations")
    fn = fn.group(0)
    exts = re.findall(r"Exts\.Add\('(\.\w+)'\)", fn)
    eq(len(exts), 7, "循环范围应恰为 7 个扩展名，实际 %r" % (exts,))
    eq(set(exts), set(fa.ASSOCIATION_EXTENSIONS),
       "循环范围应与 ASSOCIATION_EXTENSIONS 一致，实际 %r" % (exts,))
    for ext in fa.IMAGE_EXTENSIONS:
        ok(ext not in exts, "循环范围不得含图片扩展名 %s" % ext)
    ok("if WizardIsTaskSelected(TaskName) then" in fn, "应有勾选判定")
    ok(re.search(r"if WizardIsTaskSelected\(TaskName\) then\s*\n\s*begin\s*\n"
                 r"\s*RegDeleteKeyIncludingSubkeys\(HKCU, UserChoiceKeyOfExt\(Ext\)\)",
                 fn) is not None,
       "勾选分支应删除 HKCU UserChoice 让 HKCR 生效")
    ok("RegQueryStringValue(HKCR, Ext, '', CurrentValue)" in fn,
       "未勾选分支应读取 HKCR 默认值")
    ok("Uppercase(CurrentValue) = Uppercase(ProgId)" in fn,
       "未勾选分支应比对默认值是否属本产品")
    ok("RegDeleteValue(HKCR, Ext, '')" in fn,
       "未勾选且默认值属本产品时才清除")
    ok("UserChoiceProgIdOfExt(Ext)" in fn
       and "Uppercase(UserProgId) = Uppercase(ProgId)" in fn,
       "未勾选分支 UserChoice 只在属本产品时清除")

    # 三个映射函数必须收敛到 7 个扩展名 / 4 个任务 / 4 个 ProgID
    task_fn = re.search(r"function AssocTaskOfExt.*?\nend;", iss, re.S).group(0)
    for ext in fa.ASSOCIATION_EXTENSIONS:
        ok("'%s'" % ext in task_fn, "AssocTaskOfExt 应覆盖 %s" % ext)
    ok("assoc_image" not in task_fn and "assoc_png" not in task_fn,
       "AssocTaskOfExt 不应含图片任务")
    prog_fn = re.search(r"function AssocProgIdOfExt.*?\nend;", iss, re.S).group(0)
    ok("{#MyAppName}.Image" not in prog_fn,
       "AssocProgIdOfExt 不应含 Image ProgID")
    for prog in ("PDF", "MD", "Text", "Web"):
        ok("{#MyAppName}.%s" % prog in prog_fn,
           "AssocProgIdOfExt 应含 %s" % prog)

    # 卸载清理：4 个分组 ProgID + 旧 Image/通用 ProgID + 应用级 + 协议 + 7 个 OpenWithProgIDs
    uninst = re.search(r"procedure InitializeUninstaller.*?\nend;", iss, re.S)
    ok(uninst is not None, "应有 InitializeUninstaller")
    uninst = uninst.group(0)
    for token in ("LakeView.Document", "Lake View.PDF", "Lake View.MD",
                  "Lake View.Text", "Lake View.Web", "Lake View.Image",
                  "lakeview"):
        ok(token in uninst, "卸载应清理 %s" % token)
    ok("Applications\\{#MyAppExeName}" in uninst,
       "卸载应清理 Applications\\view.exe")
    for ext in fa.ASSOCIATION_EXTENSIONS:
        ok("'%s\\OpenWithProgIDs'" % ext in uninst,
           "卸载应清理 %s 的 OpenWithProgIDs 值" % ext)


def d05_registry_cmd_and_protocol_removed():
    """自定义 URL 协议已于 2026-12 移除：注册行 0 条，AUMID 保持一致。"""
    iss = _iss()
    # open command：5 个分组 ProgID（PDF/MD/Text/Web/Image）+ Applications\view.exe
    #   + ActivatableClasses\Class\lakeview.viewer.1（「Windows 默认应用」页要靠它
    #     才能列出本程序，2026-12-12 新增）
    # = 7 条（协议那 1 条已随协议移除而删除）
    cmd_lines = [l for l in iss.splitlines()
                 if "shell\\open\\command" in l and l.strip().startswith("Root:")]
    eq(len(cmd_lines), 7,
       "应有 7 条 open command（5 组 + 应用级 + ActivatableClasses，"
       "协议已移除），实际 %d" % len(cmd_lines))
    ok(any("ActivatableClasses" in l for l in cmd_lines),
       "open command 里应有一条 ActivatableClasses\\Class\\<AUMID>")
    for line in cmd_lines:
        ok("%1" in line, "open command 整行应带 %%1: %s" % line[:80])
    # 协议注册行必须为 0（卸载段的 1 条删除不算注册）
    reg_lines = [l for l in iss.splitlines() if l.strip().startswith("Root:")
                 and "Software\\Classes\\lakeview\"" in l]
    eq(reg_lines, [], "lakeview 协议注册行应为 0，实际 %r" % (reg_lines,))
    uninst = re.search(r"procedure InitializeUninstaller.*?\nend;", iss, re.S)
    ok(uninst is not None, "应有 InitializeUninstaller")
    eq(uninst.group(0).count("'Software\\Classes\\lakeview'"), 1,
       "卸载段应仍保留 1 条 lakeview 残留键清理")
    # AUMID 相关注册行数不变（7 条：应用级 1 + 主程序 4 + 放映 2）
    aumid_lines = [l for l in iss.splitlines() if l.strip().startswith("Root:")
                   and "AppUserModelId" in l]
    eq(len(aumid_lines), 6, "AppUserModelId 注册行应为 6 条")
    eq(len([l for l in iss.splitlines() if l.strip().startswith("Root:")
            and "AppUserModelID" in l]), 1,
       "应用级 AppUserModelID 值行应为 1 条")


# ───────────────────────────── E. lakeview:// 入口解析 ─────────────────────────────
def e01_protocol_parse_removed():
    """协议解析入口已删除；取而代之的是内部参数 --relaunch-wait 的剥离。"""
    import viewer
    ok(not hasattr(viewer, "_parse_lakeview_uri"),
       "viewer 不应再有 _parse_lakeview_uri（协议已移除）")
    pdf = os.path.join(_TMP, "doc.pdf")
    with open(pdf, "wb") as fh:
        fh.write(b"x")
    pid, rest = viewer._strip_relaunch_wait([pdf, "--relaunch-wait", "999"])
    eq(pid, 999, "--relaunch-wait pid 解析")
    eq(rest, [pdf], "剩余参数只应保留文件路径")


def main():
    global _LOG
    app = QApplication([])  # noqa: F841 - 保持引用
    # 编译日志是既有快照；缺失时退化为空串（不再因缺文件整体崩溃）
    _log_path = os.path.join(ROOT, "setup", "iscc_engineer_format_gates.log")
    _LOG = (open(_log_path, "r", encoding="utf-8", errors="ignore").read()
            if os.path.exists(_log_path) else "")

    print("=" * 72)
    print("QA 独立复核：格式门控 / 同文件夹移除 / 缩略图移除 / 安装脚本")
    print("=" * 72)

    # A
    run("A01_construction_state", a01_construction)
    run("A02_pdf_sidebar", a02_pdf)
    run("A03_image_sidebar", a03_image)
    for kind in ("markdown", "text", "html"):
        run("A04_%s_no_sidebar" % kind, _disallowed_case(kind))
    run("A05_no_file_no_sidebar", a04_no_file)
    run("A06_tab_switch_gate", a05_tab_switch)
    run("A07_start_page_return_gate", a06_start_page_return)
    run("A08_orientation_restore_gate", a07_orientation_restore_gate)
    run("A09_slideshow_restore_gate", a08_slideshow_restore_gate)
    run("A10_menu_pdf_only", a09_menu_pdf_only)

    # B
    run("B01_no_folder_list_func", b01_no_folder_list_func)
    run("B02_sentinel_minus2_no_open", b02_sentinel_minus2)
    run("B03_image_reject_non_image", b03_image_reject_non_image)
    run("B04_image_only_lists_images", b04_image_accept_image_only_lists_images)
    run("B05_set_show_folder_reject", b05_set_show_folder_reject_non_image)

    # C
    run("C01_no_thumb_symbols", c01_no_thumb_symbols)
    run("C02_no_worker_attr", c02_no_worker_attr)
    run("C03_recent_url_links_no_thumbnail", c03_recent_url_links_no_thumbnail)

    # D
    run("D01_four_assoc_tasks", d01_four_assoc_tasks)
    run("D02_no_forced_task_checks", d02_no_forced_task_checks)
    run("D03_registry_only_four_groups", d03_registry_only_four_groups)
    run("D04_apply_selected_associations", d04_apply_selected_associations)
    run("D05_registry_cmd_and_protocol_removed",
        d05_registry_cmd_and_protocol_removed)

    # E
    run("E01_protocol_parse_removed", e01_protocol_parse_removed)

    shutil.rmtree(_TMP, ignore_errors=True)
    total = len(_RESULTS)
    passed = sum(1 for _, good, _ in _RESULTS if good)
    print("=" * 72)
    print("结果: %d/%d PASS" % (passed, total))
    if passed != total:
        print("失败用例:")
        for name, good, detail in _RESULTS:
            if not good:
                print("  - %s : %s" % (name, detail))
    print("=" * 72)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
