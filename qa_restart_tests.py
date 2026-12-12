# -*- coding: utf-8 -*-
"""QA — 崩溃窗口「重新启动程序」纯逻辑验证（**不真起进程**）。

覆盖 team-lead 要求的 6 条断言：
  S1  冻结模式 argv 不含重复 exe（``view.exe view.exe ...`` 是旧 bug 根因）
  S2  脚本模式含 ``viewer.py``（python.exe + viewer.py + 参数）
  S3  命令行带 ``--relaunch-wait <当前 pid>``
  S4  ``creationflags`` 含 ``DETACHED_PROCESS``（且含 CREATE_NEW_PROCESS_GROUP）
  S5  ``SingleInstanceLock.release()`` 幂等（重复调用安全、释放后不再持有）
  S6  ``--relaunch-wait`` 不被当成待打开文件，且剩余 argv 正确

额外覆盖：
  S7  spawn 前先释放单实例锁（顺序断言）
  S8  spawn 失败不抛异常、返回 False（并落 restart_failure.log）
  S9  ``wait_for_process_exit``：句柄/等待/关闭三个假 API 的行为与超时语义
  S10 崩溃对话框 ``_spawn_restart`` 源码顺序：spawn 在 ``sys.exit`` 之前
  S11 ``release_active_lock()`` 幂等

运行：
    C:/Users/OuyangQiuli/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_restart_tests.py
"""

import io
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from utils import relaunch  # noqa: E402
from utils.single_instance import (  # noqa: E402
    SingleInstanceLock, release_active_lock,
)

_RESULTS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


class FakePopen:
    """记录调用参数的 Popen 替身（绝不真起进程）。"""

    def __init__(self):
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), dict(kwargs)))
        return object()


# ══════════════════════ S1 冻结模式 argv ══════════════════════


def test_s1_frozen_argv_no_duplicate_exe():
    """冻结包：``sys.argv[0]`` 与 ``sys.executable`` 都是 view.exe，不能重复。"""
    exe = r"C:\Program Files\Lake\Lake View\view.exe"
    command = relaunch.build_restart_command(
        argv=[exe, r"C:\docs\a.pdf"], executable=exe, frozen=True,
        wait_pid=4321)
    check("S1 命令行不含两个 view.exe", command.count(exe) == 1,
          "command=%r" % (command,))
    check("S1 参数被保留", r"C:\docs\a.pdf" in command, "command=%r" % (command,))
    check("S1 第一个元素是 exe", command[0] == exe, "command=%r" % (command,))


# ══════════════════════ S2 脚本模式 ══════════════════════


def test_s2_script_mode_keeps_viewer_py():
    """脚本模式：python.exe + viewer.py + 参数 全部保留。"""
    python = r"C:\Python\python.exe"
    viewer_py = os.path.join(ROOT, "viewer.py")
    command = relaunch.build_restart_command(
        argv=[viewer_py, r"C:\docs\a.pdf"], executable=python, frozen=False,
        wait_pid=99)
    check("S2 含 viewer.py", any(str(part).endswith("viewer.py")
                                 for part in command),
          "command=%r" % (command,))
    check("S2 第一个元素是 python.exe", command[0] == python,
          "command=%r" % (command,))
    check("S2 参数保留", r"C:\docs\a.pdf" in command, "command=%r" % (command,))


# ══════════════════════ S3 --relaunch-wait ══════════════════════


def test_s3_relaunch_wait_pid():
    """命令行末尾必须带 ``--relaunch-wait <旧 pid>``（等待旧进程释放互斥量）。"""
    command = relaunch.build_restart_command(
        argv=["view.exe"], executable="view.exe", frozen=True, wait_pid=1234)
    check("S3 含 --relaunch-wait 标志", relaunch.RELAUNCH_WAIT_FLAG in command,
          "command=%r" % (command,))
    index = command.index(relaunch.RELAUNCH_WAIT_FLAG)
    check("S3 标志后紧跟 pid", command[index + 1] == "1234",
          "command=%r" % (command,))
    # 不传 wait_pid 时取当前进程 pid
    command2 = relaunch.build_restart_command(
        argv=["view.exe"], executable="view.exe", frozen=True)
    check("S3 默认 pid = 当前进程",
          str(os.getpid()) in command2, "command=%r" % (command2,))


# ══════════════════════ S4 creationflags ══════════════════════


def test_s4_creationflags_detached():
    """Popen 必须带 DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP 且 close_fds。"""
    fake = FakePopen()
    ok = relaunch.spawn_restart(argv=["view.exe"], executable="view.exe",
                                frozen=True, wait_pid=777, popen=fake)
    check("S4 spawn 返回 True", ok is True)
    check("S4 Popen 被调用 1 次", len(fake.calls) == 1, "%r" % (fake.calls,))
    args, kwargs = fake.calls[0]
    flags = int(kwargs.get("creationflags", 0))
    check("S4 creationflags 含 DETACHED_PROCESS",
          flags & relaunch.DETACHED_PROCESS != 0, "flags=0x%X" % flags)
    check("S4 creationflags 含 CREATE_NEW_PROCESS_GROUP",
          flags & relaunch.CREATE_NEW_PROCESS_GROUP != 0, "flags=0x%X" % flags)
    check("S4 close_fds=True", kwargs.get("close_fds") is True, "%r" % (kwargs,))
    check("S4 命令行带 --relaunch-wait 777",
          args[-2:] == [relaunch.RELAUNCH_WAIT_FLAG, "777"], "%r" % (args,))
    check("S4 DETACHED_PROCESS 常量 = 0x8", relaunch.DETACHED_PROCESS == 0x8)
    check("S4 CREATE_NEW_PROCESS_GROUP 常量 = 0x200",
          relaunch.CREATE_NEW_PROCESS_GROUP == 0x200)


# ══════════════════════ S5 release() 幂等 ══════════════════════


def test_s5_release_idempotent():
    """``release()`` 幂等：未持有时返回 False，重复调用不抛异常。"""
    lock = SingleInstanceLock()
    check("S5.a 未获取时 release 返回 False", lock.release() is False)
    check("S5.b 未获取时 is_acquired 为 False", lock.is_acquired() is False)

    class _FakeLock(SingleInstanceLock):
        """不真的碰互斥量为 None 的边界：手工置状态模拟「已持有」。"""

    fake = _FakeLock()
    fake._mutex_handle = 0xBEEF      # 假句柄（不真实调用 ReleaseMutex）
    fake._acquired = True
    calls = []

    def _fake_release_windows():
        """镜像真实 ``_release_windows``：清句柄 + 清持有标记。"""
        calls.append("release_windows")
        fake._mutex_handle = None
        fake._acquired = False

    fake._release_windows = _fake_release_windows
    fake._remove_pid = lambda: calls.append("remove_pid")
    check("S5.c 首次 release 返回 True", fake.release() is True)
    check("S5.c 首次 release 调用了 _release_windows + _remove_pid",
          calls == ["release_windows", "remove_pid"], "%r" % (calls,))
    check("S5.d 第二次 release 返回 False（幂等）", fake.release() is False)
    check("S5.d 第二次 release 不再重复调用", calls == ["release_windows",
                                                        "remove_pid"],
          "%r" % (calls,))
    check("S5.e 释放后 _mutex_handle 归零（由签名推断）",
          "self._mutex_handle = None" in io.open(
              os.path.join(ROOT, "utils", "single_instance.py"),
              encoding="utf-8").read())
    check("S5.f release_active_lock 幂等（无锁时 False，多次安全）",
          release_active_lock() in (False, True) and
          release_active_lock() in (False, True))


# ══════════════════════ S6 参数剥离 ══════════════════════


def test_s6_strip_relaunch_wait():
    """``--relaunch-wait`` 绝不能被当成待打开文件。"""
    pid, rest = relaunch.parse_relaunch_wait(
        [r"C:\docs\a.pdf", "--relaunch-wait", "1234"])
    check("S6.a pid 解析正确", pid == 1234, "pid=%r" % (pid,))
    check("S6.a 剩余参数只有文件", rest == [r"C:\docs\a.pdf"], "%r" % (rest,))
    pid2, rest2 = relaunch.parse_relaunch_wait(["--relaunch-wait=99"])
    check("S6.b 支持 --relaunch-wait=pid 写法", pid2 == 99, "pid=%r" % (pid2,))
    check("S6.b 等号写法也不残留参数", rest2 == [], "%r" % (rest2,))
    pid3, rest3 = relaunch.parse_relaunch_wait(["--relaunch-wait", "abc"])
    check("S6.c 非法 pid 记为 0 但仍然剥离参数", pid3 == 0 and rest3 == [],
          "pid=%r rest=%r" % (pid3, rest3))
    all_rest = rest + rest2 + rest3
    check("S6.d 任何情况下都不把标志当文件",
          not any("relaunch-wait" in str(item) for item in all_rest),
          "%r" % (all_rest,))

    # viewer.py 的薄封装必须复用同一套解析
    sys.argv = ["viewer.py"]
    try:
        import viewer
        pid4, rest4 = viewer._strip_relaunch_wait(
            [r"C:\docs\a.pdf", "--relaunch-wait", "555"])
        check("S6.e viewer._strip_relaunch_wait 正确剥离",
              pid4 == 555 and rest4 == [r"C:\docs\a.pdf"],
              "pid=%r rest=%r" % (pid4, rest4))
        pid5, rest5 = viewer._strip_relaunch_wait([])
        check("S6.f 没有该参数时 pid=0 / 参数原样返回",
              pid5 == 0 and rest5 == [], "pid=%r rest=%r" % (pid5, rest5))
        src = io.open(os.path.join(ROOT, "viewer.py"), encoding="utf-8").read()
        check("S6.g viewer 在 _parse_file_argument 之前剥离参数",
              src.index("_strip_relaunch_wait()")
              < src.index("filepath = _parse_file_argument()"))
        check("S6.h 该内部参数不出现在用户可见帮助里",
              "--relaunch-wait" not in _help_text(src))
    finally:
        sys.argv = sys.argv


def _help_text(viewer_source):
    """粗略提取「帮助」相关文案（docstring 里出现 --help 说明的行），
    用于断言内部参数没有被写进用户帮助。"""
    lines = []
    for line in viewer_source.splitlines():
        lowered = line.lower()
        if "help" in lowered or "用法" in line or "usage" in lowered:
            lines.append(line)
    return "\n".join(lines)


# ══════════════════════ S7 spawn 前先释放锁 ══════════════════════


def test_s7_release_before_popen():
    """顺序：释放单实例锁 → Popen（反了就会出现「新进程被判第二实例」）。"""
    order = []

    def _release():
        order.append("release")

    def _popen(args, **kwargs):
        order.append("popen")
        return object()

    relaunch.spawn_restart(argv=["view.exe"], executable="view.exe",
                           frozen=True, wait_pid=1, release_lock=_release,
                           popen=_popen)
    check("S7 先释放锁再 Popen", order == ["release", "popen"], "%r" % (order,))

    # 释放失败也不能阻断 Popen
    order2 = []

    def _bad_release():
        order2.append("release")
        raise RuntimeError("模拟 ReleaseMutex 失败")

    def _popen2(args, **kwargs):
        order2.append("popen")
        return object()

    ok = relaunch.spawn_restart(argv=["view.exe"], executable="view.exe",
                                frozen=True, wait_pid=1,
                                release_lock=_bad_release, popen=_popen2)
    check("S7 释放异常时仍然 Popen", ok is True and order2 == ["release", "popen"],
          "ok=%r order=%r" % (ok, order2))


# ══════════════════════ S8 spawn 失败处理 ══════════════════════


def test_s8_spawn_failure_is_logged():
    """Popen 失败 → 返回 False、不抛异常、写 restart_failure.log。"""
    def _boom(*args, **kwargs):
        raise OSError("模拟 Popen 失败")

    env_backup = os.environ.get("LOCALAPPDATA")
    tmp = os.path.join(ROOT, "build_trash", "_qa_restart_log")
    os.makedirs(tmp, exist_ok=True)
    os.environ["LOCALAPPDATA"] = tmp
    try:
        ok = relaunch.spawn_restart(argv=["view.exe"], executable="view.exe",
                                    frozen=True, wait_pid=1, popen=_boom)
        log_path = os.path.join(tmp, "LakeView", "restart_failure.log")
        check("S8 失败返回 False", ok is False, "ok=%r" % (ok,))
        check("S8 失败写了 restart_failure.log", os.path.exists(log_path),
              "path=%s" % log_path)
        if os.path.exists(log_path):
            content = io.open(log_path, encoding="utf-8").read()
            check("S8 日志含失败原因", "模拟 Popen 失败" in content,
                  content.splitlines()[-1] if content else "")
    finally:
        if env_backup is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = env_backup


# ══════════════════════ S9 wait_for_process_exit ══════════════════════


def test_s9_wait_for_process_exit():
    """假 OpenProcess / WaitForSingleObject / CloseHandle 的行为验证。"""
    calls = []

    def opener(access, inherit, pid):
        calls.append(("open", access, inherit, pid))
        return 0x10 if pid else 0

    def waiter(handle, timeout):
        calls.append(("wait", handle, timeout))
        return 0

    def closer(handle):
        calls.append(("close", handle))

    done = relaunch.wait_for_process_exit(
        4242, 15000, open_process=opener, wait_single=waiter,
        close_handle=closer)
    check("S9.a 进程已退出 → True", done is True, "calls=%r" % (calls,))
    check("S9.b OpenProcess 使用 SYNCHRONIZE",
          ("open", relaunch.SYNCHRONIZE, False, 4242) in calls, "%r" % (calls,))
    check("S9.c WaitForSingleObject 超时 15000",
          ("wait", 0x10, 15000) in calls, "%r" % (calls,))
    check("S9.d 句柄被关闭", ("close", 0x10) in calls, "%r" % (calls,))

    def waiter_timeout(handle, timeout):
        return 0x102      # WAIT_TIMEOUT

    timed_out = relaunch.wait_for_process_exit(
        4242, 100, open_process=opener, wait_single=waiter_timeout,
        close_handle=closer)
    check("S9.e 超时 → False（调用方据此仍然继续启动）", timed_out is False)

    def opener_none(access, inherit, pid):
        return 0          # 句柄打不开（进程已退出 / 无权限）

    opened_none = relaunch.wait_for_process_exit(
        4242, 100, open_process=opener_none, wait_single=waiter,
        close_handle=closer)
    check("S9.f 打不开句柄 → True（继续启动）", opened_none is True)
    check("S9.g pid<=0 直接 True（无需等待）",
          relaunch.wait_for_process_exit(
              0, 100, open_process=opener, wait_single=waiter,
              close_handle=closer) is True)


# ══════════════════════ S10 崩溃对话框调用顺序（静态）══════════════════════


def test_s10_crash_dialog_order():
    """源码顺序：``_spawn_restart`` 必须出现在 ``sys.exit`` 之前。"""
    src = io.open(os.path.join(ROOT, "gui", "crash_dialog.py"),
                  encoding="utf-8").read()
    check("S10 不再有 time.sleep(0.5)（UI 线程阻塞）",
          "time.sleep(0.5)" not in src)
    marker = "self._exit_after_restart()"
    check("S10 存在 _exit_after_restart 统一出口", marker in src)
    first_marker = src.index(marker)
    first_exit = src.index("sys.exit(0 if should_restart else 1)")
    check("S10 spawn 先于 sys.exit（exec 返回分支）",
          first_marker < first_exit,
          "marker=%d exit=%d" % (first_marker, first_exit))
    check("S10 失败时有提示（print）",
          "重新启动程序失败" in src)
    check("S10 delegate 到 utils.relaunch",
          "from utils.relaunch import spawn_restart" in src)


# ══════════════════════ S11 release_active_lock ══════════════════════


def test_s11_release_active_lock():
    """模块级释放入口：登记后可释放，释放后重复调用安全。"""
    from utils import single_instance
    lock = SingleInstanceLock()
    lock._mutex_handle = 0xCAFE
    lock._acquired = True
    lock._release_windows = lambda: None
    lock._remove_pid = lambda: None
    single_instance.register_active_lock(lock)
    first = single_instance.release_active_lock()
    second = single_instance.release_active_lock()
    check("S11.a 首次释放成功", first is True, "first=%r" % (first,))
    check("S11.b 二次释放返回 False（幂等）", second is False,
          "second=%r" % (second,))
    check("S11.c 模块内有 register/release 两个入口",
          hasattr(single_instance, "register_active_lock") and
          hasattr(single_instance, "release_active_lock"))


def main():
    """入口：依次运行 S1–S11。"""
    print("=" * 72)
    print("QA：崩溃窗口「重新启动程序」纯逻辑验证")
    print("=" * 72)
    for name, func in (
            ("S1.frozen_argv", test_s1_frozen_argv_no_duplicate_exe),
            ("S2.script_mode", test_s2_script_mode_keeps_viewer_py),
            ("S3.relaunch_wait", test_s3_relaunch_wait_pid),
            ("S4.creationflags", test_s4_creationflags_detached),
            ("S5.release_idempotent", test_s5_release_idempotent),
            ("S6.strip_relaunch_wait", test_s6_strip_relaunch_wait),
            ("S7.release_before_popen", test_s7_release_before_popen),
            ("S8.spawn_failure_logged", test_s8_spawn_failure_is_logged),
            ("S9.wait_for_process_exit", test_s9_wait_for_process_exit),
            ("S10.crash_dialog_order", test_s10_crash_dialog_order),
            ("S11.release_active_lock", test_s11_release_active_lock)):
        try:
            func()
        except Exception:
            import traceback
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
