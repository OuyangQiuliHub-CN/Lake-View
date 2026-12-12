#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GL 视口「像素级自检」验证 —— 证明它能识别「上下文有效但画面纯黑」。

背景（2026-12-12 真机问题）：
  PySide6 打包版里 QOpenGLWidget 的 ``isValid()`` 返回 True，但视口是一整块
  纯黑，图片完全没画出来；而 CPU 视口一切正常。旧的健康检查只看 isValid()
  → 把黑屏误判为健康 → 用户看到「图片没有渲染」且日志无痕。

本套件验证 ImageRenderer._gl_renders_content / _is_mostly_black：
  A. 纯黑视口 + 彩色原图   → 必须判定「没渲染」（返回 False）
  B. 正常视口（有彩图）    → 必须判定「已渲染」（返回 True）
  C. 原图本身就是黑的      → 必须不误判（返回 True，不可据此回退）
  D. 视口 grab 失败/为空    → 判定没渲染
  E. _is_mostly_black 本身：全黑=True / 有彩色=False / 边缘尺寸不误判

运行：QT_QPA_PLATFORM=offscreen python qa_gl_viewport_health_tests.py
退出码 0 = 全 PASS。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gui._qt_compat import QApplication, QColor, QImage, QPixmap  # noqa: E402

PASS = 0
FAIL = 0
FAILED = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS  %s%s" % (name, ("  | " + detail) if detail else ""))
    else:
        FAIL += 1
        FAILED.append(name)
        print("FAIL  %s%s" % (name, ("  | " + detail) if detail else ""))


def make_image(color, size=64):
    img = QImage(size, size, QImage.Format.Format_RGB32)
    img.fill(QColor(*color))
    return img


class FakeGL:
    """假 GL 视口：只提供 grab()，返回预设画面。"""

    def __init__(self, image=None, grab_raises=False, null_grab=False):
        self._image = image
        self._raise = grab_raises
        self._null = null_grab

    def grab(self):
        if self._raise:
            raise RuntimeError("grab failed")
        if self._null:
            return QPixmap()
        return QPixmap.fromImage(self._image)


class FakeLabel:
    def __init__(self, pixmap=None):
        self._pm = pixmap if pixmap is not None else QPixmap()

    def pixmap(self):
        return self._pm


def bind(renderer, gl, src_image):
    """给 renderer 装上假 label / 假 gl（绕过 Qt 对象生命周期的复杂性）。"""
    renderer._label = FakeLabel(QPixmap.fromImage(src_image))
    return gl


def main():
    app = QApplication.instance() or QApplication([])

    from gui.image_renderer import ImageRenderer

    r = ImageRenderer()          # 不 open_file，仅用其静态/实例方法
    YELLOW = (255, 201, 14)
    BLACK = (0, 0, 0)

    # ── E. _is_mostly_black 本身 ──
    check("E1 纯黑图 -> True", r._is_mostly_black(make_image(BLACK)) is True)
    check("E2 黄图 -> False", r._is_mostly_black(make_image(YELLOW)) is False)
    check("E3 极小图不误判", r._is_mostly_black(make_image(BLACK, 4)) is False,
          "尺寸 4x4 视为无法判断")

    # ── A. 黑视口 + 彩色原图 => 判定没渲染 ──
    bind(r, None, make_image(YELLOW))
    gl_black = FakeGL(make_image(BLACK))
    check("A1 彩色原图 + 纯黑视口 -> 判定未渲染",
          r._gl_renders_content(gl_black) is False)

    # ── B. 正常视口 => 已渲染 ──
    gl_ok = FakeGL(make_image(YELLOW))
    check("B1 彩色原图 + 彩色视口 -> 判定已渲染",
          r._gl_renders_content(gl_ok) is True)

    # ── C. 原图本身是黑的 => 不误判 ──
    bind(r, None, make_image(BLACK))
    check("C1 原图本身纯黑 -> 不误判（返回 True）",
          r._gl_renders_content(FakeGL(make_image(BLACK))) is True)

    # ── D. grab 失败 / 空图 => 判定没渲染 ──
    bind(r, None, make_image(YELLOW))
    check("D1 grab 抛异常 -> 保守按已渲染（不误回退）",
          r._gl_renders_content(FakeGL(grab_raises=True)) is True)
    check("D2 grab 返回空 QPixmap -> 判定未渲染",
          r._gl_renders_content(FakeGL(null_grab=True)) is False)

    # ── F. 源码级：健康检查必须同时看 isValid 与像素 ──
    src_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "gui", "image_renderer.py")
    with open(src_path, encoding="utf-8") as fh:
        src = fh.read()
    check("F1 健康检查含 isValid 判定", "gl.isValid()" in src)
    check("F2 健康检查含像素自检", "_gl_renders_content(gl)" in src)
    check("F3 像素自检失败会触发 set_gpu_rendering(False)",
          "if not self._gl_renders_content(gl):" in src
          and "self.set_gpu_rendering(False)" in src)
    check("F4 多档延时复查（不只一次）",
          all(("%d" % d) in src for d in (400, 1000, 2000, 3500)))

    print()
    print("=" * 72)
    print("总计 %d 条断言：PASS %d / FAIL %d" % (PASS + FAIL, PASS, FAIL))
    if FAILED:
        print("失败项：")
        for n in FAILED:
            print("  - " + n)
    print("=" * 72)
    print("IS_PASS: %s" % ("YES" if FAIL == 0 else "NO"))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
