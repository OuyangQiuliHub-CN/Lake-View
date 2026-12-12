#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从生成式图标源图制作 Windows 应用图标（ICO + 内嵌 base64 同步）。

完整流程：
  1. 裁掉生成图自带的水印（右下角）与多余留白 → 居中裁方
  2. 按「边角种子色」容差泛洪抠掉背景（生成图背景常是米色，不是纯白，
     用绝对亮度阈值会失效，见 tools/remove_bg_by_seed.py）
  3. 生成 8 尺寸 ICO（16/20/24/32/40/48/64/256）覆盖 view_icon.ico
  4. 同步 utils/embedded_icons.py 里的内嵌 base64（窗口/任务栏图标走它）

用法：
    python tools/make_app_icon.py <源图> [--watermark-cut 940] [--tol 20]

⚠️ **不要用 tools/remove_white_bg.py 处理生成图**：它按绝对亮度阈值
   （min(R,G,B)>=235）判定白底，而生成图的米色背景 min≈229 < 235 → 抠不掉。
"""
import argparse
import base64
import io
import os
import re
import sys

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 与现有 view_icon.ico 保持一致的尺寸集
ICO_SIZES = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40),
              (48, 48), (64, 64), (256, 256)]

EMBEDDED = os.path.join(ROOT, "utils", "embedded_icons.py")


def crop_watermark(im, cut):
    """裁掉底部水印区并居中裁成正方形。"""
    w, h = im.size
    if cut and cut < h:
        im = im.crop((0, 0, w, cut))
    side = min(im.size)
    x0 = (im.width - side) // 2
    im = im.crop((x0, 0, x0 + side, side)).resize((1024, 1024), Image.LANCZOS)
    return im


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("--watermark-cut", type=int, default=940,
                    help="保留的像素高度（底部多出的水印被裁掉）")
    ap.add_argument("--tol", type=int, default=20, help="背景容差")
    ap.add_argument("--no-embed", action="store_true", help="不同步内嵌 base64")
    args = ap.parse_args()

    im = Image.open(args.source).convert("RGBA")
    print("源图: %s %s" % (os.path.basename(args.source), im.size))

    im = crop_watermark(im, args.watermark_cut)
    work = os.path.join(ROOT, "build_trash", "_app_icon_work.png")
    os.makedirs(os.path.dirname(work), exist_ok=True)
    im.save(work, "PNG")

    # 背景抠除（种子色容差泛洪）
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import remove_bg_by_seed  # noqa: E402
    rc = remove_bg_by_seed.main  # 复用其实现
    del rc
    # 直接调用其核心流程
    seed = remove_bg_by_seed.seed_color(im)
    from collections import deque
    w, h = im.size
    px = im.load()
    tol2 = args.tol * args.tol
    visited = bytearray(w * h)
    q = deque()

    def near(p):
        r, g, b = p[:3]
        dr, dg, db = r - seed[0], g - seed[1], b - seed[2]
        return dr * dr + dg * dg + db * db <= tol2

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
        r, g, b, _a = px[x, y]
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
    print("背景种子色 %s，清除像素 %d" % (seed, cleared))
    im.save(work, "PNG")

    # 生成 ICO
    ico = os.path.join(ROOT, "view_icon.ico")
    im.save(ico, "ICO", sizes=ICO_SIZES)
    saved = Image.open(ico)
    print("✓ view_icon.ico 已更新（%d 字节），尺寸集 %s"
          % (os.path.getsize(ico), sorted(saved.info.get("sizes", []))))

    # 同步内嵌 base64
    if not args.no_embed:
        data = open(ico, "rb").read()
        b64 = base64.b64encode(data).decode("ascii")
        lines = [b64[i:i + 76] for i in range(0, len(b64), 76)]
        block = '_APP_ICON_DATA = """' + "\n".join(lines) + '"""'
        src = io.open(EMBEDDED, encoding="utf-8").read()
        new, n = re.subn(r'_APP_ICON_DATA = """.*?"""',
                         lambda m: block, src, flags=re.S)
        assert n == 1, "未找到 _APP_ICON_DATA 块"
        io.open(EMBEDDED, "w", encoding="utf-8").write(new)
        print("✓ utils/embedded_icons.py 内嵌数据已同步（%d 字符）" % len(b64))
    print("中间文件: %s" % work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
