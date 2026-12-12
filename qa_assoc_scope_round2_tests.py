# -*- coding: utf-8 -*-
"""QA（Edward/严过关）— 第二轮：4 组关联范围 / 图片不注册 / 自愈 / 设置页。

覆盖 team-lead 第二轮要求的 A/B/C/D：

* A 安装脚本 `LakeViewInstaller.iss` 的**文本级解析**（只读，不运行 ISCC）
* B `utils/file_association.py` 纯函数（图片完全忽略、7 类写入、归一化键）
* C `repair_legacy_bindings` 自愈语义（全 mock，绝不真实执行）
* D 设置页勾选区（offscreen + FakeConfig，绝不写盘/写注册表）

【安全约定】只调用纯函数 + 只读函数；`_set_value` / `_delete_value` /
`_delete_userchoice_key` / `apply_association_plan` / `notify_shell_assoc_changed`
一律 monkeypatch；不写配置、不写注册表。

运行：
    QT_QPA_PLATFORM=offscreen D:/App/Python/3.13.3/python.exe qa_assoc_scope_round2_tests.py
退出码 0 = 全部 PASS。
"""

import io
import os
import re
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# 生产机红线：**整体替换** winreg（必须在导入 utils.file_association 之前），
# 入口断言拿到的是假件；本文件会调用 repair_legacy_bindings，绝不能写真实注册表。
from tests._fake_winreg import (  # noqa: E402
    assert_fake_winreg, install_fake_winreg, print_readonly_snapshot)

WINREG = install_fake_winreg()
assert_fake_winreg()

from utils import file_association as fa  # noqa: E402

ISS_PATH = os.path.join(ROOT, "LakeViewInstaller.iss")
EXE = r"C:\Program Files\Lake\Lake View\view.exe"

IMAGE_EXTS = (
    ".png", ".jpg", ".jpeg", ".jfif", ".bmp", ".gif", ".tiff", ".tif",
    ".webp", ".ico", ".pbm", ".pgm", ".ppm", ".wbmp", ".tga", ".svg", ".xpm",
    # 2026-12 媒体批次：HEIF/HEIC 归入图片类（19 个图片扩展名）
    ".heic", ".heif")

RESULTS = []


def run(name, fn):
    try:
        fn()
        RESULTS.append((name, True, ""))
        print("[PASS] %s" % name)
    except AssertionError as exc:
        RESULTS.append((name, False, str(exc)))
        print("[FAIL] %s : %s" % (name, exc))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((name, False, repr(exc)))
        print("[FAIL] %s : %r" % (name, exc))


def ok(cond, msg):
    assert cond, msg


def eq(actual, expected, msg):
    assert actual == expected, "%s (期望 %r, 实际 %r)" % (msg, expected, actual)


class Patched(object):
    def __init__(self, module, **attrs):
        self.module = module
        self.new = attrs
        self.old = {}

    def __enter__(self):
        for name, value in self.new.items():
            self.old[name] = getattr(self.module, name)
            setattr(self.module, name, value)
        return self

    def __exit__(self, *_exc):
        for name, value in self.old.items():
            setattr(self.module, name, value)
        return False


# ══════════════════════ ISS 解析基础设施 ══════════════════════
def read_iss():
    with io.open(ISS_PATH, "r", encoding="utf-8-sig", errors="ignore") as handle:
        return handle.read().splitlines()


def iss_defines():
    """解析 ``#define NAME "value"``（不执行 ISCC，仅文本展开用）。"""
    defs = {}
    for line in read_iss():
        match = re.match(r'^#define\s+(\w+)\s+"([^"]*)"\s*$', line.strip())
        if match:
            defs[match.group(1)] = match.group(2)
    return defs


_DEFS = None


def expand(text):
    """展开 ``{#MyAppName}`` 这类预处理器常量（3 轮足够覆盖嵌套）。"""
    global _DEFS
    if _DEFS is None:
        _DEFS = iss_defines()
    out = text
    for _ in range(3):
        for name, value in _DEFS.items():
            out = out.replace("{#%s}" % name, value)
    return out


def iss_sections():
    """返回 {段名: [(行号, 原文), ...]}（保留注释行，便于断言“未被注释掉”）。"""
    sections = {}
    current = None
    for idx, line in enumerate(read_iss(), start=1):
        stripped = line.strip()
        match = re.match(r"^\[(\w+)\]$", stripped)
        if match:
            current = match.group(1)
            sections[current] = []
            continue
        if current is not None:
            sections[current].append((idx, line))
    return sections


def code_lines(section_items):
    """过滤掉注释行与空行。"""
    out = []
    for idx, line in section_items:
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        out.append((idx, stripped))
    return out


def parse_registry():
    """把 [Registry] 段解析成 dict 列表（只读文本，不执行）。"""
    entries = []
    for idx, line in code_lines(iss_sections()["Registry"]):
        params = {}
        for chunk in line.split(";"):
            if ":" not in chunk:
                continue
            key, value = chunk.split(":", 1)
            params[key.strip()] = value.strip()
        params["_line"] = idx
        params["_raw"] = line
        entries.append(params)
    return entries


def subkey_of(entry):
    return expand(entry.get("Subkey", "").strip('"'))


def value_name_of(entry):
    return expand(entry.get("ValueName", "").strip('"'))


def value_data_of(entry):
    return expand(entry.get("ValueData", "").strip('"'))


def tasks_of(entry):
    return entry.get("Tasks", "")


# ══════════════════════ A. 安装脚本文本级解析 ══════════════════════
def test_a1_tasks_exactly_four_and_flags():
    tasks = code_lines(iss_sections()["Tasks"])
    assoc = [(idx, line) for idx, line in tasks if '"assoc_' in line]
    eq(len(assoc), 4, "A1 关联任务应恰为 4 个（实际 %d）" % len(assoc))
    names = []
    for idx, line in assoc:
        match = re.search(r'Name:\s*"([^"]+)"', line)
        names.append(match.group(1) if match else "")
    eq(names, ["assoc_pdf", "assoc_md", "assoc_txt", "assoc_web"],
       "A1 关联任务名/顺序应为 assoc_pdf/md/txt/web")

    by_name = {}
    for idx, line in assoc:
        match = re.search(r'Name:\s*"([^"]+)"', line)
        by_name[match.group(1)] = (idx, line)

    for name in ("assoc_pdf", "assoc_md"):
        ok("unchecked" not in by_name[name][1],
           "A1 %s 应默认勾选（不得含 unchecked），行 %d" % (name, by_name[name][0]))
    for name in ("assoc_txt", "assoc_web"):
        ok("unchecked" in by_name[name][1],
           "A1 %s 应默认不勾选（含 Flags: unchecked），行 %d"
           % (name, by_name[name][0]))

    # 不得有第 5 个 assoc 任务，且 assoc 行不得用 checkedonce
    all_tasks = code_lines(iss_sections()["Tasks"])
    eq(len([1 for _i, l in all_tasks if "Name:" in l]), 6,
       "A1 [Tasks] 应恰 6 条（4 assoc + desktopicon + runafterinstall）")
    for idx, line in assoc:
        ok("checkedonce" not in line,
           "A1 assoc 任务不得使用 checkedonce，行 %d" % idx)

    setup = code_lines(iss_sections()["Setup"])
    ok(any(re.match(r"^UsePreviousTasks\s*=\s*yes$", line, re.I)
           for _i, line in setup),
       "A1 [Setup] 应存在 UsePreviousTasks=yes")


def test_a2_curpagechanged_does_not_force_tasks():
    lines = read_iss()
    start = None
    for idx, line in enumerate(lines, start=1):
        if re.match(r"^\s*procedure\s+CurPageChanged\(", line):
            start = idx
            break
    ok(start is not None, "A2 应存在 CurPageChanged 过程")
    body = []
    for line in lines[start:]:
        body.append(line)
        if re.match(r"^\s*end;\s*$", line):
            break
    body_text = "\n".join(body)
    ok("WizardIsTaskSelected" not in body_text,
       "A2 CurPageChanged 不得强制勾选任务（发现 WizardIsTaskSelected）")
    ok("assoc_" not in body_text, "A2 CurPageChanged 不得引用 assoc_* 任务")


def test_a3_ext_defaults_exactly_seven_and_mapping():
    entries = parse_registry()
    expected = {
        ".pdf": "Lake View.PDF", ".md": "Lake View.MD",
        ".txt": "Lake View.Text",
        ".html": "Lake View.Web", ".htm": "Lake View.Web",
        ".xhtml": "Lake View.Web", ".mhtml": "Lake View.Web",
    }
    found = {}
    for entry in entries:
        subkey = subkey_of(entry)
        if re.match(r"^\.[A-Za-z0-9]+$", subkey) and value_name_of(entry) == "":
            found[subkey] = entry
    eq(sorted(found), sorted(expected),
       "A3 .ext 默认值行应恰为 7 个（实际 %r）" % (sorted(found),))
    for ext, prog_id in expected.items():
        entry = found[ext]
        eq(value_data_of(entry), prog_id,
           "A3 %s 默认 ProgID 应为 %s（行 %d）" % (ext, prog_id, entry["_line"]))
        ok(tasks_of(entry).startswith("assoc_"),
           "A3 %s 行必须绑定 assoc_* 任务（行 %d）" % (ext, entry["_line"]))


def test_a4_group_progids_and_icons():
    entries = parse_registry()
    wanted = {
        "Lake View.PDF": "pdf_icon.ico",
        "Lake View.MD": "md_icon.ico",
        "Lake View.Text": "txt_icon.ico",
        "Lake View.Web": "web_icon.ico",
    }
    for prog_id, icon in wanted.items():
        icons = [e for e in entries
                 if subkey_of(e) == "%s\\DefaultIcon" % prog_id]
        eq(len(icons), 1, "A4 %s 应恰 1 条 DefaultIcon（实际 %d）"
           % (prog_id, len(icons)))
        ok(value_data_of(icons[0]).endswith(icon),
           "A4 %s 图标应为 %s（实际 %s，行 %d）"
           % (prog_id, icon, value_data_of(icons[0]), icons[0]["_line"]))
        ok(tasks_of(icons[0]) == "" and "Check: ShouldInstallM" in icons[0]["_raw"],
           "A4 %s\\DefaultIcon 应无条件注册（不带 Tasks:，仅带 Check）——"
           "分组 ProgID 只是图标字典，不是默认关联（行 %d）"
           % (prog_id, icons[0]["_line"]))
    # 2026-12 修订：图片分组 ProgID（Lake View.Image）也必须在安装期无条件写入，
    # 否则自愈把 .jpg 的 UserChoice 升级到该 ProgID 时只会得到空白图标。
    image_prog = [e for e in entries
                  if subkey_of(e) == "Lake View.Image"
                  or subkey_of(e).startswith("Lake View.Image\\")]
    eq(len(image_prog), 5, "A4 Lake View.Image 应恰 5 条定义行（实际 %d: %r）"
       % (len(image_prog), [subkey_of(e) for e in image_prog]))
    image_icon = [e for e in image_prog
                  if subkey_of(e) == "Lake View.Image\\DefaultIcon"]
    eq(len(image_icon), 1, "A4 Lake View.Image\\DefaultIcon 应恰 1 条")
    if image_icon:
        ok(value_data_of(image_icon[0]).endswith("image_icon.ico"),
           "A4 图片 ProgID 图标应为 image_icon.ico（实际 %s）"
           % value_data_of(image_icon[0]))
    for entry in image_prog:
        ok(tasks_of(entry) == "",
           "A4 Lake View.Image 定义行不得带 Tasks:（行 %d）" % entry["_line"])
    # 图片扩展名的默认值 / OpenWithProgIDs 仍然一条都不许写
    image_ext_rows = [e for e in entries
                      if subkey_of(e).split("\\")[0].lower() in (
                          ".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp",
                          ".tif", ".tiff", ".ico", ".svg")]
    eq(image_ext_rows, [], "A4 安装期不得为图片扩展名写任何关联行")


def test_a5_openwithprogids_exactly_seven():
    entries = parse_registry()
    rows = [e for e in entries if subkey_of(e).lower().endswith(r"\openwithprogids")]
    eq(len(rows), 7, "A5 OpenWithProgIDs 应恰 7 行（实际 %d: %r）"
       % (len(rows), [subkey_of(e) for e in rows]))
    pairs = {(subkey_of(e).split("\\")[0], value_name_of(e)) for e in rows}
    expected = {
        (".pdf", "Lake View.PDF"), (".md", "Lake View.MD"),
        (".txt", "Lake View.Text"), (".html", "Lake View.Web"),
        (".htm", "Lake View.Web"), (".xhtml", "Lake View.Web"),
        (".mhtml", "Lake View.Web"),
    }
    eq(pairs, expected, "A5 OpenWithProgIDs 的 ext/ProgID 组合不符")
    for entry in rows:
        ok(tasks_of(entry).startswith("assoc_"),
           "A5 OpenWithProgIDs 行必须绑定 assoc_* 任务（行 %d）"
           % entry["_line"])


def test_a6_no_image_rows_in_install_section():
    entries = parse_registry()
    offenders = []
    for entry in entries:
        subkey = subkey_of(entry)
        if subkey.endswith("SupportedTypes"):
            continue          # 「打开方式」枚举专用，单独在 A7 校验
        for ext in IMAGE_EXTS:
            # 作为独立键段出现（".png" / ".png\OpenWithProgIDs"）
            if re.search(r"(^|\\)%s($|\\)" % re.escape(ext), subkey):
                offenders.append((entry["_line"], subkey, ext))
            if value_name_of(entry).lower() == ext:
                offenders.append((entry["_line"], subkey, ext + " (ValueName)"))
    eq(offenders, [],
       "A6 安装期 [Registry] 不得出现任何图片扩展名注册行：%r" % (offenders,))


def test_a7_supported_types_24_without_tasks():
    # 名称沿用历史（24 -> 26 是 2026-12 媒体批次新增 .heic/.heif 后的数量）
    entries = parse_registry()
    rows = [e for e in entries if subkey_of(e).endswith("SupportedTypes")]
    eq(len(rows), 26, "A7 SupportedTypes 应恰 26 行（实际 %d）" % len(rows))
    names = {value_name_of(e) for e in rows}
    eq(names, set(fa.all_extensions()), "A7 SupportedTypes 应覆盖全部 26 种扩展名")
    for entry in rows:
        eq(tasks_of(entry), "", "A7 SupportedTypes 不得绑定 Tasks（行 %d）"
           % entry["_line"])
        ok(subkey_of(entry).startswith("Applications\\"),
           "A7 SupportedTypes 应位于 Applications\\view.exe 下")


def test_a8_commands_and_protocol():
    """命令行注册齐全；自定义 URL 协议已于 2026-12 移除（注册行应为 0）。"""
    entries = parse_registry()
    commands = [e for e in entries
                if subkey_of(e).lower().endswith(r"shell\open\command")]
    ok(len(commands) >= 5, "A8 shell\\open\\command 行数异常: %d" % len(commands))
    for entry in commands:
        raw = expand(entry["_raw"])
        # Inno 里字面量引号写成 ""，实际命令行形如 "C:\...\view.exe" "%1"
        ok('""%1""' in raw,
           "A8 command 必须带 \"%%1\" 占位符（行 %d: %s）"
           % (entry["_line"], raw))
    proto = [e for e in entries if subkey_of(e).startswith("Software\\Classes\\lakeview")]
    eq(len(proto), 0, "A8 协议已移除，注册行应为 0（实际 %d）" % len(proto))


def strip_pascal_comments(text):
    """去掉 Pascal 的花括号注释与 ``//`` 行注释，只看可执行代码。"""
    out = re.sub(r"\{.*?\}", "", text, flags=re.S)
    out = re.sub(r"//[^\n]*", "", out)
    return out


def procedure_body(text, name):
    """取 Pascal 过程 / 函数体（以行首 ``end;`` 收尾，兼容内部缩进的 begin/end）。

    返回 ``None`` 表示该过程不存在；调用方负责断言。
    """
    match = re.search(
        r"(?:procedure|function)\s+%s\s*(?:\([^)]*\))?\s*(?::\s*\w+\s*)?;(.*?)\nend;"
        % re.escape(name), text, re.S)
    return match.group(1) if match else None


def test_a9_apply_selected_associations_scope():
    text = "\n".join(read_iss())
    body = procedure_body(text, "ApplySelectedAssociations")
    ok(body is not None, "A9 应存在 ApplySelectedAssociations 过程")
    exts = re.findall(r"Exts\.Add\('([^']+)'\)", body)
    eq(sorted(exts), sorted(fa.ASSOCIATION_EXTENSIONS),
       "A9 ApplySelectedAssociations 的扩展名集合应恰为那 7 个（实际 %r）" % (exts,))
    eq(len(exts), len(set(exts)), "A9 扩展名不得重复")
    ok("WizardIsTaskSelected" in body, "A9 应按任务勾选分流")
    # 未勾选分支必须逐值比对，绝不无条件删除
    ok(re.search(r"Uppercase\(CurrentValue\)\s*=\s*Uppercase\(ProgId\)", body),
       "A9 未勾选时删除默认值前必须比对是否本产品 ProgID")
    ok(re.search(r"Uppercase\(UserProgId\)\s*=\s*Uppercase\(ProgId\)", body),
       "A9 未勾选时删除 UserChoice 前必须比对是否本产品 ProgID")
    # 勾选分支才允许清 UserChoice
    branches = re.split(r"if\s+WizardIsTaskSelected\(TaskName\)\s+then", body)
    ok(len(branches) >= 2, "A9 应存在 WizardIsTaskSelected 分支")
    selected = branches[1].split("else", 1)[0]
    ok("RegDeleteKeyIncludingSubkeys(HKCU, UserChoiceKeyOfExt(Ext))"
       in selected,
       "A9 勾选分支应清 UserChoice")

    # ── 未勾选分支：必须同时覆盖 HKCR 与 HKCU\Software\Classes 两侧 ──
    ok("else" in branches[1], "A9 应存在未勾选（else）分支")
    unselected = branches[1].split("else", 1)[1]
    ok("RegQueryStringValue(HKCR, Ext, '', CurrentValue)" in unselected,
       "A9 未勾选分支应查询 HKCR\\<ext> 默认值")
    ok("HkcuKey := 'Software\\Classes\\' + Ext;" in unselected,
       "A9 未勾选分支应构造 HKCU\\Software\\Classes\\<ext> 键路径")
    ok("RegQueryStringValue(HKCU, HkcuKey, '', CurrentValue)" in unselected,
       "A9 未勾选分支应查询 HKCU\\Software\\Classes\\<ext> 默认值")
    eq(len(re.findall(r"Uppercase\(CurrentValue\)\s*=\s*Uppercase\(ProgId\)",
                      unselected)), 2,
       "A9 HKCR 与 HKCU 两侧删默认值前都必须逐值比对（应恰 2 处）")
    ok("RegDeleteValue(HKCR, Ext, '')" in unselected,
       "A9 未勾选分支应删除 HKCR\\<ext> 默认值")
    ok("RegDeleteValue(HKCU, HkcuKey, '')" in unselected,
       "A9 未勾选分支应删除 HKCU\\Software\\Classes\\<ext> 默认值")

    # 两侧 OpenWithProgIDs：本产品 ProgID + 旧通用 ProgID 的逐值清理
    for hive, keyexpr in (("HKCR", "Ext"), ("HKCU", "HkcuKey")):
        for value in ("ProgId", "'LakeView.Document'"):
            pattern = (r"RegDeleteValue\(%s, %s \+ '\\OpenWithProgIDs', %s\)"
                       % (hive, re.escape(keyexpr), re.escape(value)))
            ok(re.search(pattern, unselected),
               "A9 未勾选分支应清理 %s\\...\\OpenWithProgIDs 下的值 %s"
               % (hive, value))

    # 未勾选分支只允许删 UserChoice 键，绝不允许整键删除 <ext>
    eq(len(re.findall(r"RegDeleteKeyIncludingSubkeys\(", unselected)), 1,
       "A9 未勾选分支只应删除 1 个键（UserChoice）")
    ok("RegDeleteKeyIncludingSubkeys(HKCU, UserChoiceKeyOfExt(Ext))"
       in unselected,
       "A9 未勾选分支唯一的整键删除必须是 UserChoice")


def test_a10_uninstall_scope():
    text = expand("\n".join(read_iss()))
    body = procedure_body(text, "InitializeUninstaller")
    ok(body is not None, "A10 应存在 InitializeUninstaller 过程")
    for prog in ("Lake View.PDF", "Lake View.MD", "Lake View.Text",
                 "Lake View.Web", "Lake View.Image"):
        ok(prog in body, "A10 卸载应清理 ProgID %s" % prog)
    ok("Applications\\view.exe" in body,
       "A10 卸载应清理 Applications 项（整键）")
    ok("Software\\Classes\\lakeview" in body, "A10 卸载应清理 lakeview 协议")
    ow = re.findall(r"RegDeleteValue\(HKCR, '([^']+)\\OpenWithProgIDs'",
                    body)
    eq(len(ow), 7, "A10 卸载应清理 7 个扩展名的 OpenWithProgIDs（实际 %d）"
       % len(ow))
    eq(sorted(ow), sorted(fa.ASSOCIATION_EXTENSIONS),
       "A10 HKCR\\<ext>\\OpenWithProgIDs 清理必须覆盖那 7 个关联扩展名"
       "（实际 %r）" % (sorted(ow),))

    # ── 新增：卸载必须逐值清理 HKCR 与 HKCU 两侧残留 ──
    ok(re.search(r"RemoveOwnAssociationValues\s*;", body),
       "A10 卸载必须调用 RemoveOwnAssociationValues 逐值清理两侧残留")
    helper = procedure_body(text, "RemoveOwnAssociationValues")
    ok(helper is not None, "A10 应存在 RemoveOwnAssociationValues 过程")

    exts = re.findall(r"Exts\.Add\('([^']+)'\)", helper)
    eq(len(exts), 26,
       "A10 逐值清理应覆盖 26 个扩展名（7 关联 + 19 图片），实际 %d"
       % len(exts))
    eq(len(exts), len(set(exts)), "A10 卸载扩展名不得重复")
    eq(sorted(exts),
       sorted(set(fa.ASSOCIATION_EXTENSIONS) | set(IMAGE_EXTS)),
       "A10 卸载扩展名集合应为 7 个关联扩展名 + 19 个图片扩展名")

    # 默认值：两侧都要查、都要逐值比对
    ok("RegQueryStringValue(HKCR, Ext, '', Value)" in helper,
       "A10 应查询 HKCR\\<ext> 默认值")
    ok("RegQueryStringValue(HKCU, Key, '', Value)" in helper,
       "A10 应查询 HKCU\\Software\\Classes\\<ext> 默认值")
    eq(len(re.findall(r"if IsOwnProgIdValue\(Value\) then", helper)), 2,
       "A10 两侧默认值删除前都必须逐值比对（应恰 2 处 IsOwnProgIdValue）")
    ok("RegDeleteValue(HKCR, Ext, '')" in helper,
       "A10 应删除 HKCR\\<ext> 默认值")
    ok("RegDeleteValue(HKCU, Key, '')" in helper,
       "A10 应删除 HKCU\\Software\\Classes\\<ext> 默认值")

    # 两侧 OpenWithProgIDs 中本产品的值（含旧通用 ProgID）
    own_values = ["'%s'" % p for p in
                  ("Lake View.PDF", "Lake View.MD", "Lake View.Text",
                   "Lake View.Web", "Lake View.Image", "LakeView.Document")]
    for hive, keyexpr in (("HKCR", "Ext"), ("HKCU", "Key")):
        for value in own_values:
            pattern = (r"RegDeleteValue\(%s, %s \+ '\\OpenWithProgIDs', %s\)"
                       % (hive, re.escape(keyexpr), re.escape(value)))
            ok(re.search(pattern, helper),
               "A10 应清理 %s\\...\\OpenWithProgIDs 下的值 %s"
               % (hive, value))

    # Applications\view.exe 绝不能作为「默认值删除」的判定条件
    ok("view.exe" not in strip_pascal_comments(helper)
       and "Applications" not in strip_pascal_comments(helper),
       "A10 默认值清理不得把 Applications\\view.exe 当作本产品默认值")
    judge = procedure_body(text, "IsOwnProgIdValue")
    ok(judge is not None, "A10 应存在 IsOwnProgIdValue 判定函数")
    judge_code = strip_pascal_comments(judge)
    ok("view.exe" not in judge_code and "Applications" not in judge_code,
       "A10 IsOwnProgIdValue 不得把 Applications\\view.exe 判为本产品默认值")
    for name in ("Lake View.PDF", "Lake View.MD", "Lake View.Text",
                 "Lake View.Web", "Lake View.Image", "LakeView.Document"):
        ok(name in judge, "A10 IsOwnProgIdValue 应包含 %s" % name)

    # 只删值，绝不删 <ext> 键本身（可能含别家程序的数据）
    ok("RegDeleteKey" not in helper,
       "A10 逐值清理不得删除任何键（HKCU\\Software\\Classes\\<ext> 可能含别家数据）")


def test_a11_assoc_pdf_aligned_with_others():
    """assoc_pdf 必须与 assoc_md/txt/web 对齐：都带 ``Check: ShouldInstallM``。"""
    tasks = code_lines(iss_sections()["Tasks"])
    rows = {}
    for idx, line in tasks:
        match = re.search(r'Name:\s*"(assoc_[^"]+)"', line)
        if match:
            rows[match.group(1)] = (idx, line)
    eq(sorted(rows), ["assoc_md", "assoc_pdf", "assoc_txt", "assoc_web"],
       "A11 应恰 4 条 assoc_* 任务")
    for name, (idx, line) in rows.items():
        ok("Check: ShouldInstallM" in line,
           "A11 %s 必须带 Check: ShouldInstallM（行 %d）" % (name, idx))

    # [Registry] 里任务门控的 PDF 关联行只剩 2 条：`.pdf` 默认值 + OpenWithProgIDs。
    # 2026-12 修订：5 个分组 ProgID 的**定义**改为无条件写入（不带 Tasks:），
    # 所以此处不再期望 7 行；ProgID 定义行单独在下方校验。
    entries = parse_registry()
    pdf_rows = [e for e in entries if tasks_of(e).startswith("assoc_pdf")]
    eq(len(pdf_rows), 2, "A11 PDF 任务门控行应恰 2 行（实际 %d: %r）"
       % (len(pdf_rows), [subkey_of(e) for e in pdf_rows]))
    for entry in pdf_rows:
        ok("Check: ShouldInstallM" in entry["_raw"],
           "A11 PDF 注册行必须带 Check: ShouldInstallM（行 %d）"
           % entry["_line"])
    pdf_defs = [e for e in entries
                if subkey_of(e) == "Lake View.PDF"
                or subkey_of(e).startswith("Lake View.PDF\\")]
    eq(len(pdf_defs), 5, "A11 Lake View.PDF 定义应恰 5 行（实际 %d: %r）"
       % (len(pdf_defs), [subkey_of(e) for e in pdf_defs]))
    for entry in pdf_defs:
        ok("Check: ShouldInstallM" in entry["_raw"],
           "A11 PDF ProgID 定义行必须带 Check: ShouldInstallM（行 %d）"
           % entry["_line"])
        ok(tasks_of(entry) == "",
           "A11 PDF ProgID 定义行不得带 Tasks:（行 %d）" % entry["_line"])

    # 其余 3 组的注册行也都带 Check（对齐而非单点修补）
    for ext in (".md", ".txt", ".html", ".htm", ".xhtml", ".mhtml"):
        rows_ext = [e for e in entries if subkey_of(e).upper() == ext.upper()]
        eq(len(rows_ext), 1, "A11 %s 默认值行应恰 1 条" % ext)
        ok("Check: ShouldInstallM" in rows_ext[0]["_raw"],
           "A11 %s 默认值行必须带 Check: ShouldInstallM（行 %d）"
           % (ext, rows_ext[0]["_line"]))


def test_a12_no_dead_code_after_return():
    """`repair_legacy_bindings` 的 ``return`` 之后不得有任何可执行语句。"""
    import ast

    path = os.path.join(ROOT, "utils", "file_association.py")
    with io.open(path, "r", encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source)
    func = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "repair_legacy_bindings":
            func = node
            break
    ok(func is not None, "A12 应存在 repair_legacy_bindings")

    # 顶层语句里：FunctionDef 本身的 body 中，return 之后不得再有语句
    returns = [i for i, stmt in enumerate(func.body)
               if isinstance(stmt, ast.Return)]
    ok(returns, "A12 repair_legacy_bindings 应有 return 语句")
    eq(returns[-1], len(func.body) - 1,
       "A12 repair_legacy_bindings 的最后一个语句必须是 return"
       "（其后还有 %d 条死代码）" % (len(func.body) - 1 - returns[-1]))

    # notify_shell_assoc_changed 在该函数内只允许出现 1 次调用
    calls = [node for node in ast.walk(func)
             if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name)
             and node.func.id == "notify_shell_assoc_changed"]
    eq(len(calls), 1,
       "A12 repair_legacy_bindings 内 notify_shell_assoc_changed 应只调用 1 次"
       "（实际 %d）" % len(calls))
    ok(calls[0].lineno < func.body[returns[-1]].lineno,
       "A12 notify_shell_assoc_changed 调用必须位于最后一个 return 之前")


# ══════════════════════ B. file_association 纯函数 ══════════════════════
def plan_for(checked, userchoice=None, force_clear=(), register_protocol=False):
    return fa.build_association_plan(
        checked, executable=EXE, register_protocol=register_protocol,
        userchoice=userchoice, force_clear=force_clear)


def test_b1_images_fully_ignored():
    plan = plan_for({".png": True, ".jpg": True})
    raw = "\n".join(op.get("key", "") + "|" + str(op.get("name", ""))
                    for op in plan)
    for ext in (".png", ".jpg"):
        ok(r"Software\Classes\%s" % ext not in raw,
           "B1 图片 %s 不得出现 Classes\\%s 写入" % (ext, ext))
        ok(r"Software\Classes\%s\OpenWithProgIDs" % ext not in raw,
           "B1 图片 %s 不得出现 OpenWithProgIDs 写入" % ext)
    ok(not any(op.get("ext") in (".png", ".jpg") for op in plan),
       "B1 计划中不得含图片扩展名的 op")
    ok(not any(op.get("op") in ("restore", "delete_key") for op in plan),
       "B1 图片不得生成 restore / delete_key")
    supported = {op["name"] for op in plan
                 if op.get("key", "").endswith("SupportedTypes")}
    eq(len(supported), 26, "B1 SupportedTypes 仍应含 26 项")


def test_b2_all_seven_non_image_written():
    checked = {ext: True for ext in fa.ASSOCIATION_EXTENSIONS}
    plan = plan_for(checked)
    for ext in fa.ASSOCIATION_EXTENSIONS:
        prog_id = fa.prog_id_for_ext(ext)
        defaults = [op for op in plan
                    if op.get("key") == r"Software\Classes\%s" % ext
                    and op.get("name") == ""]
        eq(len(defaults), 1, "B2 %s 应写 1 条默认值" % ext)
        eq(defaults[0]["data"], prog_id, "B2 %s 默认值应为 %s" % (ext, prog_id))
        ok(defaults[0].get("backup") is True, "B2 %s 应带 backup 标记" % ext)
        ow = [op for op in plan
              if op.get("key") == r"Software\Classes\%s\OpenWithProgIDs" % ext
              and op.get("name") == prog_id and op.get("op") == "set"]
        eq(len(ow), 1, "B2 %s 应写 OpenWithProgIDs\\%s" % (ext, prog_id))
    # 4 个分组 ProgID 键
    prog_keys = {op["key"] for op in plan
                 if op.get("key", "").startswith("Software\\Classes\\Lake View.")}
    for prog_id in ("Lake View.PDF", "Lake View.MD", "Lake View.Text",
                    "Lake View.Web"):
        ok(r"Software\Classes\%s" % prog_id in prog_keys,
           "B2 应写分组 ProgID %s" % prog_id)


def test_b3_constants():
    eq(fa.DEFAULT_ENABLED_EXTENSIONS, (".pdf", ".md"),
       "B3 默认勾选应为 PDF + MD")
    eq(len(fa.ASSOCIATION_EXTENSIONS), 7,
       "B3 ASSOCIATION_EXTENSIONS 应恰 7 项")
    catalog_order = [ext for ext, _d, _g in fa.EXTENSION_CATALOG
                     if ext in set(fa.ASSOCIATION_EXTENSIONS)]
    eq(list(fa.ASSOCIATION_EXTENSIONS), catalog_order,
       "B3 ASSOCIATION_EXTENSIONS 顺序应与 EXTENSION_CATALOG 一致")
    eq(set(IMAGE_EXTS) | set(fa.ASSOCIATION_EXTENSIONS), set(fa.all_extensions()),
       "B3 19 图片 + 7 关联 == 26 全量扩展名")
    eq(set(fa.IMAGE_EXTENSIONS), set(IMAGE_EXTS), "B3 IMAGE_EXTENSIONS 应为 19 项")


def test_b4_normalize_and_same_key_deleted():
    eq(fa._normalize_key("a/b\\c/"), r"a\b\c", "B4 应把 / 归一为 \\ 并去尾斜杠")
    eq(fa._normalize_key("\\\\a\\b\\\\"), r"a\b", "B4 应去掉首尾多余反斜杠")
    eq(fa._normalize_key(None), "", "B4 非字符串应返回空串")

    raw = ("Software/Microsoft/Windows/CurrentVersion/Explorer"
           "/FileExts/.txt/UserChoice/")
    captured = {}

    def fake_delete(key):
        captured["deleted"] = key

    with Patched(fa, _delete_userchoice_key=fake_delete):
        applied, errors = fa.apply_association_plan(
            [{"op": "delete_key", "key": raw, "ext": ".txt"}])
    eq(errors, [], "B4 归一化后可识别的路径不应报错")
    eq(applied, 1, "B4 应计 1 次成功")
    eq(captured.get("deleted"),
       fa.USERCHOICE_ROOT + r"\.txt\UserChoice",
       "B4 白名单通过的目标与实际删除目标必须完全一致（且归一化）")


def test_b5_userchoice_rules_unchanged():
    # own
    plan = plan_for({".txt": True}, userchoice={".txt": "Applications\\view.exe"})
    dl = [op for op in plan if op.get("op") == "delete_key"]
    eq(len(dl), 1, "B5 own 应生成 1 条 delete_key")
    eq(dl[0]["reason"], "own", "B5 own 归因")
    # foreign 不抢占
    plan = plan_for({".txt": True}, userchoice={".txt": "MSEdgeHTM"})
    eq([op for op in plan if op.get("op") == "delete_key"], [],
       "B5 非 force 不得删别家")
    # forced
    plan = plan_for({".txt": True}, userchoice={".txt": "MSEdgeHTM"},
                    force_clear={".txt"})
    dl = [op for op in plan if op.get("op") == "delete_key"]
    eq(dl[0]["reason"], "forced", "B5 forced 归因")
    # uncheck
    plan = plan_for({".txt": False}, userchoice={".txt": "Lake View.Text"})
    dl = [op for op in plan if op.get("op") == "delete_key"]
    eq(dl[0]["reason"], "uncheck", "B5 uncheck 归因")


# ══════════════════════ C. 自愈语义（全 mock）══════════════════════
def _repair(userchoice_map, effective_map, icon_available=True):
    writes, deletes, notify = [], [], []

    with Patched(
            fa,
            read_userchoice_progid=lambda ext: userchoice_map.get(ext),
            read_effective_progid=lambda ext: effective_map.get(ext),
            _set_value=lambda k, n, t, d: writes.append((k, n, d)),
            _delete_value=lambda k, n: deletes.append((k, n)),
            _delete_userchoice_key=lambda k: deletes.append((k, "<dk>")),
            _read_value=lambda k, n: None,
            _icon_path=lambda f, e=None: (os.path.join(ROOT, f)
                                          if icon_available else None),
            notify_shell_assoc_changed=lambda: notify.append(1)):
        repaired = fa.repair_legacy_bindings(EXE)
    return repaired, writes, deletes, notify


def test_c1_effective_legacy_is_repaired():
    repaired, writes, deletes, _n = _repair(
        {".tga": None, ".xpm": None},
        {".tga": "LakeView.Document", ".xpm": "LakeView.Document"})
    eq(repaired, 2, "C1 UserChoice 缺失但 effective=LakeView.Document 应修复 2 个")
    defaults = {w[0]: w[2] for w in writes if w[1] == ""}
    eq(defaults.get(r"Software\Classes\.tga"), "Lake View.Image",
       "C1 .tga 应写 Lake View.Image 默认值")
    eq(defaults.get(r"Software\Classes\.xpm"), "Lake View.Image",
       "C1 .xpm 应写 Lake View.Image 默认值")


def test_c2_foreign_effective_untouched():
    repaired, writes, deletes, notify = _repair(
        {".png": None, ".pdf": None},
        {".png": "pngfile", ".pdf": "MSEdgePDF"})
    eq(repaired, 0, "C2 别家 effective 不应修复")
    eq(writes, [], "C2 不得产生任何写入")
    eq(deletes, [], "C2 不得产生任何删除")
    eq(notify, [], "C2 不应刷新外壳")


def test_c3_image_with_app_progid_upgraded():
    repaired, writes, deletes, notify = _repair(
        {".png": "Applications\\view.exe"}, {".png": "Applications\\view.exe"})
    eq(repaired, 1, "C3 图片若由 view.exe 打开应升级 1 个")
    defaults = {w[0]: w[2] for w in writes if w[1] == ""}
    eq(defaults.get(r"Software\Classes\.png"), "Lake View.Image",
       "C3 应写 .png 默认值 = Lake View.Image")
    icon = [w for w in writes
            if w[0] == r"Software\Classes\Lake View.Image\DefaultIcon"]
    eq(len(icon), 1, "C3 应写 Lake View.Image 的 DefaultIcon")
    ok(icon[0][2].endswith("image_icon.ico\""),
       "C3 图标应指向 image_icon.ico: %r" % (icon[0][2],))
    ok((r"Software\Classes\.png\OpenWithProgIDs", "Lake View.Image")
       in [(w[0], w[1]) for w in writes],
       "C3 应写 .png 的 OpenWithProgIDs")
    ok(any(d[1] == "<dk>" for d in deletes), "C3 应删除 .png 的 UserChoice")
    eq(len(notify), 1, "C3 应刷新外壳 1 次")


def test_c4_no_icon_falls_back():
    """C4 缺专属 ico 时不再跳过：DefaultIcon 回退 exe 内嵌图标，升级照做。

    （2026-12 修订：放弃修复等于让用户继续看到错误的通用图标。）
    """
    repaired, writes, deletes, notify = _repair(
        {".png": "Applications\\view.exe"}, {".png": "Applications\\view.exe"},
        icon_available=False)
    eq(repaired, 1, "C4 缺 ico 时仍应升级 1 项")
    icon = [w for w in writes
            if w[0] == r"Software\Classes\Lake View.Image\DefaultIcon"]
    eq(len(icon), 1, "C4 仍应写 Lake View.Image 的 DefaultIcon")
    ok(icon[0][2].endswith('",0'), "C4 缺 ico 时应回退 \"<exe>\",0")
    ok(any(w[0] == r"Software\Classes\.png"
           and w[2] == "Lake View.Image" for w in writes),
       "C4 仍应写 .png 默认值 = Lake View.Image")
    ok(any(d[1] == "<dk>" for d in deletes), "C4 仍应删除 .png 的 UserChoice")
    eq(len(notify), 1, "C4 仍应刷新外壳 1 次")


def test_c5_backup_preserved_on_second_heal():
    state = {r"Software\Classes\.txt": "txtfilelegacy"}
    backups = []

    def fake_set(subkey, name, reg_type, data):
        if "AssocBackup" in subkey:
            backups.append((name, data))
            return
        if name == "":
            state[subkey] = data

    with Patched(
            fa,
            read_userchoice_progid=lambda ext: (
                "Applications\\view.exe" if ext == ".txt" else None),
            read_effective_progid=lambda ext: None,
            _read_value=lambda k, n: state.get(k) if n == "" else None,
            _set_value=fake_set,
            _delete_value=lambda k, n: None,
            _delete_userchoice_key=lambda k: None,
            _icon_path=lambda f, e=None: os.path.join(ROOT, f),
            notify_shell_assoc_changed=lambda: None):
        first = fa.repair_legacy_bindings(EXE)
        second = fa.repair_legacy_bindings(EXE)

    eq(first, 1, "C5 第一次自愈应成功")
    eq(second, 1, "C5 第二次自愈仍命中")
    eq(len(backups), 1,
       "C5 连续两次自愈不得覆盖已有备份（实际备份次数 %d）" % len(backups))
    eq(backups[0], (".txt", "txtfilelegacy"), "C5 备份内容应为原默认值")


# ══════════════════════ D. 设置页（offscreen）══════════════════════
class FakeConfig(object):
    def __init__(self, associations):
        self._assoc = dict(associations)
        self._values = {}

    def is_auto_fit_on_resize(self):
        return True

    # 1.6.0 新增的图形设置开关（设置页构造时会读，替身必须响应）
    def is_blur_transparent(self):
        return True

    def set_blur_transparent(self, value):
        self._values["blur_transparent"] = bool(value)

    def is_disable_blur_in_fullscreen(self):
        return True

    def is_slideshow_blur_transparent(self):
        return False

    def set_slideshow_blur_transparent(self, value):
        self._values["slideshow_blur_transparent"] = bool(value)

    def is_view_blur_transparent(self):
        return True

    def set_view_blur_transparent(self, value):
        self._values["view_blur_transparent"] = bool(value)

    def set_disable_blur_in_fullscreen(self, value):
        self._values["disable_blur_in_fullscreen"] = bool(value)

    def is_gpu_acceleration(self):
        return False

    def set_gpu_acceleration(self, value):
        self._values["gpu_acceleration"] = bool(value)

    def is_save_recent_files(self):
        return True

    def is_image_show_folder(self):
        return False

    def get_file_associations(self):
        return dict(self._assoc)

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set_auto_fit_on_resize(self, value):
        self._values["auto_fit"] = value

    def set_save_recent_files(self, value):
        self._values["save_recent"] = value

    def set_image_show_folder(self, value):
        self._values["image_folder"] = value

    def set_file_associations(self, associations):
        self._assoc = dict(associations)

    def set(self, key, value):
        self._values[key] = value

    # 任务 D 起设置页构造期就会读 GPU 开关（「图形」分组）
    def is_gpu_acceleration(self):
        return False

    def set_gpu_acceleration(self, value):
        self._values["gpu_acceleration"] = bool(value)


class FakeViewer(object):
    def __init__(self, config):
        self.config = config
        self.auto_fit_on_resize = True
        self.fit_to_window_auto_action = None
        self.status = []

    def _set_status(self, text):
        self.status.append(text)


def _dialog(associations, effective=None):
    from gui._qt_compat import QApplication
    from gui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    config = FakeConfig(associations)
    viewer = FakeViewer(config)
    eff = dict(effective) if effective is not None else {
        ext: False for ext in fa.all_extensions()}
    with Patched(fa, read_effective_associations=lambda: dict(eff)):
        dialog = SettingsDialog(viewer)
    return app, dialog, config, viewer


def test_d1_empty_config_defaults_pdf_md():
    _app, dialog, _cfg, _v = _dialog({})
    keys = set(dialog._assoc_checks)
    eq(keys, set(fa.ASSOCIATION_EXTENSIONS),
       "D1 勾选区应恰为 7 个非图片扩展名（实际 %r）" % (sorted(keys),))
    eq(keys & set(IMAGE_EXTS), set(), "D1 图片不得出现在勾选区")
    checked = {e for e, c in dialog._assoc_checks.items() if c.isChecked()}
    eq(checked, {".pdf", ".md"}, "D1 config 为空时应只勾选 PDF/MD")
    dialog.deleteLater()


def test_d2_group_titles_and_note():
    from gui._qt_compat import QGroupBox, QLabel

    _app, dialog, _cfg, _v = _dialog({})
    # 2026-12-12：分组框的灰色边框被去掉后，QGroupBox 已换成
    # 「标题 QLabel + 普通 QWidget 容器」（QGroupBox 一旦用 QSS 改 margin/padding，
    # 它的 sizeHint 会与子控件实际几何不一致 → 内容溢出、标题与内容压在一起）。
    # 因此分组标题现在是 QLabel，用 objectName == "sectionTitle" 标识。
    titles = []
    for lbl in dialog.findChildren(QLabel):
        try:
            if lbl.objectName() == "sectionTitle":
                titles.append(lbl.text())
        except Exception:
            pass
    # 2026-12：系统页新增「图形」分组（GPU 加速开关），排在关联分组之前
    # 「视觉效果」分组是 2026-12-12 新增的（全局 / 放映 / 查看视图 三处模糊透明）
    eq(titles, ["图形", "视觉效果", "便携文档", "Markdown", "网页"],
       "D2 分组标题应为图形 + 3 个关联分组（无空图片分组），实际 %r"
       % (titles,))
    all_text = []
    for lbl in dialog.findChildren(QLabel):
        try:
            all_text.append(lbl.text())
        except Exception:
            pass
    blob = "\n".join(all_text)
    ok("图片文件不注册为默认打开方式" in blob,
       "D2 应存在「图片文件不注册为默认打开方式」说明文案")
    dialog.deleteLater()


def test_d3_check_txt_then_apply():
    _app, dialog, _cfg, _v = _dialog({})
    dialog._assoc_checks[".txt"].setChecked(True)

    captured = {}
    notify = []
    real_plan = fa.build_association_plan

    def fake_plan(checked, executable=None, register_protocol=False,
                  userchoice=None, force_clear=()):
        captured["checked"] = dict(checked)
        captured["userchoice"] = dict(userchoice or {})
        captured["force_clear"] = set(force_clear)
        return real_plan(checked, executable=executable,
                         register_protocol=register_protocol,
                         userchoice=userchoice, force_clear=force_clear)

    def fake_apply(plan):
        captured["plan"] = list(plan)
        return (len(captured["plan"]), [])

    strict = {ext: False for ext in fa.all_extensions()}
    strict.update({".md": True})
    with Patched(fa,
                 read_own_associations=lambda: dict(strict),
                 read_protocol_registered=lambda: True,
                 read_userchoice_progid=lambda ext: None,
                 build_association_plan=fake_plan,
                 apply_association_plan=fake_apply,
                 notify_shell_assoc_changed=lambda: notify.append(1)):
        dialog._apply_association_settings()

    checked = captured.get("checked", {})
    ok(checked, "D3 应生成计划")
    eq(set(checked) - set(fa.ASSOCIATION_EXTENSIONS), set(),
       "D3 计划 checked 只能是 7 个非图片扩展名（实际 %r）" % (sorted(checked),))
    ok(".txt" in checked, "D3 勾选 TXT 后应进入计划")
    eq(checked.get(".txt"), True, "D3 .txt 期望值为 True")
    ok(".png" not in checked, "D3 图片不得进入计划")
    uc = captured.get("userchoice", {})
    for ext in fa.ASSOCIATION_EXTENSIONS:
        ok(ext in uc, "D3 userchoice 快照应含 %s" % ext)
    eq(len(notify), 1, "D3 无错误时应调用 notify 1 次")
    dialog.deleteLater()


def test_d4_images_never_checked_even_if_effective():
    eff = {ext: False for ext in fa.all_extensions()}
    eff.update({".png": True, ".jpg": True, ".md": True})
    _app, dialog, _cfg, _v = _dialog({".md": True}, eff)
    eq(set(dialog._assoc_checks) & set(IMAGE_EXTS), set(),
       "D4 图片即使生效也不得出现在勾选区")
    checked = {e for e, c in dialog._assoc_checks.items() if c.isChecked()}
    eq(checked, {".md"}, "D4 config 只有 .md 时仅 .md 勾选")
    dialog.deleteLater()


def main():
    print("=" * 72)
    print("QA 第二轮：4 组关联范围 / 图片不注册 / 自愈 / 设置页（A–D）")
    print("=" * 72)

    print("-- A 安装脚本文本级解析 --")
    run("A1.tasks_4_and_defaults", test_a1_tasks_exactly_four_and_flags)
    run("A2.curpagechanged_no_force", test_a2_curpagechanged_does_not_force_tasks)
    run("A3.ext_defaults_7", test_a3_ext_defaults_exactly_seven_and_mapping)
    run("A4.group_progid_icons", test_a4_group_progids_and_icons)
    run("A5.openwithprogids_7", test_a5_openwithprogids_exactly_seven)
    run("A6.no_image_rows", test_a6_no_image_rows_in_install_section)
    run("A7.supportedtypes_26", test_a7_supported_types_24_without_tasks)
    run("A8.commands_protocol", test_a8_commands_and_protocol)
    run("A9.apply_selected_scope", test_a9_apply_selected_associations_scope)
    run("A10.uninstall_scope", test_a10_uninstall_scope)
    run("A11.assoc_pdf_aligned", test_a11_assoc_pdf_aligned_with_others)
    run("A12.no_dead_code", test_a12_no_dead_code_after_return)

    print("-- B file_association 纯函数 --")
    run("B1.images_ignored", test_b1_images_fully_ignored)
    run("B2.seven_written", test_b2_all_seven_non_image_written)
    run("B3.constants", test_b3_constants)
    run("B4.normalize_key_same", test_b4_normalize_and_same_key_deleted)
    run("B5.userchoice_rules", test_b5_userchoice_rules_unchanged)

    print("-- C 自愈语义（mock）--")
    run("C1.effective_legacy_repaired", test_c1_effective_legacy_is_repaired)
    run("C2.foreign_untouched", test_c2_foreign_effective_untouched)
    run("C3.image_app_progid", test_c3_image_with_app_progid_upgraded)
    run("C4.no_icon", test_c4_no_icon_falls_back)
    run("C5.backup_preserved", test_c5_backup_preserved_on_second_heal)

    print("-- D 设置页（offscreen）--")
    run("D1.empty_config_defaults", test_d1_empty_config_defaults_pdf_md)
    run("D2.group_titles_note", test_d2_group_titles_and_note)
    run("D3.check_txt_apply", test_d3_check_txt_then_apply)
    run("D4.images_not_listed", test_d4_images_never_checked_even_if_effective)

    total = len(RESULTS)
    passed = sum(1 for _n, good, _d in RESULTS if good)
    print("=" * 72)
    print("结果: %d/%d PASS" % (passed, total))
    for name, good, detail in RESULTS:
        if not good:
            print("  - %s : %s" % (name, detail))
    print("=" * 72)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
