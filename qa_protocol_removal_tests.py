# -*- coding: utf-8 -*-
"""QA — 自定义 URL 协议（lakeview:）移除 & AUMID 保持不变。

D 任务断言脚本：
  P1  安装包 ``[Registry]`` 中 ``Software\\Classes\\lakeview`` 注册行数 = 0
  P2  卸载段仍保留 **1 条** ``RegDeleteKeyIncludingSubkeys(HKCU,
      'Software\\Classes\\lakeview')``（升级用户残留清理）
  P3  AUMID 相关注册行数不变（``AppUserModelId`` 6 条 + ``AppUserModelID`` 1 条），
      且 ``viewer.py`` 仍设置 ``lakeview.viewer.1``、
      ``gui/settings_dialog.py`` 仍保留 ``ms-settings:defaultapps?...AUMID`` 直达入口
  P4  应用代码（``viewer.py`` / ``gui/*.py`` / ``utils/*.py``）不再出现
      ``lakeview://`` 字面量
  P5  ``viewer`` 不再有协议解析入口（``_parse_lakeview_uri`` 已删除），
      并且 ``main()`` 里没有 URI 分支
  P6  设置页不再有协议勾选框 / 协议说明段落
  P7  ``build_association_plan(register_protocol=True)`` 不生成任何协议注册项；
      ``read_protocol_registered()`` 恒返回 False
  P8  ``utils/config.py`` 的 ``lakeview_protocol`` 默认值为 False

运行：
    C:/Users/OuyangQiuli/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        qa_protocol_removal_tests.py
"""

import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

_RESULTS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    _RESULTS.append((name, ok, detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + detail) if detail else ""))
    return ok


def _read(rel):
    """读取项目内文件（UTF-8）。"""
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


ISS = _read("LakeViewInstaller.iss")


# ══════════════════════ P1 / P2 安装包 ══════════════════════


def test_p1_no_protocol_registration():
    """``[Registry]`` 里不应再有 lakeview 协议注册行。"""
    reg_lines = [line for line in ISS.splitlines()
                 if line.strip().startswith("Root:")
                 and 'Software\\Classes\\lakeview"' in line]
    check("P1 lakeview 协议注册行数 = 0", len(reg_lines) == 0,
          "%r" % (reg_lines,))
    check("P1 不再有 URL Protocol 值写入",
          'ValueName: "URL Protocol"' not in ISS)


def test_p2_uninstall_keeps_single_delete():
    """卸载段必须仍有 1 条 lakeview 残留键删除（升级用户清理）。"""
    match = re.search(r"procedure InitializeUninstaller.*?\nend;", ISS, re.S)
    check("P2 存在 InitializeUninstaller", match is not None)
    body = match.group(0) if match else ""
    count = body.count("RegDeleteKeyIncludingSubkeys(HKCU, "
                       "'Software\\Classes\\lakeview');")
    check("P2 卸载段 lakeview 删除行数 = 1", count == 1, "实际 %d" % count)
    total = ISS.count("'Software\\Classes\\lakeview'")
    check("P2 全文件仅保留这一处 lakeview 引用", total == 1,
          "实际 %d 处" % total)


# ══════════════════════ P3 AUMID 不变 ══════════════════════


def test_p3_aumid_unchanged():
    """AUMID 注册与直达入口必须原样保留（这不是协议）。"""
    aumid = [line for line in ISS.splitlines() if line.strip().startswith("Root:")
             and "AppUserModelId" in line]
    check("P3 AppUserModelId 注册行 = 6 条", len(aumid) == 6,
          "实际 %d 条" % len(aumid))
    app_value = [line for line in ISS.splitlines()
                 if line.strip().startswith("Root:")
                 and "AppUserModelID" in line]
    check("P3 应用级 AppUserModelID 值行 = 1 条", len(app_value) == 1,
          "实际 %d 条" % len(app_value))
    check("P3 主程序 AUMID = lakeview.viewer.1",
          '"lakeview.viewer.1"' in ISS)
    check("P3 放映进程 AUMID = lakeview.viewer.slideshow.1",
          "lakeview.viewer.slideshow.1" in ISS)

    viewer_src = _read("viewer.py")
    check("P3 viewer.py 仍设置进程级 AUMID",
          "lakeview.viewer.1" in viewer_src)
    lake = _read("gui/lake_view.py")
    check("P3 lake_view.py 仍设置窗口级 AUMID",
          "lakeview.viewer.1" in lake)
    settings = _read("gui/settings_dialog.py")
    check("P3 设置页仍保留 ms-settings 直达入口",
          "ms-settings:defaultapps?registeredAppUserModelId=" in settings)


# ══════════════════════ P4 应用代码无字面量 ══════════════════════


def test_p4_no_literal_in_app_code():
    """``viewer.py`` / ``gui/*.py`` / ``utils/*.py`` 不得再有 ``lakeview://``。"""
    offenders = []
    # viewer.py
    if "lakeview://" in _read("viewer.py"):
        offenders.append("viewer.py")
    for folder in ("gui", "utils"):
        base = os.path.join(ROOT, folder)
        for name in sorted(os.listdir(base)):
            if not name.endswith(".py"):
                continue
            text = io.open(os.path.join(base, name), encoding="utf-8").read()
            if "lakeview://" in text:
                offenders.append("%s/%s" % (folder, name))
    check("P4 应用代码零 lakeview:// 字面量", not offenders, "%r" % (offenders,))


# ══════════════════════ P5 viewer 入口 ══════════════════════


def test_p5_viewer_entry_removed():
    """协议解析入口已删除；main() 不再有 URI 分支。"""
    src = _read("viewer.py")
    check("P5.a 不存在 _parse_lakeview_uri 定义",
          "def _parse_lakeview_uri" not in src)
    check("P5.b main() 不再调用 URI 解析", "uri = _parse_lakeview_uri()" not in src)
    check("P5.c 不再有 open_settings URI 分支",
          'open_settings=(action == "settings")' not in src)
    check("P5.d --relaunch-wait 剥离在 _parse_file_argument 之前",
          src.index("_strip_relaunch_wait()")
          < src.index("filepath = _parse_file_argument()"))


# ══════════════════════ P6 设置页 ══════════════════════


def test_p6_settings_dialog_clean():
    """设置页不再有协议勾选框与协议说明段落。"""
    src = _read("gui/settings_dialog.py")
    check("P6.a 无 protocol_check 控件",
          "self.protocol_check = QCheckBox(" not in src)
    check("P6.b 无「<p><b>lakeview:// 协议</b>」段落",
          "lakeview:// 协议</b>" not in src)
    check("P6.c 仍返回 (关联字典, 协议占位) 二元组",
          "return (associations, False)" in src)


# ══════════════════════ P7 计划与只读 API ══════════════════════


def test_p7_plan_and_api():
    """``register_protocol=True`` 不再生成协议注册项；只读探测恒 False。"""
    from utils import file_association as fa
    plan = fa.build_association_plan(
        {".pdf": True}, executable=r"C:\Program Files\Lake\Lake View\view.exe",
        register_protocol=True)
    proto_key = r"software\classes\lakeview"
    proto = []
    for op in plan:
        key = str(op.get("key", "")).lower().replace("/", "\\")
        # 精确匹配协议键本身或其子键（避免误伤 LakeView.Document 清理项）
        if key == proto_key or key.startswith(proto_key + "\\"):
            proto.append(op)
    check("P7.a register_protocol=True 也不生成协议注册项", not proto,
          "%r" % (proto,))
    check("P7.b 计划仍含 purge_legacy_progid 清理项",
          any(op.get("op") == "purge_legacy_progid" for op in plan))
    check("P7.c 计划不写 LakeView.Document 键（已废弃，只删不写）",
          not any(op.get("op") == "set"
                  and str(op.get("key", "")).lower()
                  == r"software\classes\lakeview.document" for op in plan))
    check("P7.d read_protocol_registered() 恒返回 False",
          fa.read_protocol_registered() is False)


# ══════════════════════ P8 配置默认值 ══════════════════════


def test_p8_config_default():
    """``lakeview_protocol`` 默认 False（历史键，不再注册任何协议）。"""
    src = _read("utils/config.py")
    check("P8 lakeview_protocol 默认 False",
          re.search(r'"lakeview_protocol":\s*False', src) is not None)


def main():
    """入口：依次运行 P1–P8。"""
    print("=" * 72)
    print("QA：自定义 URL 协议移除 & AUMID 保持不变")
    print("=" * 72)
    for name, func in (
            ("P1.no_protocol_registration", test_p1_no_protocol_registration),
            ("P2.uninstall_single_delete", test_p2_uninstall_keeps_single_delete),
            ("P3.aumid_unchanged", test_p3_aumid_unchanged),
            ("P4.no_literal_in_app_code", test_p4_no_literal_in_app_code),
            ("P5.viewer_entry_removed", test_p5_viewer_entry_removed),
            ("P6.settings_dialog_clean", test_p6_settings_dialog_clean),
            ("P7.plan_and_api", test_p7_plan_and_api),
            ("P8.config_default", test_p8_config_default)):
        try:
            func()
        except Exception:
            import traceback
            check(name, False, "异常:\n%s" % traceback.format_exc())
    total = len(_RESULTS)
    passed = sum(1 for _n, good, _d in _RESULTS if good)
    print("=" * 72)
    print("结果: %d/%d PASS" % (passed, total))
    for name, good, detail in _RESULTS:
        if not good:
            print("  - %s : %s" % (name, detail))
    print("=" * 72)
    print("说明：CHANGELOG.md 仍保留历史条目中的 lakeview:// 记载（变更历史，"
          "不改写过去）；应用代码与安装包已零引用。")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
