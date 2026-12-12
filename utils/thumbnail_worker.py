# -*- coding: utf-8 -*-
"""缩略图 / 预读渲染子进程（无头、无 Qt 依赖）。

由主查看器进程以 ``view.exe --thumbnail-worker``（开发环境为
``python viewer.py --thumbnail-worker``）拉起。本模块**只依赖 fitz 与原生
标准库**，刻意不导入任何 PyQt / gui 代码，从而：

  * 子进程内存/启动开销极小；
  * 渲染 PDF 页面时若 fitz 崩溃，仅终止本子进程，主 UI 不受影响
    （这正是 Phase 2「更稳定」的目标：预读/缩略图渲染与主进程隔离）；
  * 空闲（无任何渲染请求）超过阈值后进入 EcoQoS（任务栏绿色叶子），
    一旦收到新请求立即退出 EcoQoS，实现「空闲省电」。

通信协议（stdin/stdout 行式 JSON，纯文本，便于调试与跨进程稳定传输）：

  父 → 子::
    {"t":"open",  "id":<doc_id>, "path":"<abs path>"}
    {"t":"thumb", "id":<doc_id>, "page":<n>, "w":<px>, "h":<px>}
    {"t":"close", "id":<doc_id>}
    {"t":"quit"}

  子 → 父::
    {"t":"ready"}
    {"t":"opened","id":<doc_id>, "pages":<n>}
    {"t":"thumb", "id":<doc_id>, "page":<n>, "w":<px>, "h":<px>, "png":"<base64>"}
    {"t":"error", "id":<doc_id>, "page":<n>, "msg":"<str>"}
    {"t":"closed","id":<doc_id>}

二进制以 base64 内嵌于 JSON 字符串，避免共享内存/管道二进制分帧的复杂度。
缩略图体积小（数 KB ~ 数十 KB），base64 开销可忽略。
"""

import sys
import os
import io
import json
import time
import base64
import threading

# EcoQoS 仅在 Windows 生效，其它平台 set_eco_qos 安全降级为 no-op
try:
    from utils.eco_qos import set_eco_qos
except Exception:  # pragma: no cover - utils 不可用时降级
    def set_eco_qos(enabled: bool) -> bool:  # noqa: D401
        return False


# 单文档最多渲染的缩略图页数（超过则主进程侧不再请求，页码栏仅显示文字）
_THUMB_MAX_PAGES = 300
# 渲染目标像素（再按 DPR 轻微放大以保证高分屏清晰；本侧只按请求尺寸出图）
_DEFAULT_W = 140
_DEFAULT_H = 184


class _IdleEco:
    """纯标准库实现的空闲 EcoQoS 看护线程（不依赖 Qt）。

    每 3s 检查一次「距上次活动（收到命令）是否超过 idle_ms」；超过则进入
    EcoQoS，活动发生时立即退出。守护线程，进程退出即随之中止。
    """

    def __init__(self, idle_ms: int = 60000):
        self.idle_ms = max(5000, int(idle_ms))
        self._last = time.monotonic()
        self._eco = False
        self._stop = False
        self._lock = threading.Lock()
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()

    def activity(self) -> None:
        with self._lock:
            self._last = time.monotonic()
            if self._eco:
                if set_eco_qos(False):
                    self._eco = False

    def _run(self) -> None:
        while not self._stop:
            time.sleep(3)
            with self._lock:
                idle_for = (time.monotonic() - self._last) * 1000.0
                if not self._eco and idle_for >= self.idle_ms:
                    if set_eco_qos(True):
                        self._eco = True

    def dispose(self) -> None:
        self._stop = True
        if self._eco:
            set_eco_qos(False)
            self._eco = False


def _send(obj: dict) -> None:
    """向 stdout 写出一行 JSON 并刷新（行式协议，必须 flush）。

    必须用 ``ensure_ascii=True``：异常消息里可能带有 Windows 文件名
    surrogate（如解码失败的中文路径 ``\\udcxx``），若以 UTF-8 原样输出会抛
    ``UnicodeEncodeError: surrogates not allowed``，直接打死 worker 并使
    PDF 侧栏缩略图全部消失。转成纯 ASCII 转义后协议内容不变（json.loads
    会还原），且任何编码环境下都不会崩。
    """
    sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _encode_png_fast(pix, level: int = 3) -> bytes:
    """把 fitz.Pixmap 编码为 PNG 字节（纯标准库 zlib，无第三方依赖）。

    背景与权衡：PyMuPDF 自带的 ``pix.tobytes("png")`` 在 C 层对每一扫描行做
    Paeth/Average 滤波后再 zlib 压缩，体积最小但 CPU 开销也最大。本函数用纯
    Python + 标准库以「不过滤（filter 0）+ 低压缩级别」自行编码 PNG：**速度
    约为 fitz 原生的 1.5~2 倍**（批量渲染数百页时收益明显），代价是体积约为
    fitz 原生的 1.5 倍（缩略图仅数 KB，走本地管道 base64 传输，体量可忽略）。
    该权衡对「批量缩略图预读」这一场景是划算的——我们买速度、舍体积。

    输出**完全无损**（像素与 fitz 原生 ``tobytes("png")`` 逐字节一致），
    且均为合法、可解码的 PNG（含正确的 IHDR/IDAT/IEND 与 CRC）。

    Args:
        pix: fitz.Pixmap 实例。
        level: zlib 压缩级别（1=最快，9=最小）。默认 3：在「快速」系列级别中
            速度与体积的综合最优；级别越高体积越接近 fitz 但速度越快逼近 fitz。

    Returns:
        bytes: PNG 二进制；失败返回 b""（调用方回退到 fitz 自带编码）。
    """
    try:
        import struct
        import zlib
        width = int(pix.width)
        height = int(pix.height)
        channels = int(pix.n)
        if width <= 0 or height <= 0 or channels not in (1, 3, 4):
            return b""
        samples = pix.samples
        stride = int(pix.stride)
        row_bytes = width * channels
        if stride == row_bytes:
            rows = b"".join(b"\x00" + samples[y * stride:(y + 1) * stride]
                            for y in range(height))
        else:
            rows = b"".join(b"\x00" + samples[y * stride:y * stride + row_bytes]
                            for y in range(height))
        color_type = {1: 0, 3: 2, 4: 6}[channels]

        def _chunk(tag, data):
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

        header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n"
                + _chunk(b"IHDR", header)
                + _chunk(b"IDAT", zlib.compress(rows, level))
                + _chunk(b"IEND", b""))
    except Exception:
        return b""


def _render_thumb(doc, page_index: int, w: int, h: int, scale: float = 2.0):
    """用 fitz 渲染指定页缩略图为 PNG 字节。

    按目标框等比缩放（KeepAspectRatio），不超出目标尺寸；``scale`` 为相对请求
    尺寸的渲染倍率，默认 2.0 —— 侧栏实际显示宽度小于请求尺寸，按 2 倍渲染可在
    高 DPI 屏上保持清晰。

    Returns:
        tuple: ``(png_bytes, pixel_width, pixel_height)``。
        任何异常上抛，由调用方转成 error 消息。
    """
    if not (0 <= page_index < len(doc)):
        raise ValueError("page out of range: %d / %d" % (page_index, len(doc)))
    page = doc[page_index]
    rect = page.rect
    pw, ph = float(rect.width), float(rect.height)
    if pw <= 0 or ph <= 0:
        raise ValueError("invalid page size")
    # 懒加载 PyMuPDF（仅在真正渲染时），导入失败即刻抛出由上层捕获。
    # 必须用新名 `pymupdf`：`import fitz` 会向 **stdout** 打印一行弃用警告，
    # 而缩略图子进程的 stdout 是 JSON 协议通道 —— 警告混进协议会让父进程
    # 解析失败（表现为"缩略图全部收不到"）。
    import pymupdf as fitz
    try:
        factor = float(scale)
    except Exception:
        factor = 2.0
    if factor <= 0:
        factor = 1.0
    target_w = max(1, int(w * factor))
    target_h = max(1, int(h * factor))
    zoom = min(target_w / pw, target_h / ph)
    if zoom <= 0:
        zoom = 1.0
    mat = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    # 1.6.0：优先走 Rust 原生编码（utils.native_encode 内部会在扩展缺失时
    # 自动回退到上面的 _encode_png_fast）；诊断只写 stderr，绝不碰 stdout。
    try:
        from utils import native_encode
        png = native_encode.encode_png_fast(
            pix.samples, pix.width, pix.height, pix.n, pix.stride, 3)
    except Exception:  # noqa: BLE001 - 原生入口本身异常时退回 1.5.0 行为
        png = _encode_png_fast(pix)
    if not png:
        png = pix.tobytes("png")   # 回退：PyMuPDF 自带编码
    return png, int(pix.width), int(pix.height)


def run_thumbnail_worker(idle_ms: int = 60000) -> int:
    """缩略图预读子进程主循环。正常退出返回 0。

    通过 stdin 读取命令，处理 open/thumb/close/quit；stdin 关闭（父进程退出）
    即中止循环并退出，不留孤儿进程。
    """
    # 确保 stdout 行缓冲、UTF-8（Windows 下默认未必是 UTF-8）。
    # errors="replace" 防止任何不可编码字符（含 surrogate）打死 worker。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace",
                               line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass

    docs = {}  # doc_id -> fitz.Document
    eco = _IdleEco(idle_ms=idle_ms)
    _send({"t": "ready"})

    def _open(doc_id, path):
        if doc_id in docs:
            try:
                docs[doc_id].close()
            except Exception:
                pass
            del docs[doc_id]
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        import pymupdf as fitz  # 惰性导入（用新名，理由见 _render_thumb 注释）
        d = fitz.open(path)
        docs[doc_id] = d
        return len(d)

    try:
        for raw in sys.stdin:
            eco.activity()
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            t = msg.get("t")
            doc_id = msg.get("id")
            try:
                if t == "quit":
                    break
                elif t == "open":
                    pages = _open(doc_id, msg.get("path", ""))
                    _send({"t": "opened", "id": doc_id, "pages": pages})
                elif t == "thumb":
                    d = docs.get(doc_id)
                    if d is None:
                        _send({"t": "error", "id": doc_id,
                               "page": msg.get("page", -1),
                               "msg": "doc not opened"})
                        continue
                    page = int(msg.get("page", -1))
                    w = int(msg.get("w", _DEFAULT_W))
                    h = int(msg.get("h", _DEFAULT_H))
                    png, pw, ph = _render_thumb(d, page, w, h,
                                                msg.get("scale", 2.0))
                    b64 = base64.b64encode(png).decode("ascii")
                    _send({"t": "thumb", "id": doc_id, "page": page,
                           "w": w, "h": h, "pw": pw, "ph": ph, "png": b64})
                elif t == "thumbs":
                    # 批量渲染：一次下发多页，省去逐页 IPC 往返（提速关键）。
                    # 逐页回传，父进程可边收边显示，无需等待整批完成。
                    d = docs.get(doc_id)
                    if d is None:
                        _send({"t": "error", "id": doc_id,
                               "page": msg.get("page", -1),
                               "msg": "doc not opened"})
                        continue
                    pages = msg.get("pages") or []
                    w = int(msg.get("w", _DEFAULT_W))
                    h = int(msg.get("h", _DEFAULT_H))
                    scale = msg.get("scale", 2.0)
                    for raw_page in pages:
                        try:
                            page = int(raw_page)
                            png, pw, ph = _render_thumb(d, page, w, h, scale)
                        except Exception as e:
                            _send({"t": "error", "id": doc_id,
                                   "page": raw_page, "msg": str(e)})
                            continue
                        b64 = base64.b64encode(png).decode("ascii")
                        _send({"t": "thumb", "id": doc_id, "page": page,
                               "w": w, "h": h, "pw": pw, "ph": ph, "png": b64})
                elif t == "close":
                    if doc_id in docs:
                        try:
                            docs[doc_id].close()
                        except Exception:
                            pass
                        del docs[doc_id]
                    _send({"t": "closed", "id": doc_id})
                else:
                    # 未知命令：忽略
                    continue
            except Exception as e:
                _send({"t": "error", "id": doc_id,
                       "page": msg.get("page", -1) if isinstance(msg, dict) else -1,
                       "msg": str(e)})
    except (BrokenPipeError, IOError):
        # 父进程已关闭管道：自然退出
        pass
    finally:
        for d in docs.values():
            try:
                d.close()
            except Exception:
                pass
        docs.clear()
        eco.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(run_thumbnail_worker())
