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

## 语言包从哪来（`.lag` 扩展包）

自 v1 起译表来自 **`.lag` 扩展包**（ZIP，内含 `manifest.json` + `lang.json`），
规格见 ``docs/语言包格式.md``；校验 / 扫描 / 安装 / 卸载统一住在
:mod:`utils.lang_pack`。本模块只负责「按 code 取表 + 查表」：

* 目录优先级：``~/.lake_view/langs`` → ``_internal/langs`` → ``langs``；
* 兼容期兜底：``langs/*.json``（旧格式，只读）→ 内置 ``.py`` 表；
* ``zh_CN`` 是源语言，表恒为空（:func:`is_default_language` 直接短路）。
"""
from __future__ import annotations

from typing import Any, Dict

LANG_ZH_CN = "zh-CN"
LANG_ZH_TW = "zh-TW"
LANG_EN = "en-US"

#: **兼容保留**的静态语言表（历史上是下拉框数据源）。
#: 现在语言列表以 :func:`installed_languages`（扫描 `.lag`）为准，见规格 §7；
#: code 一律是 BCP-47（v2 §0）。
LANGUAGES = (
    (LANG_ZH_CN, "简体中文"),
    (LANG_ZH_TW, "繁體中文"),
    (LANG_EN, "English"),
)
LANGUAGE_CODES = tuple(code for code, _ in LANGUAGES)

#: 内置 `.py` 兜底表：打包漏带 `.lag` / 译表被清空时至少还能显示译文
_PY_FALLBACK = {
    LANG_ZH_TW: "utils.i18n_zh_TW",
    LANG_EN: "utils.i18n_en",
}

#: 旧版裸 JSON 语言包的文件名（规格 §2 第 4 条，只读兜底）。
#: 新 code 与旧文件名的映射：``en-US`` 当年叫 ``en.json``。
_LEGACY_JSON_NAMES = {
    "zh-CN": ("zh_CN", "zh-cn"),
    "zh-TW": ("zh_TW", "zh-tw"),
    "en-US": ("en", "en_US", "en-us"),
}

_current = LANG_ZH_CN
_tables: Dict[str, Dict[str, str]] = {}


def _lang_dirs() -> list:
    """语言包目录查找顺序（先命中先用）。

    ① ``~/.lake_view/langs`` —— 用户安装的语言包，优先级最高（可覆盖内置译法）；
    ② 安装目录 ``_internal/langs`` / ``langs``（PyInstaller onedir/onefile）；
    ③ 源码树 ``langs/``（开发期）。

    目录规则住在 ``utils/lang_pack``（校验/安装/扫描同一来源），这里只转发。
    """
    try:
        from utils.lang_pack import lang_dirs
        return list(lang_dirs())
    except Exception:  # noqa: BLE001 - 极早期导入失败也要能退到空表
        import os as _os
        return [_os.path.join(_os.path.expanduser("~"), ".lake_view", "langs")]


def _load_json_pack(code: str) -> Dict[str, str]:
    """兼容期兜底：读裸 ``langs/<code>.json``（无 manifest 的旧格式）。

    规格 §2 第 4 条：旧 JSON **只读兜底、不再提供导入**。坏文件一律返回
    空表（不抛异常）。旧文件用下划线命名（``zh_TW.json`` / ``en.json``），
    这里按 :data:`_LEGACY_JSON_NAMES` 同时试几种写法。
    """
    import json as _json
    import os as _os
    stems = [code] + list(_LEGACY_JSON_NAMES.get(code, ()))
    for folder in _lang_dirs():
        for stem in stems:
            path = _os.path.join(folder, "%s.json" % stem)
            try:
                if not _os.path.isfile(path):
                    continue
                with open(path, "r", encoding="utf-8-sig") as fh:
                    data = _json.load(fh)
                table = data.get("table") if isinstance(data, dict) else None
                if isinstance(table, dict) and table:
                    return {str(k): str(v) for k, v in table.items()}
            except Exception:  # noqa: BLE001 - 坏语言包跳过，继续找下一个目录
                continue
    return {}


def _load_lag_table(code: str) -> Dict[str, str]:
    """读已安装的 ``<code>.lag``（ZIP 内 ``lang.json``）；坏包返回空表。"""
    try:
        from utils.lang_pack import load_table_by_code
        return load_table_by_code(code)
    except Exception:  # noqa: BLE001 - 任何异常都退化为原文
        return {}


def installed_languages() -> list:
    """已安装语言包：``[(code, name, builtin)]``（规格 §7）。

    数据源是两个目录里的 ``*.lag``（读 manifest.json）；简体中文永远在列表里
    （内置、不可卸载、表可为空）。
    """
    try:
        from utils.lang_pack import installed_languages as _installed
        return list(_installed())
    except Exception:  # noqa: BLE001 - 扫描失败退回内置三种
        return [(code, name, code == LANG_ZH_CN) for code, name in LANGUAGES]


def installed_codes() -> list:
    """已安装语言包的语言代码（保持列表顺序）。"""
    return [code for code, _name, _builtin in installed_languages()]


def _load_tables() -> Dict[str, Dict[str, str]]:
    """惰性加载翻译表：**外置 `.lag` 优先**，其次旧 JSON，最后内置 .py 表。

    优先级与规格 §2 一致；三级兜底保证打包漏带语言包时界面至少不会变空白：
    ``.lag``（安装物） → ``langs/*.json``（旧格式只读兜底） → ``.py`` 表。
    """
    global _tables
    if _tables:
        return _tables
    tables: Dict[str, Dict[str, str]] = {}
    codes = [code for code in installed_codes()]
    # 内置 .py 兜底：即使两个目录都没有对应语言包，也把这两种表的 code 纳入
    for code in (LANG_ZH_TW, LANG_EN):
        if code not in codes:
            codes.append(code)
    for code in codes:
        if code == LANG_ZH_CN:
            # 源语言：原文即译文，表恒为空（is_default_language 短路）
            tables[code] = {}
            continue
        table = _load_lag_table(code)
        if not table:
            table = _load_json_pack(code)
        if not table and code in _PY_FALLBACK:
            try:
                mod = __import__(_PY_FALLBACK[code], fromlist=["TABLE"])
                table = dict(getattr(mod, "TABLE", {}) or {})
            except Exception:  # noqa: BLE001 - 退化为原文
                table = {}
        tables[code] = table
    _tables = tables
    return _tables


def reload_tables() -> None:
    """清空译表缓存（安装 / 卸载语言包后调用，让同进程也能看到新包）。"""
    global _tables
    _tables = {}


def set_language(code: str) -> None:
    """设置当前语言（未安装的 code 一律回退简体中文）。

    入参可写任意旧写法（``zh_CN`` / ``zh_TW`` / ``en``），先按 BCP-47 归一化
    再匹配（规格 v2 §0）——这样旧配置文件里的值无需迁移。
    """
    global _current
    try:
        from utils.lang_pack import normalize_code
        norm = normalize_code(code) or LANG_ZH_CN
    except Exception:  # noqa: BLE001 - 极早期导入失败按原值处理
        norm = str(code or LANG_ZH_CN).strip() or LANG_ZH_CN
    if norm == LANG_ZH_CN:
        _current = norm
        return
    try:
        codes = {c.lower() for c in installed_codes()}
    except Exception:  # noqa: BLE001 - 扫描失败按历史静态表判定
        codes = {c.lower() for c in LANGUAGE_CODES}
    _current = norm if norm.lower() in codes else LANG_ZH_CN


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
    try:
        from utils.lang_pack import normalize_code
        norm = normalize_code(code) or str(code)
    except Exception:  # noqa: BLE001
        norm = str(code)
    return len((_load_tables().get(norm) or {}))


def coverage() -> Dict[str, int]:
    """各已安装语言的词条数，键为语言代码。"""
    return {code: table_size(code) for code in installed_codes()}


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
