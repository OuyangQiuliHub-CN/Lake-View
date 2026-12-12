# -*- coding: utf-8 -*-
"""QA — 开始页主题联动（任务 3.3）离线验证。

验证链路：主窗口主题刷新入口 ``_apply_side_panel_theme`` → 每个 tab 的
``start_page.apply_theme(dark)`` → 「最近打开」条目 / 标题 / 空态文案配色。

**隔离**：offscreen；真实 AppConfig 但落盘路径改到临时目录；``lv._is_dark_mode``
用打桩函数控制深浅色（不依赖系统设置）。

覆盖：
  T1 开始页根控件 objectName == start_page_root（云母样式选择器依赖它）
  T2 浅色：条目 #2b2b2b / 标题 #1c1c1c
  T3 切深色后（走主窗口真实刷新入口）：条目 #dcdcdc / 标题 #f0f0f0
  T4 切回浅色后恢复 #2b2b2b（不会残留深色配色）
  T5 空态文案也跟随主题（无最近文件时）

运行：
    QT_QPA_PLATFORM=offscreen python qa_start_page_theme_wiring_tests.py
"""

import os
import sys
import tempfile
import time
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import QApplication  # noqa: E402
import gui.lake_view as lv  # noqa: E402
import utils.config as ucfg  # noqa: E402

_RESULTS = []
APP = None
TEMP_DIRS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


def pump(ms=40):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.004)
    APP.processEvents()


def make_config_with_recent():
    tmp = tempfile.mkdtemp(prefix="qa_start_theme_")
    TEMP_DIRS.append(tmp)
    cfg = ucfg.AppConfig()
    cfg.config_dir = tmp
    cfg.config_file = os.path.join(tmp, "config.json")
    for name in ("季度报告.pdf", "会议纪要.txt"):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x")
        cfg.add_recent_file(path)
    return cfg


def make_viewer(cfg):
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: cfg
    try:
        viewer = lv.LakeViewViewer(defer_show=True)
    finally:
        ucfg.AppConfig = saved
    viewer.config = cfg
    viewer.resize(1000, 700)
    viewer.show()
    pump(60)
    return viewer


def first_start_page(viewer):
    for _idx, data in viewer.tabs.items():
        page = data.get("start_page")
        if page is not None:
            return page
    return None


def test_t1_to_t4():
    viewer = make_viewer(make_config_with_recent())
    saved_is_dark = lv._is_dark_mode
    saved_cache = lv._CURRENT_DARK_MODE
    try:
        page = first_start_page(viewer)
        if page is None:
            print("    (skip: 未找到开始页)")
            return
        page.refresh_recent()
        check("T1 开始页 objectName 为 start_page_root",
              page.objectName() == "start_page_root", page.objectName())
        # 强制浅色
        lv._is_dark_mode = lambda: False
        lv._CURRENT_DARK_MODE = None
        viewer._apply_side_panel_theme(force=True)
        pump(30)
        links = page._recent_links
        check("T2a 浅色：条目文字 #2b2b2b",
              bool(links) and all("#2b2b2b" in b.styleSheet()
                                  for _p, b in links),
              links[0][1].styleSheet() if links else "(无条目)")
        check("T2b 浅色：标题深字",
              "#1c1c1c" in page._title_label.styleSheet(),
              page._title_label.styleSheet())
        # 切深色：走主窗口真实刷新入口（不是直接调 apply_theme）
        lv._is_dark_mode = lambda: True
        lv._CURRENT_DARK_MODE = None
        viewer._apply_side_panel_theme()
        pump(30)
        links = page._recent_links
        check("T3a 深色：条目文字 #dcdcdc",
              bool(links) and all("#dcdcdc" in b.styleSheet()
                                  for _p, b in links),
              links[0][1].styleSheet() if links else "(无条目)")
        check("T3b 深色：标题浅字",
              "#f0f0f0" in page._title_label.styleSheet(),
              page._title_label.styleSheet())
        check("T3c 深色：is_dark 标记为 True", page.is_dark is True)
        # 切回浅色
        lv._is_dark_mode = lambda: False
        lv._CURRENT_DARK_MODE = None
        viewer._apply_side_panel_theme()
        pump(30)
        check("T4 切回浅色后条目恢复 #2b2b2b",
              all("#2b2b2b" in b.styleSheet() for _p, b in
                  page._recent_links))
    finally:
        lv._is_dark_mode = saved_is_dark
        lv._CURRENT_DARK_MODE = saved_cache
        viewer.close()


def test_t5_empty_placeholder():
    viewer = make_viewer(make_config_with_recent())
    saved_is_dark = lv._is_dark_mode
    saved_cache = lv._CURRENT_DARK_MODE
    try:
        page = first_start_page(viewer)
        if page is None:
            return
        # 清空最近文件 → 出现空态文案
        viewer.config.clear_recent_files() if hasattr(
            viewer.config, "clear_recent_files") else None
        viewer.config._config["recent_files"] = []
        page.refresh_recent()
        pump(20)
        check("T5a 空态文案存在", page._empty_label is not None)
        lv._is_dark_mode = lambda: True
        lv._CURRENT_DARK_MODE = None
        viewer._apply_side_panel_theme(force=True)
        pump(20)
        check("T5b 深色空态文案 #8a8a8a",
              page._empty_label is not None
              and "#8a8a8a" in page._empty_label.styleSheet(),
              page._empty_label.styleSheet() if page._empty_label else "-")
    finally:
        lv._is_dark_mode = saved_is_dark
        lv._CURRENT_DARK_MODE = saved_cache
        viewer.close()


def main():
    global APP
    APP = QApplication.instance() or QApplication([])
    APP.setQuitOnLastWindowClosed(False)
    for fn in (test_t1_to_t4, test_t5_empty_placeholder):
        try:
            fn()
        except Exception:
            print("FAIL  %s 抛出异常" % fn.__name__)
            traceback.print_exc()
            _RESULTS.append((fn.__name__, False, "异常"))
        pump(20)
    total = len(_RESULTS)
    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print("\n===== 开始页主题联动：%d/%d PASS =====" % (passed, total))
    if TEMP_DIRS:
        print("[info] 临时配置目录（未删除）：%r" % (TEMP_DIRS,))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
