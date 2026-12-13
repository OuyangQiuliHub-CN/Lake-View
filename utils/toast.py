#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现代 Windows 通知（Toast）：语言包安装后的「是否立即应用」提示。

## 三个硬前提（缺任一，Toast 会被**静默丢弃**——不报错、不显示）

1. 进程设置了 AUMID：``SetCurrentProcessExplicitAppUserModelID("lakeview.viewer.1")``
   （`gui/lake_view.py` 启动时已设）；
2. **开始菜单/桌面快捷方式带同一个 AppUserModelID**（`LakeViewInstaller.iss`
   的 `[Icons]` 已加 `AppUserModelID: "lakeview.viewer.1"`）；
3. 用户在系统里没有关闭本应用的通知（「设置 → 通知」）。

第 2 条是最容易漏的：iss 里不写 `AppUserModelID`，Toast 永远不出现，而且
`show()` 返回成功、不抛异常 —— 只能靠真机观察才能发现。这轮就是这样踩到的。

## 按钮的边界（必须如实告知用户）

Toast 的「应用 / 稍后」按钮通过 ``ToastNotification.Activated`` 事件回调，
**只有本进程存活时才收得到**。程序退出后点按钮不会有任何反应——那需要注册
COM 激活器（面向 MSIX/AppX 模型），工程量与安全软件拦截风险都很大。

因此设计上：Toast 负责**询问**，真正的写入由程序内的确认框完成（见 §10）。

## 依赖

``winrt-runtime`` + ``winrt-Windows.UI.Notifications`` + ``winrt-Windows.Data.Xml.Dom``。
PyInstaller 必须在 spec 的 ``hiddenimports`` 里显式列出——winrt 是运行时动态加载的，
静态分析扫不到（打包后 Toast 会整体失效）。
"""
from __future__ import annotations

import os
import sys
from typing import Any, Callable, Optional
from xml.sax.saxutils import escape

AUMID = "lakeview.viewer.1"

_last_error = ""


def last_error() -> str:
    """最近一次发送失败的原因（成功时为空串）。供日志与设置页诊断。"""
    return _last_error


def _app_icon_png() -> Optional[str]:
    """找一个能用于 Toast 的图标（PNG 优先，Toast 不接受 ICO）。"""
    candidates = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, "_internal", "view_icon.png"))
        candidates.append(os.path.join(exe_dir, "_internal", "error_icon.png"))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.extend([
        os.path.join(root, "_internal", "view_icon.png"),
        os.path.join(root, "view_icon.png"),
        os.path.join(root, "error_icon.png"),
    ])
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _toast_xml(title: str, body: str, apply_text: str, later_text: str,
               icon_path: Optional[str]) -> str:
    """拼 Toast XML。文案必须转义（中文原文里可能含 < > &）。"""
    image = ""
    if icon_path:
        # Toast 的图片必须 file:/// URI，且路径要正斜杠
        uri = "file:///" + os.path.abspath(icon_path).replace("\\", "/")
        image = ('<image placement="appLogoOverride" hint-crop="none" src="%s"/>'
                 % escape(uri, {'"': "&quot;"}))
    return (
        '<toast activationType="foreground" scenario="reminder">'
        '<visual><binding template="ToastGeneric">'
        '<text>%s</text><text>%s</text>%s'
        '</binding></visual>'
        '<actions>'
        '<action content="%s" arguments="action=apply"/>'
        '<action content="%s" arguments="action=later"/>'
        '</actions>'
        '</toast>'
    ) % (escape(title), escape(body), image,
         escape(apply_text, {'"': "&quot;"}),
         escape(later_text, {'"': "&quot;"}))


def show_langpack_toast(code: str, name: str, title: str, body: str,
                        apply_text: str, later_text: str,
                        on_action: Optional[Callable[[str, str], Any]] = None,
                        icon_path: Optional[str] = None) -> bool:
    """发送「语言包已安装」Toast。

    Args:
        code: 语言代码（如 ``zh-TW``），回调时原样带回。
        name: 语言名（如 ``繁體中文``），用于日志。
        title/body/apply_text/later_text: **已按目标语言翻译好**的文案。
        on_action: 回调 ``f(code, action)``，action 为 ``"apply"`` / ``"later"``。
            只在 Toast 激活（点按钮或点通知本体）且进程存活时触发。
            调用方负责切回 GUI 主线程（``utils.qt_safe.defer``）。
        icon_path: 覆盖图标（默认自动找程序图标）。

    Returns:
        bool: 是否成功提交给通知系统。**失败不抛异常**，原因见 :func:`last_error`。
    """
    global _last_error
    _last_error = ""
    try:
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import (
            ToastNotification,
            ToastNotificationManager,
        )
    except Exception as exc:  # noqa: BLE001 - 未打包 winrt 时整体降级
        _last_error = "WinRT 通知组件不可用：%r" % (exc,)
        return False

    try:
        xml_text = _toast_xml(title, body, apply_text, later_text,
                              icon_path or _app_icon_png())
        doc = XmlDocument()
        doc.load_xml(xml_text)
        toast = ToastNotification(doc)
        if on_action is not None:
            def _activated(sender, args):  # noqa: ANN001 - WinRT 回调签名
                try:
                    arguments = str(getattr(args, "arguments", "") or "")
                    action = "later"
                    if "action=apply" in arguments:
                        action = "apply"
                    on_action(code, action)
                except Exception:  # noqa: BLE001 - 回调异常不能影响 Toast
                    pass
            toast.add_activated(_activated)
        notifier = ToastNotificationManager.create_toast_notifier_with_id(AUMID)
        notifier.show(toast)
        return True
    except Exception as exc:  # noqa: BLE001 - AUMID 未注册等
        _last_error = "发送通知失败：%r" % (exc,)
        return False
