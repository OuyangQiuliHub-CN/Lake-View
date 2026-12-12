# -*- coding: utf-8 -*-
"""QA (Edward) — 安装脚本硬闸门逻辑模型 + 14 行用例矩阵。

说明：本脚本是对 LakeViewInstaller.iss 中
  - NormalizeAppDir / RemoveBackslash / ExtractFileName / IsAbsolutePath
  - PrepareToInstall 中的三段硬闸门（①绝对路径 ②末段=Lake View ③长度>3）
  的**忠实逻辑移植**（Inno Pascal 语义），用于交叉验证人工推演的 14 行矩阵，
  并非执行真实安装程序。真实闸门的语法正确性另由 ISCC 四配置编译证明。

Inno Pascal 语义要点：
  - RemoveBackslash(S): 去掉全部尾部反斜杠
  - ExtractFileName(S): 取最后一个 '\\' 或 '/' 之后的部分；无分隔符则返回整串
  - 闸门执行顺序：① not IsAbsolutePath -> abort；② Uppercase(Leaf)<>'LAKE VIEW' -> abort；
    ③ Length(Norm)<=3 -> abort；三条全过才 ALLOW（清空 <AppDir> 内部）
  - {commonpf} 本机 = C:\\Program Files
"""

COMMONPF = r"C:\Program Files"
DEFAULT_DIR = COMMONPF + r"\Lake\Lake View"


def remove_backslash(s):
    """Inno: 去掉尾部反斜杠。"""
    out = s
    while out.endswith("\\"):
        out = out[:-1]
    return out


def extract_filename(s):
    """Inno: 最后一个 '\\' 或 '/' 之后的部分；无分隔符返回整串。"""
    i = max(s.rfind("\\"), s.rfind("/"))
    return s[i + 1:] if i >= 0 else s


def normalize_app_dir(chosen):
    """Inno NormalizeAppDir：去掉尾反斜杠，末段非 'Lake View' 则追加 '\\Lake View'。"""
    s = remove_backslash(chosen)
    leaf = extract_filename(s)
    if leaf.upper() == "LAKE VIEW":
        return s
    return s + "\\Lake View"


def is_absolute_path(s):
    """Inno IsAbsolutePath（本轮修正后）：'\\\\'开头 或 盘符后紧跟反斜杠（Copy(S,2,2)=':\\'）。

    修正点：旧版仅判 S[2]=':'，会把盘符相对路径 X:foo 误判为绝对；
    现要求位置 2-3 恰为 ':\\'（即 s[1]==':' 且 s[2]=='\\'），排除 X:foo。
    注意 Inno Copy(S,2,2) 在长度不足时返回可用部分（长度 2 时返回 ':'),
    故此处用 s[1:3] 精确等价。"""
    if len(s) >= 2:
        if s[0:2] == "\\\\":
            return True
        if s[1:3] == ":\\":
            return True
    return False


def gate(app_dir):
    """返回 (是否放行, 触发点, 规范化路径)。"""
    norm = remove_backslash(app_dir)
    leaf = extract_filename(norm)
    # ① 绝对路径
    if not is_absolute_path(norm):
        return (False, "① 非绝对路径", norm)
    # ② 末段必须是 Lake View
    if leaf.upper() != "LAKE VIEW":
        return (False, "② 末段非 Lake View", norm)
    # ③ 长度 > 3
    if len(norm) <= 3:
        return (False, "③ 长度<=3", norm)
    return (True, "放行", norm)


# 14 行用例矩阵：chosen = 用户在目录页输入/选择的位置
CASES = [
    # (编号, 用户选择, 备注)
    (1,  DEFAULT_DIR,                     "默认安装位置"),
    (2,  r"C:\Apps\Lake View",            "常规自定义(已带尾段)"),
    (3,  r"C:\Apps",                      "常规自定义(自动补尾段)"),
    (4,  r"D:\Tools\Lake View",           "其它盘(已带尾段)"),
    (5,  r"D:\Tools",                     "其它盘(自动补尾段)"),
    (6,  r"\\server\share\Lake View",     "UNC 网络路径"),
    (7,  r"\\server\share",               "UNC 网络路径(补尾段)"),
    (8,  r"Lake View",                    "纯相对名(危险)"),
    (9,  r"..\..\Windows",                "相对+上跳(危险)"),
    (10, r".\Lake View",                  "当前目录相对(危险)"),
    (11, "C:\\",                          "盘符根(危险)"),
    (12, r"C:\Windows\System32",          "系统目录(危险)"),
    (13, r"\\?\C:\Apps\Lake View",        "扩展长度前缀 \\\\?\\"),
    (14, r"C:Lake View",                  "盘符相对 drive-relative"),
]


def main():
    print("=" * 96)
    print("硬闸门逻辑模型 — 14 行用例矩阵  (default={})".format(DEFAULT_DIR))
    print("=" * 96)
    print("{:<3} {:<28} {:<10} {:<20} {:<12} {}".format(
        "#", "用户选择", "是否自定义", "规范化后 AppDir", "闸门结果", "备注"))
    print("-" * 96)
    for idx, chosen, note in CASES:
        app_dir = normalize_app_dir(chosen)
        custom = app_dir.upper() != DEFAULT_DIR.upper()
        if not custom:
            outcome = "SKIP(默认)"
            norm = app_dir
        else:
            allowed, where, norm = gate(app_dir)
            outcome = "放行" if allowed else "中止@" + where
        print("{:<3} {:<28} {:<10} {:<20} {:<12} {}".format(
            idx, chosen, "是" if custom else "否", norm, outcome, note))
    print("=" * 96)
    # 边界断言
    allowed13, _, _ = gate(normalize_app_dir(r"\\?\C:\Apps\Lake View"))
    allowed14, where14, norm14 = gate(normalize_app_dir(r"C:Lake View"))
    allowedCfoo, whereCfoo, _ = gate(normalize_app_dir(r"C:foo"))
    print("[断言] #13 扩展长度前缀 \\\\?\\  -> 放行? {}  (预期 True，范围有界)".format(allowed13))
    print("[断言] #14 盘符相对 C:Lake View -> 放行? {}  (预期 False，被闸门①拦截)".format(allowed14))
    print("        #14 触发点: {} / 规范化: {}".format(where14, norm14))
    print("[断言] 盘符相对 C:foo          -> 放行? {}  (预期 False，被闸门①拦截)".format(allowedCfoo))
    print("[断言] 盘符根 C:\\             -> 放行? {}  (预期 True，规范化 C:\\Lake View)".format(
        gate(normalize_app_dir("C:\\"))[0]))


if __name__ == "__main__":
    main()
