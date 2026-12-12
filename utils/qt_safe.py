#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Qt 延迟回调安全工具（防 "wrapped C/C++ object ... has been deleted"）。

背景
----
``QTimer.singleShot(delay, lambda: widget.setVisible(False))`` 这类写法把
**控件**捕获进了延迟回调：一旦窗口在这段时间内被关闭 / 销毁（对话框 3 秒内
关掉、标签页关闭、窗口析构），定时器仍然会触发，回调访问已删除的 C++ 对象，
抛出 ``RuntimeError: wrapped C/C++ object of type X has been deleted``。
崩溃对话框场景下这会二次崩溃，把真正的错误信息彻底掩盖掉。

正确写法（本模块提供）
--------------------
1. **绑定 owner + 守卫**：:func:`safe_call` 先 ``sip.isdeleted(owner)`` 判定，
   已销毁就静默跳过；调用过程中仍可能抛的 ``RuntimeError`` 也被吞掉。
2. **owner 自带的单次 QTimer 成员**：``QTimer(owner)``（owner 必须是 QObject）
   是 owner 的子对象，owner 销毁时 Qt 自动销毁定时器，定时器不再触发。
3. :func:`defer` 是二者的语法糖：``defer(delay_ms, owner, owner.method, *args)``。

约束
----
本模块只做「守卫 + 调用」，不改变任何业务语义；非 Qt 环境下
:func:`is_deleted` 保守返回 ``False``（不阻断调用），保证模块可导入。
"""

from __future__ import annotations

import sys
import traceback
from typing import Any, Callable, Optional

__all__ = [
    "sip_module",
    "is_deleted",
    "safe_call",
    "defer",
    "safe_set_visible",
]


def _load_sip():
    """返回 sip 模块（PyQt6 优先，回退 PyQt5）；都不可用时返回 None。

    ``sip.isdeleted(obj)`` 是判断 C++ 对象是否已被销毁的唯一可靠手段：
    任何对已删除对象的属性访问 / 方法调用都可能抛 ``RuntimeError``。
    """
    try:
        from PyQt6 import sip as _sip  # type: ignore
        return _sip
    except Exception:
        pass
    try:
        from PyQt5 import sip as _sip  # type: ignore
        return _sip
    except Exception:
        return None


# 模块级缓存：sip 只加载一次（每次延迟回调都 import 会明显变慢）
_SIP = _load_sip()


def sip_module():
    """返回已缓存的 sip 模块（供上层做更精细的判定）；不可用时返回 None。"""
    return _SIP


def is_deleted(obj: Any) -> bool:
    """判断 Qt 对象的 C++ 实例是否已被销毁。

    Args:
        obj: 任意对象（通常是 QWidget / QObject 及其子类实例）。

    Returns:
        ``True`` 表示对象已销毁（禁止再调用其方法）；``None`` 视为已销毁。
        sip 不可用或判定异常时返回 ``False``（保守放行，绝不因守卫本身阻断功能）。
    """
    if obj is None:
        return True
    if _SIP is None:
        return False
    try:
        return bool(_SIP.isdeleted(obj))
    except Exception:
        return False


def safe_call(target: Any, fn: Optional[Callable[..., Any]], *args: Any,
              **kwargs: Any) -> bool:
    """在 ``target`` 尚未销毁时调用 ``fn(*args, **kwargs)``。

    典型用法（延迟回调点）::

        QTimer.singleShot(0, lambda: safe_call(self, self._refresh_list))

    Args:
        target: 与本次调用生命周期绑定的 Qt 对象（控件的 owner）。
        fn: 待调用对象（通常是 ``target`` 的方法或绑定了 ``target`` 的可调用体）。
        *args: 传给 ``fn`` 的位置参数。
        **kwargs: 传给 ``fn`` 的关键字参数。

    Returns:
        ``True`` 表示已调用且未抛异常；``False`` 表示被守卫拦下或调用抛异常
        （``RuntimeError`` 静默忽略——那正是「对象已删除」的表现形式）。
    """
    if fn is None or not callable(fn):
        return False
    if is_deleted(target):
        return False
    try:
        fn(*args, **kwargs)
        return True
    except RuntimeError:
        # 对象在判定与调用之间被销毁（竞态），或调用内部误用了已删除控件
        return False
    except Exception:  # noqa: BLE001 - 延迟回调不允许把异常抛回 Qt 事件循环
        try:
            sys.stderr.write("[qt_safe] 延迟回调异常:\n%s\n"
                             % traceback.format_exc())
        except Exception:
            pass
        return False


def safe_set_visible(widget: Any, visible: bool) -> bool:
    """安全地设置控件可见性（已销毁时静默跳过）。

    Args:
        widget: 目标控件（可为 ``None``）。
        visible: 目标可见性。

    Returns:
        bool: 是否真正执行了 ``setVisible``。
    """
    if widget is None:
        return False
    return safe_call(widget, getattr(widget, "setVisible", None), visible)


def defer(delay_ms: int, owner: Any, fn: Optional[Callable[..., Any]],
          *args: Any) -> bool:
    """``delay_ms`` 毫秒后在 owner 仍存活时调用 ``fn(*args)``。

    与 ``QTimer.singleShot(delay_ms, lambda: owner.method())`` 的差别：本函数
    在触发时先校验 owner 未被销毁，因此窗口 / 标签页关闭后不会抛 RuntimeError。
    定时器本身仍由 Qt 持有（不依赖 owner 生命周期），故 owner 销毁后只是
    「空转一次」，不会产生任何控件访问。

    Args:
        delay_ms: 延迟毫秒数。
        owner: 绑定生命周期的 Qt 对象。
        fn: 待调用对象。
        *args: 传给 ``fn`` 的位置参数。

    Returns:
        bool: 是否成功登记定时器（Qt 不可用 / 登记失败返回 False）。
    """
    if fn is None or not callable(fn):
        return False
    try:
        from gui._qt_compat import QTimer
    except Exception:
        return False

    def _run() -> None:
        """定时器回调：owner 已销毁则静默跳过。"""
        safe_call(owner, fn, *args)

    try:
        QTimer.singleShot(int(delay_ms), _run)
        return True
    except Exception:  # noqa: BLE001
        return False
