#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""崩溃 / 错误报告的**信息收集与渲染**。

为什么单独成模块
----------------
打包后（PyInstaller）源码 ``.py`` 不在磁盘上，标准
``traceback.format_exception()`` **拿不到源码行**，导出的报告只剩
「文件名 + 行号 + 函数名」，定位效率极低（2026-12-12 用户实际拿到的
报告就是这样）。本模块改为**从 traceback 对象直接抽帧**，不依赖源码文件，
并额外收集：

* **完整调用栈**（文件 / 行号 / 函数名 / 是否有源码行）
* **异常链**（``__cause__`` / ``__context__``，支持 ``raise ... from ...``）
* **顶层帧局部变量快照**（调试时最有用的一手信息）
* **运行时上下文**（当前打开的文件、窗口尺寸、批注 / 放映模式、材质状态）
* **崩溃前最近的程序日志**（``utils.boot_log`` 的环形日志尾部）

所有采集函数都必须**永不抛异常**——报告生成本身失败会让程序二次崩溃。
"""

from __future__ import annotations

import html as _html
import os
import sys
import traceback
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "collect_crash_info",
    "build_html_report",
    "build_text_report",
    "format_frames",
]

#: 局部变量快照的最大条目数与单值长度（避免报告过大）
_MAX_LOCALS = 40
_MAX_VALUE_LEN = 200
#: 日志尾部行数
_LOG_TAIL_LINES = 60


def _safe(value: Any, default: str = "") -> str:
    """把任意对象转成字符串，任何异常都吞掉。"""
    try:
        return str(value)
    except Exception:  # noqa: BLE001
        return default


def _short(value: Any) -> str:
    """局部变量值的紧凑表示（过长截断）。"""
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001
        return "<无法读取>"
    if len(text) > _MAX_VALUE_LEN:
        text = text[:_MAX_VALUE_LEN] + "…"
    return text


def _relative_path(filename: str) -> str:
    """把绝对路径转成相对项目根的短路径（便于阅读）。"""
    try:
        if not filename:
            return "<未知>"
        if filename.startswith("<"):
            return filename
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        full = os.path.abspath(filename)
        if full.startswith(root + os.sep):
            return os.path.relpath(full, root)
        return filename
    except Exception:  # noqa: BLE001
        return _safe(filename, "<未知>")


def _source_line(filename: str, lineno: int) -> str:
    """尽力取到源码行（源码不在磁盘上时返回空串）。"""
    try:
        if not filename or filename.startswith("<"):
            return ""
        with open(filename, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        if 1 <= lineno <= len(lines):
            return lines[lineno - 1].rstrip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def format_frames(exc_tb) -> List[Dict[str, Any]]:
    """从 traceback 对象抽取全部栈帧信息。

    不依赖源码文件是否存在——这正是打包版报告缺源码行的根因。

    Returns:
        list[dict]: 每帧含 ``index`` / ``file`` / ``line`` / ``func`` /
        ``source``（源码行，可能为空）/ ``display``（单行可读表示）。
    """
    frames: List[Dict[str, Any]] = []
    try:
        tb = exc_tb
        index = 0
        while tb is not None:
            index += 1
            try:
                filename = _safe(tb.tb_frame.f_code.co_filename, "<未知>")
                func = _safe(tb.tb_frame.f_code.co_name, "<未知>")
                lineno = int(tb.tb_lineno)
            except Exception:  # noqa: BLE001
                filename, func, lineno = "<未知>", "<未知>", 0
            short_file = _relative_path(filename)
            source = _source_line(filename, lineno)
            frames.append({
                "index": index,
                "file": short_file,
                "line": lineno,
                "func": func,
                "source": source,
                "display": "%s:%d in %s" % (short_file, lineno, func),
            })
            tb = tb.tb_next
    except Exception:  # noqa: BLE001
        pass
    return frames


def _collect_exception_chain(exc_value) -> List[Dict[str, str]]:
    """收集异常链（cause / context）。"""
    chain: List[Dict[str, str]] = []
    try:
        seen = set()
        current = exc_value
        depth = 0
        while current is not None and depth < 10:
            depth += 1
            try:
                ident = id(current)
            except Exception:  # noqa: BLE001
                ident = depth
            if ident in seen:
                break
            seen.add(ident)
            chain.append({
                "type": type(current).__name__,
                "message": _safe(current),
            })
            nxt = getattr(current, "__cause__", None)
            if nxt is None:
                nxt = getattr(current, "__context__", None)
                if nxt is not None and not getattr(current, "__suppress_context__", False):
                    chain[-1]["note"] = "（隐式上下文）"
            current = nxt
    except Exception:  # noqa: BLE001
        pass
    return chain


def _collect_locals(exc_tb) -> List[Tuple[str, str]]:
    """顶层帧的局部变量快照（最内层帧）。"""
    result: List[Tuple[str, str]] = []
    try:
        tb = exc_tb
        last = tb
        while tb is not None:
            last = tb
            tb = tb.tb_next
        if last is None:
            return result
        loc = last.tb_frame.f_locals
        for key in sorted(loc.keys()):
            if len(result) >= _MAX_LOCALS:
                break
            if key.startswith("__"):
                continue
            try:
                result.append((key, _short(loc[key])))
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return result


def _collect_runtime_context(main_window) -> Dict[str, str]:
    """从主窗口抓取运行时上下文（任何一项失败都不影响其余）。"""
    ctx: Dict[str, str] = {}

    def put(key: str, getter) -> None:
        try:
            ctx[key] = _safe(getter())
        except Exception:  # noqa: BLE001
            ctx[key] = "<不可用>"

    put("当前打开的文件", lambda: getattr(main_window, "current_file", None) or "（无）")
    put("文档类型", lambda: getattr(main_window, "current_doc_kind", None) or "（无）")
    put("当前页码", lambda: getattr(main_window, "current_page", None))
    put("窗口尺寸", lambda: "%sx%s" % (
        main_window.width(), main_window.height()) if main_window is not None else "（无）")
    put("批注模式", lambda: "是" if getattr(main_window, "annotation_active", False) else "否")
    put("放映模式", lambda: "是" if getattr(main_window, "_slideshow_mode", False) else "否")
    put("GPU 加速", lambda: "开" if getattr(main_window, "_gpu_enabled", False) else "关")
    put("材质状态", lambda: "Acrylic" if getattr(main_window, "_gpu_mica_active", False) else "无")
    put("模糊透明开关", lambda: (
        "开" if main_window.config.is_blur_transparent() else "关")
        if main_window is not None and getattr(main_window, "config", None) is not None
        else "（不可用）")
    return ctx


def _collect_log_tail(lines: int = _LOG_TAIL_LINES) -> List[str]:
    """读取程序日志尾部（崩溃前发生了什么，往往比异常本身更关键）。"""
    out: List[str] = []
    try:
        from utils.boot_log import log_path
        path = log_path()
        if not os.path.exists(path):
            return out
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            out = fh.read().splitlines()[-lines:]
    except Exception:  # noqa: BLE001
        pass
    return out


def _collect_environment() -> Dict[str, str]:
    """运行环境信息。"""
    env: Dict[str, str] = {}
    env["Python版本"] = sys.version.split("] ")[-1] if "] " in sys.version else sys.version
    env["操作系统"] = "%s %s" % (sys.platform, os.name)
    env["程序路径"] = _safe(sys.argv[0] if sys.argv else "（未知）")
    try:
        # ⚠️ PySide6 的 QtCore **没有** QT_VERSION_STR（只有 __version__ /
        #    qVersion()），统一由 utils.qt_binding 归一化后提供。
        from utils.qt_binding import BACKEND as _BACKEND, QT_VERSION_STR as _QVER
        if _QVER:
            env["Qt版本"] = "%s（%s）" % (_QVER, _BACKEND)
        else:
            env["Qt版本"] = "（未知）"
    except Exception:  # noqa: BLE001
        env["Qt版本"] = "（未知）"
    env["打包状态"] = "已打包（无源码文件）" if getattr(sys, "frozen", False) else "源码运行"
    try:
        from utils.version import VERSION_STRING
        env["程序版本"] = VERSION_STRING
    except Exception:  # noqa: BLE001
        env["程序版本"] = "（未知）"
    try:
        from utils.version import BUILD
        env["构建号"] = BUILD
    except Exception:  # noqa: BLE001
        env["构建号"] = "（未知）"
    try:
        env["工作目录"] = os.getcwd()
    except Exception:  # noqa: BLE001
        env["工作目录"] = "（不可用）"
    return env


def collect_crash_info(exc_type, exc_value, exc_tb,
                       main_window=None) -> Dict[str, Any]:
    """收集一份完整的崩溃信息。

    Args:
        exc_type / exc_value / exc_tb: 标准异常三元组。
        main_window: 主窗口对象（可为 None），用于抓运行时上下文。

    Returns:
        dict: 包含 ``summary`` / ``frames`` / ``chain`` / ``locals`` /
        ``context`` / ``environment`` / ``log_tail`` / ``traceback_text``。
    """
    info: Dict[str, Any] = {}
    try:
        info["summary"] = "%s: %s" % (_safe(exc_type.__name__, "Exception"),
                                      _safe(exc_value))
    except Exception:  # noqa: BLE001
        info["summary"] = "（异常信息不可用）"
    try:
        info["exception_type"] = _safe(exc_type.__name__, "Exception")
        info["exception_message"] = _safe(exc_value)
    except Exception:  # noqa: BLE001
        info["exception_type"] = "Exception"
        info["exception_message"] = "（不可用）"
    info["frames"] = format_frames(exc_tb)
    info["chain"] = _collect_exception_chain(exc_value)
    info["locals"] = _collect_locals(exc_tb)
    info["context"] = _collect_runtime_context(main_window)
    info["environment"] = _collect_environment()
    info["log_tail"] = _collect_log_tail()
    try:
        info["traceback_text"] = "".join(
            traceback.format_exception(exc_type, exc_value, exc_tb))
    except Exception:  # noqa: BLE001
        info["traceback_text"] = "（traceback 不可用）"
    info["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        if info["frames"]:
            top = info["frames"][-1]
            info["location"] = "%s:%d（%s）" % (top["file"], top["line"], top["func"])
        else:
            info["location"] = "（未知）"
    except Exception:  # noqa: BLE001
        info["location"] = "（未知）"
    return info


# ── 渲染 ────────────────────────────────────────────────────────────


def _esc(text: Any) -> str:
    return _html.escape(_safe(text))


def _table(rows: List[Tuple[str, Any]]) -> str:
    if not rows:
        return "<p class='muted'>（无）</p>"
    parts = ["<table>"]
    for key, value in rows:
        parts.append("<tr><td>%s</td><td>%s</td></tr>" % (_esc(key), _esc(value)))
    parts.append("</table>")
    return "".join(parts)


def build_html_report(info: Dict[str, Any], title: str = "程序崩溃报告") -> str:
    """把崩溃信息渲染成一份排版清晰的 HTML 报告。"""
    frames = info.get("frames") or []
    chain = info.get("chain") or []
    locals_ = info.get("locals") or []
    context = info.get("context") or {}
    env = info.get("environment") or {}
    log_tail = info.get("log_tail") or []

    frame_rows = []
    for f in frames:
        src = f.get("source") or ""
        frame_rows.append(
            "<tr><td class='num'>%d</td><td class='mono'>%s</td>"
            "<td class='num'>%d</td><td class='mono'>%s</td>"
            "<td class='src mono'>%s</td></tr>"
            % (f.get("index", 0), _esc(f.get("file")), f.get("line", 0),
               _esc(f.get("func")), _esc(src)))

    chain_html = ""
    if len(chain) > 1:
        items = "".join(
            "<li><b>%s</b>: %s%s</li>"
            % (_esc(c.get("type")), _esc(c.get("message")),
               (" <span class='muted'>%s</span>" % _esc(c.get("note")))
               if c.get("note") else "")
            for c in chain)
        chain_html = ("<div class='card'><div class='label'>异常链"
                      "（由内到外）</div><ul class='chain'>%s</ul></div>"
                      % items)

    locals_html = ""
    if locals:
        rows = "".join("<tr><td class='mono'>%s</td><td class='mono'>%s</td></tr>"
                        % (_esc(k), _esc(v)) for k, v in locals)
        locals_html = ("<div class='card'><div class='label'>"
                       "顶层帧局部变量快照</div><table>%s</table></div>" % rows)

    log_html = ""
    if log_tail:
        log_html = ("<div class='card'><div class='label'>"
                    "崩溃前最近的程序日志（最后 %d 行）</div><pre>%s</pre></div>"
                    % (len(log_tail), _esc("\n".join(log_tail))))

    tb_html = ("<div class='card'><div class='label'>原始 traceback</div>"
               "<pre>%s</pre></div>" % _esc(info.get("traceback_text", "")))

    return """<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%s - Lake View</title>
<style>
*{box-sizing:border-box}
body{font-family:"Microsoft YaHei UI","Segoe UI",sans-serif;background:#f2f3f5;
     margin:0;padding:24px;color:#1c1c1e}
.card{background:#fff;border-radius:10px;padding:20px 22px;margin-bottom:16px;
      box-shadow:0 1px 4px rgba(0,0,0,.09);border:1px solid #e6e8eb}
h1{color:#c62828;margin:0 0 6px;font-size:20px}
h2{font-size:14px;color:#4a4a4f;margin:0 0 10px;font-weight:600;
   letter-spacing:.3px}
.meta{color:#78787d;font-size:13px;margin:0}
.muted{color:#8e8e93;font-size:12px}
.label{color:#6b6b70;font-size:12px;margin-bottom:8px;font-weight:600;
       text-transform:none}
.sum{color:#c62828;font-weight:600;font-size:15px;margin:0 0 6px;word-break:break-all}
.loc{color:#48484d;font-size:13px;margin:0}
pre{background:#1e1f22;color:#d6d6d8;padding:14px 16px;border-radius:8px;
    overflow-x:auto;font-size:12px;line-height:1.55;white-space:pre-wrap;
    word-break:break-all;max-height:420px;overflow-y:auto}
table{border-collapse:collapse;width:100%}
td{padding:5px 8px;border-bottom:1px solid #f0f0f2;font-size:13px;
   vertical-align:top}
td:first-child{width:132px;color:#6b6b70}
tr:last-child td{border-bottom:none}
.mono{font-family:Consolas,"Cascadia Mono",monospace}
.num{color:#8e8e93;width:36px;text-align:right}
.src{color:#5a5a60;width:38%%}
.chain{margin:0;padding-left:20px;font-size:13px;line-height:1.8}
.badge{display:inline-block;background:#fdecea;color:#c62828;border-radius:5px;
       padding:2px 8px;font-size:12px;margin-right:8px}
</style></head>
<body>
<div class="card">
  <h1>⚠ %s</h1>
  <p class="meta">生成时间 %s · %s</p>
</div>

<div class="card">
  <h2>错误摘要</h2>
  <p class="sum">%s</p>
  <p class="loc">发生位置：<span class="mono">%s</span></p>
</div>

<div class="card">
  <h2>运行时上下文</h2>
  %s
</div>

<div class="card">
  <h2>系统与运行环境</h2>
  %s
</div>

<div class="card">
  <h2>完整调用栈（%d 帧）</h2>
  <table>
    <tr><td class="num'">#</td><td class="mono'>文件</td><td class="num">行</td>
        <td class="mono'>函数</td><td class="src mono'>源码</td></tr>
    %s
  </table>
</div>

%s
%s
%s
%s
</body></html>""" % (
        _esc(title), _esc(title), _esc(info.get("generated_at", "")),
        _esc(env.get("程序版本", "")), _esc(info.get("summary", "")),
        _esc(info.get("location", "")),
        _table(list(context.items())),
        _table(list(env.items())),
        len(frames),
        "".join(frame_rows),
        chain_html,
        locals_html,
        log_html,
        tb_html,
    )


def build_text_report(info: Dict[str, Any], title: str = "程序崩溃报告") -> str:
    """把崩溃信息渲染成纯文本报告。"""
    lines: List[str] = []
    lines.append("=" * 66)
    lines.append("%s - Lake View" % title)
    lines.append("生成时间: %s" % info.get("generated_at", ""))
    lines.append("=" * 66)
    lines.append("")
    lines.append("【错误摘要】")
    lines.append("  %s" % info.get("summary", ""))
    lines.append("  发生位置: %s" % info.get("location", ""))
    lines.append("")
    lines.append("【运行时上下文】")
    for key, value in (info.get("context") or {}).items():
        lines.append("  %-18s %s" % (key + ":", value))
    lines.append("")
    lines.append("【系统与运行环境】")
    for key, value in (info.get("environment") or {}).items():
        lines.append("  %-18s %s" % (key + ":", value))
    lines.append("")
    lines.append("【完整调用栈】")
    for f in info.get("frames") or []:
        lines.append("  #%-2d %s:%d in %s" % (f.get("index", 0), f.get("file", ""),
                                            f.get("line", 0), f.get("func", "")))
        if f.get("source"):
            lines.append("       | %s" % f["source"])
    chain = info.get("chain") or []
    if len(chain) > 1:
        lines.append("")
        lines.append("【异常链】")
        for c in chain:
            lines.append("  %s: %s" % (c.get("type"), c.get("message")))
    locals_ = info.get("locals") or []
    if locals_:
        lines.append("")
        lines.append("【顶层帧局部变量】")
        for key, value in locals_:
            lines.append("  %-22s = %s" % (key, value))
    log_tail = info.get("log_tail") or []
    if log_tail:
        lines.append("")
        lines.append("【崩溃前最近的程序日志】")
        lines.extend("  " + l for l in log_tail)
    lines.append("")
    lines.append("【原始 traceback】")
    lines.append(info.get("traceback_text", ""))
    return "\n".join(lines)
