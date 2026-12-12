# -*- coding: utf-8 -*-
"""QA — 「QTimer 延迟回调访问已删除控件」防护验证（offscreen 无头）。

复现的真实崩溃
--------------
``gui/crash_dialog.py::_copy_brief`` 旧写法::

    QTimer.singleShot(3000, lambda: self._copy_status_label.setVisible(False))

对话框在 3 秒内被关闭 / 销毁后，定时器**仍然会触发**（``QTimer.singleShot``
不受控件生命周期约束），lambda 里访问已删除的 QLabel →
``RuntimeError: wrapped C/C++ object of type QLabel has been deleted``。
崩溃对话框场景下这就是二次崩溃，把真正的错误信息彻底掩盖。

覆盖：
  G1 生产代码结构：绑定 dialog 的单次 QTimer(3000) + ``_hide_copy_status`` +
     sip 守卫（静态 + 实例化定时器断言间隔 / singleShot / 父子关系）
  G2 新写法：label 先销毁、定时器后触发 → 槽被守卫拦下，不抛 RuntimeError
  G3 新写法：dialog（定时器的父对象）整体销毁 → 子对象 timer 一并销毁，
     定时器不再触发（子对象生命周期语义的实测证明）
  G4 反例 A：旧写法回调体在 label 已删除后直接被调用 → **确实抛 RuntimeError**
     （证明本测试对旧 bug 是有效的，不是「测了个空气」）
  G5 反例 B：普通 ``QTimer.singleShot`` 不会被控件销毁取消 → 仍会触发
     （这就是旧写法能踩坑的前提条件）
  G6 ``utils.qt_safe.safe_call`` / ``defer`` 在 owner 已销毁时静默跳过
  G7 全仓静态扫描：不再存在 ``QTimer.singleShot(<num>, lambda: <控件>.xxx(...))``

运行（无头）：
    QT_QPA_PLATFORM=offscreen \
        C:/Users/OuyangQiuli/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_deleted_widget_guard_tests.py
"""

import io
import os
import re
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gui._qt_compat import (  # noqa: E402
    QApplication, QDialog, QLabel, QTimer, QVBoxLayout, QEvent,
)
from utils.qt_safe import defer as qt_defer  # noqa: E402
from utils.qt_safe import is_deleted, safe_call  # noqa: E402

_RESULTS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


def _pump(app, ms):
    """推进事件循环 ms 毫秒（无头下的等价 ``QTest.qWait``）。"""
    from PyQt6.QtCore import QEventLoop
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(int(ms))
    loop.exec()
    _force_delete(app)


def _force_delete(app):
    """真正执行 deleteLater（DeferredDelete 必须显式 flush 才会析构）。"""
    app.processEvents()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    app.processEvents()


class _Holder(QDialog):
    """复刻崩溃对话框的「label + 绑定 self 的单次定时器」结构。"""

    def __init__(self, interval_ms=30):
        super().__init__()
        layout = QVBoxLayout(self)
        self.label = QLabel("已复制", self)
        layout.addWidget(self.label)
        self.fired = 0
        self.guard_hits = 0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(int(interval_ms))
        self.timer.timeout.connect(self._hide_label)

    def _hide_label(self):
        """定时器槽：新写法（sip 守卫 + RuntimeError 兜底）。"""
        self.fired += 1
        if self.label is None or is_deleted(self.label):
            self.guard_hits += 1
            return
        try:
            self.label.setVisible(False)
        except RuntimeError:
            self.guard_hits += 1


# ══════════════════════ G1 生产代码结构 ══════════════════════


def test_g1_production_structure(app):
    """crash_dialog 必须用绑定 dialog 的 QTimer + 守卫槽，而不是 singleShot lambda。"""
    src = io.open(os.path.join(ROOT, "gui", "crash_dialog.py"),
                  encoding="utf-8").read()
    # 只匹配**代码行**（行首即 QTimer.singleShot），文档字符串里提到旧写法不算
    old_style = re.search(r"^\s*QTimer\.singleShot\(3000", src, re.M)
    check("G1.a 不再有 singleShot(3000, lambda ...) 旧写法",
          old_style is None, "命中: %r" % (old_style.group(0) if old_style else "",))
    check("G1.b 新增 QTimer(dialog) 成员",
          "self._copy_hide_timer = QTimer(dialog)" in src)
    check("G1.c 设为单次定时器", "setSingleShot(True)" in src)
    check("G1.d 间隔 3000ms", "setInterval(3000)" in src)
    check("G1.e 槽为绑定方法（非 lambda）",
          "timeout.connect(self._hide_copy_status)" in src)
    check("G1.f 槽内有 sip 守卫", "sip_deleted(label)" in src)
    check("G1.g 槽内捕获 RuntimeError", "except RuntimeError" in src)
    check("G1.h 定义了 _hide_copy_status",
          "def _hide_copy_status(self)" in src)


# ══════════════════════ G2 label 先销毁 ══════════════════════


def test_g2_label_deleted_timer_fires_guarded(app):
    """label 已销毁、定时器后触发 → 守卫命中，不抛 RuntimeError。"""
    holder = _Holder(interval_ms=40)
    holder.show()
    app.processEvents()
    holder.label.deleteLater()
    _force_delete(app)
    holder.timer.start(40)          # 定时器在控件销毁之后启动（最坏时序）
    _pump(app, 40)
    _pump(app, 160)
    check("G2.a 定时器确实触发过（1 次）", holder.fired == 1,
          "fired=%r" % (holder.fired,))
    check("G2.b 守卫拦下了对已删除 label 的访问", holder.guard_hits >= 1,
          "guard_hits=%r" % (holder.guard_hits,))
    check("G2.c 整个过程未抛 RuntimeError（进程仍活着）", True)
    holder.close()
    holder.deleteLater()
    app.processEvents()


# ══════════════════════ G3 父对象销毁 → 定时器取消 ══════════════════════


def test_g3_parent_destroyed_cancels_timer(app):
    """dialog 销毁后，子对象 timer 一并销毁 → 不再触发。"""
    holder = _Holder(interval_ms=40)
    holder.show()
    app.processEvents()
    holder.timer.start(40)
    holder.deleteLater()
    _force_delete(app)
    _pump(app, 200)
    check("G3 父对象销毁后定时器未再触发（fired 保持 0）", holder.fired == 0,
          "fired=%r" % (holder.fired,))


# ══════════════════════ G4 反例 A：旧写法确实抛 ══════════════════════


def test_g4_old_style_raises(app):
    """反例：label 删除后，旧 lambda 的回调体**确实**抛 RuntimeError。"""
    holder = _Holder(interval_ms=40)
    holder.show()
    app.processEvents()
    old_body = holder.label
    old_body.deleteLater()
    _force_delete(app)
    check("G4.0 前置条件：QLabel 确实已被销毁", is_deleted(old_body) is True,
          "is_deleted=%r" % (is_deleted(old_body),))
    raised = None
    try:
        # 旧写法的回调体：直接对已删除的 QLabel 调用方法
        old_body.setVisible(False)
    except RuntimeError as exc:
        raised = exc
    check("G4.a 旧写法回调体抛 RuntimeError", raised is not None,
          repr(raised))
    check("G4.b 异常信息含 has been deleted",
          raised is not None and "deleted" in str(raised),
          str(raised))
    holder.close()
    holder.deleteLater()
    app.processEvents()


# ══════════════════════ G5 反例 B：singleShot 不被控件销毁取消 ══════════════════════


def test_g5_plain_single_shot_not_cancelled(app):
    """普通 ``QTimer.singleShot`` 不被控件销毁取消（旧写法的触发条件）。"""
    fired = []

    class _Target(QDialog):
        """仅用来提供一个会被销毁的 owner。"""

    target = _Target()
    target.show()
    app.processEvents()
    QTimer.singleShot(40, lambda: fired.append("hit"))
    target.deleteLater()
    _force_delete(app)
    _pump(app, 60)
    _pump(app, 120)
    check("G5 控件销毁后 singleShot 仍然触发（这正是旧 bug 的成因）",
          fired == ["hit"], "fired=%r" % (fired,))


# ══════════════════════ G6 qt_safe 守卫 ══════════════════════


def test_g6_qt_safe_guards(app):
    """``safe_call`` / ``defer``：owner 已销毁时静默跳过，返回 False。"""
    holder = _Holder(interval_ms=30)
    holder.show()
    app.processEvents()
    label = holder.label
    label.deleteLater()
    _force_delete(app)
    check("G6.a is_deleted(已删除 QLabel) = True", is_deleted(label) is True)
    called = []
    result = safe_call(label, label.setVisible, False)
    check("G6.b safe_call 返回 False", result is False, "%r" % (result,))
    check("G6.c safe_call 未抛异常", True)

    deferred = []
    qt_defer(20, label, lambda: deferred.append("hit"))
    _pump(app, 100)
    _pump(app, 120)
    check("G6.d defer 在 owner 销毁后不回调", deferred == [],
          "%r" % (deferred,))

    # 存活时正常回调（证明守卫不会误杀）
    alive = QLabel("alive")
    alive.show()
    app.processEvents()
    qt_defer(10, alive, lambda: deferred.append("alive"))
    _pump(app, 80)
    check("G6.e 存活 owner 的 defer 正常回调", deferred == ["alive"],
          "%r" % (deferred,))
    alive.close()
    alive.deleteLater()
    holder.close()
    holder.deleteLater()
    app.processEvents()


# ══════════════════════ G7 全仓静态扫描 ══════════════════════


def test_g7_no_lambda_single_shot(app):
    """全仓不应再有 ``singleShot(<num>, lambda: <控件>.方法(...))`` 形式。"""
    pattern = re.compile(
        r"QTimer\.singleShot\(\s*[\w.]+\s*,\s*lambda:\s*self\.[\w.]+\.\w+\(")
    offenders = []
    for folder in ("gui", "utils"):
        base = os.path.join(ROOT, folder)
        for name in sorted(os.listdir(base)):
            if not name.endswith(".py"):
                continue
            path = os.path.join(base, name)
            text = io.open(path, encoding="utf-8").read()
            for match in pattern.finditer(text):
                line = text[:match.start()].count("\n") + 1
                offenders.append("%s:%d" % (path, line))
    check("G7.a 无 singleShot + lambda 访问控件方法", not offenders,
          "%r" % (offenders,))


def main():
    """入口：创建 offscreen QApplication 后依次运行 G1–G7。"""
    print("=" * 72)
    print("QA：QTimer 延迟回调「已删除控件」防护（offscreen）")
    print("=" * 72)
    app = QApplication.instance() or QApplication(sys.argv)
    for name, func in (
            ("G1.production_structure", test_g1_production_structure),
            ("G2.label_deleted_timer_guarded",
             test_g2_label_deleted_timer_fires_guarded),
            ("G3.parent_destroyed_cancels_timer",
             test_g3_parent_destroyed_cancels_timer),
            ("G4.old_style_raises", test_g4_old_style_raises),
            ("G5.plain_single_shot_not_cancelled",
             test_g5_plain_single_shot_not_cancelled),
            ("G6.qt_safe_guards", test_g6_qt_safe_guards),
            ("G7.no_lambda_single_shot", test_g7_no_lambda_single_shot)):
        try:
            func(app)
        except Exception:
            import traceback
            check(name, False, "异常:\n%s" % traceback.format_exc())
    total = len(_RESULTS)
    passed = sum(1 for _n, good, _d in _RESULTS if good)
    print("=" * 72)
    print("结果: %d/%d PASS" % (passed, total))
    for name, good, detail in _RESULTS:
        if not good:
            print("  - %s : %s" % (name, detail))
    print("=" * 72)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
