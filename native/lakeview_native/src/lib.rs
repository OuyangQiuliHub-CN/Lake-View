//! Lake View 缩略图 PNG 编码内核（Rust 试点，1.6.0 资产）。
//!
//! 与 `utils/thumbnail_worker._encode_png_fast` 语义完全一致：
//! 每行前置 filter byte 0（不做 Paeth/Average 滤波），手写 IHDR/IDAT/IEND +
//! CRC32；**IDAT 载荷是 RFC 1950 的 zlib datastream**
//! （2 字节 zlib 头 + DEFLATE 数据 + 4 字节 adler32），
//! 这是 PNG 规范（RFC 2083 §11.2.3）对 IDAT 的**强制要求**——
//! 注意不是裸 DEFLATE(RFC 1951)：裸 deflate 流 Pillow / Qt 都解不出来。
//!
//! 设计约束：
//! * deflate 后端为 flate2 的 `zlib-rs` feature，**纯 Rust**，无外部 DLL；
//! * 所有参数都做 checked 运算与边界检查，非法输入返回空 `Vec<u8>`；
//! * 顶层函数用 `catch_unwind` 包住，任何 panic 都不会跨 FFI 传播到 Python。
//!
//! 版本策略（与产品版本解耦）：
//! * `__version__` = 扩展自身的语义化版本，直接取 Cargo 包版本（`CARGO_PKG_VERSION`），
//!   与 `Cargo.toml` / `pyproject.toml` 同源，不会漂移；
//! * `abi_version` = **扩展 ABI 版本**，由同目录的 `ABI_VERSION` 文件唯一决定
//!   （`include_str!` 编译期内联），Python 侧 `utils/native_encode` 校验的也是它；
//!   产品版本（1.5.0）升级与本扩展无关，只有 ABI 变更时才需要同步改这一处。
//!
//! 编译与验收清单（在**装有 MSVC Build Tools** 的 Windows 机器上按序执行）：
//!   1) `cargo test`
//!      —— 跑本文件的 5 条单元测试（zlib 容器 / color type / stride / 非法参数 / ABI）
//!   2) `maturin build --release -i <python.exe> --out <wheels 目录>`
//!   3) `pip install --force-reinstall <生成的 wheel>`
//!   4) `python tools/bench_thumbnail.py --native --out native/bench/baseline_native.json`
//!      —— 门槛：large 档相对 Python 基线提速 **>= 20%**（即 <= 12.91 ms），
//!         达不到就回退纯 Python 实现，不要硬留；
//!      —— 同时看报告里的 `pixels_identical`：native 与 Python 输出解码后必须逐字节相同。
//!   5) `python qa_native_png_format_tests.py`
//!      —— 纯 Python 的容器格式/ABI 回归（不依赖 Rust 工具链，任何机器都能跑）。

use flate2::write::ZlibEncoder;
use flate2::Compression;
use pyo3::prelude::*;
use std::io::Write;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::OnceLock;

/// 扩展 ABI 版本（唯一来源：同目录 `ABI_VERSION` 文件）。
///
/// 与产品版本解耦：产品发版 bump 版本号不会影响这里；只有当本扩展的
/// **导出函数签名 / 语义**发生不兼容变化时才递增。
pub const ABI_VERSION: &str = include_str!("../ABI_VERSION");

/// PNG 文件签名。
const PNG_SIGNATURE: [u8; 8] = [137, 80, 78, 71, 13, 10, 26, 10];
/// CRC-32/ISO-HDLC 生成多项式（反射形式），与 zlib.crc32 一致。
const CRC_POLY: u32 = 0xEDB8_8320;

/// 惰性构造 CRC 查表：一次 256 项，之后每字节一次查表 + 移位。
/// 逐 bit 算法在 6 MB 的 large 档上要多花十几毫秒，会吃掉全部提速收益。
fn crc_table() -> &'static [u32; 256] {
    static TABLE: OnceLock<[u32; 256]> = OnceLock::new();
    TABLE.get_or_init(|| {
        let mut table = [0u32; 256];
        for (index, entry) in table.iter_mut().enumerate() {
            let mut crc = index as u32;
            for _ in 0..8 {
                crc = if crc & 1 != 0 {
                    (crc >> 1) ^ CRC_POLY
                } else {
                    crc >> 1
                };
            }
            *entry = crc;
        }
        table
    })
}

/// 把一段字节喂进 CRC 状态（查表法）。
fn update_crc(crc: &mut u32, data: &[u8]) {
    let table = crc_table();
    for &byte in data {
        *crc = table[((*crc ^ byte as u32) & 0xFF) as usize] ^ (*crc >> 8);
    }
}

/// 计算一个 PNG chunk 的 CRC32（覆盖 4 字节 type + data，不额外分配缓冲区）。
fn chunk_crc(tag: &[u8; 4], data: &[u8]) -> u32 {
    let mut crc = 0xFFFF_FFFFu32;
    update_crc(&mut crc, tag);
    update_crc(&mut crc, data);
    !crc
}

/// 往输出缓冲写一个完整 PNG chunk：length + type + data + CRC。
fn push_chunk(out: &mut Vec<u8>, tag: &[u8; 4], data: &[u8]) {
    out.extend_from_slice(&(data.len() as u32).to_be_bytes());
    out.extend_from_slice(tag);
    out.extend_from_slice(data);
    out.extend_from_slice(&chunk_crc(tag, data).to_be_bytes());
}

/// 核心编码逻辑。任何错误/非法参数返回空 Vec，绝不 panic。
fn encode_png_impl(
    samples: &[u8],
    width: u32,
    height: u32,
    channels: u8,
    stride: usize,
    level: u8,
) -> Vec<u8> {
    if width == 0 || height == 0 || !matches!(channels, 1 | 3 | 4) || level > 9 {
        return Vec::new();
    }

    let w = width as usize;
    let h = height as usize;
    let ch = channels as usize;
    let row_bytes = match w.checked_mul(ch) {
        Some(value) => value,
        None => return Vec::new(),
    };
    // stride 可以大于 row_bytes（pymupdf 的行对齐），但不允许小于。
    if stride < row_bytes {
        return Vec::new();
    }
    // 所需样本数 = (height-1)*stride + row_bytes；用 checked 运算防溢出。
    let needed = match (h - 1).checked_mul(stride).and_then(|v| v.checked_add(row_bytes)) {
        Some(value) => value,
        None => return Vec::new(),
    };
    if samples.len() < needed {
        return Vec::new();
    }

    // 组装「每行 filter byte 0 + 行数据」的扫描流。
    let rows_len = match h.checked_mul(row_bytes + 1) {
        Some(value) => value,
        None => return Vec::new(),
    };
    let mut rows = Vec::with_capacity(rows_len);
    for y in 0..h {
        let start = y * stride;
        rows.push(0u8);
        rows.extend_from_slice(&samples[start..start + row_bytes]);
    }

    // IDAT 必须是 RFC 1950 的 zlib datastream（zlib 头 + deflate + adler32），
    // 见 PNG 规范 RFC 2083 §11.2.3。flate2 的 `ZlibEncoder` 负责这层封装；
    // 用 flate2 的裸 DEFLATE 编码器只会产出 RFC 1951 数据流，PNG 不接受。
    let mut compressed = Vec::with_capacity(rows_len / 2 + 128);
    {
        let mut encoder =
            ZlibEncoder::new(&mut compressed, Compression::new(level as u32));
        if encoder.write_all(&rows).is_err() || encoder.finish().is_err() {
            return Vec::new();
        }
    }

    let color_type: u8 = match channels {
        1 => 0, // grayscale
        3 => 2, // RGB
        4 => 6, // RGBA
        _ => return Vec::new(),
    };

    let mut out = Vec::with_capacity(compressed.len() + 8 + 25 + 12);
    out.extend_from_slice(&PNG_SIGNATURE);

    let mut header = Vec::with_capacity(13);
    header.extend_from_slice(&width.to_be_bytes());
    header.extend_from_slice(&height.to_be_bytes());
    // bit depth = 8, color type, compression = 0, filter = 0, interlace = 0
    header.extend_from_slice(&[8u8, color_type, 0u8, 0u8, 0u8]);
    push_chunk(&mut out, b"IHDR", &header);
    push_chunk(&mut out, b"IDAT", &compressed);
    push_chunk(&mut out, b"IEND", b"");
    out
}

/// 导出的 Python 顶层函数：`encode_png(samples, width, height, channels, stride, level=3)`。
///
/// 返回 PNG 字节；参数非法或内部失败返回 `b""`（Python 侧据此回退纯 Python 实现）。
#[pyfunction]
#[pyo3(signature = (samples, width, height, channels, stride, level = 3))]
fn encode_png(
    samples: &[u8],
    width: u32,
    height: u32,
    channels: u8,
    stride: usize,
    level: u8,
) -> Vec<u8> {
    match catch_unwind(AssertUnwindSafe(|| {
        encode_png_impl(samples, width, height, channels, stride, level)
    })) {
        Ok(bytes) => bytes,
        Err(_) => Vec::new(),
    }
}

#[pymodule]
fn lakeview_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(encode_png, m)?)?;
    // 扩展自身版本：直接取 Cargo 包版本，与 Cargo.toml / pyproject.toml 同源。
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    // ABI 版本：唯一来源是同目录 ABI_VERSION 文件（编译期内联）。
    m.add("abi_version", ABI_VERSION.trim())?;
    Ok(())
}

// ────────────────────────── 单元测试 ──────────────────────────
//
// 用 `cargo test` 运行（本机缺 MSVC 链接器，暂时无法在本机执行；代码按
// flate2 1.1 / pyo3 0.25 的公开 API 书写）。
//
// 覆盖：
//   1. IDAT 载荷是合法 RFC1950 zlib 流（用 ZlibDecoder 解回原始扫描流）
//   2. channels 1/3/4 → color type 0/2/6
//   3. stride > row_bytes 时按 stride 取行，行尾填充不污染像素
//   4. 非法参数返回空 Vec 且不 panic
//   5. ABI 版本被钉死为 "1"

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::read::ZlibDecoder;
    use std::io::Read;

    /// 取出 PNG 里的全部 IDAT 负载（拼接多个 IDAT chunk）。
    fn idat_payload(png: &[u8]) -> Vec<u8> {
        assert!(png.len() > 8, "PNG 至少要有签名");
        assert_eq!(&png[..8], &PNG_SIGNATURE, "PNG 签名不正确");
        let mut payload = Vec::new();
        let mut pos = 8usize;
        while pos + 8 <= png.len() {
            let len = u32::from_be_bytes([png[pos], png[pos + 1], png[pos + 2], png[pos + 3]])
                as usize;
            let tag = &png[pos + 4..pos + 8];
            let data_start = pos + 8;
            let data_end = data_start + len;
            assert!(data_end + 4 <= png.len(), "chunk 越界");
            if tag == b"IDAT" {
                payload.extend_from_slice(&png[data_start..data_end]);
            }
            pos = data_end + 4; // 跳过 CRC32
        }
        payload
    }

    /// 读出 IHDR 里的 (width, height, color_type)。
    fn ihdr(png: &[u8]) -> (u32, u32, u8) {
        assert_eq!(&png[..8], &PNG_SIGNATURE, "PNG 签名不正确");
        // 签名(8) + length(4) + "IHDR"(4) 之后是 13 字节头部
        let data = &png[16..29];
        let width = u32::from_be_bytes([data[0], data[1], data[2], data[3]]);
        let height = u32::from_be_bytes([data[4], data[5], data[6], data[7]]);
        assert_eq!(data[8], 8, "bit depth 应为 8");
        (width, height, data[9])
    }

    /// 用 zlib 解码器解出扫描流。
    fn inflate(payload: &[u8]) -> Vec<u8> {
        let mut decoder = ZlibDecoder::new(payload);
        let mut out = Vec::new();
        decoder
            .read_to_end(&mut out)
            .expect("IDAT 应是合法 zlib 流");
        out
    }

    #[test]
    fn idat_is_zlib_datastream() {
        // ① IDAT 必须是 RFC1950（zlib 头 + deflate + adler32），不是裸 deflate。
        let samples: Vec<u8> = (0..(4 * 3 * 3usize)).map(|i| (i * 13 % 251) as u8).collect();
        let png = encode_png_impl(&samples, 4, 3, 3, 12, 3);
        assert!(!png.is_empty(), "合法参数应产出 PNG");

        let payload = idat_payload(&png);
        assert!(payload.len() > 6, "IDAT 至少要有 zlib 头 + adler32");

        let cmf = payload[0];
        let flg = payload[1];
        assert_eq!(cmf & 0x0F, 8, "zlib CM 必须是 8（deflate）");
        assert_eq!(
            (u16::from(cmf) << 8 | u16::from(flg)) % 31,
            0,
            "zlib 头 FCHECK 校验位不对"
        );

        let decoded = inflate(&payload);
        let mut expected = Vec::new();
        for y in 0..3usize {
            expected.push(0u8);
            expected.extend_from_slice(&samples[y * 12..y * 12 + 12]);
        }
        assert_eq!(decoded, expected, "zlib 解出的扫描流应与原始一致");
    }

    #[test]
    fn color_types_follow_channels() {
        // ② channels 1/3/4 → color type 0/2/6。
        for (channels, expected_color_type) in [(1u8, 0u8), (3u8, 2u8), (4u8, 6u8)] {
            let row_bytes = 5usize * channels as usize;
            let samples = vec![7u8; row_bytes * 2];
            let png = encode_png_impl(&samples, 5, 2, channels, row_bytes, 3);
            assert!(!png.is_empty(), "channels={} 应可编码", channels);
            let (width, height, color_type) = ihdr(&png);
            assert_eq!((width, height), (5, 2));
            assert_eq!(color_type, expected_color_type, "channels={} 的 color type", channels);
        }
    }

    #[test]
    fn stride_padding_does_not_leak_into_pixels() {
        // ③ stride > row_bytes：按 stride 取行，行尾填充字节不得进入像素。
        let width = 3u32;
        let height = 2u32;
        let channels = 3u8;
        let row_bytes = (width as usize) * (channels as usize); // 9
        let stride = row_bytes + 4; // 含行尾对齐填充
        let mut samples = Vec::new();
        for y in 0..height as usize {
            for x in 0..row_bytes {
                samples.push((y * 10 + x) as u8);
            }
            samples.extend_from_slice(&[0xAA, 0xBB, 0xCC, 0xDD]); // 填充字节
        }
        let png = encode_png_impl(&samples, width, height, channels, stride, 3);
        let payload = idat_payload(&png);
        let decoded = inflate(&payload);

        let mut expected = Vec::new();
        for y in 0..height as usize {
            expected.push(0u8);
            expected.extend_from_slice(&samples[y * stride..y * stride + row_bytes]);
        }
        assert_eq!(decoded, expected, "行尾填充不得污染像素");
        assert!(
            !decoded
                .windows(4)
                .any(|w| w == [0xAAu8, 0xBB, 0xCC, 0xDD].as_slice()),
            "填充字节不应出现在扫描流里"
        );
    }

    #[test]
    fn invalid_parameters_return_empty_vec() {
        // ④ 非法参数一律返回空 Vec，绝不 panic。
        let samples = vec![0u8; 16];
        assert!(encode_png_impl(&samples, 0, 2, 3, 6, 3).is_empty(), "width=0");
        assert!(encode_png_impl(&samples, 2, 0, 3, 6, 3).is_empty(), "height=0");
        assert!(encode_png_impl(&samples, 2, 2, 2, 6, 3).is_empty(), "channels=2 非法");
        assert!(encode_png_impl(&samples, 2, 2, 3, 6, 10).is_empty(), "level>9");
        assert!(encode_png_impl(&samples, 2, 2, 3, 4, 3).is_empty(), "stride < row_bytes");
        assert!(
            encode_png_impl(&samples, 8, 8, 3, 24, 3).is_empty(),
            "样本数不足"
        );
    }

    #[test]
    fn abi_version_is_pinned() {
        // ⑤ ABI 版本与产品版本解耦，但自身必须被钉死。
        assert_eq!(ABI_VERSION.trim(), "1", "ABI_VERSION 文件内容应为 1");
    }
}
