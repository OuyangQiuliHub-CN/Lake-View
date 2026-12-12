# -*- coding: utf-8 -*-
"""左侧页码栏缩略图 / 预读服务客户端（主进程侧）。

设计目标（对应 Phase 2 方向：更先进 · 更稳定 · 更省电）：

  * **更先进**：让主窗口左侧页码栏真正显示每页缩略图（此前该栏只有文字
    「第 N 页」，缩略图从未真正生成）。
  * **更稳定**：缩略图渲染（fitz 解析 PDF、光栅化）放在独立子进程
    ``view.exe --thumbnail-worker`` 中完成；该子进程崩溃/被杀只会影响缩略图，
    主 UI 与正文渲染不受影响。子进程异常时本服务**自动回退**到进程内渲染，
    保证缩略图仍会出现。
  * **更省电**：子进程空闲（无任何渲染请求）超过阈值后自动进入 EcoQoS
    （Windows 任务栏绿色叶子），收到新请求立即退出。

本版改进（速度 + 清晰度）：

  * **worker 池**：并行拉起 N 个缩略图子进程（默认 2 个）。同一文档的页按
    ``page % N`` 分配到不同 worker，渲染吞吐近似线性提升（原来单进程串行）。
  * **批量协议**：一次下发一批页（``thumbs`` 命令），省去"一页一次请求 +
    一页一次回包"的 IPC 往返开销（原来数百页 = 数百次往返）。
  * **优先级**：调用方按"距当前页的距离"排序后分批下发，当前页附近的缩略图
    最先出现，不再是"从第 1 页慢慢爬"。
  * **清晰度**：worker 按 2 倍倍率渲染并回传实际像素尺寸（pw/ph），主进程据此
    设置 ``QPixmap.setDevicePixelRatio``，高 DPI 屏上按 1:1 显示、不被拉伸模糊。

通信：父进程经子进程 stdin 发送行式 JSON 命令，后台线程读 stdout 响应；
缩略图 PNG 以 base64 内嵌。线程安全：所有跨线程信号经 Qt 自动排队到 GUI 线程。
"""

import os
import sys
import json
import base64
import threading
import subprocess

from gui._qt_compat import QObject, pyqtSignal, QThread, QTimer


# 子进程空闲多久进入 EcoQoS（毫秒）；与主进程 IdleEcoController 保持一致
_IDLE_MS = 60000
# 单文档最多请求的缩略图页数（避免超长文档把预读进程占满）
_THUMB_MAX_PAGES = 300
# 渲染倍率（相对请求尺寸）：侧栏实际显示宽度小于请求宽度，2 倍渲染可在
# 高 DPI 屏上保持清晰
_DEFAULT_SCALE = 2.0
# 单次下发的页数（批量请求的批大小）
_BATCH_PAGES = 16


def _log(message):
    """写日志（不直接用 print：windowed 模式下 stdout 可能为 None）。"""
    try:
        from utils.boot_log import write_log
        write_log("[thumbnail] %s" % message)
    except Exception:
        pass


def _is_windows():
    return sys.platform == "win32"


class _FallbackThumbThread(QThread):
    """进程内回退渲染线程：子进程不可用时代替它生成缩略图 PNG 字节。

    在独立线程里用 fitz 打开**另一份**只读 Document（与主渲染器各自的 doc
    互不干扰），渲染页面为 PNG 字节后回传；Qt 对象只在 GUI 线程构造。
    """

    thumb_ready = pyqtSignal(int, int, bytes, int, int)  # (doc_id, page, png, pw, ph)

    def __init__(self, path, page, w, h, doc_id, scale=_DEFAULT_SCALE):
        super().__init__()
        self._path = path
        self._page = page
        self._w = w
        self._h = h
        self._doc_id = doc_id
        self._scale = scale

    def run(self):
        try:
            # 用新名 pymupdf：`import fitz` 会向 stdout 打印弃用警告，
            # 而 windowed 模式下 stdout 可能为 None、worker 模式下是协议通道。
            import pymupdf as fitz
            if not os.path.exists(self._path):
                return
            d = fitz.open(self._path)
            try:
                if not (0 <= self._page < len(d)):
                    return
                page = d[self._page]
                rect = page.rect
                pw, ph = float(rect.width), float(rect.height)
                if pw <= 0 or ph <= 0:
                    return
                target_w = max(1, int(self._w * self._scale))
                target_h = max(1, int(self._h * self._scale))
                zoom = min(target_w / pw, target_h / ph) or 1.0
                mat = fitz.Matrix(zoom, zoom)
                pix = page.get_pixmap(matrix=mat, alpha=False)
                raw = pix.tobytes("png")
                self.thumb_ready.emit(self._doc_id, self._page, raw,
                                      int(pix.width), int(pix.height))
            finally:
                d.close()
        except Exception as e:
            _log("进程内缩略图回退渲染失败: %s" % e)


class ThumbnailService(QObject):
    """缩略图 / 预读服务客户端（worker 池 + 崩溃回退）。"""

    # (doc_id, page, png_bytes, pixel_width, pixel_height) —— 在 GUI 线程投递
    thumbnail_ready = pyqtSignal(int, int, bytes, int, int)

    def __init__(self, parent=None, thumb_w=140, thumb_h=184,
                 worker_count=2, scale=_DEFAULT_SCALE):
        super().__init__(parent)
        self._w = thumb_w
        self._h = thumb_h
        self._scale = scale
        self._worker_count = max(1, int(worker_count))
        self._workers = []       # [{proc, reader}]
        self._lock = threading.Lock()
        self._docs = {}          # doc_id -> path
        self._cache = {}         # (doc_id, page) -> (png, pw, ph)
        self._requested = set()  # (doc_id, page)
        self._started = False
        self._failed = False
        self._fallback_threads = []

    # ── 公共 API ───────────────────────────────────────────────
    def open_doc(self, doc_id, path, page_count):
        """登记一个文档并通知**所有** worker 打开其 fitz 文档。

        所有 worker 都打开同一文档，是为了让同一批页可以分摊到不同 worker
        并行渲染（页按 ``page % worker_count`` 分配）。
        """
        self._docs[doc_id] = path
        # 新文档：清掉旧缓存 / 在途请求（同 id 复用则视为新打开）
        for key in [k for k in self._cache if k[0] == doc_id]:
            self._cache.pop(key, None)
        self._requested = {(d, p) for (d, p) in self._requested if d != doc_id}
        self._ensure_started()
        if self._alive():
            for index in range(len(self._workers)):
                self._send(index, {"t": "open", "id": doc_id, "path": path})

    def request(self, doc_id, page):
        """请求某一页缩略图；已缓存则立即回投，子进程不可用则进程内回退。"""
        cached = self._cache.get((doc_id, page))
        if cached is not None:
            png, pw, ph = cached
            # 缓存命中：直接投递（Qt 会排队到 GUI 线程）
            self.thumbnail_ready.emit(doc_id, page, png, pw, ph)
            return
        self.request_pages(doc_id, [page])

    def request_pages(self, doc_id, pages):
        """批量请求若干页（提速关键：一次 IPC 往返下发整批）。

        已缓存 / 在途的页自动跳过；子进程不可用时逐页走进程内回退。
        """
        if not pages:
            return
        self._ensure_started()
        if self._failed or not self._alive():
            for page in pages:
                self._fallback(doc_id, page)
            return

        # 按 worker 分组：page % N -> worker，实现渲染并行
        groups = {}
        for page in pages:
            key = (doc_id, page)
            if key in self._cache or key in self._requested:
                continue
            self._requested.add(key)
            groups.setdefault(page % len(self._workers), []).append(page)

        for index, page_list in groups.items():
            ok = self._send(index, {"t": "thumbs", "id": doc_id,
                                    "pages": page_list, "w": self._w,
                                    "h": self._h, "scale": self._scale})
            if not ok:
                # 下发失败：放行并转进程内回退，保证缩略图仍会出现
                for page in page_list:
                    self._requested.discard((doc_id, page))
                    self._fallback(doc_id, page)

    def fallback_if_missing(self, doc_id, pages, delay_ms=1500):
        """超时兜底：子进程「活着但没回包」时，自动转进程内渲染。

        子进程可能因路径 / 编码 / 权限问题静默失败（管道仍连着，_failed
        不会被置位），此时既无回包也无 fallback，侧栏会永远停在占位框。
        请求后延迟检查缓存，缺失的页直接走进程内渲染，保证缩略图一定出现。
        """
        def _check():
            if doc_id not in self._docs:
                return          # 文档已关闭，丢弃过期兜底
            for page in pages:
                if (doc_id, page) not in self._cache:
                    self._fallback(doc_id, page)
        # 绑定服务对象生命周期：服务（及其文档缓存）已销毁时不再回调，
        # 避免在已删除的 QObject 上访问 _docs / _cache（RuntimeError）。
        try:
            from utils.qt_safe import defer as _qt_defer
            _qt_defer(int(delay_ms), self, _check)
        except Exception:
            QTimer.singleShot(delay_ms, _check)

    def close_doc(self, doc_id):
        """关闭文档：回收缓存并通知所有 worker 关闭其 fitz 文档。"""
        self._docs.pop(doc_id, None)
        for key in [k for k in self._cache if k[0] == doc_id]:
            self._cache.pop(key, None)
        self._requested = {(d, p) for (d, p) in self._requested if d != doc_id}
        if self._alive():
            for index in range(len(self._workers)):
                self._send(index, {"t": "close", "id": doc_id})

    def shutdown(self):
        """应用退出时调用：通知所有 worker 退出并回收资源。"""
        for index in range(len(self._workers)):
            self._send(index, {"t": "quit"})
        for worker in self._workers:
            proc = worker["proc"]
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._workers = []

    # ── 内部实现 ───────────────────────────────────────────────
    def _ensure_started(self):
        if self._started or self._failed:
            return
        self._started = True
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            # 冻结态（view.exe）直接以 --thumbnail-worker 拉起自身；
            # 开发态需显式给出 viewer.py 脚本路径，否则 python 会把
            # "--thumbnail-worker" 当成要执行的脚本名而启动失败。
            if getattr(sys, "frozen", False):
                base_cmd = [sys.executable, "--thumbnail-worker"]
            else:
                root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                base_cmd = [sys.executable,
                            os.path.join(root, "viewer.py"),
                            "--thumbnail-worker"]
            for index in range(self._worker_count):
                proc = subprocess.Popen(
                    base_cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    creationflags=flags,
                    close_fds=True,
                )
                # 注意：先把 worker 字典加入列表再启动读线程，避免读线程
                # 启动时 self._workers[index] 尚不存在而提前 return（竞态）。
                worker = {"proc": proc, "reader": None}
                self._workers.append(worker)
                reader = threading.Thread(
                    target=self._reader_loop, args=(proc,),
                    name="ThumbWorkerReader%d" % index, daemon=True)
                worker["reader"] = reader
                reader.start()
        except Exception as e:
            _log("启动缩略图预读子进程失败，回退进程内渲染: %s" % e)
            self._failed = True
            # 已经拉起过的 worker 要先回收，否则会变成孤儿进程
            # （只清空列表会让已启动的子进程继续挂在后台）。
            for worker in list(self._workers):
                proc = worker.get("proc")
                try:
                    if proc is not None and proc.poll() is None:
                        proc.kill()
                except Exception:
                    pass
            self._workers = []

    def _alive(self):
        return bool(self._workers) and any(
            worker["proc"].poll() is None for worker in self._workers)

    def _send(self, index, msg):
        """向指定 worker 下发命令；失败返回 False（不抛异常）。"""
        with self._lock:
            if index < 0 or index >= len(self._workers):
                return False
            proc = self._workers[index]["proc"]
            if proc.poll() is not None:
                return False
            try:
                proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                return True
            except Exception:
                self._failed = True
                return False

    def _reader_loop(self, proc):
        """后台线程：读取指定 worker 子进程的 stdout 协议行并分派。

        ``proc`` 直接传入（不依赖 self._workers 索引），避免与启动顺序产生
        竞态：读线程启动时 self._workers 可能尚未包含自身条目。
        """
        try:
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    m = json.loads(line)
                except Exception:
                    # 非协议内容（如第三方库误写入 stdout 的警告行）——跳过并留痕
                    _log("忽略非协议输出: %s" % line[:120])
                    continue
                self._dispatch(m)
        except (BrokenPipeError, IOError, ValueError, Exception):
            # 管道关闭（worker 退出/崩溃）或其它异常：标记失败并转回退
            _log("缩略图读线程异常终止: %r" % (sys.exc_info()[1],))
        # stdout 关闭：worker 已退出或崩溃
        self._failed = True
        # 在途请求改用进程内回退，确保缩略图仍会出现
        pending = list(self._requested)
        self._requested = set()
        for (doc_id, page) in pending:
            self._fallback(doc_id, page)

    def _dispatch(self, m):
        t = m.get("t")
        if t == "thumb":
            doc_id = m.get("id")
            page = m.get("page")
            b64 = m.get("png", "")
            try:
                raw = base64.b64decode(b64)
            except Exception:
                raw = b""
            if raw:
                try:
                    pw = int(m.get("pw") or 0)
                    ph = int(m.get("ph") or 0)
                except Exception:
                    pw = ph = 0
                key = (doc_id, page)
                self._cache[key] = (raw, pw, ph)
                self._requested.discard(key)
                self.thumbnail_ready.emit(doc_id, page, raw, pw, ph)
            else:
                # 回包没有像素数据（编码失败 / 被截断）：放行并转进程内回退，
                # 否则该页永远停在占位框（既不重试也不回退）。
                self._requested.discard((doc_id, page))
                self._fallback(doc_id, page)
        elif t == "error":
            # 出错页：放行并转进程内回退，保证缩略图仍会出现
            doc_id = m.get("id")
            page = m.get("page")
            self._requested.discard((doc_id, page))
            self._fallback(doc_id, page)

    def _fallback(self, doc_id, page):
        path = self._docs.get(doc_id)
        if not path:
            return
        th = _FallbackThumbThread(path, page, self._w, self._h, doc_id,
                                  self._scale)
        th.thumb_ready.connect(self._on_fallback_ready)
        th.finished.connect(th.deleteLater)
        self._fallback_threads.append(th)
        th.start()

    def _on_fallback_ready(self, doc_id, page, png_bytes, pw=0, ph=0):
        key = (doc_id, page)
        self._cache[key] = (png_bytes, pw, ph)
        self.thumbnail_ready.emit(doc_id, page, png_bytes, pw, ph)
        # 轻量清理已结束的回退线程引用
        self._fallback_threads = [t for t in self._fallback_threads if t.isRunning()]
