#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""崩溃对话框「重新启动程序」的启动逻辑（纯标准库，无 Qt 依赖）。

为什么单独成模块
----------------
重启涉及三个容易踩坑的细节，集中在这里才能被纯逻辑测试覆盖（不真起进程）：

1. **冻结包不能把 exe 自己当参数**：PyInstaller 下 ``sys.executable`` 已经是
   ``view.exe``，而 ``sys.argv[0]`` **也是** ``view.exe``。直接
   ``Popen([sys.executable] + sys.argv)`` 会得到 ``view.exe view.exe ...``，
   多出来的 ``view.exe`` 被 ``viewer._parse_file_argument`` 当成待打开文件，
   ``.exe`` 不在支持列表 → 新进程 ``sys.exit(1)`` 立刻退出（看起来「重启无效」）。
2. **旧进程还活着**：``sys.exit`` 尚未完成、单实例互斥量仍被旧进程持有，
   新进程会被判成第二实例，把路径转发给即将死亡的旧进程后自己退出。
   解法是 spawn 前先 ``release()`` 单实例锁，并给新进程传
   ``--relaunch-wait <旧 pid>``，让它在单实例检查**之前**等旧进程退出。
3. **不能让新进程继承父进程的句柄 / 被父进程拖死**：用
   ``DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`` + ``close_fds=True``。

注意：``--relaunch-wait`` 是内部参数，**不出现在任何用户可见帮助里**，
也不会被当成待打开文件（见 :func:`parse_relaunch_wait`）。
"""

from __future__ import annotations

import os
import subprocess
import sys
import traceback
from typing import Any, Callable, List, Optional, Sequence, Tuple

__all__ = [
    "RELAUNCH_WAIT_FLAG",
    "RELAUNCH_WAIT_TIMEOUT_MS",
    "DETACHED_PROCESS",
    "CREATE_NEW_PROCESS_GROUP",
    "SYNCHRONIZE",
    "parse_relaunch_wait",
    "build_restart_command",
    "spawn_restart",
    "wait_for_process_exit",
]

# 内部参数：新进程在单实例检查前等待旧进程退出（值为旧进程 PID）
RELAUNCH_WAIT_FLAG = "--relaunch-wait"
# 等待上限：超时也继续启动（绝不能把用户卡在"什么都没发生"的状态）
RELAUNCH_WAIT_TIMEOUT_MS = 15000

# 进程创建标志（Windows）。优先取 subprocess 里的同名常量，取不到用字面量。
DETACHED_PROCESS = int(getattr(subprocess, "DETACHED_PROCESS", 0x00000008))
CREATE_NEW_PROCESS_GROUP = int(
    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
# OpenProcess 需要的访问权限：只等退出，不需要读内存
SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000


def _to_int(value: Any, default: int = 0) -> int:
    """把任意值安全转成 int（失败返回 default）。"""
    try:
        return int(str(value).strip().strip('"'))
    except (TypeError, ValueError):
        return default


def parse_relaunch_wait(argv: Sequence[Any]) -> Tuple[int, List[str]]:
    """从参数列表里剥离内部参数 ``--relaunch-wait <pid>``。

    支持两种写法：``--relaunch-wait 1234`` 与 ``--relaunch-wait=1234``。
    无论 PID 是否合法，该参数都**必须被剥离**——它绝不能落到
    ``_parse_file_argument`` 手里被当作待打开文件。

    Args:
        argv: 原始参数列表（**不含** argv[0]）；``None`` 视为空。

    Returns:
        ``(pid, 剩余参数)``。``pid`` 为 0 表示没有该参数或值非法。
    """
    pid = 0
    rest: List[str] = []
    items = list(argv or [])
    index = 0
    while index < len(items):
        raw = items[index]
        text = str(raw).strip().strip('"')
        lowered = text.lower()
        if lowered == RELAUNCH_WAIT_FLAG:
            # "--relaunch-wait <pid>"：连同下一个参数一起消费
            if index + 1 < len(items):
                pid = _to_int(items[index + 1])
                index += 2
                continue
            index += 1
            continue
        if lowered.startswith(RELAUNCH_WAIT_FLAG + "="):
            pid = _to_int(text.split("=", 1)[1])
            index += 1
            continue
        rest.append(raw)
        index += 1
    return (max(pid, 0), rest)


def build_restart_command(argv: Optional[Sequence[Any]] = None,
                          executable: Optional[str] = None,
                          frozen: Optional[bool] = None,
                          wait_pid: Optional[int] = None) -> List[str]:
    """构造重启命令行。

    规则：
        * 冻结包（PyInstaller）：``[exe] + argv[1:]``（去掉重复的 exe 自身）；
        * 脚本模式：``[python.exe] + argv``（即保留 ``viewer.py``）；
        * 末尾追加 ``--relaunch-wait <pid>``，让新进程等旧进程退出。

    Args:
        argv: 原始 ``sys.argv``（含 argv[0]）；None 时取 ``sys.argv``。
        executable: 解释器 / exe 路径；None 时取 ``sys.executable``。
        frozen: 是否冻结包；None 时取 ``sys.frozen``。
        wait_pid: 需等待退出的旧进程 PID；None 时取 ``os.getpid()``。

    Returns:
        list[str]: 可直接交给 ``subprocess.Popen`` 的参数列表。
    """
    exe = executable or sys.executable
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    args = list(sys.argv if argv is None else argv)

    if is_frozen:
        # argv[0] 就是 exe 自身：再传一遍会被当成待打开文件（.exe 不被支持）
        args = args[1:]
    command = [str(exe)] + [str(item) for item in args]

    pid = os.getpid() if wait_pid is None else int(wait_pid)
    if pid > 0:
        command.extend([RELAUNCH_WAIT_FLAG, str(pid)])
    return command


def _log_restart_failure(command: Sequence[str], exc: BaseException) -> None:
    """记录重启失败（控制台 + 尽力写崩溃日志目录），绝不二次抛出。"""
    try:
        print("重启失败: %r (命令: %s)" % (exc, " ".join(command)))
    except Exception:
        pass
    try:
        from datetime import datetime
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
        log_dir = os.path.join(base, "LakeView")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "restart_failure.log")
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write("[%s] 命令: %s\n%s\n%s\n"
                         % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            " ".join(str(part) for part in command),
                            "".join(traceback.format_exception_only(
                                type(exc), exc)),
                            traceback.format_exc()))
    except Exception:
        pass


def spawn_restart(argv: Optional[Sequence[Any]] = None,
                  executable: Optional[str] = None,
                  frozen: Optional[bool] = None,
                  wait_pid: Optional[int] = None,
                  release_lock: Optional[Callable[[], Any]] = None,
                  popen: Optional[Callable[..., Any]] = None) -> bool:
    """以与当前进程相同的参数启动新实例（调用方随后应立即退出）。

    执行顺序（顺序本身是修复的一部分）：
        1. 构造命令行（冻结模式去掉重复 exe，末尾带 ``--relaunch-wait``）；
        2. **先释放单实例锁**——否则新进程会被判定为第二实例并立刻退出；
        3. ``Popen(..., DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP, close_fds=True)``；
        4. 失败时打印 + 写 ``restart_failure.log`` 并返回 False（绝不抛异常）。

    Args:
        argv: 原始 ``sys.argv``；None 取 ``sys.argv``。
        executable: 解释器 / exe 路径；None 取 ``sys.executable``。
        frozen: 是否冻结包；None 取 ``sys.frozen``。
        wait_pid: 需要等待退出的旧进程 PID；None 取 ``os.getpid()``。
        release_lock: 释放单实例锁的可调用对象（None 表示无需释放）。
        popen: 进程创建函数（测试注入替身）；None 取 ``subprocess.Popen``。

    Returns:
        bool: 是否成功拉起新进程。
    """
    command = build_restart_command(argv=argv, executable=executable,
                                    frozen=frozen, wait_pid=wait_pid)
    if release_lock is not None:
        try:
            release_lock()
        except Exception as exc:  # noqa: BLE001 - 释放失败不阻断重启
            print("重启前释放单实例锁失败: %r" % (exc,))

    create = popen or subprocess.Popen
    kwargs = {"close_fds": True}
    if sys.platform == "win32":
        # 独立进程组 + 与当前进程完全脱离：旧进程退出不会带走新进程
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        create(command, **kwargs)
        return True
    except Exception as exc:  # noqa: BLE001 - 重启失败只记录，不再抛
        _log_restart_failure(command, exc)
        return False


def wait_for_process_exit(pid: int, timeout_ms: int = RELAUNCH_WAIT_TIMEOUT_MS,
                          open_process: Optional[Callable[..., Any]] = None,
                          wait_single: Optional[Callable[..., Any]] = None,
                          close_handle: Optional[Callable[..., Any]] = None) -> bool:
    """等待指定 PID 的进程退出（最多 ``timeout_ms`` 毫秒）。

    Args:
        pid: 目标进程 PID；<=0 视为「无需等待」并直接返回 True。
        timeout_ms: 等待上限；超时返回 False（调用方仍应继续启动）。
        open_process: ``OpenProcess`` 替身（测试注入）；None 用 kernel32。
        wait_single: ``WaitForSingleObject`` 替身；None 用 kernel32。
        close_handle: ``CloseHandle`` 替身；None 用 kernel32。

    Returns:
        bool: True 表示进程已退出（或本来就不存在）；False 表示超时 / 无法等待。
        任何异常都返回 False —— 「等不到」不应阻断启动。
    """
    if pid is None or int(pid) <= 0:
        return True
    if sys.platform != "win32":
        return True

    kernel32 = None
    if open_process is None or wait_single is None or close_handle is None:
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
        except Exception:
            return False
    opener = open_process or kernel32.OpenProcess
    waiter = wait_single or kernel32.WaitForSingleObject
    closer = close_handle or kernel32.CloseHandle

    handle = 0
    try:
        handle = opener(SYNCHRONIZE, False, int(pid))
    except Exception:
        return False
    if not handle:
        # 打不开句柄通常意味着进程已经退出（或无权限）——直接继续启动
        return True
    try:
        code = waiter(handle, int(timeout_ms))
        return int(code) == _WAIT_OBJECT_0
    except Exception:
        return False
    finally:
        try:
            closer(handle)
        except Exception:
            pass
