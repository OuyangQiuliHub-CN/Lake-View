#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PDF查看器启动器"""

import sys
import os
import threading
import time

# 获取当前脚本/exe的目录
if getattr(sys, 'frozen', False):
    # 打包后的exe
    app_dir = os.path.dirname(sys.executable)
else:
    # 开发环境
    app_dir = os.path.dirname(os.path.abspath(__file__))

# 设置工作目录到exe所在目录
os.chdir(app_dir)

sys.path.insert(0, app_dir)

# 启动期标准流兜底：PyInstaller windowed 模式（console=False）下 sys.stdout 与
# sys.stderr 均为 None —— 任何 print() 都会抛 AttributeError（把真实异常掩盖掉），
# 未捕获异常时 bootloader 无处输出 traceback，用户只会看到一句
# "Failed to obtain/convert traceback!"。
# 必须在此处（导入任何第三方库之前）安装：详见 utils/boot_log.py。
try:
    from utils.boot_log import (install_excepthook, install_safe_stdio,
                                 install_thread_excepthook)
    install_safe_stdio()
    install_excepthook()
    install_thread_excepthook()
except Exception:
    pass

# 在导入PyQt6之前设置应用程序模型ID
if sys.platform == 'win32':
    try:
        import ctypes
        myappid = 'lakeview.viewer.1'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except AttributeError:
        pass

# 注意：run_viewer 改为惰性导入（见 main()），以便 --thumbnail-worker 子进程
# 路径完全不加载 PyQt / gui 包，保持轻量与稳定。

# 单实例锁（依赖 ctypes.wintypes，非 Windows 环境可能不可用，故容错导入）
try:
    from utils.single_instance import (
        SingleInstanceLock,
        activate_existing_instance,
        send_file_to_running_instance,
    )
except Exception as _e:  # pragma: no cover - 仅在缺少 ctypes.wintypes 等环境触发
    SingleInstanceLock = None
    activate_existing_instance = None
    send_file_to_running_instance = None
    print(f"单实例模块不可用，已跳过单实例检查: {_e}")

# 保持全局引用，防止锁对象被 GC 回收后 __del__ 提前释放互斥量
_instance_lock = None

# 使用 Lake View 专属互斥量名与 PID 文件名，避免与同作者的其它工具共用锁而互相阻塞
_MUTEX_NAME = "LakeView_SingleInstance_Mutex_v1"
_PID_FILE = "lake_view.pid"

# 入口守门（命令行 / 文件关联双击打开）允许的文档扩展名集合：
# 通过 _supported_extensions() 惰性获取，单一来源取自 gui.lake_view 内部
# 的 _HTML_EXTS / _TEXT_EXTS / _IMAGE_EXTS，与主窗体 _classify_doc_kind / open_file
# 的内部分支完全一致 —— 现支持 PDF / Markdown / TXT / HTML / 图片（含传真 TIFF）。
# 注意：此处刻意延迟 gui.lake_view 的导入（改为调用时才 import），以避免在
# 创建 QApplication 之前提前拉起 QtWebEngine 等重型模块。但需如实说明：本文件
# 顶层仍会因 ``utils.single_instance`` 对 ``gui._qt_compat`` 的依赖而加载 PyQt
# 基础模块，故 ``--thumbnail-worker`` 子进程"纯 fitz、无 Qt"的目标目前**并未**
# 完全达成（详见 single_instance 的惰性导入优化项，属既存非阻塞项）。


def _supported_extensions() -> tuple:
    """返回入口守门允许的文档扩展名元组（PDF / Markdown / TXT / HTML / 图片）。

    单一来源：TXT / HTML 与图片扩展名直接复用 ``gui.lake_view`` 内部的
    ``_TEXT_EXTS`` / ``_HTML_EXTS`` / ``_IMAGE_EXTS``，避免复制常量而日后漂移；
    因此入口校验放行类型与主窗体内部渲染分支严格一致。

    本函数在调用时才 ``import gui.lake_view``，避免在创建 QApplication 之前
    提前拉起 QtWebEngine 等重型模块。须如实说明：``viewer.py`` 顶层仍会因
    ``utils.single_instance`` 对 ``gui._qt_compat`` 的依赖而加载 PyQt 基础模块，
    因此 ``--thumbnail-worker`` 子进程的"纯 fitz、无 Qt"目标目前未完全达成，
    待后续将 single_instance 的 Qt 依赖改为惰性导入后彻底解耦（既存非阻塞项）。

    若导入失败（如裁剪运行环境），兜底返回 ``(".pdf", ".md", ".txt")`` 保证基础可用。
    """
    base = (".pdf", ".md", ".txt")
    try:
        from gui.lake_view import _TEXT_EXTS, _HTML_EXTS, _IMAGE_EXTS
        return base + tuple(_TEXT_EXTS) + tuple(_HTML_EXTS) + tuple(_IMAGE_EXTS)
    except Exception as exc:  # noqa: BLE001
        # ⚠️ 不要静默：这里失败意味着 _TEXT_EXTS/_HTML_EXTS/_IMAGE_EXTS 都拿不到
        # （只有 .md/.pdf/.txt 可用，图片与网页会被误判为"不支持的文件格式"）。
        # 2026-12-12 就因打包漏 QtOpenGLWidgets.pyd 触发过一次，排查了半天。
        try:
            from utils.boot_log import write_log
            write_log("[startup] 导入 gui.lake_view 扩展名常量失败: %r" % (exc,))
        except Exception:  # noqa: BLE001 - 日志不可用也不能影响启动
            pass
        return base


def _parse_file_argument() -> str:
    """
    解析并校验命令行传入的文档路径（PDF / Markdown / TXT / HTML / 图片，含传真 TIFF）。

    Returns:
        str: 合法文档的绝对路径；没有命令行参数时返回空串。
        参数非法时打印原因并退出进程（退出码 1）。
    """
    if len(sys.argv) <= 1:
        return ""

    # 去除可能的引号（Windows双击打开文件时可能会包含引号）
    potential_filepath = sys.argv[1].strip('"')

    if not os.path.exists(potential_filepath):
        print(f"文件不存在: {potential_filepath}")
        sys.exit(1)

    file_ext = os.path.splitext(potential_filepath)[1].lower()
    supported = _supported_extensions()
    if file_ext not in supported:
        print(f"不支持的文件格式\n接收到的文件: {potential_filepath}\n"
              f"文件扩展名: {file_ext}\n仅支持: {', '.join(sorted(supported))}")
        sys.exit(1)

    return os.path.abspath(potential_filepath)


def _parse_slideshow_args():
    """解析 ``--slideshow <path> [--page N]`` 放映子进程参数。

    放映以独立进程运行（与主查看器进程互不干扰），因此**不**经过单实例锁；
    本函数只负责把命令行参数解析成 (路径, 起始页)。

    Returns:
        tuple: (path, page)；未提供 ``--slideshow`` 或文件非法时 path 为空串。
        文件非法（不存在 / 不支持格式）时直接 exit(1)。
    """
    args = sys.argv[1:]
    path = ""
    page = 0
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--slideshow":
            if i + 1 < len(args):
                path = args[i + 1].strip('"')
            i += 2
        elif a.startswith("--slideshow="):
            path = a.split("=", 1)[1].strip('"')
            i += 1
        elif a == "--page":
            if i + 1 < len(args):
                try:
                    page = int(args[i + 1])
                except ValueError:
                    page = 0
            i += 2
        elif a.startswith("--page="):
            try:
                page = int(a.split("=", 1)[1])
            except ValueError:
                page = 0
            i += 1
        else:
            i += 1

    if not path:
        return ("", 0)
    if not os.path.exists(path):
        print(f"放映文件不存在: {path}")
        sys.exit(1)
    ext = os.path.splitext(path)[1].lower()
    # 放映功能仅支持 PDF / Markdown（不放行 HTML / 图片，避免与入口守门混淆）
    if ext not in (".pdf", ".md"):
        print("放映不支持的文件格式\n接收到的文件: %s\n文件扩展名: %s\n"
              "仅支持: %s" % (path, ext, ", ".join(sorted((".pdf", ".md")))))
        sys.exit(1)
    return (os.path.abspath(path), max(0, page))


def _parse_install_lang_args():
    """解析 ``--install-lang <path>`` / ``--install-lang=<path>``（双击 ``.lag``）。

    Returns:
        Optional[str]: 出现该参数时返回其后的路径（缺参数时为空串）；
        未出现时返回 ``None``——调用方据此判断是否需要路由到安装器。
    """
    args = sys.argv[1:]
    for i, item in enumerate(args):
        if item == "--install-lang":
            path = args[i + 1] if i + 1 < len(args) else ""
            return path.strip('"')
        if item.startswith("--install-lang="):
            return item.split("=", 1)[1].strip('"')
    return None


def _parse_install_package_args():
    """解析 ``--install-package <path>`` / ``--install-package=<path>``（双击 ``.lkp``）。

    Returns:
        Optional[str]: 出现该参数时返回其后的路径（缺参数时为空串）；
        未出现时返回 ``None``——调用方据此判断是否需要路由到安装器。
    """
    args = sys.argv[1:]
    for i, item in enumerate(args):
        if item == "--install-package":
            path = args[i + 1] if i + 1 < len(args) else ""
            return path.strip('"')
        if item.startswith("--install-package="):
            return item.split("=", 1)[1].strip('"')
    return None


def _show_native_message(text, title="Lake View"):
    """不依赖 Qt 的系统消息框（Qt 尚未初始化时也要能把错误说清楚）。"""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
            return
        except Exception:  # noqa: BLE001 - 退化为 stderr
            pass
    print("%s: %s" % (title, text), file=sys.stderr)


def _run_install_lang(path):
    """``--install-lang`` 模式的完整流程（在 Qt 初始化之前调用）。

    ① 文件不存在 → 系统消息框提示后退出（规格 §4）；
    ② 已有实例在跑 → 走单实例管道把路径交给主实例，由它弹安装器
       （规格 L08：**不允许**静默退出）；
    ③ 没有主实例 → 本进程起 Qt，直接弹「Lake View 扩展包安装器」。

    Returns:
        int: 进程退出码。
    """
    if not path or not os.path.isfile(path):
        _show_native_message("找不到语言包文件：\n%s" % (path or "（未提供路径）"))
        return 1

    if send_file_to_running_instance is not None:
        try:
            if send_file_to_running_instance(path):
                return 0
        except Exception as exc:  # noqa: BLE001 - 转发失败则本进程自己弹框
            print("向已运行实例转发语言包失败: %r" % (exc,))

    try:
        from gui.lake_view import run_lang_pack_installer
        return 0 if run_lang_pack_installer(path) else 1
    except Exception as exc:  # noqa: BLE001
        _show_native_message("无法打开语言包安装器：\n%r" % (exc,))
        return 1


def _run_install_package(path):
    """``--install-package`` 模式的完整流程（Qt 初始化之前判定）。

    与 ``--install-lang`` 的区别：
      * ``.lkp`` 是**程序本体更新包**，安装只是把载荷暂存在
        ``~/.lake_view/pending_update/``，退出后由独立更新器替换文件
        （规格 ``docs/更新包与服务.md`` §1）；
      * 因此**不打开文档、不进最近文件、也不申请单实例锁**——安装器与
        正在运行的查看器互不干扰，不能因为主实例在跑就把安装请求吞掉。

    Returns:
        int: 进程退出码。
    """
    if not path or not os.path.isfile(path):
        _show_native_message("找不到更新包文件：\n%s" % (path or "（未提供路径）"))
        return 1
    try:
        from gui.lkp_install_dialog import run_package_installer
        return 0 if run_package_installer(path) else 1
    except Exception as exc:  # noqa: BLE001
        _show_native_message("无法打开更新包安装器：\n%r" % (exc,))
        return 1


def _ensure_single_instance(filepath: str = ""):
    """
    获取单实例锁；若已有实例在运行，则把待打开文件交给它并退出当前进程。

    "谁当主实例"完全由 Windows 互斥量决定（内核保证同一时刻只有一个持有者，
    不存在两个进程同时拿到锁的竞态）；IPC 通道只用于主实例就绪之后接收
    后续实例传来的文件路径，不作为身份判据。

    Args:
        filepath: 本次启动携带的 PDF 绝对路径；为空表示只是启动程序。
    """
    global _instance_lock

    if SingleInstanceLock is None:
        return

    try:
        _instance_lock = SingleInstanceLock(mutex_name=_MUTEX_NAME)
        # 使用 Lake View 专属 PID 文件，避免与同作者的其它工具互相覆盖
        # （失效检测启发式依赖该文件，共用会导致误判；真正的准入闸门仍是互斥量）
        _instance_lock.PID_FILE = _PID_FILE
        acquired = _instance_lock.acquire()
    except Exception as e:
        # 锁机制本身异常时不应阻塞程序启动
        print(f"单实例锁获取异常，继续启动: {e}")
        return

    if acquired:
        # 主实例：IPC 服务端稍后在 run_viewer() 里启动（需要 QApplication 已就绪）
        return

    # 已有实例在运行：优先把文件交给它，在新标签页中打开（窗口置顶由主实例负责）
    if filepath and send_file_to_running_instance is not None:
        try:
            if send_file_to_running_instance(filepath):
                sys.exit(0)
        except Exception as e:
            print(f"向已运行实例发送文件失败: {e}")

    # 无文件路径、或传递失败：沿用原有行为，激活已有实例后静默退出
    if activate_existing_instance is not None:
        try:
            activate_existing_instance()
        except Exception:
            pass
    sys.exit(0)


def release_instance_lock() -> bool:
    """释放本进程持有的单实例锁（幂等）。

    崩溃对话框在「重新启动程序」时需要在拉起新进程**之前**调用：旧进程一旦
    还持有 ``LakeView_SingleInstance_Mutex_v1``，新进程就会被判定为第二实例，
    把参数转发给即将死亡的旧进程后自己退出——表现为「重启无效」。

    Returns:
        bool: 是否真正释放了互斥量（没有锁 / 已释放过返回 False）。
    """
    lock = _instance_lock
    if lock is not None:
        try:
            return bool(lock.release())
        except Exception:
            pass
    try:
        from utils.single_instance import release_active_lock
        return release_active_lock()
    except Exception:
        return False


def _strip_relaunch_wait(argv=None):
    """剥离内部参数 ``--relaunch-wait <pid>``（崩溃对话框重启用）。

    该参数必须在 :func:`_parse_file_argument` **之前**剥离，否则会被当成
    待打开文件（既报「文件不存在」，也不在支持扩展名列表里）。
    它也不出现在任何用户可见的帮助文案中。

    Args:
        argv: 不含 argv[0] 的参数列表；None 时取 ``sys.argv[1:]``。

    Returns:
        ``(pid, 剩余参数)``；pid 为 0 表示没有该参数。
    """
    items = sys.argv[1:] if argv is None else list(argv)
    try:
        from utils.relaunch import parse_relaunch_wait
    except Exception:
        return (0, items)
    return parse_relaunch_wait(items)


def _relaunch_app(app_dir) -> bool:
    """替换完成后拉起新版本（原 app 目录里的 exe，不是更新器副本）。"""
    try:
        import subprocess
        candidate = os.path.join(str(app_dir or ""), "view.exe")
        target = candidate if os.path.isfile(candidate) else sys.executable
        kwargs = {"close_fds": True, "stdin": subprocess.DEVNULL,
                  "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if sys.platform == "win32":
            kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 8)
                                      | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        subprocess.Popen([str(target)], **kwargs)
        return True
    except Exception as exc:  # noqa: BLE001 - 拉不起来不影响"已更新"的事实
        print("[update] 拉起新版本失败: %r" % (exc,))
        return False


def _after_apply_update(staging_dir, app_dir, result) -> None:
    """更新器应用完成后：写 ``applied.json`` → 重启服务或拉起新版本。

    **两条链路共用**（主程序退出时拉起的更新器、服务自动安装拉起的副本都走
    ``--apply-update`` 这条路由），所以摘要记录在这里写一份就够。
    """
    failed = (result or {}).get("failed") or []
    service_flag = False
    try:
        from utils import update_service
        service_flag = update_service.APPLY_RESTART_SERVICE_FLAG in sys.argv
    except Exception as exc:  # noqa: BLE001 - 更新已完成，记录失败不算致命
        print("[update] 导入 update_service 失败: %r" % (exc,))
        update_service = None

    if not failed and update_service is not None:
        try:
            data = update_service.record_applied(staging_dir, app_dir, result)
            print("[update] applied.json 已写（版本 %s，%d 个文件）"
                  % (data.get("version") or "?", len((result or {}).get("updated") or [])))
        except Exception as exc:  # noqa: BLE001 - 写失败不中止（文件已经替换好）
            print("[update] 写 applied.json 失败: %r" % (exc,))

    if service_flag:
        # 服务自动安装：把 Lvus 拉回来（否则服务一直停着）
        try:
            if update_service is not None and not update_service.start_service():
                print("[update] 重启更新服务失败（下次开机自启会恢复）")
        except Exception as exc:  # noqa: BLE001
            print("[update] 重启更新服务异常: %r" % (exc,))
    elif not failed:
        _relaunch_app(app_dir)


def _apply_pending_on_exit() -> bool:
    """主窗口关闭后：若 ``pending_update`` 还在，退出前把更新器拉起来。

    为什么必须有这一步：更新只在「安装器里点立即重启」或「服务自动安装」时
    才会被应用。用户点「稍后」、或正常关窗口，之前**什么都不会发生**——
    2026-12-13 现场就是如此（pending 从 22:34 一直躺到排查时还没应用，
    install_manifest 仍是旧版本）。

    Returns:
        bool: 是否成功拉起更新器（失败只记日志，绝不阻塞退出）。
    """
    try:
        from utils import lkp_package, updater
    except Exception:  # noqa: BLE001
        return False
    try:
        ready = lkp_package.read_ready()
        pending = lkp_package.pending_dir()
        if not ready or not os.path.isdir(pending):
            return False
        plan = os.path.join(pending, updater.PLAN_FILE_NAME)
        if not os.path.isfile(plan):
            # 没有计划文件 → 更新器只能"整目录覆盖"，风险大，宁可不动
            print("[update] pending 缺少更新计划，跳过退出时应用")
            return False
        spawned = updater.spawn_self_updater(
            sys.executable, pending,
            extra_args=[updater.APPLY_UPDATE_WAIT_FLAG, str(os.getpid())])
        print("[update] 退出前拉起更新器：%s" % ("成功" if spawned else "失败"))
        return bool(spawned)
    except Exception as exc:  # noqa: BLE001 - 退出路径绝不能抛
        print("[update] 退出时应用更新异常: %r" % (exc,))
        return False


def _schedule_update_summary(delay_s: float = 4.0) -> bool:
    """把「更新已完成」摘要排到**主窗口可见之后**（不抢焦点、不阻塞启动）。

    为什么延迟 + 线程：``run_viewer`` 内部**自己创建** QApplication，本函数
    被调用时还没有 Qt 事件循环，不能直接弹模态框。这里等主窗口真正显示出来
    （``QApplication.topLevelWidgets`` 里有可见窗口），再延迟 ``delay_s`` 秒，
    最后经 ``qt_safe.defer`` 送回 GUI 线程（跨线程碰控件会崩）。

    Returns:
        bool: 是否登记了延迟任务（没有 ``applied.json`` 时返回 False）。
    """
    try:
        from utils import update_service
        data = update_service.read_applied()
        if not data or data.get("shown"):
            return False
        _boot_log("[update] 摘要窗口已调度（版本 %s，%s 秒后弹）"
                  % (data.get("version") or "?", delay_s))
    except Exception as exc:  # noqa: BLE001 - 读不到就没有摘要可弹
        _boot_log("[update] 读取 applied.json 失败：%r" % (exc,))
        return False

    def _fire() -> None:
        try:
            from gui._qt_compat import QApplication
            app = QApplication.instance()
            if app is None:
                return
            from gui.update_summary_dialog import show_applied_summary
            from utils.qt_safe import defer
            if defer(0, app, show_applied_summary):
                _boot_log("[update] 摘要窗口已弹出")
            else:
                _boot_log("[update] 摘要窗口调度失败（defer 返回 False）")
        except Exception as exc:  # noqa: BLE001 - 摘要窗口失败不能影响启动
            _boot_log("[update] 显示更新摘要失败：%r" % (exc,))

    def _wait_for_window() -> None:
        """轮询主窗口是否已经可见（最多 30 秒），可见后再等 ``delay_s``。"""
        deadline = time.time() + 30.0
        while time.time() < deadline:
            try:
                from gui._qt_compat import QApplication
                app = QApplication.instance()
                if app is not None:
                    visible = [w for w in app.topLevelWidgets()
                               if w.isVisible() and w.isWindow()]
                    if visible:
                        time.sleep(max(0.0, float(delay_s)))
                        _fire()
                        return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.3)
        _boot_log("[update] 30 秒内未见主窗口，放弃弹摘要")

    try:
        threading.Thread(target=_wait_for_window, name="lv-summary",
                         daemon=True).start()
        return True
    except Exception as exc:  # noqa: BLE001
        _boot_log("[update] 调度更新摘要失败：%r" % (exc,))
        return False


def _boot_log(message: str) -> None:
    """写启动日志（windowed 下 stdout 为 None，不能 print）。绝不抛异常。"""
    try:
        from utils.boot_log import write_log
        write_log(str(message))
    except Exception:  # noqa: BLE001
        pass


def main():
    # ── 后台更新服务模式（--update-service）────────────────────────────
    # 必须**最先**判定：服务态没有桌面，绝不能初始化 Qt / 建单实例互斥量 /
    # 弹 splash（规格 §2.1、U08）。`sc start Lvus` 若拿不到
    # StartServiceCtrlDispatcherW 的响应就会报 1053「服务没有及时响应启动
    # 或控制请求」，所以这里连 boot_log 之外的东西一个都不碰。
    if "--update-service" in sys.argv:
        from utils.update_service import run_service
        sys.exit(run_service())

    # 控制台调试模式（--update-service-console）：跑同一个循环但不注册 SCM
    if "--update-service-console" in sys.argv:
        from utils.update_service import main as _service_console_main
        sys.exit(_service_console_main())

    # ── 更新器模式（--apply-update <staging_dir>）────────────────────────
    # 必须最先判定：此模式**不加载 Qt、不进单实例锁、不显示任何窗口**，
    # 只负责「等待旧进程退出 → 替换文件 → 拉起新版本 → 自身退出」。
    # 详见 utils/updater.py 的模块说明（为什么不能做不重启的热替换）。
    try:
        from utils import updater as _updater
        _is_update, _staging_dir = _updater.is_apply_update_mode(sys.argv[1:])
        if _is_update:
            _flag, _dir, _wait_pid = _updater.parse_apply_update_args(sys.argv[1:])
            _app_dir = _updater.default_app_dir()
            # relaunch=False：先写 applied.json 再拉起新版本，否则新实例可能
            # 抢在记录落盘前启动 → 看不到「更新已完成」摘要
            result = _updater.run_apply_update(
                _dir,
                app_dir=_app_dir,
                exe_path=sys.executable,
                wait_pid=_wait_pid,
                relaunch=False)
            _after_apply_update(_dir, _app_dir, result)
            return 0 if result.get("failed") in (None, []) else 1
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - 更新器失败也不能让程序无法启动
        print("[update] 更新器模式异常: %r" % (exc,))

    # 内部参数 --relaunch-wait <pid>（崩溃对话框「重新启动程序」使用）：
    # 必须最先剥离——早于缩略图子进程路由、放映参数与 _parse_file_argument，
    # 否则它会被当成待打开文件并报「文件不存在」（.exe / 无扩展名均不受支持）。
    wait_pid, forwarded_args = _strip_relaunch_wait()
    if wait_pid:
        try:
            sys.argv[1:] = forwarded_args
        except Exception:
            pass
        # 旧进程可能仍持有单实例互斥量：先等它退出（最多 15s）。
        # 等不到（超时 / 无权限 / 无法打开句柄）一律继续启动，
        # 绝不把用户卡在「什么都没发生」的状态。
        try:
            from utils.relaunch import wait_for_process_exit
            if not wait_for_process_exit(wait_pid):
                print(f"[relaunch] 等待旧进程 {wait_pid} 退出超时，继续启动")
        except Exception as exc:
            print(f"[relaunch] 等待旧进程失败，继续启动: {exc}")

    # 语言包安装器模式（--install-lang <path>）：双击 .lag 文件关联走这里。
    # 与 --thumbnail-worker 同级，必须在 _parse_file_argument 之前判定——
    # 否则 .lag 会被入口守门判成"不支持的文件格式"并 exit(1)。
    install_lang_path = _parse_install_lang_args()
    if install_lang_path is not None:
        sys.exit(_run_install_lang(install_lang_path))

    # 更新包安装器模式（--install-package <path>）：双击 .lkp 文件关联走这里。
    # 同样必须在 _parse_file_argument 之前判定（.lkp 不在文档扩展名里）。
    install_package_path = _parse_install_package_args()
    if install_package_path is not None:
        sys.exit(_run_install_package(install_package_path))

    # 缩略图预读子进程（--thumbnail-worker）：纯 fitz 无头循环，不加载 Qt。
    # 必须最先判定，单独路由，绝不经过单实例锁，也不导入 gui 包。
    if "--thumbnail-worker" in sys.argv:
        from utils.thumbnail_worker import run_thumbnail_worker
        sys.exit(run_thumbnail_worker())

    # 放映子进程模式（--slideshow）：独立进程全屏放映。
    # 必须在 _parse_file_argument / _ensure_single_instance 之前判定，
    # 否则会被主实例抢走互斥量锁并退出，或把 --slideshow 当成文件路径报错。
    slideshow_path, start_page = _parse_slideshow_args()
    if slideshow_path:
        # 注意：绕过单实例锁，放映进程独立运行，使用独立 AUMID 在任务栏
        # 显示为 "Lake View 放映进程"。
        from gui.lake_view import run_viewer
        run_viewer(slideshow_path, slideshow_mode=True, start_page=start_page)
        return

    # 先解析命令行参数：单实例检查需要知道本次启动是否有要传递的文件
    filepath = _parse_file_argument()

    # 单实例检查须在创建 QApplication 之前完成
    _ensure_single_instance(filepath)

    # 「更新已完成」摘要（服务/更新器装完后写的 applied.json）
    _schedule_update_summary()

    # 运行查看器（事件循环结束后立刻检查 pending_update：用户若选了「稍后」
    # 或只是正常关窗口，也必须在退出前把更新器拉起来，否则更新永远不生效）
    from gui.lake_view import run_viewer
    try:
        run_viewer(filepath)
    finally:
        try:
            _apply_pending_on_exit()
        except Exception as exc:  # noqa: BLE001 - 退出路径绝不能抛
            _boot_log("[update] 退出时应用更新异常：%r" % (exc,))

if __name__ == "__main__":
    main()
