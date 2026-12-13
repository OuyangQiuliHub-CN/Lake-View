# Lake View

> **轻量、安静的 Windows 桌面文档查看器。**
> 支持 PDF、Markdown、TXT、HTML/MHTML 网页与常见图片格式（含 HEIC / GIF 动图 / iPhone 实况照片）。

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![Qt](https://img.shields.io/badge/Qt-6.x-green.svg)](https://www.qt.io/)

---

## 写在前面

这款产品源于一个临时想法，前后打磨了大约一年，如今终于要向公众面世了。
它基于 **Python** 开发，以 **AGPL 协议**开源发布。这是我**第一次使用 GitHub**，
还有很多地方不熟练，请多包涵。

**想体验的话**，可以向我索取安装包，或者在 GitHub 搜索
**Lake View** / **Lake View（Lake Office WorkSeries）** 下载正式版安装包。

如果你喜欢这个项目，请点一个 **Star** ⭐

使用中遇到问题，欢迎直接联系我，或发邮件到
**ouyang_developer2018@outlook.com** 反馈。写信时请**注明来意、写好标题、
认真写清邮件内容**，非常感谢。

> 在 GitHub 上反馈问题也许不会被及时看到——因为我对 GitHub 的使用还不太熟练。
> 邮件会更稳妥一些。

产品虽然打磨了许久，但**大部分由 AI 开发、少部分由我手搓**，因此项目中可能存在
较为隐秘的 bug。只要反馈，我都会认真解决，非常感谢！

更详细的产品说明请阅读 GitHub 上的产品文档，或安装程序附带的自述文档。

---

## 关于本项目

**这是一个持续维护的开源项目。**

- 项目不追求大版本跳跃，而是持续修复真实用户反馈的问题、打磨交互细节、
  提升稳定性与视觉一致性。
- 本项目**采用 AGPL-3.0 开源**——把完整源码与构建脚本一并公开，
  欢迎任何人审阅、复现、改进与再分发。
- 首次正式发布版为 **1.7.0**。后续以 **Release（正式版）/ Beta（测试版）** 双通道滚动发布：
  - **Release 通道** —— 稳定版，功能完整、经真机验证；
  - **Beta 通道** —— 提前尝鲜新功能与修复，可能存在未知问题。

> 贡献代码、反馈问题或参与打磨，都欢迎提交 Issue 与 Pull Request。

---

## 功能特性

### 文档

- **PDF** —— 基于 PyMuPDF 的高质量渲染，支持文本选择与复制、页码跳转、缩略图页码栏
- **Markdown / TXT** —— Markdown 渲染为排版文档；TXT 按纯文本原样显示（UTF-8 / GBK 自动容错）
- **HTML / MHTML** —— 基于 QtWebEngine 的网页渲染
- **常见图片** —— PNG / JPEG / BMP / GIF / TIFF / WebP / SVG / ICO / HEIC 等
- **动图** —— GIF / 动态 WebP / APNG 可直接播放（自动缩放跟随窗口）
- **iPhone 实况照片** —— HEIC + 同名 MOV，可在「查看 → 播放实况照片」中播放动态部分

### 交互

- 多标签页并行打开多个文档；单实例运行（再次双击文件在已有窗口新建标签页）
- 鼠标滚轮缩放、适应窗口、自定义缩放；`Ctrl + 滚轮` 以光标为锚点缩放
- 文本选择与复制；手型 / 选择两种交互模式
- **批注** —— 画笔、荧光笔、橡皮、8 色调色板、撤销、清除本页 / 清除全部；浮动工具栏可拖动并停靠
- **放映** —— PPT 式全屏放映（独立子进程，Esc 退出），批注在放映中可见
- 触屏与笔触支持：单指拖拽平移、双指捏合缩放、手写笔书写

### 界面

- **Windows 原生观感**：控件全部使用系统原生绘制（`QWindows11Style`），
  仅滚动条单独定制（去掉经典 Win32 的方块箭头）
- **Acrylic 模糊透明背景**：可按需开关；「视觉效果」分组可分别控制
  *全局 / 放映 / 查看视图* 三处模糊透明
- 浅色 / 深色主题自适应；F11 全屏时自动禁用模糊透明（可配置）
- 崩溃 / 错误报告可导出 HTML，含**完整调用栈、局部变量快照、运行时上下文与崩溃前日志**

---

## 系统要求

| 项 | 要求 |
|---|---|
| 操作系统 | **Windows 11 25H2（build 26200）及以上**，仅 64 位（x64 / ARM64） |
| 内存 | 4 GB 以上 |
| 磁盘 | 安装后约 300 MB |

> Windows 7 / 8.1 兼容版（PyQt5）已于 1.2.0 停止维护，不再分发。

---

## 安装

从 [Releases](https://github.com/OuyangQiuliHub-CN/Lake-View/releases) 下载：

- **Release** —— `Lake View_<版本>_<构建日>.exe`（正式版）
- **Beta** —— 安装包文件名带 `-Beta` 后缀（测试版，含新功能，可能有未知问题）

安装程序**不注册任何文件关联**。如需用本程序打开某类文件，请在
「Windows 设置 → 应用 → 默认应用」中选择，或在应用内「设置 → 系统」页点直达按钮。

---

## 界面语言与语言包

支持 **简体中文 / 繁體中文 / English (US) / English (UK)**，全部以 `.lag` 语言包形式分发。

- **切换**：设置 → 通用 → 语言包 → 选中后**重启程序**生效
- **安装**：
  - 设置 → 通用 →「从文件导入…」选择 `.lag`
  - 或者**直接双击 `.lag`** —— 弹出「Lake View 扩展包安装器」，阅读许可条款并勾选同意后安装
  - 设置 → 更新 →「检查语言包更新」从
    [Lake-View-LangPacks](https://github.com/OuyangQiuliHub-CN/Lake-View-LangPacks) 在线获取
- **安装后**会收到一条 Windows 通知，询问是否立即切换到该语言
- **卸载**：用户语言包可随时卸载；**内置简体中文不可卸载**（保证至少保留一个语言）
- **自己翻译**：`.lag` 是纯文本 ZIP（`manifest.json` + `lang.json` + `EULA.txt`），
  key 是简体中文原文，**不需要改代码**。格式细节见
  [`docs/语言包格式.md`](docs/语言包格式.md)

> 语言包与主程序**分开更新**：改一处译法只需发布语言包仓库，不必重新下载 166 MB 的安装包。

---

## 从源码构建

```bash
git clone https://github.com/OuyangQiuliHub-CN/Lake-View.git
cd Lake-View

python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt          # 运行时依赖
pip install -r requirements-dev.txt      # 构建期依赖（PyInstaller 等）
```

### 运行

```bash
python viewer.py                    # 启动
python viewer.py "D:\docs\a.pdf"    # 直接打开文件
```

### 测试

```bash
# 无显示器环境（CI / SSH）先设 QT_QPA_PLATFORM=offscreen
for f in qa_*.py; do python "$f" || echo "FAIL: $f"; done
```

> 回归套件（`qa_*.py`）未随仓库分发，仅作者本地保留；上面命令在克隆的仓库里会找不到文件。

### 打包

```bash
python build.py --no-installer   # 只产出 dist/view-M/view.exe
python build.py                  # 完整产出安装包 setup/release/Lake View_*.exe
```

正式发布**必须**使用 `lake_view.spec`（`LakeView.spec` 是 onefile 备用配置，缺 fitz
hiddenimport 与图标）。构建前需清理全部旧产物与缓存（`build.py` 内部已处理，
或手动把 `dist/` `build/` 移入 `build_trash/`）。

发布流程详见 [`docs/发布前流程.md`](docs/发布前流程.md)。

---

## 项目结构

```
Lake-View/
├── viewer.py                # 主入口（单实例判定 + 命令行参数 + --thumbnail-worker 路由）
├── build.py                 # 一键构建（清理 → PyInstaller → 安装包）
├── lake_view.spec           # PyInstaller 打包配置（正式发布用）
├── LakeViewInstaller.iss    # Inno Setup 安装脚本
├── version_info.py          # Windows 版本资源
├── requirements.txt         # 运行时依赖（已锁定版本）
├── requirements-dev.txt     # 构建期依赖
├── gui/                     # 图形界面
│   ├── lake_view.py         # 主窗口
│   ├── _qt_compat.py        # Qt 绑定统一抽象层（PySide6 / PyQt6 双兼容）
│   ├── app_style.py         # 原生观感 + Fusion 滚动条（QProxyStyle）
│   ├── mica_backdrop.py     # DWM 云母 / Acrylic 材质
│   ├── pdf_renderer.py      # PDF 渲染与文本选择
│   ├── image_renderer.py    # 图片 / 动图 / 实况照片
│   ├── markdown_renderer.py # Markdown / TXT 渲染
│   ├── html_renderer.py     # HTML / MHTML 渲染
│   ├── annotation.py        # 批注层与浮动工具栏
│   ├── slideshow.py         # 全屏放映
│   ├── start_page.py        # 开始页
│   ├── settings_dialog.py   # 设置对话框
│   ├── thumbnail_service.py # 缩略图进程间服务
│   └── crash_dialog.py      # 崩溃 / 错误报告对话框
├── utils/                   # 工具模块
│   ├── version.py           # 版本与构建号
│   ├── config.py            # 配置读写
│   ├── file_association.py  # 文件关联（HKCU）
│   ├── single_instance.py   # 单实例锁 + IPC
│   ├── thumbnail_worker.py  # 缩略图子进程
│   ├── gpu_caps.py          # 显卡能力探测（带缓存）
│   ├── image_decode.py      # HEIC / 图片解码
│   ├── crash_report.py      # 崩溃报告收集与渲染
│   ├── auto_update.py       # 自动更新（Release / Beta 双通道 + 代理）
│   ├── boot_log.py          # 程序日志
│   └── qt_safe.py           # Qt 对象生命周期安全工具
├── qa_*.py                  # 回归测试套件
├── docs/                    # 发布流程、合规报告等文档
├── native/                  # Rust 原生扩展试点（已暂停，代码保留）
└── tests/                   # 测试替身（如内存假 winreg）
```

---

## 许可

本项目采用 **GNU Affero General Public License v3 or later**（AGPL-3.0-or-later），
详见 [`LICENSE`](LICENSE)。

> **为什么是 AGPL**：本项目依赖 PyMuPDF（AGPL-3.0）。由于 **AGPL-3.0 与 GPL-3.0
> 互不兼容**，Qt 绑定选用 Qt 官方的 **PySide6**（LGPL-3.0）而非 PyQt6（GPL-3.0-only），
> 以保证整个作品能在单一 copyleft 许可下合规分发。
>
> 完整的第三方组件清单、版本与许可，见 [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md)，
> 该文件随安装包一同分发。

---

## 更新日志

见 Release 页。

---

## 参与贡献

这是我的第一个完整项目，很高兴与大家一起把它打磨得更好。

- 报告 Bug：附上版本号、系统版本与复现步骤
- 提建议：功能、交互、视觉都欢迎
- 提交代码：请先阅读 `LICENSE` 与 `CONTRIBUTING` 约定（提交即表示同意以 AGPL-3.0 授权）

## 我的联系方式

ouyang_developer2018@outlook.com
