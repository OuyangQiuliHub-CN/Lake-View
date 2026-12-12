# -*- coding: utf-8 -*-
"""QA — 1.6.0 Rust 缩略图编码：**回退契约**与 **stdout 协议红线**（纯 Python，不依赖 Rust 工具链）。

背景
----
1.6.0 引入 Rust 试点 ``lakeview_native``（``native/lakeview_native``），本机**没有**
MSVC 链接器，扩展没编译出来，运行时永远走 ``utils.native_encode`` 的纯 Python 回退
（``utils.thumbnail_worker._encode_png_fast``）。这条回退路径必须与 1.5.0 的行为
**完全一致**，否则缩略图会静默变化。

另一条红线：缩略图 worker 子进程的 **stdout 是行式 JSON 协议通道**
（``{"t":"ready"} / {"t":"thumb",...}``），任何 ``print`` 混进去都会让父进程解析失败
（表现为「缩略图全部收不到」）。因此 ``utils/native_encode`` 的诊断输出**只能写 stderr**。

覆盖
----
  N0  环境信息：``lakeview_native`` 是否存在（本机应不存在 → 天然走回退）
  N1  强制回退（monkeypatch ``_resolve_native`` → None）后，
      ``native_encode.encode_png_fast`` 与 ``_encode_png_fast`` **字节完全相同**
  N2  两者解码后**像素完全相同**
  N3  与 fitz 原生 ``pix.tobytes("png")`` 像素一致（无损）
  N4  多组参数交叉验证（RGB / 灰度 / 3 种压缩级别）
  N5  stride > width*channels（行尾带填充）时字节一致，且填充未污染像素
  N6  非法参数 → 返回空字节且不抛异常
  N7  回退路径 **stdout 为空**
  N8  诊断信息只出现在 **stderr**
  N9  不做任何 monkeypatch 的真实环境路径同样与纯 Python 一致
  A0  **ABI 契约**：假扩展 ``abi_version="2"`` → 必须走回退（假扩展的 encode_png
      一次都不许被调用）、stderr 含「ABI 不匹配」、stdout 为空
  A1  **ABI 契约**：假扩展 ``abi_version="1"`` → 必须走 **native 分支**
      （encode_png 被调用 1 次、实参正确、返回值就是它的输出、stderr 含
      「已启用 Rust 原生编码」）——证明 ABI 校验通过后不会回退吞掉
  A2  **ABI 契约**：老扩展（压根没有 ``abi_version`` 属性）→ 走回退
  A3  **native 分支自身失败**（抛异常 / 返回空字节）→ 仍回退到纯 Python
  S1  spec ``_collect_native_binaries()``：缺 .pyd → 不抛 / 返回 [] / 只 print 警告
  S2  spec ``_collect_native_binaries()``：有 .pyd → 正确收集
  S3  spec ``binaries=_collect_heif_binaries() + _collect_native_binaries()``
  S4  spec ``_media_hiddenimports()``：缺 native 时跳过它、不影响构建
  W1  **真跑** worker 子进程（``python viewer.py --thumbnail-worker``，与产品一致），
      喂 open/thumb/close/quit 四帧 → stdout **每行都是合法 JSON**、无杂行
  W2  协议帧齐全（ready / opened / thumb / closed）
  W3  thumb 帧的 PNG 可解码
  W4  worker 退出码 0
  W5  回退诊断只出现在 worker 的 stderr

安全约定：不写注册表、不装卸任何东西、不跑 build.py / ISCC、**不碰 ~/.lake_view**
（本套件根本不读配置）、不删除任何文件（临时目录留在系统 temp）。

运行：
    C:/Users/OuyangQiuli/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_native_encode_fallback_tests.py
"""

from __future__ import annotations

import ast
import base64
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

_RESULTS = []
TEMP_DIRS = []


def check(label, ok, detail=""):
    """记录并打印一条断言结果。"""
    ok = bool(ok)
    _RESULTS.append((label, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", label,
                       ("  | " + str(detail)) if detail != "" else ""))
    return ok


def tmpdir(prefix):
    """建临时目录（不删除：生产机禁止 rm）。"""
    path = tempfile.mkdtemp(prefix="qa_native_%s_" % prefix)
    TEMP_DIRS.append(path)
    return path


def sha(data: bytes) -> str:
    """字节指纹（便于断言里直接看出两者是否同一份数据）。"""
    return hashlib.sha256(data).hexdigest()[:16]


def make_fixture_pdf(path):
    """造一个 2 页的小 PDF（不依赖仓库里的样本文件）。"""
    import pymupdf as fitz
    doc = fitz.open()
    for index in range(2):
        page = doc.new_page(width=300, height=400)
        page.insert_text((40, 80), "Lake View QA page %d" % index,
                         fontsize=22)
    doc.save(path)
    doc.close()
    return path


def pixmap_samples():
    """返回若干真实 fitz Pixmap（RGB / 灰度 / 不同尺寸）。"""
    import pymupdf as fitz
    d = tmpdir("fixture")
    pdf = make_fixture_pdf(os.path.join(d, "fixture.pdf"))
    doc = fitz.open(pdf)
    page = doc[0]
    out = []
    for tag, (w, h), colorspace, alpha in (
            ("rgb %dx%d", (140, 184), fitz.csRGB, False),
            ("rgb %dx%d", (60, 40), fitz.csRGB, False),
            ("gray %dx%d", (90, 120), fitz.csGRAY, False)):
        zoom = min(w / page.rect.width, h / page.rect.height)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom),
                              colorspace=colorspace, alpha=alpha)
        out.append((tag % (pix.width, pix.height), pix))
    doc.close()
    return out


class PaddedPix:
    """行尾带填充的假 pixmap（stride > width*channels）。"""

    def __init__(self, width=10, height=5, channels=3, pad=10):
        self.width = width
        self.height = height
        self.n = channels
        self.row_bytes = width * channels
        self.stride = self.row_bytes + pad
        rows = []
        for y in range(height):
            row = bytes(((x * 7 + y * 31) % 256) for x in range(self.row_bytes))
            rows.append(row + b"\xEE" * pad)
        self.samples = b"".join(rows)


# ══════════════════════ N. 回退契约 ══════════════════════

def test_n_fallback_contract():
    """N1-N9：回退输出与纯 Python 实现完全一致，且不污染 stdout。"""
    print("\n── N. 回退契约：字节 / 像素完全一致 ──")
    import utils.native_encode as ne
    from utils import thumbnail_worker as tw
    from PIL import Image

    native_present = importlib.util.find_spec("lakeview_native") is not None
    check("N0 环境信息：lakeview_native 是否存在",
          True, "存在=%r（本套件用 monkeypatch 强制走回退，"
                "有无 native 都能跑）" % native_present)

    samples = pixmap_samples()
    checked = 0
    for tag, pix in samples:
        for level in (0, 3, 9):
            pure = tw._encode_png_fast(pix, level)
            # 强制回退：屏蔽 native 分支（保证本套件在装了扩展的机器上也能跑）
            saved = ne._resolve_native
            ne._resolve_native = lambda: None
            try:
                got = ne.encode_png_fast(pix.samples, pix.width, pix.height,
                                         pix.n, pix.stride, level)
            finally:
                ne._resolve_native = saved
            check("N1 [%s level=%d] 回退与纯 Python 字节完全相同"
                  % (tag, level), got == pure,
                  "sha=%s/%s len=%d/%d" % (sha(got), sha(pure),
                                          len(got), len(pure)))
            if got != pure or not got:
                continue
            checked += 1
            img_a = Image.open(io.BytesIO(got))
            img_b = Image.open(io.BytesIO(pure))
            check("N2 [%s level=%d] 解码后像素完全相同"
                  % (tag, level),
                  img_a.size == img_b.size and img_a.mode == img_b.mode
                  and img_a.tobytes() == img_b.tobytes(),
                  "size=%r/%r mode=%r/%r" % (img_a.size, img_b.size,
                                            img_a.mode, img_b.mode))
            fitz_png = pix.tobytes("png")
            img_f = Image.open(io.BytesIO(fitz_png))
            check("N3 [%s level=%d] 与 fitz 原生 PNG 像素一致（无损）"
                  % (tag, level),
                  img_f.size == img_a.size
                  and img_f.convert("RGB").tobytes()
                  == img_a.convert("RGB").tobytes(),
                  "fitz=%r ours=%r" % (img_f.size, img_a.size))
    check("N4 至少完成 6 组交叉验证", checked >= 6, "完成 %d 组" % checked)

    # N5：stride 补齐 + 行尾填充不污染像素
    padded = PaddedPix()
    pure = tw._encode_png_fast(padded, 3)
    saved = ne._resolve_native
    ne._resolve_native = lambda: None
    try:
        got = ne.encode_png_fast(padded.samples, padded.width, padded.height,
                                 padded.n, padded.stride, 3)
    finally:
        ne._resolve_native = saved
    check("N5a stride>width*channels 时回退与纯 Python 字节一致",
          got == pure, "sha=%s/%s len=%d/%d" % (sha(got), sha(pure),
                                               len(got), len(pure)))
    if got:
        img = Image.open(io.BytesIO(got))
        expect = tuple(padded.samples[:3])
        check("N5b 行尾填充未污染像素",
              img.size == (padded.width, padded.height)
              and img.getpixel((0, 0)) == expect,
              "size=%r pixel=%r 期望=%r" % (img.size, img.getpixel((0, 0)),
                                          expect))

    # N6：非法参数 → 空字节、不抛
    for args in ((0, 0, 0, 0), (10, 10, 2, 30), (-1, 10, 3, 30)):
        width, height, channels, stride = args
        thrown = ""
        result = None
        try:
            result = ne.encode_png_fast(b"\x00" * 64, width, height,
                                        channels, stride, 3)
        except Exception as exc:  # noqa: BLE001
            thrown = repr(exc)
        check("N6 非法参数 %r → 返回空且不抛" % (args,),
              thrown == "" and result == b"",
              "thrown=%r ret=%r" % (thrown, result))

    # N7/N8：stdout 为空、诊断只在 stderr
    ne.reset_cache()
    pix = samples[0][1]
    out_buf, err_buf = io.StringIO(), io.StringIO()
    saved_out, saved_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out_buf, err_buf
    try:
        ne.encode_png_fast(pix.samples, pix.width, pix.height, pix.n,
                           pix.stride, 3)
    finally:
        sys.stdout, sys.stderr = saved_out, saved_err
    check("N7 回退路径 stdout 为空（协议通道不被污染）",
          out_buf.getvalue() == "", repr(out_buf.getvalue()[:200]))
    check("N8 诊断信息只出现在 stderr",
          "[native_encode]" in err_buf.getvalue(),
          repr(err_buf.getvalue()[:200]))

    # N9：不做任何 monkeypatch 的真实环境路径
    ne.reset_cache()
    pure = tw._encode_png_fast(pix, 3)
    got = ne.encode_png_fast(pix.samples, pix.width, pix.height, pix.n,
                             pix.stride, 3)
    check("N9 真实环境路径（本机无 native）与纯 Python 一致",
          got == pure, "sha=%s/%s" % (sha(got), sha(pure)))


# ══════════════════════ A. ABI 契约（假扩展）═════════════════════════

def _make_fake_native(abi_version="1", payload=b"", raise_exc=False,
                      omit_abi=False):
    """造一个**内存里的**假 ``lakeview_native`` 模块（不装任何东西）。"""
    import types
    module = types.ModuleType("lakeview_native")
    module.__version__ = "1.0.0"
    if not omit_abi:
        module.abi_version = abi_version
    calls = []

    def encode_png(samples, width, height, channels, stride, level):
        calls.append((bytes(samples), int(width), int(height),
                      int(channels), int(stride), int(level)))
        if raise_exc:
            raise RuntimeError("假扩展故意抛异常")
        return payload

    module.encode_png = encode_png
    module.qa2_calls = calls
    return module


def _encode_with_fake(fake, samples, width, height, channels, stride,
                      level=3):
    """把假扩展塞进 sys.modules 跑一次 encode_png_fast。

    Returns:
        tuple: ``(结果字节, stdout 文本, stderr 文本)``；跑完一定还原现场。
    """
    import utils.native_encode as ne
    saved = sys.modules.get("lakeview_native")
    sys.modules["lakeview_native"] = fake
    ne.reset_cache()
    out_buf, err_buf = io.StringIO(), io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out_buf, err_buf
    try:
        result = ne.encode_png_fast(samples, width, height, channels,
                                    stride, level)
    finally:
        sys.stdout, sys.stderr = old_out, old_err
        ne.reset_cache()
        if saved is None:
            sys.modules.pop("lakeview_native", None)
        else:
            sys.modules["lakeview_native"] = saved
    return result, out_buf.getvalue(), err_buf.getvalue()


def test_a_abi_contract():
    """A 段：ABI 契约的两个方向 + native 分支自身失败的兜底。"""
    print("\n── A. ABI 契约（假扩展，双向）──")
    import utils.native_encode as ne
    from utils import thumbnail_worker as tw

    check("A-前置 Python 侧期望的是 ABI 版本",
          getattr(ne, "EXPECTED_ABI_VERSION", None) == "1"
          and not hasattr(ne, "EXPECTED_VERSION"),
          "EXPECTED_ABI_VERSION=%r 仍有 EXPECTED_VERSION=%r"
          % (getattr(ne, "EXPECTED_ABI_VERSION", None),
             hasattr(ne, "EXPECTED_VERSION")))

    width, height, channels = 8, 5, 3
    stride = width * channels
    samples = bytes(((x * 11 + y * 37) % 251)
                    for y in range(height) for x in range(width * channels))

    class _Pix:
        pass

    pix = _Pix()
    pix.width = width
    pix.height = height
    pix.n = channels
    pix.stride = stride
    pix.samples = samples
    pure = tw._encode_png_fast(pix, 3)

    # ① ABI 不匹配 → 必须回退
    fake_bad = _make_fake_native(abi_version="2", payload=b"NEVER-USED")
    result, out, err = _encode_with_fake(fake_bad, samples, width, height,
                                         channels, stride)
    print("     ABI=2 → stderr: %r" % err.strip().replace("\n", " | ")[:200])
    check("A1 ABI 不匹配 → 输出等于纯 Python 实现（确实回退了）",
          result == pure, "sha=%s/%s len=%d/%d" % (sha(result), sha(pure),
                                                  len(result), len(pure)))
    check("A2 ABI 不匹配 → 假扩展的 encode_png 一次都没被调用",
          not fake_bad.qa2_calls, fake_bad.qa2_calls)
    check("A3 ABI 不匹配 → stderr 含「ABI 不匹配」",
          "ABI 不匹配" in err, err.strip().replace("\n", " | ")[:200])
    check("A4 ABI 不匹配 → stdout 为空", out == "", repr(out[:160]))

    # ② ABI 匹配 → 必须走 native 分支
    fake_good = _make_fake_native(abi_version="1", payload=pure)
    result2, out2, err2 = _encode_with_fake(fake_good, samples, width, height,
                                             channels, stride)
    print("     ABI=1 → stderr: %r" % err2.strip().replace("\n", " | ")[:200])
    check("A5 ABI 匹配 → 走 native 分支（encode_png 被调用 1 次）",
          len(fake_good.qa2_calls) == 1, fake_good.qa2_calls)
    if fake_good.qa2_calls:
        call = fake_good.qa2_calls[0]
        check("A6 ABI 匹配 → 实参正确 (samples,w,h,channels,stride,level)",
              call[1:] == (width, height, channels, stride, 3),
              "实参=%r 期望=%r" % (call[1:], (width, height, channels,
                                              stride, 3)))
        check("A7 ABI 匹配 → samples 原样传入（未被截断/改写）",
              call[0] == samples, "len=%d/%d" % (len(call[0]), len(samples)))
    check("A8 ABI 匹配 → 返回值就是 native 的输出（没被回退吞掉）",
          result2 == pure, "sha=%s/%s" % (sha(result2), sha(pure)))
    check("A9 ABI 匹配 → stderr 含「已启用 Rust 原生编码」",
          "已启用 Rust 原生编码" in err2, err2.strip().replace("\n", " | ")[:200])
    check("A10 ABI 匹配 → stdout 仍为空", out2 == "", repr(out2[:160]))

    # ③ 老扩展（没有 abi_version 属性）→ 必须回退
    fake_old = _make_fake_native(payload=b"NEVER-USED", omit_abi=True)
    result3, out3, err3 = _encode_with_fake(fake_old, samples, width, height,
                                             channels, stride)
    check("A11 老扩展（无 abi_version）→ 走回退",
          result3 == pure and not fake_old.qa2_calls,
          "calls=%r len=%d" % (fake_old.qa2_calls, len(result3)))
    check("A12 老扩展 → stderr 含「ABI 不匹配」且 stdout 为空",
          "ABI 不匹配" in err3 and out3 == "", err3.strip().replace("\n", " | ")[:200])

    # ④ native 分支自身失败 → 仍回退到纯 Python
    fake_raise = _make_fake_native(abi_version="1", raise_exc=True)
    result4, out4, err4 = _encode_with_fake(fake_raise, samples, width, height,
                                             channels, stride)
    check("A13 native 抛异常 → 回退到纯 Python",
          result4 == pure, "sha=%s/%s" % (sha(result4), sha(pure)))
    check("A14 native 抛异常 → stderr 有诊断且 stdout 为空",
          "回退" in err4 and out4 == "", err4.strip().replace("\n", " | ")[:200])

    fake_empty = _make_fake_native(abi_version="1", payload=b"")
    result5, out5, err5 = _encode_with_fake(fake_empty, samples, width, height,
                                             channels, stride)
    check("A15 native 返回空字节 → 回退到纯 Python",
          result5 == pure, "sha=%s/%s" % (sha(result5), sha(pure)))
    check("A16 native 返回空字节 → stderr 有诊断且 stdout 为空",
          "回退" in err5 and out5 == "", err5.strip().replace("\n", " | ")[:200])


# ══════════════════════ S. spec 收集器 ══════════════════════

def _spec_functions():
    """只取 spec 里的纯函数（不执行 Analysis）。"""
    spec_path = os.path.join(ROOT, "lake_view.spec")
    with open(spec_path, "r", encoding="utf-8") as handle:
        src = handle.read()
    tree = ast.parse(src)
    keep = [node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in ("_collect_native_binaries", "_collect_heif_binaries",
                              "_media_hiddenimports")]
    return src, keep


def test_s_spec_collectors():
    """S1-S4：spec 收集器在缺 .pyd 时不失败。"""
    print("\n── S. spec 收集器 ──")
    import glob as _glob
    import sysconfig as _sysconfig

    spec_src, keep = _spec_functions()

    class FakeSysconfig:
        def __init__(self, paths):
            self._paths = paths

        def get_paths(self):
            return dict(self._paths)

    def _run(name, paths):
        ns = {"glob": _glob, "os": os, "sys": sys,
              "sysconfig": FakeSysconfig(paths)}
        exec(compile(ast.Module(body=keep, type_ignores=[]), "spec", "exec"),
             ns)  # noqa: S102 - 只执行纯函数
        buf = io.StringIO()
        saved = sys.stdout
        sys.stdout = buf
        try:
            result = ns[name]()
        finally:
            sys.stdout = saved
        return result, buf.getvalue()

    empty = tmpdir("nosite")
    found, printed = _run("_collect_native_binaries",
                          {"purelib": empty, "platlib": empty})
    check("S1 缺 .pyd 时返回空列表（构建不失败）", found == [], found)
    check("S2 缺 .pyd 时只 print 警告",
          "未找到 lakeview_native" in printed, repr(printed.strip()))

    site = tmpdir("site")
    fake_pyd = os.path.join(site, "lakeview_native-1.6.0-cp313-win_amd64.pyd")
    with open(fake_pyd, "wb") as handle:
        handle.write(b"MZ fake")
    found2, printed2 = _run("_collect_native_binaries",
                            {"purelib": site, "platlib": site})
    check("S3 有 .pyd 时被正确收集", found2 == [(fake_pyd, ".")], found2)
    check("S4 有 .pyd 时 print 的是打包提示",
          "打包原生扩展" in printed2, repr(printed2.strip()))

    check("S5 spec 中 binaries 合并了两个收集器",
          "_collect_heif_binaries() + _collect_native_binaries()" in spec_src,
          [line.strip() for line in spec_src.splitlines()
           if "binaries=" in line])

    # _media_hiddenimports：缺 native 时跳过它，不影响构建
    ns = {"glob": _glob, "os": os, "sys": sys, "sysconfig": _sysconfig}
    exec(compile(ast.Module(body=keep, type_ignores=[]), "spec", "exec"), ns)
    buf = io.StringIO()
    saved = sys.stdout
    sys.stdout = buf
    try:
        hidden = ns["_media_hiddenimports"]()
    finally:
        sys.stdout = saved
    check("S6 _media_hiddenimports 含 utils.native_encode",
          "utils.native_encode" in hidden, hidden)
    check("S7 缺 native 时不把它写进 hiddenimports（不导致构建失败）",
          "lakeview_native" not in hidden, hidden)


# ══════════════════════ W. stdout 协议红线（真跑子进程）══════════════════════

def test_w_worker_protocol():
    """W1-W5：真跑缩略图 worker，stdout 必须是纯 JSON 行。"""
    print("\n── W. stdout 协议红线（真跑 worker 子进程）──")
    d = tmpdir("worker")
    pdf = make_fixture_pdf(os.path.join(d, "fixture.pdf"))
    cmd = [sys.executable, os.path.join(ROOT, "viewer.py"), "--thumbnail-worker"]
    frames = [
        {"t": "open", "id": 1, "path": pdf},
        {"t": "thumb", "id": 1, "page": 0, "w": 140, "h": 184},
        {"t": "close", "id": 1},
        {"t": "quit"},
    ]
    payload = "".join(json.dumps(frame) + "\n" for frame in frames)
    proc = subprocess.run(cmd, cwd=ROOT, input=payload, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=300)
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    parsed = []
    bad = []
    for line in lines:
        try:
            parsed.append(json.loads(line))
        except Exception as exc:  # noqa: BLE001
            bad.append((line[:120], repr(exc)))
    print("     worker stdout 行数=%d  非 JSON 行=%r" % (len(lines), bad))
    print("     worker stdout 前 160 字符: %r" % proc.stdout[:160])
    print("     worker stderr 前 240 字符: %r" % proc.stderr[:240])

    check("W1 worker stdout 每一行都是合法 JSON（协议未被污染）",
          not bad, bad)
    kinds = [item.get("t") for item in parsed]
    check("W2 协议帧齐全（ready / opened / thumb / closed）",
          kinds[:1] == ["ready"] and "opened" in kinds and "thumb" in kinds
          and "closed" in kinds, kinds)
    thumb = next((item for item in parsed if item.get("t") == "thumb"), None)
    check("W3 thumb 帧带 png(base64)", bool(thumb) and bool(thumb.get("png")),
          thumb and sorted(thumb))
    if thumb and thumb.get("png"):
        from PIL import Image
        raw = base64.b64decode(thumb["png"])
        img = Image.open(io.BytesIO(raw))
        check("W4 thumb 帧的 PNG 可解码且尺寸正确",
              img.size[0] > 0 and img.size[1] > 0,
              "size=%r len=%d" % (img.size, len(raw)))
    check("W5 worker 退出码 0", proc.returncode == 0, proc.returncode)
    check("W6 回退诊断只出现在 worker 的 stderr（stdout 里没有）",
          "[native_encode]" in proc.stderr
          and "[native_encode]" not in proc.stdout,
          proc.stderr[-200:])


def main():
    print("=" * 72)
    print("1.6.0 Rust 缩略图编码：回退契约 + stdout 协议红线")
    print("=" * 72)
    for func in (test_n_fallback_contract, test_a_abi_contract,
                 test_s_spec_collectors, test_w_worker_protocol):
        try:
            func()
        except Exception as exc:  # noqa: BLE001
            import traceback
            check("%s 抛出异常" % func.__name__, False, repr(exc))
            traceback.print_exc()
    passed = sum(1 for _label, ok, _detail in _RESULTS if ok)
    total = len(_RESULTS)
    print("\n===== native 回退契约：%d/%d PASS =====" % (passed, total))
    if TEMP_DIRS:
        print("[info] 临时目录（未删除，位于系统 temp）：%r" % (TEMP_DIRS,))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
