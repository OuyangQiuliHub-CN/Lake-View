# -*- coding: utf-8 -*-
"""QA — Rust 缩略图编码器的 PNG 容器格式 + ABI 版本解耦（1.6.0 试点资产回归）。

**纯 Python，不依赖 Rust 工具链**：本机没有 MSVC 链接器，Rust 侧无法编译，
因此这里用「等价手段」自证格式正确性，并留作将来的回归：

  N1  按 PNG 规范（RFC 2083 §11.2.3）构造的 PNG（IDAT = RFC1950 zlib 流）
      能被 **Pillow 和 PyQt6 同时**解码，且像素与源数据逐字节一致；
  N2  对照组：IDAT 换成**裸 DEFLATE(RFC1951)** 的同一张 PNG，
      Pillow 与 PyQt6 **都解不出来**（证明旧写法确实产出坏 PNG，
      也证明本测试具备鉴别力，不是「什么都能过」的假阳性）；
  N3  产品现行实现 ``thumbnail_worker._encode_png_fast`` 的输出
      同样能被 Pillow 和 PyQt6 解码（产品路径的容器格式回归）；
  N4  源码静态断言：``native/lakeview_native/src/lib.rs`` 使用 ``ZlibEncoder``
      且**不出现** ``DeflateEncoder``（防止将来被改回坏写法）；
  N5  ABI 版本解耦：``native/lakeview_native/ABI_VERSION`` 文件内容
      == ``utils/native_encode.EXPECTED_ABI_VERSION``，且 Python 侧按
      ``abi_version`` 校验（不再用 ``__version__`` 校验）；
  N6  用 Python 复刻 Rust 的行拼接算法（stride 取行、行尾填充不污染像素、
      channels 1/3/4 的 color type），产物同样能被 Pillow 与 PyQt6 解码；
  N7  ``utils.native_encode`` 在扩展缺失时回退纯 Python，输出与原实现
      **逐字节相同**，且诊断只写 stderr（stdout 必须为空）。

运行：
    QT_QPA_PLATFORM=offscreen python qa_native_png_format_tests.py
退出码 0 = 全部通过。
"""

import io
import os
import struct
import sys
import zlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gui._qt_compat import QApplication, QImage  # noqa: E402
from utils import native_encode  # noqa: E402
from utils.thumbnail_worker import _encode_png_fast  # noqa: E402

_RESULTS = []
APP = None

LIB_RS = os.path.join(ROOT, "native", "lakeview_native", "src", "lib.rs")
CARGO_TOML = os.path.join(ROOT, "native", "lakeview_native", "Cargo.toml")
PYPROJECT_TOML = os.path.join(ROOT, "native", "lakeview_native", "pyproject.toml")
ABI_VERSION_FILE = os.path.join(ROOT, "native", "lakeview_native", "ABI_VERSION")


# ────────────────────────── 断言工具 ──────────────────────────


def ok(cond, msg):
    assert cond, msg


def _short(value, limit=96):
    """把值截断成短字符串（字节串可能有几十 KB，进日志会刷屏）。"""
    text = repr(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "...<%d chars>" % len(text)


def eq(actual, expected, msg):
    assert actual == expected, "%s (期望 %s, 实际 %s)" % (
        msg, _short(expected), _short(actual))


def run(name, fn):
    try:
        fn()
        _RESULTS.append((name, True, ""))
        print("[PASS] %s" % name)
    except AssertionError as exc:
        _RESULTS.append((name, False, str(exc)))
        print("[FAIL] %s : %s" % (name, exc))
    except Exception as exc:  # noqa: BLE001
        _RESULTS.append((name, False, repr(exc)))
        print("[FAIL] %s : %r" % (name, exc))


# ────────────────────────── PNG 构造工具 ──────────────────────────


def _chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def build_png(width, height, color_type, idat_payload):
    """按 PNG 规范拼一个最小 PNG（IDAT 内容由调用方决定）。"""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", idat_payload)
            + _chunk(b"IEND", b""))


def build_rows(width, height, channels, stride=None):
    """构造测试像素：每行 width*channels 字节，行尾可带填充字节。

    Returns:
        tuple: ``(samples, rows_scanline)`` —— samples 是带 stride 的原始缓冲，
        rows_scanline 是「filter byte 0 + 有效行数据」的扫描流。
    """
    row_bytes = width * channels
    stride = row_bytes if stride is None else stride
    samples = bytearray()
    for y in range(height):
        for x in range(row_bytes):
            samples.append((y * 37 + x * 11) % 251)
        samples.extend(b"\xAA\xBB\xCC\xDD" * ((stride - row_bytes) // 4))
    scanline = bytearray()
    for y in range(height):
        scanline.append(0)                      # filter type 0
        scanline.extend(samples[y * stride:y * stride + row_bytes])
    return bytes(samples), bytes(scanline)


def decode_with_pillow(blob):
    """用 Pillow 解码；返回 RGBA 字节。失败抛异常。"""
    from PIL import Image
    with Image.open(io.BytesIO(blob)) as image:
        return image.convert("RGBA").tobytes()


def pillow_decodes(blob):
    """Pillow 能否解码（不抛异常即算成功）。"""
    try:
        decode_with_pillow(blob)
        return True
    except Exception:  # noqa: BLE001
        return False


def qt_decodes(blob):
    """PyQt6 的 QImage 能否解码（loadFromData 返回 True 即成功）。"""
    image = QImage()
    try:
        return bool(image.loadFromData(blob))
    except Exception:  # noqa: BLE001
        return False


def expected_rgba(width, height, channels, samples, stride=None):
    """按 build_rows 的造数规则算出期望的 RGBA 字节（独立于任何解码器）。"""
    row_bytes = width * channels
    stride = row_bytes if stride is None else stride
    out = bytearray()
    for y in range(height):
        row = samples[y * stride:y * stride + row_bytes]
        for px in range(width):
            if channels == 1:
                gray = row[px]
                out.extend((gray, gray, gray, 255))
            elif channels == 3:
                out.extend((row[px * 3], row[px * 3 + 1], row[px * 3 + 2], 255))
            else:
                out.extend((row[px * 4], row[px * 4 + 1],
                            row[px * 4 + 2], row[px * 4 + 3]))
    return bytes(out)


def qt_pixels(blob):
    """用 PyQt6 解码并取 RGBA 字节（用于逐像素比对）。"""
    image = QImage()
    ok(image.loadFromData(blob), "QImage 应能解码该 PNG")
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
    ok(not converted.isNull(), "转换后的 QImage 不应为空")
    size = converted.sizeInBytes()
    return converted.constBits().asstring(size)


# ────────────────────────── N1 / N2 容器格式 ──────────────────────────


def test_n1_zlib_container_decodes_in_both():
    """N1：RFC1950 容器的 PNG，Pillow 与 PyQt6 都能解且像素一致。"""
    width, height, channels = 9, 5, 3
    samples, scanline = build_rows(width, height, channels)
    png = build_png(width, height, 2, zlib.compress(scanline, 3))
    ok(pillow_decodes(png), "Pillow 应能解码 RFC1950 容器 PNG")
    ok(qt_decodes(png), "PyQt6 应能解码 RFC1950 容器 PNG")
    # 像素与源数据一致（RGB → RGBA 展开）
    expected = expected_rgba(width, height, channels, samples)
    eq(decode_with_pillow(png), expected, "Pillow 解出的像素应与源一致")
    eq(qt_pixels(png), expected, "PyQt6 解出的像素应与源一致")


def test_n2_raw_deflate_is_rejected_by_both():
    """N2：裸 DEFLATE(RFC1951) 的同一张 PNG，Pillow 与 PyQt6 都解不出来。"""
    width, height, channels = 9, 5, 3
    _samples, scanline = build_rows(width, height, channels)
    compressor = zlib.compressobj(3, zlib.DEFLATED, -15)   # -15 = 裸 deflate
    raw_deflate = compressor.compress(scanline) + compressor.flush()
    png = build_png(width, height, 2, raw_deflate)
    ok(not pillow_decodes(png),
       "Pillow 应解不出裸 deflate 的 PNG（旧写法的真实后果）")
    ok(not qt_decodes(png),
       "PyQt6 应解不出裸 deflate 的 PNG（旧写法的真实后果）")
    # 同一份扫描流包成 zlib 容器后必须能解 —— 证明差别只在容器层
    ok(pillow_decodes(build_png(width, height, 2, zlib.compress(scanline, 3))),
       "同样的扫描流包成 zlib 容器后 Pillow 必须能解")


# ────────────────────────── N3 产品路径回归 ──────────────────────────


def test_n3_product_encoder_output_decodes_in_both():
    """N3：产品现行 _encode_png_fast 的输出，两种解码器都能读。"""
    width, height, channels = 11, 7, 3
    samples, _scanline = build_rows(width, height, channels)

    class _Pix:
        pass

    pix = _Pix()
    pix.width = width
    pix.height = height
    pix.n = channels
    pix.stride = width * channels
    pix.samples = samples
    blob = _encode_png_fast(pix, 3)
    ok(blob, "_encode_png_fast 应产出 PNG")
    ok(pillow_decodes(blob), "Pillow 应能解码产品实现输出")
    ok(qt_decodes(blob), "PyQt6 应能解码产品实现输出")
    eq(decode_with_pillow(blob), qt_pixels(blob),
       "两种解码器解出的像素应完全一致")


# ────────────────────────── N4 源码静态断言 ──────────────────────────


def test_n4_source_uses_zlib_encoder():
    """N4：lib.rs 必须用 ZlibEncoder，且不得出现 DeflateEncoder。"""
    with open(LIB_RS, encoding="utf-8") as fh:
        src = fh.read()
    ok("ZlibEncoder" in src, "lib.rs 应使用 ZlibEncoder")
    ok("DeflateEncoder" not in src,
       "lib.rs 不得出现 DeflateEncoder（裸 deflate 不是合法的 IDAT 载荷）")
    ok("use flate2::write::ZlibEncoder;" in src,
       "应显式 import flate2::write::ZlibEncoder")
    # 模块文档里的错误说法也必须改掉
    ok("IDAT 使用 **raw deflate**" not in src,
       "模块文档仍宣称 IDAT 用 raw deflate，与 PNG 规范相反")
    ok("RFC 1950" in src, "模块文档应说明 IDAT 是 RFC1950 zlib 流")
    # 单元测试必须存在
    ok("#[cfg(test)]" in src, "lib.rs 应包含 #[cfg(test)] 单元测试")
    for name in ("idat_is_zlib_datastream", "color_types_follow_channels",
                 "stride_padding_does_not_leak_into_pixels",
                 "invalid_parameters_return_empty_vec"):
        ok("fn %s(" % name in src, "缺少单元测试 %s" % name)


# ────────────────────────── N5 ABI 版本解耦 ──────────────────────────


def test_n5_abi_version_single_source():
    """N5：ABI 版本唯一来源是 ABI_VERSION 文件，Python 侧按 abi_version 校验。"""
    ok(os.path.exists(ABI_VERSION_FILE), "应存在 ABI_VERSION 文件")
    with open(ABI_VERSION_FILE, encoding="utf-8") as fh:
        raw = fh.read()
    eq(raw.strip(), "1", "ABI_VERSION 文件内容应为 1")
    eq(native_encode.EXPECTED_ABI_VERSION, raw.strip(),
       "Python 侧 EXPECTED_ABI_VERSION 必须与 ABI_VERSION 文件一致")
    # Rust 侧必须从该文件内联（单一来源）
    with open(LIB_RS, encoding="utf-8") as fh:
        src = fh.read()
    ok('include_str!("../ABI_VERSION")' in src,
       "Rust 侧应以 include_str! 内联 ABI_VERSION 文件")
    ok('m.add("abi_version"' in src, "Rust 侧应导出 abi_version")
    ok('env!("CARGO_PKG_VERSION")' in src,
       "Rust 侧 __version__ 应取自 Cargo 包版本（与 Cargo.toml 同源）")
    # Python 侧不得再按 __version__ 做门控
    with open(os.path.join(ROOT, "utils", "native_encode.py"), encoding="utf-8") as fh:
        py_src = fh.read()
    ok("EXPECTED_VERSION" not in py_src,
       "Python 侧不应再有 EXPECTED_VERSION（产品版本与扩展解耦）")
    ok('getattr(lakeview_native, "abi_version"' in py_src,
       "Python 侧应按 abi_version 校验")
    ok("ABI 不匹配" in py_src, "ABI 不匹配时的诊断文案应写明「ABI 不匹配」")
    # 扩展自身版本 = 1.0.0（与产品版本无关）
    with open(CARGO_TOML, encoding="utf-8") as fh:
        cargo = fh.read()
    with open(PYPROJECT_TOML, encoding="utf-8") as fh:
        pyproject = fh.read()
    ok('version = "1.0.0"' in cargo, "Cargo.toml 版本应为 1.0.0")
    ok('version = "1.0.0"' in pyproject, "pyproject.toml 版本应为 1.0.0")
    # 产品版本已升到 1.7.0（首个正式发布版，2026-12-12）
    with open(os.path.join(ROOT, "utils", "version.py"), encoding="utf-8") as fh:
        version_py = fh.read()
    ok('"1.7.0"' in version_py, "产品版本应为 1.7.0")


# ────────────────────────── N6 Rust 算法的 Python 复刻 ──────────────────────────


def test_n6_reference_row_assembly_matches_rust_semantics():
    """N6：复刻 Rust 的行拼接（stride 取行、填充不污染像素、color type 映射）。"""
    width, height, channels = 6, 4, 3
    row_bytes = width * channels
    stride = row_bytes + 4
    samples, scanline = build_rows(width, height, channels, stride=stride)
    # 复刻 encode_png_impl 的取行逻辑
    rebuilt = bytearray()
    for y in range(height):
        rebuilt.append(0)
        rebuilt.extend(samples[y * stride:y * stride + row_bytes])
    eq(bytes(rebuilt), scanline, "Python 复刻的行拼接应与预置扫描流一致")
    ok(b"\xAA\xBB\xCC\xDD" not in bytes(rebuilt),
       "行尾填充字节不得进入扫描流")
    color_type = {1: 0, 3: 2, 4: 6}[channels]
    png = build_png(width, height, color_type, zlib.compress(bytes(rebuilt), 3))
    ok(pillow_decodes(png), "Pillow 应能解码带 stride 的 PNG")
    ok(qt_decodes(png), "PyQt6 应能解码带 stride 的 PNG")
    # 三种通道数 → 三种 color type，都必须可解码
    for ch, expected_color_type in ((1, 0), (3, 2), (4, 6)):
        _s, rows = build_rows(4, 3, ch)
        blob = build_png(4, 3, expected_color_type, zlib.compress(rows, 3))
        ok(pillow_decodes(blob), "channels=%d 的 PNG 应能被 Pillow 解码" % ch)
        ok(qt_decodes(blob), "channels=%d 的 PNG 应能被 PyQt6 解码" % ch)


# ────────────────────────── N7 回退链与 stdout 纪律 ──────────────────────────


def test_n7_fallback_identical_and_stderr_only():
    """N7：扩展缺失时回退纯 Python，输出逐字节相同，诊断只走 stderr。"""
    width, height, channels = 8, 4, 3
    samples, _scanline = build_rows(width, height, channels)

    class _Pix:
        pass

    pix = _Pix()
    pix.width = width
    pix.height = height
    pix.n = channels
    pix.stride = width * channels
    pix.samples = samples

    native_encode.reset_cache()
    import io as _io
    import sys as _sys

    old_stdout = _sys.stdout
    captured = _io.StringIO()
    _sys.stdout = captured
    try:
        blob = native_encode.encode_png_fast(
            samples, width, height, channels, width * channels, 3)
    finally:
        _sys.stdout = old_stdout
    eq(captured.getvalue(), "",
       "诊断绝不能写 stdout（worker 的 stdout 是 JSON 协议通道）")
    ok(blob, "回退路径应产出 PNG")
    eq(blob, _encode_png_fast(pix, 3),
       "回退输出必须与原实现逐字节相同")
    ok(pillow_decodes(blob), "回退输出应能被 Pillow 解码")
    ok(qt_decodes(blob), "回退输出应能被 PyQt6 解码")


def test_n8_no_printf_style_placeholders():
    """N8：Rust 源码里**不得出现 printf 风格占位符**（%u/%d/%s/%x…）。

    背景（2026-12-12 QA 用 cargo check 抓到）：``assert!`` / ``panic!`` 的
    格式化参数用的是 ``{}``，不是 printf 的 ``%u``。写成 ``%u`` 会让
    ``cargo check --all-targets`` 直接报 ``argument never used``：
        error: argument never used
           = note: printf formatting is not supported
    虽然不影响 ``cargo build``（只编 lib 目标），但会让 5 条 ``#[cfg(test)]``
    单测**全部无法编译**。

    这里用源码静态断言兜住：谁再写 printf 占位符，套件立刻变红。
    """
    import re
    lib_path = os.path.join(ROOT, "native", "lakeview_native", "src", "lib.rs")
    with open(lib_path, "r", encoding="utf-8") as fh:
        src = fh.read()
    hits = []
    for lineno, line in enumerate(src.splitlines(), 1):
        # 排除转义百分号 %% 与注释里的说明性文字不算；只抓真实的 printf 占位符
        for m in re.finditer(r"%(?:%|[0-9]*[udsx](?![a-zA-Z]))", line):
            if m.group(0) == "%%":
                continue
            hits.append((lineno, m.group(0), line.strip()[:70]))
    ok(not hits, "lib.rs 出现 printf 风格占位符（Rust 应用 {} 占位）: %s"
       % (hits if hits else "无"))
    # 同时确认 Rust 的 {} 占位风格确实在用
    ok("{}" in src, "lib.rs 未见 {} 占位风格（assert!/panic! 消息）")


# ────────────────────────── 入口 ──────────────────────────


def main():
    global APP
    APP = QApplication.instance() or QApplication([])
    print("=" * 72)
    print("offscreen 验证：Rust PNG 容器格式（RFC1950）+ ABI 版本解耦")
    print("=" * 72)

    run("N1 zlib 容器 PNG 双解码器可解", test_n1_zlib_container_decodes_in_both)
    run("N2 裸 deflate PNG 双解码器均不可解", test_n2_raw_deflate_is_rejected_by_both)
    run("N3 产品实现输出双解码器可解", test_n3_product_encoder_output_decodes_in_both)
    run("N4 源码静态断言（ZlibEncoder）", test_n4_source_uses_zlib_encoder)
    run("N5 ABI 版本单一来源", test_n5_abi_version_single_source)
    run("N6 Rust 行拼接语义复刻", test_n6_reference_row_assembly_matches_rust_semantics)
    run("N7 回退链与 stdout 纪律", test_n7_fallback_identical_and_stderr_only)
    run("N8 无 printf 风格占位符", test_n8_no_printf_style_placeholders)

    failed = [r for r in _RESULTS if not r[1]]
    print("\n==== 汇总: %d/%d 通过 ====" % (len(_RESULTS) - len(failed),
                                            len(_RESULTS)))
    if failed:
        for name, _good, msg in failed:
            print("  - %s : %s" % (name, msg))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
