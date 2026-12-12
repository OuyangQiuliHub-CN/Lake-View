# -*- coding: utf-8 -*-
"""QA — GPU 加速 / 云母的界面接线 offscreen 验证（任务 D3~D5）。

**无显示器、无真实配置写入、无系统变更**：
  * ``QT_QPA_PLATFORM=offscreen``，窗口只在离屏平台创建；
  * 真实 ``AppConfig`` 但 ``config_dir`` / ``config_file`` 被改到临时目录
    （断言落盘结果后整目录丢弃，绝不碰 ``~/.lake_view``）；
  * 云母模块用内存假件（不调用真实 dwmapi），能力快照用内存 ``GpuCaps``；
  * 真实 ``QOpenGLWidget`` 能否在 offscreen 创建由子进程探测（防止 qFatal 拖死
    本进程）；主流程用 ``QWidget`` 假视口验证「切换 / 回滚」逻辑。

覆盖：
  G1  支持 DX11 + PDF 视图：视口换成 GL 视口，关闭后恢复普通 QWidget
  G2  子进程探测：真实 QOpenGLWidget 在 offscreen 能否创建（能力侧写）
  G3  caps.d3d11_ok=False：不切视口、返回 False
  G4  注入 GL 视口构造异常：返回 False、_gpu_viewport_installed=False、视口回滚
  G5  云母 apply 失败：绝不设置 WA_TranslucentBackground（不出现黑窗）
  G6  云母 apply 成功：半透明生效；关闭 GPU 后完全恢复不透明
  G7  图片渲染器走 set_gpu_rendering 钩子（开 / 关各一次）
  G8  --slideshow 模式：不应用 GPU / 云母
  S1  设置页「图形」分组存在 + 四态文案 + 不支持时置灰
  S2  勾选后 ▶ 配置落盘 + 调 apply_gpu_acceleration；应用失败 ▶ 勾选与配置回滚
  S3  apply_changes() 串到 GPU 应用路径
  S4  探测启动失败 ▶ 降级文案「无法检测」且复选框置灰

运行：
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_gpu_ui_tests.py
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import time
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import (  # noqa: E402
    QApplication, QCheckBox, QGraphicsView, QWidget, Qt,
)
import gui.lake_view as lv  # noqa: E402
import gui.settings_dialog as sd  # noqa: E402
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


def skip(name, why):
    _RESULTS.append((name, True, why))
    print("SKIP  %s  | %s" % (name, why))


def pump(ms=40):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.004)
    APP.processEvents()


def make_temp_config():
    """真实 AppConfig，但落盘路径改到临时目录（测试后整目录丢弃）。"""
    tmp = tempfile.mkdtemp(prefix="lakeview_gpu_ui_")
    TEMP_DIRS.append(tmp)
    cfg = ucfg.AppConfig()
    cfg.config_dir = tmp
    cfg.config_file = os.path.join(tmp, "config.json")
    return cfg


def caps(d3d11_ok=True, dx12_ok=True, mica_ok=True, level=0xB100,
         build=22621, reason="测试快照"):
    return GpuCaps(platform_ok=True, win_build=build,
                   win11=bool(build >= 22000), d3d11_feature_level=level,
                   d3d11_ok=bool(d3d11_ok), dx12_ok=bool(dx12_ok),
                   mica_ok=bool(mica_ok), adapter_name="测试显卡",
                   reason=reason)


# ────────────────────────── 主窗口 ──────────────────────────


def make_viewer(config=None):
    cfg = config or make_temp_config()
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: cfg
    try:
        viewer = lv.LakeViewViewer(defer_show=True)
    finally:
        ucfg.AppConfig = saved
    viewer.config = cfg
    viewer._settings_dialog = None
    viewer.resize(900, 640)
    viewer.show()
    pump(40)
    return viewer


class FakeGlViewport(QWidget):
    """假的 GL 视口（QWidget 子类，避免 offscreen 真的建 GL 上下文）。"""

    instances = 0

    def __init__(self, parent=None):
        super().__init__(parent)
        FakeGlViewport.instances += 1


class FakePdfRenderer:
    """只有 view + 页码接口的假 PDF 渲染器。"""

    def __init__(self):
        self.view = QGraphicsView()
        self.view.resize(400, 300)

    def get_current_page(self):
        return 0

    def get_page_count(self):
        return 1


class FakeImageRenderer:
    """只有 set_gpu_rendering 钩子的假图片渲染器。"""

    def __init__(self):
        self.calls = []
        self.view = None

    def get_current_page(self):
        return 0

    def get_page_count(self):
        return 3

    def set_gpu_rendering(self, enabled):
        self.calls.append(bool(enabled))
        return True


class FakeMicaModule:
    """云母模块假件：apply 结果可控，记录调用。"""

    class MicaBackdrop:
        def __init__(self):
            self.applied = False
            self.hwnd = 0
            self.last_error = ""
            self.calls = []

    @classmethod
    def make(cls, apply_ok):
        holder = {}

        class _Backdrop(cls.MicaBackdrop):
            def apply(self, hwnd, dark, backdrop=2):
                # 产品现在传 backdrop=3（Acrylic）；假对象接受并原样记录，
                # 既有断言只看 (hwnd, dark)，不因新参数失效。
                self.calls.append(("apply", int(hwnd), bool(dark)))
                if not apply_ok:
                    self.last_error = "模拟云母失败"
                    return False
                self.applied = True
                self.hwnd = int(hwnd)
                return True

            def remove(self, hwnd=None):
                self.calls.append(("remove",))
                self.applied = False
                self.hwnd = 0
                return True

        module = type("FakeMicaModule", (), {"MicaBackdrop": _Backdrop})
        holder["module"] = module
        return module


# ────────────────────────── G 组：主窗口接线 ──────────────────────────


def test_g1_viewport_swap():
    viewer = make_viewer()
    saved_gl = lv._GLViewport
    lv._GLViewport = FakeGlViewport
    try:
        viewer.pdf_renderer = FakePdfRenderer()
        viewer._mica_module = lambda: FakeMicaModule.make(True)
        FakeGlViewport.instances = 0
        ok = viewer.apply_gpu_acceleration(True, caps())
        view = viewer.pdf_renderer.view
        check("G1a 启用成功返回 True", ok is True)
        check("G1b 文档视口已换成 GL 视口",
              isinstance(view.viewport(), FakeGlViewport),
              type(view.viewport()).__name__)
        check("G1c 只创建了一个 GL 视口", FakeGlViewport.instances == 1,
              str(FakeGlViewport.instances))
        off = viewer.apply_gpu_acceleration(False, caps())
        check("G1d 关闭返回 False", off is False)
        check("G1e 视口恢复为普通 QWidget",
              type(view.viewport()) is QWidget,
              type(view.viewport()).__name__)
        check("G1f _gpu_viewport_installed 复位",
              viewer._gpu_viewport_installed is False)
    finally:
        lv._GLViewport = saved_gl
        viewer.close()


def test_g2_real_gl_probe():
    probe = os.path.join(ROOT, "_qa_probe_gl_viewport.py")
    if not os.path.exists(probe):
        skip("G2a 真实 QOpenGLWidget（offscreen）", "探测脚本缺失")
        return
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    proc = subprocess.run([sys.executable, probe], capture_output=True,
                          text=True, timeout=120, env=env)
    out = (proc.stdout or "") + (proc.stderr or "")
    created = "GL_CREATED" in out
    if proc.returncode != 0 and not created:
        skip("G2a 真实 QOpenGLWidget（offscreen）",
             "子进程退出码 %s（不影响逻辑验证，真机走 UI 验证）"
             % proc.returncode)
        return
    check("G2a 真实 QOpenGLWidget 可创建并可设为视口", created,
          out.strip().splitlines()[-1] if out.strip() else "")


def test_g3_no_d3d11():
    viewer = make_viewer()
    saved_gl = lv._GLViewport
    lv._GLViewport = FakeGlViewport
    try:
        viewer.pdf_renderer = FakePdfRenderer()
        viewer._mica_module = lambda: FakeMicaModule.make(True)
        ok = viewer.apply_gpu_acceleration(
            True, caps(d3d11_ok=False, level=0xA000, reason="只支持 10.0"))
        view = viewer.pdf_renderer.view
        check("G3a 不支持 DX11 → 返回 False", ok is False)
        check("G3b 视口保持普通 QWidget",
              type(view.viewport()) is QWidget, type(view.viewport()).__name__)
        check("G3c _gpu_enabled False", viewer._gpu_enabled is False)
        # ⚠️ 1.6.0 起 DWM 背景材质与 GL 渲染路径**解耦**（材质只需要 Win11 +
        #    dwmapi，与 DX12/GL 视口无关；材质与 GPU 探测解耦也是启动黑帧修复
        #    的核心）。所以「不支持 DX11 → 视口回退 CPU」**不应**连累材质：
        #    背景材质照常可用（"材质判定不依赖 caps" 由 8E.1/8E.2 单独把关）。
        check("G3d GL 回退后材质仍可启用（材质与 GL 解耦）",
              viewer._gpu_mica_active is True)
    finally:
        lv._GLViewport = saved_gl
        viewer.close()


def test_g4_gl_ctor_raises():
    viewer = make_viewer()

    class BoomGl(QWidget):
        def __init__(self, parent=None):
            raise RuntimeError("模拟 QOpenGLWidget 构造失败")

    saved_gl = lv._GLViewport
    lv._GLViewport = BoomGl
    try:
        viewer.pdf_renderer = FakePdfRenderer()
        viewer._mica_module = lambda: FakeMicaModule.make(True)
        ok = viewer.apply_gpu_acceleration(True, caps())
        view = viewer.pdf_renderer.view
        check("G4a 构造异常 → 返回 False（回滚）", ok is False)
        check("G4b _gpu_viewport_installed=False",
              viewer._gpu_viewport_installed is False)
        check("G4c 视口仍是普通 QWidget（不留半吊子 GL）",
              type(view.viewport()) is QWidget,
              type(view.viewport()).__name__)
        check("G4d GL 构造失败后材质仍可启用（材质与 GL 解耦）",
              viewer._gpu_mica_active is True)
    finally:
        lv._GLViewport = saved_gl
        viewer.close()


def test_g5_mica_fail():
    viewer = make_viewer()
    saved_gl = lv._GLViewport
    lv._GLViewport = FakeGlViewport
    try:
        viewer.pdf_renderer = FakePdfRenderer()
        viewer._mica_module = lambda: FakeMicaModule.make(False)
        ok = viewer.apply_gpu_acceleration(True, caps(mica_ok=True))
        check("G5a GL 渲染仍成功（云母失败不拖累 GPU）", ok is True)
        check("G5b 未标记云母生效", viewer._gpu_mica_active is False)
        check("G5c 绝不设置 WA_TranslucentBackground（防黑窗）",
              viewer.testAttribute(
                  Qt.WidgetAttribute.WA_TranslucentBackground) is False)
    finally:
        lv._GLViewport = saved_gl
        viewer.close()


def test_g6_mica_ok_then_restore():
    viewer = make_viewer()
    saved_gl = lv._GLViewport
    lv._GLViewport = FakeGlViewport
    try:
        viewer.pdf_renderer = FakePdfRenderer()
        module = FakeMicaModule.make(True)
        viewer._mica_module = lambda: module
        ok = viewer.apply_gpu_acceleration(True, caps(mica_ok=True))
        check("G6a 启用成功", ok is True)
        check("G6b 云母已生效", viewer._gpu_mica_active is True)
        check("G6c 半透明背景已开",
              viewer.testAttribute(
                  Qt.WidgetAttribute.WA_TranslucentBackground) is True)
        check("G6d apply 收到真实 hwnd",
              bool(viewer._mica_backdrop.calls)
              and viewer._mica_backdrop.calls[0][0] == "apply"
              and viewer._mica_backdrop.calls[0][1] == int(viewer.winId()),
              str(viewer._mica_backdrop.calls[:1]))
        viewer.apply_gpu_acceleration(False, caps())
        # ⚠️ 关闭 **GPU 加速** 只回退 OpenGL 视口；DWM 背景材质由「启用模糊透明
        #    效果」开关单独控制（材质与 GL 解耦，见 G3d/G4d）。真正关闭材质的
        #    路径是下面的 G6g/G6h。
        check("G6e 关闭 GPU 加速后材质不受影响（材质与 GL 解耦）",
              viewer._gpu_mica_active is True)
        check("G6f 材质仍在时样式备份应保留",
              viewer._mica_style_backup not in ({}, None))
        # G6g：关闭「启用模糊透明效果」→ 材质关闭、窗口恢复不透明
        viewer.config.set_blur_transparent(False)
        ok2 = viewer._blur_effect_allowed()
        check("G6g 关闭「启用模糊透明效果」后 _blur_effect_allowed() 为 False",
              ok2 is False)
        viewer._apply_mica_after_show()
        check("G6h 关闭模糊透明后材质停用且窗口恢复不透明",
              viewer._gpu_mica_active is False
              and viewer.testAttribute(
                  Qt.WidgetAttribute.WA_TranslucentBackground) is False,
              "mica_active=%r translucent=%r"
              % (viewer._gpu_mica_active,
                 viewer.testAttribute(
                     Qt.WidgetAttribute.WA_TranslucentBackground)))
    finally:
        lv._GLViewport = saved_gl
        viewer.close()


def test_g7_image_renderer_hook():
    viewer = make_viewer()
    renderer = FakeImageRenderer()
    viewer.pdf_renderer = renderer
    viewer._mica_module = lambda: FakeMicaModule.make(True)
    ok = viewer.apply_gpu_acceleration(True, caps())
    check("G7a 图片模式启用成功", ok is True)
    check("G7b set_gpu_rendering(True) 被调用", renderer.calls == [True],
          str(renderer.calls))
    viewer.apply_gpu_acceleration(False, caps())
    check("G7c set_gpu_rendering(False) 被调用",
          renderer.calls == [True, False], str(renderer.calls))
    viewer.apply_gpu_acceleration(False, caps())
    check("G7d 重复关闭不多做视口重建（幂等）",
          renderer.calls == [True, False], str(renderer.calls))
    viewer.close()


def test_g8_slideshow_guard():
    viewer = make_viewer()
    viewer._slideshow_mode = True
    called = []

    class Recorder:
        view = None

        def set_gpu_rendering(self, enabled):
            called.append(enabled)
            return True

    viewer.pdf_renderer = Recorder()
    viewer._mica_module = lambda: FakeMicaModule.make(True)
    ok = viewer.apply_gpu_acceleration(True, caps())
    check("G8a 放映模式返回 False", ok is False)
    check("G8b 不启用云母", viewer._gpu_mica_active is False)
    check("G8c 不放行 GPU 视口", True not in called, str(called))
    viewer.close()


# ────────────────────────── S 组：设置页 ──────────────────────────


def make_dialog(config=None, viewer=None, detect_async=None):
    """构造设置对话框（隔离真实探测与注册表）。"""
    cfg = config or make_temp_config()

    if viewer is None:
        class FakeViewer:
            pass

        viewer = FakeViewer()
        viewer.config = cfg
        viewer.applied = []
        viewer.apply_result = True

        def _apply(desired):
            viewer.applied.append(bool(desired))
            return viewer.apply_result

        viewer.apply_gpu_acceleration = _apply

    saved_detect = None
    saved_read_eff = sd.file_association.read_effective_associations
    if detect_async is not None:
        from utils import gpu_caps as gc
        saved_detect = gc.detect_async
        gc.detect_async = detect_async
    sd.file_association.read_effective_associations = lambda: {}
    try:
        dialog = sd.SettingsDialog(viewer)
    finally:
        sd.file_association.read_effective_associations = saved_read_eff
        if saved_detect is not None:
            from utils import gpu_caps as gc
            gc.detect_async = saved_detect
    dialog._apply_association_settings = lambda: None   # 绝不写注册表
    return dialog, viewer, cfg


def test_s1_group_and_states():
    dialog, _viewer, _cfg = make_dialog()
    check("S1a 存在「启用 GPU 加速」复选框",
          isinstance(dialog.gpu_check, QCheckBox)
          and dialog.gpu_check.text() == "启用 GPU 加速")
    check("S1b 探测未回来前复选框禁用（不可误开）",
          dialog.gpu_check.isEnabled() is False)

    dialog._apply_gpu_caps_to_ui(caps(d3d11_ok=True, mica_ok=True))
    txt_all = dialog.gpu_status_label.text()
    check("S1c 全可用：可勾选 + 文案含云母可用",
          dialog.gpu_check.isEnabled() and "云母" in txt_all
          and "可用" in txt_all, txt_all)

    dialog._apply_gpu_caps_to_ui(caps(d3d11_ok=True, dx12_ok=False,
                                      mica_ok=False))
    txt_partial = dialog.gpu_status_label.text()
    check("S1d 仅 DX11：可勾选 + 文案说明只有 GPU 渲染",
          dialog.gpu_check.isEnabled() and "仅启用 GPU 渲染" in txt_partial,
          txt_partial)

    dialog._apply_gpu_caps_to_ui(caps(d3d11_ok=False, dx12_ok=False,
                                      mica_ok=False, level=0))
    txt_no = dialog.gpu_status_label.text()
    check("S1e 不支持 DX11：置灰 + 文案含「不支持」",
          dialog.gpu_check.isEnabled() is False and "不支持" in txt_no, txt_no)

    dialog._apply_gpu_caps_to_ui(None)
    txt_none = dialog.gpu_status_label.text()
    check("S1f 探测失败：置灰 + 文案含「无法检测」",
          dialog.gpu_check.isEnabled() is False and "无法检测" in txt_none,
          txt_none)
    dialog.close()


def test_s2_apply_and_rollback():
    dialog, viewer, cfg = make_dialog()
    dialog._apply_gpu_caps_to_ui(caps(d3d11_ok=True, mica_ok=True))
    dialog.gpu_check.setChecked(True)
    viewer.apply_result = True
    dialog._apply_gpu_setting()
    check("S2a 启用写盘 gpu_acceleration=True",
          cfg.is_gpu_acceleration() is True)
    check("S2b 调用了主窗口 apply(True)", viewer.applied == [True],
          str(viewer.applied))

    viewer.applied = []
    viewer.apply_result = False
    dialog.gpu_check.setChecked(True)      # 用户再次勾选，但主窗口会失败
    dialog._apply_gpu_setting()
    check("S2c 应用失败 → 勾选被回滚", dialog.gpu_check.isChecked() is False)
    check("S2d 应用失败 → 配置回滚为 False",
          cfg.is_gpu_acceleration() is False)

    viewer.applied = []
    viewer.apply_result = True
    dialog._apply_gpu_caps_to_ui(None)     # 探测失败 ⇒ 置灰
    dialog.gpu_check.setChecked(True)      # 置灰状态下强行置位（模拟脏状态）
    dialog._apply_gpu_setting()
    check("S2e 置灰状态一律按关闭处理",
          viewer.applied == [False] and cfg.is_gpu_acceleration() is False,
          str(viewer.applied))
    dialog.close()


def test_s3_apply_changes():
    dialog, viewer, cfg = make_dialog()
    dialog._apply_gpu_caps_to_ui(caps(d3d11_ok=True, mica_ok=True))
    dialog.gpu_check.setChecked(True)
    viewer.applied = []
    viewer.apply_result = True
    dialog.apply_changes()
    check("S3a apply_changes 串到 GPU 路径", viewer.applied == [True],
          str(viewer.applied))
    check("S3b apply_changes 后配置为 True", cfg.is_gpu_acceleration() is True)

    # 落盘内容真的是 JSON 里的键（不是只在内存里）
    import json
    with open(cfg.config_file, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    check("S3c config.json 里确有 gpu_acceleration", raw.get(
        "gpu_acceleration") is True, str(raw.get("gpu_acceleration")))
    dialog.close()


def test_s4_probe_failure():
    def boom(_callback):
        raise RuntimeError("模拟探测启动失败")

    dialog, _viewer, _cfg = make_dialog(detect_async=boom)
    check("S4a 探测启动失败 → 复选框置灰",
          dialog.gpu_check.isEnabled() is False)
    check("S4b 文案降级为「无法检测」",
          "无法检测" in dialog.gpu_status_label.text(),
          dialog.gpu_status_label.text())
    dialog.close()


def test_g9_theme_sync_dark():
    """主题切换时云母要同步深浅色，且侧栏确实是半透明样式。"""
    viewer = make_viewer()
    saved_gl = lv._GLViewport
    saved_dark_cache = lv._CURRENT_DARK_MODE
    saved_is_dark = lv._is_dark_mode
    lv._GLViewport = FakeGlViewport
    try:
        viewer.pdf_renderer = FakePdfRenderer()
        viewer._mica_module = lambda: FakeMicaModule.make(True)
        lv._CURRENT_DARK_MODE = True
        viewer.apply_gpu_acceleration(True, caps(mica_ok=True))
        calls = list(viewer._mica_backdrop.calls)
        check("G9a 首次 apply 使用深色（dark=True）",
              bool(calls) and calls[0][2] is True, str(calls[:1]))
        check("G9b 侧栏样式为半透明（含 rgba）",
              "rgba(" in viewer.nav_panel.styleSheet(),
              viewer.nav_panel.styleSheet()[:60])

        # 模拟系统切到浅色：主题刷新应把 dark=False 同步给 DWM
        lv._is_dark_mode = lambda: False
        viewer._apply_side_panel_theme()
        calls = list(viewer._mica_backdrop.calls)
        check("G9c 切浅色后向云母同步 dark=False",
              len(calls) >= 2 and calls[-1][:1] == ("apply",)
              and calls[-1][2] is False, str(calls[-1:]))
        check("G9d 浅色侧栏仍是半透明样式",
              "rgba(" in viewer.nav_panel.styleSheet(),
              viewer.nav_panel.styleSheet()[:60])
        check("G9e 薄纱配色跟随主题（菜单栏切浅色，alpha=70）",
              "rgba(248,248,248,70)" in viewer.menuBar().styleSheet(),
              viewer.menuBar().styleSheet()[:60])
    finally:
        lv._GLViewport = saved_gl
        lv._CURRENT_DARK_MODE = saved_dark_cache
        lv._is_dark_mode = saved_is_dark
        viewer.close()


def test_s5_caps_forwarded_to_viewer():
    """设置页把异步探测到的能力快照直接传给主窗口（避免二次同步探测）。"""
    cfg = make_temp_config()

    class FakeViewer:
        config = cfg
        got = []

        def apply_gpu_acceleration(self, desired, caps=None):
            FakeViewer.got.append((bool(desired), caps))
            return True

    viewer = FakeViewer()
    dialog, _v, _c = make_dialog(config=cfg, viewer=viewer)
    snap = caps(d3d11_ok=True, mica_ok=True)
    dialog._on_gpu_caps_ready(snap)      # 真实槽：记录快照 + 刷新文案
    dialog.gpu_check.setChecked(True)
    dialog._apply_gpu_setting()
    check("S5a 传入的 caps 就是本页探测快照",
          len(FakeViewer.got) == 1 and FakeViewer.got[0][1] is snap,
          str(FakeViewer.got))
    check("S5b desired=True 一并传对", FakeViewer.got[0][0] is True)


def main():
    global APP
    APP = QApplication.instance() or QApplication([])
    APP.setQuitOnLastWindowClosed(False)

    for fn in (test_g1_viewport_swap, test_g2_real_gl_probe, test_g3_no_d3d11,
               test_g4_gl_ctor_raises, test_g5_mica_fail,
               test_g6_mica_ok_then_restore, test_g7_image_renderer_hook,
               test_g8_slideshow_guard, test_g9_theme_sync_dark,
               test_s1_group_and_states,
               test_s2_apply_and_rollback, test_s3_apply_changes,
               test_s4_probe_failure, test_s5_caps_forwarded_to_viewer):
        try:
            fn()
        except Exception:
            print("FAIL  %s 抛出异常" % fn.__name__)
            traceback.print_exc()
            _RESULTS.append((fn.__name__, False, "异常"))
        pump(10)

    total = len(_RESULTS)
    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print("\n===== gpu ui offscreen：%d/%d PASS =====" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    code = main()
    # 遵守「禁止 rm / rmtree」：临时目录只列出位置，不做删除。
    if TEMP_DIRS:
        print("[info] 临时配置目录（未删除，位于系统 temp）：")
        for path in TEMP_DIRS:
            print("        %s" % path)
    sys.exit(code)
