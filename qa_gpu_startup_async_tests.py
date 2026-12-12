# -*- coding: utf-8 -*-
"""QA — 启动期 GPU 能力探测必须异步（任务 P2）。

**隔离**：
  * ``QT_QPA_PLATFORM=offscreen``；
  * 真实 ``AppConfig`` 但落盘路径改到临时目录（断言后只打印，不删除）；
  * ``utils.gpu_caps.detect_async`` / ``detect_gpu_caps`` 用打桩替身（sleep 注入
    延迟），不真的调 D3D / dwmapi；
  * GL 视口用 QWidget 假件（``lv._GLViewport``），云母模块用内存假件。

覆盖：
  A1 同步代价对照：``detect_gpu_caps`` 打桩 sleep 300ms 时，
     ``apply_gpu_acceleration(True)``（旧路径）实测 ≥250ms
  A2 ``start_gpu_acceleration_async()`` 在同样的 300ms 探测下 **立即返回**
     （< 50ms），且此时仍是 CPU 路径、无云母
  A3 探测结果回来后（pump 到 600ms）才真正切成 GPU，且带的是探测到的 caps
  A4 配置为关：零探测、立即 done、不起线程
  A5 --slideshow 模式：直接返回 False，不探测
  A6 探测超时（回调永不来）：~200ms 后放弃，保持 CPU 路径，pending 复位
  A7 detect_async 启动即抛异常：不外抛，保持 CPU
  A8 重复调用不会重复连接信号（seq 递增、结果只应用一次）
  A9 源码级断言：启动钩子走异步方法，且不再有同步 apply 调用

运行：
    QT_QPA_PLATFORM=offscreen python qa_gpu_startup_async_tests.py
"""

import os
import sys
import tempfile
import threading
import time
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import QApplication, QGraphicsView, QWidget  # noqa: E402
import gui.lake_view as lv  # noqa: E402
import utils.config as ucfg  # noqa: E402
from utils import gpu_caps as gc  # noqa: E402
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


def caps(reason="测试快照"):
    return GpuCaps(platform_ok=True, win_build=22621, win11=True,
                   d3d11_feature_level=0xB100, d3d11_ok=True, dx12_ok=True,
                   mica_ok=False, adapter_name="测试显卡", reason=reason)


def make_temp_config(gpu_enabled=True):
    tmp = tempfile.mkdtemp(prefix="qa_gpu_async_")
    TEMP_DIRS.append(tmp)
    cfg = ucfg.AppConfig()
    cfg.config_dir = tmp
    cfg.config_file = os.path.join(tmp, "config.json")
    cfg.set_gpu_acceleration(bool(gpu_enabled))
    return cfg


class FakeGlViewport(QWidget):
    """假 GL 视口（避免 offscreen 真的建 GL 上下文）。"""


class FakePdfRenderer:
    def __init__(self):
        self.view = QGraphicsView()
        self.view.resize(400, 300)

    def get_current_page(self):
        return 0

    def get_page_count(self):
        return 1


class FakeMicaModule:
    @staticmethod
    def make():
        class _Backdrop:
            def __init__(self):
                self.last_error = ""
                self.applied = False
                self.hwnd = 0

            def apply(self, hwnd, dark):
                self.last_error = "测试禁用云母"
                return False

            def remove(self, hwnd=None):
                return True

        return type("FakeMicaModule", (), {"MicaBackdrop": _Backdrop})


def make_viewer(cfg):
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


def install_fakes(viewer):
    """装上假 GL 视口 + 假云母模块，返回还原函数。"""
    saved_gl = lv._GLViewport
    lv._GLViewport = FakeGlViewport
    viewer._mica_module = lambda: FakeMicaModule.make()
    viewer.pdf_renderer = FakePdfRenderer()

    def restore():
        lv._GLViewport = saved_gl

    return restore


def slow_detect_async(delay=0.3, result=None, hold_forever=False):
    """返回一个「延迟 delay 秒后回调」的 detect_async 替身（真线程）。"""
    made = []

    def fake(callback):
        def worker():
            if hold_forever:
                return                    # 永不回调 = 模拟超时
            time.sleep(delay)
            try:
                callback(result if result is not None else caps())
            except Exception:
                pass

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        made.append(t)
        return t

    fake.threads = made
    return fake


def patch_detect_async(fake):
    saved = gc.detect_async
    gc.detect_async = fake
    return lambda: setattr(gc, "detect_async", saved)


def patch_detect_gpu_caps(fake):
    saved = gc.detect_gpu_caps
    gc.detect_gpu_caps = fake
    return lambda: setattr(gc, "detect_gpu_caps", saved)


# ────────────────────────── 用例 ──────────────────────────


def test_a1_sync_cost_baseline():
    """对照：同步探测（旧路径）在主线程阻塞多久。"""
    viewer = make_viewer(make_temp_config(True))
    restore_viewport = install_fakes(viewer)
    calls = []

    def slow_caps(refresh=False):
        calls.append(1)
        time.sleep(0.3)
        return caps()

    un1 = patch_detect_gpu_caps(slow_caps)
    try:
        t0 = time.perf_counter()
        viewer.apply_gpu_acceleration(True)      # caps=None ⇒ 内部同步探测
        dt_ms = (time.perf_counter() - t0) * 1000.0
        print("     [info] 同步路径耗时 = %.1f ms" % (dt_ms,))
        check("A1a 同步探测把主线程阻塞 ≥250ms", dt_ms >= 250.0,
              "%.1f ms" % (dt_ms,))
        check("A1b 同步路径确实调用了 detect_gpu_caps", len(calls) == 1)
        viewer.apply_gpu_acceleration(False)
    finally:
        un1()
        restore_viewport()
        viewer.close()


def test_a2_a3_async_fast_then_applied():
    """异步路径：立刻返回（<50ms），结果回来后才切 GPU。"""
    viewer = make_viewer(make_temp_config(True))
    restore_viewport = install_fakes(viewer)
    applied_caps = []
    real_apply = viewer.apply_gpu_acceleration

    def spy_apply(enabled, caps=None):
        applied_caps.append((bool(enabled), caps))
        return real_apply(enabled, caps=caps)

    viewer.apply_gpu_acceleration = spy_apply
    fake = slow_detect_async(0.3)
    un = patch_detect_async(fake)
    try:
        t0 = time.perf_counter()
        started = viewer.start_gpu_acceleration_async(timeout_ms=2000)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        print("     [info] 启动异步探测耗时 = %.1f ms" % (dt_ms,))
        check("A2a 已发起探测", started is True)
        check("A2b 返回耗时 < 50ms（不阻塞首屏）", dt_ms < 50.0,
              "%.1f ms" % (dt_ms,))
        check("A2c 探测期间仍是 CPU 路径", viewer.gpu_acceleration_enabled is False)
        check("A2d 探测期间无云母", viewer.mica_active is False)
        check("A2e 探测期间未设置半透明背景",
              viewer.testAttribute(
                  lv.Qt.WidgetAttribute.WA_TranslucentBackground) is False)
        check("A2f 探测期间尚未调用 apply", applied_caps == [],
              str(applied_caps))
        # 等结果回来
        pump(700)
        check("A3a 探测回来后调用了 apply(True, caps=…)", len(applied_caps) == 1
              and applied_caps[0][0] is True
              and isinstance(applied_caps[0][1], GpuCaps), str(applied_caps))
        check("A3b 应用后 GPU 渲染生效", viewer.gpu_acceleration_enabled is True)
        check("A3c pending 已复位 / done 置位",
              viewer._gpu_probe_pending is False and viewer._gpu_probe_done is True)
        check("A3d 结果只应用一次（不会被超时重复触发）",
              len(applied_caps) == 1, str(applied_caps))
        viewer.apply_gpu_acceleration(False)
    finally:
        un()
        restore_viewport()
        viewer.close()


def test_a4_config_off():
    viewer = make_viewer(make_temp_config(False))
    fake = slow_detect_async(0.3)
    un = patch_detect_async(fake)
    try:
        started = viewer.start_gpu_acceleration_async()
        pump(400)
        check("A4a 配置为关 → 不发起探测", started is False)
        check("A4b 未启动任何探测线程", fake.threads == [],
              str(fake.threads))
        check("A4c 直接标记 done，无 pending",
              viewer._gpu_probe_pending is False
              and viewer._gpu_probe_done is True)
        check("A4d 仍是 CPU 路径", viewer.gpu_acceleration_enabled is False)
    finally:
        un()
        viewer.close()


def test_a5_slideshow_guard():
    viewer = make_viewer(make_temp_config(True))
    viewer._slideshow_mode = True
    fake = slow_detect_async(0.3)
    un = patch_detect_async(fake)
    try:
        started = viewer.start_gpu_acceleration_async()
        pump(400)
        check("A5a 放映模式 → 不发起探测", started is False)
        check("A5b 未起线程", fake.threads == [], str(fake.threads))
        check("A5c 仍是 CPU 路径，无云母",
              viewer.gpu_acceleration_enabled is False
              and viewer.mica_active is False)
    finally:
        un()
        viewer.close()


def test_a6_timeout():
    viewer = make_viewer(make_temp_config(True))
    restore_viewport = install_fakes(viewer)
    fake = slow_detect_async(hold_forever=True)
    un = patch_detect_async(fake)
    try:
        started = viewer.start_gpu_acceleration_async(timeout_ms=200)
        check("A6a 已发起探测", started is True)
        check("A6b 超时前仍 pending", viewer._gpu_probe_pending is True)
        pump(320)
        check("A6c 超时后 pending 复位、done 置位",
              viewer._gpu_probe_pending is False
              and viewer._gpu_probe_done is True)
        check("A6d 超时后保持 CPU 路径",
              viewer.gpu_acceleration_enabled is False)
        check("A6e 超时后无云母 / 无半透明",
              viewer.mica_active is False
              and viewer.testAttribute(
                  lv.Qt.WidgetAttribute.WA_TranslucentBackground) is False)
    finally:
        un()
        restore_viewport()
        viewer.close()


def test_a7_detect_async_raises():
    viewer = make_viewer(make_temp_config(True))

    def boom(_cb):
        raise RuntimeError("模拟探测启动失败")

    un = patch_detect_async(boom)
    try:
        raised = False
        try:
            started = viewer.start_gpu_acceleration_async()
        except Exception:
            started = None
            raised = True
        check("A7a 异常不外抛", raised is False)
        check("A7b 返回 False 且标记 done",
              started is False and viewer._gpu_probe_done is True)
        check("A7c 保持 CPU 路径", viewer.gpu_acceleration_enabled is False)
    finally:
        un()
        viewer.close()


def test_a8_repeat_calls():
    viewer = make_viewer(make_temp_config(True))
    restore_viewport = install_fakes(viewer)
    fake = slow_detect_async(0.2)
    un = patch_detect_async(fake)
    try:
        viewer.start_gpu_acceleration_async()
        seq1 = viewer._gpu_probe_seq
        viewer.start_gpu_acceleration_async()
        seq2 = viewer._gpu_probe_seq
        check("A8a 每次调用递增探测序号", seq2 == seq1 + 1,
              "%r -> %r" % (seq1, seq2))
        pump(600)
        check("A8b 只应用一次（旧探测被序号作废）",
              viewer.gpu_acceleration_enabled is True
              and viewer._gpu_probe_pending is False)
        check("A8c 信号只连接一次", viewer._gpu_probe_signal_linked is True)
        viewer.apply_gpu_acceleration(False)
    finally:
        un()
        restore_viewport()
        viewer.close()


def test_a9_startup_hook_source():
    src = open(os.path.join(ROOT, "gui", "lake_view.py"),
               encoding="utf-8").read()
    # 2026-12：延迟调用统一改为 qt_safe.defer（绑定 viewer 生命周期 + sip 守卫）
    wired = ("QTimer.singleShot(0, viewer.start_gpu_acceleration_async)" in src
             or "qt_safe.defer(0, viewer, viewer.start_gpu_acceleration_async)"
             in src)
    check("A9a 启动钩子调用异步方法", wired)
    check("A9b 启动路径不再同步 apply",
          "lambda: viewer.apply_gpu_acceleration(True)" not in src)
    check("A9c 探测走工作线程",
          "def start_gpu_acceleration_async" in src
          and "detect_async(" in src)


def main():
    global APP
    APP = QApplication.instance() or QApplication([])
    APP.setQuitOnLastWindowClosed(False)
    for fn in (test_a1_sync_cost_baseline, test_a2_a3_async_fast_then_applied,
               test_a4_config_off, test_a5_slideshow_guard, test_a6_timeout,
               test_a7_detect_async_raises, test_a8_repeat_calls,
               test_a9_startup_hook_source):
        try:
            fn()
        except Exception:
            print("FAIL  %s 抛出异常" % fn.__name__)
            traceback.print_exc()
            _RESULTS.append((fn.__name__, False, "异常"))
        pump(10)
    total = len(_RESULTS)
    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print("\n===== gpu 启动异步：%d/%d PASS =====" % (passed, total))
    if TEMP_DIRS:
        print("[info] 临时配置目录（未删除，位于系统 temp）：%r" % (TEMP_DIRS,))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
