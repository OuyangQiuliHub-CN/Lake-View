#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
单例锁与单实例 IPC 模块

两部分职责：

1. ``SingleInstanceLock`` —— 基于 Windows 互斥量(Mutex)的跨进程准入闸门。
   由操作系统内核保证同一时刻只有一个进程能取得"主实例"身份，因此本模块
   **不使用** "IPC 通道上是否有服务端在线" 作为身份判据，只把它当作
   主实例就绪后的数据通道。

2. 单实例 IPC —— 基于 Qt 的 ``QLocalServer`` / ``QLocalSocket``
   （Windows 下即命名管道）实现的本机通道，用于把后续实例收到的 PDF 路径
   交给主实例打开为新标签页。

时序设计（互斥量优先，IPC 其后）：

* 进程启动 → 先取互斥量。取到 = 主实例（内核级独占，不存在两个进程同时
  取到的竞态），随后在 QApplication 就绪后 ``listen()`` 成为 IPC 服务端。
* 没取到 = 从实例。它**永远不会**尝试成为服务端，只负责把文件路径发给
  主实例，拿到回执后立即退出。
* 主实例"已持有互斥量但尚未 listen()"之间存在一个短暂窗口，从实例通过
  带超时的连接重试覆盖该窗口，而不是直接判定"没有主实例"。

传输协议：

* 一行为一条 UTF-8 JSON 消息：``{"path": "C:\\\\a.pdf"}\\n``
* 服务端每解析出一条完整消息就回写一个 ACK：``{"ok": true}\\n``
* 从实例必须收到 ACK 才退出，避免数据还留在管道缓冲里进程就已经结束。
"""

import functools
import json
import os
import sys
import time

# QtNetwork 仅用于 IPC 通道。这里做容错导入：即使 QtNetwork 不可用，
# 互斥量单实例锁依然可以工作（程序仍能跑，只是无法接收后续实例的文件）。
try:
    # 绑定与信号机制统一从 qt_binding 取（断开 utils → gui 的反向依赖）；
    # pyqtSignal 是由 qt_binding 导出的别名，PySide6 下等价于 Signal。
    from utils.qt_binding import (BACKEND, pyqtSignal, qt_core as _qc,
                                  qt_network as _qn, qt_widgets as _qw)
    QCoreApplication = _qc.QCoreApplication
    QObject = _qc.QObject
    QTimer = _qc.QTimer
    QLocalServer = _qn.QLocalServer
    QLocalSocket = _qn.QLocalSocket

    QT_IPC_AVAILABLE = True
except Exception as _qt_import_error:  # pragma: no cover - 仅在 QtNetwork 缺失时触发
    QT_IPC_AVAILABLE = False
    QT_IPC_IMPORT_ERROR = _qt_import_error
    QCoreApplication = None
    QObject = object
    QTimer = None
    QLocalServer = None
    QLocalSocket = None

    def pyqtSignal(*_args, **_kwargs):  # type: ignore[misc]
        """Qt 不可用时的占位实现，保持模块可导入。"""
        return None


# IPC 通道名。与互斥量名一样需要按产品区分，避免和同作者的其它工具串台。
IPC_SERVER_NAME = "LakeView_IPC_v1"

# 从实例把文件交给主实例的整轮超时（含连接重试与等待回执）
IPC_TIMEOUT_MS = 5000
# 单次连接尝试的等待时长；失败后短暂休眠再重试，覆盖主实例 listen() 之前的窗口
IPC_CONNECT_WAIT_MS = 500
IPC_RETRY_INTERVAL_MS = 100

IPC_ACK_MESSAGE = b'{"ok": true}\n'

# 进程内「当前生效的单例锁」引用。
# 崩溃对话框需要在拉起新实例之前主动释放互斥量（否则新进程会被判定为第二实例
# 并立刻退出，表现为「重新启动程序」无效）。锁对象住在 viewer.py 里，
# 崩溃对话框不该反过来 import viewer（冻结包里是 __main__），因此在这里登记。
_active_lock = None


class SingleInstanceLock:
    """单例锁 - 确保只有一个程序实例运行"""

    MUTEX_NAME = "LakeView_SingleInstance_Mutex_v1"
    PID_FILE = "lake_view.pid"

    def __init__(self, mutex_name: str = None):
        self._mutex_handle = None
        self._acquired = False
        self._pid_file_path = None
        if mutex_name:
            self.MUTEX_NAME = mutex_name

    def _get_pid_file_path(self) -> str:
        """获取 PID 文件路径"""
        base_dir = os.environ.get('APPDATA', os.path.expanduser('~'))
        cache_dir = os.path.join(base_dir, "LakeView")
        if not os.path.exists(cache_dir):
            os.makedirs(cache_dir, exist_ok=True)
        return os.path.join(cache_dir, self.PID_FILE)

    def _save_pid(self):
        """保存当前进程 PID"""
        try:
            self._pid_file_path = self._get_pid_file_path()
            with open(self._pid_file_path, 'w') as f:
                json.dump({"pid": os.getpid(), "timestamp": time.time()}, f)
        except Exception:
            pass

    def _remove_pid(self):
        """删除 PID 文件（进程退出时清理，避免留下过期文件干扰失效检测）"""
        try:
            pid_file = self._pid_file_path or self._get_pid_file_path()
            if os.path.exists(pid_file):
                os.remove(pid_file)
        except Exception:
            pass
        finally:
            self._pid_file_path = None

    def _get_existing_pid(self) -> int:
        """获取已有进程的 PID"""
        try:
            pid_file = self._get_pid_file_path()
            if os.path.exists(pid_file):
                # 检查文件是否过期（超过30分钟）
                file_mtime = os.path.getmtime(pid_file)
                if time.time() - file_mtime > 1800:
                    # 过期了，删除并返回0
                    os.remove(pid_file)
                    return 0
                with open(pid_file, 'r') as f:
                    data = json.load(f)
                    return data.get("pid", 0)
        except Exception:
            pass
        return 0

    def _is_process_running(self, pid: int) -> bool:
        """检查进程是否在运行"""
        if pid <= 0:
            return False
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if handle:
                exit_code = ctypes.c_uint()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    is_running = exit_code.value == 259
                else:
                    is_running = True
                kernel32.CloseHandle(handle)
                return is_running
            return False
        except Exception:
            return False

    def acquire(self) -> bool:
        """尝试获取单例锁；成功时登记为进程内可释放的活动锁。"""
        global _active_lock
        result = self._acquire_windows()
        if result:
            self._save_pid()
            _active_lock = self
        return result

    def is_acquired(self) -> bool:
        """返回当前是否仍持有互斥量（未调用过 release）。"""
        return bool(self._acquired) and self._mutex_handle is not None

    def _acquire_windows(self) -> bool:
        """Windows 平台使用互斥量(Mutex)"""
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32

            self._mutex_handle = kernel32.CreateMutexW(
                None,
                False,
                self.MUTEX_NAME
            )

            if not self._mutex_handle:
                return False

            error = kernel32.GetLastError()

            if error == 0:
                self._acquired = True
                return True

            if error == 183:
                pid = self._get_existing_pid()

                if pid == 0:
                    try:
                        pid_file = self._get_pid_file_path()
                        if os.path.exists(pid_file):
                            os.remove(pid_file)
                    except:
                        pass

                    kernel32.CloseHandle(self._mutex_handle)
                    self._mutex_handle = None

                    self._mutex_handle = kernel32.CreateMutexW(
                        None,
                        False,
                        self.MUTEX_NAME
                    )

                    if self._mutex_handle:
                        new_error = kernel32.GetLastError()
                        if new_error == 0:
                            self._acquired = True
                            return True
                        kernel32.CloseHandle(self._mutex_handle)
                        self._mutex_handle = None
                        return False
                    return False

                if not self._is_process_running(pid):
                    try:
                        pid_file = self._get_pid_file_path()
                        if os.path.exists(pid_file):
                            os.remove(pid_file)
                    except:
                        pass

                    kernel32.CloseHandle(self._mutex_handle)
                    self._mutex_handle = None

                    self._mutex_handle = kernel32.CreateMutexW(
                        None,
                        False,
                        self.MUTEX_NAME
                    )

                    if self._mutex_handle:
                        new_error = kernel32.GetLastError()
                        if new_error == 0:
                            self._acquired = True
                            return True
                        kernel32.CloseHandle(self._mutex_handle)
                        self._mutex_handle = None
                        return False
                    return False

                kernel32.CloseHandle(self._mutex_handle)
                self._mutex_handle = None
                return False

            self._acquired = True
            return True

        except Exception as e:
            return True

    def release(self) -> bool:
        """释放单例锁并清理本进程写下的 PID 文件（**幂等**）。

        重复调用安全：第一次之后 ``_mutex_handle`` 归零、``_acquired`` 置 False，
        后续调用直接返回 False。只有「本进程确实持有锁」时才删除 PID 文件——
        从实例绝不能删主实例写下的 pid 文件（那会破坏下一次启动的失效检测）。

        Returns:
            bool: 本次调用是否真正释放了互斥量。
        """
        global _active_lock
        if _active_lock is self:
            _active_lock = None

        had_handle = self._mutex_handle is not None
        was_acquired = bool(self._acquired) or had_handle
        if not was_acquired:
            return False

        try:
            self._release_windows()
        except Exception:  # noqa: BLE001 - 释放失败也必须继续清 PID 文件
            pass
        self._acquired = False
        self._remove_pid()
        return True

    def _release_windows(self):
        """释放Windows互斥量"""
        if self._mutex_handle:
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                kernel32.ReleaseMutex(self._mutex_handle)
                kernel32.CloseHandle(self._mutex_handle)
            except Exception:
                pass
            self._mutex_handle = None
        self._acquired = False

    def __del__(self):
        """析构函数，确保释放锁"""
        try:
            self.release()
        except Exception:
            pass


def register_active_lock(lock) -> None:
    """登记「当前生效的单例锁」，供崩溃对话框重启前主动释放。"""
    global _active_lock
    _active_lock = lock


def release_active_lock() -> bool:
    """释放进程内当前生效的单例锁（幂等；没有锁时返回 False）。

    崩溃对话框在拉起新实例**之前**调用：互斥量属于旧进程时，新进程会被当成
    第二实例并立刻退出——这正是「重启无效」的第二条根因。
    """
    lock = _active_lock
    if lock is None:
        return False
    try:
        return bool(lock.release())
    except Exception:
        return False


def activate_existing_instance():
    """激活已存在的实例窗口，使其置顶并在任务栏闪烁"""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("hwnd", wintypes.HWND),
                ("dwFlags", wintypes.DWORD),
                ("uCount", wintypes.UINT),
                ("dwTimeout", wintypes.DWORD)
            ]

        FLASHW_ALL = 3
        FLASHW_TIMERNOFG = 12

        def enum_windows_proc(hwnd, lParam):
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value
                    if "Lake View" in title or "lake_view" in title.lower():
                        SW_RESTORE = 9
                        user32.ShowWindowAsync(hwnd, SW_RESTORE)
                        user32.SetForegroundWindow(hwnd)

                        fwi = FLASHWINFO()
                        fwi.cbSize = ctypes.sizeof(FLASHWINFO)
                        fwi.hwnd = hwnd
                        fwi.dwFlags = FLASHW_ALL | FLASHW_TIMERNOFG
                        fwi.uCount = 3
                        fwi.dwTimeout = 0
                        user32.FlashWindowEx(ctypes.byref(fwi))
                        return False
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_func = WNDENUMPROC(enum_windows_proc)
        user32.EnumWindows(enum_func, 0)

    except Exception as e:
        print(f"激活已有实例失败: {e}")


# ---------------------------------------------------------------------------
# 单实例 IPC
# ---------------------------------------------------------------------------


class _InstanceIpcServer(QObject):
    """
    单实例 IPC 服务端，运行在主实例的 GUI 线程中。

    ``QLocalServer`` 是 QObject，它的信号在所属的 QApplication 事件循环中
    投递，因此本类的所有回调都发生在主线程；真正打开文件时再额外用
    ``QTimer.singleShot(0, ...)`` 切一次，避免在 IO 回调中直接触碰 QWidget。
    """

    # 收到校验通过的 PDF 绝对路径时发射（参数：file_path: str）
    file_received = pyqtSignal(str)

    def __init__(self, server_name: str = IPC_SERVER_NAME, parent=None):
        super().__init__(parent)
        self._server_name = server_name
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_new_connection)
        self._clients = []
        self._buffers = {}
        self._listening = False

    def listen(self) -> bool:
        """开始监听本地通道；返回是否成功。"""
        # 上一次异常退出可能留下同名残留，先清理再监听
        QLocalServer.removeServer(self._server_name)
        self._listening = self._server.listen(self._server_name)
        if not self._listening:
            QLocalServer.removeServer(self._server_name)
            self._listening = self._server.listen(self._server_name)
        return self._listening

    def is_listening(self) -> bool:
        """返回当前是否处于监听状态。"""
        return self._listening

    def error_string(self) -> str:
        """返回最近一次服务端错误的描述文本。"""
        try:
            return self._server.errorString()
        except Exception:
            return ""

    def close(self) -> None:
        """关闭监听并断开所有客户端连接。"""
        for sock in list(self._clients):
            try:
                sock.close()
            except Exception:
                pass
        self._clients.clear()
        self._buffers.clear()
        try:
            self._server.close()
        except Exception:
            pass
        self._listening = False

    def _on_new_connection(self):
        """接受所有待处理连接，并为每个连接挂上数据/断连回调。"""
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:
                continue
            self._clients.append(socket)
            self._buffers[socket] = bytearray()
            socket.readyRead.connect(functools.partial(self._on_ready_read, socket))
            socket.disconnected.connect(functools.partial(self._on_client_disconnected, socket))

    def _on_ready_read(self, socket):
        """按行解析客户端消息，逐条回执并投递给主窗口。"""
        try:
            chunk = bytes(socket.readAll())
        except Exception:
            return

        buffer = self._buffers.setdefault(socket, bytearray())
        buffer.extend(chunk)

        while b"\n" in buffer:
            line, _, rest = bytes(buffer).partition(b"\n")
            buffer = bytearray(rest)
            self._buffers[socket] = buffer

            file_path = _parse_ipc_message(line)
            if not file_path:
                continue

            # 先回执：让从实例可以安心退出，避免消息还留在缓冲中进程就没了
            self._reply_ack(socket)
            # 再投递：切到事件循环的下一轮，不在 IO 回调里直接操作界面。
            # 用 qt_safe.defer 绑定服务端对象：服务端/窗口已销毁时不触发回调，
            # 避免 "wrapped C/C++ object ... has been deleted"（RuntimeError）。
            try:
                from utils.qt_safe import defer as _defer
                _defer(0, self, self._deliver, file_path)
            except Exception:
                QTimer.singleShot(0, functools.partial(self._deliver, file_path))

    def _deliver(self, file_path: str):
        """在主线程中把文件路径交给调用方（主窗口）。"""
        try:
            self.file_received.emit(file_path)
        except Exception as e:
            print(f"处理来自其它实例的文件失败: {e}")

    @staticmethod
    def _reply_ack(socket):
        """向客户端回写一条 ACK。"""
        try:
            socket.write(IPC_ACK_MESSAGE)
            socket.flush()
        except Exception:
            pass

    def _on_client_disconnected(self, socket):
        """清理断开的连接。"""
        try:
            self._buffers.pop(socket, None)
            if socket in self._clients:
                self._clients.remove(socket)
            socket.close()
            socket.deleteLater()
        except Exception:
            pass


# 保持全局引用，避免服务端对象被 GC 后监听被提前关闭
_ipc_server = None


def start_instance_server(callback, server_name: str = IPC_SERVER_NAME) -> bool:
    """
    在主实例中启动 IPC 服务端。

    必须在 ``QApplication`` 创建完成之后、且在**主线程**中调用。回调只接收
    一个参数 ``file_path: str``，且保证在主线程的事件循环中被调用。

    Args:
        callback: 收到可用文件路径时调用的可执行对象，签名 ``(file_path: str)``
        server_name: 本地通道名，默认使用 :data:`IPC_SERVER_NAME`

    Returns:
        bool: 是否成功进入监听状态。失败时程序依旧可以正常独立运行，
        只是无法接收后续实例传来的文件（会退化成"仅激活已有窗口"）。
    """
    global _ipc_server

    if not QT_IPC_AVAILABLE:
        print(f"QtNetwork 不可用，单实例IPC已禁用: {QT_IPC_IMPORT_ERROR}")
        return False
    if callback is None:
        return False

    try:
        if is_instance_server_running():
            # 避免重复监听：先停掉旧服务端，再重新监听
            stop_instance_server()

        server = _InstanceIpcServer(server_name)
        server.file_received.connect(callback)
        if not server.listen():
            print(f"单实例IPC监听失败: {server.error_string()}")
            server.close()
            server.deleteLater()
            return False

        _ipc_server = server
        return True
    except Exception as e:
        print(f"启动单实例IPC服务端失败: {e}")
        _ipc_server = None
        return False


def stop_instance_server() -> None:
    """停止 IPC 服务端（程序退出或需要重新监听时调用）。"""
    global _ipc_server

    if _ipc_server is None:
        return
    try:
        _ipc_server.file_received.disconnect()
        _ipc_server.close()
        _ipc_server.deleteLater()
    except Exception:
        pass
    _ipc_server = None


def is_instance_server_running() -> bool:
    """返回 IPC 服务端是否已处于监听状态。"""
    return _ipc_server is not None and _ipc_server.is_listening()


def send_file_to_running_instance(file_path: str, timeout_ms: int = IPC_TIMEOUT_MS,
                                  server_name: str = IPC_SERVER_NAME) -> bool:
    """
    把待打开的 PDF 路径交给已经运行的主实例。

    全程最多只创建一个轻量 ``QCoreApplication``（不初始化任何 GUI），
    拿到主实例回执后立即返回，调用方随后应直接退出进程。

    Args:
        file_path: 要打开的 PDF 绝对路径（内部会做存在性与扩展名校验）
        timeout_ms: 整轮超时，包含连接重试与等待回执
        server_name: 本地通道名，默认使用 :data:`IPC_SERVER_NAME`

    Returns:
        bool: True 表示主实例已确认接收；False 表示没有可用的主实例或通信失败，
        调用方应退化为"仅激活已有窗口"。
    """
    if not QT_IPC_AVAILABLE:
        return False

    payload = _build_ipc_message(file_path)
    if not payload:
        return False

    socket = None
    deadline = time.monotonic() + max(int(timeout_ms), 0) / 1000.0
    try:
        # QLocalSocket 需要一个 QCoreApplication 实例；
        # 进程内已经有 QApplication 时直接复用它。
        if QCoreApplication.instance() is None:
            QCoreApplication(sys.argv)

        socket = QLocalSocket()

        # 主实例持有互斥量之后、真正 listen() 之前存在短暂窗口，
        # 这里用重试覆盖它，而不是直接判定"没有主实例"。
        while True:
            socket.connectToServer(server_name)
            if socket.waitForConnected(IPC_CONNECT_WAIT_MS):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            socket.abort()
            time.sleep(min(IPC_RETRY_INTERVAL_MS / 1000.0, remaining))

        remaining_ms = int(max(deadline - time.monotonic(), 0) * 1000)
        socket.write(payload)
        if not socket.waitForBytesWritten(max(remaining_ms, 1)):
            return False

        # 等待回执，确认数据确实被主实例读取后再退出
        remaining_ms = int(max(deadline - time.monotonic(), 0) * 1000)
        if remaining_ms <= 0:
            return False
        if not socket.waitForReadyRead(remaining_ms):
            return False

        return _is_ack(bytes(socket.readAll()))
    except Exception as e:
        print(f"向已运行实例发送文件失败: {e}")
        return False
    finally:
        if socket is not None:
            try:
                socket.abort()
                socket.close()
                socket.deleteLater()
            except Exception:
                pass


def _build_ipc_message(file_path: str) -> bytes:
    """
    构造一行 JSON 协议消息。

    Returns:
        bytes: 编码后的消息；路径非法时返回空 bytes。
    """
    try:
        if not file_path:
            return b""
        abs_path = os.path.abspath(file_path)
        # 不再限制为 .pdf：单实例 IPC 通道与入口守门保持一致，允许传递所有
        # 受支持类型（pdf / md / html / 图片）；具体类型校验交给主实例的
        # open_file 完成，避免在通道侧重复维护一份扩展名白名单（易漂移）。
        if not os.path.isfile(abs_path):
            return b""
        return (json.dumps({"path": abs_path}, ensure_ascii=False) + "\n").encode("utf-8")
    except Exception:
        return b""


def _parse_ipc_message(raw: bytes) -> str:
    """解析一行 JSON 消息，返回校验通过的 PDF 绝对路径；失败返回 ""。"""
    try:
        data = json.loads(bytes(raw).decode("utf-8").strip())
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    path = data.get("path", "")
    if not isinstance(path, str) or not path:
        return ""
    # 不再限制为 .pdf：类型合法性由主实例 open_file 统一校验，避免此处维护
    # 独立白名单导致与入口守门漂移。
    return path


def _is_ack(raw: bytes) -> bool:
    """判断收到的数据是否是主实例的 ACK 回执。"""
    try:
        data = json.loads(bytes(raw).decode("utf-8").strip())
        return bool(data.get("ok"))
    except Exception:
        # 收到半包时退化为子串判断，只要能识别出回执即可
        return b'"ok"' in bytes(raw)


if __name__ == "__main__":
    # 手动验证入口：
    #   终端 A: python utils/single_instance.py          （成为主实例，等待消息）
    #   终端 B: python utils/single_instance.py a.pdf    （把文件交给主实例后退出）
    _lock = SingleInstanceLock()
    if not _lock.acquire():
        _target = sys.argv[1] if len(sys.argv) > 1 else ""
        if _target and send_file_to_running_instance(_target):
            print(f"已交给正在运行的实例: {_target}")
            sys.exit(0)
        print("已有实例在运行，但未能传递文件路径，仅激活其窗口")
        activate_existing_instance()
        sys.exit(1)

    print("主实例已启动，正在等待消息（Ctrl+C 退出）...")
    try:
        from gui._qt_compat import QApplication

        _demo_app = QApplication(sys.argv)
        if not start_instance_server(lambda path: print(f"收到文件: {path}")):
            print("IPC 服务端启动失败")
            sys.exit(1)
        sys.exit(_demo_app.exec())
    except KeyboardInterrupt:
        stop_instance_server()
        _lock.release()
        print("程序已退出")
