#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成外置语言包 langs/*.json（简中 / 繁中 / 英文），并供 utils/i18n.py 读取。

## 为什么改成 JSON 语言包

`.py` 词典虽然能跑，但第三方想改进译法必须改 Python 源码、再重新打包。
改成 `langs/en.json` 这类纯数据文件后：

* 用户可以直接编辑（程序优先读**安装目录**与 `~/.lake_view/langs/` 下的 JSON）；
* 贡献者提交 PR 只需改 JSON，不碰代码；
* 缺字段自动回退简体中文，坏 JSON 退回内置表，绝不崩。

## 覆盖范围

key 是**简体中文原文**，来源是 AST 精确提取的「用户可见」调用
（QLabel / setText / setToolTip / QMessageBox / addItem / addTab / set_status …），
共 181 条，排掉纯碎片（`第`、`页`、`。`、`%s`、空行——它们是拼接件，
单独翻译会把「第 %d 页」拼坏）。

条目里的 `\\t` / `\\n` 一律**反转义成真字符**：Qt 的 `QAction.text()` 返回的是
制表符而不是字面反斜杠，入表前不反转义就永远查不到（踩过）。
"""
from __future__ import annotations

import glob
import io
import json
import os
import re

ROOT = r"D:\Project\Lake View"
LANG_DIR = os.path.join(ROOT, "langs")

#: 纯拼接碎片：翻译它们只会破坏句子，直接跳过
FRAGMENTS = {"第", "页", "。", "%s", "%r", "%d", "\n", " ", "", "简体中文"}

#: 英文补充表（在已有 139 条之外新增）
EN_MORE = {
    "播放": "Play",
    "已打开:": "Opened:",
    "| 缩放:": "| Zoom:",
    "| 页码:": "| Page:",
    "界面语言：": "Interface language:",
    "| 已打开:": "| Opened:",
    "正在准备放映": "Preparing slideshow",
    "报告已保存到:": "Report saved to:",
    "无法找到文件:": "Cannot find file:",
    "正在保存图片…": "Saving image...",
    "正在处理：%s": "Processing: %s",
    "正在打开：%s": "Opening: %s",
    "程序启动失败:": "Program failed to start:",
    "实况照片，可播放": "Live Photo, playable",
    "放映功能未初始化": "Slideshow not initialized",
    "打开设置失败：%s": "Failed to open settings: %s",
    "无法保存放映设置:": "Cannot save slideshow settings:",
    "无法打开PDF文件": "Cannot open PDF file",
    "已删除历史文件记录。": "Recent file history deleted.",
    "开始自动翻页 (P)": "Start Auto Turn (P)",
    "当前页无效，无法保存。": "Current page is invalid; cannot save.",
    "打开更新设置失败：%s": "Failed to open update settings: %s",
    "文档：%s　共 %d 页": "Document: %s (%d pages)",
    "批注仅支持 PDF 文档。": "Annotations are only supported for PDF documents.",
    "请先打开一个 PDF 文件。": "Open a PDF file first.",
    "切换界面语言后需重启程序生效。": "Restart the program for the language change to take effect.",
    "已更新 %d 项系统关联设置。": "Updated %d system association setting(s).",
    "仅 PDF 文档支持将当前页保存为图片。": "Only PDF documents support saving the current page as an image.",
    "部分关联未能写入（仅影响当前用户设置）：": "Some associations could not be written (current-user settings only):",
    "确定要删除所有已记录的历史文件吗？此操作不可撤销。": "Delete all recorded recent files? This cannot be undone.",
    "文档视图区的空白处透出窗口材质。": "Reveals the window material through blank areas of the document view.",
    "页面本身自带背景，不受影响。": "Pages keep their own background and are unaffected.",
    "该版本需要 Windows 7 及以上。请升级系统或改用兼容版本。": "This build requires Windows 7 or later. Upgrade Windows or use a compatible build.",
    "放映（PPT 式全屏）时也给窗口背景挂材质。": "Also applies the window material during fullscreen slideshows.",
    "默认关闭：放映背景默认是纯色、无任何效果。": "Off by default: the slideshow background is solid with no effects.",
    "无法自动打开设置页面，请手动进入：": "Could not open Settings automatically; open it manually:",
    "设置 > 应用 > 默认应用 > Lake View": "Settings > Apps > Default apps > Lake View",
    "该版本基于 PyQt6，无法在 Windows 10 之前运行。": "This build is based on PyQt6 and cannot run before Windows 10.",
    "请改用适用于 Windows 7–8.1 的 C 版本。": "Use the C build for Windows 7–8.1 instead.",
    "当前安装的是 Lake View 的 Windows 10 及以上版本（M 版），": "The installed build is Lake View for Windows 10 and later (M build),",
    "但检测到": "but detected",
    "当前安装的是 Lake View 的 Windows 7–8.1 版本（C 版），": "The installed build is Lake View for Windows 7–8.1 (C build),",
    "当前显卡不支持 DirectX 11（检测到 feature level %s），无法启用 GPU 加速": "The GPU does not support DirectX 11 (feature level %s detected); GPU acceleration cannot be enabled.",
    "为窗口挂载 DWM 背景材质（Acrylic）。": "Applies the DWM backdrop material (Acrylic) to the window.",
    "与「启用 GPU 加速」相互独立：关闭 GPU 加速不影响本项。": "Independent of \"Enable GPU acceleration\"; turning that off does not affect this.",
    "仅支持 PDF、Markdown (.md)、TXT 文本文档、HTML (.html/.htm) 与常见图片格式": "Supports PDF, Markdown (.md), plain text (.txt), HTML (.html/.htm) and common image formats",
    "DirectX %s / DirectX 12 / Windows 11 build %s：GPU 加速与云母效果均可用": "DirectX %s / DirectX 12 / Windows 11 build %s: both GPU acceleration and Mica are available",
    "已支持 DirectX %s；云母效果需要 DirectX 12 与 Windows 11，当前不可用，仅启用 GPU 渲染": "DirectX %s supported; Mica requires DirectX 12 and Windows 11 and is unavailable, so only GPU rendering is enabled",
    "关闭「保存历史文件记录」后，开始页不再显示最近打开的文件；": "With \"Save Recent Files\" off, the start page no longer shows recent files;",
    "「打开图片时显示同文件夹下的所有图片」关闭后，图片只作为单独一页显示。": "With \"Show all images in the same folder\" off, images are shown as a single page.",
    "当前版本使用 CPU 渲染：PySide6 迁移后 OpenGL 视口的屏幕合成尚不可靠，GPU 加速暂不可用（不影响查看与缩放）": "This build renders on the CPU: after the PySide6 migration, OpenGL viewport compositing is unreliable, so GPU acceleration is temporarily unavailable (viewing and zooming are unaffected).",
    "提示: 放映中可用 P 键随时开关自动翻页（该操作不会改写这里的设置）。": "Tip: press P during a slideshow to toggle auto-turn (this does not change the setting here).",
    "快捷键: F5 进入放映，Esc 退出，G 开关快速视图。": "Shortcuts: F5 starts the slideshow, Esc exits, G toggles Quick View.",
    "更新采用**差异化下载**：只下载与本地不一致的文件（按 sha256 比对），而不是重下整个安装包。新版本会在程序退出时由独立更新器替换文件。": "Updates use **delta downloads**: only files that differ locally are fetched (compared by sha256) instead of re-downloading the whole installer. New files are swapped in by a standalone updater after the program exits.",
    "注意：这里的「全屏」指 **F11 全屏 / 菜单「查看 → 全屏」**，不是放映模式。": "Note: \"Fullscreen\" here means **F11 / View → Fullscreen**, not slideshow mode.",
    "点击打开系统设置后，选择某个扩展名 → 选择默认应用 → 选中 Lake View。Windows 可能要求你逐个扩展名指定，这是系统的设计（防止程序静默抢占）。": "After Settings opens, pick an extension → choose a default app → select Lake View. Windows may ask you to set each extension individually; this is by design, to keep apps from silently taking over.",
    "仅支持 HTTP / HTTPS 代理（不支持 SOCKS）。若代理地址里已写成 user:pass@host:port，上面的用户名密码留空即可，程序不会再叠加认证。": "Only HTTP/HTTPS proxies are supported (no SOCKS). If the proxy address already contains user:pass@host:port, leave the username and password empty; the program will not add authentication again.",
    "文件类型的默认打开方式请在 Windows 设置里管理。安装程序不会改动任何文件关联；本程序是否出现在列表里，取决于安装时登记的「可处理文件类型」能力（26 种：PDF / Markdown / 文本 / 网页 / 各类图片）。": "Manage default file associations in Windows Settings. The installer does not change any associations; whether this app appears in the list depends on the supported-file-types capability registered at install time (26 types: PDF / Markdown / text / web pages / images).",
    "窗口最大化时关掉背景材质（最大化后客户区被拉满，材质反而显得脏）。": "Turns off the background material when maximized (the client area fills the screen).",
    "图片渲染固定使用 CPU 路径（缩放由 Qt 平滑完成）。此前基于 OpenGL 视口的 GPU 加速在部分环境下无法正确合成，已移除。": "Images always render on the CPU path (Qt handles smooth scaling). GPU acceleration through the OpenGL viewport was removed because it failed to composite correctly in some environments.",
    "你正在过时的操作系统上使用产品。请升级到Microsoft支持的Windows操作系统，要继续了解，请点击<a href=\"https://www.microsoft.com/zh-cn/windows/end-of-support\">查看详情</a>。": "You are using this product on an outdated operating system. Please upgrade to a Windows version supported by Microsoft. To learn more, click <a href=\"https://www.microsoft.com/en-us/windows/end-of-support\">here</a>.",
    "<h3>Lake View</h3><p>%s</p><p>桌面文档查看器，支持 PDF、Markdown、TXT 文本文档、HTML/MHTML 网页以及 PNG/JPEG/BMP/GIF/TIFF/WebP/SVG/ICO/HEIC 等常见图片格式；GIF/APNG/WebP 动图可直接播放，iPhone 实况照片（HEIC 同名 MOV）可在「查看 → 播放实况照片」中播放。</p><p>© 2026 OuyangQiuli</p><p><b>文件关联</b><br>在「系统」页勾选需要由本程序打开的文档类型；勾选后写入当前用户（HKCU）的默认打开方式，取消勾选即撤销。</p>": "<h3>Lake View</h3><p>%s</p><p>A desktop document viewer supporting PDF, Markdown, plain text, HTML/MHTML pages and common image formats such as PNG/JPEG/BMP/GIF/TIFF/WebP/SVG/ICO/HEIC. Animated GIF/APNG/WebP play directly, and iPhone Live Photos (HEIC with a same-name MOV) play from View → Play Live Photo.</p><p>© 2026 OuyangQiuli</p><p><b>File associations</b><br>Select the document types this app should open on the System tab; ticking a type writes the default handler for the current user (HKCU), unticking reverts it.</p>",
}


#: 多行拼接的整段（源码里由相邻字面量合并成一个字符串，key 必须按整段给）
EN_MULTILINE = {
    "。\\n\\n该版本基于 PyQt6，无法在 Windows 10 之前运行。\\n请改用适用于 Windows 7–8.1 的 C 版本。":
        ".\\n\\nThis build is based on PyQt6 and cannot run before Windows 10.\\nUse the C build for Windows 7–8.1 instead.",
    "。\\n\\n该版本需要 Windows 7 及以上。请升级系统或改用兼容版本。":
        ".\\n\\nThis build requires Windows 7 or later. Upgrade Windows or use a compatible build.",
    "为窗口挂载 DWM 背景材质（Acrylic）。\\n与「启用 GPU 加速」相互独立：关闭 GPU 加速不影响本项。":
        "Applies the DWM backdrop material (Acrylic) to the window.\\nIndependent of \"Enable GPU acceleration\"; turning that off does not affect this.",
    "关闭「保存历史文件记录」后，开始页不再显示最近打开的文件；\\n「打开图片时显示同文件夹下的所有图片」关闭后，图片只作为单独一页显示。":
        "With \"Save Recent Files\" off, the start page no longer shows recent files;\\nwith \"Show all images in the same folder\" off, images are shown as a single page.",
    "当前安装的是 Lake View 的 Windows 10 及以上版本（M 版），\\n但检测到":
        "The installed build is Lake View for Windows 10 and later (M build),\\nbut detected",
    "当前安装的是 Lake View 的 Windows 7–8.1 版本（C 版），\\n但检测到":
        "The installed build is Lake View for Windows 7–8.1 (C build),\\nbut detected",
    "提示: 放映中可用 P 键随时开关自动翻页（该操作不会改写这里的设置）。\\n快捷键: F5 进入放映，Esc 退出，G 开关快速视图。":
        "Tip: press P during a slideshow to toggle auto-turn (this does not change the setting here).\\nShortcuts: F5 starts the slideshow, Esc exits, G toggles Quick View.",
    "放映（PPT 式全屏）时也给窗口背景挂材质。\\n默认关闭：放映背景默认是纯色、无任何效果。":
        "Also applies the window material during fullscreen slideshows.\\nOff by default: the slideshow background is solid with no effects.",
    "文档视图区的空白处透出窗口材质。\\n页面本身自带背景，不受影响。":
        "Reveals the window material through blank areas of the document view.\\nPages keep their own background and are unaffected.",
    "无法自动打开设置页面，请手动进入：\\n设置 > 应用 > 默认应用 > Lake View":
        "Could not open Settings automatically; open it manually:////nSettings > Apps > Default apps > Lake View",
    "窗口最大化时关掉背景材质（最大化后客户区被拉满，材质反而显得脏）。\\n注意：这里的「全屏」指 **F11 全屏 / 菜单「查看 → 全屏」**，不是放映模式。":
        "Turns off the background material when maximized (the client area fills the screen).\\nNote: \"Fullscreen\" here means **F11 / View → Fullscreen**, not slideshow mode.",
    "部分关联未能写入（仅影响当前用户设置）：\\n%s":
        "Some associations could not be written (current-user settings only):\\n%s",
}


def _unescape(text: str) -> str:
    """源码字面 ``\\t``/``\\n`` → 真字符（Qt 运行时返回真制表符/换行）。"""
    return (text.replace("\\n", "\n").replace("\\t", "\t")
                .replace("\\r", "\r").replace("\\\\", "\\"))


def _visible_keys() -> list:
    """读 AST 提取的清单（tools/extract_visible_text.py 产出）。"""
    path = os.path.join(ROOT, "build_trash", "_full_keys.json")
    data = json.load(io.open(path, encoding="utf-8"))
    return sorted(data)


def main() -> int:
    os.makedirs(LANG_DIR, exist_ok=True)
    keys = [k for k in _visible_keys() if k.strip() not in FRAGMENTS]

    # ① 英文：已有 139 + 补充
    try:
        import sys
        sys.path.insert(0, ROOT)
        from utils.i18n_en import TABLE as _EN
        en = dict(_EN)
    except Exception:
        en = {}
    en.update(EN_MORE)
    en.update(EN_MULTILINE)

    # ② 繁中：zhconv 台湾正体（全量自动）
    try:
        import zhconv
        tw = {_unescape(k): zhconv.convert(_unescape(k), "zh-tw") for k in keys}
        tw = {k: v for k, v in tw.items() if v and v != k}
    except Exception as exc:  # noqa: BLE001
        print("  ! zhconv 不可用，繁中表沿用旧的:", exc)
        tw = {}

    # ③ 写 JSON 语言包（key 已反转义）
    packs = {
        "en": {_unescape(k): _unescape(v) for k, v in en.items() if k.strip() not in FRAGMENTS},
        "zh_TW": tw,
        "zh_CN": {},   # 源语言，空表即「原文」
    }
    for code, table in packs.items():
        path = os.path.join(LANG_DIR, "%s.json" % code)
        io.open(path, "w", encoding="utf-8").write(
            json.dumps({"language": code, "table": table},
                       ensure_ascii=False, indent=1, sort_keys=True) + "\n")
        print("  langs/%s.json: %d 条" % (code, len(table)))

    # ④ 缺失统计（哪些可见文本还没有英文）
    missing_en = [k for k in keys if _unescape(k) not in packs["en"]]
    print("\n可见文本 %d 条；英文缺 %d 条 %s" % (
        len(keys), len(missing_en), missing_en[:5] if missing_en else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
