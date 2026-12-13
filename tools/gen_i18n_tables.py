#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 i18n_en.py（英文表）。

只覆盖**真正用户可见的 UI 文本**（控件构造 / setText / setTitle / 占位符 /
页签 / 菜单项 / QAction），共 139 条。docstring、日志、内部错误不翻译——
它们用户看不到，翻了反而让人误以为界面有英文支持而实际没覆盖。

⚠️ 转义处理：源码里的字符串字面量含 `\\t` / `\\n`（例如 `"批注模式\\tA"`），
   提取出来是**字面反斜杠+t**；但 Qt 的 `QAction.text()` 运行时返回的是
   **真正的制表符**。所以入表前必须反转义，否则查表永远不命中
   （本轮生成繁中表时就踩过，会一起重生成）。
"""
from __future__ import annotations

import io
import os
import re
import glob

ROOT = r"D:\Project\Lake View"

# 简体原文（源码字面） -> 英文
EN = {
    "全屏": "Fullscreen",
    "全部": "All",
    "关于": "About",
    "关闭": "Close",
    "取消": "Cancel",
    "完成": "Done",
    "就绪": "Ready",
    "尾页": "Last Page",
    "帮助": "Help",
    "应用": "Apply",
    "开始": "Start",
    "打印": "Print",
    "打开": "Open",
    "放映": "Slideshow",
    "文件": "File",
    "暂停": "Pause",
    "更新": "Update",
    "查看": "View",
    "确定": "OK",
    "系统": "System",
    "设置": "Settings",
    "退出": "Exit",
    "通用": "General",
    "错误": "Error",
    "首页": "First Page",
    "上一页": "Previous Page",
    "下一页": "Next Page",
    "交互模式": "Interaction Mode",
    "保存失败": "Save Failed",
    "关闭程序": "Close Application",
    "导出失败": "Export Failed",
    "尚未检查": "Not checked yet",
    "开始放映": "Start Slideshow",
    "快速视图": "Quick View",
    "手型工具": "Hand Tool",
    "打印机：": "Printer: ",
    "打开文件": "Open File",
    "提交打印": "Print",
    "放映设置": "Slideshow Settings",
    "文件关联": "File Associations",
    "无法打印": "Cannot Print",
    "最近打开": "Recent Files",
    "版本提示": "Version Notice",
    "确认删除": "Confirm Deletion",
    "缩放模式": "Zoom Mode",
    "自动翻页": "Auto Page Turn",
    "自定义：": "Custom: ",
    "致命错误": "Fatal Error",
    "读取失败": "Read Failed",
    "适应窗口": "Fit to Window",
    "选择工具": "Select Tool",
    "错误摘要": "Error Summary",
    "页码范围": "Page Range",
    "打印...": "Print...",
    "文件不存在": "File Not Found",
    "文档查看器": "Document Viewer",
    "新建标签页": "New Tab",
    "检查更新…": "Check for Updates...",
    "正在检查…": "Checking...",
    "设置...": "Settings...",
    "全局模糊透明": "Global Blur Transparency",
    "复制错误摘要": "Copy Error Summary",
    "密码（可选）": "Password (optional)",
    "导出错误报告": "Export Error Report",
    "播放实况照片": "Play Live Photo",
    "无可打印页码": "No Printable Pages",
    "暂无最近文件": "No Recent Files",
    "立即检查更新": "Check Now",
    "第 %d 页": "Page %d",
    "重新启动程序": "Restart Application",
    "批注模式\\tA": "Annotate\\tA",
    "放映时自动翻页": "Auto Turn During Slideshow",
    "检查失败：%s": "Check failed: %s",
    "用户名（可选）": "Username (optional)",
    "系统版本不兼容": "Incompatible System Version",
    "跳转到页...": "Go to Page...",
    "▶ 显示详细信息": "▶ Show Details",
    "▼ 隐藏详细信息": "▼ Hide Details",
    "不支持的文件类型": "Unsupported File Type",
    "保存历史文件记录": "Save Recent Files",
    "打开系统设置失败": "Failed to Open System Settings",
    "放映背景模糊透明": "Slideshow Background Blur",
    "每一页停留的秒数": "Seconds per Page",
    "翻页间隔(秒):": "Page Interval (s):",
    "（无可预览页面）": "(No previewable pages)",
    "到末页后循环回首页": "Loop Back to First Page",
    "显示/隐藏页列表栏": "Show/Hide Page List",
    "测试版（Beta）": "Beta",
    "已是最新版本（%s）": "Up to date (%s)",
    "放大\\tCtrl++": "Zoom In\\tCtrl++",
    "暂停自动翻页 (P)": "Pause Auto Turn (P)",
    "查看视图背景模糊透明": "View Background Blur",
    "缩小\\tCtrl+-": "Zoom Out\\tCtrl+-",
    "通过按键切换页（项）": "Switch Page by Key (item)",
    "当前页（第 %d 页）": "Current Page (Page %d)",
    "打开文件后显示页面列表": "Show Page List After Opening",
    "检查结果解析失败：%r": "Failed to parse result: %r",
    "窗口变化时自动调整页面": "Auto Fit on Window Resize",
    "删除已记录的历史文件列表": "Clear Recorded Recent Files",
    "将当前页保存为图片...": "Save Current Page as Image...",
    "正式版（Release）": "Release",
    "例如 1-3,5,8-10": "e.g. 1-3,5,8-10",
    "将打印 0 页 × 1 份": "Will print 0 page(s) × 1 copy",
    "点击缩略图跳转，G 键开关": "Click a thumbnail to jump, G to toggle",
    "窗口变化时自动调整页面大小": "Auto Fit Page on Window Resize",
    "第 %d 页：预览生成失败": "Page %d: preview generation failed",
    "Lake View · 放映": "Lake View · Slideshow",
    "在全屏模式下禁用模糊透明效果": "Disable Blur Transparency When Maximized",
    "关闭时，播到最后一页会自动暂停": "Auto-pauses at the last page when enabled",
    "将打印 %d 页 × %d 份": "Will print %d page(s) × %d copies",
    "选择模式：滚轮以光标为中心缩放": "Select mode: wheel zooms at the cursor",
    "重置为适应窗口\\tCtrl+0": "Reset to Fit Window\\tCtrl+0",
    "预览（每一页，白边＝页边距示意）": "Preview (each page; white border = margin)",
    "关闭后手型模式与选择模式均无法缩放": "Disables zoom in both Hand and Select modes",
    "打开图片时显示同文件夹下的所有图片": "Show All Images in the Same Folder",
    "指定放大倍率...\\tCtrl+M": "Set Zoom Level...\\tCtrl+M",
    "文档视图区的空白处透出窗口材质。\\n": "Reveals the window material through blank areas of the document view.\\n",
    "缩放已禁用（菜单「缩放模式」可开启）": "Zoom disabled (enable it in the Zoom Mode menu)",
    "默认关闭；开启后按下面的间隔自动翻页": "Off by default; turns pages at the interval below when enabled",
    "手型模式：滚轮平移页面，Ctrl+滚轮 缩放": "Hand mode: wheel pans the page, Ctrl+wheel zooms",
    "发现新版本 %s（当前 %s）\\n发布页：%s": "New version %s available (current %s)\\nRelease page: %s",
    "放映（PPT 式全屏）时也给窗口背景挂材质。\\n": "Also applies the window material during fullscreen slideshows.\\n",
    "为窗口挂载 DWM 背景材质（Acrylic）。\\n": "Applies the DWM backdrop material (Acrylic) to the window.\\n",
    "在 Windows 设置中管理本程序的文件类型与链接开关": "Manage this app's file types and link handlers in Windows Settings",
    "文件类型的默认打开方式请在 Windows 设置里管理。": "Manage default file associations in Windows Settings.",
    "图片渲染固定使用 CPU 路径（缩放由 Qt 平滑完成）。": "Images always render on the CPU path (Qt handles smooth scaling).",
    "仅支持 HTTP / HTTPS 代理（不支持 SOCKS）。": "Only HTTP/HTTPS proxies are supported (SOCKS is not).",
    "关闭「保存历史文件记录」后，开始页不再显示最近打开的文件；\\n": "With \"Save Recent Files\" off, the start page no longer shows recent files;\\n",
    "正式版经过完整验证；测试版包含新功能与修复，可能存在未知问题。": "Release builds are fully verified; Beta builds include new features and fixes, and may have unknown issues.",
    "http://127.0.0.1:7890（留空则跟随系统代理）": "http://127.0.0.1:7890 (leave empty to follow the system proxy)",
    "无法检测当前显卡能力，GPU 加速不可用（继续使用 CPU 渲染）": "Cannot detect GPU capabilities; GPU acceleration unavailable (continuing with CPU rendering)",
    "窗口最大化时关掉背景材质（最大化后客户区被拉满，材质反而显得脏）。\\n": "Turns off the background material when maximized (the client area fills the screen).\\n",
    "图片查看已由 CPU 平滑缩放完成；GPU 视口待合成问题解决后再开放。": "Image viewing uses CPU smooth scaling; the GPU viewport will return once compositing is fixed.",
    "当前版本使用 CPU 渲染：PySide6 迁移后 OpenGL 视口的": "This build renders on the CPU: after the PySide6 migration the OpenGL viewport's",
    "提示: 放映中可用 P 键随时开关自动翻页（该操作不会改写这里的设置）。\\n": "Tip: press P during a slideshow to toggle auto-turn (this does not change the setting here).\\n",
    "更新采用**差异化下载**：只下载与本地不一致的文件（按 sha256 比对），": "Updates use **delta downloads**: only files that differ locally are fetched (by sha256),",
    "当前显卡不支持 DirectX 11（检测到 feature level %s），": "The current GPU does not support DirectX 11 (feature level %s detected),",
    "点击打开系统设置后，选择某个扩展名 → 选择默认应用 → 选中 Lake View。": "After Settings opens, pick an extension → choose a default app → select Lake View.",
    "已支持 DirectX %s；云母效果需要 DirectX 12 与 Windows 11，": "DirectX %s supported; Mica needs DirectX 12 and Windows 11,",
}


def _unescape(text: str) -> str:
    """把源码字面里的 ``\t`` / ``\n`` 变成真正的制表符 / 换行（其余原样）。

    ⚠️ 这里必须匹配**单个**反斜杠 + t/n。写成 ``"\\\\t"`` 就变成匹配两个
    反斜杠，永远不命中——首版就是这个错，导致 `批注模式\\tA` 查表失败。
    """
    return (text.replace("\\n", "\n").replace("\\t", "\t")
                .replace("\\r", "\r").replace("\\\\", "\\"))


def _write_table(path: str, table: dict, header: str) -> None:
    lines = ["# -*- coding: utf-8 -*-", header, "", "TABLE = {"]
    for k in sorted(table):
        lines.append("    %r: %r," % (_unescape(k), _unescape(table[k])))
    lines.append("}")
    io.open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")


def main() -> int:
    en_path = os.path.join(ROOT, "utils", "i18n_en.py")
    _write_table(en_path, EN, '"""英文翻译表（人工维护：只覆盖 139 条用户可见 UI 文本）。"""')
    print("✓ i18n_en.py：%d 条" % len(EN))

    # 顺带用同一套反转义重新生成繁中表（修掉 \\t / \\n 不匹配的问题）
    try:
        import zhconv
    except Exception:
        print("  ! 未安装 zhconv，跳过繁中表重建")
        return 0
    strs = set()
    for pat in ("gui/*.py", "viewer.py"):
        for p in glob.glob(os.path.join(ROOT, pat)):
            try:
                s = io.open(p, encoding="utf-8").read()
            except Exception:
                continue
            for m in re.finditer(r'''["']([^"'\n]{1,300})["']''', s):
                t = m.group(1).strip()
                if re.search(r"[\u4e00-\u9fff]", t) and not t.startswith(("http", "{#", "%", "\\")):
                    strs.add(t)
    tw = {}
    for t in strs:
        conv = zhconv.convert(_unescape(t), "zh-tw")
        if conv and conv != _unescape(t):
            tw[_unescape(t)] = conv
    tw_path = os.path.join(ROOT, "utils", "i18n_zh_TW.py")
    _write_table(tw_path, tw, '"""繁体中文翻译表（自动生成：zhconv zh-tw，已反转义 \\\\t / \\\\n）。"""')
    print("✓ i18n_zh_TW.py：%d 条（已重建，修正转义匹配）" % len(tw))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
