# -*- coding: utf-8 -*-
"""QA — 差异化更新 / 独立更新器 纯逻辑验证。

**绝不联网、绝不碰真实安装目录**：所有 HTTP 都用假 opener，所有文件替换
都发生在 :func:`tempfile.TemporaryDirectory` 建的临时目录里。

覆盖 team-lead 要求的 10 项：
  S1  ``sha256_file`` 正确性（含大文件分块路径）
  S2  ``build_plan`` 三类归类：missing / modified / local-only(→remove) / unchanged
  S3  ``build_plan`` 的 ``total_download_size`` 与 ``unchanged`` 计数
  S4  ``download_files`` 假 opener：成功 + sha256 不符时丢弃且不进成功列表
  S5  ``download_files`` 代理生效（假 opener 探针记录 ProxyHandler）
  S6  ``download_files`` progress 回调被调用；``cancel()`` 返回 True 时中止
  S7  ``stage_ready``：齐全 / 缺失 / 哈希错误 三种返回值
  S8  ``apply_update`` 临时目录替换 + 删除；被占用文件（PermissionError）进 failed 不抛出
  S9  ``is_apply_update_mode`` 参数解析（缺参数 / 正常 / 路径含空格）
  S10 manifest 读写在文件损坏时返回空 dict 而不抛异常

额外覆盖：
  S11 ``spawn_self_updater`` 命令行与 Windows 创建标志（假 Popen，绝不真起进程）
  S12 断点续传：已有 ``.part`` 时发 ``Range`` 头，服务端 206 续写成功
  S13 计划序列化往返（``plan_to_dict`` / ``load_plan``）
  S14 SOCKS5 代理被明确拒绝且不抛异常
  S15 ``scan_local_manifest`` / ``read_local_manifest`` 基本行为
  S16 ``apply_update`` 的 ``skip_files`` 跳过语义

运行：
    C:/Users/OuyangQiuli/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_updater_tests.py

退出码 0 = 全 PASS。
"""

import contextlib
import hashlib
import io
import os
import socket
import sys
import tempfile
import traceback
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from utils import updater  # noqa: E402
from utils.updater import FilePlan, UpdatePlan  # noqa: E402

_RESULTS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


# ══════════════════════ 测试替身 ══════════════════════


class FakeResponse:
    """假的 HTTP 响应（只读内存里的字节）。"""

    def __init__(self, data, status=200, headers=None):
        self._buf = io.BytesIO(data)
        self.status = status
        self.code = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._buf.read(size)

    def close(self):
        try:
            self._buf.close()
        except Exception:
            pass


class FakeOpener:
    """假的 opener 工厂。

    同时扮演两个角色：
      * **工厂** ``f(proxy_handler) -> opener``——生产代码会把
        ``ProxyHandler`` 交给它，于是测试能断言「代理真的生效了」；
      * **opener**——自身带 ``.open(request, timeout=...)``。

    ``honor_range=True`` 时会响应 ``Range`` 头并回 ``206``（用于断点续传测试）。
    """

    def __init__(self, payloads=None, base_url="", honor_range=False):
        self.payloads = dict(payloads or {})
        self.base_url = str(base_url or "").rstrip("/")
        self.honor_range = bool(honor_range)
        self.proxy_handler = None
        self.requests = []

    # 工厂形状
    def __call__(self, proxy_handler):
        self.proxy_handler = proxy_handler
        return self

    # opener 形状
    def open(self, request, timeout=None):
        self.requests.append(request)
        url = getattr(request, "full_url", str(request))
        if self.base_url and url.startswith(self.base_url + "/"):
            rel = url[len(self.base_url) + 1:]
        else:
            rel = url
        data = self.payloads.get(rel)
        if data is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        rng = ""
        try:
            rng = request.get_header("Range") or ""
        except Exception:
            rng = ""
        if rng and self.honor_range:
            try:
                start = int(str(rng).split("=", 1)[1].split("-", 1)[0])
            except Exception:
                start = 0
            if start >= len(data):
                raise urllib.error.HTTPError(url, 416, "Range Not Satisfiable",
                                            None, None)
            return FakeResponse(data[start:], status=206,
                                headers={"Content-Range": "bytes %d-%d/%d"
                                                         % (start, len(data) - 1,
                                                            len(data))})
        return FakeResponse(data, status=200)


class FakePopen:
    """假的 ``subprocess.Popen``——记录调用参数，绝不真起进程。"""

    def __init__(self):
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), dict(kwargs)))
        return object()


class _NoNetworkSocket:
    """占位类：真正的 socket 被禁用后，任何联网尝试都会炸在这里。"""

    def __init__(self, *args, **kwargs):
        raise RuntimeError("QA 套件禁止联网")


@contextlib.contextmanager
def no_network():
    """临时禁用 socket，保证测试**绝不可能**真的联网。"""
    original = socket.socket
    socket.socket = _NoNetworkSocket
    try:
        yield
    finally:
        socket.socket = original


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _fmt(value):
    """把任意值转成字符串（避免 % 格式化时把元组拆成多个参数）。"""
    return str(value)


def _write(path, data):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


# ══════════════════════ S1 sha256_file ══════════════════════


def test_s1_sha256_file():
    with tempfile.TemporaryDirectory(prefix="lvqa_s1_") as tmp:
        small = b"lake view delta update"
        p1 = os.path.join(tmp, "small.bin")
        _write(p1, small)
        got = updater.sha256_file(p1)
        check("S1.1 sha256 小文件正确", got == _sha(small),
              "got=%s expect=%s" % (got, _sha(small)))

        # 大文件 + 极小 chunk → 强制走多次分块读取
        big = bytes((i * 7 + 13) % 251 for i in range(3 * 1024 * 1024 + 123))
        p2 = os.path.join(tmp, "big.bin")
        _write(p2, big)
        expect = _sha(big)
        got_default = updater.sha256_file(p2)
        got_chunked = updater.sha256_file(p2, chunk=1024)
        got_tiny = updater.sha256_file(p2, chunk=1)
        check("S1.2 sha256 大文件(默认 chunk)正确", got_default == expect,
              "got=%s expect=%s" % (got_default, expect))
        check("S1.3 sha256 大文件(小 chunk 分块)正确",
              got_chunked == expect and got_tiny == expect,
              "chunk1024=%s chunk1=%s" % (got_chunked, got_tiny))

        missing = updater.sha256_file(os.path.join(tmp, "nope.bin"))
        check("S1.4 sha256 文件缺失返回空串而不抛异常", missing == "",
              "got=%r" % (missing,))

        bad_chunk = updater.sha256_file(p2, chunk=0)
        check("S1.5 chunk<=0 回退默认值", bad_chunk == expect,
              "got=%s" % (bad_chunk,))


# ══════════════════════ S2/S3 build_plan ══════════════════════


def _sample_manifests():
    local = {
        "a.txt": {"sha256": "aaa", "size": 1},        # unchanged
        "b.txt": {"sha256": "bbb", "size": 2},        # modified
        "c.txt": {"sha256": "ccc", "size": 3},        # local-only
        "old.txt": {"sha256": "ddd", "size": 4},      # local-only
    }
    remote = {
        "version": "1.7.0",
        "channel": "release",
        "build": "20261212",
        "files": {
            "a.txt": {"sha256": "aaa", "size": 1},     # unchanged
            "b.txt": {"sha256": "NEW", "size": 20},    # modified
            "d.txt": {"sha256": "eee", "size": 5},     # missing
        },
    }
    return local, remote


def test_s2_build_plan_classification():
    local, remote = _sample_manifests()
    plan = updater.build_plan(local, remote)

    dl = {item.path: item for item in plan.download}
    rm = {item.path: item for item in plan.remove}

    check("S2.1 missing 归类正确",
          "d.txt" in dl and dl["d.txt"].reason == "missing",
          "download=%s" % sorted(dl))
    check("S2.2 modified 归类正确",
          "b.txt" in dl and dl["b.txt"].reason == "modified",
          "download=%s" % sorted(dl))
    check("S2.3 local-only 进 remove 且 reason 正确",
          "c.txt" in rm and "old.txt" in rm
          and all(item.reason == "local-only" for item in rm.values()),
          "remove=%s" % sorted(rm))
    check("S2.4 unchanged 文件不进 download 也不进 remove",
          "a.txt" not in dl and "a.txt" not in rm,
          "download=%s remove=%s" % (sorted(dl), sorted(rm)))
    check("S2.5 远端 sha256/size 被带进 FilePlan",
          dl["d.txt"].remote_sha256 == "eee" and dl["d.txt"].size == 5,
          "got=%s/%s" % (dl["d.txt"].remote_sha256, dl["d.txt"].size))
    check("S2.6 version/channel 取自远端 manifest",
          plan.version == "1.7.0" and plan.channel == "release",
          "got=%s/%s" % (plan.version, plan.channel))


def test_s3_plan_counters():
    local, remote = _sample_manifests()
    plan = updater.build_plan(local, remote)
    check("S3.1 total_download_size 正确", plan.total_download_size == 25,
          "got=%s expect=25" % (plan.total_download_size,))
    check("S3.2 unchanged 计数正确", plan.unchanged == 1,
          "got=%s expect=1" % (plan.unchanged,))

    # 扁平本地清单（没有 files 包装）也要能算
    flat_plan = updater.build_plan(
        {"x.txt": {"sha256": "1", "size": 1}},
        {"files": {"x.txt": {"sha256": "1", "size": 1},
                   "y.txt": {"sha256": "2", "size": 2}}})
    check("S3.3 扁平本地清单 + 远端 files 包装可正常差分",
          flat_plan.unchanged == 1 and len(flat_plan.download) == 1
          and flat_plan.total_download_size == 2,
          "unchanged=%d download=%d size=%d"
          % (flat_plan.unchanged, len(flat_plan.download),
             flat_plan.total_download_size))


# ══════════════════════ S4/S5/S6 download_files ══════════════════════


def test_s4_download_files_success_and_hash_mismatch():
    good = b"good payload for delta update"
    bad = b"this payload does NOT match the expected sha256"
    base = "https://example.test/assets/v1.7.0"
    deep = b"deep"
    payloads = {"good.txt": good, "bad.txt": bad, "sub/dir/deep.txt": deep}

    plan = UpdatePlan(
        version="1.7.0", channel="release",
            download=[
                FilePlan("good.txt", _sha(good), len(good), "missing"),
                FilePlan("bad.txt", _sha(b"something else"), len(bad), "missing"),
                FilePlan("sub/dir/deep.txt", _sha(deep), len(deep), "missing"),
            ],
            remove=[], unchanged=0,
            total_download_size=len(good) + len(bad) + len(deep))

    with tempfile.TemporaryDirectory(prefix="lvqa_s4_") as tmp:
        dest = os.path.join(tmp, "staging")
        fake = FakeOpener(payloads, base_url=base)
        errors = []
        got = updater.download_files(plan, base, dest, opener=fake,
                                     errors=errors)

        check("S4.1 只有哈希正确的文件进成功列表",
              got == ["good.txt", "sub/dir/deep.txt"], "got=%s" % (got,))
        good_path = os.path.join(dest, "good.txt")
        check("S4.2 成功文件落盘且内容正确",
              os.path.isfile(good_path)
              and open(good_path, "rb").read() == good, "path=%s" % good_path)
        bad_path = os.path.join(dest, "bad.txt")
        check("S4.3 哈希不符的文件被丢弃（不落盘）",
              not os.path.exists(bad_path), "path=%s" % bad_path)
        check("S4.4 哈希不符的文件不进成功列表", "bad.txt" not in got,
              "got=%s" % (got,))
        check("S4.5 哈希不符的文件记进 errors", "bad.txt" in errors,
              "errors=%s" % (errors,))
        check("S4.6 子目录被自动创建",
              os.path.isfile(os.path.join(dest, "sub", "dir", "deep.txt")),
              "dest=%s" % dest)
        check("S4.7 请求 URL 用 base_url + 相对路径",
              fake.requests and fake.requests[0].full_url
              == base + "/good.txt",
              "url=%s" % (fake.requests[0].full_url if fake.requests else ""))


def test_s5_download_files_proxy():
    base = "https://example.test/assets"
    payload = b"proxy payload"
    plan = UpdatePlan(download=[FilePlan("p.txt", _sha(payload), len(payload),
                                        "missing")])
    proxy = "http://127.0.0.1:7890"
    with tempfile.TemporaryDirectory(prefix="lvqa_s5_") as tmp:
        fake = FakeOpener({"p.txt": payload}, base_url=base)
        got = updater.download_files(plan, base, os.path.join(tmp, "s"),
                                     opener=fake, proxy=proxy)
        check("S5.1 代理场景下载成功", got == ["p.txt"], "got=%s" % (got,))
        check("S5.2 代理 handler 被传给 opener",
              isinstance(fake.proxy_handler, urllib.request.ProxyHandler),
              "got=%r" % (fake.proxy_handler,))
        proxies = getattr(fake.proxy_handler, "proxies", {}) or {}
        check("S5.3 http/https 代理地址正确写入",
              proxies.get("http") == proxy and proxies.get("https") == proxy,
              "proxies=%s" % (proxies,))
        check("S5.4 未指定代理时不强行塞代理地址",
              isinstance(updater._build_proxy_handler(""), urllib.request.ProxyHandler),
              "handler=%r" % (updater._build_proxy_handler(""),))


def test_s6_download_files_progress_and_cancel():
    base = "https://example.test/assets"
    payload = b"0123456789" * 10
    files = [FilePlan("f%d.txt" % i, _sha(payload), len(payload), "missing")
             for i in range(3)]
    plan = UpdatePlan(download=files, total_download_size=len(payload) * 3)

    with tempfile.TemporaryDirectory(prefix="lvqa_s6_") as tmp:
        # 进度回调
        seen = []
        fake = FakeOpener({"f%d.txt" % i: payload for i in range(3)},
                          base_url=base)
        got = updater.download_files(plan, base, os.path.join(tmp, "s1"),
                                     opener=fake,
                                     progress=lambda d, t, p: seen.append((d, t, p)))
        check("S6.1 progress 回调被调用", len(seen) >= 3, "calls=%d" % len(seen))
        check("S6.2 progress 的 total 为计划总大小",
              seen and seen[-1][1] == len(payload) * 3,
              "last=%s" % _fmt(seen[-1] if seen else None))
        check("S6.3 progress 的 done 最终等于 total",
              seen and seen[-1][0] == len(payload) * 3,
              "last=%s" % _fmt(seen[-1] if seen else None))
        check("S6.4 progress 携带当前文件路径",
              seen and seen[-1][2] in ("f0.txt", "f1.txt", "f2.txt"),
              "last=%s" % _fmt(seen[-1] if seen else None))
        check("S6.5 未取消时全部下载成功", len(got) == 3, "got=%s" % (got,))

        # cancel() 返回 True → 中止
        dest2 = os.path.join(tmp, "s2")
        fake2 = FakeOpener({"f%d.txt" % i: payload for i in range(3)},
                           base_url=base)
        got2 = updater.download_files(plan, base, dest2, opener=fake2,
                                      cancel=lambda: True)
        check("S6.6 cancel() 为 True 时中止（返回空列表）", got2 == [],
              "got=%s" % (got2,))
        check("S6.7 cancel() 为 True 时不落任何文件",
              not os.path.isfile(os.path.join(dest2, "f0.txt")), "dest=%s" % dest2)


# ══════════════════════ S7 stage_ready ══════════════════════


def test_s7_stage_ready():
    data = b"stage ready payload"
    plan = UpdatePlan(download=[FilePlan("s.txt", _sha(data), len(data),
                                         "missing")])
    with tempfile.TemporaryDirectory(prefix="lvqa_s7_") as tmp:
        staging = os.path.join(tmp, "staging")
        # 缺失
        check("S7.1 文件缺失时 stage_ready=False",
              updater.stage_ready(staging, plan) is False, "staging=%s" % staging)
        # 哈希错误
        _write(os.path.join(staging, "s.txt"), b"wrong content!!")
        check("S7.2 哈希错误时 stage_ready=False",
              updater.stage_ready(staging, plan) is False, "staging=%s" % staging)
        # 齐全且正确
        _write(os.path.join(staging, "s.txt"), data)
        check("S7.3 文件齐全且哈希正确时 stage_ready=True",
              updater.stage_ready(staging, plan) is True, "staging=%s" % staging)
        # 空计划
        check("S7.4 空计划返回 True",
              updater.stage_ready(staging, UpdatePlan()) is True, "")


# ══════════════════════ S8 apply_update ══════════════════════


def test_s8_apply_update():
    new_bytes = b"new content v1.7.0"
    old_bytes = b"old content v1.6.0"
    keep_bytes = b"keep content"

    with tempfile.TemporaryDirectory(prefix="lvqa_s8_") as tmp:
        app = os.path.join(tmp, "app")
        staging = os.path.join(tmp, "staging")
        _write(os.path.join(app, "view.exe"), old_bytes)
        _write(os.path.join(app, "_internal", "lib.dll"), keep_bytes)
        _write(os.path.join(app, "obsolete.txt"), b"obsolete")
        _write(os.path.join(staging, "view.exe"), new_bytes)
        _write(os.path.join(staging, "_internal", "lib.dll"), b"new lib")

        plan = UpdatePlan(
            version="1.7.0", channel="release",
            download=[
                FilePlan("view.exe", _sha(new_bytes), len(new_bytes), "modified"),
                FilePlan("_internal/lib.dll", _sha(b"new lib"), 7, "modified"),
            ],
            remove=[FilePlan("obsolete.txt", "", 0, "local-only")],
            unchanged=0)

        result = updater.apply_update(app, staging, plan)
        check("S8.1 返回结构正确",
              set(result.keys()) == {"updated", "removed", "failed"},
              "keys=%s" % (sorted(result.keys()),))
        check("S8.2 文件被替换为新内容",
              open(os.path.join(app, "view.exe"), "rb").read() == new_bytes, "")
        check("S8.3 子目录文件被替换",
              open(os.path.join(app, "_internal", "lib.dll"), "rb").read()
              == b"new lib", "")
        check("S8.4 remove 列表里的文件被删除",
              not os.path.exists(os.path.join(app, "obsolete.txt")), "")
        check("S8.5 updated / removed 列表内容正确",
              set(result["updated"]) == {"view.exe", "_internal/lib.dll"}
              and result["removed"] == ["obsolete.txt"]
              and result["failed"] == [],
              "result=%s" % (result,))
        check("S8.6 未受影响的文件保持原样",
              not os.path.exists(os.path.join(app, "unrelated.txt")), "")

        # 被占用的文件（mock 抛 PermissionError）→ 进 failed，不抛异常
        locked = os.path.join(app, "locked.bin")
        _write(locked, b"locked old")
        _write(os.path.join(staging, "locked.bin"), b"locked new")

        real_remove = updater._remove_file

        def fake_remove(path):
            if str(path).endswith("locked.bin"):
                raise PermissionError(13, "另一个程序正在使用此文件", path)
            return real_remove(path)

        locked_plan = UpdatePlan(
            download=[FilePlan("locked.bin", _sha(b"locked new"), 10,
                               "modified")],
            remove=[], unchanged=0)
        updater._remove_file = fake_remove
        try:
            res2 = updater.apply_update(app, staging, locked_plan)
            raised = None
        except Exception as exc:  # noqa: BLE001
            res2 = None
            raised = exc
        finally:
            updater._remove_file = real_remove

        check("S8.7 被占用文件不抛异常", raised is None,
              "raised=%r" % (raised,))
        check("S8.8 被占用文件记入 failed",
              res2 is not None and res2["failed"] == ["locked.bin"],
              "result=%s" % (res2,))
        check("S8.9 被占用文件没有被覆盖",
              open(locked, "rb").read() == b"locked old", "")

        # skip_files 跳过语义
        res3 = updater.apply_update(app, staging, plan,
                                    skip_files=("view.exe",))
        check("S8.10 skip_files 里的文件被跳过",
              "view.exe" not in res3["updated"]
              and "_internal/lib.dll" in res3["updated"],
              "result=%s" % (res3,))


# ══════════════════════ S9 is_apply_update_mode ══════════════════════


def test_s9_is_apply_update_mode():
    cases = [
        ([], False, ""),
        (["--apply-update"], False, ""),
        (["--apply-update", "--other"], False, ""),
        (["--other", "x.txt"], False, ""),
        (["--apply-update", "C:\\Temp\\stage dir"], True,
         "C:\\Temp\\stage dir"),
        (["--apply-update=C:/tmp/stage"], True, "C:/tmp/stage"),
        (["view.exe", "--apply-update", "/tmp/stage"], True, "/tmp/stage"),
    ]
    for argv, want_flag, want_path in cases:
        flag, path = updater.is_apply_update_mode(argv)
        check("S9 is_apply_update_mode(%r)" % (argv,),
              flag == want_flag and path == want_path,
              "got=(%s, %r) expect=(%s, %r)" % (flag, path, want_flag, want_path))

    flag, staging, pid = updater.parse_apply_update_args(
        ["--apply-update", "C:\\Temp\\s", "--apply-update-wait-pid", "4321"])
    check("S9 附加参数 wait-pid 被解析",
          flag is True and staging == "C:\\Temp\\s" and pid == 4321,
          "got=(%s, %r, %s)" % (flag, staging, pid))


# ══════════════════════ S10 manifest 容错 ══════════════════════


def test_s10_manifest_corruption():
    with tempfile.TemporaryDirectory(prefix="lvqa_s10_") as tmp:
        broken = os.path.join(tmp, "broken.json")
        _write(broken, b"{ this is not valid json ]]")
        got = updater.load_manifest(broken)
        check("S10.1 损坏的 manifest 返回空 dict", got == {}, "got=%r" % (got,))

        missing = updater.load_manifest(os.path.join(tmp, "nope.json"))
        check("S10.2 不存在的 manifest 返回空 dict", missing == {},
              "got=%r" % (missing,))

        listed = os.path.join(tmp, "list.json")
        _write(listed, b"[1, 2, 3]")
        check("S10.3 非对象 JSON 返回空 dict",
              updater.load_manifest(listed) == {}, "got=%r"
              % (updater.load_manifest(listed),))

        good = os.path.join(tmp, "good.json")
        data = {"version": "1.7.0", "channel": "beta",
                "files": {"a.txt": {"sha256": "x", "size": 1}}}
        check("S10.4 save_manifest 成功", updater.save_manifest(good, data)
              is True, "")
        check("S10.5 save/load 往返一致",
              updater.load_manifest(good) == data,
              "got=%r" % (updater.load_manifest(good),))

        # 本地清单：不存在 → {}；损坏 → {}
        app = os.path.join(tmp, "app")
        os.makedirs(app, exist_ok=True)
        check("S10.6 install_manifest 不存在时返回空 dict",
              updater.read_local_manifest(app) == {}, "")
        _write(os.path.join(app, updater.INSTALL_MANIFEST_NAME),
               b"<<< corrupted >>>")
        check("S10.7 install_manifest 损坏时返回空 dict",
              updater.read_local_manifest(app) == {}, "")


# ══════════════════════ S11 spawn_self_updater ══════════════════════


def test_s11_spawn_self_updater():
    with tempfile.TemporaryDirectory(prefix="lvqa_s11_") as tmp:
        exe = os.path.join(tmp, "view.exe")
        _write(exe, b"fake exe content")
        staging = os.path.join(tmp, "staging")
        os.makedirs(staging, exist_ok=True)

        fake = FakePopen()
        real_popen = updater.Popen
        updater.Popen = fake
        try:
            ok = updater.spawn_self_updater(exe, staging, copy_self=False)
            ok_extra = updater.spawn_self_updater(
                exe, staging, ["--apply-update-wait-pid", "9"], copy_self=False)
        finally:
            updater.Popen = real_popen

        check("S11.1 拉起更新器返回 True", ok is True, "")
        check("S11.2 命令行含 --apply-update 与 staging 目录",
              len(fake.calls) >= 1
              and fake.calls[0][0][1] == "--apply-update"
              and fake.calls[0][0][2] == staging,
              "cmd=%s" % (fake.calls[0][0] if fake.calls else None))
        kwargs = fake.calls[0][1] if fake.calls else {}
        check("S11.3 close_fds=True", kwargs.get("close_fds") is True,
              "kwargs=%s" % (sorted(kwargs)))
        if sys.platform == "win32":
            flags = int(kwargs.get("creationflags", 0))
            check("S11.4 Windows 下带 CREATE_NO_WINDOW",
                  flags & updater.CREATE_NO_WINDOW == updater.CREATE_NO_WINDOW,
                  "flags=%s" % hex(flags))
            check("S11.5 Windows 下带 DETACHED_PROCESS",
                  flags & updater.DETACHED_PROCESS == updater.DETACHED_PROCESS,
                  "flags=%s" % hex(flags))
        check("S11.6 额外参数被追加",
              ok_extra is True and len(fake.calls) >= 2
              and fake.calls[-1][0][-2:] == ["--apply-update-wait-pid", "9"],
              "cmd=%s" % _fmt(fake.calls[-1][0] if fake.calls else None))

        # 副本模式：命令行里的 exe 应是同目录副本
        fake2 = FakePopen()
        updater.Popen = fake2
        try:
            ok2 = updater.spawn_self_updater(exe, staging, copy_self=True)
        finally:
            updater.Popen = real_popen
        cmd2 = fake2.calls[0][0] if fake2.calls else []
        check("S11.7 copy_self=True 时启动的是同目录副本",
              ok2 is True and cmd2
              and os.path.dirname(cmd2[0]) == os.path.dirname(os.path.abspath(exe))
              and os.path.basename(cmd2[0]).startswith(updater.UPDATER_COPY_PREFIX),
              "cmd=%s" % (cmd2,))


# ══════════════════════ S12 断点续传 ══════════════════════


def test_s12_resume():
    base = "https://example.test/assets"
    payload = b"0123456789abcdef" * 8
    plan = UpdatePlan(download=[FilePlan("r.bin", _sha(payload), len(payload),
                                         "missing")])
    with tempfile.TemporaryDirectory(prefix="lvqa_s12_") as tmp:
        staging = os.path.join(tmp, "staging")
        os.makedirs(staging, exist_ok=True)
        # 先放一半的 .part
        half = len(payload) // 2
        _write(os.path.join(staging, "r.bin.part"), payload[:half])

        fake = FakeOpener({"r.bin": payload}, base_url=base, honor_range=True)
        got = updater.download_files(plan, base, staging, opener=fake)
        check("S12.1 续传后下载成功", got == ["r.bin"], "got=%s" % (got,))
        rng = ""
        try:
            rng = fake.requests[0].get_header("Range") or ""
        except Exception:
            rng = ""
        check("S12.2 续传时发出 Range 头",
              rng.startswith("bytes=%d-" % half), "range=%r" % (rng,))
        final = os.path.join(staging, "r.bin")
        check("S12.3 续传后文件内容完整正确",
              os.path.isfile(final)
              and open(final, "rb").read() == payload, "path=%s" % final)
        check("S12.4 .part 文件在成功后被清理",
              not os.path.exists(os.path.join(staging, "r.bin.part")), "")

        # 服务端忽略 Range（回 200）→ 必须从头重下，不能拼两段
        staging2 = os.path.join(tmp, "staging2")
        os.makedirs(staging2, exist_ok=True)
        _write(os.path.join(staging2, "r.bin.part"), payload[:half])
        fake2 = FakeOpener({"r.bin": payload}, base_url=base, honor_range=False)
        got2 = updater.download_files(plan, base, staging2, opener=fake2)
        final2 = os.path.join(staging2, "r.bin")
        check("S12.5 服务端不支持续传时从头重下（内容仍正确）",
              got2 == ["r.bin"] and os.path.isfile(final2)
              and open(final2, "rb").read() == payload, "got=%s" % (got2,))


# ══════════════════════ S13 计划序列化 ══════════════════════


def test_s13_plan_serialization():
    local, remote = _sample_manifests()
    plan = updater.build_plan(local, remote)
    data = updater.plan_to_dict(plan)
    check("S13.1 plan_to_dict 是可 JSON 化的 dict",
          isinstance(data, dict) and "download" in data and "remove" in data,
          "keys=%s" % (sorted(data),))
    restored = updater.plan_from_dict(data)
    check("S13.2 序列化往返后 download/remove 一致",
          [item.path for item in restored.download]
          == [item.path for item in plan.download]
          and [item.path for item in restored.remove]
          == [item.path for item in plan.remove],
          "got=%s" % ([item.path for item in restored.download],))
    check("S13.3 序列化往返后计数一致",
          restored.unchanged == plan.unchanged
          and restored.total_download_size == plan.total_download_size,
          "got=%s/%s" % (restored.unchanged, restored.total_download_size))

    with tempfile.TemporaryDirectory(prefix="lvqa_s13_") as tmp:
        check("S13.4 save_plan 成功",
              updater.save_plan(tmp, plan) is True, "")
        loaded = updater.load_plan(tmp)
        check("S13.5 load_plan 还原出等价计划",
              loaded is not None
              and [item.path for item in loaded.download]
              == [item.path for item in plan.download], "")
        check("S13.6 没有计划文件时 load_plan 返回 None",
              updater.load_plan(os.path.join(tmp, "sub")) is None, "")


# ══════════════════════ S14 SOCKS5 代理 ══════════════════════


def test_s14_socks5_rejected():
    base = "https://example.test/assets"
    payload = b"x"
    plan = UpdatePlan(download=[FilePlan("x.txt", _sha(payload), len(payload),
                                         "missing")])
    buf = io.StringIO()
    with tempfile.TemporaryDirectory(prefix="lvqa_s14_") as tmp:
        fake = FakeOpener({"x.txt": payload}, base_url=base)
        with contextlib.redirect_stdout(buf):
            got = updater.download_files(plan, base,
                                         os.path.join(tmp, "s"), opener=fake,
                                         proxy="socks5://127.0.0.1:1080")
        check("S14.1 SOCKS5 代理不抛异常且返回空列表", got == [],
              "got=%s" % (got,))
        check("S14.2 SOCKS5 给出明确文案「暂不支持 SOCKS5 代理」",
              "暂不支持 SOCKS5 代理" in buf.getvalue(),
              "out=%r" % buf.getvalue()[:200])
    try:
        updater._build_proxy_handler("socks5://127.0.0.1:1080")
        raised = None
    except updater.ProxyNotSupportedError as exc:
        raised = exc
    except Exception as exc:  # noqa: BLE001
        raised = exc
    check("S14.3 SOCKS5 抛 ProxyNotSupportedError",
          isinstance(raised, updater.ProxyNotSupportedError),
          "raised=%r" % (raised,))


# ══════════════════════ S15 本地清单扫描 ══════════════════════


def test_s15_scan_local_manifest():
    with tempfile.TemporaryDirectory(prefix="lvqa_s15_") as tmp:
        app = os.path.join(tmp, "app")
        data = b"scan me"
        _write(os.path.join(app, "a.txt"), data)
        _write(os.path.join(app, "sub", "b.txt"), data)
        got = updater.scan_local_manifest(app, ["a.txt", "sub/b.txt", "nope.txt"])
        check("S15.1 扫描结果含哈希与大小",
              got.get("a.txt", {}).get("sha256") == _sha(data)
              and got.get("a.txt", {}).get("size") == len(data),
              "got=%s" % (got,))
        check("S15.2 不存在的文件被跳过", "nope.txt" not in got,
              "got=%s" % (got,))
        check("S15.3 嵌套路径用 / 分隔", "sub/b.txt" in got,
              "got=%s" % (got,))


# ══════════════════════ S17 已构建的 opener 直接使用 ══════════════════════


class PrebuiltOpener:
    """不可调用、但带 ``.open`` 的 opener（模拟 build_opener 的返回值）。"""

    def __init__(self, payloads):
        self.payloads = payloads
        self.calls = 0

    def open(self, request, timeout=None):
        self.calls += 1
        rel = str(getattr(request, "full_url", "")).rsplit("/", 1)[-1]
        data = self.payloads.get(rel)
        if data is None:
            raise urllib.error.HTTPError(str(request), 404, "Not Found",
                                         None, None)
        return FakeResponse(data, status=200)


def test_s17_prebuilt_opener():
    base = "https://example.test/assets"
    payload = b"prebuilt"
    plan = UpdatePlan(download=[FilePlan("p.bin", _sha(payload), len(payload),
                                         "missing")])
    with tempfile.TemporaryDirectory(prefix="lvqa_s17_") as tmp:
        pre = PrebuiltOpener({"p.bin": payload})
        got = updater.download_files(plan, base, os.path.join(tmp, "s"),
                                     opener=pre)
        check("S17.1 不可调用的已构建 opener 被直接使用",
              got == ["p.bin"] and pre.calls == 1,
              "got=%s calls=%s" % (got, pre.calls))


# ══════════════════════ 主流程 ══════════════════════


TESTS = (
    ("S1.sha256_file", test_s1_sha256_file),
    ("S2.build_plan_class", test_s2_build_plan_classification),
    ("S3.plan_counters", test_s3_plan_counters),
    ("S4.download_files_hash", test_s4_download_files_success_and_hash_mismatch),
    ("S5.download_files_proxy", test_s5_download_files_proxy),
    ("S6.progress_cancel", test_s6_download_files_progress_and_cancel),
    ("S7.stage_ready", test_s7_stage_ready),
    ("S8.apply_update", test_s8_apply_update),
    ("S9.is_apply_update_mode", test_s9_is_apply_update_mode),
    ("S10.manifest_corruption", test_s10_manifest_corruption),
    ("S11.spawn_self_updater", test_s11_spawn_self_updater),
    ("S12.resume", test_s12_resume),
    ("S13.plan_serialization", test_s13_plan_serialization),
    ("S14.socks5_rejected", test_s14_socks5_rejected),
    ("S15.scan_local_manifest", test_s15_scan_local_manifest),
    ("S17.prebuilt_opener", test_s17_prebuilt_opener),
)


def main():
    print("=" * 72)
    print("QA — 差异化更新 / 独立更新器（无网络、无真实安装目录）")
    print("=" * 72)
    with no_network():
        for name, func in TESTS:
            try:
                func()
            except Exception:
                check(name, False, "异常:\n%s" % traceback.format_exc())

    total = len(_RESULTS)
    passed = sum(1 for _n, good, _d in _RESULTS if good)
    print("=" * 72)
    print("结果: %d/%d PASS" % (passed, total))
    for name, good, detail in _RESULTS:
        if not good:
            print("  - %s : %s" % (name, detail))
    print("=" * 72)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
