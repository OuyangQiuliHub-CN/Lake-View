#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.6.0 试点基准：缩略图 PNG 编码内核的 Python 基线。

目的：在写任何 Rust 代码之前，量化 ``utils/thumbnail_worker._encode_png_fast``
的真实耗时，作为「原生扩展提速 >= 20% 才保留」门槛的对照基线。

同机同素材可复现：
  * 测试 PDF 由本脚本用固定参数生成（文本 + 矢量块 + 位图块），不依赖外部素材；
  * 三档尺寸覆盖侧栏真实工作区（160x220 默认、320x440 高 DPI、640x880 上限）；
  * 每档预热 3 次后计时 30 次，取中位数为主指标，同时记录均值/p10/p90。

对比路径：
  A. ``_encode_png_fast(pix, 3)``  —— 当前生产实现（唯一门槛基线）
  B. ``pix.tobytes("png")``        —— PyMuPDF 原生编码（参考上限）
  C. ``_encode_png_fast(pix, 1)``  —— Python 最快压缩档（参考）

像素一致性：每条路径的输出都用 Pillow 解码成 RGBA 后逐字节比对，确保比较的是同一张图。

不碰用户配置、不写注册表、不启动 Qt。临时 PDF 落在 tempfile 并在退出前移除。

用法：
  python tools/bench_thumbnail.py --out native/bench/baseline_python.json
"""
import argparse
import io
import json
import os
import statistics
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from utils.thumbnail_worker import _encode_png_fast  # noqa: E402

# (名称, 目标宽, 目标高, 渲染倍率) —— 与 _render_thumb 默认 scale=2.0 对齐
CASES = [
    ("small_160x220", 160, 220, 2.0),
    ("medium_320x440", 320, 440, 2.0),
    ("large_640x880", 640, 880, 2.0),
]
WARMUP = 3
ROUNDS = 30


def make_fixture_pdf(path):
    """生成 8 页固定内容 PDF：文本 + 矢量块 + 位图块，接近真实文档复杂度。"""
    import pymupdf as fitz
    doc = fitz.open()
    for i in range(8):
        page = doc.new_page(width=595, height=842)  # A4
        page.insert_text((56, 72 + i * 2),
                         "Lake View 1.6.0 thumbnail benchmark", fontsize=16)
        for k in range(24):
            x = 50 + (k % 6) * 88
            y = 130 + (k // 6) * 96
            page.draw_rect(fitz.Rect(x, y, x + 66, y + 52),
                           color=(0.15, 0.32 + k * 0.01, 0.55),
                           fill=(0.85, 0.88 + (k % 3) * 0.03, 0.92), width=1.2)
    doc.save(path, garbage=3, deflate=True)
    doc.close()


def measure(fn, rounds=ROUNDS):
    """预热后计 rounds 次，返回排序后的毫秒样本列表。"""
    for _ in range(WARMUP):
        if not fn():
            raise RuntimeError("encoder returned empty bytes")
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter_ns()
        blob = fn()
        samples.append((time.perf_counter_ns() - t0) / 1e6)
        if not blob:
            raise RuntimeError("encoder returned empty bytes")
    return sorted(samples), blob


def stats_of(samples):
    n = len(samples)
    return {
        "median_ms": round(statistics.median(samples), 4),
        "mean_ms": round(statistics.fmean(samples), 4),
        "p10_ms": round(samples[max(0, int(n * 0.1) - 1)], 4),
        "p90_ms": round(samples[min(n - 1, int(n * 0.9))], 4),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="native/bench/baseline_python.json",
                        help="基准报告输出路径（相对项目根）")
    parser.add_argument("--native", action="store_true",
                        help="加入 Rust 原生编码路径（1.6.0 试点验收用）")
    args = parser.parse_args()

    import pymupdf as fitz
    from PIL import Image

    print("[bench] pymupdf", fitz.VersionBind)

    # --native 需要真的装了扩展：缺失时**明确报错退出**，绝不静默用 Python
    # 基线冒充 native 数字（那会让「提速 >=20%」的闸门失去意义）。
    native_module = None
    if args.native:
        try:
            import lakeview_native  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(
                "[bench] 未能导入 lakeview_native（%r）。\n"
                "        原生扩展尚未构建，请先在有 MSVC Build Tools 的机器上：\n"
                "          cd native/lakeview_native && cargo test\n"
                "          maturin build --release -i <python.exe> && pip install --force-reinstall <wheel>\n"
                "        然后重跑：python tools/bench_thumbnail.py --native "
                "--out native/bench/baseline_native.json\n" % (exc,))
            return 2
        native_module = lakeview_native
        print("[bench] lakeview_native 已加载：版本 %s / ABI %s"
              % (getattr(native_module, "__version__", "?"),
                 getattr(native_module, "abi_version", "?")))

    fd, pdf_path = tempfile.mkstemp(prefix="lv_bench_", suffix=".pdf")
    os.close(fd)
    report = {
        "kind": "native_pilot" if args.native else "python_baseline",
        "python": sys.version.split()[0],
        "pymupdf": fitz.VersionBind,
        "warmup": WARMUP,
        "rounds": ROUNDS,
        "cases": [],
    }

    try:
        make_fixture_pdf(pdf_path)
        doc = fitz.open(pdf_path)
        page = doc[0]

        for name, w, h, scale in CASES:
            zoom = min((w * scale) / page.rect.width,
                       (h * scale) / page.rect.height)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            print(f"\n[{name}] pixmap {pix.width}x{pix.height} "
                  f"n={pix.n} stride={pix.stride}")

            runners = [
                ("encode_py_level3", lambda p=pix: _encode_png_fast(p, 3)),
                ("encode_pymupdf", lambda p=pix: p.tobytes("png")),
                ("encode_py_level1", lambda p=pix: _encode_png_fast(p, 1)),
            ]
            if args.native:
                # Rust 内核直接调用（不经过 native_encode 的回退包装），
                # 这样 bench 数字不会被 ImportError 静默替换成 Python 基线。
                runners.append((
                    "encode_rust_level3",
                    lambda p=pix: native_module.encode_png(
                        p.samples, p.width, p.height, p.n, p.stride, 3)))
            outputs = {}
            case_result = {"target": f"{w}x{h} scale={scale}",
                           "pix_size": [int(pix.width), int(pix.height)],
                           "results": {}}
            for label, fn in runners:
                samples, blob = measure(fn)
                outputs[label] = blob
                rec = stats_of(samples)
                rec["bytes"] = len(blob)
                case_result["results"][label] = rec
                print(f"  {label:18s} median={rec['median_ms']:8.3f} ms  "
                      f"mean={rec['mean_ms']:8.3f} ms  size={rec['bytes']:7d} B")

            decoded = {
                label: Image.open(io.BytesIO(blob)).convert("RGBA").tobytes()
                for label, blob in outputs.items()
            }
            baseline = decoded["encode_py_level3"]
            identical = all(v == baseline for v in decoded.values())
            case_result["pixels_identical"] = identical
            print(f"  像素一致性: {'PASS' if identical else 'FAIL'}")
            if args.native:
                base_ms = case_result["results"]["encode_py_level3"]["median_ms"]
                rust_ms = case_result["results"]["encode_rust_level3"]["median_ms"]
                speedup = round(base_ms / rust_ms, 3) if rust_ms else 0.0
                saving = round((1.0 - rust_ms / base_ms) * 100.0, 2) if base_ms else 0.0
                case_result["native_vs_python"] = {
                    "python_median_ms": base_ms,
                    "rust_median_ms": rust_ms,
                    "speedup_x": speedup,
                    "saving_percent": saving,
                }
                print(f"  原生提速: {speedup:.2f}x（省 {saving:.1f}%）"
                      f" 门槛 >=20%: {'PASS' if saving >= 20.0 else 'FAIL'}")
            report["cases"].append(case_result)
        doc.close()
    finally:
        try:
            os.remove(pdf_path)
        except OSError:
            pass

    out_path = os.path.join(ROOT, args.out)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(f"\n报告已写入: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
