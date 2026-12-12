#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按「与边角种子色的距离」做容差泛洪抠背景（生成式图标的米色/浅色背景专用）。

为什么不能直接用 tools/remove_white_bg.py：
  那个工具按绝对亮度阈值（min(R,G,B) >= 235）判断"白色"。而生成式图标的
  背景常是**米色**（约 233,231,229），min=229 < 235 → 阈值判定失效，四角
  仍是米色。而文档本身是纯白（255,255,255），与米色背景只差 ~30。

本工具的做法：
  1. 取四个角的像素作为**背景种子色**（取中位数，抗噪）；
  2. 从图像四边出发做 BFS 泛洪，把「与种子色的欧氏距离 < 容差」的像素
     置为透明；
  3. 文档（纯白）与米色背景距离明显 > 容差 → 不会被误删；
     文档边缘的抗锯齿过渡带会被部分抠掉 → 反而没有米色残留。

用法：python tools/remove_bg_by_seed.py <图片> [--tol 22] [--out 输出.png]
"""
import argparse
import os
import sys
from collections import deque

from PIL import Image


def seed_color(im):
    """取四角像素的中位数作为背景种子色。"""
    w, h = im.size
    pts = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1),
           (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2)]
    samples = [im.getpixel(p)[:3] for p in pts]
    med = tuple(sorted(s[i] for s in samples)[len(samples) // 2]
                for i in range(3))
    return med


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--tol", type=int, default=22)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    im = Image.open(args.image).convert("RGBA")
    w, h = im.size
    px = im.load()
    seed = seed_color(im)
    tol2 = args.tol * args.tol

    def near(p):
        r, g, b = p[:3]
        dr, dg, db = r - seed[0], g - seed[1], b - seed[2]
        return dr * dr + dg * dg + db * db <= tol2

    visited = bytearray(w * h)
    q = deque()

    def push(x, y):
        idx = y * w + x
        if not visited[idx] and near(px[x, y]):
            visited[idx] = 1
            q.append((x, y))

    for x in range(w):
        push(x, 0)
        push(x, h - 1)
    for y in range(h):
        push(0, y)
        push(w - 1, y)

    cleared = 0
    while q:
        x, y = q.popleft()
        r, g, b, a = px[x, y]
        px[x, y] = (r, g, b, 0)
        cleared += 1
        if x > 0:
            push(x - 1, y)
        if x < w - 1:
            push(x + 1, y)
        if y > 0:
            push(x, y - 1)
        if y < h - 1:
            push(x, y + 1)

    out = args.out or args.image
    im.save(out, "PNG")
    corners = [im.getpixel(p)[3] for p in
               ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    print("种子色:", seed, "| 容差:", args.tol)
    print("清除像素:", cleared, "| 四角 alpha:", corners,
          "| 透明" if all(c == 0 for c in corners) else "| ⚠️ 未全透明")
    print("已写出:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
