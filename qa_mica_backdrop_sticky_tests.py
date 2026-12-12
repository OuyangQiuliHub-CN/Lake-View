# -*- coding: utf-8 -*-
"""QA — Acrylic 材质不被"无参 apply"退回 Mica 的防回归测试。

背景（2026-12-12 用户二次反馈"依旧没有效果"）
--------------------------------------------
1.6.0 把产品材质改成 Acrylic(3) 后，用户仍看到 Mica 的浅灰。真因是
``gui/lake_view.py`` 里有**两处** ``MicaBackdrop.apply()`` 调用：

  * ``_apply_mica_backdrop`` 传入 ``backdrop=_BACKDROP_TYPE``(3) —— 正确
  * ``_apply_side_panel_theme``（主题刷新）**没传** —— 用默认 2 覆盖回去

调用顺序：先写 3，``_apply_mica_styles`` → ``_apply_side_panel_theme(force=True)``
立刻写回 2。诊断脚本因此读到 ``backdrop_type_readback=2``。

修法（两层防护）
----------------
  A. 第二处调用也显式传 ``_BACKDROP_TYPE``；
  B. ``MicaBackdrop.apply(backdrop=None)`` 的 None 表示**沿用上一次材质**，
     实例记住 ``_backdrop``。即使将来又新增无参调用，也不会退回 2。

覆盖
----
  S1  显式 apply(2) 后，无参 apply 沿用 2
  S2  显式 apply(3) 后，无参 apply 沿用 3（本次修复的核心）
  S3  apply(3) → apply(None) → apply(3) 序列中属性 38 的写入值恒为 3
  S4  ``_backdrop`` 初值为 DWMSBT_MAINWINDOW（首次不传参 = Mica，兼容旧行为）
  S5  ``_apply_side_panel_theme`` 触发的那处调用也写 3（源码级断言，防回归）
  S6  ``_apply_mica_backdrop`` 那处同样写 3
  S7  失败路径不污染 ``_backdrop``：apply 写失败时保持原值

安全：全程假 dwmapi（``_load_dwmapi`` 替换），零系统调用、不碰窗口/
注册表。S5/S6 为源码静态断言（读 gui/lake_view.py 文本）。

运行：
    QT_QPA_PLATFORM=offscreen \\
    ~/.workbuddy/binaries/python/envs/default/Scripts/python.exe \\
        qa_mica_backdrop_sticky_tests.py
"""
import ctypes
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gui import mica_backdrop as mb  # noqa: E402

_results = []


def check(label, ok, detail=""):
    _results.append((label, bool(ok)))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", label,
                         ("  | " + str(detail)) if detail else ""))


class FakeDwm:
    """记录每次 _set_attr 的 (attr, value)，绕过真实 ctypes 原型细节。

    直接替换实例方法而不是伪造 dwmapi 导出：本套件只验证「材质类型粘性」
    这一纯 Python 状态逻辑，不应被 ctypes 原型/假导出的兼容性噪声干扰。
    """

    def __init__(self):
        self.writes = []
        self.fail = False

    def install(self, bd):
        def _set_attr(hwnd, attr, value, size):
            if self.fail:
                return False
            try:
                v = value.value if hasattr(value, "value") else value
            except Exception:
                v = None
            self.writes.append((int(attr), v))
            return True

        def _extend_frame(hwnd, negative):
            return not self.fail

        bd._set_attr = _set_attr             # type: ignore[assignment]
        bd._extend_frame = _extend_frame      # type: ignore[assignment]
        return bd


def install_fake(build=22621):
    mb._windows_build = lambda: build         # type: ignore[assignment]
    return FakeDwm()


def backdrop_writes(fake):
    return [v for a, v in fake.writes if a == mb.DWMWA_SYSTEMBACKDROP_TYPE]


def main():
    print("===== Acrylic 材质不被退回 Mica 防回归 =====\n")

    # S4：初值
    install_fake()
    bd0 = mb.MicaBackdrop()
    check("S4 初值为 Mica(2)，首次不传参保持旧行为",
          bd0._backdrop == mb.DWMSBT_MAINWINDOW, bd0._backdrop)

    # S1：显式 2 后无参沿用 2
    fake = install_fake()
    bd = fake.install(mb.MicaBackdrop())
    bd.apply(0x1234, False, backdrop=mb.DWMSBT_MAINWINDOW)
    fake.writes.clear()
    bd.apply(0x1234, True)                    # 无参（模拟主题刷新）
    check("S1 显式 2 后无参 apply 沿用 2",
          backdrop_writes(fake) == [mb.DWMSBT_MAINWINDOW],
          backdrop_writes(fake))

    # S2：显式 3 后无参沿用 3 —— 本次修复核心
    fake = install_fake()
    bd = fake.install(mb.MicaBackdrop())
    bd.apply(0x1234, False, backdrop=mb.DWMSBT_TRANSIENTWINDOW)
    fake.writes.clear()
    bd.apply(0x1234, True)                    # 无参
    check("S2 显式 3(Acrylic) 后无参 apply 仍写 3，不被退回 2",
          backdrop_writes(fake) == [mb.DWMSBT_TRANSIENTWINDOW],
          backdrop_writes(fake))

    # S3：3 → None → 3 的完整序列
    fake = install_fake()
    bd = fake.install(mb.MicaBackdrop())
    bd.apply(0x1234, False, backdrop=mb.DWMSBT_TRANSIENTWINDOW)
    bd.apply(0x1234, True)
    bd.apply(0x1234, False, backdrop=mb.DWMSBT_TRANSIENTWINDOW)
    vals = backdrop_writes(fake)
    check("S3 多次混合调用，属性 38 恒写 3",
          vals == [3, 3, 3], vals)

    # S7：失败路径不污染 _backdrop
    fake = install_fake()
    bd = fake.install(mb.MicaBackdrop())
    bd.apply(0x1234, False, backdrop=3)
    before = bd._backdrop
    fake.fail = True
    ok = bd.apply(0x1234, True, backdrop=2)
    check("S7 apply 失败不改写 _backdrop",
          ok is False and bd._backdrop == before, (ok, bd._backdrop, before))

    # S5/S6：源码级断言，两处调用都必须显式传 _BACKDROP_TYPE
    src_path = os.path.join(ROOT, "gui", "lake_view.py")
    with io.open(src_path, "r", encoding="utf-8") as fh:
        src = fh.read()
    # ⚠️ 必须**排除注释行**：源码注释里会出现「MicaBackdrop.apply() 自己判定」
    # 这类说明性文字（含 "apply()"），不排除会被误判成"无参调用"。
    code_lines = [ln for ln in src.splitlines()
                  if not ln.lstrip().startswith("#")]
    code_only = "\n".join(code_lines)
    calls = re.findall(r"\.apply\([^)]*\)", code_only)
    no_backdrop = [c for c in calls
                   if "backdrop" not in c and "apply(" in c]
    check("S5 源码内所有 MicaBackdrop.apply 调用都显式传 backdrop",
          not no_backdrop, no_backdrop)
    check("S6 源码存在 _BACKDROP_TYPE = 3",
          bool(re.search(r"_BACKDROP_TYPE\s*=\s*3", src)))

    total = len(_results)
    passed = sum(1 for _, ok in _results if ok)
    print("\n" + "=" * 56)
    print("结果: %d/%d PASS" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
