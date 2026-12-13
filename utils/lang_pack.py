#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``.lag`` 语言包：格式校验、目录扫描、安装与卸载。

规格单一来源：``docs/语言包格式.md``（v1）。

为什么单独成模块
----------------
语言包涉及**三处入口**——命令行 ``--install-lang``、设置页「导入语言包…」、
单实例 IPC 转发——如果每处各写一份校验，规则必然漂移（"设置页能装、
双击却拒绝"）。因此：

* :func:`validate_pack` 是**唯一**实现规格 §1 七条校验的地方，安装时必须
  重新调用（不信调用方）；
* :func:`load_table` 是**宽松**版本（给运行期 :mod:`utils.i18n` 用）：坏包
  不抛异常，跳过该条或整包，绝不拖垮启动（规格 L12）；
* :func:`install_pack` 先写同目录临时文件再 :func:`os.replace` 原子改名，
  失败不留残余（规格 L11）。

本模块**只用标准库**，不导入 Qt —— 这样 :mod:`viewer` 在创建 QApplication
之前就能路由 ``--install-lang``。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# ── 规格 §1 的硬性上限（改这里 = 改规格，请同步文档）──────────────
FORMAT_ID = "lakeview-lang"
FORMAT_VERSION_MAX = 1
MAX_TABLE_ENTRIES = 20000
MAX_ENTRY_CHARS = 2000
MAX_FILE_BYTES = 8 * 1024 * 1024

LANG_FILE_EXT = ".lag"
MANIFEST_NAME = "manifest.json"
TABLE_NAME = "lang.json"
EULA_NAME = "EULA.txt"

#: 兼容期只读兜底：无 manifest 的裸 JSON（规格 §2 第 4 条）。
#: 源码树/旧安装目录里仍有 ``langs/zh_TW.json``、``langs/en.json``。
LEGACY_JSON_EXT = ".json"
LEGACY_JSON_STEMS = {
    "zh-CN": ("zh_CN", "zh-cn"),
    "zh-TW": ("zh_TW", "zh-tw"),
    "en-US": ("en", "en_US", "en-us"),
}
#: 旧 JSON 没有 manifest.name，列表里用这套固定显示名（其余 code 用文件里的
#: ``language`` 字段兜底）
LEGACY_DISPLAY_NAMES = {"zh-CN": "简体中文", "zh-TW": "繁體中文", "en-US": "English"}

BUILTIN_ZH_CN = "zh-CN"
BUILTIN_ZH_CN_NAME = "简体中文"

#: 语言代码：**BCP-47 子集**（规格 v2 §1 第 3 条）。
#: ``^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$``，总长 2–20；旧的下划线写法
#: （``zh_CN``）在读取时归一化为连字符形式。
CODE_PATTERN = r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$"
_CODE_RE = re.compile(CODE_PATTERN)

#: 只有语言主标签（无区域子标签）时的默认区域（规格 v2 §0 / §1 第 3 条）：
#: ``en`` → ``en-US``、``zh`` → ``zh-CN``。
_BARE_LANG_DEFAULTS = {"en": "en-US", "zh": "zh-CN"}


def normalize_code(raw: str) -> str:
    """把任意写法归一化为 BCP-47：``zh_cn``/``ZH-CN`` → ``zh-CN``。

    规则（规格 v2 §0）：下划线转连字符、语言主标签小写、两字母子标签大写、
    其余子标签首字母大写（script 如 ``Hant``）；裸 ``en``/``zh`` 补默认区域。
    无法归一化（空 / 非法字符）时返回空串。
    """
    text = str(raw or "").strip().replace("_", "-")
    if not text:
        return ""
    parts = [p for p in text.split("-") if p]
    if not parts:
        return ""
    lang = parts[0].lower()
    if not (lang.isalpha() and 2 <= len(lang) <= 3):
        return ""
    subs = []
    for sub in parts[1:]:
        if not sub.isalnum():
            return ""
        if len(sub) == 2:
            subs.append(sub.upper())
        else:
            subs.append(sub[:1].upper() + sub[1:].lower())
    if not subs:
        code = _BARE_LANG_DEFAULTS.get(lang, lang)
    else:
        code = "-".join([lang] + subs)
    return code if len(code) <= 20 else ""


def is_valid_code(code: str) -> bool:
    """code 是否是合法 BCP-47（先归一化，再按总长 2–20 校验）。"""
    text = str(code or "").strip().replace("_", "-")
    if not (2 <= len(text) <= 20):
        return False
    return bool(_CODE_RE.match(text)) and bool(normalize_code(text))


def find_legacy_json(folder: str, code: str) -> str:
    """在目录里找同 code 的旧版裸 JSON（``zh_TW.json`` / ``en.json``）。

    旧文件没有 manifest，code 从文件名反推（``en`` → ``en-US``）。
    只读兜底用——规格 §2 第 4 条：**不再提供导入**。
    """
    norm = normalize_code(code)
    if not norm:
        return ""
    stems = [norm] + list(LEGACY_JSON_STEMS.get(norm, ()))
    for stem in stems:
        path = os.path.join(folder, stem + LEGACY_JSON_EXT)
        try:
            if os.path.isfile(path):
                return path
        except OSError:
            return ""
    # 大小写不敏感兜底（Windows 实际不区分，开发机可能区分）
    want = {s.lower() for s in stems}
    try:
        names = os.listdir(folder)
    except OSError:
        return ""
    for fname in names:
        if not fname.lower().endswith(LEGACY_JSON_EXT):
            continue
        if fname[:-len(LEGACY_JSON_EXT)].lower() in want:
            path = os.path.join(folder, fname)
            if os.path.isfile(path):
                return path
    return ""


def _scan_legacy_json(folder: str) -> List[dict]:
    """扫描目录里的旧版裸 JSON（视为只读兼容包，`legacy=True`）。"""
    out: List[dict] = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    builtin = is_builtin_dir(folder)
    for fname in names:
        if not fname.lower().endswith(LEGACY_JSON_EXT):
            continue
        stem = fname[:-len(LEGACY_JSON_EXT)]
        code = normalize_code(stem)
        if not code:
            continue
        path = os.path.join(folder, fname)
        if not os.path.isfile(path):
            continue
        name = LEGACY_DISPLAY_NAMES.get(code) or _legacy_json_name(path) or code
        out.append({"code": code, "name": name,
                    "builtin": code.lower() == BUILTIN_ZH_CN.lower(),
                    "version": "", "path": path, "legacy": True})
    return out


def _legacy_json_name(path: str) -> str:
    """旧 JSON 里的 ``language`` 字段（没有就很空）。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        value = data.get("language") if isinstance(data, dict) else None
        return value.strip() if isinstance(value, str) else ""
    except Exception:  # noqa: BLE001 - 坏文件当无名
        return ""


def find_pack_file(folder: str, code: str) -> str:
    """在目录里按 **大小写不敏感** 的文件名查找 ``<code>.lag``。

    规格 v2：Windows 文件系统大小写不敏感，``EN-us.lag`` 与 ``en-US.lag``
    视为同一个包。命中返回绝对路径，否则返回空串。
    """
    norm = normalize_code(code) or str(code or "").strip()
    if not norm:
        return ""
    exact = os.path.join(folder, norm + LANG_FILE_EXT)
    try:
        if os.path.isfile(exact):
            return exact
    except OSError:
        return ""
    try:
        names = os.listdir(folder)
    except OSError:
        return ""
    want = norm.lower()
    for fname in names:
        if not fname.lower().endswith(LANG_FILE_EXT):
            continue
        stem = fname[:-len(LANG_FILE_EXT)]
        if stem.lower() == want or normalize_code(stem).lower() == want:
            path = os.path.join(folder, fname)
            if os.path.isfile(path):
                return path
    return ""


class LangPackError(Exception):
    """语言包校验失败。``rule`` 为规格 §1 的条目号，``message`` 为具体原因。"""

    def __init__(self, rule: int, message: str):
        self.rule = int(rule)
        self.message = message
        super().__init__("校验第 %d 条失败：%s" % (self.rule, message))


@dataclass
class LangPackInfo:
    """一份通过校验的语言包。"""

    path: str
    code: str
    name: str
    name_zh: str = ""
    author: str = ""
    version: str = ""
    builtin: bool = False
    table: Dict[str, str] = field(default_factory=dict)
    eula: str = ""
    #: v2 可选字段：最低程序版本（``compat``），仅提示，不阻断安装
    compat: str = ""
    #: v2 可选字段：``notification``（Toast 文案覆盖等，见规格 §10）
    notification: Dict[str, str] = field(default_factory=dict)

    @property
    def entry_count(self) -> int:
        return len(self.table)

    def display_name(self) -> str:
        return self.name or self.name_zh or self.code


# ── 目录 ────────────────────────────────────────────────────────────


def user_langs_dir() -> str:
    """用户语言包目录：``%USERPROFILE%\\.lake_view\\langs``。"""
    return os.path.join(os.path.expanduser("~"), ".lake_view", "langs")


def _app_root() -> str:
    """程序根目录（源码树时是仓库根，冻结时是 exe 所在目录）。"""
    import sys

    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def builtin_langs_dirs() -> List[str]:
    """随程序分发的语言包目录（后两个是开发期源码树 / onefile 解包目录）。"""
    import sys

    root = _app_root()
    dirs = [os.path.join(root, "_internal", "langs"), os.path.join(root, "langs")]
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        extra = os.path.join(meipass, "langs")
        if extra not in dirs:
            dirs.append(extra)
    return dirs


def lang_dirs() -> List[str]:
    """查找顺序（同一 ``code`` 以**先命中**为准，规格 §2）。

    ① 用户目录（便于覆盖内置译法）
    ② ``_internal/langs``（安装目录，随安装包分发）
    ③ ``langs``（源码树 / onefile 解包目录）
    """
    dirs = [user_langs_dir()]
    for folder in builtin_langs_dirs():
        if folder not in dirs:
            dirs.append(folder)
    return dirs


def is_builtin_dir(folder: str) -> bool:
    return os.path.abspath(folder) != os.path.abspath(user_langs_dir())


# ── 读取（宽松）────────────────────────────────────────────────────


def _decode_text(raw: bytes) -> str:
    """解码 UTF-8 文本；**必须**容忍 BOM（Windows 记事本存盘会加）。"""
    return bytes(raw).decode("utf-8-sig")


def _read_json_member(zf: zipfile.ZipFile, name: str):
    """读 ZIP 内的 JSON 成员；成员不存在时抛 ``KeyError``。"""
    return json.loads(_decode_text(zf.read(name)))


def read_manifest(path: str) -> Optional[dict]:
    """宽松读取 manifest.json：坏包/缺文件一律返回 None（不抛异常）。"""
    try:
        with zipfile.ZipFile(path) as zf:
            data = _read_json_member(zf, MANIFEST_NAME)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - 扫描期必须容错
        return None


def load_table(path: str) -> Dict[str, str]:
    """宽松读取 ``lang.json`` 的 ``table``（供运行期 i18n 使用）。

    与 :func:`validate_pack` 的差别：**不抛异常**——zip 损坏、JSON 坏了、
    某条 value 不是字符串，都只影响该条/该包，绝不拖垮启动（规格 L12）。
    """
    try:
        with zipfile.ZipFile(path) as zf:
            data = _read_json_member(zf, TABLE_NAME)
    except Exception:  # noqa: BLE001
        return {}
    table = data.get("table") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        return {}
    out: Dict[str, str] = {}
    for key, value in table.items():
        if isinstance(key, str) and isinstance(value, str) and key:
            out[key] = value
    return out


def load_eula(path: str) -> str:
    """读取 ``EULA.txt``；缺失返回空串（安装器据此显示占位文案）。"""
    try:
        with zipfile.ZipFile(path) as zf:
            return _decode_text(zf.read(EULA_NAME))
    except Exception:  # noqa: BLE001
        return ""


def load_table_by_code(code: str) -> Dict[str, str]:
    """按目录优先级取某 code 的译表（第一个非空表命中即返回）。

    文件名匹配**大小写不敏感**，code 先按 BCP-47 归一化（规格 v2 §0）。
    """
    norm = normalize_code(code)
    if not norm:
        return {}
    for folder in lang_dirs():
        path = find_pack_file(folder, norm)
        if path:
            table = load_table(path)
            if table:
                return table
    return {}


# ── 校验（严格，规格 §1 七条）────────────────────────────────────────


def validate_pack(path: str) -> LangPackInfo:
    """按规格 §1 逐条校验，通过则返回 :class:`LangPackInfo`。

    Raises:
        LangPackError: 任一条不通过；``str(exc)`` 即面向用户的失败原因
            （形如「校验第 3 条失败：语言代码只能包含字母、数字、下划线或连字符」）。
    """
    path = str(path or "")
    if not path or not os.path.isfile(path):
        raise LangPackError(1, "找不到语言包文件：%s" % path)

    # 第 7 条：文件总大小上限 8 MB（先查，避免对超大文件做任何解压）
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise LangPackError(1, "无法读取文件：%s" % exc)
    if size > MAX_FILE_BYTES:
        raise LangPackError(
            7, "文件大小 %.1f MB 超过 8 MB 上限" % (size / (1024.0 * 1024.0)))

    try:
        zf = zipfile.ZipFile(path)
    except Exception as exc:  # noqa: BLE001 - BadZipFile / OSError
        raise LangPackError(1, "不是合法的 ZIP 容器（%s）" % exc)

    with zf:
        names = set(zf.namelist())
        for member in (MANIFEST_NAME, TABLE_NAME):
            if member not in names:
                raise LangPackError(1, "压缩包内缺少 %s" % member)

        try:
            manifest = _read_json_member(zf, MANIFEST_NAME)
        except Exception as exc:  # noqa: BLE001
            raise LangPackError(1, "manifest.json 不是合法 JSON（%s）" % exc)
        if not isinstance(manifest, dict):
            raise LangPackError(1, "manifest.json 必须是 JSON 对象")

        try:
            lang_data = _read_json_member(zf, TABLE_NAME)
        except Exception as exc:  # noqa: BLE001
            raise LangPackError(1, "lang.json 不是合法 JSON（%s）" % exc)
        if not isinstance(lang_data, dict):
            raise LangPackError(1, "lang.json 必须是 JSON 对象")

        # 第 2 条：format / format_version
        if manifest.get("format") != FORMAT_ID:
            raise LangPackError(
                2, "format 必须为 \"%s\"（实际：%r）"
                % (FORMAT_ID, manifest.get("format")))
        raw_version = manifest.get("format_version", 1)
        if not isinstance(raw_version, int) or isinstance(raw_version, bool):
            raise LangPackError(
                2, "format_version 必须是整数（实际：%r）" % (raw_version,))
        if raw_version > FORMAT_VERSION_MAX:
            raise LangPackError(
                2, "语言包格式版本 %d 高于本程序支持的 %d，请升级 Lake View"
                % (raw_version, FORMAT_VERSION_MAX))

        # 第 3 条：code（BCP-47；旧下划线写法归一化，规格 v2 §0）
        raw_code = manifest.get("code")
        if not isinstance(raw_code, str) or not raw_code.strip():
            raise LangPackError(3, "语言代码（code）不能为空")
        if not is_valid_code(raw_code):
            raise LangPackError(
                3, "语言代码 %r 不是合法的 BCP-47（形如 zh-CN / en-US），"
                   "长度 2–20" % raw_code.strip())
        code = normalize_code(raw_code)

        # 第 4 条：name
        name = manifest.get("name")
        if not isinstance(name, str) or not name.strip():
            raise LangPackError(4, "语言名称（name）不能为空")
        name = name.strip()

        # 第 5 条：table 非空、key/value 都是字符串
        table = lang_data.get("table")
        if not isinstance(table, dict) or not table:
            raise LangPackError(5, "lang.json 的 table 必须是非空对象")
        clean: Dict[str, str] = {}
        for key, value in table.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise LangPackError(
                    5, "table 里的 key 与 value 都必须是字符串（问题条目：%r）"
                    % (key,))
            clean[key] = value

        # 第 6 条：条目数 / 单条长度上限
        if len(clean) > MAX_TABLE_ENTRIES:
            raise LangPackError(
                6, "词条 %d 条，超过 %d 条上限"
                % (len(clean), MAX_TABLE_ENTRIES))
        for key, value in clean.items():
            if len(key) > MAX_ENTRY_CHARS or len(value) > MAX_ENTRY_CHARS:
                raise LangPackError(
                    6, "单条 key/value 长度上限 %d 字符（问题 key：%r）"
                    % (MAX_ENTRY_CHARS, key[:40]))

        eula = ""
        if EULA_NAME in names:
            try:
                eula = _decode_text(zf.read(EULA_NAME))
            except Exception:  # noqa: BLE001 - EULA 坏了不影响安装
                eula = ""

    def _opt_str(key: str) -> str:
        value = manifest.get(key)
        return value.strip() if isinstance(value, str) else ""

    notification = manifest.get("notification")
    if not isinstance(notification, dict):
        notification = {}

    return LangPackInfo(
        path=path,
        code=code,
        name=name,
        name_zh=_opt_str("name_zh"),
        author=_opt_str("author"),
        version=_opt_str("version"),
        builtin=bool(manifest.get("builtin") is True),
        table=clean,
        eula=eula,
        # v2 可选字段：不认识的一律忽略（前向兼容，规格 §0 第 2 条）
        compat=_opt_str("compat"),
        notification=dict(notification),
    )


# ── 扫描 ───────────────────────────────────────────────────────────


def _scan_dir(folder: str) -> List[dict]:
    """扫描一个目录下的 ``*.lag``，返回包摘要字典列表（坏包跳过）。"""
    out: List[dict] = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    builtin = is_builtin_dir(folder)
    for fname in names:
        if not fname.lower().endswith(LANG_FILE_EXT):
            continue
        path = os.path.join(folder, fname)
        if not os.path.isfile(path):
            continue
        manifest = read_manifest(path)
        if not manifest:
            continue
        code = normalize_code(manifest.get("code"))
        if not code:
            continue
        name = manifest.get("name")
        if not isinstance(name, str) or not name.strip():
            name = manifest.get("name_zh")
        if not isinstance(name, str) or not name.strip():
            name = code
        version = manifest.get("version")
        out.append({
            "code": code,
            "name": name.strip(),
            # ⚠️ 内置判定**不能看目录**：安装目录 _internal/langs 里放着全部随
            #    包分发的语言包（含 en-US / en-GB / zh-TW），按目录判断会把它们
            #    全标成「内置 · 不可卸载」（2026-12-13 截图实测就是这个 bug）。
            #    只有 manifest.builtin == true 或 code 是 zh-CN 才算内置。
            "builtin": bool(manifest.get("builtin") is True)
                       or code.lower() == BUILTIN_ZH_CN.lower(),
            "version": version.strip() if isinstance(version, str) else "",
            "path": path,
            "legacy": False,
        })
    # 同一目录里 `.lag` 优先；剩下的 code 才用旧 JSON 兜底（只读兼容）
    covered = {item["code"].lower() for item in out}
    for item in _scan_legacy_json(folder):
        if item["code"].lower() in covered:
            continue
        covered.add(item["code"].lower())
        out.append(item)
    return out


def scan_packs() -> List[dict]:
    """按优先级扫描全部已安装包（同一 code 只保留**先命中**的那个）。"""
    disabled = set()
    try:
        from utils.config import AppConfig
        disabled = {c.lower() for c in AppConfig().get_disabled_lang_packs()}
    except Exception:  # noqa: BLE001 - 读配置失败就当没有禁用项
        pass
    seen = set()
    result: List[dict] = []
    for folder in lang_dirs():
        for item in _scan_dir(folder):
            key = item["code"].lower()
            if key in seen:
                continue
            seen.add(key)
            # 被「卸载」的安装目录包：文件还在，但不再列出、不可选用
            if key in disabled and key != BUILTIN_ZH_CN.lower():
                continue
            result.append(item)
    return result


def installed_pack_details() -> List[dict]:
    """已安装包明细：``[{code, name, builtin, version, path}]``。

    与 :func:`installed_languages` 的区别：带上 **manifest.version**
    （``langpack_sync.check_updates`` 要拿它和远端比对）。
    """
    packs = scan_packs()
    if not any(item["code"].lower() == BUILTIN_ZH_CN.lower() for item in packs):
        packs.insert(0, {
            "code": BUILTIN_ZH_CN,
            "name": BUILTIN_ZH_CN_NAME,
            "builtin": True,
            "version": "",
            "path": find_pack_file(user_langs_dir(), BUILTIN_ZH_CN),
            "legacy": False,
        })
    packs.sort(key=lambda item: (item["code"].lower() != BUILTIN_ZH_CN.lower(),
                                 item["code"].lower()))
    return packs


def installed_languages() -> List[Tuple[str, str, bool]]:
    """已安装语言包列表：``[(code, name, builtin)]``（规格 §7）。

    * code 为 **BCP-47 归一化后**的写法（``zh-CN`` / ``zh-TW`` / ``en-US``）；
    * 简体中文**永远在列表里**（内置兜底，不可卸载）——即使没带
      ``zh-CN.lag``（源码树常见）；
    * 用户包覆盖同 code 的内置包时，只出现用户包一行（``builtin=False``）。
    """
    return [(item["code"], item["name"], item["builtin"])
            for item in installed_pack_details()]


def pack_path_for(code: str) -> str:
    """某 code 实际生效的 ``.lag`` 路径；未安装返回空串。"""
    norm = normalize_code(code)
    if not norm:
        return ""
    for item in scan_packs():
        if item["code"].lower() == norm.lower():
            return item["path"]
    return ""


def user_pack_path(code: str) -> str:
    """用户目录下某 code 的**目标**路径（写入统一用规范化后的文件名）。

    规格 v2：磁盘上一律写 ``en-US.lag``，即便源文件叫 ``EN-us.lag``。
    """
    norm = normalize_code(code) or str(code or "").strip()
    return os.path.join(user_langs_dir(), "%s%s" % (norm, LANG_FILE_EXT))


def has_user_pack(code: str) -> bool:
    """用户目录里是否已有同 code 的包（``.lag`` 或旧版 ``.json``）。"""
    folder = user_langs_dir()
    return bool(find_pack_file(folder, code) or find_legacy_json(folder, code))


def has_builtin_pack(code: str) -> bool:
    if not normalize_code(code):
        return False
    for folder in builtin_langs_dirs():
        if find_pack_file(folder, code):
            return True
    return False


# ── 安装 / 卸载 ────────────────────────────────────────────────────


def install_pack(src_path: str) -> Tuple[LangPackInfo, str]:
    """校验并安装到用户目录（保留原始 ``.lag``，便于再次分发）。

    写入流程：同目录临时文件 → ``os.replace`` 原子改名。任何一步失败都会
    删掉临时文件，**不留残余、也不破坏已装的旧包**（``os.replace`` 之前
    失败时旧文件原样保留）。

    Returns:
        tuple: ``(info, target_path)``

    Raises:
        LangPackError: 校验不通过（一条文件都不写）。
        OSError: 磁盘错误（临时文件已清理）。
    """
    info = validate_pack(src_path)  # 重新校验，绝不相信调用方的结论

    target_dir = user_langs_dir()
    os.makedirs(target_dir, exist_ok=True)
    # 已存在同名包（大小写不敏感）时覆盖它本体，避免磁盘上出现两份同 code 包
    target = (find_pack_file(target_dir, info.code)
              or user_pack_path(info.code))

    fd, tmp_path = tempfile.mkstemp(
        prefix=".lag-install-", suffix=".tmp", dir=target_dir)
    os.close(fd)
    try:
        shutil.copyfile(info.path, tmp_path)
        os.replace(tmp_path, target)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise
    # 旧版裸 JSON 与新 `.lag` 同 code 时清掉 JSON：规格 §2 第 4 条「只读兜底」，
    # 留着会在卸载 `.lag` 后"复活"一份过期译法，比没有更糟。
    stale_json = find_legacy_json(target_dir, info.code)
    if stale_json:
        try:
            os.remove(stale_json)
        except OSError:
            pass
    return info, target


def uninstall_pack(code: str) -> bool:
    """删除**用户目录**下的语言包（内置包永不可删）。

    优先删 ``.lag``；没有的话再删旧版裸 JSON（迁移期用户可能还留着
    ``~/.lake_view/langs/zh_TW.json``）。文件名大小写不敏感。

    Returns:
        bool: 是否真的删除了文件（文件本来就不存在时返回 False）。
    """
    if not normalize_code(code):
        return False
    if normalize_code(code).lower() == BUILTIN_ZH_CN.lower():
        return False
    folder = user_langs_dir()
    target = find_pack_file(folder, code) or find_legacy_json(folder, code)
    if target:
        os.remove(target)
        return True
    # 不在用户目录 -> 可能随安装包分发在 _internal/langs（删它要管理员权限），
    # 用**禁用列表**实现「卸载」：重启后不再出现、也无法选用。
    for builtin_folder in builtin_langs_dirs():
        if find_pack_file(builtin_folder, code):
            try:
                from utils.config import AppConfig
                AppConfig().add_disabled_lang_pack(normalize_code(code))
                return True
            except Exception:  # noqa: BLE001 - 写盘失败视为卸载失败
                return False
    return False


def describe(info: LangPackInfo) -> str:
    """安装器顶部一行摘要：语言包 · N 条 · 作者 X · 版本 Y。"""
    parts = ["语言包", "%d 条" % info.entry_count]
    if info.author:
        parts.append("作者 %s" % info.author)
    if info.version:
        parts.append("版本 %s" % info.version)
    return " · ".join(parts)
