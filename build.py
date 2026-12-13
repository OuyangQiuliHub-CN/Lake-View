#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lake View 一键构建脚本
===================================

默认（不带 --tag）仅构建 **M(PyQt6/Win11 25H2+) 单一风味**，产出到 dist/view-M，
并编译出 **一个安装包**（仅装 M 版）。C 版（PyQt5/Win7-8.1）已于 2026-10-31 停止支持与更新，
不再默认构建、不再随安装包分发（遗留 ``--tag C`` 仍可单独产 dist/view-C，但不生成安装包）。

清理策略（兼容本沙箱"禁止删除"的限制）：
  - 优先用 send2trash 把旧产物送进系统回收站（真实 Windows 机器上即"真正清理"，且可恢复）；
  - 若 send2trash 不可用（如本沙箱回收站不可用），则把旧产物改名搬进项目内的
    `build_trash/` 目录，从而保证 dist/ 与 build/ 始终只含当次构建产物、不会残留
    陈旧的 `_bak_*` 目录或上一次的输出。

注意：本脚本 **不使用** `PyInstaller --clean` —— 沙箱会拦截删除操作导致打包失败，
改为"先把旧 dist/view、build/lake_view 搬走，再让 PyInstaller 全量重建"，等价效果。

用法：
    python build.py                # 清理 + 打包 M 单一风味 + 编译一个安装包（仅 M）
    python build.py --tag M        # 只构建 M 风味的 dist/view-M（不生成安装包）
    python build.py --tag C        # 只构建 C 风味的 dist/view-C（遗留；不生成安装包，C 已停止支持）
    python build.py --no-installer # 清理 + 打包 M 单一 exe，跳过 Inno Setup
    python build.py --installer-only # 跳过清理与打包，复用现有 dist/view-M 编译一个安装包
    python build.py --clean-only   # 仅清理旧产物（dist/build/安装包）后退出，不构建
    build.bat                      # 同上，由 build.bat 选择 M 解释器
"""

import io
import os
import re
import sys
import shutil
import subprocess
import datetime
import argparse

ROOT = os.path.dirname(os.path.abspath(__file__))

# 以下两个名字来自 lake_view.spec：
APP_NAME = "view"            # COLLECT name / onedir 产物目录 -> dist/view
BUILD_DIR_NAME = "lake_view"  # PyInstaller 工作目录（取 spec 文件名）-> build/lake_view

SPEC = os.path.join(ROOT, "lake_view.spec")
ISS = os.path.join(ROOT, "LakeViewInstaller.iss")
TRASH_ROOT = os.path.join(ROOT, "build_trash")
ASSETS_DIR = os.path.join(ROOT, "setup", "_assets")
WIZARD_PNG = os.path.join(ASSETS_DIR, "wizard.png")
WIZARD_SMALL_PNG = os.path.join(ASSETS_DIR, "wizard_small.png")
WIZARD_ICON_PNG = os.path.join(ASSETS_DIR, "wizard_icon.png")

# C 风味（Win7 兼容版）使用的独立 Py3.8/PyQt5 解释器。
# 真实机器上通常为 D:\Python38\python.exe；可用环境变量 LAKEVIEW_C_PYTHON 覆盖。
# 本机若缺失 C 解释器，双版本构建会自动跳过 C、仅出 M（不报错中止）。
C_PYTHON = os.environ.get("LAKEVIEW_C_PYTHON", r"D:\Python38\python.exe")

# M 风味（正式版/Win10+）使用的独立 Py3.14/PyQt6 解释器。
# 默认 D:\App\Python\3.14.7\python.exe（用户机器上已装 PyQt6 6.11.0 / PyMuPDF 1.28.2 / PyInstaller 6.22.3）；
# 可用环境变量 LAKEVIEW_M_PYTHON 覆盖。本机若缺失 M 解释器，双版本构建会自动跳过 M、仅出 C。
M_PYTHON = os.environ.get("LAKEVIEW_M_PYTHON", r"D:\App\Python\3.14.7\python.exe")


STAMP_PATH = os.path.join(ROOT, "utils", "_build_stamp.py")


def write_build_stamp():
    """把本次构建的时间戳冻结进 utils/_build_stamp.py（关于页 build 号的来源）。

    只在**最外层**构建入口调用一次：同一次构建内（默认 M，或手动 `--tag C`）
    共用同一个 build 号，打包后的程序不再用 datetime.now()，关于页时间随之固定为打包时刻。
    """
    stamp = "build" + datetime.datetime.now().strftime("%Y%m%d%H%M%S")
    with open(STAMP_PATH, "w", encoding="utf-8") as f:
        f.write("#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n")
        f.write("# 由 build.py 自动生成：本次打包时刻的冻结 build 号（请勿手改）。\n")
        f.write(f'BUILD = "{stamp}"\n')
    log(f"已冻结 build 号: {stamp} -> {os.path.relpath(STAMP_PATH, ROOT)}")
    return stamp


def log(msg):
    print(f"[build] {msg}")


def _stamp():
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def trash(path):
  """
  移除一个旧产物：改名搬进 build_trash/。

  ⚠️ **不要用 send2trash / 任何删除调用**：送回收站在本机沙箱下会触发
  「批量删除需确认」拦截（一次清理 1500+ 个文件直接 BUILD_RC=1），
  而项目约定是**只 mv 进 build_trash/**（同文件系统 rename，沙箱允许，
  且用户仍可随时取回）。
  """
  name = os.path.basename(os.path.normpath(path))
  ts = _stamp()
  os.makedirs(TRASH_ROOT, exist_ok=True)
  dest = os.path.join(TRASH_ROOT, f"{name}_{ts}")
  i = 1
  while os.path.exists(dest):
        dest = os.path.join(TRASH_ROOT, f"{name}_{ts}_{i}")
        i += 1
  # ⚠️ 用 os.rename 而不是 shutil.move：shutil.move 在 os.rename 失败时
  #    （典型原因：目标目录里的文件被占用，例如 view.exe 还在运行）会
  #    **fallback 到「复制 + shutil.rmtree」** —— rmtree 属于批量删除，
  #    在本机沙箱下直接触发「批量删除需确认」拦截（一次 1589 个文件，
  #    BUILD_RC=1）。os.rename 是纯改名，失败就抛异常由调用方跳过。
  #    项目内所有产物都在同一卷，改名永远可用。
  os.rename(path, dest)
  log(f"已移到 build_trash/: {name}")


def clean_old_artifacts():
    """清理 dist/ 与 build/ 下的上一次产物及历史 _bak_* 残留。

    dist/ 下需清掉当次三个可能产物目录：dist/view（PyInstaller 临时输出）、
    dist/view-M、dist/view-C（分风味最终产物）；build/ 下清 PyInstaller 工作目录。
    """
    log("清理旧产物 (dist/ build/) ...")
    rules = [
        (os.path.join(ROOT, "dist"), [APP_NAME, APP_NAME + "-M", APP_NAME + "-C"]),
        (os.path.join(ROOT, "build"), [BUILD_DIR_NAME]),
    ]
    cleaned = 0
    for base, keepers in rules:
        if not os.path.isdir(base):
            continue
        for entry in sorted(os.listdir(base)):
            full = os.path.join(base, entry)
            if entry in keepers or entry.startswith("_bak"):
                try:
                    trash(full)
                    cleaned += 1
                except Exception as e:
                    log(f"  跳过清理 {entry}: {e}")
    if cleaned:
        log(f"已清理 {cleaned} 项旧产物")
    else:
        log("无旧产物需清理")


def clean_flavor_outputs():
    """沙箱下 PyInstaller 无法删除已存在的 dist/view（safe-delete 拦截），
    故在打包每个风味前，先把上一次风味留下的 dist/view 与 build/lake_view 移走，
    让 PyInstaller 在干净目录上工作（等价于 --clean，但不触发沙箱删除拦截）。
    真实机器上此步同样安全，且符合"先清理旧产物再编译"的项目约定。"""
    for p in (os.path.join(ROOT, "dist", APP_NAME),
              os.path.join(ROOT, "build", BUILD_DIR_NAME)):
        if os.path.exists(p):
            try:
                trash(p)
            except Exception as e:
                log(f"  跳过清理 {os.path.basename(p)}: {e}")


def flavor_dist_dir(tag):
    """某风味的最终 dist 目录：dist/view-M 或 dist/view-C。"""
    return os.path.join(ROOT, "dist", APP_NAME + "-" + tag)


def rename_flavor_dist(tag):
    """把 PyInstaller 刚产出的 dist/view 重命名为 dist/view-{tag}（分风味最终目录）。

    若目标目录已存在（上一次构建残留）先 trash 掉；dist/view 不存在则跳过
    （可能已由子进程完成重命名）。仅用 os.rename/shutil.move，绝不 rm/--clean。
    """
    src = os.path.join(ROOT, "dist", APP_NAME)
    dst = flavor_dist_dir(tag)
    if not os.path.isdir(src):
        log(f"dist/{APP_NAME} 不存在（{tag} 可能已由子进程重命名），跳过重命名")
        return
    if os.path.exists(dst):
        try:
            trash(dst)
        except Exception as e:
            log(f"  跳过清理 {os.path.basename(dst)}: {e}")
    shutil.move(src, dst)
    log(f"已重命名: dist/{APP_NAME} -> dist/{APP_NAME}-{tag}")


def trim_non_chinese_language_resources(tag):
    """仅保留简体/繁体中文语言资源，剔除其它语言的 Qt / WebEngine 翻译与区域包。

    本程序仅面向简体中文、繁体中文用户：删除 translations 目录下非 zh 的 .qm，
    以及 qtwebengine_locales 下非 zh-CN/zh-TW 的 .pak，使冻结包“仅支持这两种语言”。
    注意：qtwebengine_resources*.pak / icudtl.dat 等非语言资源不受影响。
    """
    dist = flavor_dist_dir(tag)
    # ⚠️ 绑定目录层级不同：PyQt6 是 PyQt6/Qt6/translations，
    #    PySide6 是 **PySide6/translations**（没有中间的 Qt6 一层）。
    trans_dir = None
    for _cand in (os.path.join(dist, "_internal", "PySide6", "translations"),
                  os.path.join(dist, "_internal", "PyQt6", "Qt6", "translations")):
        if os.path.isdir(_cand):
            trans_dir = _cand
            break
    if trans_dir is None:
        trans_dir = os.path.join(dist, "_internal", "PySide6", "translations")
    if not os.path.isdir(trans_dir):
        return
    removed = 0
    for root, _dirs, files in os.walk(trans_dir):
        root_lower = root.lower()
        for fn in files:
            lower = fn.lower()
            if lower.endswith(".qm"):
                # 文件名形如 qt_zh_CN.qm / qt_de.qm / qtbase_zh_TW.qm
                if "zh_cn" in lower or "zh_tw" in lower:
                    continue
                try:
                    os.remove(os.path.join(root, fn))
                    removed += 1
                except OSError:
                    pass
            elif lower.endswith(".pak") and "locales" in root_lower:
                # qtwebengine_locales 区域包：保留 zh-CN / zh-TW
                if "zh-cn" in lower or "zh-tw" in lower:
                    continue
                try:
                    os.remove(os.path.join(root, fn))
                    removed += 1
                except OSError:
                    pass
    if removed:
        log(f"已剔除 {removed} 个非中文语言资源（仅保留简/繁中文）")


def clean_installer_outputs(channel_code):
    """生成安装包前，清理目标通道输出目录里的旧安装包。

    合并包命名不再带 -M/-C 风味后缀（用户已决定只发布一个合并包，替换原 M/C 独立包）。
    本函数据此清理：
      R 通道（setup/release）-> 清理所有 ``Lake View_*.exe``，但排除 ``-Test.exe``；
      T 通道（setup/test）    -> 只清理 ``Lake View_*-Test.exe``。
    这样旧版 ``-M``/``-C``（含 ``-M-Test``/``-C-Test``）独立包与新版合并包都会被正确清掉，
    全部移入 build_trash/（与 dist/build 同一套沙箱安全清理策略，绝不 rm）。

    channel_code: "R"=正式包(setup/release) / "T"=测试包(setup/test)
    """
    sub = "test" if channel_code == "T" else "release"
    out_dir = os.path.join(ROOT, "setup", sub)
    if not os.path.isdir(out_dir):
        return
    cleaned = 0
    for entry in sorted(os.listdir(out_dir)):
        low = entry.lower()
        if not (low.startswith("lake view_") and low.endswith(".exe")):
            continue
        is_test = low.endswith("-test.exe")
        if channel_code == "T":
            if not is_test:      # T 通道只清测试包
                continue
        else:                    # R 通道排除测试包（测试包不应在 release，双保险）
            if is_test:
                continue
        try:
            trash(os.path.join(out_dir, entry))
            cleaned += 1
        except Exception as e:
            log(f"  跳过清理安装包 {entry}: {e}")
    if cleaned:
        log(f"已清理 {cleaned} 个旧安装包 (setup/{sub}/)")


def run_pyinstaller(exe_python):
    """用指定解释器执行 PyInstaller 打包（M/C 风味共用的核心步骤）。"""
    cmd = [exe_python, "-m", "PyInstaller", "-y", SPEC]
    log("构建 exe: " + " ".join(cmd))
    return subprocess.run(cmd, cwd=ROOT).returncode


def build_exe():
    """用独立的 Py3.14/PyQt6 解释器（M_PYTHON）把 M 版 exe 打包进 dist/view。

    双版本构建时由外层入口调用；若当前进程本身就是在 M_PYTHON 下运行
    （即用户手动 ``D:\\App\\Python\\3.14.7\\python.exe build.py``），则直接本地打包，
    不再嵌套子进程。M 解释器缺失时返回 2（哨兵：跳过），不中止整体构建。
    """
    if os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(os.path.abspath(M_PYTHON)):
        return run_pyinstaller(sys.executable)
    if not os.path.exists(M_PYTHON):
        log(f"未找到 M 版本解释器: {M_PYTHON}（可用环境变量 LAKEVIEW_M_PYTHON 指定）。"
            f"跳过 M 版本，仅出 C 版本。")
        return 2
    cmd = [M_PYTHON, os.path.abspath(__file__), "--tag", "M", "--no-clean", "--no-installer", "--no-stamp"]
    log("构建 M exe: " + " ".join(cmd))
    return subprocess.run(cmd, cwd=ROOT).returncode


def build_c_exe():
    """用独立的 Py3.8/PyQt5 解释器（C_PYTHON）把 C 版 exe 打包进 dist/view。

    双版本构建时由外层 M 解释器调用；若当前进程本身就是在 C_PYTHON 下运行
    （即用户手动 ``D:\\Python38\\python.exe build.py --tag C``），则直接本地打包，
    不再嵌套子进程。C 解释器缺失时返回 2（哨兵：跳过），不中止整体构建。
    """
    if os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(os.path.abspath(C_PYTHON)):
        return run_pyinstaller(sys.executable)
    if not os.path.exists(C_PYTHON):
        log(f"未找到 C 版本解释器: {C_PYTHON}（可用环境变量 LAKEVIEW_C_PYTHON 指定）。"
            f"跳过 C 版本，仅出 M 版本。")
        return 2
    cmd = [C_PYTHON, os.path.abspath(__file__), "--tag", "C", "--no-clean", "--no-installer", "--no-stamp"]
    log("构建 C exe: " + " ".join(cmd))
    return subprocess.run(cmd, cwd=ROOT).returncode


def _make_wizard_images():
    """用 PIL 生成扁平 2D 品牌向导图（无阴影/无渐变/透明背景）。

    设计语言与产品一致：纯平面、无特效。深青蓝底 + 青色应用图标 + 白色
    "Lake View" 字标 + 浅青副标题。文字用系统微软雅黑（Chinese-capable），
    不再用 Pillow 的像素默认字体（那是之前发虚/丑的根源）。
    按 2x 像素生成（328x628 / 110x116），由 Inno Setup 缩放到面板，
    在 150%/200% 高 DPI 下依然清晰。
    """
    from PIL import Image, ImageDraw, ImageFont

    BG = (18, 52, 72)        # 深青蓝底
    CARD = (28, 70, 94)      # 图标底板（略浅的纯色平面，无渐变）
    TITLE = (255, 255, 255)  # 标题白
    SUB = (150, 200, 220)    # 副标题浅青
    DIV = (86, 134, 160)     # 分隔线/小标
    ACCENT = (32, 160, 224)  # 图标青色（兜底绘制用）

    def load_font(size):
        for path, idx in (("C:/Windows/Fonts/msyh.ttc", 0),
                          ("C:/Windows/Fonts/arial.ttf", 0),
                          ("C:/Windows/Fonts/segoeui.ttf", 0)):
            if os.path.exists(path):
                try:
                    return ImageFont.truetype(path, size, index=idx)
                except Exception:
                    continue
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()

    def load_icon(size):
        """返回缩放好的应用图标 RGBA（取最大帧），失败返回 None"""
        icon_path = os.path.join(ROOT, "view_icon.ico")
        if not os.path.exists(icon_path):
            return None
        try:
            im = Image.open(icon_path)
            if getattr(im, "n_frames", 1) > 1:
                best, bs = None, 0
                for i in range(im.n_frames):
                    im.seek(i)
                    if im.size[0] * im.size[1] > bs:
                        bs = im.size[0] * im.size[1]
                        best = im.convert("RGBA").copy()
                im = best
            else:
                im = im.convert("RGBA")
            return im.resize((size, size), Image.LANCZOS)
        except Exception:
            return None

    # ---- 大图 328x628（2x of 164x314）----
    W, H = 328, 628
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    # 图标底板（纯色平面圆角卡片，无渐变/无阴影）
    card = [50, 64, 278, 320]
    d.rounded_rectangle(card, radius=28, fill=CARD)
    # 应用图标（青色，带透明，合成到底板）
    icon = load_icon(176)
    if icon is not None:
        box = (164 - 88, 192 - 88)
        img.paste(icon, box, icon)
    else:
        d.ellipse([134, 104, 194, 164], fill=ACCENT)
        d.ellipse([150, 120, 178, 148], fill=CARD)
    # 标题
    ft = load_font(44)
    t = "Lake View"
    tb = d.textbbox((0, 0), t, font=ft)
    d.text(((W - (tb[2] - tb[0])) / 2, 400), t, fill=TITLE, font=ft)
    # 副标题（中文）
    fs = load_font(26)
    s = "PDF 查看器"
    sb = d.textbbox((0, 0), s, font=fs)
    d.text(((W - (sb[2] - sb[0])) / 2, 452), s, fill=SUB, font=fs)
    # 分隔线 + 拉丁小标
    d.line([(104, 506), (224, 506)], fill=DIV, width=2)
    fl = load_font(18)
    ll = "PDF VIEWER"
    lb = d.textbbox((0, 0), ll, font=fl)
    d.text(((W - (lb[2] - lb[0])) / 2, 524), ll, fill=DIV, font=fl)
    img.save(WIZARD_PNG)

    # ---- 小图 110x116（2x of 55x58）----
    sw, sh = 110, 116
    simg = Image.new("RGB", (sw, sh), BG)
    sd = ImageDraw.Draw(simg)
    sd.rounded_rectangle([6, 6, sw - 6, sh - 6], radius=18, fill=CARD)
    sicon = load_icon(70)
    if sicon is not None:
        sbox = ((sw - 70) // 2, (sh - 70) // 2)
        simg.paste(sicon, sbox, sicon)
    else:
        sd.ellipse([28, 28, 82, 82], fill=ACCENT)
    simg.save(WIZARD_SMALL_PNG)


def ensure_wizard_assets():
    if os.path.exists(WIZARD_PNG) and os.path.exists(WIZARD_SMALL_PNG):
        return
    log("向导品牌图缺失，用 PIL 生成 setup/_assets/wizard*.png ...")
    os.makedirs(ASSETS_DIR, exist_ok=True)
    try:
        _make_wizard_images()
        log("向导品牌图已生成")
    except Exception as e:
        log(f"生成向导图失败（安装包将缺图）: {e}")


def ensure_doc_assets():
    """文本资源（使用条款 / 自述文件）可能被外部清理软件误删，缺失时调用 _gen_assets.py 重新生成。

    build.py 仅自动再生向导图；使用条款等纯文本不在版本管理内，一旦缺失 ISCC 会因
    LicenseFile / InfoBeforeFile 找不到而中止。故在打安装包前自愈，避免反复构建失败。
    """
    license_file = os.path.join(ASSETS_DIR, "使用条款.txt")
    if os.path.exists(license_file):
        # 条款里的版本号**必须每次跟随构建**：此前是静态文本，截图里 1.8.1 的
        # 安装器仍写着「版本 1.7.0（首个正式发布版）」（2026-12-13 用户发现）。
        # iss 的 LicenseFile 不支持 {#变量}，只能构建时把占位符渲染成实际值。
        try:
            from utils.version import MAJOR_VERSION, VERSION
            text = io.open(license_file, encoding="utf-8-sig").read()
            rendered = (text.replace("{{VERSION}}", VERSION)
                            .replace("{{BUILD_CODE}}", MAJOR_VERSION))
            # 兼容历史硬编码（旧版无占位符时也纠正过来）
            rendered = re.sub(r"版本 \d+\.\d+\.\d+（[^）]*）",
                              "版本 %s（%s）" % (VERSION, MAJOR_VERSION),
                              rendered, count=1)
            if rendered != text:
                io.open(license_file, "w", encoding="utf-8-sig").write(rendered)
                log("使用条款.txt 版本号已渲染为 %s（%s）" % (VERSION, MAJOR_VERSION))
        except Exception as exc:  # noqa: BLE001 - 渲染失败用原文，不阻断构建
            log("警告：使用条款版本渲染失败 %r" % (exc,))
        # 自述文件同理：iss 已不展示，但 preflight 会核对它们的版本行，
        # 每次构建一起渲染，避免"自述停在 1.2.0"这类低级错误再次出现。
        try:
            import glob as _glob
            from utils.version import MAJOR_VERSION as _MC, VERSION as _V
            for path in sorted(_glob.glob(os.path.join(ASSETS_DIR, "自述文件*.txt"))):
                text = io.open(path, encoding="utf-8-sig").read()
                rendered = re.sub(
                    r"版本：[\d.]+（构建代号 [0-9A-Za-z]+，构建号 \d+）",
                    "版本：%s（构建代号 %s，构建号 %s）"
                    % (_V, _MC, datetime.datetime.now().strftime("%Y%m%d")),
                    text)
                if rendered != text:
                    io.open(path, "w", encoding="utf-8-sig").write(rendered)
            log("自述文件版本号已渲染为 %s（%s）" % (_V, _MC))
        except Exception as exc:  # noqa: BLE001
            log("警告：自述文件版本渲染失败 %r" % (exc,))
        return
    gen = os.path.join(ROOT, "_gen_assets.py")
    if not os.path.exists(gen):
        log("警告：使用条款.txt 缺失且找不到 _gen_assets.py，安装包可能因缺 LicenseFile 失败")
        return
    log("文本资源缺失，重新生成 setup/_assets（使用条款 / 自述文件）...")
    try:
        subprocess.run([sys.executable, gen], check=True, capture_output=True, text=True)
        log("文本资源已重新生成")
    except Exception as e:
        log(f"重新生成文本资源失败（安装包将缺使用条款）: {e}")


def ensure_wizard_icon():
    """导出原透明程序图标为带 alpha 的 PNG，供安装向导右上角小图使用。

    view_icon.ico 本身即透明背景（设计规范要求），保留真实透明。
    为让安装向导右上角的图标不被“贴边”，导出时在四周预留透明留白
    （PAD_RATIO 控制单边留白占总边长的比例），图标居中、不直接触边。
    M 构建（含 Pillow）负责生成；C 构建无 Pillow，复用 M 已生成的文件
    即可（文件已存在则跳过）。
    """
    if os.path.exists(WIZARD_ICON_PNG):
        return
    try:
        from PIL import Image
        PAD_RATIO = 0.18          # 单边透明留白比例（0.18 = 四周各留 18%）
        icon_path = os.path.join(ROOT, "view_icon.ico")
        im = Image.open(icon_path)
        frames = []
        i = 0
        while True:
            try:
                im.seek(i)
            except EOFError:
                break
            frames.append(im.convert("RGBA").copy())
            i += 1
        if not frames:
            return
        frames.sort(key=lambda f: f.size[0] * f.size[1], reverse=True)
        icon = frames[0]
        w, h = icon.size
        new_size = int(max(w, h) / (1 - 2 * PAD_RATIO))
        canvas = Image.new("RGBA", (new_size, new_size), (0, 0, 0, 0))
        offset = (new_size - w) // 2, (new_size - h) // 2
        canvas.paste(icon, offset, icon)
        os.makedirs(ASSETS_DIR, exist_ok=True)
        canvas.save(WIZARD_ICON_PNG)
        log("向导透明图标 PNG 已生成（含四周留白）")
    except Exception as e:
        log(f"生成向导透明图标失败（右上角将缺图）: {e}")


def find_iscc():
    candidates = [
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return shutil.which("ISCC") or shutil.which("iscc")


def verify_exe_flavor(tag, dist_dir):
    """生成安装包前校验指定 dist 目录内打包的 Qt 与目标风味一致。

    背景：曾发生过"只重编译 ISCC、没重打 exe"，而 dist/ 里残留的是上一次
    另一风味的 exe，导致安装包装进去的是错误版本的程序。

    期望的绑定（2026-12-12 起）：
      * **M 风味 -> PySide6**（LGPL-3.0，可与本项目 AGPL-3.0 合法链接），
        且**必须没有 PyQt6 / PyQt5**（PyQt6 是 GPL-3.0-only，误打包会破坏合规）
      * C 风味 -> PyQt5，且无 PyQt6 / PySide6（C 版已冻结，仅 legacy 手动构建）

    tag:      "M" 或 "C"
    dist_dir: 该风味的最终 dist 目录（dist/view-M 或 dist/view-C）
    """
    internal = os.path.join(dist_dir, "_internal")
    rel = os.path.relpath(dist_dir, ROOT)
    if tag == "C":
        required = "PyQt5"
        forbidden = ("PyQt6", "PySide6")
    else:
        required = "PySide6"
        forbidden = ("PyQt6", "PyQt5")
    ok = os.path.isdir(os.path.join(internal, required))
    present_bad = [n for n in forbidden
                   if os.path.isdir(os.path.join(internal, n))]
    if not ok or present_bad:
        log(f"错误: {rel} 的 Qt 风味与目标 {tag} 不符"
            f"（期望 {required}={'有' if ok else '无'}，"
            f"不应出现 {present_bad or '无'}）。"
            + ("  ⚠️ PyQt6 是 GPL-3.0-only，被误打包会破坏本项目的 AGPL 合规。"
               if "PyQt6" in present_bad else ""))
        return False
    log(f"exe 风味校验通过: {rel} -> {required}（{tag}）")
    return True


def generate_install_manifest(tag="M"):
    """生成 ``install_manifest.json``（差异化更新的本地基线）。

    为什么必须有：``utils/updater`` 的差异计划靠「本地清单 vs 远端清单」
    逐文件比对 sha256，只下载不一致的文件。没有这份清单，客户端无法判断
    哪些文件需要更新，只能退化成下载整个安装包。

    清单放在 ``dist/view-{tag}/install_manifest.json``：iss 的 ``[Files]`` 用
    ``dist/view-M/*`` + ``recursesubdirs`` 递归复制，会自动把它装进 ``{app}``，
    所以**不需要改 iss**。另外在 ``setup/release`` 留一份同名副本，供上传到
    GitHub Release 当远端清单使用。

    ⚠️ 清单本身**不能列进自己的 files 表**（会形成自我引用：更新时它的哈希
    永远在变，导致每次都多下载一个无用文件）。

    Returns:
        int: 0 成功；非 0 失败（失败只警告，不阻断构建——更新功能可以退化）。
    """
    try:
        from utils.updater import (INSTALL_MANIFEST_NAME, save_manifest,
                                   sha256_file)
    except Exception as e:  # noqa: BLE001 - 清单缺失不该让构建失败
        log(f"警告：无法导入 utils.updater，跳过清单生成: {e}")
        return 1
    try:
        from utils.version import VERSION
    except Exception:
        VERSION = "0.0.0"

    app_dir = flavor_dist_dir(tag)
    if not os.path.isdir(app_dir):
        log(f"警告：{app_dir} 不存在，跳过清单生成")
        return 1

    log(f"生成安装清单（{app_dir}）…")
    files = {}
    count = 0
    for dirpath, _dirnames, filenames in os.walk(app_dir):
        for fn in filenames:
            if fn == INSTALL_MANIFEST_NAME:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, app_dir).replace("\\", "/")
            try:
                files[rel] = {"sha256": sha256_file(full),
                              "size": os.path.getsize(full)}
                count += 1
            except Exception as e:  # noqa: BLE001 - 单文件失败跳过
                log(f"  跳过 {rel}: {e}")
    # build_code：副 tag（年度更新号，如 26H13）——「发现新版本」窗口要显示
    # update_type：更新类型（feature 功能 / hotfix 修复 / quality 质量 / security 安全），
    #             由 LAKEVIEW_UPDATE_TYPE 覆盖，默认 feature
    try:
        from utils.version import MAJOR_VERSION as _BUILD_CODE
    except Exception:
        _BUILD_CODE = ""
    _UPDATE_TYPE = os.environ.get("LAKEVIEW_UPDATE_TYPE", "feature").strip() or "feature"
    data = {"version": VERSION, "build_code": _BUILD_CODE,
            "update_type": _UPDATE_TYPE, "files": files}
    ok = save_manifest(os.path.join(app_dir, INSTALL_MANIFEST_NAME), data)
    if not ok:
        log("警告：写入 install_manifest.json 失败")
        return 1
    release_dir = os.path.join(ROOT, "setup", "release")
    try:
        os.makedirs(release_dir, exist_ok=True)
        save_manifest(os.path.join(release_dir, "manifest.json"), data)
    except Exception:
        pass
    log(f"清单已生成：{count} 个文件，版本 {VERSION}")
    return 0


def ensure_toast_icon_png(tag="M"):
    """把 view_icon.ico 转成 `_internal/view_icon.png`，供 Toast 通知使用。

    为什么必须单独转：Windows Toast 的 `<image src>` **只接受 PNG/JPEG**，
    给 ICO 会被静默忽略（通知照发，但没图标 —— 而用户明确要求「提醒标志」）。
    ICO 本身是多尺寸容器，这里取最大帧并保留 alpha，避免 Toast 边缘发黑。

    失败**不阻断构建**：没有图标只是通知少一个图，安装器照常可用。
    """
    try:
        from PIL import Image
    except Exception:
        log("警告：缺少 Pillow，跳过 Toast 图标生成（通知将无图标）")
        return 1
    src = os.path.join(ROOT, "view_icon.ico")
    if not os.path.isfile(src):
        log("警告：view_icon.ico 不存在，跳过 Toast 图标生成")
        return 1
    dst_dir = os.path.join(flavor_dist_dir(tag), "_internal")
    if not os.path.isdir(dst_dir):
        log("警告：%s 不存在，跳过 Toast 图标生成" % dst_dir)
        return 1
    try:
        im = Image.open(src)
        frames = []
        try:
            while True:
                frames.append(im.copy())
                im.seek(im.tell() + 1)
        except EOFError:
            pass
        best = max(frames or [im], key=lambda i: i.size[0])
        best.save(os.path.join(dst_dir, "view_icon.png"), "PNG")
        log("Toast 图标已生成：view_icon.png %s" % (best.size,))
        return 0
    except Exception as exc:  # noqa: BLE001 - 图标缺失不阻断构建
        log(f"警告：Toast 图标生成失败 {exc!r}")
        return 1


def copy_changelog_to_dist(tag="M"):
    """把 CHANGELOG.md 复制进 `_internal`，供设置页显示「当前版本更新日志」。

    打进去的好处：不联网也能看到本版改了什么；用户装了旧包再查更新时，
    也能对照当前版本说明。失败只警告。
    """
    src = os.path.join(ROOT, "CHANGELOG.md")
    dst_dir = os.path.join(flavor_dist_dir(tag), "_internal")
    if not os.path.isfile(src) or not os.path.isdir(dst_dir):
        return 1
    try:
        with open(src, "rb") as fh:
            data = fh.read()
        with open(os.path.join(dst_dir, "CHANGELOG.md"), "wb") as fh:
            fh.write(data)
        log("CHANGELOG.md 已打进 _internal")
        return 0
    except Exception as exc:  # noqa: BLE001
        log("警告：复制 CHANGELOG 失败 %r" % (exc,))
        return 1


def inject_patch_token() -> None:
    """把只读补丁仓库 token 写入 ``utils/_patch_token.py``（供打包）。

    凭证**只来自环境变量** ``LAKEVIEW_PATCH_TOKEN``，该文件已列入 .gitignore，
    主仓库源码里永远不会出现它。未设置时写入空串（客户端遇到私有 URL 会给出
    「需要配置补丁仓库令牌」而不是神秘 404）。
    """
    token = os.environ.get("LAKEVIEW_PATCH_TOKEN", "").strip()
    path = os.path.join(ROOT, "utils", "_patch_token.py")
    try:
        with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('"""构建注入的只读补丁仓库 token（勿提交）。"""\n\n')
            fh.write('TOKEN = "%s"\n' % token.replace('"', ""))
        log("补丁 token 已注入：%s" % ("有" if token else "无（私有补丁将不可下载）"))
    except Exception as exc:  # noqa: BLE001
        log("警告：注入补丁 token 失败 %r" % (exc,))


def save_baseline_manifest(tag="M") -> int:
    """把本次构建的清单留存为**下次出包**的基线。

    为什么必须做：PyInstaller 每次重建都让所有文件字节不同，`.lkp` 的差异
    若以「上一次发布」为基线会退化成全量。留存的是**当前 dist 的 sha 清单**
    （`patches/baseline/<版本>.json`），下次构建与它比对，只要文件真没变就能
    跳过 —— 这样才能让 `.lkp` 真正变小。
    """
    import json as _json
    manifest = os.path.join(flavor_dist_dir(tag), "install_manifest.json")
    if not os.path.isfile(manifest):
        log("警告：找不到 install_manifest.json，跳过基线留存")
        return 1
    try:
        from utils.version import VERSION as _V
        with io.open(manifest, encoding="utf-8") as fh:
            data = _json.load(fh)
        os.makedirs(os.path.join(ROOT, "patches", "baseline"), exist_ok=True)
        target = os.path.join(ROOT, "patches", "baseline", "%s.json" % _V)
        payload = {"version": _V,
                   "files": (data.get("files") or {})}
        with io.open(target, "w", encoding="utf-8") as fh:
            fh.write(_json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True))
        log("基线已留存: patches/baseline/%s.json" % _V)
        return 0
    except Exception as exc:  # noqa: BLE001
        log("警告：留存基线失败 %r" % (exc,))
        return 1


def build_lkp_package() -> int:
    """生成 `.lkp` 独立更新包（在安装包生成之后调用）。

    放在 ISCC **之后**：`.lkp` 的载荷是最终安装内容，必须与安装包完全一致；
    也不必进 install_manifest（否则清单会把自己算进去，形成循环依赖）。
    失败不阻断整体构建：没有 .lkp 时用户仍可通过安装包/差异更新升级。
    """
    script = os.path.join(ROOT, "tools", "build_lkp.py")
    if not os.path.isfile(script):
        log("警告：找不到 tools/build_lkp.py，跳过 .lkp 生成")
        return 1
    log("生成 .lkp 更新包…")
    try:
        result = subprocess.run([sys.executable, script], cwd=ROOT,
                                capture_output=True, text=True, timeout=600)
    except Exception as exc:  # noqa: BLE001
        log("警告：.lkp 生成异常 %r" % (exc,))
        return 1
    for line in (result.stdout or "").splitlines():
        log("  " + line)
    if result.returncode != 0:
        log("警告：.lkp 生成失败 (rc=%d)" % result.returncode)
    return result.returncode


def preflight(stage: str) -> int:
    """调用 tools/preflight_check.py，返回其退出码（0=通过）。"""
    script = os.path.join(ROOT, "tools", "preflight_check.py")
    if not os.path.isfile(script):
        log("警告：找不到 tools/preflight_check.py，跳过 %s 检查" % stage)
        return 0
    log("检查（%s）…" % stage)
    try:
        result = subprocess.run([sys.executable, script, "--stage", stage],
                                cwd=ROOT, capture_output=True, text=True, timeout=120)
    except Exception as exc:  # noqa: BLE001
        log("警告：检查器异常 %r" % (exc,))
        return 0
    for line in (result.stdout or "").splitlines():
        log("  " + line)
    return int(result.returncode)


def build_lang_packs():
    """调用 tools/build_lang_packs.py 生成并分发 `.lag` 语言包。

    失败**不阻断构建**：语言包缺失时程序会退回内置 .py 表（简中恒可用），
    但要在日志里明确警告，避免发出去的包「只有一个语言」却没人发现。
    """
    script = os.path.join(ROOT, "tools", "build_lang_packs.py")
    if not os.path.isfile(script):
        log("警告：找不到 tools/build_lang_packs.py，跳过语言包生成")
        return 1
    log("生成语言包（.lag）…")
    try:
        rc = subprocess.run([sys.executable, script], cwd=ROOT,
                            capture_output=True, text=True, timeout=120).returncode
    except Exception as exc:  # noqa: BLE001
        log(f"警告：语言包生成异常 {exc!r}")
        return 1
    if rc != 0:
        log(f"警告：语言包生成失败 (rc={rc})，将只有内置简体中文")
        return rc
    return 0


def build_installer(channel=None):
    """编译安装包（仅 M 风味，不再区分 M/C，故无 /DMyAppType）。"""
    iscc = find_iscc()
    if not iscc:
        log("未找到 ISCC.exe，跳过安装包生成（exe 已构建，可手动用 Inno Setup 编译 LakeViewInstaller.iss）")
        return 0
    cmd = [iscc, ISS]
    if channel:
        cmd.insert(1, "/DMyAppChannel=" + channel)
    log("构建安装包: " + " ".join(cmd))
    return subprocess.run(cmd, cwd=ROOT).returncode


def build_installer_for_flavors(built_tags, channel_code):
    """校验当次构建的风味产物齐全且 Qt 正确，再编译安装包。

    C 版已停止支持与更新，不再随安装包分发；安装包现在仅随 M 风味。
      - 当次构建了 M（默认或 ``--tag M``）：校验 dist/view-M 后编译安装包；
      - 当次只构建了 C（遗留 ``--tag C``）：跳过安装包（C 不再随安装包分发）；
      - 当次无产物：跳过。
    """
    if not built_tags:
        log("无构建产物，跳过安装包生成")
        return 0
    if "M" not in built_tags:
        log("当次未构建 M 风味，跳过安装包生成（C 版已停止支持，不再随安装包分发）")
        return 0
    m_dir = flavor_dist_dir("M")
    if not os.path.isdir(m_dir):
        log("错误: 缺少 dist/view-M，无法生成安装包")
        return 1
    if not verify_exe_flavor("M", m_dir):
        return 1
    clean_installer_outputs(channel_code)
    return build_installer(channel=channel_code)


def main():
    ap = argparse.ArgumentParser(description="Lake View 一键构建：默认仅构建 M 风味（PyQt6/Win11 25H2+）并编译安装包；C 版已停止支持与更新，不再默认构建")
    ap.add_argument("--no-installer", action="store_true", help="只打包 exe（M 风味），跳过 Inno Setup 安装包")
    ap.add_argument("--tag", default=None, choices=["M", "C"],
                    help="只构建指定风味的 dist/view-{tag}（M=正式版 PyQt6/Win11 25H2+，C=遗留 Win7兼容 PyQt5）；"
                         "此模式不生成安装包。不指定则仅构建 M 风味并出安装包（C 已停止支持，不再默认构建）")
    ap.add_argument("--channel", default="release",
                   choices=["release", "test"],
                   help="安装包通道：release=正式包(setup/release)，test=测试包(setup/test)，默认 release")
    ap.add_argument("--installer-only", action="store_true",
                   help="跳过 PyInstaller 清理与打包，复用当前 dist/view-M 编译一个安装包（配合 --channel 可快速出测试包）")
    ap.add_argument("--no-clean", action="store_true",
                   help="（内部）跳过清理旧产物，供双风味构建时复用当前 dist")
    ap.add_argument("--no-stamp", action="store_true",
                   help="不重写 build 号冻结文件（子流程使用，保证 M/C 同一 build 号）")
    ap.add_argument("--clean-only", action="store_true",
                   help="仅清理旧产物（dist/build/安装包）后退出，不构建")
    args = ap.parse_args()

    channel_code = "T" if args.channel == "test" else "R"

    # ── 仅清理 ──
    if args.clean_only:
        log("===== 仅清理旧产物 =====")
        clean_old_artifacts()
        clean_installer_outputs("R")
        clean_installer_outputs("T")
        log("===== 清理完成 =====")
        return

    # 冻结 build 号（最外层入口写一次，M/C 共用；--installer-only 不涉及 exe 重打）
    if not args.no_stamp and not args.installer_only:
        write_build_stamp()

    # ── 仅安装包（复用当前已有的 dist/view-M / dist/view-C）──
    if args.installer_only:
        log("===== 跳过清理与打包（--installer-only）=====")
        if not args.no_installer:
            avail = [t for t in ("M", "C") if os.path.isdir(flavor_dist_dir(t))]
            rc = build_installer_for_flavors(avail, channel_code)
            if rc != 0:
                log(f"ISCC 失败 (rc={rc})")
                sys.exit(rc)
        else:
            log("已跳过安装包生成 (--no-installer)")
        log("===== 完成 =====")
        return

    # ── 完整构建（清理 + 打包 + 安装包）──
    if not args.no_clean:
        log("===== 1/4 清理旧产物 =====")
        clean_old_artifacts()

    # --tag：只构建该风味的 dist（不生成安装包）；默认：仅构建 M 单一风味（C 已停止支持，不再默认构建）
    flavor_tags = [args.tag] if args.tag else ["M"]

    built_dists = []
    for tag in flavor_tags:
        log(f"===== 2/4 打包 exe（{tag}）=====")
        # 每个风味打包前清掉上一个风味的 dist/view（沙箱 safe-delete 拦截 PyInstaller 自行删除）
        clean_flavor_outputs()
        rc = build_c_exe() if tag == "C" else build_exe()
        if rc == 2:
            log(f"{tag} 版本跳过（对应解释器不可用）")
            continue
        if rc != 0:
            log(f"PyInstaller({tag}) 失败 (rc={rc})")
            sys.exit(rc)
        # PyInstaller 产出 dist/view 后立即重命名为 dist/view-{tag}（分风味最终目录）
        rename_flavor_dist(tag)
        built_dists.append(tag)
        ensure_wizard_assets()
        ensure_wizard_icon()
        ensure_doc_assets()
        # 仅面向简/繁中文：剔除其它语言资源（.qm / qtwebengine_locales .pak）
        trim_non_chinese_language_resources(tag)
        # 硬性闸门：源码/素材版本一致性（条款、自述、iss、CHANGELOG）
        # 任一错误即中止——2026-12-13 就是靠人工才发现条款还写着 1.7.0。
        if preflight("pre") != 0:
            log("构建中止：preflight(pre) 未通过")
            return 1
        # 补丁仓库 token（写入 utils/_patch_token.py，随包分发；不提交）
        inject_patch_token()
        # 语言包（.lag）与 Toast 图标：必须在清单生成**之前**——
        # 否则 install_manifest.json 里没有 .lag，用户装完后差异更新会把
        # 语言包判成「本地多余文件」；Toast 图标不在清单里也无伤大雅，但
        # 顺手一起定稿更省心。
        build_lang_packs()
        ensure_toast_icon_png(tag)
        copy_changelog_to_dist(tag)
        # 差异化更新的基线清单：必须在**所有文件定稿之后**生成，
        # 否则算出的 sha256 与实际安装内容不一致，更新会误判为「全部要更新」。
        generate_install_manifest(tag)
        # 硬性闸门：dist 产物（语言包泄漏 / 清单字段 / Toast 图标 / CHANGELOG）
        if preflight("post") != 0:
            log("构建中止：preflight(post) 未通过")
            return 1

    # 构建安装包：默认（仅 M）且未禁用安装包时；--tag 模式不生成安装包
    if args.tag:
        log(f"已构建单风味产物: dist/view-{args.tag}（--tag 模式不生成安装包；默认仅 M 风味随安装包分发）")
    elif not args.no_installer:
        log("===== 3/4 构建安装包 =====")
        rc = build_installer_for_flavors(built_dists, channel_code)
        if rc != 0:
            log(f"ISCC 失败 (rc={rc})")
            sys.exit(rc)
    else:
        log("已跳过安装包生成 (--no-installer)")

    log("===== 4/4 构建完成 =====")
    log(f"exe 产物: {', '.join('dist/' + APP_NAME + '-' + t for t in built_dists) or '无'}")
    if not args.tag and not args.no_installer:
        sub = "test" if args.channel == "test" else "release"
        log(f"安装包:   setup/{sub}/")
        # `.lkp` 独立更新包（差异基于 patches/baseline/*.json）
        build_lkp_package()
        # 出包后把本次清单留作下次的基线（顺序必须在 build_lkp 之后）
        save_baseline_manifest(tag)


if __name__ == "__main__":
    main()
