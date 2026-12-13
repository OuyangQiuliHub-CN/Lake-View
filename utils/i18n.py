#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""应用多语言支持：简体中文 / 繁體中文 / English。

## 为什么用「词典 + 控件树遍历」而不是 Qt Linguist

本项目 UI 文本是**直接写简体中文**的（约 1252 条独立字符串，从未用 ``self.tr()``
包裹）。若按 Qt 标准流程逐处改成 ``self.tr()`` 再 ``pyside6-lupdate`` 提取，
改动面 1200+ 处、极易漏，而且 ``utils/`` 下很多类不是 ``QObject``，没有 ``tr``。

因此这里采用**外挂式**方案：

* **静态 UI**（菜单、按钮、标签、页签、下拉项、占位符、提示）——窗口构建完成后
  由 :func:`translate_widget_tree` 统一替换；
* **动态文本**（状态栏、对话框里拼出来的句子）——调用点显式用 :func:`tr`。

词典的 key 是**简体中文原文**，所以只需维护「繁中」「英文」两张表。

## 语言切换为什么要求重启

翻译是就地替换控件文本。若允许运行时来回切，必须先把每段原文缓存回控件
（繁中 → 英文时，``tr()`` 拿到的是繁中，查不到表就 fallback 成繁中，越切越乱）。
重启是最可靠的做法，代价只是一次启动时间。
"""
from __future__ import annotations

from typing import Any, Dict

LANG_ZH_CN = "zh_CN"
LANG_ZH_TW = "zh_TW"
LANG_EN = "en"

#: 支持的语言及其显示名（显示名本身不翻译，方便在任意当前语言下认出）
LANGUAGES = (
    (LANG_ZH_CN, "简体中文"),
    (LANG_ZH_TW, "繁體中文"),
    (LANG_EN, "English"),
)
LANGUAGE_CODES = tuple(code for code, _ in LANGUAGES)

_current = LANG_ZH_CN
_tables: Dict[str, Dict[str, str]] = {}


def _lang_dirs() -> list:
    """语言包目录查找顺序（先命中先用，全部不存在才退内置表）。

    ① ``~/.lake_view/langs`` —— 用户自定义，优先级最高：想改某个译法
       不必等发版，放一个同名 JSON 覆盖即可；
    ② 安装目录 ``_internal/langs`` / ``langs``（PyInstaller onedir/onefile）；
    ③ 源码树 ``langs/``（开发期）。
    """
    import os as _os
    import sys as _sys
    dirs = [_os.path.join(_os.path.expanduser("~"), ".lake_view", "langs")]
    if getattr(_sys, "frozen", False):
        exe_dir = _os.path.dirname(_sys.executable)
        dirs.append(_os.path.join(exe_dir, "_internal", "langs"))
        dirs.append(_os.path.join(exe_dir, "langs"))
        meipass = getattr(_sys, "_MEIPASS", "")
        if meipass:
            dirs.append(_os.path.join(meipass, "langs"))
    else:
        root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        dirs.append(_os.path.join(root, "langs"))
    return dirs


def _load_json_pack(code: str) -> Dict[str, str]:
    """读 ``langs/<code>.json``；坏文件/缺字段一律返回空表（不抛异常）。"""
    import json as _json
    import os as _os
    for folder in _lang_dirs():
        path = _os.path.join(folder, "%s.json" % code)
        try:
            if not _os.path.isfile(path):
                continue
            data = _json.load(open(path, "r", encoding="utf-8"))
            table = data.get("table") if isinstance(data, dict) else None
            if isinstance(table, dict) and table:
                return {str(k): str(v) for k, v in table.items()}
        except Exception:  # noqa: BLE001 - 坏语言包跳过，继续找下一个目录
            continue
    return {}


def _load_tables() -> Dict[str, Dict[str, str]]:
    """惰性加载翻译表：**外置 JSON 语言包优先**，缺失时退回内置 .py 表。

    这样程序发布后仍可热修译法（用户放 JSON 到 ~/.lake_view/langs），
    同时保证打包漏带 langs/ 时界面至少不会变成乱码或空白。
    """
    global _tables
    if _tables:
        return _tables
    tables: Dict[str, Dict[str, str]] = {}
    builtin = {LANG_ZH_TW: ("utils.i18n_zh_TW", "tw"),
               LANG_EN: ("utils.i18n_en", "en")}
    for code in (LANG_ZH_TW, LANG_EN):
        table = _load_json_pack(code)
        if not table:
            mod_name, _ = builtin[code]
            try:
                mod = __import__(mod_name, fromlist=["TABLE"])
                table = dict(getattr(mod, "TABLE", {}) or {})
            except Exception:  # noqa: BLE001 - 退化为原文
                table = {}
        tables[code] = table
    _tables = tables
    return _tables


def set_language(code: str) -> None:
    """设置当前语言（未知值一律回退简体中文）。"""
    global _current
    _current = str(code or LANG_ZH_CN)
    if _current not in LANGUAGE_CODES:
        _current = LANG_ZH_CN


def get_language() -> str:
    return _current


def is_default_language() -> bool:
    """是否简体中文（源语言）——此时无需任何翻译。"""
    return _current == LANG_ZH_CN


def tr(text: str) -> str:
    """把简体中文原文翻成当前语言；查不到就原样返回。

    注意：**空串、纯 ASCII、含 HTML 标记的整段文本**都会原样返回——
    宁可显示中文，也不能显示翻译表里没有的乱码。
    """
    if not text or _current == LANG_ZH_CN:
        return text
    table = _load_tables().get(_current) or {}
    return table.get(text, text)


def table_size(code: str) -> int:
    """某语言的词条数（供设置页显示「已翻译 N 条」，也便于自检）。"""
    return len((_load_tables().get(code) or {}))


def coverage() -> Dict[str, int]:
    """各语言词条数，键为语言代码。"""
    return {code: table_size(code) for code in LANGUAGE_CODES}


def translate_widget_tree(root: Any) -> int:
    """遍历控件树，把静态文本替换为当前语言。返回替换次数。

    覆盖范围（这是用户**看得到**的全部静态文本）：
      ``QPushButton / QCheckBox / QRadioButton / QToolButton / QGroupBox`` 的
      ``text()``；``QLabel`` 的 ``text()``；``QLineEdit`` 的 ``placeholderText()``；
      ``QTabWidget`` 的每个页签；``QComboBox`` 的每个选项；``QAction`` 的
      ``text()`` / ``toolTip()``；``QMenu`` 的 ``title()``；以及所有控件的
      ``windowTitle()`` / ``toolTip()``。

    ⚠️ 对已经释放的 C++ 对象访问会抛 ``RuntimeError``——逐个 try/except 跳过，
    否则设置页关闭后再翻译会整树崩掉（本项目的 qt_safe 也处理同类问题）。
    """
    if is_default_language():
        return 0

    from gui._qt_compat import (  # 延迟导入：让 utils 可在无 Qt 环境被导入
        QAction,
        QCheckBox,
        QComboBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QMenu,
        QPushButton,
        QRadioButton,
        QTabWidget,
        QToolButton,
        QWidget,
    )

    count = 0

    def _swap_text(obj: Any) -> None:
        nonlocal count
        try:
            raw = obj.text()
        except (RuntimeError, AttributeError):
            return
        if not raw:
            return
        new = tr(raw)
        if new != raw:
            try:
                obj.setText(new)
                count += 1
            except (RuntimeError, AttributeError):
                pass

    widgets = []
    try:
        widgets = list(root.findChildren(QWidget))
    except (RuntimeError, AttributeError):
        return 0

    text_like = (QPushButton, QCheckBox, QRadioButton, QToolButton, QGroupBox, QLabel)
    for w in widgets:
        try:
            if isinstance(w, text_like):
                _swap_text(w)
            elif isinstance(w, QLineEdit):
                ph = w.placeholderText()
                if ph:
                    new = tr(ph)
                    if new != ph:
                        w.setPlaceholderText(new)
                        count += 1
            elif isinstance(w, QTabWidget):
                for i in range(w.count()):
                    raw = w.tabText(i)
                    if raw:
                        new = tr(raw)
                        if new != raw:
                            w.setTabText(i, new)
                            count += 1
            elif isinstance(w, QComboBox):
                for i in range(w.count()):
                    raw = w.itemText(i)
                    if raw:
                        new = tr(raw)
                        if new != raw:
                            w.setItemText(i, new)
                            count += 1
            # 窗口标题与提示对所有控件都适用
            try:
                title = w.windowTitle()
                if title:
                    new = tr(title)
                    if new != title:
                        w.setWindowTitle(new)
                        count += 1
                tip = w.toolTip()
                if tip:
                    new = tr(tip)
                    if new != tip:
                        w.setToolTip(new)
                        count += 1
            except (RuntimeError, AttributeError):
                pass
        except (RuntimeError, AttributeError):
            continue

    try:
        for action in root.findChildren(QAction):
            try:
                raw = action.text()
                if raw:
                    new = tr(raw)
                    if new != raw:
                        action.setText(new)
                        count += 1
                tip = action.toolTip()
                if tip:
                    new = tr(tip)
                    if new != tip:
                        action.setToolTip(new)
                        count += 1
                # QAction 里的子菜单标题
                menu = action.menu()
                if menu is not None:
                    title = menu.title()
                    if title:
                        new = tr(title)
                        if new != title:
                            menu.setTitle(new)
                            count += 1
            except (RuntimeError, AttributeError):
                continue
    except (RuntimeError, AttributeError):
        pass

    # 菜单栏顶层菜单（部分实现不在 findChildren(QAction) 的可达范围里）
    try:
        bar = root.menuBar()
        for menu in bar.findChildren(QMenu):
            title = menu.title()
            if title:
                new = tr(title)
                if new != title:
                    menu.setTitle(new)
                    count += 1
    except (RuntimeError, AttributeError):
        pass

    return count
