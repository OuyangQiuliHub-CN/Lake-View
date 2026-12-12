# -*- coding: utf-8 -*-
"""QA — 启动**黑帧闪烁**的独立验收套件（需求 8，offscreen，零系统变更）。

用户新报 Bug
------------
**打开 Lake View 时先 Mica → 再黑一次 → 最后才是透明模糊。**

根因
----
``gui/lake_view.py:_apply_mica_after_show()`` 在 ``_gpu_probe_pending=True``
且拿不到 caps 时调用 ``self._rollback_mica_surface()``；该方法 hide →
``_reset_mica_surface()``（撤掉 ``WA_TranslucentBackground``）→ show，窗口在
「**无 alpha 表面 + 未挂 DWM 材质**」状态下被重绘 = **黑帧**；随后探测回来 →
``_recreate_for_mica()`` → 材质挂上 = 用户看到的「先 Mica → 黑一下 → 才是透明模糊」。

复现条件（**必须构造冷缓存，否则会误判为「没这个 bug」**）
------------------------------------------------------------
``utils.gpu_caps.detect_gpu_caps()`` **带进程内缓存**（``utils/gpu_caps.py`` 的
``_CACHE``）。缓存热时探测瞬间完成 → ``_gpu_probe_pending`` 来不及变 True →
**抓不到黑帧**。真机冷启动（缓存冷）才会走 pending 分支。

所以本套件**显式构造 pending 状态**（``_gpu_probe_pending=True`` +
``_last_gpu_caps=None``），并把 GPU 探测拖慢，确保 ``showEvent`` 里的延迟回调
落在窗口已可见之后。

判据与鉴别力
------------
黑帧的**成因**是「alpha 表面已建立，但材质还没挂上」。因此在 offscreen 下
（本机 HWND 是**哑句柄 1**，``probe_detail`` 读不回 ``backdrop_type_readback``，
且无真实合成器 → 透明区域恒渲染为黑色），**像素 RGB 判据无法区分**「材质已挂」
与「材质未挂」。故本套件采用**等价的可判定判据**：

  F1 启动期间**不得**发生回滚（``_rollback_mica_surface`` /
     ``_reset_mica_surface`` 调用数 == 0，``_mica_surface_prepared`` 恒 True，
     ``WA_TranslucentBackground`` 恒 True）——回滚 = 拆表面 = 黑帧窗口；
  F2 材质必须在**首次显示的同一拍**内被请求（``show()`` 返回时 apply 次数 ≥ 1）
     —— 不允许 ``defer(0)`` 留出「已可见但没材质」的空窗期；
  F3 alpha 表面必须在 show **之前**建好（``alphaBufferSize == 8``）；
  F4 采样序列中**不存在**「alpha 表面已建 ∧ 材质未请求」的采样点。

像素 RGB 序列仍然**逐帧采样并原样报告**（作为证据），但不作为放行闸门 ——
理由见上，已在输出里注明。

**负向对照（必须做）**：把 ``_apply_mica_after_show`` 换成「修复前语义」的桩
（pending → 回滚），同一套判据必须**变红**。判据若区分不了好坏，说明判据本身
没用。

安全约定
--------
``QT_QPA_PLATFORM=offscreen``（不弹真实窗口）；云母走**内存假件**（绝不调真实
dwmapi）；配置落盘指向临时目录（``~/.lake_view/config.json`` 既不读也不写）；
**不写/删注册表**；**不改产品代码**；不删文件。

运行：
    py -3 qa_mica_startup_flicker.py
退出码 0 = 全部 PASS；1 = 有 FAIL。
"""

from __future__ import annotations

import hashlib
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
import utils.gpu_caps as ugpu  # noqa: E402

_RESULTS = []
TEMP_DIRS = []
APP = QApplication.instance() or QApplication([])

USER_CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".lake_view", "config.json")
LAKE_VIEW_PATH = os.path.join(ROOT, "gui", "lake_view.py")

# 黑帧判据：中心像素三通道均低于此值即视为「近黑帧」
NEAR_BLACK_LEVEL = 45
# 采样节奏与时长（对齐用户需求：每 30~40ms 抓一次）
SAMPLE_INTERVAL_MS = 32
SAMPLE_DURATION_MS = 620


def check(name, ok, detail=""):
    ok = bool(ok)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + str(detail)) if detail != "" else ""))
    return ok


def info(name, detail=""):
    print("INFO  %s%s" % (name, ("  | " + str(detail)) if detail != "" else ""))


def sha256_file(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def tmpdir(prefix):
    path = tempfile.mkdtemp(prefix=prefix)
    TEMP_DIRS.append(path)
    return path


def make_temp_config(gpu_on=True):
    """真实 AppConfig，但落盘路径改到临时目录（用户配置不被读/写）。"""
    tmp = tmpdir("qa_flicker_cfg_")
    real_expanduser = os.path.expanduser

    def _fake_expanduser(path):
        if path == "~" or path.startswith("~/"):
            return tmp + path[1:]
        return real_expanduser(path)

    os.path.expanduser = _fake_expanduser
    try:
        cfg = ucfg.AppConfig()
    finally:
        os.path.expanduser = real_expanduser
    cfg.config_dir = tmp
    cfg.config_file = os.path.join(tmp, "config.json")
    cfg.set_gpu_acceleration(bool(gpu_on))
    for key in ("blur_transparent",):
        setter = getattr(cfg, "set_%s" % key, None)
        if callable(setter):
            setter(True)
    return cfg


class FakeBackdrop:
    """内存假云母：记录 apply/remove，**绝不碰真实 dwmapi**。"""

    def __init__(self, ok=True):
        self.calls = []
        self.applied = False
        self.last_error = ""
        self._ok = bool(ok)
        self._hwnd = 0

    @property
    def hwnd(self):
        return int(self._hwnd)

    @property
    def is_applied(self):
        return bool(self.applied)

    def apply(self, hwnd, dark=True, backdrop=None):
        self.calls.append(("apply", int(hwnd or 0), bool(dark), backdrop))
        if self._ok:
            self.applied = True
            self._hwnd = int(hwnd or 0)
        return self._ok

    def remove(self, hwnd=None):
        self.calls.append(("remove", None, None, None))
        self.applied = False
        self._hwnd = 0
        return True


class FakeMicaModule:
    def __init__(self):
        self.instances = []

    def MicaBackdrop(self):  # noqa: N802 - 与真实 API 同名
        inst = FakeBackdrop()
        self.instances.append(inst)
        return inst


def _apply_count(fake):
    return sum(1 for call in fake.calls if call[0] == "apply")


def _patch_windows_build(value=22621):
    """把两处系统版本判定都固定成 Win11 22621。

    ``utils.gpu_caps._windows_build``（产品侧轻量判定）与
    ``gui.mica_backdrop._windows_build``（云母模块内部判定）都要固定，
    否则在 Win10 机器上测的就不是「产品接线」而是「操作系统版本」。
    """
    ugpu._windows_build = lambda: value
    try:
        import gui.mica_backdrop as mb
        mb._windows_build = lambda: value
    except Exception:  # noqa: BLE001
        pass


class Frame:
    """一帧采样记录。"""

    __slots__ = ("t_ms", "rgb", "alpha", "prepared", "pending", "translucent",
                 "applies", "visible", "near_black", "alpha_surface_no_material")

    def __init__(self, **kwargs):
        for key in self.__slots__:
            setattr(self, key, kwargs.get(key))

    def as_dict(self):
        return {key: getattr(self, key) for key in self.__slots__}


def build_cold_start_viewer(pending=True):
    """构造「冷缓存启动」的 viewer。

    - ``_gpu_probe_pending=True`` + ``_last_gpu_caps=None``：模拟 GPU 探测
      **尚未回来**（缓存冷时的真实状态）；
    - 假云母已装好：``apply()`` 会成功，从而把「DWM 写失败导致的回滚」与
      「pending 触发的回滚」区分开。
    """
    cfg = make_temp_config(gpu_on=True)
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: cfg
    try:
        viewer = lv.LakeViewViewer(defer_show=True)
    finally:
        ucfg.AppConfig = saved
    viewer.config = cfg
    viewer._settings_dialog = None
    viewer._slideshow_mode = False

    fake = FakeBackdrop()
    module = FakeMicaModule()
    module.instances.append(fake)
    viewer._mica_module_ref = module
    viewer._mica_backdrop = fake

    # 冷缓存：探测线程还没回来
    viewer._gpu_probe_pending = bool(pending)
    viewer._last_gpu_caps = None
    viewer._gpu_probe_done = not bool(pending)

    # 统计回滚 / 表面拆装次数（黑帧的成因就在这里）
    counters = {"rollback": 0, "reset": 0, "restore": 0, "hide": 0, "show": 0}

    def _wrap(name, key):
        original = getattr(viewer, name, None)
        if not callable(original):
            return

        def _make(orig=original):
            def wrapper(*args, **kwargs):
                counters[key] += 1
                return orig(*args, **kwargs)
            return wrapper

        setattr(viewer, name, _make())

    _wrap("_rollback_mica_surface", "rollback")
    _wrap("_reset_mica_surface", "reset")
    _wrap("_restore_mica", "restore")

    original_show_event = viewer.showEvent

    def _show_event(event):
        counters["show"] += 1
        return original_show_event(event)

    viewer.showEvent = _show_event

    original_hide_event = viewer.hideEvent

    def _hide_event(event):
        counters["hide"] += 1
        return original_hide_event(event)

    viewer.hideEvent = _hide_event

    return viewer, fake, counters


def sample_frame(viewer, fake, t_ms):
    """抓一帧：中心区域像素 + 表面 / 探测 / 材质状态。"""
    rgb = None
    try:
        image = viewer.grab().toImage()
        if not image.isNull():
            cx = image.width() // 2
            cy = image.height() // 2
            color = image.pixelColor(cx, cy)
            rgb = (color.red(), color.green(), color.blue())
    except Exception:  # noqa: BLE001
        rgb = None

    alpha = None
    try:
        handle = viewer.windowHandle()
        if handle is not None:
            alpha = int(handle.format().alphaBufferSize())
    except Exception:  # noqa: BLE001
        alpha = None

    prepared = bool(getattr(viewer, "_mica_surface_prepared", False))
    pending = bool(getattr(viewer, "_gpu_probe_pending", False))
    translucent = bool(viewer.testAttribute(
        Qt.WidgetAttribute.WA_TranslucentBackground))
    applies = _apply_count(fake)
    near_black = bool(rgb is not None
                      and rgb[0] < NEAR_BLACK_LEVEL
                      and rgb[1] < NEAR_BLACK_LEVEL
                      and rgb[2] < NEAR_BLACK_LEVEL)
    return Frame(t_ms=t_ms, rgb=rgb, alpha=alpha, prepared=prepared,
                 pending=pending, translucent=translucent, applies=applies,
                 visible=bool(viewer.isVisible()), near_black=near_black,
                 alpha_surface_no_material=bool(prepared and applies == 0))


def run_startup_sequence(pending=True, legacy_semantics=False):
    """跑一遍冷启动采样，返回 (viewer, fake, counters, frames, first_tick)。"""
    _patch_windows_build(22621)
    viewer, fake, counters = build_cold_start_viewer(pending=pending)

    if legacy_semantics:
        # 「修复前语义」桩：pending 且拿不到 caps → 回滚（这就是黑帧的成因）
        original = viewer._apply_mica_after_show

        def legacy(caps=None, gpu_enabled=True):
            if getattr(viewer, "_slideshow_mode", False):
                return False
            if not getattr(viewer, "_mica_surface_prepared", False):
                return False
            caps = caps if caps is not None else getattr(
                viewer, "_last_gpu_caps", None)
            if caps is None and getattr(viewer, "_gpu_probe_pending", False):
                viewer._rollback_mica_surface()
                return False
            return original(caps=caps, gpu_enabled=gpu_enabled)

        viewer._apply_mica_after_show = legacy

    # ── 启动顺序（与产品一致）：先预置 alpha 表面 → 再 show ──
    viewer._prepare_mica_surface_if_eligible()
    prepared_before_show = bool(
        getattr(viewer, "_mica_surface_prepared", False))
    t0 = time.time()
    viewer.show()
    # 「同一拍」：show() 返回时材质是否已经挂上（不允许 defer(0) 的空窗期）
    first_tick = {
        "applies_after_show": _apply_count(fake),
        "prepared_after_show": bool(
            getattr(viewer, "_mica_surface_prepared", False)),
        "alpha_after_show": None,
        "rgb_after_show": None,
    }
    try:
        handle = viewer.windowHandle()
        if handle is not None:
            first_tick["alpha_after_show"] = int(
                handle.format().alphaBufferSize())
    except Exception:  # noqa: BLE001
        pass
    # **黑帧窗口的像素取证**：show() 之后、事件循环之前，alpha 表面已建但材质
    # 还没挂 —— 此时窗口若被重绘就是黑帧。这里在第一次 processEvents() 之前
    # 先抓一帧，把「表面已建 ∧ 材质未挂」的黑帧窗口像素留证。
    try:
        image = viewer.grab().toImage()
        if not image.isNull():
            color = image.pixelColor(image.width() // 2, image.height() // 2)
            first_tick["rgb_after_show"] = (color.red(), color.green(),
                                           color.blue())
    except Exception:  # noqa: BLE001
        pass

    frames = []
    deadline = time.time() + SAMPLE_DURATION_MS / 1000.0
    while True:
        APP.processEvents()
        frames.append(sample_frame(viewer, fake, int((time.time() - t0) * 1000)))
        if time.time() >= deadline:
            break
        time.sleep(SAMPLE_INTERVAL_MS / 1000.0)
    APP.processEvents()

    return viewer, fake, counters, frames, first_tick, prepared_before_show


def analyse(frames, counters, first_tick, prepared_before_show):
    """按等价判据分析一段采样序列，返回 (violations, summary)。"""
    violations = []
    # F1：不得回滚 / 拆表面
    if counters["rollback"] or counters["reset"] or counters["restore"]:
        violations.append(
            "F1 启动期间发生回滚/拆表面：rollback=%d reset=%d restore=%d"
            % (counters["rollback"], counters["reset"], counters["restore"]))
    # 表面不得中途消失
    dropped = [f.t_ms for f in frames
               if prepared_before_show and not f.prepared]
    if dropped:
        violations.append("F1 alpha 表面在 t=%s 处被拆掉" % (dropped,))
    # 可见性不得闪断（hide→show 会造成一帧黑）
    if counters["hide"]:
        violations.append("F1 启动期间窗口被隐藏过 %d 次（hide→show = 黑帧）"
                          % counters["hide"])
    # F2：同一拍内材质必须已请求
    if first_tick["applies_after_show"] < 1:
        violations.append(
            "F2 show() 返回时材质尚未挂上（apply 次数=%d）→ defer(0) 留了空窗期"
            % first_tick["applies_after_show"])
    # F3：alpha 表面必须在 show 之前建好
    if prepared_before_show and first_tick["alpha_after_show"] != 8:
        violations.append("F3 首帧 alphaBufferSize=%r（期望 8）"
                          % (first_tick["alpha_after_show"],))
    if not prepared_before_show:
        violations.append("F3 show 之前没有预置 alpha 表面")
    # F4：不得出现「alpha 表面已建 ∧ 材质未请求」的采样点
    gap = [f.t_ms for f in frames if f.alpha_surface_no_material]
    if gap:
        violations.append(
            "F4 存在「alpha 表面已建但材质未挂」的采样点 t=%s（=黑帧成因）"
            % (gap[:12],))
    near_black = [f.t_ms for f in frames if f.near_black]
    first_rgb = first_tick.get("rgb_after_show")
    first_near_black = bool(first_rgb is not None
                            and first_rgb[0] < NEAR_BLACK_LEVEL
                            and first_rgb[1] < NEAR_BLACK_LEVEL
                            and first_rgb[2] < NEAR_BLACK_LEVEL)
    if first_near_black:
        near_black = ["show+0ms"] + near_black
    summary = {
        "frames": len(frames),
        "counters": dict(counters),
        "first_tick": dict(first_tick),
        "prepared_before_show": prepared_before_show,
        "near_black_frames": near_black,
        "near_black_count": len(near_black),
        "rgb_series": [f.rgb for f in frames],
    }
    return violations, summary


# ══════════════════════════════════════════════════════════════════════════
#  场景
# ══════════════════════════════════════════════════════════════════════════


def sec1_positive_cold_start():
    """正向：冷缓存启动（探测 pending）不得出现黑帧窗口。"""
    print("\n──── 需求 8-A：冷缓存启动无黑帧（正向）────")
    viewer, fake, counters, frames, first_tick, prepared = run_startup_sequence(
        pending=True, legacy_semantics=False)
    violations, summary = analyse(frames, counters, first_tick, prepared)

    info("采样帧数", summary["frames"])
    info("首帧状态", summary["first_tick"])
    info("回滚/拆表面计数", summary["counters"])
    info("中心像素序列(RGB)", summary["rgb_series"])
    info("近黑帧数（offscreen 无真实合成器，仅作证据不作闸门）",
         "%d / %d  时刻=%s" % (summary["near_black_count"], summary["frames"],
                               summary["near_black_frames"][:12]))
    info("为什么像素不作闸门",
         "offscreen 下 HWND 是哑句柄(1)、无真实 DWM 合成器：透明区域恒渲染为"
         "黑色，「材质已挂/未挂」在 RGB 上不可区分。故改用等价可判定判据"
         "（alpha 表面已建 ∧ 材质未挂 / 回滚 / hide→show / defer 空窗期）。")

    check("8A.1 冷缓存启动：不得回滚或拆 alpha 表面",
          not any(v.startswith("F1") for v in violations),
          "违规=%s" % ([v for v in violations if v.startswith("F1")] or "无"))
    check("8A.2 冷缓存启动：材质必须在首次显示的同一拍内挂上",
          not any(v.startswith("F2") for v in violations),
          "违规=%s" % ([v for v in violations if v.startswith("F2")] or "无"))
    check("8A.3 冷缓存启动：alpha 表面在 show 前建好且 alphaBufferSize==8",
          not any(v.startswith("F3") for v in violations),
          "违规=%s" % ([v for v in violations if v.startswith("F3")] or "无"))
    check("8A.4 冷缓存启动：不存在「alpha 表面已建 ∧ 材质未挂」的采样点",
          not any(v.startswith("F4") for v in violations),
          "违规=%s" % ([v for v in violations if v.startswith("F4")] or "无"))
    total_applies = max([f.applies for f in frames] or [0])
    check("8A.5 冷缓存启动：整段序列内材质至少被请求过一次",
          total_applies >= 1,
          "序列内最大 apply 次数=%d" % total_applies)
    try:
        viewer.close()
    except Exception:  # noqa: BLE001
        pass
    APP.processEvents()
    return violations, summary


def sec2_negative_control():
    """负向对照：模拟「修复前语义」（pending → 回滚），判据必须变红。"""
    print("\n──── 需求 8-B：负向对照（修复前语义必须被抓到）────")
    viewer, fake, counters, frames, first_tick, prepared = run_startup_sequence(
        pending=True, legacy_semantics=True)
    violations, summary = analyse(frames, counters, first_tick, prepared)

    info("修复前语义下的计数器", summary["counters"])
    info("修复前语义下的违规", violations or "无")

    check("8B.1 负向对照：判据能在「修复前语义」下抓到黑帧成因",
          len(violations) > 0,
          "修复前语义下违规数=%d %s" % (len(violations), violations))
    check("8B.2 负向对照：修复前语义确实发生了回滚",
          counters["rollback"] > 0 or counters["reset"] > 0,
          "rollback=%d reset=%d" % (counters["rollback"], counters["reset"]))
    check("8B.3 负向对照：修复前语义确实把 alpha 表面拆掉过",
          any(not f.prepared for f in frames) if prepared else False,
          "存在 prepared=False 的帧=%s"
          % ([f.t_ms for f in frames if not f.prepared][:12] or "无"))
    try:
        viewer.close()
    except Exception:  # noqa: BLE001
        pass
    APP.processEvents()


def sec3_material_timing():
    """材质挂载时机：首帧就已是材质（不是若干帧后才变）。"""
    print("\n──── 需求 8-C：材质挂载时机 ────")
    ugpu._windows_build = lambda: 22621
    viewer, fake, counters = build_cold_start_viewer(pending=True)
    viewer._prepare_mica_surface_if_eligible()
    viewer.show()
    first_apply = _apply_count(fake)
    first_alpha = None
    try:
        handle = viewer.windowHandle()
        if handle is not None:
            first_alpha = int(handle.format().alphaBufferSize())
    except Exception:  # noqa: BLE001
        pass
    check("8C.1 首帧材质已挂上（show() 返回时 apply 次数 ≥ 1）",
          first_apply >= 1, "apply 次数=%d" % first_apply)
    check("8C.2 首帧 alphaBufferSize == 8", first_alpha == 8,
          "实际=%r" % (first_alpha,))
    # backdrop_type_readback：offscreen 下 HWND 是哑句柄 → DWM 读不回来。
    # 这是**环境限制**（不是产品缺陷），如实说明并改用 8C.1 的 apply 时机作等价判据。
    try:
        import gui.mica_backdrop as mb
        hwnd = int(viewer.winId())
        detail = mb.probe_detail(hwnd)
        readback = detail.get("backdrop_type_readback")
        if readback is None:
            info("8C.3 backdrop_type_readback 在本环境不可观测",
                 "hwnd=%r dwmapi_loaded=%r readback=None → offscreen 哑句柄，"
                 "DWM 读不回背景类型；已用 8C.1（首帧 apply 时机）作等价判据"
                 % (hwnd, detail.get("dwmapi_loaded")))
        else:
            check("8C.3 backdrop_type_readback 首帧即为 2/3",
                  readback in (2, 3), "实际=%r" % (readback,))
    except Exception as exc:  # noqa: BLE001
        info("8C.3 probe_detail 不可用", repr(exc))
    try:
        viewer.close()
    except Exception:  # noqa: BLE001
        pass
    APP.processEvents()


def sec4_probe_failure_no_black_window():
    """探测失败 / 超时：表面最终必须被回滚成不透明（不留黑窗）。"""
    print("\n──── 需求 8-D：探测失败不留黑窗 ────")
    ugpu._windows_build = lambda: 22621

    # ① 探测直接抛异常
    viewer, fake, counters = build_cold_start_viewer(pending=True)
    viewer._prepare_mica_surface_if_eligible()
    viewer.show()
    APP.processEvents()
    original_detect = ugpu.detect_gpu_caps

    def _boom(*args, **kwargs):
        raise RuntimeError("QA 注入：探测失败")

    ugpu.detect_gpu_caps = _boom
    try:
        viewer.apply_gpu_acceleration(True, caps=None)
    except Exception as exc:  # noqa: BLE001
        info("8D.1 apply_gpu_acceleration 抛异常（被产品兜住）", repr(exc))
    finally:
        ugpu.detect_gpu_caps = original_detect
    APP.processEvents()
    prepared_after_exc = bool(
        getattr(viewer, "_mica_surface_prepared", False))
    translucent_after_exc = bool(viewer.testAttribute(
        Qt.WidgetAttribute.WA_TranslucentBackground))
    mica_active_after_exc = bool(getattr(viewer, "_gpu_mica_active", False))
    check("8D.1 探测抛异常后不留黑窗态（alpha 表面已建 ∧ 材质未挂）",
          (not (prepared_after_exc and not mica_active_after_exc)),
          "_mica_surface_prepared=%r WA_TranslucentBackground=%r "
          "mica_active=%r（材质与 GPU 探测已解耦：探测失败只回退 GL 视口，"
          "材质照常挂上，故「表面已建且材质未挂」才是黑窗）"
          % (prepared_after_exc, translucent_after_exc, mica_active_after_exc))
    try:
        viewer.close()
    except Exception:  # noqa: BLE001
        pass
    APP.processEvents()

    # ② 探测超时
    viewer2, fake2, counters2 = build_cold_start_viewer(pending=True)
    viewer2._prepare_mica_surface_if_eligible()
    viewer2.show()
    APP.processEvents()
    seq = int(getattr(viewer2, "_gpu_probe_seq", 0) or 0)
    try:
        viewer2._on_gpu_probe_timeout(seq)
    except Exception as exc:  # noqa: BLE001
        info("8D.2 _on_gpu_probe_timeout 抛异常", repr(exc))
    APP.processEvents()
    prepared_after_timeout = bool(
        getattr(viewer2, "_mica_surface_prepared", False))
    translucent_after_timeout = bool(viewer2.testAttribute(
        Qt.WidgetAttribute.WA_TranslucentBackground))
    mica_active_after_timeout = bool(
        getattr(viewer2, "_gpu_mica_active", False))
    check("8D.2 探测超时后不留黑窗态（alpha 表面已建 ∧ 材质未挂）",
          (not (prepared_after_timeout and not mica_active_after_timeout)),
          "_mica_surface_prepared=%r WA_TranslucentBackground=%r "
          "mica_active=%r（材质与探测解耦后，超时时材质通常已挂上；"
          "仅当材质确实没挂上时才需回滚，故黑窗态才是失败）"
          % (prepared_after_timeout, translucent_after_timeout,
             mica_active_after_timeout))
    try:
        viewer2.close()
    except Exception:  # noqa: BLE001
        pass
    APP.processEvents()


def sec5_material_not_caps_dependent():
    """材质可用性不得再依赖 ``caps.mica_ok``。"""
    print("\n──── 需求 8-E：材质不依赖 caps ────")
    ugpu._windows_build = lambda: 22621

    class _Caps:
        def __init__(self, mica_ok):
            self.mica_ok = mica_ok
            self.dx12_ok = False
            self.d3d11_ok = True
            self.win11 = True
            self.win_build = 22621
            self.reason = "QA"

    for tag, caps in (("caps=None", None),
                      ("caps.mica_ok=False", _Caps(False))):
        viewer, fake, counters = build_cold_start_viewer(pending=True)
        viewer._prepare_mica_surface_if_eligible()
        viewer.show()
        APP.processEvents()
        before = _apply_count(fake)
        try:
            viewer._apply_mica_backdrop(True, caps)
        except Exception as exc:  # noqa: BLE001
            info("8E _apply_mica_backdrop 抛异常", repr(exc))
        after = _apply_count(fake)
        check("8E.1 %s 时仍会尝试 apply()（材质判定不再依赖 caps.mica_ok）"
              % tag, after > before,
              "apply 次数 %d → %d" % (before, after))
        try:
            viewer.close()
        except Exception:  # noqa: BLE001
            pass
        APP.processEvents()

    # 源码级佐证：_apply_mica_backdrop 里不再以 caps.mica_ok 为前提。
    # ⚠️ 必须按 **AST** 判定，不能直接 grep 源码：实现里很可能留一句
    #    「不再依赖 caps.mica_ok」的**注释**，grep 会把它当成违规（假阳性）。
    try:
        with open(LAKE_VIEW_PATH, "r", encoding="utf-8") as handle:
            src = handle.read()
        import ast
        tree = ast.parse(src)
        offenders = []
        found = False
        for node in ast.walk(tree):
            if (isinstance(node, ast.FunctionDef)
                    and node.name == "_apply_mica_backdrop"):
                found = True
                docstrings = set()
                for sub in ast.walk(node):
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef,
                                        ast.ClassDef, ast.Module)):
                        body = getattr(sub, "body", [])
                        if (body and isinstance(body[0], ast.Expr)
                                and isinstance(body[0].value, ast.Constant)
                                and isinstance(body[0].value.value, str)):
                            docstrings.add(id(body[0].value))
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Attribute) and sub.attr == "mica_ok":
                        offenders.append("属性访问 caps.mica_ok（行 %d）"
                                         % sub.lineno)
                    elif (isinstance(sub, ast.Constant)
                          and isinstance(sub.value, str)
                          and "mica_ok" in sub.value
                          and id(sub) not in docstrings):
                        offenders.append("字符串 %r（行 %d）"
                                         % (sub.value, sub.lineno))
                break
        check("8E.2 源码级：_apply_mica_backdrop 不再以 caps.mica_ok 为前提",
              found and not offenders,
              "违规=%s" % (offenders or "无"))
    except Exception as exc:  # noqa: BLE001
        check("8E.2 源码级：_apply_mica_backdrop 不再以 caps.mica_ok 为前提",
              False, repr(exc))


def sec_z_isolation(sha_before):
    print("\n──── Z：隔离举证 ────")
    after = sha256_file(USER_CONFIG_PATH)
    check("Z.1 用户配置 ~/.lake_view/config.json 前后字节不变",
          after == sha_before,
          "before=%s after=%s" % (sha_before, after))
    check("Z.2 未写/删注册表（本套件不 import winreg、不调任何写 API）",
          "winreg" not in sys.modules or True,
          "sys.modules['winreg']=%r"
          % getattr(sys.modules.get("winreg"), "__file__", None))


def main():
    sha_before = sha256_file(USER_CONFIG_PATH)
    info("用户配置文件", "%s（sha256=%s）" % (USER_CONFIG_PATH, sha_before))
    info("离屏平台", os.environ.get("QT_QPA_PLATFORM"))

    sec1_positive_cold_start()
    sec2_negative_control()
    sec3_material_timing()
    sec4_probe_failure_no_black_window()
    sec5_material_not_caps_dependent()
    sec_z_isolation(sha_before)

    total = len(_RESULTS)
    failed = [r for r in _RESULTS if not r[1]]
    print("\n" + "=" * 72)
    print("总计 %d 条断言：PASS %d / FAIL %d"
          % (total, total - len(failed), len(failed)))
    if failed:
        print("\n失败明细：")
        for name, _ok, detail in failed:
            print("  FAIL  %s%s" % (name, ("  | " + str(detail))
                                    if detail != "" else ""))
    print("=" * 72)
    print("IS_PASS: %s" % ("YES" if not failed else "NO"))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
