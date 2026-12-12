#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""程序化绘制 Lake View 应用图标（多尺寸分级，每一档都为该尺寸单独优化）。

为什么不用「一张 1024 图缩到所有尺寸」：
  缩放会把细弧线、细山峦、细文字线在 16px 下抹平，抗锯齿还会留下大量
  半透明杂散像素（实测 16x16 有 59 层透明度）→ 任务栏/资源管理器里糊成一团。
  Windows 官方图标规范的做法是**小尺寸用简化艺术**，本脚本照此实现。

分级策略（同一套几何语言，越小越简）：
  ≥48px  完整：底板 + 文档页 + 图片框（太阳 + 山）+ 两条文字线
  32–40  文档 + 图片框（太阳 + 山）+ 两条线（山简化）
  24px   文档 + 图片框（纯色）+ 一条线
  ≤20px  文档 + 纯色图片块（只保轮廓可辨）

绘制全部在 4 倍超采样画布上完成，最后 LANCZOS 缩小 → 边缘平滑且不发虚。

用法：python tools/draw_app_icon.py [--out view_icon.ico]
"""
import argparse
import os
import sys

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 与现有 view_icon.ico 一致的尺寸集
SIZES = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40),
         (48, 48), (64, 64), (256, 256)]

SS = 4  # 超采样倍数

BLUE_TOP = (46, 139, 255)
BLUE_BOTTOM = (11, 79, 214)
BLUE_FRAME = (17, 92, 224)
BLUE_LINE = (120, 165, 235)
WHITE = (255, 255, 255)
PAGE_EDGE = (222, 232, 246)


def _rounded_mask(size, radius):
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, size - 1, size - 1], radius=radius, fill=255)
    return mask


def _vertical_gradient(size, top, bottom):
    grad = Image.new("RGB", (1, size))
    px = grad.load()
    for y in range(size):
        t = y / max(1, size - 1)
        px[0, y] = tuple(int(top[i] + (bottom[i] - top[i]) * t)
                         for i in range(3))
    return grad.resize((size, size))


def draw_icon(size):
    """按目标尺寸绘制一枚图标（内部 4 倍超采样后缩小）。"""
    S = size * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # ── ① 底：淡蓝圆形光晕（不是实心蓝方块）────────────────────────
    # 第二版（AI 生成）的观感是「白文档为主、蓝色为点缀」，故小尺寸的
    # 程序化版必须同风格，否则 16px 下蓝底白文档 与大尺寸白文档蓝元素
    # 看起来像两个图标。淡光晕既托住白文档（在深色任务栏上不糊成一团），
    # 又不抢白文档的主体地位。
    radius = int(S * 0.22)
    halo = _vertical_gradient(S, (226, 238, 255), (206, 226, 255)).convert("RGBA")
    halo_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(halo_mask).ellipse(
        [int(S * 0.04), int(S * 0.04), S - int(S * 0.04), S - int(S * 0.04)],
        fill=255)
    halo.putalpha(halo_mask)
    img.alpha_composite(halo)

    d = ImageDraw.Draw(img)

    # ── ② 白色文档页 ──
    # 位置：水平居中偏左，垂直居中；小尺寸时略放大以占更多面积
    big = size >= 48
    pw = int(S * (0.50 if big else (0.46 if size >= 32 else 0.54)))
    ph = int(pw * 1.18)
    px0 = (S - pw) // 2
    py0 = (S - ph) // 2
    fold = int(pw * 0.30)
    corner = int(S * 0.045)

    # ── ②b 环绕弧线（仅大尺寸档）：右侧一道渐变蓝弧，呼应「流畅翻阅」 ──
    if big:
        r = int(S * 0.40)
        cx, cy = S // 2, S // 2
        # 分 4 段画，每段颜色渐变，模拟从亮蓝到深蓝
        seg_colors = [(74, 158, 255), (46, 139, 255),
                      (24, 110, 235), (11, 79, 214)]
        bbox = [cx - r, cy - r, cx + r, cy + r]
        for i, col in enumerate(seg_colors):
            start = -58 + i * 62
            d.arc(bbox, start, start + 64, fill=col,
                  width=max(2, int(S * 0.045)))

    # 文档右侧留出折角缺口，模拟"翻页"轮廓
    d.rounded_rectangle([px0, py0, px0 + pw, py0 + ph],
                        radius=corner, fill=WHITE,
                        outline=PAGE_EDGE, width=max(1, int(S * 0.012)))
    # 折角：把右上角切出一个直角三角形（同底板色 → 视觉上像折起）
    d.polygon([(px0 + pw - fold, py0), (px0 + pw, py0),
               (px0 + pw, py0 + fold)], fill=(222, 234, 252))
    d.polygon([(px0 + pw - fold, py0), (px0 + pw - fold, py0 + fold),
               (px0 + pw, py0 + fold)], fill=PAGE_EDGE)

    # ── ③ 文档内的图片框 ──
    if size >= 24:
        iw = int(pw * 0.62)
        ih = int(iw * 0.66)
        ix = px0 + int(pw * 0.19)
        iy = py0 + int(ph * 0.13)
        d.rounded_rectangle([ix, iy, ix + iw, iy + ih],
                            radius=max(1, int(iw * 0.16)), fill=BLUE_FRAME)
        if size >= 32:
            # 太阳
            r = max(1, int(iw * 0.15))
            d.ellipse([ix + int(iw * 0.16) - r, iy + int(ih * 0.20) - r,
                       ix + int(iw * 0.16) + r, iy + int(ih * 0.20) + r],
                      fill=WHITE)
            # 山（两层剪影）
            d.polygon([(ix, iy + ih), (ix + int(iw * 0.34), iy + int(ih * 0.42)),
                       (ix + int(iw * 0.66), iy + ih)], fill=(150, 200, 255))
            d.polygon([(ix + int(iw * 0.42), iy + ih),
                       (ix + int(iw * 0.74), iy + int(ih * 0.52)),
                       (ix + iw, iy + ih)], fill=WHITE)

    # ── ④ 文字线 ──
    if size >= 24:
        lw = int(pw * 0.62)
        lx = px0 + int(pw * 0.19)
        thick = max(1, int(S * 0.030))
        ly = py0 + int(ph * (0.60 if size >= 32 else 0.62))
        d.rounded_rectangle([lx, ly, lx + lw, ly + thick],
                            radius=thick // 2, fill=BLUE_LINE)
        if size >= 32:
            ly2 = ly + int(thick * 2.1)
            d.rounded_rectangle([lx, ly2, lx + int(lw * 0.72), ly2 + thick],
                                radius=thick // 2, fill=BLUE_LINE)

    # 缩回目标尺寸
    return img.resize((size, size), Image.LANCZOS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "view_icon.ico"))
    ap.add_argument("--preview", default=None,
                    help="额外导出一张各尺寸对比预览 PNG")
    args = ap.parse_args()

    frames = {}
    for s, _ in SIZES:
        frames[s] = draw_icon(s)
        print("已绘制 %dx%d" % (s, s))

    args.out = os.path.abspath(args.out)
    frames[256].save(args.out, "ICO", sizes=SIZES)
    saved = Image.open(args.out)
    print("✓ %s（%d 字节）尺寸集 %s"
          % (args.out, os.path.getsize(args.out), sorted(saved.info.get("sizes", []))))

    if args.preview:
        sheet = Image.new("RGBA", (192 * len(SIZES) + 12 * len(SIZES), 212),
                          (238, 238, 240, 255))
        x = 8
        for s, _ in SIZES:
            big = frames[s].resize((192, 192), Image.NEAREST)
            sheet.alpha_composite(big, (x, 10))
            x += 192 + 12
        sheet.convert("RGB").save(args.preview)
        print("✓ 预览: %s" % args.preview)
    return 0


if __name__ == "__main__":
    sys.exit(main())
