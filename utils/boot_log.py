#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动期标准流兜底 + 崩溃日志落盘（纯标准库，不依赖 Qt）。

为什么需要它
------------
PyInstaller 以 ``console=False``（windowed 模式）打包时，bootloader 不分配控制台，
于是解释器里的 ``sys.stdout`` / ``sys.stderr`` 均为 ``None``：

1. 任何 ``print(...)`` 都会抛 ``AttributeError: 'NoneType' object has no attribute
   'write'`` —— 常常把**真正的**异常掩盖掉（在 ``except`` 块里再抛一次）；
2. 未捕获异常时 bootloader 想打印 traceback 却找不到可写的流，用户最终只看到
   一句毫无信息量的 ``Failed to obtain/convert traceback!``。

本模块供 ``viewer.py`` 在**导入任何第三方库之前**调用：

* :func:`install_safe_stdio` —— 把为 None 的标准流重定向到日志文件（之后全项目
  的 ``print`` 都安全，且不会弹黑窗）；
* :func:`install_excepthook` —— 安装落盘型 excepthook，把 traceback 写进日志文件；
  它会继续调用原有的 excepthook，因此主程序的 GUI 崩溃对话框依然生效。

两点约束：

* 依赖 PyQt6 的 GUI 崩溃对话框由 ``gui/crash_dialog.py`` 另行接管（见
  :func:`log_exception`，那里也会落盘），本模块只保证"任何阶段都留得下证据"；
* 日志写入一律**直接开文件**，绝不走 ``print`` —— 缩略图子进程的 stdout 是
  JSON 协议通道，往里写任何东西都会破坏协议。
"""

import os
import sys
import time
import traceback

# 日志目录名（用户级，避免 Program Files 无写权限）
LOG_DIR_NAME = ".lake_view"
LOG_FILE_NAME = "lakeview.log"

# 单个日志文件最大字节数（超过则轮转为 .1，避免无限增长）
_MAX_LOG_BYTES = 2 * 1024 * 1024


def log_dir() -> str:
    """返回日志目录（优先环境变量覆盖，其次 ~/.lake_view/logs）。"""
    override = os.environ.get("LAKEVIEW_LOG_DIR")
    if override:
        return override
    try:
        home = os.path.expanduser("~")
        if home and home != "~":
            return os.path.join(home, LOG_DIR_NAME, "logs")
    except Exception:
        pass
    return os.path.join(os.getcwd(), LOG_DIR_NAME + "_logs")


def log_path() -> str:
    """返回日志文件绝对路径。"""
    return os.path.join(log_dir(), LOG_FILE_NAME)


def _open_log():
    """以追加模式打开日志文件；失败返回 None。"""
    directory = log_dir()
    try:
        os.makedirs(directory, exist_ok=True)
    except Exception:
        pass
    try:
        path = log_path()
        # 超限则轮转一次（保留上一份为 .1）
        try:
            if os.path.exists(path) and os.path.getsize(path) > _MAX_LOG_BYTES:
                os.replace(path, path + ".1")
        except Exception:
            pass
        return open(path, "a", encoding="utf-8", errors="replace")
    except Exception:
        return None


def write_log(text: str) -> bool:
    """把文本追加写入日志文件。

    直接写文件、绝不 print —— 避免污染缩略图子进程的 JSON 协议通道。

    Args:
        text: 要写入的文本。

    Returns:
        bool: 是否写入成功。
    """
    handle = _open_log()
    if handle is None:
        return False
    try:
        handle.write(text)
        if not text.endswith("\n"):
            handle.write("\n")
        handle.flush()
        return True
    except Exception:
        return False
    finally:
        try:
            handle.close()
        except Exception:
            pass


def log_exception(exc_type, exc_value, exc_tb, prefix: str = "未捕获异常") -> bool:
    """把一个异常及其 traceback 落盘（供 GUI 崩溃处理器复用）。"""
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        return write_log("\n===== [%s] %s =====\n%s" % (stamp, prefix, text))
    except Exception:
        return False


def install_safe_stdio():
    """把为 None 的 ``sys.stdout`` / ``sys.stderr`` 重定向到日志文件。

    已经是有效流的（控制台 / 管道）**保持原样**，绝不替换 —— 缩略图子进程的
    stdout 是协议通道，替换会直接破坏通信。

    Returns:
        list: 被替换的标准流名称列表（为空表示无需处理）。
    """
    replaced = []
    for name in ("stdout", "stderr"):
        if getattr(sys, name, None) is not None:
            continue
        handle = _open_log()
        if handle is None:
            # 连日志文件都打不开：退到 devnull，至少不让 print 抛异常
            try:
                handle = open(os.devnull, "w", encoding="utf-8")
            except Exception:
                continue
        try:
            setattr(sys, name, handle)
            replaced.append(name)
        except Exception:
            try:
                handle.close()
            except Exception:
                pass
    return replaced


def install_excepthook():
    """安装落盘型 excepthook（不依赖 Qt，可在导入 Qt 之前调用）。

    捕获到异常时：先把 traceback 写进日志文件，再转交原有 excepthook
    （主程序路径下它已被 ``gui/crash_dialog.install_crash_handler`` 替换为
    GUI 崩溃对话框；替换前的默认实现则会写到已被重定向的 stderr，同样留痕）。

    Returns:
        bool: 是否成功安装。
    """
    if getattr(sys, "_lakeview_excepthook_installed", False):
        return True
    try:
        previous = sys.excepthook
    except Exception:
        previous = None

    def _lakeview_excepthook(exc_type, exc_value, exc_tb):
        try:
            log_exception(exc_type, exc_value, exc_tb, prefix="未捕获异常（启动期处理器）")
        except Exception:
            pass
        try:
            if previous is not None:
                previous(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    try:
        sys.excepthook = _lakeview_excepthook
        sys._lakeview_excepthook_installed = True
        return True
    except Exception:
        return False


def install_thread_excepthook():
    """为子线程安装落盘型异常处理器（线程崩溃不至于无声消失）。"""
    try:
        import threading
    except Exception:
        return False
    if getattr(threading, "_lakeview_excepthook_installed", False):
        return True
    try:
        previous = threading.excepthook
    except Exception:
        previous = None

    def _lakeview_thread_excepthook(args):
        try:
            log_exception(args.exc_type, args.exc_value, args.exc_tb,
                          prefix="子线程未捕获异常")
        except Exception:
            pass
        try:
            if previous is not None:
                previous(args)
        except Exception:
            pass

    try:
        threading.excepthook = _lakeview_thread_excepthook
        threading._lakeview_excepthook_installed = True
        return True
    except Exception:
        return False
