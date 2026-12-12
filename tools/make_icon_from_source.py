#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把用户提供的 JPG 图标转成多尺寸透明 ICO，替换 view_icon.ico。

流程：JPG → PNG（放大到 1024）→ 四边 BFS 去白底 → 多尺寸 ICO。

⚠️ 去白底必须用 tools/remove_white_bg.py（洪水填充，只挖与边界连通的白色，
   不会误删图标内部的白色元素）；直接用全局白阈值会挖穿图标语义。

用法：python tools/make_icon_from_source.py <源图> [输出 ico]
"""
import os
import subprocess
import sys

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 与现有 view_icon.ico 保持一致的尺寸集
ICO_SIZES = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40),
              (48, 48), (64, 64), (256, 256)]


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    src = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "view_icon.ico")
    work = os.path.join(ROOT, "build_trash", "_icon_src.png")
    os.makedirs(os.path.dirname(work), exist_ok=True)

    # ① JPG → PNG（统一放大到 1024，各尺寸用 LANCZOS 缩放，边缘更干净）
    im = Image.open(src).convert("RGBA")
    print("源图: %s  原始尺寸: %s" % (os.path.basename(src), im.size))
    if max(im.size) < 1024:
        ratio = 1024.0 / max(im.size)
        im = im.resize((max(1, int(im.width * ratio)),
                        max(1, int(im.height * ratio))),
                        Image.LANCZOS)
        print("放大到: %s" % (im.size,))
    im.save(work, "PNG")
    print("中间 PNG: %s" % work)

    # ② 四边 BFS 去白底（用项目现成工具）
    tool = os.path.join(ROOT, "tools", "remove_white_bg.py")
    proc = subprocess.run([sys.executable, tool, work],
                          capture_output=True, text=True)
    sys.stdout.write(proc.stdout)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        return proc.returncode

    # ③ 生成多尺寸 ICO
    clean = Image.open(work).convert("RGBA")
    clean.save(out, "ICO",
               sizes=ICO_SIZES,
               append_images=[])
    # Pillow 的 ICO 保存：sizes 参数会按需缩放；再确认实际写入的尺寸集
    saved = Image.open(out)
    print("\n已写出: %s" % out)
    print("尺寸集: %s" % sorted(saved.info.get("sizes", [])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
