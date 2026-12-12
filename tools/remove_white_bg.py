#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
remove_white_bg.py — 图标去白底工具（可复用）

============================================================
算法：四边 BFS 洪水填充（flood fill from the four edges）
============================================================
从图像「四条边界」的像素出发，把 **与边界连通** 且 **min(R,G,B) >= WHITE_THRESHOLD**
的像素区域 alpha 置 0，从而实现：

  * 只挖穿「与边缘相连」的白色背景；
  * 绝不会把图标「内部」的白色元素（如白底符号、白色描边环）误删；
  * 前景（彩色三角、红色符号、黑色描边等）保持基本不变。

为何严禁「全局白阈值」：
  若简单地把整张图里所有近白像素都置透明，图标内部本应保留的白色元素
  （例如白色感叹号、白色描边）会被一并挖穿，破坏图标语义。因此本工具
  只对「从边界可达的近白区域」动手 —— 内部孤立的近白像素不会被触及。

============================================================
特性
============================================================
  * 通用：同时支持 PNG 与多帧 ICO（ICO 逐帧处理后再合并写回）。
  * 默认就地覆盖（文件名不变，保证运行/打包能加载到）；
    也可通过 --out 输出到指定目录或文件。
  * 自动打印「处理前/后」自检指标：四角 alpha、实心区白色占比、
    前景像素数量变化、清除像素数。

依赖：Pillow (PIL) >= 9.0

用法示例：
  python tools/remove_white_bg.py error_icon.png stop_icon.png
  python tools/remove_white_bg.py *.png --out cleaned/
  python tools/remove_white_bg.py app.ico --threshold 240 --out out.ico
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import deque
from typing import List, Optional, Sequence, Tuple

from PIL import Image, ImageSequence

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
# 近白判定阈值：三个通道的最小值 >= 该值即视为「白/背景候选」。
# 默认 235（对 8-bit 通道而言已是肉眼纯白，可容忍极轻的抗锯齿灰边）。
WHITE_THRESHOLD: int = 235

# 实心（前景）判定阈值：alpha > 该值视为图标「实心内容」。
# 用于自检指标（实心区白占比、前景像素数）。
SOLID_ALPHA: int = 128

# 支持作为「单文件输出」识别的图片扩展名。
_IMAGE_EXTS = (".png", ".ico", ".bmp", ".gif", ".tif", ".tiff")


# ---------------------------------------------------------------------------
# 核心算法
# ---------------------------------------------------------------------------
def flood_remove_white(img: Image.Image, threshold: int = WHITE_THRESHOLD) -> int:
    """
    四边 BFS 洪水填充：将与图像四条边界连通、且 min(R,G,B) >= threshold 的像素
    alpha 置 0（置为透明）。

    连通性约束：只有「白色像素」才会向 4 邻域扩散；非白像素（彩色前景、黑色描边）
    既不会被清除，也不会成为扩散通道。因此内部孤立的白色元素不会被误删。

    :param img: 必须为 RGBA 模式的图像（调用方负责 convert('RGBA')）。
    :param threshold: 近白阈值，默认 WHITE_THRESHOLD。
    :return: 本次被清除（alpha 由非 0 置 0）的像素数量。
    """
    width, height = img.size
    if width == 0 or height == 0:
        return 0

    px = img.load()
    queue: deque = deque()
    seen: set = set()

    # 种子：四条边上的所有像素。
    for x in range(width):
        for y in (0, height - 1):
            if (x, y) not in seen:
                seen.add((x, y))
                queue.append((x, y))
    for y in range(height):
        for x in (0, width - 1):
            if (x, y) not in seen:
                seen.add((x, y))
                queue.append((x, y))

    cleared = 0
    while queue:
        x, y = queue.popleft()
        r, g, b, a = px[x, y]
        if min(r, g, b) >= threshold:
            # 与边界连通的近白像素 -> 置透明。
            if a != 0:
                px[x, y] = (r, g, b, 0)
                cleared += 1
            # 无论原本是否透明，只要是白色连通域就继续向 4 邻域扩散，
            # 以便把整片相连的白色背景（含原本 alpha=0 的近白区域）一网打尽。
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < width and 0 <= ny < height and (nx, ny) not in seen:
                    seen.add((nx, ny))
                    queue.append((nx, ny))
        # 非白像素：不清除、不扩散（前景/描边被安全保留）。
    return cleared


# ---------------------------------------------------------------------------
# 自检指标
# ---------------------------------------------------------------------------
def compute_metrics(
    img: Image.Image,
    white_th: int = WHITE_THRESHOLD,
    solid_th: int = SOLID_ALPHA,
) -> dict:
    """
    统计单帧图像的去白底自检指标。

    :param img: RGBA 模式图像。
    :param white_th: 近白阈值。
    :param solid_th: 实心 alpha 阈值。
    :return: 含四角 alpha、实心像素数、实心区近白像素数、前景像素数、白色占比的字典。
    """
    width, height = img.size
    px = img.load()

    c0 = px[0, 0][3]
    c1 = px[width - 1, 0][3]
    c2 = px[0, height - 1][3]
    c3 = px[width - 1, height - 1][3]

    solid = 0          # 实心像素总数（alpha > solid_th）
    solid_white = 0    # 实心区中近白像素数
    for y in range(height):
        for x in range(width):
            r, g, b, a = px[x, y]
            if a > solid_th:
                solid += 1
                if min(r, g, b) >= white_th:
                    solid_white += 1

    white_ratio = (solid_white / solid) if solid else 0.0
    return {
        "corners": (c0, c1, c2, c3),
        "solid": solid,
        "solid_white": solid_white,
        "fg": solid,  # 前景像素数（以实心像素近似）
        "white_ratio": white_ratio,
    }


# ---------------------------------------------------------------------------
# 单文件处理
# ---------------------------------------------------------------------------
def _resolve_out_path(src: str, out: Optional[str]) -> str:
    """
    根据 --out 参数解析输出路径。

    :param src: 输入文件绝对/相对路径。
    :param out: 用户传入的 --out 值（可能为 None、目录或文件路径）。
    :return: 最终写入路径。
    """
    if out is None:
        return src  # 默认就地覆盖

    ext = os.path.splitext(out)[1].lower()
    is_file_target = ext in _IMAGE_EXTS

    if is_file_target:
        return out

    # 否则视为目录（含 out == '.' 或不存在的路径）。
    os.makedirs(out, exist_ok=True)
    return os.path.join(out, os.path.basename(src))


def process_file(
    src: str,
    out: Optional[str] = None,
    threshold: int = WHITE_THRESHOLD,
) -> dict:
    """
    处理单个图标文件（支持 PNG / 多帧 ICO）。

    流程：加载 ->（逐帧 convert RGBA）-> 记录处理前指标 -> 四边 BFS 去白 ->
    记录处理后指标 -> 写回（默认就地覆盖）。

    :param src: 输入文件路径。
    :param out: 输出路径（None=就地覆盖，目录=同名字输出，文件=指定文件）。
    :param threshold: 近白阈值。
    :return: 含文件路径、各帧清除数、首帧前后指标的结果字典。
    """
    if not os.path.exists(src):
        raise FileNotFoundError(f"输入文件不存在: {src}")

    src_img = Image.open(src)
    out_path = _resolve_out_path(src, out)

    # 决定输出格式：优先取 --out 扩展名，否则沿用原格式（缺省 PNG）。
    out_ext = os.path.splitext(out_path)[1].lower()
    out_format = (out_ext[1:].upper() if out_ext in _IMAGE_EXTS else None) or src_img.format or "PNG"
    if out_format == "ICO":
        out_format = "ICO"

    frames: List[Image.Image] = []
    before_metrics_per_frame: List[dict] = []
    cleared_total = 0

    for frame in ImageSequence.Iterator(src_img):
        rgba = frame.convert("RGBA")
        before = compute_metrics(rgba, threshold)
        cleared = flood_remove_white(rgba, threshold)
        cleared_total += cleared
        before_metrics_per_frame.append(before)
        frames.append(rgba)

    src_img.close()

    # 写回：多帧 ICO 用 save_all 合并，其余仅写首帧。
    if out_format == "ICO" and len(frames) > 1:
        frames[0].save(
            out_path, format="ICO", save_all=True, append_images=frames[1:]
        )
    else:
        frames[0].save(out_path, format=out_format)

    # 报告采用首帧（代表性）的前后指标；多帧时额外给出总清除数。
    before = before_metrics_per_frame[0]
    after = compute_metrics(frames[0], threshold)

    return {
        "src": src,
        "out": out_path,
        "format": out_format,
        "frames": len(frames),
        "cleared_total": cleared_total,
        "before": before,
        "after": after,
    }


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def _fmt_ratio(ratio: float) -> str:
    return f"{ratio * 100:.2f}%"


def print_report(result: dict) -> None:
    """打印单个文件的处理前后自检报告。"""
    before = result["before"]
    after = result["after"]
    fg_delta = after["fg"] - before["fg"]

    print(f"文件: {os.path.basename(result['src'])}  ->  {result['out']}")
    print(f"  格式/帧数     : {result['format']} / {result['frames']} 帧")
    print(f"  四角 alpha    : 前 {before['corners']}  /  后 {after['corners']}")
    print(
        f"  实心区白占比  : 前 {_fmt_ratio(before['white_ratio'])}  /  "
        f"后 {_fmt_ratio(after['white_ratio'])}"
    )
    print(
        f"  前景像素数    : 前 {before['fg']}  /  后 {after['fg']}  "
        f"(变化 {fg_delta:+d})"
    )
    print(f"  清除白底像素  : {result['cleared_total']}")
    # 断言式自检提示
    corners_ok = all(a == 0 for a in after["corners"])
    fg_ok = abs(fg_delta) <= max(1, int(0.02 * before["fg"]))  # 允许 ≤2% 波动（抗锯齿）
    print(
        f"  自检          : 四角透明={'OK' if corners_ok else 'FAIL'}  "
        f"前景基本不变={'OK' if fg_ok else 'CHECK'}"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="图标去白底工具：四边 BFS 洪水填充，只清与边界相连的白色背景。"
    )
    parser.add_argument(
        "inputs", nargs="+", help="一个或多个输入图片（PNG / ICO）。"
    )
    parser.add_argument(
        "--out",
        default=None,
        help="输出路径：省略则就地覆盖；传目录则同名输出；传图片文件则写入该文件。",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=WHITE_THRESHOLD,
        help=f"近白阈值（min(R,G,B)>=该值视为白），默认 {WHITE_THRESHOLD}。",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    print("=" * 64)
    print("remove_white_bg — 四边 BFS 去白底")
    print("=" * 64)
    total_cleared = 0
    for src in args.inputs:
        try:
            result = process_file(src, out=args.out, threshold=args.threshold)
        except Exception as exc:  # noqa: BLE001 - 单文件失败不应中断其余文件
            print(f"[ERROR] 处理失败 {src}: {exc}")
            continue
        print_report(result)
        print("-" * 64)
        total_cleared += result["cleared_total"]

    print(f"完成。共清除白底像素：{total_cleared}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
