# -*- coding: utf-8 -*-
"""文件关联的 HKCU 注册表读写（纯标准库，无 Qt 依赖）。

设计约束
--------
* **只写 HKCU**（``HKEY_CURRENT_USER``），绝不触碰 HKLM，不需要管理员权限。
* 写操作与只读的「生成计划」严格分离：:func:`build_association_plan` 只返回
  一组纯数据操作字典，**不访问注册表**，便于开发/测试环境用 mock 或字典断言
  验证逻辑而不产生任何系统级变更；真正落盘只在 :func:`apply_association_plan`
  里发生，且仅由用户在设置对话框主动点「应用 / 确定」时才会被调用。
* 关联可撤销：设置扩展名默认值之前会把**原默认值**备份到我们自己的键
  ``HKCU\\Software\\Lake View\\AssocBackup``（旧版本曾放在
  ``LakeView.Document\\AssocBackup``，读取时仍兼容）；取消勾选时只有
  「当前默认值仍是我们写的 ProgID」才恢复/清空，绝不删除
  ``HKCU\\Software\\Classes\\<.ext>`` 键本身，也不动其它程序写入的值。
* Win10/11 的 ``UserChoice`` 优先级最高：只写 ``Software\\Classes\\<ext>`` 而
  不清 ``UserChoice``，等于没改（图标依旧是应用通用图标）。因此计划里可生成
  ``delete_key`` 操作清理 ``FileExts\\<ext>\\UserChoice``，且删除前必须通过
  :func:`_is_userchoice_key` 白名单校验——这是本模块唯一的破坏性操作，范围
  被严格限定在该前缀/后缀内。
* **两套语义必须分开**（2026-12 修正，旧实现把它们混成一个判定）：
  1. **修正本产品残留**（:func:`needs_default_value_fix`）：``<ext>`` 的
     ``HKCU\\Software\\Classes`` 默认值是本产品的 ProgID，但不是该扩展名的
     **正确**分组 ProgID（典型：``.tif`` 残留 ``LakeView.Document``）。
     改写默认值**不影响** ``UserChoice`` 的生效结果，所以这一步**完全不看**
     ``UserChoice`` —— 旧实现只看 UserChoice，导致 UserChoice 指向别家
     （如 Photos）时本产品的残留默认值永远修不掉。
  2. **抢占关联**（:func:`needs_icon_repair`）：只有 ``UserChoice`` 属于本产品
     时才删它（用户确实选过我们）。别家的 ``UserChoice`` 一律不动。
* 旧通用 ProgID ``LakeView.Document`` 已废弃：其 DefaultIcon 只能指向应用
  通用图标，一旦别家关联失效就会回落成错误图标。:func:`purge_legacy_progid`
  会删掉这个键（HKCU 必做，HKLM 尽力而为、失败不报错）。
  **不删** ``Applications\\view.exe``：那是「打开方式」枚举用的应用注册。
* 只注册用户明确勾选的类型：安装程序不再询问、也不再写任何默认关联；
  设置页只列 :data:`ASSOCIATION_EXTENSIONS`（7 个非图片类型）；
  **图片不注册为默认打开方式**，只保留在 ``SupportedTypes`` 里供「打开方式」选择。
* 命令指向 ``sys.executable``：冻结包里即 ``view.exe``；源码直跑时额外带上
  ``viewer.py`` 路径，保证开发环境生成的命令行同样可用。
* 自定义 URL 协议（``lakeview:``）已于 2026-12 移除：相关注册项与解析入口
  全部下线，仅保留卸载清理（清升级用户的残留键）。
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 旧版通用 ProgID：仅保留用于「识别并清理」历史残留（不再注册、不再写默认值）。
LEGACY_PROG_ID = "LakeView.Document"
# 备份键：放在本产品自己的命名空间下（不再挂在待清理的 LakeView.Document 里，
# 否则清理旧 ProgID 会连带把用户的原始默认值备份一起删掉）。
BACKUP_KEY = r"Software\Lake View\AssocBackup"
# 旧备份位置（1.4.0 及更早）：只读兼容，升级用户的备份仍能恢复。
LEGACY_BACKUP_KEY = r"Software\Classes\LakeView.Document\AssocBackup"
# 已废弃的自定义协议 scheme（仅用于卸载清理旧键 / 兼容常量引用）。
PROTOCOL_SCHEME = "lakeview"

# Windows「打开方式 → 始终使用此应用」写入的每用户默认程序键。
# Win10/11 上它的优先级**高于** ``HKCU\Software\Classes\<ext>`` 与 HKCR：
# 只要这里残留 ``Applications\view.exe``，双击 / 图标就只会用应用级
# DefaultIcon（通用图标），改 ``Software\Classes\<ext>`` 完全无效。
USERCHOICE_ROOT = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts"
USERCHOICE_SUBKEY = "UserChoice"

# 应用级 ProgID：Windows 在「打开方式」里选择 exe 时自动生成。
# 它只有一个 DefaultIcon，不可能按扩展名给出不同图标，因此只是「占位」，
# 真正生效的必须是下面的分组 ProgID。
APP_PROG_ID = "Applications\\view.exe"

# 分组 ProgID（与 LakeViewInstaller.iss 中 {#MyAppName}.XXX 完全一致）
PROG_PDF = "Lake View.PDF"
PROG_MD = "Lake View.MD"
PROG_TEXT = "Lake View.Text"
PROG_WEB = "Lake View.Web"
PROG_IMAGE = "Lake View.Image"
INSTALLER_PROG_IDS = (PROG_PDF, PROG_MD, PROG_TEXT, PROG_WEB, PROG_IMAGE)

# 全部「属于本程序」的 ProgID：分组 ProgID + 旧通用 ProgID + 应用级 ProgID。
# 用于判定某扩展名的**生效** ProgID 是否由本程序占用（自愈时绝不抢占别人的关联）。
OWN_PROG_IDS: Tuple[str, ...] = INSTALLER_PROG_IDS + (LEGACY_PROG_ID, APP_PROG_ID)

# 小写集合，供大小写不敏感的归属判断复用（注册表值本身大小写可能不一致）。
_OWN_PROG_IDS_LOWER = frozenset(prog_id.lower() for prog_id in OWN_PROG_IDS)

PROG_ID_DESCRIPTIONS = {
    PROG_PDF: "PDF 文件",
    PROG_MD: "Markdown 文件",
    PROG_TEXT: "纯文本文档",
    PROG_WEB: "HTML/MHTML 网页",
    PROG_IMAGE: "图片文件",
}

# 分组 ProgID 对应的图标文件（与 lake_view.spec datas / _internal 一致）
ICON_FILES = {
    PROG_PDF: "pdf_icon.ico",
    PROG_MD: "md_icon.ico",
    PROG_TEXT: "txt_icon.ico",
    PROG_WEB: "web_icon.ico",
    PROG_IMAGE: "image_icon.ico",
}
GENERIC_ICON = "view_icon.ico"

# 扩展名 -> (中文说明, 分组)。分组仅用于设置对话框的排版，不改变数据语义。
# 与 gui/lake_view.py 的 _HTML_EXTS / _IMAGE_EXTS 保持一一对应。
_GROUP_DOC = "便携文档"
_GROUP_MD = "Markdown"
_GROUP_WEB = "网页"
_GROUP_BITMAP = "位图与照片"
_GROUP_OTHER = "矢量与其他图像"

EXTENSION_CATALOG: Tuple[Tuple[str, str, str], ...] = (
    (".pdf", "便携文档格式", _GROUP_DOC),
    (".txt", "纯文本文档", _GROUP_DOC),
    (".md", "Markdown 文档", _GROUP_MD),
    (".html", "HTML 网页", _GROUP_WEB),
    (".htm", "HTML 网页", _GROUP_WEB),
    (".xhtml", "XHTML 网页", _GROUP_WEB),
    (".mhtml", "MHTML 网页存档", _GROUP_WEB),
    (".png", "PNG 位图", _GROUP_BITMAP),
    (".jpg", "JPEG 照片", _GROUP_BITMAP),
    (".jpeg", "JPEG 照片", _GROUP_BITMAP),
    (".jfif", "JPEG 照片", _GROUP_BITMAP),
    (".bmp", "BMP 位图", _GROUP_BITMAP),
    (".gif", "GIF 动图", _GROUP_BITMAP),
    (".tiff", "TIFF 图像", _GROUP_BITMAP),
    (".tif", "TIFF 图像", _GROUP_BITMAP),
    (".webp", "WebP 图像", _GROUP_BITMAP),
    (".ico", "ICO 图标", _GROUP_BITMAP),
    (".pbm", "PBM 位图", _GROUP_BITMAP),
    (".pgm", "PGM 灰度图", _GROUP_BITMAP),
    (".ppm", "PPM 位图", _GROUP_BITMAP),
    (".wbmp", "WBMP 无线位图", _GROUP_BITMAP),
    (".tga", "TGA 图像", _GROUP_OTHER),
    (".svg", "SVG 矢量图", _GROUP_OTHER),
    (".xpm", "XPM 图像", _GROUP_OTHER),
    # iPhone 默认拍照格式：Qt 不认，需 Pillow + pillow_heif 解码（见
    # utils/image_decode.py）。归图片组 → 自动进入 IMAGE_EXTENSIONS
    # （只出现在 SupportedTypes / 启动自愈里，绝不写 .ext 默认值）。
    (".heic", "HEIF 图片", _GROUP_BITMAP),
    (".heif", "HEIF 图片", _GROUP_BITMAP),
)

# 「可注册默认打开方式」的扩展名（**仅非图片类型**，顺序与 EXTENSION_CATALOG 一致）。
# 产品语义（用户 2026-11-29 决定）：
#   * 安装程序不再询问、也不再写任何默认关联；
#   * 图片不注册为默认打开方式，也不出现在设置页的勾选列表里；
#   * 只有这 7 个非图片类型允许由用户在设置页手动勾选后写 HKCU 默认值。
ASSOCIATION_EXTENSIONS: Tuple[str, ...] = (
    ".pdf", ".txt", ".md", ".html", ".htm", ".xhtml", ".mhtml")

# 图片扩展名：只出现在 ``Applications\view.exe\SupportedTypes``（「打开方式」可枚举）
# 与启动自愈（把用户已做出的选择升级为分组 ProgID），**绝不**写 ``.ext`` 默认值。
IMAGE_EXTENSIONS: Tuple[str, ...] = tuple(
    ext for ext, _desc, _group in EXTENSION_CATALOG
    if ext not in ASSOCIATION_EXTENSIONS)

# 首次安装 / 首次运行时默认勾选的关联类型：PDF 与 Markdown
# （与安装向导 `[Tasks]` 里 assoc_pdf / assoc_md 的默认勾选保持一致；
#  TXT 与网页默认不勾选，图片不参与默认关联注册）。
DEFAULT_ENABLED_EXTENSIONS: Tuple[str, ...] = (".pdf", ".md")

GROUP_ORDER: Tuple[str, ...] = (
    _GROUP_DOC, _GROUP_MD, _GROUP_WEB, _GROUP_BITMAP, _GROUP_OTHER)

_REG_TYPES = {"REG_SZ": 1, "REG_NONE": 0}  # winreg.REG_SZ / REG_NONE


def all_extensions() -> List[str]:
    """返回全部受支持扩展名（含点，按目录顺序）。"""
    return [ext for ext, _desc, _group in EXTENSION_CATALOG]


def describe(ext: str) -> str:
    """返回扩展名的中文说明；未知扩展名返回空串。"""
    for item_ext, desc, _group in EXTENSION_CATALOG:
        if item_ext == ext:
            return desc
    return ""


def group_of(ext: str) -> str:
    """返回扩展名所属分组名；未知扩展名归到「矢量与其他图像」。"""
    for item_ext, _desc, group in EXTENSION_CATALOG:
        if item_ext == ext:
            return group
    return _GROUP_OTHER


def prog_id_for_ext(ext: str) -> str:
    """返回扩展名对应的分组 ProgID（与安装包注册保持一致）。"""
    ext = ext.lower()
    if ext == ".pdf":
        return PROG_PDF
    if ext == ".md":
        return PROG_MD
    if ext == ".txt":
        return PROG_TEXT
    if ext in (".html", ".htm", ".xhtml", ".mhtml"):
        return PROG_WEB
    return PROG_IMAGE


def _icon_path(icon_file: str, executable: Optional[str] = None) -> Optional[str]:
    """返回随包发布的 ICO 文件的绝对路径；找不到返回 ``None``。

    冻结包里 ICO 在 ``<exe目录>\\_internal``（PyInstaller onedir）；源码直跑时
    在项目根目录。本函数**只做路径探测**，不访问注册表、不写文件。

    Args:
        icon_file: ICO 文件名（如 ``"txt_icon.ico"``）。
        executable: 可执行文件绝对路径；None 时取 ``sys.executable``。

    Returns:
        存在的图标文件绝对路径，或 ``None``。
    """
    exe = executable or sys.executable
    candidates: List[str] = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(exe)
        candidates.append(os.path.join(exe_dir, "_internal", icon_file))
        candidates.append(os.path.join(exe_dir, icon_file))
    else:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidates.append(os.path.join(project_root, icon_file))
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def icon_data(icon_file: str, executable: Optional[str] = None) -> str:
    """生成注册表 DefaultIcon 字符串：优先用随包发布的多尺寸 ICO。

    冻结包里 ICO 在 ``<exe目录>\\_internal``；源码直跑时在项目根目录。
    找不到图标文件时回退到 exe 内嵌图标（``"view.exe",0``）。
    """
    exe = executable or sys.executable
    path = _icon_path(icon_file, executable)
    if path:
        return '"%s"' % path
    return '"%s",0' % exe


def launcher_command(executable: Optional[str] = None) -> str:
    """构造打开单个文档的命令行（末尾带 ``"%1"`` 占位符）。

    冻结包（PyInstaller）里 ``sys.executable`` 就是 ``view.exe``，直接
    ``"view.exe" "%1"``；源码直跑时 ``sys.executable`` 是 python.exe，
    必须补上 ``viewer.py`` 的路径，否则双击文件只会启动一个空解释器。
    """
    exe = executable or sys.executable
    target = '"%s"' % exe
    if not getattr(sys, "frozen", False):
        viewer_py = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "viewer.py")
        target = '"%s" "%s"' % (exe, viewer_py)
    return '%s "%%1"' % target


def userchoice_key(ext: str) -> str:
    """返回扩展名对应的 ``UserChoice`` 子键相对路径（不含 hive）。"""
    return "%s\\%s\\%s" % (USERCHOICE_ROOT, ext, USERCHOICE_SUBKEY)


def build_association_plan(checked: Dict[str, bool],
                           executable: Optional[str] = None,
                           register_protocol: bool = False,
                           userchoice: Optional[Dict[str, Optional[str]]] = None,
                           force_clear: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """生成注册表操作计划（**纯函数，不访问注册表**）。

    Args:
        checked: ``{扩展名: 是否勾选}``。只处理目录内的扩展名，忽略未知项。
        executable: 可执行文件绝对路径；None 时取 ``sys.executable``。
        register_protocol: **已废弃**（自定义 URL 协议于 2026-12 移除）。
            仅为签名兼容保留，传入 True 也不再生成任何注册项。
        userchoice: 只读快照 ``{扩展名: UserChoice\\ProgId}``（由
            :func:`read_userchoice_progid` 取得）。Win10/11 上 ``UserChoice``
            优先级高于 ``Software\\Classes\\<ext>``，不清理它就等于没改。
            为 None 时视为「无 UserChoice」，行为与旧版本一致（不生成删除操作）。
        force_clear: 用户本次显式勾选（未勾选 → 勾选）的扩展名集合。只有在
            此集合内才允许清掉**别家程序**的 ``UserChoice``，避免静默抢占。

    Returns:
        操作字典列表，每项形如 ``{"op": ..., "key": ..., ...}``。
        ``key`` 均为相对 ``HKEY_CURRENT_USER`` 的子键路径（不含 hive）。
        按扩展名使用分组 ProgID 与对应图标，避免 TXT / 图片显示通用或空白图标。

    规则要点（``delete_key`` 只在必要时生成）：
        * 只处理 :data:`ASSOCIATION_EXTENSIONS`（7 个非图片类型）。图片扩展名
          即使在 ``checked`` 里也被**完全忽略**：不写 ``Software\\Classes\\<ext>``
          默认值、不写 OpenWithProgIDs、不生成 restore / delete_key。
        * 勾选 ext：``UserChoice`` 存在且指向**不是**本类型分组 ProgID，并且
          （该 ProgID 属于本程序 或 ext 在 ``force_clear`` 中）→ 删除它。
          前者是「本程序自己的残留」，后者是「用户显式选择覆盖别家默认程序」。
        * 取消勾选 ext：``UserChoice`` 恰好指向本类型分组 ProgID → 删除它
          （对称撤销自己写入的选择），否则保持不动（别家程序的选择与我们无关）。
    """
    command = launcher_command(executable)
    ops: List[Dict[str, Any]] = []
    uc_map: Dict[str, Optional[str]] = dict(userchoice or {})
    forced = {str(ext).lower() for ext in force_clear}

    # 1) 清理旧通用 ProgID：``LakeView.Document`` 的 DefaultIcon 只能指向应用
    #    通用图标，一旦别家关联失效就会回落成错误图标，因此**不再注册**它，
    #    只生成一条纯清理操作（HKCU 必做、HKLM 尽力而为）。``Applications\view.exe``
    #    是「打开方式」枚举入口，只清 ``LakeView.Document``，绝不碰它。
    ops.append({"op": "purge_legacy_progid", "key": r"Software\Classes\%s"
                % LEGACY_PROG_ID, "name": ""})

    # 2) Applications\view.exe：Windows「打开方式」枚举入口。
    app_key = r"Software\Classes\Applications\view.exe"
    ops.append({"op": "set", "key": app_key + r"\shell\open\command",
                "name": "", "type": "REG_SZ", "data": command})
    ops.append({"op": "set", "key": app_key + r"\DefaultIcon",
                "name": "", "type": "REG_SZ",
                "data": icon_data(GENERIC_ICON, executable)})
    # SupportedTypes：即使未设为默认，用户也能在「打开方式」里手动选本程序。
    for ext in all_extensions():
        ops.append({"op": "set", "key": app_key + r"\SupportedTypes",
                    "name": ext, "type": "REG_SZ", "data": ""})

    # 3) 自定义 URL 协议已于 2026-12 移除：``register_protocol`` 参数仅为
    #    旧调用方（已安装版本 / 既有测试）保持签名兼容，传入 True 也不再生成
    #    任何注册项。卸载清理由安装包保留（清升级用户残留键）。
    _ = register_protocol

    # 4) 勾选类型对应的分组 ProgID：写入专属图标与打开命令。
    #    仅非图片类型参与（图片不注册默认打开方式；其 ProgID 由启动自愈按需写入）。
    known = set(ASSOCIATION_EXTENSIONS)
    used_prog_ids = sorted({prog_id_for_ext(ext) for ext in known
                            if bool(checked.get(ext, False))})
    for prog_id in used_prog_ids:
        ops.append({"op": "set", "key": r"Software\Classes\%s" % prog_id,
                    "name": "", "type": "REG_SZ",
                    "data": PROG_ID_DESCRIPTIONS[prog_id]})
        ops.append({"op": "set",
                    "key": r"Software\Classes\%s\DefaultIcon" % prog_id,
                    "name": "", "type": "REG_SZ",
                    "data": icon_data(ICON_FILES[prog_id], executable)})
        ops.append({"op": "set",
                    "key": r"Software\Classes\%s\shell\open\command" % prog_id,
                    "name": "", "type": "REG_SZ", "data": command})

    # 5) 逐扩展名：勾选 -> 写分组 ProgID（备份原默认值）+ 清理 UserChoice；
    #    取消 -> 只撤销自己的写入（含自己写入的 UserChoice）。
    #    **只处理 ASSOCIATION_EXTENSIONS（7 个非图片类型）**：图片一律不写默认值、
    #    不写 OpenWithProgIDs、不清 UserChoice、不 restore，即使调用方误把图片
    #    放进 checked 也完全忽略（产品语义：图片不注册为默认打开方式）。
    for ext in ASSOCIATION_EXTENSIONS:
        if ext not in checked:
            continue
        prog_id = prog_id_for_ext(ext)
        ext_key = r"Software\Classes\%s" % ext
        ow_key = ext_key + r"\OpenWithProgIDs"
        current_uc = uc_map.get(ext)
        uc_key = userchoice_key(ext)
        if bool(checked[ext]):
            ops.append({"op": "set", "key": ext_key, "name": "",
                        "type": "REG_SZ", "data": prog_id,
                        "backup": True, "ext": ext, "prog_id": prog_id})
            ops.append({"op": "set", "key": ow_key, "name": prog_id,
                        "type": "REG_SZ", "data": ""})
            # 清掉旧通用 ProgID，避免 Explorer 仍按通用图标渲染
            ops.append({"op": "delete_value", "key": ow_key,
                        "name": LEGACY_PROG_ID})
            # UserChoice 优先级最高：残留旧值会让上面的写入完全失效。
            # 只在本程序自己占用（Applications\view.exe / 旧通用 ProgID）或
            # 用户本次显式勾选（force_clear）时才删除，绝不静默抢占别家程序。
            if current_uc and current_uc.lower() != prog_id.lower():
                own = current_uc.lower() in _OWN_PROG_IDS_LOWER
                if own or ext.lower() in forced:
                    ops.append({"op": "delete_key", "key": uc_key,
                                "ext": ext, "reason": "own" if own else "forced"})
        else:
            ops.append({"op": "restore", "key": ext_key, "ext": ext,
                        "prog_id": prog_id})
            ops.append({"op": "delete_value", "key": ow_key, "name": prog_id})
            ops.append({"op": "delete_value", "key": ow_key,
                        "name": LEGACY_PROG_ID})
            # 对称撤销：只有「当前 UserChoice 正是我们写的分组 ProgID」才删除，
            # 别家程序的选择与我们无关，不能顺手清掉。
            if current_uc and current_uc.lower() == prog_id.lower():
                ops.append({"op": "delete_key", "key": uc_key,
                            "ext": ext, "reason": "uncheck"})
    return ops


def _read_value_root(root: int, subkey: str,
                     name: str) -> Optional[str]:
    """只读地取指定 hive 下一个字符串值；键/值不存在返回 None。

    只用 ``OpenKey(KEY_READ)`` + ``QueryValueEx``，绝不创建/写入/删除。
    """
    import winreg
    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as key:
            value, _typ = winreg.QueryValueEx(key, name)
            return value if isinstance(value, str) else ""
    except FileNotFoundError:
        return None
    except OSError:
        return None


def _read_value(subkey: str, name: str) -> Optional[str]:
    """只读地取 **HKCU** 下一个字符串值；键/值不存在返回 None。"""
    import winreg
    return _read_value_root(winreg.HKEY_CURRENT_USER, subkey, name)


def _set_value(subkey: str, name: str, reg_type: int, data: str) -> None:
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0,
                            winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, reg_type, data)


def _delete_value(subkey: str, name: str) -> None:
    """只删除指定键下的指定值名，绝不删键本身（可能含其它程序写入的值）。"""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass
    except OSError as exc:
        # 值不存在（ERROR_FILE_NOT_FOUND）同样视为成功
        if getattr(exc, "winerror", None) not in (2,):
            raise


def _normalize_key(key: str) -> str:
    """把键路径归一为 ``A\\B\\C`` 形式（``/`` → ``\\``，去掉首尾多余反斜杠）。

    白名单校验与真正删除都走这一个归一函数，保证「校验的目标」与「删除的目标」
    完全一致，杜绝校验/删除条件错位。
    """
    if not isinstance(key, str):
        return ""
    normalized = key.replace("/", "\\")
    while normalized.startswith("\\"):
        normalized = normalized[1:]
    while normalized.endswith("\\"):
        normalized = normalized[:-1]
    return normalized


def _is_userchoice_key(key: str) -> bool:
    """白名单校验：只允许 ``Software\\Microsoft\\...\\FileExts\\<ext>\\UserChoice``。

    删除类操作是本模块唯一的**破坏性**动作，必须严格限定范围：键路径必须以
    :data:`USERCHOICE_ROOT` 开头、以 ``\\UserChoice`` 结尾（大小写不敏感），
    否则一律拒绝执行，绝不允许误删其它注册表键。
    """
    if not isinstance(key, str) or not key:
        return False
    normalized = _normalize_key(key).lower()
    prefix = (USERCHOICE_ROOT + "\\").lower()
    suffix = ("\\" + USERCHOICE_SUBKEY).lower()
    if not normalized.startswith(prefix):
        return False
    if not normalized.endswith(suffix):
        return False
    # 中间必须还有非空的扩展名段（防止 "\\FileExts\\UserChoice" 这种退化路径）
    middle = normalized[len(prefix):-len(suffix)]
    return bool(middle.strip("\\"))


def _delete_userchoice_key(key: str) -> None:
    """删除一个 ``UserChoice`` 键（调用方必须先过 :func:`_is_userchoice_key`）。

    键不存在视为成功。若因键非空（含 ``ProgId`` / ``Hash`` 等值或子键）删不掉，
    退化为只删 ``ProgId`` 与 ``Hash`` 两个值——清空后该键不再指定默认程序，
    Windows 会回落到 ``Software\\Classes\\<ext>`` 解析，正是我们想要的效果。
    绝不递归删除其它键或值。
    """
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        return
    except FileNotFoundError:
        return
    except OSError:
        pass
    for name in ("ProgId", "Hash"):
        try:
            _delete_value(key, name)
        except OSError:
            pass


def _delete_key_tree_beneath(root: int, subkey: str) -> bool:
    """递归删除 ``root`` 下 ``subkey`` 及其全部子键；键不存在视为成功。

    只被 :func:`purge_legacy_progid` 使用，且目标键写死为
    ``Software\\Classes\\LakeView.Document``（调用方传参前已做校验）。
    与 ``_delete_userchoice_key`` 的「只删单值」策略不同：旧通用 ProgID 是
    **我们自己创建的整棵子树**（含 DefaultIcon / shell\\open\\command），
    必须整键删除，否则残留的 DefaultIcon 仍会参与回落解析。

    Args:
        root: hive 常量（HKCU / HKLM）。
        subkey: 相对路径，如 ``Software\\Classes\\LakeView.Document``。

    Returns:
        bool: 删除成功（或本来就不存在）返回 True；权限不足等失败返回 False。
    """
    import winreg
    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_ALL_ACCESS) as key:
            children: List[str] = []
            index = 0
            while True:
                try:
                    children.append(winreg.EnumKey(key, index))
                    index += 1
                except OSError:
                    break
    except FileNotFoundError:
        return True
    except OSError:
        return False

    ok = True
    for child in children:
        if not _delete_key_tree_beneath(root, subkey + "\\" + child):
            ok = False
    try:
        winreg.DeleteKey(root, subkey)
        return ok
    except FileNotFoundError:
        return ok
    except OSError:
        return False


def purge_legacy_progid(include_machine: bool = True) -> Dict[str, bool]:
    """删除废弃的旧通用 ProgID ``LakeView.Document``（纯清理，不算功能失败）。

    为什么必须删：它的 ``DefaultIcon`` 指向应用通用 ``view_icon.ico``。只要这个
    ProgID 还存在于 ``Software\\Classes\\<ext>`` 的默认值里，一旦用户选择的别家
    关联（如 Photos）失效，Windows 就会回落成「正确的应用 + 错误的通用图标」。

    * HKCU 侧：必做（我们写的都在这边）。
    * HKLM 侧：尽力而为，失败（无管理员权限）**不报错**、不影响返回值统计。
    * **绝不触碰** ``Applications\\view.exe``：那是「打开方式」枚举用的应用注册。

    Returns:
        ``{"hkcu": bool, "hklm": bool}``；非 Windows 全为 False。
    """
    result = {"hkcu": False, "hklm": False}
    if sys.platform != "win32":
        return result
    try:
        import winreg
    except ImportError:
        return result
    subkey = r"Software\Classes\%s" % LEGACY_PROG_ID
    try:
        result["hkcu"] = _delete_key_tree_beneath(
            winreg.HKEY_CURRENT_USER, subkey)
    except Exception:  # noqa: BLE001 - 清理失败绝不拖崩启动路径
        result["hkcu"] = False
    if include_machine:
        try:
            result["hklm"] = _delete_key_tree_beneath(
                winreg.HKEY_LOCAL_MACHINE, subkey)
        except Exception:  # noqa: BLE001
            result["hklm"] = False
    return result


def notify_shell_assoc_changed() -> None:
    """通知 Windows 外壳刷新文件关联 / 图标缓存（``SHChangeNotify``）。

    注册表改对之后 Explorer 仍可能沿用缓存图标；``SHCNE_ASSOCCHANGED`` +
    ``SHCNF_FLUSH`` 会同步刷新关联与图标缓存。任何异常（非 Windows、shell32
    不可用等）一律吞掉，绝不影响主流程。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x2000, 0, 0)
    except Exception:
        pass


def apply_association_plan(plan: Iterable[Dict[str, Any]]) -> Tuple[int, List[str]]:
    """把计划真正写入 **HKCU**（唯一会产生系统变更的入口）。

    仅在用户于设置对话框点「应用 / 确定」时被调用；开发与自动化验证阶段
    应对本函数做 mock，绝不真实调用。

    支持的 ``op``：``set``（写值，可带 ``backup``）、``restore``（撤销自己的写入）、
    ``delete_value``（只删单个值）、``delete_key``（只删
    ``FileExts\\<ext>\\UserChoice``，须通过 :func:`_is_userchoice_key` 白名单，
    否则记错误并跳过）。

    Returns:
        ``(成功执行的操作数, 错误信息列表)``。
    """
    if sys.platform != "win32":
        return (0, ["仅 Windows 支持文件关联注册"])
    try:
        import winreg  # noqa: F401 - 确保平台可用
    except ImportError:
        return (0, ["winreg 不可用"])

    applied = 0
    errors: List[str] = []
    for op in plan:
        kind = op.get("op", "")
        try:
            if kind == "set":
                key = op["key"]
                if op.get("backup"):
                    previous = _read_value(key, "")
                    owned = op.get("prog_id", LEGACY_PROG_ID)
                    if previous != owned and previous != LEGACY_PROG_ID:
                        # 空串表示「原本没有默认值」，恢复时据此清空
                        _set_value(BACKUP_KEY, op["ext"], winreg.REG_SZ,
                                   previous or "")
                _set_value(key, op["name"],
                           _REG_TYPES.get(op["type"], winreg.REG_SZ),
                           op["data"])
            elif kind == "restore":
                key = op["key"]
                ext = op["ext"]
                previous = _read_value(BACKUP_KEY, ext)
                if previous is None:
                    # 1.4.0 及更早版本把备份写在旧通用 ProgID 下：只读兼容，
                    # 保证升级用户「取消勾选」仍能恢复原本的默认程序。
                    previous = _read_value(LEGACY_BACKUP_KEY, ext)
                current = _read_value(key, "")
                # 只有当前默认值确实是我们写的（分组或旧通用 ProgID），才动它；
                # 否则说明用户/其它程序已经改过关联，保持现状。
                if current in (op.get("prog_id"), LEGACY_PROG_ID):
                    if previous:
                        _set_value(key, "", winreg.REG_SZ, previous)
                    else:
                        _delete_value(key, "")
                _delete_value(BACKUP_KEY, ext)
            elif kind == "delete_value":
                _delete_value(op["key"], op["name"])
            elif kind == "purge_legacy_progid":
                # 只允许清理写死的旧通用 ProgID 键（白名单校验，防止误删）
                key = _normalize_key(op.get("key", ""))
                expected = _normalize_key(
                    r"Software\Classes\%s" % LEGACY_PROG_ID)
                if key.lower() != expected.lower():
                    errors.append("拒绝清理非旧通用 ProgID 键: %s" % (key,))
                    continue
                purge_legacy_progid()
            elif kind == "delete_key":
                key = op.get("key", "")
                # 破坏性操作：先过白名单，只允许删 FileExts\<ext>\UserChoice
                if not _is_userchoice_key(key):
                    errors.append("拒绝删除非 UserChoice 键: %s" % (key,))
                    continue
                # 校验与实际删除目标必须**完全一致**：白名单是对 normalize 之后的
                # 字符串判定的（把 "/" 当 "\"、忽略首尾反斜杠），因此这里也用同一
                # 归一路径去删，避免「校验通过 A、实际删 B」的错位。
                _delete_userchoice_key(_normalize_key(key))
            else:
                errors.append("未知操作类型: %s" % kind)
                continue
            applied += 1
        except Exception as exc:  # 单项失败不阻断其余项
            errors.append("%s %s: %r" % (kind, op.get("key", ""), exc))
    return (applied, errors)


def read_userchoice_progid(ext: str) -> Optional[str]:
    """只读地取某扩展名当前的 ``UserChoice\\ProgId``；不存在返回 ``None``。

    Win10/11 上这是「实际生效」的默认程序，优先级高于 ``Software\\Classes\\<ext>``。
    只用 ``OpenKey(KEY_READ)`` + ``QueryValueEx``，绝不写入。非 Windows 返回 None。
    """
    if sys.platform != "win32":
        return None
    value = _read_value(userchoice_key(ext), "ProgId")
    return value or None


def read_effective_progid(ext: str) -> Optional[str]:
    """只读地取某扩展名**实际生效**的 ProgID。

    按 Windows 自身的解析优先级依次尝试，第一个非空值即为生效值：

    1. ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\<ext>\\UserChoice``
       （用户「打开方式 → 始终使用」的选择，Win10/11 最高优先级）
    2. ``HKCU\\Software\\Classes\\<ext>`` 默认值（安装向导 / 设置页写入）
    3. ``HKCR\\<ext>`` 默认值（系统级 / 安装包 HKLM 写入）

    Returns:
        生效的 ProgID 字符串；三处都取不到时返回 ``None``。
    """
    if sys.platform != "win32":
        return None
    import winreg
    uc = read_userchoice_progid(ext)
    if uc:
        return uc
    own = _read_value(r"Software\Classes\%s" % ext, "")
    if own:
        return own
    machine = _read_value_root(winreg.HKEY_CLASSES_ROOT, ext, "")
    return machine or None


def _is_owned_prog_id(prog_id: Optional[str]) -> bool:
    """判断 ProgID 是否属于本程序（大小写不敏感）。"""
    if not prog_id:
        return False
    return prog_id.lower() in _OWN_PROG_IDS_LOWER


# 「需要升级为分组 ProgID」的两种**非分组**本程序 ProgID：
#   * ``Applications\\view.exe``：Windows「打开方式」自动生成的应用级占位 ProgID；
#   * ``LakeView.Document``：旧版本的通用 ProgID 残留。
# 这两者的 DefaultIcon 都只能给应用通用图标，因此必须升级为按类型的分组 ProgID。
REPAIR_TRIGGER_PROG_IDS: Tuple[str, ...] = (APP_PROG_ID, LEGACY_PROG_ID)
_REPAIR_TRIGGER_LOWER = frozenset(prog_id.lower()
                                  for prog_id in REPAIR_TRIGGER_PROG_IDS)


def needs_default_value_fix(ext: str, hkcu_default: Optional[str]) -> bool:
    """**纯函数**：``<ext>`` 的 HKCU 默认值是否是「本产品的错误残留」。

    语义（与 :func:`needs_icon_repair` 严格区分开）：

    * 只看 ``HKCU\\Software\\Classes\\<ext>`` 的**默认值**，**完全忽略**
      ``UserChoice``。改写默认值不会改变 ``UserChoice`` 的生效结果，因此
      「UserChoice 指向别家程序」时这一步依然必须做——旧实现因为先看
      UserChoice 而直接返回 False，导致 ``.tif`` 上的 ``LakeView.Document``
      残留永远修不掉（真机已复现：``.tif`` 的 UserChoice = Photos AppX，
      HKCU 默认值仍是 ``LakeView.Document``）。
    * 触发条件：默认值属于本产品的 ProgID 集合（5 个分组 ProgID +
      ``LakeView.Document`` + ``Applications\\view.exe``），并且**不是**该扩展名
      的正确分组 ProgID。
    * 默认值为空 / 别家 ProgID（如 ``Photoshop.TIFFFile.190``）→ 返回 False，
      绝不抢占别人的默认值。

    Args:
        ext: 带点的扩展名（如 ``".tif"``）。
        hkcu_default: ``HKCU\\Software\\Classes\\<ext>`` 默认值的只读快照。

    Returns:
        需要改写默认值（升级为本类型分组 ProgID）时返回 True。
    """
    if not hkcu_default:
        return False
    current = hkcu_default.strip().lower()
    if not current:
        return False
    if current not in _OWN_PROG_IDS_LOWER:
        return False
    return current != prog_id_for_ext(ext).strip().lower()


class RepairResult(int):
    """启动自愈的返回值：既是「修复总数」（兼容旧调用方的 ``int`` 语义），
    也把两类动作各自计数暴露出来。

    为什么用 ``int`` 子类而不是 dict/tuple：既有调用方
    （``gui/lake_view.py`` 里 ``if repaired:`` 与旧测试 ``eq(repaired, 4)``）
    都按整数使用。``isinstance(result, int)`` 为真、``> 0`` / ``== n`` 均成立，
    同时保留 ``.residual_fixed`` / ``.seized`` / ``.total`` / ``.legacy_purged``
    便于诊断与断言。

    Attributes:
        residual_fixed: 被改写默认值的扩展名集合（修正本产品残留，不看 UserChoice）。
        seized: 被抢占并升级的扩展名集合（UserChoice 属于本产品，已删除 UserChoice）。
        legacy_purged: ``LakeView.Document`` 键是否清理成功（HKCU 侧）。
    """

    def __new__(cls, residual_fixed=None, seized=None, legacy_purged=False):
        residual = set(residual_fixed or ())
        seized_set = set(seized or ())
        total = len(residual | seized_set)
        obj = super().__new__(cls, total)
        obj.residual_fixed = frozenset(residual)
        obj.seized = frozenset(seized_set)
        obj.legacy_purged = bool(legacy_purged)
        return obj

    @property
    def total(self) -> int:
        """修复的扩展名总数（去重后）。"""
        return int(self)

    def as_dict(self) -> Dict[str, Any]:
        """返回结构化摘要，便于日志 / 诊断输出。"""
        return {
            "total": self.total,
            "residual_fixed": sorted(self.residual_fixed),
            "seized": sorted(self.seized),
            "legacy_purged": self.legacy_purged,
        }


def needs_icon_repair(ext: str, userchoice: Optional[str],
                      effective: Optional[str]) -> bool:
    """**纯函数**：判断某扩展名是否需要（且允许）升级为分组 ProgID。

    只依据调用方传入的只读快照做判断，不访问注册表，便于测试与诊断复用。

    判定规则（两个条件都只指向「本程序已经占用的关联」）：

    1. ``UserChoice\\ProgId`` 是 :data:`REPAIR_TRIGGER_PROG_IDS` 之一
       （``Applications\\view.exe`` / ``LakeView.Document``）——用户确实在
       「打开方式」里选过本程序，只是 Windows 记的是应用级或历史通用 ProgID；
    2. **生效** ProgID（UserChoice → HKCU ``Software\\Classes\\<ext>`` → HKCR
       的解析结果）是上述两个非分组 ProgID 之一——旧版本写下的通用 ProgID，
       或历史遗留的应用级 ProgID。

    已经是本类型分组 ProgID 时返回 False（图标本来就正确）；生效值指向别家
    程序（如 ``MSEdgePDF``）或为空时同样返回 False——绝不抢占别人的关联。

    Args:
        ext: 带点的扩展名（如 ``".jpg"``）。
        userchoice: ``FileExts\\<ext>\\UserChoice\\ProgId`` 的只读快照。
        effective: ``read_effective_progid`` 的只读快照。

    Returns:
        需要升级时返回 ``True``。
    """
    target = prog_id_for_ext(ext).lower()
    if userchoice and userchoice.lower() == target:
        return False
    if userchoice and userchoice.lower() in _REPAIR_TRIGGER_LOWER:
        return True
    if not effective:
        return False
    current = effective.lower()
    if current == target:
        return False
    return current in _REPAIR_TRIGGER_LOWER


def read_icon_health(executable: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """**只读**诊断：逐扩展名报告「文件类型图标是否需要修复」。

    供启动日志 / 支持诊断 / 自动化断言使用。实现上只调用
    :func:`read_userchoice_progid` / :func:`read_effective_progid`
    （均为 ``OpenKey(KEY_READ)`` + ``QueryValueEx``）与 :func:`_icon_path`
    （仅 ``os.path.exists`` 探测），**不做任何键/值的创建、写入或删除**。

    Args:
        executable: 可执行文件绝对路径；None 时取 ``sys.executable``。

    Returns:
        ``{扩展名: {...}}``，每项包含 ``ext`` / ``prog_id``（应生效的分组
        ProgID）/ ``userchoice`` / ``effective`` / ``hkcu_default``（
        ``Software\\Classes\\<ext>`` 默认值的只读快照）/ ``is_own_residual``
        （默认值是否为本产品的**错误**残留）/ ``needs_default_value_fix``
        （是否需要只改默认值，与 UserChoice 无关）/ ``icon_file`` /
        ``icon_path`` / ``icon_available``（随包 ICO 是否存在）/
        ``needs_repair``（是否需要抢占并升级，取决于 UserChoice 归属）。
        非 Windows 平台返回空字典。
    """
    report: Dict[str, Dict[str, Any]] = {}
    if sys.platform != "win32":
        return report
    for ext in all_extensions():
        prog_id = prog_id_for_ext(ext)
        icon_file = ICON_FILES[prog_id]
        userchoice = read_userchoice_progid(ext)
        effective = read_effective_progid(ext)
        hkcu_default = _read_value(r"Software\Classes\%s" % ext, "")
        icon_path = _icon_path(icon_file, executable)
        fix_default = needs_default_value_fix(ext, hkcu_default)
        report[ext] = {
            "ext": ext,
            "prog_id": prog_id,
            "userchoice": userchoice,
            "effective": effective,
            "hkcu_default": hkcu_default,
            "is_own_residual": fix_default,
            "needs_default_value_fix": fix_default,
            "icon_file": icon_file,
            "icon_path": icon_path,
            "icon_available": bool(icon_path),
            "needs_repair": needs_icon_repair(ext, userchoice, effective),
        }
    return report


def read_effective_associations() -> Dict[str, bool]:
    """只读地检查哪些扩展名**实际生效**为由本程序打开。

    「属于本程序」包含分组 ProgID（``Lake View.Text`` 等，图标正确）、旧通用
    ProgID（``LakeView.Document``）与 Windows 自动生成的应用级 ProgID
    （``Applications\\view.exe``，图标为应用通用图标）。后者用于让设置页如实
    显示「其实已经是本程序打开的」状态——虽然图标不对，但确实不该显示未勾选。

    只读：仅 ``OpenKey(KEY_READ)`` + ``QueryValueEx``。
    """
    result: Dict[str, bool] = {}
    if sys.platform != "win32":
        return result
    for ext in all_extensions():
        result[ext] = _is_owned_prog_id(read_effective_progid(ext))
    return result


def read_own_associations() -> Dict[str, bool]:
    """只读地严格检查哪些扩展名的**生效** ProgID 正是本类型的分组 ProgID。

    与 :func:`read_effective_associations` 的区别：这里只认
    ``prog_id_for_ext(ext)``（如 ``.txt`` → ``Lake View.Text``）。
    应用级 ProgID ``Applications\\view.exe`` 虽然也是本程序打开，但图标是应用
    通用图标，属于「需要自愈」的漂移态，故此处返回 False，供设置页判断是否
    还要写一次注册表。

    只读实现：仅用 ``OpenKey(..., KEY_READ)`` 与 ``QueryValueEx`` 读取，
    不做任何形式的键/值创建、写入或删除。
    """
    result: Dict[str, bool] = {}
    if sys.platform != "win32":
        return result
    for ext in all_extensions():
        current = read_effective_progid(ext)
        result[ext] = bool(current) and current.lower() == prog_id_for_ext(ext).lower()
    return result


def read_system_associations() -> Dict[str, bool]:
    """只读地检查各扩展名**实际生效**的默认程序是否指向本程序。

    安装向导按扩展名写注册表默认值为分组 ProgID；用户也可能在 Windows
    「打开方式」里选过本程序（产生 ``Applications\\view.exe`` 或分组 ProgID）。
    本函数基于 :func:`read_effective_progid` 给出真实生效状态，用于首次打开
    设置对话框时反映安装向导 / 系统选择的真实结果。只读：仅 ``OpenKey(KEY_READ)``。
    """
    return read_effective_associations()


def repair_legacy_bindings(executable: Optional[str] = None,
                          purge_legacy: bool = False) -> RepairResult:
    """启动自愈：修正本产品残留 + 抢占本产品自己的关联 + 清掉废弃旧 ProgID。

    对 :func:`all_extensions` 的**全部**扩展名生效（7 个非图片类型 + 17 个图片
    类型），因为用户可能通过「打开方式 → Lake View」对任意图片类型做出过选择。

    两类**互相独立**的动作（2026-12 拆分，旧实现混成一条判定）：

    1. **修正本产品残留**（``residual_fixed``，:func:`needs_default_value_fix`）：
       ``HKCU\\Software\\Classes\\<ext>`` 的默认值是本产品 ProgID 但不是该扩展名
       的正确分组 ProgID → 改写为正确分组 ProgID。**这一步完全不看
       UserChoice**：改写默认值不会影响 UserChoice 的生效结果，所以即使
       UserChoice 指向别家（如 ``.tif`` → Photos AppX）也必须修——否则一旦别家
       关联失效，就会回落成我们那个「正确应用 + 错误通用图标」的残留值。
       真机复现：``.tif`` 的默认值正是 ``LakeView.Document``，且 1.4.0 启动后
       仍未被修（旧判定在 UserChoice 非本产品时直接 return False）。
    2. **抢占/升级**（``seized``，:func:`needs_icon_repair`）：``UserChoice``
       或生效 ProgID 是 ``Applications\\view.exe`` / ``LakeView.Document``
       （用户确实选过本程序，只是 Windows 记的是应用级/历史通用 ProgID）
       → 写分组 ProgID 并删除本产品自己的 UserChoice。
       别家的 UserChoice / 生效值一律不碰。

    两类动作都会写分组 ProgID 键（描述 + 专属图标 + 打开命令）与该扩展名默认值，
    因此同一扩展名同时命中时只计一次（``RepairResult`` 内部按集合去重）。

    安全边界（**绝不抢占别人的关联**）：
        * 找不到专属 ICO 时回退 ``"view.exe",0``（应用内嵌图标）而**不放弃修复**：
          分组 ProgID 的 ``DefaultIcon`` 永远指向一个真实存在的图标，绝不会把
          本程序的关联修成「无图标」；
        * 所有写入仅限 HKCU；删除的键仅限
          ``FileExts\\<ext>\\UserChoice``（走 :func:`_is_userchoice_key` 白名单）
          与我们自己创建的 ``Software\\Classes\\LakeView.Document`` 整棵子树
          （由 :func:`purge_legacy_progid` 负责，白名单校验后执行）；
        * UserChoice 不存在时删除被当作成功（不报错）；
        * 单条失败不影响其它扩展名，整体异常不外抛（启动路径绝不能被它拖崩）。

    Args:
        executable: 可执行文件绝对路径；None 时取 ``sys.executable``。
        purge_legacy: 是否顺带删除旧通用 ProgID 键（默认 **False**）。
            默认关闭是刻意的安全设计：删除整棵注册表子树不可撤销，且必须避免
            任何「非用户主动动作」的调用路径（含自动化测试）意外清理真机键。
            产品运行期由 ``gui/lake_view.py`` 启动自愈显式传 True；
            设置页「应用」通过计划里的 ``purge_legacy_progid`` 操作执行。

    Returns:
        :class:`RepairResult`（``int`` 子类）。
        ``int(...)`` = 修复的扩展名数量（去重后总数，
        与旧版本「返回 int 修复数」的调用方完全兼容）；
        ``.residual_fixed`` / ``.seized`` 分别给出两类动作各自的扩展名集合，
        ``.legacy_purged`` 表示 ``LakeView.Document`` 键是否已清理。
    """
    if sys.platform != "win32":
        return RepairResult()
    try:
        import winreg  # noqa: F401 - 确保平台可用
    except ImportError:
        return RepairResult()

    command = launcher_command(executable)

    def _ensure_prog_id(prog_id: str) -> None:
        """写分组 ProgID 键（描述 + 专属图标 + 打开命令）。"""
        prog_key = r"Software\Classes\%s" % prog_id
        _set_value(prog_key, "", winreg.REG_SZ,
                   PROG_ID_DESCRIPTIONS[prog_id])
        _set_value(prog_key + r"\DefaultIcon", "", winreg.REG_SZ,
                   icon_data(ICON_FILES[prog_id], executable))
        _set_value(prog_key + r"\shell\open\command", "", winreg.REG_SZ,
                   command)

    def _write_ext_default(ext: str, prog_id: str, previous: Optional[str]) -> None:
        """写 ``<ext>`` 默认值 + OpenWithProgIDs，并清掉旧通用 ProgID 值。"""
        ext_key = r"Software\Classes\%s" % ext
        # 备份原有默认值（仅当它不是我们的 ProgID 且非空）
        if previous and not _is_owned_prog_id(previous):
            _set_value(BACKUP_KEY, ext, winreg.REG_SZ, previous)
        _set_value(ext_key, "", winreg.REG_SZ, prog_id)
        ow_key = ext_key + r"\OpenWithProgIDs"
        _set_value(ow_key, prog_id, winreg.REG_SZ, "")
        _delete_value(ow_key, LEGACY_PROG_ID)

    residual_fixed: List[str] = []
    seized: List[str] = []

    def _repair_one(ext: str) -> Tuple[bool, bool]:
        """修复单个扩展名；返回 ``(residual_fixed, seized)``。异常由调用方吞掉。"""
        ext_key = r"Software\Classes\%s" % ext
        previous = _read_value(ext_key, "")
        userchoice = read_userchoice_progid(ext)
        effective = read_effective_progid(ext)
        fix_residual = needs_default_value_fix(ext, previous)
        seize = needs_icon_repair(ext, userchoice, effective)
        if not fix_residual and not seize:
            # 已生效为分组 ProgID / 别家程序 / 无关联：一律不碰
            return (False, False)
        prog_id = prog_id_for_ext(ext)
        _ensure_prog_id(prog_id)
        _write_ext_default(ext, prog_id, previous)
        if seize:
            # 只有「本产品自己的 UserChoice」才删除（白名单校验；不存在视为成功）
            uc_key = userchoice_key(ext)
            if _is_userchoice_key(uc_key):
                _delete_userchoice_key(uc_key)
        return (fix_residual, seize)

    result = RepairResult()
    try:
        for ext in all_extensions():
            try:
                fixed_residual, was_seized = _repair_one(ext)
                if fixed_residual:
                    residual_fixed.append(ext)
                if was_seized:
                    seized.append(ext)
            except Exception:
                continue
    except Exception:
        return result

    total = len(set(residual_fixed) | set(seized))
    legacy_purged = False
    if purge_legacy:
        try:
            # 旧通用 ProgID 整棵子树必须清掉：DefaultIcon 指向通用图标，
            # 留着就会在别家关联失效时回落成错误图标。HKLM 侧尽力而为。
            legacy_purged = bool(purge_legacy_progid().get("hkcu", False))
        except Exception:
            legacy_purged = False
    if total > 0:
        notify_shell_assoc_changed()
    result = RepairResult(residual_fixed, seized, legacy_purged)
    return result


def read_protocol_registered() -> bool:
    """**已废弃**：自定义 URL 协议已于 2026-12 移除，恒返回 False。

    保留函数仅为不破坏既有调用方签名（设置页历史版本 / 既有测试）。真实实现
    里不再读取 ``Software\\Classes\\lakeview``，也不再注册任何协议项。
    升级用户的残留键由安装包卸载段清理（``RegDeleteKeyIncludingSubkeys``）。

    Returns:
        始终为 ``False``。
    """
    return False
