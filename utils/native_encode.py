# -*- coding: utf-8 -*-
"""缩略图 PNG 编码的原生后端入口（带纯 Python 回退）。

调用链：``thumbnail_worker._render_thumb`` → 本模块 → ``lakeview_native``（Rust）。
Rust 扩展不可用（未安装、ABI 不匹配、运行期异常）时**静默回退**到
``utils.thumbnail_worker._encode_png_fast``，产品行为与 1.5.0 完全一致。

⚠️ 本模块可能被缩略图**子进程**导入，其 stdout 是行式 JSON 协议通道：
   **绝对不能 print 到 stdout**，诊断信息一律写 stderr。
"""

import sys
from typing import Any, Optional

# 扩展 ABI 版本（**不是**产品版本）。
#
# 为什么校验 ABI 而不是 `__version__`：
#   * 产品版本（当前 1.5.0）与本扩展无关，产品发版 bump 版本号时若忘了同步
#     扩展版本，用 `__version__` 校验会导致 native **静默永久回退**（只写
#     stderr、不报错、native 永远不被启用，极难发现）；
#   * ABI 版本只在本扩展的导出函数签名/语义发生不兼容变化时才递增，
#     唯一来源是 `native/lakeview_native/ABI_VERSION` 文件（Rust 侧用
#     `include_str!` 编译期内联并导出为 `abi_version`）。
#   * 本常量是该文件的**镜像**；`qa_native_png_format_tests.py` 会断言两者
#     严格相等，杜绝漂移。
EXPECTED_ABI_VERSION = "1"

# 模块级缓存：None 表示尚未探测；False 表示确定不可用（不再重复 import）
_NATIVE_MODULE = None
_NATIVE_RESOLVED = False


class _PixmapView:
    """给纯 Python 回退函数用的轻量 Pixmap 替身。

    ``_encode_png_fast`` 只访问 ``width / height / n / stride / samples``
    五个属性，不需要真的 fitz.Pixmap 对象。
    """

    __slots__ = ("width", "height", "n", "stride", "samples")

    def __init__(self, samples: Any, width: int, height: int,
                 channels: int, stride: int):
        self.width = int(width)
        self.height = int(height)
        self.n = int(channels)
        self.stride = int(stride)
        self.samples = samples


def _warn(message: str) -> None:
    """诊断只走 stderr（worker 的 stdout 是 JSON 协议，任何 print 都会打死它）。"""
    try:
        sys.stderr.write("[native_encode] %s\n" % message)
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - 诊断失败绝不影响编码
        pass


def _resolve_native():
    """惰性导入并校验 Rust 扩展；结果缓存在模块级。

    Returns:
        module | None: 可用的 ``lakeview_native`` 模块；不可用时返回 None。
    """
    global _NATIVE_MODULE, _NATIVE_RESOLVED
    if _NATIVE_RESOLVED:
        return _NATIVE_MODULE
    _NATIVE_RESOLVED = True
    _NATIVE_MODULE = None
    try:
        import lakeview_native  # type: ignore
    except Exception as exc:  # noqa: BLE001 - ImportError / DLL 缺失 / ABI 不符
        _warn("Rust 扩展不可用，回退纯 Python: %r" % (exc,))
        return None
    version = str(getattr(lakeview_native, "__version__", "") or "")
    abi = str(getattr(lakeview_native, "abi_version", "") or "")
    if abi != EXPECTED_ABI_VERSION:
        _warn("Rust 扩展 ABI 不匹配（期望 %s，实际 %s），回退纯 Python"
              % (EXPECTED_ABI_VERSION, abi or "<none>"))
        return None
    if not callable(getattr(lakeview_native, "encode_png", None)):
        _warn("Rust 扩展缺少 encode_png，回退纯 Python")
        return None
    _warn("已启用 Rust 原生编码（扩展版本 %s，ABI %s）"
          % (version or "<none>", abi))
    _NATIVE_MODULE = lakeview_native
    return _NATIVE_MODULE


def _fallback(samples: Any, width: int, height: int, channels: int,
              stride: int, level: int) -> bytes:
    """调用 1.5.0 的原实现（``_encode_png_fast`` 保持不动，测试也要用）。"""
    try:
        from utils.thumbnail_worker import _encode_png_fast
    except Exception as exc:  # noqa: BLE001
        _warn("无法导入纯 Python 回退实现: %r" % (exc,))
        return b""
    try:
        pix = _PixmapView(samples, width, height, channels, stride)
        return bytes(_encode_png_fast(pix, level))
    except Exception as exc:  # noqa: BLE001
        _warn("纯 Python 编码失败: %r" % (exc,))
        return b""


def encode_png_fast(samples: Any, width: int, height: int, channels: int,
                    stride: int, level: int = 3) -> bytes:
    """把 Pixmap 像素编码为 PNG 字节（原生优先，失败回退纯 Python）。

    Args:
        samples: 像素字节（``pix.samples``）。
        width / height: 像素尺寸。
        channels: 通道数，合法值 1 / 3 / 4。
        stride: 每行字节数（可大于 width*channels）。
        level: deflate 级别 0..9，默认 3。

    Returns:
        bytes: PNG 二进制；非法参数或两侧都失败时返回 b""。
    """
    native = _resolve_native()
    if native is not None:
        try:
            result = bytes(native.encode_png(
                bytes(samples), int(width), int(height), int(channels),
                int(stride), int(level)))
        except Exception as exc:  # noqa: BLE001 - 任何运行异常都回退
            _warn("Rust 编码异常，回退纯 Python: %r" % (exc,))
            return _fallback(samples, width, height, channels, stride, level)
        if result:
            return result
        _warn("Rust 编码返回空字节，回退纯 Python")
    return _fallback(samples, width, height, channels, stride, level)


def reset_cache() -> None:
    """仅供测试：重置模块级导入缓存，便于模拟「扩展缺失 / 恢复」。"""
    global _NATIVE_MODULE, _NATIVE_RESOLVED
    _NATIVE_MODULE = None
    _NATIVE_RESOLVED = False
