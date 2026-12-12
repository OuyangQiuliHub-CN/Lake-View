#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QA 隔离单测：build.clean_installer_outputs 的通道过滤清理逻辑。

背景（1.5.0 设计变更）：安装包不再区分 M/C 风味，只发布一个合并包。
清理逻辑据此从"按风味过滤"改为**按通道过滤**：

  R 通道（setup/release）-> 清理所有 ``Lake View_*.exe``，但排除 ``-Test.exe``；
  T 通道（setup/test）    -> 只清理 ``Lake View_*-Test.exe``。

本套件证明：
  ① R 通道清正式包（含历史 -M/-C 独立包命名）但**绝不**误删测试包；
  ② T 通道只清测试包，**绝不**误删正式包；
  ③ 大小写不敏感（lower() 归一）；
  ④ 非 .exe 文件与"Lake View"前缀之外的 exe 绝不触碰。

方法：以 importlib 加载 build.py（尾部 `if __name__=="__main__": main()` 有守卫，导入安全），
把模块 ROOT 指向 tempfile 临时目录，把模块 trash 换成"搬进临时回收子目录"，
从而绝不触碰真实 setup/release 与真实回收站。

用法：python qa_clean_filter_test.py    （退出码 0=全 PASS；非 0=有 FAIL）
"""
import os
import sys
import importlib.util
import tempfile
import shutil

BUILD_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build.py")

# ---- 夹具：覆盖新合并命名 + 历史风味命名 + 大小写变体 + 干扰项 ----
R_NEW = "Lake View_1.5.020260920.exe"          # 新合并正式包
R_OLD_M = "Lake View_1.4.020260920-M.exe"      # 历史 M 正式包
R_OLD_C = "Lake View_1.4.020260920-C.exe"      # 历史 C 正式包
T_NEW = "Lake View_1.5.020260920-Test.exe"     # 新合并测试包
T_OLD_M = "Lake View_1.4.020260920-M-Test.exe"  # 历史 M 测试包
R_CASE = "lake view_1.3.0.EXE"                 # 大小写变体（应视为正式包）
README = "readme.txt"                          # 非 exe
OTHER_EXE = "OtherApp_1.0.exe"                 # 前缀不符的 exe

ALL_FIXTURES = [R_NEW, R_OLD_M, R_OLD_C, T_NEW, T_OLD_M, R_CASE, README, OTHER_EXE]

ALL_RELEASE = [R_NEW, R_OLD_M, R_OLD_C, R_CASE]
ALL_TEST = [T_NEW, T_OLD_M]
NEVER_TOUCH = [README, OTHER_EXE]

_results = []


def load_build_module():
    spec = importlib.util.spec_from_file_location("build_mod_under_test", BUILD_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_recycler(tmp_root):
    """返回一个替换 trash：把文件/目录搬进 <tmp_root>/_recycle/（模拟沙箱安全清理）。"""
    recycle = os.path.join(tmp_root, "_recycle")
    os.makedirs(recycle, exist_ok=True)

    def _trash(path):
        name = os.path.basename(os.path.normpath(path))
        dest = os.path.join(recycle, name)
        i = 1
        while os.path.exists(dest):
            dest = os.path.join(recycle, f"{name}.{i}")
            i += 1
        shutil.move(path, dest)

    return _trash


def build_fixtures(tmp_root, channel_dir, fixtures=None):
    """在 <tmp_root>/setup/<channel_dir>/ 造夹具（每次重建，保证各用例相互独立）。"""
    out = os.path.join(tmp_root, "setup", channel_dir)
    if os.path.isdir(out):
        shutil.rmtree(out)  # 仅作用于临时目录内，非产品目录
    os.makedirs(out, exist_ok=True)
    for f in (ALL_FIXTURES if fixtures is None else fixtures):
        with open(os.path.join(out, f), "w", encoding="utf-8") as fh:
            fh.write("x")
    return out


def survivors(out_dir):
    return sorted(os.listdir(out_dir))


def check(group, expect_removed, expect_survive, actual_survivors):
    actual_survivors = sorted(actual_survivors)
    exp_surv = sorted(expect_survive)
    ok = actual_survivors == exp_surv
    tag = "PASS" if ok else "FAIL"
    _results.append((group, ok))
    print(f"[{tag}] {group}")
    print(f"        期望存活: {exp_surv}")
    print(f"        实际存活: {actual_survivors}")
    if not ok:
        print(f"        !! 期望被删(不应存活): {sorted(expect_removed)}")
    print()


def run_group(mod, tmp_root, label, channel_code, channel_dir,
              expect_removed, expect_survive, fixtures=None):
    out = build_fixtures(tmp_root, channel_dir, fixtures)
    mod.clean_installer_outputs(channel_code)
    check(label, expect_removed, expect_survive, survivors(out))


def main():
    tmp_root = tempfile.mkdtemp(prefix="qa_clean_filter_")
    print(f"临时根: {tmp_root}\n")
    try:
        mod = load_build_module()
        mod.ROOT = tmp_root                 # 重定向输出目录到临时根
        mod.trash = make_recycler(tmp_root)  # 清理改为搬入临时回收目录（不动真实回收站）

        # 组1：R 通道 —— 清全部正式包（含历史 -M/-C 与大小写变体），测试包不动
        run_group(mod, tmp_root, '组1  R 通道清正式包，保留测试包',
                  "R", "release",
                  expect_removed=ALL_RELEASE,
                  expect_survive=ALL_TEST + NEVER_TOUCH)

        # 组2：T 通道 —— 只清测试包，正式包不动
        run_group(mod, tmp_root, '组2  T 通道只清 -Test 包，正式包保留',
                  "T", "test",
                  expect_removed=ALL_TEST,
                  expect_survive=ALL_RELEASE + NEVER_TOUCH)

        # 组3（反例·核心防回归）：R 通道目录里只有测试包时，一个 exe 都不该删
        run_group(mod, tmp_root, '组3  反例：R 通道下仅存测试包 -> 零删除',
                  "R", "release",
                  expect_removed=[],
                  expect_survive=[T_NEW, T_OLD_M, README],
                  fixtures=[T_NEW, T_OLD_M, README])

        # 组4（反例）：T 通道不得误删正式包与干扰项
        run_group(mod, tmp_root, '组4  反例：T 通道不误删正式包 / readme / 他方 exe',
                  "T", "test",
                  expect_removed=ALL_TEST,
                  expect_survive=ALL_RELEASE + NEVER_TOUCH)

        # 组5：目录不存在时静默返回（不得抛异常）
        empty_ch = "release"
        gone = os.path.join(tmp_root, "setup", empty_ch)
        if os.path.isdir(gone):
            shutil.rmtree(gone)
        try:
            mod.clean_installer_outputs("R")
            ok = True
            detail = "无异常"
        except Exception as e:  # noqa: BLE001
            ok = False
            detail = f"抛出 {type(e).__name__}: {e}"
        _results.append(("组5 输出目录缺失时静默返回", ok))
        print(f"[{'PASS' if ok else 'FAIL'}] 组5 输出目录缺失时静默返回 -> {detail}\n")

    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)  # 清理我们自己的临时目录

    total = len(_results)
    passed = sum(1 for _, ok in _results if ok)
    print("=" * 56)
    print(f"结果: {passed}/{total} PASS")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
