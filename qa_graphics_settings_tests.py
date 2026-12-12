# -*- coding: utf-8 -*-
"""QA — 图形 / 设置 六项新需求 + 放映零效果的**独立验收套件**（offscreen，零系统变更）。

被测需求（2026-12 用户新增）
---------------------------
  需求 1  滚动条不再用 Win32 原生样式（根因：原生风格下 QSS 的
          ``QScrollBar::handle`` / ``::add-line`` 等 subcontrol 不生效，
          必须先 ``app.setStyle("Fusion")``）
  需求 2  设置页新增「启用模糊透明效果」（config 键 ``blur_transparent``，
          默认 True，**独立于 GPU 加速**）
  需求 3  设置页新增「在全屏模式下禁用模糊透明效果」（config 键
          ``disable_blur_in_fullscreen``，默认 True；此处「全屏」= **窗口全屏**）
  需求 4  修复设置页打开总是朝下（按父窗口中心定位 + availableGeometry 夹取）
  需求 5  修复「Windows 设置 > 应用 > 默认应用」里没有 Lake View 条目
          （深链要求 AUMID 注册在 ``HKCR\\ActivatableClasses\\Class\\<AUMID>``）
  需求 6  打开设置窗口时主窗口保持模糊透明（材质不被重置为 NONE）
  需求 7  放映背景不要有任何效果（无 alpha 表面 / 零次 apply / 不铺薄纱）

鉴别力（discriminative power）设计
----------------------------------
本套件的每条判据都必须能在**未修复的实现**上变红，否则等于没测：

* **需求 1**：offscreen 平台的**默认样式就是 Fusion**，直接测「当前样式是不是
  Fusion」会永远绿。做法是把样式**先强制成原生 ``windowsvista``**（模拟真机上
  「产品没设 Fusion」的真实起点），再让产品启动流程自己跑 —— 产品若正确设置
  Fusion，最终会被覆盖回 Fusion；产品若没设置，就停在原生样式 → 变红。
  同时用「QSS ``::add-line`` 背景色是否真的渲染出来」做**像素级**判据：
  实测 Fusion 渲染出 192 个绿像素，``windowsvista`` / ``windows11`` 渲染出
  **0** 个（原生风格直接忽略该 subcontrol 规则）——这正是用户看到的现象。
* **需求 3**：断言「材质最终状态」而不是「某个函数返回值」，因此无论产品把判定
  放在 ``_mica_eligible_pre_show()`` 还是 ``changeEvent`` 的 WindowStateChange
  分支，判据都成立。**死循环陷阱**用「回滚之后再无 apply」的序列断言来抓。

安全约定（生产机红线）
----------------------
* ``QT_QPA_PLATFORM=offscreen``：全程不弹真实窗口。
* **注册表**：`sys.modules['winreg']` 整体替换为 ``tests/_fake_winreg.py`` 的
  内存假件，并在入口断言 ``__file__ == "<fake-winreg>"``；**不写/删任何注册表**。
* **用户配置**：`~/.lake_view/config.json` **从不被读、也不被写**——构造
  ``AppConfig`` 时临时把 ``os.path.expanduser("~")`` 指向临时目录；套件结束
  用 sha256 证明用户配置文件前后字节不变。
* **产品代码零改动**：套件结束后用 sha256 证明 ``gui/lake_view.py``、
  ``utils/config.py``、``gui/settings_dialog.py``、``LakeViewInstaller.iss``
  前后不变。
* **不删文件**：临时目录只创建不删除（生产机禁止 rm/rmtree）。
* **不跑 build.py / ISCC**：安装包只做**静态文本校验**。

运行：
    py -3 qa_graphics_settings_tests.py
退出码 0 = 全部 PASS；1 = 有 FAIL。
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# ── 假 winreg 必须在 import utils.file_association / gui.settings_dialog 之前装上 ──
from tests._fake_winreg import (  # noqa: E402
    FAKE_FILE_MARKER,
    assert_fake_winreg,
    install_fake_winreg,
)

WINREG = install_fake_winreg()
assert_fake_winreg()

from gui._qt_compat import (  # noqa: E402
    QApplication,
    QDialog,
    QEvent,
    QStyleFactory,
    QTextBrowser,
    QTimer,
    QWidget,
    Qt,
)
import gui.lake_view as lv  # noqa: E402
import utils.config as ucfg  # noqa: E402
import utils.gpu_caps as ugpu  # noqa: E402
from utils.gpu_caps import GpuCaps  # noqa: E402

# ══════════════════════════════════════════════════════════════════════════
#  框架
# ══════════════════════════════════════════════════════════════════════════

_RESULTS = []
TEMP_DIRS = []
APP = QApplication.instance() or QApplication([])

LAKE_VIEW_PATH = os.path.join(ROOT, "gui", "lake_view.py")
CONFIG_PATH = os.path.join(ROOT, "utils", "config.py")
SETTINGS_DIALOG_PATH = os.path.join(ROOT, "gui", "settings_dialog.py")
APP_STYLE_PATH = os.path.join(ROOT, "gui", "app_style.py")
ISS_PATH = os.path.join(ROOT, "LakeViewInstaller.iss")

USER_CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".lake_view", "config.json")

# 产品当前的材质类型（Acrylic=3）；用于「材质有没有被重置」的判据。
_EXPECTED_BACKDROP_TYPE = getattr(lv, "_BACKDROP_TYPE", 3)
# DWMSBT_NONE = 1：材质被重置为「无材质」就是这个值。
_DWMSBT_NONE = 1


def check(name, ok, detail=""):
    """记录并打印一条断言结果。"""
    ok = bool(ok)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + str(detail)) if detail != "" else ""))
    return ok


def info(name, detail=""):
    """打印一条**不计入成败**的诊断信息（用于展示实际调用序列）。"""
    print("INFO  %s%s" % (name, ("  | " + str(detail)) if detail != "" else ""))


def sha256_file(path):
    """文件 sha256（不存在时返回 None）。"""
    if not os.path.exists(path):
        return None
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def tmpdir(prefix):
    """建临时目录（**不删除**：生产机禁止 rm/rmtree）。"""
    path = tempfile.mkdtemp(prefix=prefix)
    TEMP_DIRS.append(path)
    return path


def pump(ms=120):
    """跑一小会儿事件循环（让 ``qt_safe.defer`` 的回调有机会触发）。"""
    end = time.time() + ms / 1000.0
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.003)
    APP.processEvents()


# ══════════════════════════════════════════════════════════════════════════
#  基础设施：临时配置 / 假云母
# ══════════════════════════════════════════════════════════════════════════


def make_temp_config(**overrides):
    """造一个**只落盘到临时目录**的 ``AppConfig``。

    构造期间临时把 ``os.path.expanduser("~")`` 指向临时目录，用户真实配置
    ``~/.lake_view/config.json`` **既不会被读也不会被写**。
    """
    tmp = tmpdir("qa_gfx_cfg_")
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
    # 双保险：即便有别的路径读到了用户目录，落盘路径也已指向临时目录
    cfg.config_dir = tmp
    cfg.config_file = os.path.join(tmp, "config.json")
    for key, value in overrides.items():
        if key in ("gpu_acceleration", "blur_transparent",
                   "disable_blur_in_fullscreen"):
            setter = getattr(cfg, "set_%s" % key, None)
            if callable(setter):
                setter(value)
    return cfg


class FakeBackdrop:
    """记录 ``apply`` / ``remove`` 调用的内存假云母（绝不碰真实 dwmapi）。"""

    def __init__(self, ok=True):
        self.calls = []
        self.applied = False
        self.last_error = ""
        self._ok = bool(ok)
        self._hwnd = 0

    @property
    def hwnd(self):
        """与真实 ``MicaBackdrop.hwnd`` 一致：是**属性**不是方法。"""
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
    """``gui.mica_backdrop`` 的替身：所有新建的 MicaBackdrop 都是假件。"""

    def __init__(self):
        self.instances = []

    def MicaBackdrop(self):  # noqa: N802 - 与真实 API 同名
        inst = FakeBackdrop()
        self.instances.append(inst)
        return inst


def fake_caps(mica_ok=True, build=22621):
    """能力快照（mica_ok=True 表示「机器支持云母」，排除能力因素干扰）。"""
    return GpuCaps(platform_ok=True, win_build=build,
                   win11=bool(build >= 22000), d3d11_feature_level=0xB100,
                   d3d11_ok=True, dx12_ok=True, mica_ok=bool(mica_ok),
                   adapter_name="QA 测试显卡", reason="QA 快照")


def make_viewer(config=None, slideshow=False):
    """构造一个离屏的 ``LakeViewViewer``（不显示、不触网、不写盘）。"""
    cfg = config if config is not None else make_temp_config()
    saved = ucfg.AppConfig
    ucfg.AppConfig = lambda: cfg
    try:
        viewer = lv.LakeViewViewer(defer_show=True)
    finally:
        ucfg.AppConfig = saved
    viewer.config = cfg
    viewer._settings_dialog = None
    viewer._slideshow_mode = bool(slideshow)
    return viewer


def arm_material(viewer, backdrop=None):
    """把 viewer 置为「材质已生效」的初始状态，返回记录调用的假云母。"""
    fake = backdrop if backdrop is not None else FakeBackdrop()
    fake.applied = True
    fake._hwnd = 12345
    module = FakeMicaModule()
    module.instances.append(fake)
    viewer._mica_module_ref = module
    viewer._mica_backdrop = fake
    viewer._mica_surface_prepared = True
    viewer._mica_surface_shown = True
    viewer._gpu_mica_active = True
    return fake


def backdrop_calls(backdrop):
    """返回假云母的调用序列（归一化成可读文本）。"""
    out = []
    for call in backdrop.calls:
        if call[0] == "apply":
            out.append("apply(backdrop=%s)" % call[3])
        elif call[0] == "rollback":
            out.append("rollback:%s" % call[1])
        else:
            out.append("remove()")
    return out


def destructive_ops(calls):
    """挑出「破坏材质」的调用：remove() 或 apply(backdrop=DWMSBT_NONE)。"""
    out = []
    for call in calls:
        if call[0] == "remove":
            out.append("remove()")
        elif call[0] == "apply" and call[3] == _DWMSBT_NONE:
            out.append("apply(backdrop=1/DWMSBT_NONE)")
    return out


# ══════════════════════════════════════════════════════════════════════════
#  需求 2 / 3 —— config 契约
# ══════════════════════════════════════════════════════════════════════════


def sec1_config_contract():
    """需求 2/3 的配置契约：四方法存在、默认值 True、写读一致、互不干扰。"""
    print("\n──── 需求 2/3：config 契约 ────")

    # ① 四个方法必须存在
    for name in ("is_blur_transparent", "set_blur_transparent",
                 "is_disable_blur_in_fullscreen",
                 "set_disable_blur_in_fullscreen"):
        func = getattr(ucfg.AppConfig, name, None)
        check("1.1 AppConfig.%s 存在且可调用" % name, callable(func),
              "type=%s" % type(func).__name__)

    # ② 默认值均为 True（**实测**：全新临时目录里没有任何 config.json）
    cfg = make_temp_config()
    try:
        default_blur = cfg.is_blur_transparent()
    except Exception as exc:  # noqa: BLE001
        default_blur = "ERR:%r" % (exc,)
    try:
        default_full = cfg.is_disable_blur_in_fullscreen()
    except Exception as exc:  # noqa: BLE001
        default_full = "ERR:%r" % (exc,)
    check("1.2a 默认 is_blur_transparent() is True", default_blur is True,
          "实际=%r" % (default_blur,))
    check("1.2b 默认 is_disable_blur_in_fullscreen() is True",
          default_full is True, "实际=%r" % (default_full,))

    # ③ 写入 → 读回一致（且落盘在临时目录）
    #    注意：方法尚未实现时**不能崩**，要记成 FAIL 让整套继续跑完。
    def _get(cfg, name):
        func = getattr(cfg, name, None)
        if not callable(func):
            return "ERR:no_such_method:%s" % name
        try:
            return func()
        except Exception as exc:  # noqa: BLE001
            return "ERR:%r" % (exc,)

    def _set(cfg, name, value):
        func = getattr(cfg, name, None)
        if not callable(func):
            return False
        try:
            func(value)
            return True
        except Exception:  # noqa: BLE001
            return False

    _set(cfg, "set_blur_transparent", False)
    check("1.3a set_blur_transparent(False) → 读回 False",
          _get(cfg, "is_blur_transparent") is False,
          "实际=%r" % (_get(cfg, "is_blur_transparent"),))
    _set(cfg, "set_blur_transparent", True)
    check("1.3b set_blur_transparent(True) → 读回 True",
          _get(cfg, "is_blur_transparent") is True,
          "实际=%r" % (_get(cfg, "is_blur_transparent"),))
    _set(cfg, "set_disable_blur_in_fullscreen", False)
    check("1.3c set_disable_blur_in_fullscreen(False) → 读回 False",
          _get(cfg, "is_disable_blur_in_fullscreen") is False,
          "实际=%r" % (_get(cfg, "is_disable_blur_in_fullscreen"),))
    _set(cfg, "set_disable_blur_in_fullscreen", True)
    check("1.3d set_disable_blur_in_fullscreen(True) → 读回 True",
          _get(cfg, "is_disable_blur_in_fullscreen") is True,
          "实际=%r" % (_get(cfg, "is_disable_blur_in_fullscreen"),))

    # ④ 落盘路径必须在临时目录（不得污染用户配置）
    check("1.4 配置落盘在临时目录", cfg.config_file.startswith(cfg.config_dir)
          and cfg.config_dir in TEMP_DIRS,
          "config_file=%s" % cfg.config_file)

    # ⑤ 落盘后重新加载仍一致（真·持久化，不是只改内存）
    reloaded = None
    try:
        saved = ucfg.AppConfig
        real_expanduser = os.path.expanduser

        def _fake_expanduser(path):
            if path == "~" or path.startswith("~/"):
                return cfg.config_dir + path[1:]
            return real_expanduser(path)

        os.path.expanduser = _fake_expanduser
        try:
            reloaded = ucfg.AppConfig()
        finally:
            os.path.expanduser = real_expanduser
            ucfg.AppConfig = saved
        reloaded.config_dir = cfg.config_dir
        reloaded.config_file = cfg.config_file
    except Exception as exc:  # noqa: BLE001
        reloaded = None
        info("1.5 重新加载配置失败", repr(exc))
    if reloaded is not None:
        check("1.5 重新加载后 blur_transparent 仍为 True",
              _get(reloaded, "is_blur_transparent") is True,
              "实际=%r" % (_get(reloaded, "is_blur_transparent"),))
        check("1.5 重新加载后 disable_blur_in_fullscreen 仍为 True",
              _get(reloaded, "is_disable_blur_in_fullscreen") is True,
              "实际=%r" % (_get(reloaded, "is_disable_blur_in_fullscreen"),))

    # ⑥ 两键互不干扰
    cfg2 = make_temp_config()
    _set(cfg2, "set_blur_transparent", False)
    check("1.6a 关 blur_transparent 不影响 disable_blur_in_fullscreen",
          _get(cfg2, "is_disable_blur_in_fullscreen") is True,
          "实际=%r" % (_get(cfg2, "is_disable_blur_in_fullscreen"),))
    _set(cfg2, "set_blur_transparent", True)
    _set(cfg2, "set_disable_blur_in_fullscreen", False)
    check("1.6b 关 disable_blur_in_fullscreen 不影响 blur_transparent",
          _get(cfg2, "is_blur_transparent") is True,
          "实际=%r" % (_get(cfg2, "is_blur_transparent"),))

    # ⑦ 与 GPU 加速键互不干扰（需求 2：「独立于 GPU 加速」）
    cfg3 = make_temp_config()
    cfg3.set_gpu_acceleration(True)
    check("1.7a 开 GPU 加速不影响 blur_transparent",
          _get(cfg3, "is_blur_transparent") is True,
          "实际=%r" % (_get(cfg3, "is_blur_transparent"),))
    cfg3.set_gpu_acceleration(False)
    check("1.7b 关 GPU 加速不影响 blur_transparent",
          _get(cfg3, "is_blur_transparent") is True,
          "实际=%r" % (_get(cfg3, "is_blur_transparent"),))
    _set(cfg3, "set_blur_transparent", False)
    check("1.7c 关 blur_transparent 不影响 GPU 加速",
          cfg3.is_gpu_acceleration() is False,
          "实际=%r" % (cfg3.is_gpu_acceleration(),))


# ══════════════════════════════════════════════════════════════════════════
#  需求 2 / 3 —— 产品接线（行为级）
# ══════════════════════════════════════════════════════════════════════════


def _patch_windows_build(value=22621):
    """把 ``utils.gpu_caps._windows_build`` 固定成 Win11 22621。

    否则在 Win10 机器上 ``_mica_eligible_pre_show()`` 会因为系统版本直接返回
    False，测的就不是「产品接线」而是「操作系统版本」了。
    """
    ugpu._windows_build = lambda: value


def _eligible(viewer):
    """调用 ``_mica_eligible_pre_show()`` 并把异常转成可断言的值。"""
    try:
        return viewer._mica_eligible_pre_show()
    except Exception as exc:  # noqa: BLE001
        return "ERR:%r" % (exc,)


def _set_fullscreen(viewer, fullscreen):
    """把窗口切到全屏 / 退出全屏，并**显式**投递一次 WindowStateChange。

    显式投递是为了确定性：offscreen 下 Qt 不保证自动派发窗口状态事件。

    ⚠️ 这里的「全屏」= **F11 全屏 / 菜单「查看 → 全屏」**
    （``showFullScreen()``），**不是**窗口最大化（``isMaximized()``）——
    用户 2026-12-12 澄清。
    产品侧判定用 ``isFullScreen()`` 或 ``windowState() & WindowFullScreen``。
    """
    state = (Qt.WindowState.WindowFullScreen if fullscreen
             else Qt.WindowState.WindowNoState)
    try:
        viewer.setWindowState(state)
    except Exception:  # noqa: BLE001
        pass
    APP.processEvents()
    try:
        viewer.changeEvent(QEvent(QEvent.Type.WindowStateChange))
    except Exception:  # noqa: BLE001
        pass
    APP.processEvents()


def _material_active(viewer, backdrop):
    """材质当前是否「生效中」。

    权威判据 = alpha 表面仍在（``_mica_surface_prepared``）**且** 假云母没有被
    移除过（``backdrop.applied``）。
    """
    return bool(getattr(viewer, "_mica_surface_prepared", False)) and \
        bool(getattr(backdrop, "applied", False))


def _last_remove_index(calls):
    """调用序列里最后一次 ``remove()`` 的下标（没有则 -1）。"""
    index = -1
    for i, call in enumerate(calls):
        if call[0] == "remove":
            index = i
    return index


def _instrument_rollbacks(viewer, fake):
    """给 viewer 的「回滚类」方法打标记。

    回滚**不一定**表现为 ``backdrop.remove()``（``_rollback_mica_surface()``
    走的是 ``_reset_mica_surface()``，只把 ``_mica_surface_prepared`` 置回
    False，不动云母实例）。所以要在方法层打标记，才能可靠地回答
    「回滚之后有没有又挂回去」。
    """
    for name in ("_rollback_mica_surface", "_restore_mica",
                 "_reset_mica_surface"):
        original = getattr(viewer, name, None)
        if not callable(original):
            continue

        def _make(orig=original, tag=name):
            def wrapper(*args, **kwargs):
                fake.calls.append(("rollback", tag, None, None))
                return orig(*args, **kwargs)
            return wrapper

        try:
            setattr(viewer, name, _make())
        except Exception:  # noqa: BLE001
            pass


def _last_rollback_index(calls):
    """调用序列里最后一次回滚标记的下标（没有则 -1）。"""
    index = -1
    for i, call in enumerate(calls):
        if call[0] == "rollback":
            index = i
    return index


def sec2_product_wiring():
    """需求 2/3 的产品接线：材质启用/禁用判据 + 死循环陷阱。"""
    print("\n──── 需求 2/3：产品接线（行为级）────")
    _patch_windows_build(22621)

    # ── ① 非全屏 + disable_blur_in_fullscreen=True → 材质启用 ──
    cfg = make_temp_config()
    if callable(getattr(cfg, "set_blur_transparent", None)):
        cfg.set_blur_transparent(True)
    if callable(getattr(cfg, "set_disable_blur_in_fullscreen", None)):
        cfg.set_disable_blur_in_fullscreen(True)
    viewer = make_viewer(cfg, slideshow=False)
    got = _eligible(viewer)
    check("2.1 ① 非全屏 + disable=True → _mica_eligible_pre_show() 为 True",
          got is True, "实际=%r" % (got,))

    # ── ④ 放映态恒 False（无论两个开关取什么值）──
    for blur in (True, False):
        for disable in (True, False):
            cfg_s = make_temp_config()
            if callable(getattr(cfg_s, "set_blur_transparent", None)):
                cfg_s.set_blur_transparent(blur)
            if callable(getattr(cfg_s, "set_disable_blur_in_fullscreen", None)):
                cfg_s.set_disable_blur_in_fullscreen(disable)
            v = make_viewer(cfg_s, slideshow=True)
            got_s = _eligible(v)
            check("2.2 ④ 放映态恒 False (blur=%s, disable=%s)"
                  % (blur, disable), got_s is False, "实际=%r" % (got_s,))

    # ── 需求 2：「模糊透明」独立于 GPU 加速 ──
    cfg_g = make_temp_config()
    cfg_g.set_gpu_acceleration(False)
    if callable(getattr(cfg_g, "set_blur_transparent", None)):
        cfg_g.set_blur_transparent(True)
    v_g = make_viewer(cfg_g, slideshow=False)
    got_g = _eligible(v_g)
    check("2.3 需求2：GPU 关闭 + blur=True → 仍可启用材质",
          got_g is True, "实际=%r" % (got_g,))

    cfg_g2 = make_temp_config()
    cfg_g2.set_gpu_acceleration(True)
    if callable(getattr(cfg_g2, "set_blur_transparent", None)):
        cfg_g2.set_blur_transparent(False)
    v_g2 = make_viewer(cfg_g2, slideshow=False)
    got_g2 = _eligible(v_g2)
    check("2.4 需求2：blur=False → 材质禁用（首道守卫是 is_blur_transparent）",
          got_g2 is False, "实际=%r" % (got_g2,))

    # ── ②③ 全屏：材质最终状态（changeEvent 路径）──
    def _scenario(maximized, disable):
        cfg_x = make_temp_config()
        cfg_x.set_gpu_acceleration(True)
        if callable(getattr(cfg_x, "set_blur_transparent", None)):
            cfg_x.set_blur_transparent(True)
        if callable(getattr(cfg_x, "set_disable_blur_in_fullscreen", None)):
            cfg_x.set_disable_blur_in_fullscreen(disable)
        v = make_viewer(cfg_x, slideshow=False)
        fake = arm_material(v)
        _instrument_rollbacks(v, fake)
        v._last_gpu_caps = fake_caps(True)
        # ⚠️ 必须**显示**窗口：``_rollback_mica_surface()`` 只在 isVisible() 为真时
        # 才走 hide→show，而 show 会触发 showEvent → ``_defer(0,
        # _apply_mica_after_show)`` —— 这正是「回滚后材质又被重挂」的死循环陷阱。
        # 窗口不显示的话陷阱根本不触发，测了等于没测。
        try:
            v.show()
        except Exception:  # noqa: BLE001
            pass
        pump(150)                      # 先让挂起的 defer 回调落地
        before = list(fake.calls)
        _set_fullscreen(v, maximized)
        pump(400)                      # 关键：让 showEvent 里的 defer 触发
        delta = fake.calls[len(before):]
        return v, fake, before, delta

    # ② 全屏 + disable=True → 材质必须禁用
    v2, fake2, before2, delta2 = _scenario(True, True)
    active2 = _material_active(v2, fake2)
    check("2.5 ② 全屏 + disable=True → 材质最终禁用", active2 is False,
          "surface_prepared=%r backdrop.applied=%r delta=%s"
          % (getattr(v2, "_mica_surface_prepared", None),
             getattr(fake2, "applied", None), backdrop_calls(fake2)[len(before2):]))

    # ② 死循环陷阱：``_rollback_mica_surface()`` 内部 hide→show，
    #    show 会触发 ``showEvent`` → ``_defer(0, _apply_mica_after_show)``，
    #    若没有抑制标志，刚回滚的材质会被**重新挂回来**。
    #    判据：整条调用序列里，**最后一次回滚之后**不得再出现 apply。
    ops2 = backdrop_calls(fake2)
    last_rb2 = _last_rollback_index(fake2.calls)
    if last_rb2 < 0:
        check("2.6 ② 死循环陷阱：回滚之后不得再出现 apply", True,
              "本次未发生回滚（条件不适用；见 2.5/2.6b）| 序列=%s" % (ops2,))
    else:
        applies_after_rollback2 = [op for op in ops2[last_rb2 + 1:]
                                    if op.startswith("apply")]
        check("2.6 ② 死循环陷阱：回滚之后不得再出现 apply",
              not applies_after_rollback2,
              "整条序列=%s  回滚后残留=%s" % (ops2, applies_after_rollback2))
    check("2.6b ② 全屏禁用后：alpha 表面必须已回滚（_mica_surface_prepared=False）",
          getattr(v2, "_mica_surface_prepared", None) is False,
          "_mica_surface_prepared=%r 整条序列=%s"
          % (getattr(v2, "_mica_surface_prepared", None), ops2))

    # ③ 全屏 + disable=False → 用户要求「全屏时保留」材质
    v3, fake3, before3, delta3 = _scenario(True, False)
    active3 = _material_active(v3, fake3)
    check("2.7 ③ 全屏 + disable=False → 材质保持启用", active3 is True,
          "surface_prepared=%r backdrop.applied=%r delta=%s"
          % (getattr(v3, "_mica_surface_prepared", None),
             getattr(fake3, "applied", None), backdrop_calls(fake3)[len(before3):]))
    check("2.8 ③ 全屏 + disable=False → 不得 remove 材质",
          not any(c[0] == "remove" for c in delta3),
          "delta=%s" % (backdrop_calls(fake3)[len(before3):],))

    # 还原（从全屏退回普通） + disable=True → 材质必须恢复
    v4, fake4, before4, _ = _scenario(True, True)
    _set_fullscreen(v4, False)
    pump(300)
    delta4 = fake4.calls[len(before4):]
    active4 = _material_active(v4, fake4)
    check("2.9 还原 + disable=True → 材质恢复启用", active4 is True,
          "surface_prepared=%r backdrop.applied=%r delta=%s"
          % (getattr(v4, "_mica_surface_prepared", None),
             getattr(fake4, "applied", None), backdrop_calls(fake4)[len(before4):]))
    check("2.10 还原 + disable=True → 必须重新 apply 一次材质",
          any(c[0] == "apply" for c in delta4),
          "delta=%s" % (backdrop_calls(fake4)[len(before4):],))
    # 反向死循环：还原后 apply 之后不得又被 remove（材质被二次撤销）
    ops4 = backdrop_calls(fake4)
    last_apply4 = max([i for i, op in enumerate(ops4) if op.startswith("apply")],
                       default=-1)
    removes_after_apply4 = [op for op in ops4[last_apply4 + 1:]
                             if op == "remove()"]
    check("2.10b 还原后：最后一次 apply 之后不得再 remove",
          not removes_after_apply4,
          "整条序列=%s 残留=%s" % (ops4, removes_after_apply4))

    # 非全屏 + disable=True → 不得动材质
    v5, fake5, before5, delta5 = _scenario(False, True)
    active5 = _material_active(v5, fake5)
    check("2.11 非全屏 + disable=True → 材质保持启用", active5 is True,
          "surface_prepared=%r backdrop.applied=%r"
          % (getattr(v5, "_mica_surface_prepared", None),
             getattr(fake5, "applied", None)))
    check("2.12 非全屏 + disable=True → 不得改动材质",
          not destructive_ops(delta5),
          "delta=%s" % (backdrop_calls(fake5)[len(before5):],))

    # ── 源码级断言：_slideshow_mode 守卫不得含 disable_blur_in_fullscreen ──
    try:
        with open(LAKE_VIEW_PATH, "r", encoding="utf-8") as handle:
            src = handle.read()
        tree = ast.parse(src)
        offenders = []
        guard_count = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.If):
                continue
            seg = ast.get_source_segment(src, node) or ""
            test_seg = ast.get_source_segment(src, node.test) or ""
            if "_slideshow_mode" not in test_seg:
                continue
            guard_count += 1
            if "disable_blur_in_fullscreen" in seg:
                offenders.append("line %d: %s"
                                 % (node.lineno, seg.splitlines()[0][:120]))
        check("2.13 _slideshow_mode 守卫不含 disable_blur_in_fullscreen",
              guard_count > 0 and not offenders,
              "守卫数=%d 违规=%s" % (guard_count, offenders or "无"))
    except Exception as exc:  # noqa: BLE001
        check("2.13 _slideshow_mode 守卫不含 disable_blur_in_fullscreen",
              False, "解析失败: %r" % (exc,))


# ══════════════════════════════════════════════════════════════════════════
#  需求 7 —— 放映零效果
# ══════════════════════════════════════════════════════════════════════════


def sec3_slideshow_zero_effect():
    """需求 7：放映态不得有任何背景效果，且不受需求 3 的开关影响。"""
    print("\n──── 需求 7：放映背景零效果 ────")

    for disable in (True, False):
        cfg = make_temp_config()
        cfg.set_gpu_acceleration(True)
        if callable(getattr(cfg, "set_blur_transparent", None)):
            cfg.set_blur_transparent(True)
        if callable(getattr(cfg, "set_disable_blur_in_fullscreen", None)):
            cfg.set_disable_blur_in_fullscreen(disable)
        viewer = make_viewer(cfg, slideshow=True)
        module = FakeMicaModule()
        viewer._mica_module_ref = module
        viewer._mica_backdrop = None

        # 把所有「可能挂云母」的入口都走一遍
        try:
            viewer.apply_gpu_acceleration(True, caps=fake_caps(True))
        except Exception as exc:  # noqa: BLE001
            info("3.x apply_gpu_acceleration 抛异常", repr(exc))
        try:
            viewer._prepare_mica_surface_if_eligible()
        except Exception as exc:  # noqa: BLE001
            info("3.x _prepare_mica_surface_if_eligible 抛异常", repr(exc))
        try:
            viewer._apply_mica_after_show(caps=fake_caps(True))
        except Exception as exc:  # noqa: BLE001
            info("3.x _apply_mica_after_show 抛异常", repr(exc))
        try:
            viewer._recreate_for_mica(True, caps=fake_caps(True))
        except Exception as exc:  # noqa: BLE001
            info("3.x _recreate_for_mica 抛异常", repr(exc))
        pump(250)

        all_calls = []
        for inst in module.instances:
            all_calls.extend(inst.calls)
        applies = [c for c in all_calls if c[0] == "apply"]

        check("3.1 放映态零次 MicaBackdrop.apply() (disable=%s)" % disable,
              len(applies) == 0,
              "apply 次数=%d 序列=%s" % (len(applies),
                                        [backdrop_calls(i) for i in module.instances]))

        check("3.2 放映态 _mica_surface_prepared 为 False (disable=%s)"
              % disable,
              getattr(viewer, "_mica_surface_prepared", None) is False,
              "实际=%r" % (getattr(viewer, "_mica_surface_prepared", None),))

        # alpha 表面：offscreen 下 windowHandle().format().alphaBufferSize()
        # 返回 -1（无意义），因此用等价的「未设 WA_TranslucentBackground」判据；
        # 若能拿到有意义的 alphaBufferSize，再叠加 alphaBufferSize == 0。
        translucent = bool(viewer.testAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground))
        alpha_size = None
        try:
            handle = viewer.windowHandle()
            if handle is not None:
                alpha_size = int(handle.format().alphaBufferSize())
        except Exception:  # noqa: BLE001
            alpha_size = None
        alpha_ok = (not translucent)
        if alpha_size is not None and alpha_size >= 0:
            alpha_ok = alpha_ok and (alpha_size == 0)
        check("3.3 放映态无 alpha 表面 (disable=%s)" % disable, alpha_ok,
              "WA_TranslucentBackground=%r alphaBufferSize=%r"
              % (translucent, alpha_size))

        # 薄纱：菜单栏 / 状态栏样式表不得含 rgba( 半透明底色
        menubar_qss = viewer.menuBar().styleSheet() or ""
        status = getattr(viewer, "status_bar", None)
        status_qss = (status.styleSheet() or "") if status is not None else ""
        check("3.4 放映态菜单栏样式表不含 rgba( (disable=%s)" % disable,
              "rgba(" not in menubar_qss, "menubar=%r" % menubar_qss[:160])
        check("3.5 放映态状态栏样式表不含 rgba( (disable=%s)" % disable,
              "rgba(" not in status_qss, "status=%r" % status_qss[:160])

        check("3.6 放映态 _gpu_mica_active 为 False (disable=%s)" % disable,
              getattr(viewer, "_gpu_mica_active", None) is False,
              "实际=%r" % (getattr(viewer, "_gpu_mica_active", None),))

        # 背景纯色不透光：中央内容区不得铺半透明底色
        central = viewer.centralWidget()
        central_qss = (central.styleSheet() or "") if central is not None else ""
        check("3.7 放映态中央内容区样式表不含 rgba( (disable=%s)" % disable,
              "rgba(" not in central_qss, "central=%r" % central_qss[:160])

        # 放映是全屏窗口：全屏后同样不得有 alpha 表面 / 不得挂材质
        try:
            viewer.showFullScreen()
            pump(150)
        except Exception:  # noqa: BLE001
            pass
        all_calls2 = []
        for inst in module.instances:
            all_calls2.extend(inst.calls)
        applies2 = [c for c in all_calls2 if c[0] == "apply"]
        check("3.8 放映全屏后仍然零次 MicaBackdrop.apply() (disable=%s)"
              % disable, len(applies2) == 0,
              "apply 次数=%d" % len(applies2))
        check("3.9 放映全屏后仍无 alpha 表面 (disable=%s)" % disable,
              not bool(viewer.testAttribute(
                  Qt.WidgetAttribute.WA_TranslucentBackground)),
              "WA_TranslucentBackground=%r"
              % viewer.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        try:
            viewer.showNormal()
        except Exception:  # noqa: BLE001
            pass


# ══════════════════════════════════════════════════════════════════════════
#  需求 4 —— 设置页定位
# ══════════════════════════════════════════════════════════════════════════


def _placement_judgement(dialog, parent, avail, tol_center=12, slack=1):
    """判定「设置页定位」是否合格。

    判据（按需求 4 的修法原文）：
      ① ``dialog.frameGeometry()`` **完全落在** ``avail``（availableGeometry）内；
      ② 中心与「父窗口中心（按可用区域夹取后的期望值）」偏差 ≤ 容差。

    ``slack``：允许 1px 的技术性越界（夹取公式的 off-by-one 不该被判失败）。
    当前实现把对话框**客户区**（不含窗口边框）塞进可用区，导致 **frameGeometry
    溢出 2px**（例如 right=801 > 799），这才是判据 ① 的真实区分点。

    Returns:
        tuple[bool, str]: (是否合格, 可读诊断)
    """
    fg = dialog.frameGeometry()
    pg = parent.frameGeometry()
    overflow = max(avail.left() - fg.left(), avail.top() - fg.top(),
                    fg.right() - avail.right(), fg.bottom() - avail.bottom())
    inside = overflow <= slack
    width = fg.width()
    height = fg.height()
    exp_cx = min(max(pg.center().x(), avail.left() + width // 2),
                 avail.right() - width // 2)
    exp_cy = min(max(pg.center().y(), avail.top() + height // 2),
                 avail.bottom() - height // 2)
    dx = abs(fg.center().x() - exp_cx)
    dy = abs(fg.center().y() - exp_cy)
    centered = dx <= tol_center and dy <= tol_center
    detail = ("frame=%s avail=%s parent.frame=%s 期望中心=(%d,%d) "
              "实际中心=(%d,%d) 偏差=(%d,%d) 越界=%dpx(容差%d) inside=%s "
              "centered=%s"
              % (fg, avail, pg, exp_cx, exp_cy, fg.center().x(),
                 fg.center().y(), dx, dy, overflow, slack, inside, centered))
    return bool(inside and centered), detail


def sec4_settings_positioning():
    """需求 4：设置对话框必须落在 availableGeometry 内且居中于父窗口。

    鉴别力设计：除正向外，还跑一个**负向对照** —— 造一个「总是朝下」的坏变体
    （showEvent 里把窗口挪到屏幕底部），用**同一套判据**去判定它必须判为不合格。
    判据若区分不了好坏，说明判据本身没用（那样才该改判据，不是改产品）。
    """
    print("\n──── 需求 4：设置页定位 ────")
    try:
        from gui.settings_dialog import SettingsDialog
    except Exception as exc:  # noqa: BLE001
        check("4.0 SettingsDialog 可导入", False, repr(exc))
        return

    screen = APP.primaryScreen()
    if screen is None:
        check("4.0 可用屏幕存在", False, "primaryScreen() 为 None")
        return
    avail = screen.availableGeometry()
    info("4.x offscreen availableGeometry", "%s" % (avail,))

    # ── 负向对照：故意「总是朝下」的坏变体 ──
    class _BottomDialog(QDialog):
        """负向对照：showEvent 里把窗口挪到屏幕底部（模拟用户报的「总是朝下」）。"""

        def showEvent(self, event):
            super().showEvent(event)
            self.setGeometry(avail.left(), avail.bottom() - self.height(),
                             self.width(), self.height())

    bad_parent = QWidget()
    bad_parent.setMinimumSize(0, 0)
    bad_parent.resize(420, 300)
    bad_parent.setGeometry(avail.center().x() - 200, avail.center().y() - 150,
                           420, 300)
    bad_parent.show()
    pump(60)
    bad = _BottomDialog(bad_parent)
    bad.resize(560, 520)
    bad.show()
    pump(60)
    bad_ok, bad_detail = _placement_judgement(bad, bad_parent, avail)
    check("4.0 负向对照：判据能把「总是朝下」的坏变体判为不合格",
          bad_ok is False,
          ("判据正确识别出坏变体 | " if bad_ok is False
           else "判据无法区分好坏（判据本身失效）！") + bad_detail)
    try:
        bad.close()
        bad_parent.close()
    except Exception:  # noqa: BLE001
        pass
    pump(40)

    cfg = make_temp_config()
    viewer = make_viewer(cfg, slideshow=False)
    # 解除 800x600 的最小尺寸限制，才能把小父窗口放到屏幕边缘复现问题
    try:
        viewer.setMinimumSize(0, 0)
    except Exception:  # noqa: BLE001
        pass
    viewer.resize(420, 300)

    scenarios = (
        ("S1 父窗口居中（无需夹取）",
         avail.center().x() - 200, avail.center().y() - 150),
        ("S2 父窗口贴右下角（需夹取）",
         avail.right() - 260, avail.bottom() - 160),
    )
    for tag, px, py in scenarios:
        viewer.setGeometry(px, py, 420, 300)
        viewer.show()
        pump(80)
        dialog = None
        try:
            dialog = SettingsDialog(viewer, viewer)
            dialog.show()
            pump(150)
            ok, detail = _placement_judgement(dialog, viewer, avail)
            check("4.1 %s → frameGeometry 落在 availableGeometry 内且居中于父窗口"
                  % tag, ok, detail)
        except Exception as exc:  # noqa: BLE001
            check("4.1 %s → frameGeometry 落在 availableGeometry 内且居中于父窗口"
                  % tag, False, "异常: %r" % (exc,))
        finally:
            try:
                if dialog is not None:
                    dialog.close()
                    dialog.deleteLater()
            except Exception:  # noqa: BLE001
                pass
            pump(60)

    # 结构性判据：设置页必须**显式**按父窗口中心定位并用 availableGeometry 夹取
    try:
        with open(SETTINGS_DIALOG_PATH, "r", encoding="utf-8") as handle:
            sd_src = handle.read()
        has_avail = "availableGeometry" in sd_src
        has_geom = ("frameGeometry" in sd_src) or ("geometry()" in sd_src)
        has_move = ("move(" in sd_src) or ("setGeometry(" in sd_src)
        check("4.2 源码级：设置页显式按父窗口中心定位 + availableGeometry 夹取",
              has_avail and has_geom and has_move,
              "availableGeometry=%s frameGeometry/geometry=%s move/setGeometry=%s"
              % (has_avail, has_geom, has_move))
    except Exception as exc:  # noqa: BLE001
        check("4.2 源码级：设置页显式按父窗口中心定位 + availableGeometry 夹取",
              False, repr(exc))

    try:
        viewer.close()
    except Exception:  # noqa: BLE001
        pass
    pump(60)


# ══════════════════════════════════════════════════════════════════════════
#  需求 5 —— 安装脚本静态校验
# ══════════════════════════════════════════════════════════════════════════


def _strip_iss_comments(text):
    """去掉 Inno Setup 的**整行注释**（首个非空白字符是 ``;`` 的行）。

    ⚠️ 不能把行内的 ``;`` 当注释：在 ``[Registry]`` 段里 ``;`` 是**字段分隔符**
    （``Root: HKCU; Subkey: "..."; ValueData: "..."``）。若按注释截断，字段会
    全被切掉，解析结果永远是空。
    """
    out = []
    for line in text.splitlines():
        if line.strip().startswith(";"):
            continue
        out.append(line.rstrip())
    return "\n".join(out)


def _unquote(value):
    """去掉一层成对引号，并还原 Inno Setup 的 ``""`` 转义。"""
    value = value.strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    return value.replace('""', '"')


def _parse_registry_entries(clean_text):
    """解析 ``[Registry]`` 段里形如
    ``Root: HKCU; Subkey: "..."; ValueType: string; ValueName: "..."; ValueData: "..."``
    的条目，返回 list[dict]。

    ``;`` 在本段是**字段分隔符**，不是注释。
    """
    entries = []
    in_section = False
    for raw in clean_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_section = (line.lower() == "[registry]")
            continue
        if not in_section:
            continue
        if "subkey:" not in line.lower():
            continue
        item = {"root": "", "subkey": "", "valuename": "", "valuedata": "",
                "raw": line}
        for field in line.split(";"):
            field = field.strip()
            if ":" not in field:
                continue
            key, _, value = field.partition(":")
            key = key.strip().lower()
            value = _unquote(value)
            if key == "root":
                item["root"] = value
            elif key == "subkey":
                item["subkey"] = value
            elif key == "valuename":
                item["valuename"] = value
            elif key == "valuedata":
                item["valuedata"] = value
        entries.append(item)
    return entries


def _iss_defines(clean_text):
    """解析 ``#define Name Value``，返回 {Name: Value}（大小写不敏感键）。"""
    import re
    defines = {}
    for match in re.finditer(r"^\s*#define\s+(\S+)\s+(.+?)\s*$", clean_text,
                             re.IGNORECASE | re.MULTILINE):
        name = match.group(1)
        value = match.group(2).strip()
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = value[1:-1]
        defines[name.lower()] = value
    return defines


def _expand_iss_defines(text, defines, depth=4):
    """把 ``{#Name}`` / ``{Name}`` 展开成定义值。"""
    import re
    out = text
    for _ in range(depth):
        new = re.sub(r"\{#(\w+)\}", lambda m: defines.get(m.group(1).lower(),
                                                        m.group(0)), out)
        if new == out:
            break
        out = new
    return out


def sec5_iss_static():
    """需求 5：安装脚本必须注册 ActivatableClasses\\Class\\<AUMID> 并在卸载时清理。"""
    print("\n──── 需求 5：安装脚本静态校验 ────")
    if not os.path.exists(ISS_PATH):
        check("5.0 LakeViewInstaller.iss 存在", False, ISS_PATH)
        return
    with open(ISS_PATH, "r", encoding="utf-8", errors="replace") as handle:
        raw_text = handle.read()
    clean = _strip_iss_comments(raw_text)
    defines = _iss_defines(clean)
    entries = _parse_registry_entries(clean)
    # 子键 / 值数据里的 {#Define} 先展开，避免「用常量写 AUMID」被判成缺失
    for entry in entries:
        entry["subkey_expanded"] = _expand_iss_defines(entry["subkey"], defines)
        entry["valuedata_expanded"] = _expand_iss_defines(entry["valuedata"],
                                                           defines)

    aumid = "lakeview.viewer.1"
    target_prefix = ("software\\classes\\activatableclasses\\class\\" + aumid)

    matches = [e for e in entries
               if e["subkey_expanded"].lower().replace("/", "\\").rstrip("\\")
               .startswith(target_prefix)]
    check("5.1 [Registry] 存在 ActivatableClasses\\Class\\%s 条目" % aumid,
          len(matches) > 0,
          "命中=%d 条：%s" % (len(matches),
                              [e["subkey_expanded"] for e in matches] or "无"))

    # DisplayName
    has_display = any(e["valuename"].lower() == "displayname"
                      for e in matches)
    check("5.2 该 AUMID 子树含 DisplayName", has_display,
          "值名列表=%s" % sorted({e["valuename"] for e in matches}))

    # shell\open\command 且含 %1
    cmd_entries = [e for e in matches
                   if e["subkey_expanded"].lower().rstrip("\\").endswith(
                       "shell\\open\\command")]
    has_cmd = len(cmd_entries) > 0
    cmd_with_arg = any("%1" in e["valuedata_expanded"] for e in cmd_entries)
    check("5.3 该 AUMID 子树存在 shell\\open\\command", has_cmd,
          "命中=%s" % [e["subkey_expanded"] for e in cmd_entries])
    check("5.4 shell\\open\\command 的值含 %%1（接收文件参数）", cmd_with_arg,
          "值=%s" % [e["valuedata_expanded"] for e in cmd_entries])

    # 卸载段必须清理这棵子树（整行注释已在剥离时去掉，不会造成误判）
    delete_ok = False
    delete_lines = []
    for line in clean.splitlines():
        code = line.split(";")[0]          # Pascal 语句分隔符
        low = code.lower()
        if "regdeletekeyincludingsubkeys" in low and \
                "activatableclasses" in low and aumid in low:
            delete_ok = True
            delete_lines.append(code.strip())
    check("5.5 卸载段存在对应 RegDeleteKeyIncludingSubkeys（不留残留）",
          delete_ok, "命中行=%s" % (delete_lines or "无"))

    # 若定义了 MyAppAumid，则旧的 AppUserModelId 行也应改用它
    if "myappaumid" in defines:
        aumid_value = defines["myappaumid"]
        old_lines = [e for e in entries
                     if "appusermodelid" in e["subkey_expanded"].lower()
                     and aumid in e["subkey_expanded"].lower()]
        # ⚠️ define 用在 **Subkey** 字段（子键路径里），不是 ValueData。
        #    原判据查 `valuedata` 是否含 define 名，永远为假 → 必须查 subkey 原文。
        all_use_define = bool(old_lines) and all(
            "myappaumid" in e["subkey"].lower() for e in old_lines)
        check("5.6 定义了 MyAppAumid=%s 时旧 AppUserModelId 行也改用它"
              % aumid_value, all_use_define,
              "旧行(subkey 原文)=%s" % [(e["subkey"], e["valuedata"])
                                       for e in old_lines])
    else:
        info("5.6 未定义 MyAppAumid，跳过一致性校验",
             "（可直接硬编码 lakeview.viewer.1）")


# ══════════════════════════════════════════════════════════════════════════
#  需求 1 —— 滚动条不再用 Win32 原生样式
# ══════════════════════════════════════════════════════════════════════════

# 子进程探针：跑**产品真实启动流程**，把最终生效的样式与 QSS 像素证据带回来。
_CHILD_PROBE = r'''
import os, sys, json
os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = sys.argv[1]
sys.path.insert(0, ROOT)
from PyQt6.QtWidgets import (QApplication, QMessageBox, QStyleFactory,
                             QTextBrowser)

captured = {"setstyle_calls": [], "style_class": None,
            "qss_pixels_effective": None, "qss_pixels_native": None,
            "qss_pixels_fusion": None, "run_error": None}

# offscreen 平台默认样式就是 Fusion —— 直接测「当前是不是 Fusion」永远绿。
# 所以先把样式**强制成原生 windowsvista**（模拟真机上「产品没设 Fusion」的
# 起点），再让产品启动流程自己跑：产品若正确设置 Fusion，最终会被覆盖回来。
_orig_init = QApplication.__init__
def _init_spy(self, *a, **k):
    _orig_init(self, *a, **k)
    try:
        QApplication.setStyle("windowsvista")
    except Exception as exc:
        captured["prestyle_err"] = repr(exc)
QApplication.__init__ = _init_spy

_orig_setStyle = QApplication.setStyle
def _setstyle_spy(style):
    if isinstance(style, str):
        rec = {"kind": "str", "value": style}
    else:
        try:
            rec = {"kind": "obj", "class": style.metaObject().className()}
        except Exception:
            rec = {"kind": "obj", "class": type(style).__name__}
    captured["setstyle_calls"].append(rec)
    return _orig_setStyle(style)
QApplication.setStyle = staticmethod(_setstyle_spy)

def _fake_exec(self):
    app = QApplication.instance()
    try:
        captured["style_class"] = app.style().metaObject().className()
    except Exception as exc:
        captured["style_class"] = "ERR:%r" % (exc,)
    return 0
QApplication.exec = _fake_exec
QMessageBox.critical = staticmethod(lambda *a, **k: None)

import gui.lake_view as lv
lv._start_instance_server = lambda *a, **k: None
try:
    lv.run_viewer()
except SystemExit:
    pass
except BaseException as exc:
    captured["run_error"] = repr(exc)

# ── QSS 子控件像素证据 ──
QSS = (
    "QScrollBar:vertical{background:#202020;width:16px;margin:0px;}"
    "QScrollBar::handle:vertical{background:#ff0000;border-radius:6px;"
    "min-height:24px;}"
    "QScrollBar::add-line:vertical{background:#00ff00;height:16px;"
    "border:2px solid #ffff00;}"
)

def _count_green(image):
    n = 0
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if (abs(c.red() - 0) <= 30 and abs(c.green() - 255) <= 30
                    and abs(c.blue() - 0) <= 30):
                n += 1
    return n

def _render():
    w = QTextBrowser()
    w.setStyleSheet(QSS)
    w.setHtml("<p>" + ("line<br>" * 300) + "</p>")
    w.resize(300, 200)
    w.show()
    QApplication.processEvents()
    img = w.grab().toImage().convertToFormat(
        __import__("PyQt6.QtGui", fromlist=["QImage"]).QImage.Format.Format_RGB32)
    return _count_green(img)

try:
    # 产品环境：app 级 QSS 已由 run_viewer 挂上（产品真实状态）
    captured["qss_pixels_effective"] = _render()
except Exception as exc:
    captured["qss_pixels_effective"] = "ERR:%r" % (exc,)

# ⚠️ 对照组必须**先清空应用级样式表**再测：产品挂上的 app 级 QSS 会覆盖
# 控件级注入（同优先级下 app 级生效），不清理则 subcontrol 规则永远测不出像素
# （offscreen 实测：干净环境 Fusion=192 px，带 app 级 QSS 则=0 px）。
# ⚠️ setStyleSheet 是**实例**方法，必须用 QApplication.instance().setStyleSheet()，
#    直接写 QApplication.setStyleSheet("") 会被当成 unbound method 而报错。
def _clear_app_qss():
    inst = QApplication.instance()
    if inst is not None:
        inst.setStyleSheet("")

# 负向对照：原生风格（offscreen 下 windowsvista 不可用，回退 QCommonStyle），
# QSS 的 ::add-line 规则应当**完全失效**
try:
    _clear_app_qss()
    QApplication.setStyle(QStyleFactory.create("windowsvista"))
    captured["qss_pixels_native"] = _render()
except Exception as exc:
    captured["qss_pixels_native"] = "ERR:%r" % (exc,)

# 正向对照：Fusion + 干净环境，同一条 QSS 规则应当**真的渲染出来**
try:
    _clear_app_qss()
    QApplication.setStyle(QStyleFactory.create("Fusion"))
    captured["qss_pixels_fusion"] = _render()
except Exception as exc:
    captured["qss_pixels_fusion"] = "ERR:%r" % (exc,)

print("###JSON###" + json.dumps(captured, ensure_ascii=False))
'''


def _run_style_probe():
    """在**独立子进程**里跑产品启动流程，返回探针字典。"""
    home = tmpdir("qa_gfx_home_")
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["USERPROFILE"] = home
    env["HOME"] = home
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    script = os.path.join(tmpdir("qa_gfx_probe_"), "child_style_probe.py")
    with open(script, "w", encoding="utf-8") as handle:
        handle.write(_CHILD_PROBE)
    try:
        proc = subprocess.run(
            [sys.executable, script, ROOT],
            cwd=ROOT, env=env, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"error": "子进程超时（120s）"}
    payload = None
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith("###JSON###"):
            try:
                payload = json.loads(line[len("###JSON###"):])
            except Exception:  # noqa: BLE001
                payload = None
    if payload is None:
        return {"error": "子进程未产出 JSON",
                "stdout": proc.stdout.decode("utf-8", "replace")[-1500:],
                "stderr": proc.stderr.decode("utf-8", "replace")[-1500:]}
    return payload


def sec6_scrollbar_fusion():
    """需求 1：滚动条必须走 Fusion 风格（QSS subcontrol 才会生效）。"""
    print("\n──── 需求 1：滚动条 Fusion 风格 ────")

    payload = _run_style_probe()
    info("6.x 子进程探针返回", json.dumps(payload, ensure_ascii=False)[:600])

    style_class = payload.get("style_class")
    # ⚠️ 判据不能用 `app.style().metaObject().className()` 判断"是不是 Fusion"：
    # Qt 在应用挂了 app 级样式表后，`app.style()` 返回的是包装器
    # **QStyleSheetStyle**（其底层才是真正的 QFusionStyle）——这是 Qt 机制，
    # 不是产品缺陷（offscreen 实测 style_class='QStyleSheetStyle'，而
    # setStyle('Fusion') 的返回值确为 QFusionStyle）。
    # 改为检查 setStyle 的调用记录：产品必须切到 Fusion。
    setstyle_calls = payload.get("setstyle_calls") or []
    fusion_named = [c for c in setstyle_calls
                    if c.get("kind") == "str"
                    and str(c.get("value", "")).lower() == "fusion"]
    fusion_obj = [c for c in setstyle_calls
                  if c.get("kind") == "obj"
                  and "fusion" in str(c.get("class", "")).lower()]
    check("6.1 产品启动后的生效样式是 Fusion",
          bool(fusion_named) or bool(fusion_obj),
          "style_class=%r（挂 app 级 QSS 后必为 QStyleSheetStyle 包装器，"
          "不作判据）setStyle 调用=%s"
          % (style_class, setstyle_calls))

    # 负向对照（判据鉴别力的直接证据）：原生风格下 QSS 的 ::add-line 必须失效
    native_px = payload.get("qss_pixels_native")
    eff_px = payload.get("qss_pixels_effective")
    fusion_px = payload.get("qss_pixels_fusion")
    check("6.2 负向对照：原生(windowsvista)样式下 QSS ::add-line 渲染 0 像素",
          isinstance(native_px, int) and native_px == 0,
          "native_px=%r" % (native_px,))
    check("6.3 正向对照：Fusion 样式下 QSS ::add-line 渲染出像素",
          isinstance(fusion_px, int) and fusion_px > 0,
          "fusion_px=%r native_px=%r" % (fusion_px, native_px))
    check("6.3b 判据双向可区分（Fusion>0 且 原生=0）",
          isinstance(fusion_px, int) and isinstance(native_px, int)
          and fusion_px > 0 and native_px == 0,
          "fusion_px=%r native_px=%r" % (fusion_px, native_px))
    # 2026-12-12 修订：产品**不再挂 app 级 QSS**（gui/app_style.py 用 QProxyStyle
    # 换风格，明确不调 setStyleSheet）。因此控件级 QSS 在产品样式下应**正常生效**，
    # 且与干净 Fusion 环境渲染一致 —— 不再是旧的「被 app 级 QSS 覆盖成 0」。
    check("6.3c 产品生效样式下控件级 QSS 能正常渲染（无 app 级 QSS 干扰）",
          isinstance(eff_px, int) and isinstance(fusion_px, int)
          and eff_px > 0 and eff_px == fusion_px,
          "effective_px=%r（产品环境：控件级 QSS 生效）"
          " fusion_px=%r（干净环境 Fusion：应与产品环境一致）"
          % (eff_px, fusion_px))

    # 源码级：启动路径里必须出现 Fusion
    try:
        with open(LAKE_VIEW_PATH, "r", encoding="utf-8") as handle:
            src = handle.read()
        tree = ast.parse(src)
        run_src = ""
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "run_viewer":
                run_src = ast.get_source_segment(src, node) or ""
                break
        in_run = "Fusion" in run_src
        app_style_src = ""
        if os.path.exists(APP_STYLE_PATH):
            with open(APP_STYLE_PATH, "r", encoding="utf-8") as handle:
                app_style_src = handle.read()
        imported = "app_style" in src
        in_app_style = "Fusion" in app_style_src
        ok = in_run or (imported and in_app_style)
        check("6.4 源码级：启动路径应用了 Fusion 样式", ok,
              "run_viewer 内含 Fusion=%r；gui/app_style.py 存在=%r 且含 Fusion=%r"
              % (in_run, os.path.exists(APP_STYLE_PATH), in_app_style))
    except Exception as exc:  # noqa: BLE001
        check("6.4 源码级：启动路径应用了 Fusion 样式", False, repr(exc))


# ══════════════════════════════════════════════════════════════════════════
#  需求 6 —— 打开设置窗口时主窗口保持模糊透明
# ══════════════════════════════════════════════════════════════════════════


def sec6_settings_keeps_material():
    """需求 6：设置对话框打开前后，主窗口的云母材质不得被重置。"""
    print("\n──── 需求 6：设置窗口不重置材质 ────")
    try:
        from gui.settings_dialog import SettingsDialog
    except Exception as exc:  # noqa: BLE001
        check("R6.0 SettingsDialog 可导入", False, repr(exc))
        return

    for disable in (True, False):
        cfg = make_temp_config()
        cfg.set_gpu_acceleration(True)
        if callable(getattr(cfg, "set_blur_transparent", None)):
            cfg.set_blur_transparent(True)
        if callable(getattr(cfg, "set_disable_blur_in_fullscreen", None)):
            cfg.set_disable_blur_in_fullscreen(disable)
        viewer = make_viewer(cfg, slideshow=False)
        fake = arm_material(viewer)
        viewer._last_gpu_caps = fake_caps(True)
        # 真实流程里主窗口是**已显示**的（设置窗口从已显示的主窗口弹出），
        # 显示出来才能让主题刷新 / showEvent 链路真正跑到。
        try:
            viewer.show()
        except Exception:  # noqa: BLE001
            pass
        pump(200)                     # 先让挂起的 defer 回调落地
        before = list(fake.calls)

        dialog = None
        try:
            dialog = SettingsDialog(viewer, viewer)
            after_construct = list(fake.calls)
            delta_construct = after_construct[len(before):]

            # 真跑一次 exec()（用 QTimer 关闭，模拟用户开→关）
            QTimer.singleShot(60, lambda: dialog.reject())
            try:
                dialog.exec()
            except Exception as exc:  # noqa: BLE001
                info("R6.x dialog.exec 抛异常", repr(exc))
            pump(250)
            after_exec = list(fake.calls)
            delta_exec = after_exec[len(before):]
        except Exception as exc:  # noqa: BLE001
            check("R6.1 构造设置对话框不重置主窗口材质 (disable=%s)" % disable,
                  False, "异常: %r" % (exc,))
            continue
        finally:
            try:
                if dialog is not None:
                    dialog.close()
            except Exception:  # noqa: BLE001
                pass

        check("R6.1 构造设置对话框不重置主窗口材质 (disable=%s)" % disable,
              not destructive_ops(delta_construct),
              "delta=%s" % (backdrop_calls(fake)[len(before):],))
        check("R6.2 exec() 前后主窗口材质未被置为 NONE (disable=%s)" % disable,
              not destructive_ops(delta_exec),
              "delta=%s" % (backdrop_calls(fake)[len(before):],))
        check("R6.3 exec() 后材质仍然生效 (disable=%s)" % disable,
              getattr(viewer, "_mica_surface_prepared", None) is True
              and getattr(fake, "applied", None) is True,
              "surface_prepared=%r backdrop.applied=%r"
              % (getattr(viewer, "_mica_surface_prepared", None),
                 getattr(fake, "applied", None)))
        # 若期间发生过 apply，材质类型必须仍是产品的 _BACKDROP_TYPE
        wrong = [c for c in delta_exec
                 if c[0] == "apply" and c[3] not in (None, _EXPECTED_BACKDROP_TYPE)]
        check("R6.4 exec() 期间没有把材质换成别的类型 (disable=%s)" % disable,
              not wrong,
              "期望 backdrop=%r，越界=%s"
              % (_EXPECTED_BACKDROP_TYPE,
                 [c[3] for c in delta_exec if c[0] == "apply"]))
        try:
            viewer.close()
        except Exception:  # noqa: BLE001
            pass
        pump(60)


# ══════════════════════════════════════════════════════════════════════════
#  Z —— 隔离举证
# ══════════════════════════════════════════════════════════════════════════


def sec_z_isolation(user_config_sha_before, product_sha_before):
    """证明：没写注册表、没改用户配置、没改产品代码。"""
    print("\n──── Z：隔离举证 ────")

    marker = getattr(sys.modules.get("winreg"), "__file__", None)
    check("Z.1 sys.modules['winreg'] 是内存假件",
          marker == FAKE_FILE_MARKER, "__file__=%r" % (marker,))

    after = sha256_file(USER_CONFIG_PATH)
    check("Z.2 用户配置 ~/.lake_view/config.json 前后字节不变",
          after == user_config_sha_before,
          "before=%s after=%s" % (user_config_sha_before, after))

    for label, path in (("gui/lake_view.py", LAKE_VIEW_PATH),
                        ("utils/config.py", CONFIG_PATH),
                        ("gui/settings_dialog.py", SETTINGS_DIALOG_PATH),
                        ("LakeViewInstaller.iss", ISS_PATH)):
        before_sha = product_sha_before.get(path)
        after_sha = sha256_file(path)
        check("Z.3 产品文件未被本套件改动：%s" % label,
              before_sha == after_sha,
              "before=%s after=%s" % (before_sha, after_sha))


# ══════════════════════════════════════════════════════════════════════════
#  main
# ══════════════════════════════════════════════════════════════════════════


def main():
    user_config_sha_before = sha256_file(USER_CONFIG_PATH)
    product_sha_before = {
        p: sha256_file(p) for p in (LAKE_VIEW_PATH, CONFIG_PATH,
                                    SETTINGS_DIALOG_PATH, ISS_PATH)}
    info("用户配置文件", "%s（sha256=%s）" % (USER_CONFIG_PATH,
                                          user_config_sha_before))
    info("winreg 假件", "__file__=%r" % (getattr(
        sys.modules.get("winreg"), "__file__", None),))

    sec1_config_contract()
    sec2_product_wiring()
    sec3_slideshow_zero_effect()
    sec4_settings_positioning()
    sec5_iss_static()
    sec6_scrollbar_fusion()
    sec6_settings_keeps_material()
    sec_z_isolation(user_config_sha_before, product_sha_before)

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
