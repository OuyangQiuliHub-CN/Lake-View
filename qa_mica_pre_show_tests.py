# -*- coding: utf-8 -*-
"""QA — 云母「show 前预置 alpha 表面」落地验证（offscreen，零系统变更）。

背景：真机探针 V5 定案——``WA_TranslucentBackground`` 必须在 ``show()``
**之前**设置（Qt 只在创建原生窗口时把 alpha 表面交给 DWM），而
``DwmSetWindowAttribute(38, 2)`` + ``DwmExtendFrameIntoClientArea(-1)`` 必须在
show **之后**写。本套件验证产品代码已按两段式落地，且**任何失败路径都不会
留下「translucent=True 但没有云母」的黑窗**。

覆盖：
  P1  启动路径：``_prepare_mica_surface()`` 在 ``show()`` 之前被调用
  P2  ``_apply_mica_styles()`` **不再**设置 ``WA_TranslucentBackground``
  P3  ``apply`` 返回 False → 走 ``_rollback_mica_surface()`` 且最终 translucent=False
  P4  ``_recreate_for_mica(True/False)`` 往返：geometry/windowState 不变、
      translucent 状态正确、窗口级 AUMID 重新设置
  P5  ``--slideshow`` 模式：不预置表面、不挂云母
  P6  薄纱 alpha 已降到 120（菜单栏 / 状态栏 / 侧栏样式表）

安全约定：``QT_QPA_PLATFORM=offscreen``；真实 ``AppConfig`` 但落盘路径改到临时
目录；云母模块与 ``dwmapi`` 全部走内存假件；不写注册表、不碰 ``~/.lake_view``。

运行：
    QT_QPA_PLATFORM=offscreen \\
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \\
        qa_mica_pre_show_tests.py
"""

import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import QApplication, Qt  # noqa: E402
import gui.lake_view as lv  # noqa: E402
import utils.config as ucfg  # noqa: E402
from utils.gpu_caps import GpuCaps  # noqa: E402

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


def make_temp_config(gpu_on=True):
    """真实 AppConfig，但落盘路径改到临时目录（测试后整目录丢弃）。"""
    tmp = tempfile.mkdtemp(prefix="lakeview_mica_pre_")
    TEMP_DIRS.append(tmp)
    cfg = ucfg.AppConfig()
    cfg.config_dir = tmp
    cfg.config_file = os.path.join(tmp, "config.json")
    try:
        cfg.set_gpu_acceleration(bool(gpu_on))
    except Exception:  # noqa: BLE001 - 老版本可能没有该 setter
        pass
    return cfg


def caps(mica_ok=True, build=22621):
    return GpuCaps(platform_ok=True, win_build=build,
                   win11=bool(build >= 22000), d3d11_feature_level=0xB100,
                   d3d11_ok=True, dx12_ok=True, mica_ok=bool(mica_ok),
                   adapter_name="测试显卡", reason="测试快照")


def make_viewer(config=None, defer_show=True):
    cfg = config or make_temp_config()
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: cfg
    try:
        viewer = lv.LakeViewViewer(defer_show=defer_show)
    finally:
        ucfg.AppConfig = saved
    viewer.config = cfg
    viewer._settings_dialog = None
    viewer.resize(900, 640)
    return viewer


# ── 内存假云母模块（绝不调真实 dwmapi）──


class FakeBackdrop:
    def __init__(self, ok=True):
        self.calls = []
        self.applied = False
        self.last_error = ""
        self._ok = bool(ok)

    def apply(self, hwnd, dark=True, backdrop=2):
        # 产品 1.6.0 起传 backdrop=3（Acrylic）；假对象接受该参数保持兼容。
        self.calls.append(("apply", int(hwnd), bool(dark)))
        if self._ok:
            self.applied = True
        return self._ok

    def remove(self, hwnd=None):
        self.calls.append(("remove",))
        self.applied = False
        return True


def fake_mica_module(ok=True):
    return type("FakeMicaModule", (), {
        "MicaBackdrop": (lambda: FakeBackdrop(ok)),
    })


def translucent(viewer):
    return bool(viewer.testAttribute(
        Qt.WidgetAttribute.WA_TranslucentBackground))


# ══════════════════════ P1 启动路径的时序 ══════════════════════


def test_p1_prepare_before_show():
    """``_prepare_mica_surface()`` 必须发生在 ``show()`` 之前。"""
    events = []

    class RecordingViewer(lv.LakeViewViewer):
        def _mica_eligible_pre_show(self):     # 强制具备预置条件
            return True

        def _prepare_mica_surface(self):
            events.append("prepare")
            return super()._prepare_mica_surface()

        def show(self):
            events.append("show")
            super().show()

        def _apply_mica_after_show(self, caps=None, gpu_enabled=True):
            events.append("after_show")
            return True

    cfg = make_temp_config()
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: cfg
    try:
        viewer = RecordingViewer(defer_show=False)
    finally:
        ucfg.AppConfig = saved
    pump(60)
    try:
        check("P1a 启动路径确实调用了 _prepare_mica_surface",
              "prepare" in events, str(events))
        check("P1b prepare 在 show 之前",
              "prepare" in events and "show" in events
              and events.index("prepare") < events.index("show"), str(events))
        check("P1c 表面已标记就绪", viewer._mica_surface_prepared is True)
        check("P1d show 后 translucent=True", translucent(viewer) is True)
        check("P1e showEvent 里挂了 DWM（after_show 被调用）",
              "after_show" in events, str(events))
        check("P1f centralWidget 透明样式已生效",
              "transparent" in (viewer.centralWidget().styleSheet() or ""),
              viewer.centralWidget().styleSheet())
    finally:
        viewer.close()


# ══════════════════════ P2 _apply_mica_styles 不再设 translucent ══════════════════════


def test_p2_styles_do_not_set_translucent():
    calls = []

    class AttributeSpy(lv.LakeViewViewer):
        def setAttribute(self, attribute, on=True):
            calls.append((attribute, bool(on)))
            return super().setAttribute(attribute, on)

    cfg = make_temp_config()
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: cfg
    try:
        viewer = AttributeSpy(defer_show=True)
    finally:
        ucfg.AppConfig = saved
    viewer.config = cfg
    try:
        calls.clear()
        viewer._apply_mica_styles(True)
        hit = [c for c in calls
               if c[0] == Qt.WidgetAttribute.WA_TranslucentBackground]
        check("P2a _apply_mica_styles 不再设置 WA_TranslucentBackground",
              hit == [], str(hit))
        check("P2b 备份字典仍记录 translucent 基线",
              "translucent" in viewer._mica_style_backup,
              str(sorted(viewer._mica_style_backup)))
        veins = viewer.menuBar().styleSheet() or ""
        # 说明：_apply_mica_styles 末尾会调 _apply_side_panel_theme(force=True)，
        # 后者按**当前系统主题**重刷薄纱配色，因此这里只断言「有 70 alpha、
        # 没有 170」，不锁死明暗（明暗由系统主题决定，P6 单独验两套色）。
        # 1.6.0 起薄纱由 120 降到 70 以便 Acrylic 材质纹理透出。
        check("P2c 薄纱已写入菜单栏且 alpha=70",
              ("rgba(32,32,32,70)" in veins
               or "rgba(248,248,248,70)" in veins)
              and "170" not in veins, veins)
        check("P2d 侧栏标记为云母生效", viewer._gpu_mica_active is True)
    finally:
        viewer.close()


# ══════════════════════ P3 失败必须回滚（防黑窗）══════════════════════


def test_p3_failure_rolls_back():
    viewer = make_viewer()
    # ⚠️ 必须先 show：1.6.0 起「窗口尚未真正显示」时**不写 DWM 属性**
    # （否则 int(winId()) 会强制创建 HWND，打断启动画面 → 主窗口的过渡动画，
    #  表现为窗口动画消失）。判据用 windowHandle()（show 之前为 None）。
    viewer.show()
    APP.processEvents()
    rolled = []
    original = viewer._rollback_mica_surface

    def spy_rollback():
        rolled.append(1)
        return original()

    viewer._rollback_mica_surface = spy_rollback
    viewer._prepare_mica_surface()
    check("P3a 预置后 translucent=True（前置条件）", translucent(viewer) is True)
    viewer._last_gpu_caps = caps(mica_ok=True)
    viewer._apply_mica_backdrop = lambda *a, **k: False      # 模拟 DWM 写失败
    try:
        ok = viewer._apply_mica_after_show()
        check("P3b 失败时返回 False", ok is False)
        check("P3c 走了 _rollback_mica_surface", bool(rolled), str(rolled))
        check("P3d 最终 translucent=False（绝不黑窗）",
              translucent(viewer) is False)
        check("P3e 表面状态已复位",
              viewer._mica_surface_prepared is False
              and viewer._mica_surface_backup == {},
              str(viewer._mica_surface_backup))
        check("P3f autoFillBackground 已恢复 True",
              viewer.autoFillBackground() is True)
        check("P3g centralWidget 样式已清空",
              not (viewer.centralWidget().styleSheet() or ""))
    finally:
        viewer.close()


# ══════════════════════ P4 运行时往返 ══════════════════════


def test_p4_recreate_roundtrip():
    viewer = make_viewer()
    viewer.show()
    pump(40)
    viewer._mica_module = lambda: fake_mica_module(True)
    aumid = []
    viewer._apply_window_aumid = lambda: aumid.append(1)
    geometry = viewer.geometry()
    state = viewer.windowState()
    try:
        ok = viewer._recreate_for_mica(True, caps=caps(mica_ok=True))
        check("P4a 打开返回 True 且云母生效",
              ok is True and viewer._gpu_mica_active is True,
              "ok=%r active=%r" % (ok, viewer._gpu_mica_active))
        check("P4b translucent=True", translucent(viewer) is True)
        check("P4c geometry 未变", viewer.geometry() == geometry,
              "%r -> %r" % (geometry, viewer.geometry()))
        check("P4d windowState 未变", viewer.windowState() == state,
              "%r -> %r" % (state, viewer.windowState()))
        check("P4e AUMID 已重新设置（spy）", bool(aumid), str(aumid))
        check("P4f apply 收到真实 hwnd",
              viewer._mica_backdrop is not None
              and viewer._mica_backdrop.calls
              and viewer._mica_backdrop.calls[0][0] == "apply",
              str(getattr(viewer._mica_backdrop, "calls", None)))

        off = viewer._recreate_for_mica(False)
        check("P4g 关闭返回 False 且云母下线",
              off is False and viewer._gpu_mica_active is False)
        check("P4h 关闭后 translucent=False", translucent(viewer) is False)
        check("P4i 关闭后 geometry 仍未变", viewer.geometry() == geometry,
              "%r -> %r" % (geometry, viewer.geometry()))
        check("P4j 样式备份已清空",
              viewer._mica_style_backup in ({}, None))
        check("P4k 表面备份已清空", viewer._mica_surface_backup == {})
        check("P4l 往返后仍可见", viewer.isVisible() is True)
        check("P4m remove 已调用",
              viewer._mica_backdrop is None
              or ("remove",) in viewer._mica_backdrop.calls,
              str(getattr(viewer._mica_backdrop, "calls", None)))
    finally:
        viewer.close()


# ══════════════════════ P5 放映模式 ══════════════════════


def test_p5_slideshow_skipped():
    viewer = make_viewer()
    viewer._slideshow_mode = True
    viewer._mica_module = lambda: fake_mica_module(True)
    called = []
    original_prepare = viewer._prepare_mica_surface
    viewer._prepare_mica_surface = lambda: (called.append(1)
                                            or original_prepare())
    try:
        eligible = viewer._mica_eligible_pre_show()
        prepared = viewer._prepare_mica_surface_if_eligible()
        ok = viewer._recreate_for_mica(True, caps=caps(mica_ok=True))
        check("P5a 放映模式不具备预置资格", eligible is False)
        check("P5b 放映模式不预置表面", prepared is False and not called,
              str(called))
        check("P5c 放映模式不启用云母", ok is False)
        check("P5d translucent 保持 False（不透明）",
              translucent(viewer) is False)
        check("P5e 云母标记未置真", viewer._gpu_mica_active is False)
    finally:
        viewer.close()


# ══════════════════════ P6 薄纱 alpha == 120 ══════════════════════


def test_p6_veil_alpha_120():
    viewer = make_viewer()
    try:
        viewer._apply_mica_veil(True)
        menubar = viewer.menuBar().styleSheet() or ""
        status = (viewer.status_bar.styleSheet() if viewer.status_bar else "")
        check("P6a 深色薄纱 alpha=70", "rgba(32,32,32,70)" in menubar,
              menubar)
        check("P6b 状态栏 alpha=70", "rgba(32,32,32,70)" in status, status)
        check("P6c 不再出现 170", "170" not in menubar, menubar)
        viewer._apply_mica_veil(False)
        check("P6d 浅色薄纱 alpha=70",
              "rgba(248,248,248,70)" in (viewer.menuBar().styleSheet() or ""),
              viewer.menuBar().styleSheet())
        nav_css, list_css = lv._build_side_panel_stylesheet(True, True)
        check("P6e 侧栏深色 alpha=70", "rgba(32,32,32,70)" in nav_css,
              nav_css)
        nav_css2, _ = lv._build_side_panel_stylesheet(False, True)
        check("P6f 侧栏浅色 alpha=70", "rgba(248,248,248,70)" in nav_css2,
              nav_css2)
        opaque, _ = lv._build_side_panel_stylesheet(True, False)
        check("P6g 非云母路径仍是不透明实色", "#2b2b2b" in opaque, opaque)
    finally:
        viewer.close()


def main():
    global APP
    APP = QApplication.instance() or QApplication(sys.argv)
    print("=" * 74)
    print("云母 show 前预置表面 —— 落地验证（offscreen）")
    print("=" * 74)
    for fn in (test_p1_prepare_before_show,
               test_p2_styles_do_not_set_translucent,
               test_p3_failure_rolls_back,
               test_p4_recreate_roundtrip,
               test_p5_slideshow_skipped,
               test_p6_veil_alpha_120):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback
            check("%s 抛出异常" % fn.__name__, False, repr(exc))
            traceback.print_exc()
    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    total = len(_RESULTS)
    print("\n===== mica pre-show：%d/%d PASS =====" % (passed, total))
    print("[info] 临时配置目录（未删除，位于系统 temp）：%s" % TEMP_DIRS)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
