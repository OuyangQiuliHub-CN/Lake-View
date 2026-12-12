# 第三方组件声明（THIRD-PARTY NOTICES）

Lake View 1.5.0（build20261212102820）使用以下第三方开源组件。
本文件随安装包一同分发至安装目录。

> **本项目自身许可：GNU Affero General Public License v3 or later（见 LICENSE）。**
>
> **⚠️ 发布阻塞项**：本代码库的 Qt 绑定正在从 PyQt6（GPL-3.0-only）迁移到
> **PySide6（LGPL-3.0）**。原因：AGPL-3.0 与 GPL-3.0 **互不兼容**，PyQt6 与
> PyMuPDF（AGPL-3.0）并存时无法用单一开源许可合规分发。PySide6 是 LGPL-3.0，
> AGPL-3.0 项目可合法链接使用。**迁移完成前构建的二进制仅供内部测试，
> 不得作为正式版分发。**

---

## 运行时依赖

### PySide6（Qt for Python 官方绑定）— 6.12.0
- **许可**：LGPL-3.0（另提供 Qt 商业许可）
- **版权**：Copyright (c) The Qt Company Ltd. 及贡献者
- **主页**：https://www.qt.io/qt-for-python
- **说明**：**LGPLv3 可被 AGPLv3 项目合法链接使用**，故与本项目许可自洽。
  ⚠️ LGPL 合规要点：须允许用户替换 Qt 库。官方 wheel 提供 relinking 机制；
  PyInstaller 打包后用户无法直接替换，需在安装向导中说明。

### PySide6-Essentials / PySide6-Addons（Qt 本体）— 6.12.x
- **许可**：LGPL-3.0（另提供商业许可）
- **版权**：The Qt Company Ltd. 及贡献者
- **主页**：https://www.qt.io/licensing

### shiboken6 — 6.x（PySide6 的绑定生成器）
- **许可**：LGPL-3.0
- **主页**：https://github.com/pyside/pyside-setup

### PyMuPDF — 1.28.2
- **许可**：**AGPL-3.0**，**或** Artifex Commercial License
- **版权**：Copyright (c) Artifex Software Inc.
- **主页**：https://mupdf.com/licensing/ · https://pymupdf.io/licensing/
- **说明**：PDF 解析与渲染核心。**与本项目同为 AGPL-3.0**，许可自洽。
  分发二进制时须随包提供本项目完整源码（AGPL 第 6 条）。

### libheif — 1.23.7（由 pillow-heif 带入的动态库）
- **许可**：LGPL-2.1-or-later
- **版权**：Copyright (c) 2015-2023 struktur AG 及贡献者
- **主页**：https://github.com/strukturag/libheif

### pillow — 13.0.0
- **许可**：MIT-CMU（HPND 风格）
- **版权**：Copyright (c) 2010 by Jeffrey A. Clark and contributors
- **主页**：https://github.com/python-pillow/Pillow

### pillow-heif — 1.9.0
- **许可**：BSD-3-Clause
- **版权**：Copyright (c) 2024-2025 by Mat (mathiascode) 与贡献者
- **主页**：https://github.com/bigcat88/pillow_heif

### pywin32 — 312
- **许可**：PSF 风格（Python Software Foundation License）
- **版权**：Copyright (c) Mark Hammond 及贡献者
- **主页**：https://github.com/mhammond/pywin32

### charset-normalizer — 3.4.7
- **许可**：MIT
- **版权**：Copyright (c) 2019 Tanel Hõrmä
- **主页**：https://github.com/jawah/charset_normalizer

### WebEngine（Chromium）— 随 PySide6-Addons 附带
- **许可**：BSD-3-Clause（Chromium 本体），另含大量第三方组件
- **版权**：The Chromium Authors 及各第三方组件作者
- **说明**：HTML / MHTML 网页渲染所需。Chromium 的第三方声明随其二进制分发。

---

## 构建期依赖（不随产品分发）

### PyInstaller — 6.22.3
- **许可**：GPL-2.0-or-later **+ Bootloader 例外**
  （`a special exception which allows to use PyInstaller to build and
  distribute non-free programs (including commercial ones)`）
- **版权**：Copyright (c) Copyright 2005-2023 George B. et al.
- **主页**：https://pyinstaller.org/
- **说明**：**该例外明确允许用 PyInstaller 打包并分发专有（闭源）程序**，
  因此本项目使用它不产生 GPL 义务。

### Rust 工具链（仅在构建 Rust 扩展时使用，当前试点已暂停）
- **许可**：MIT / Apache-2.0 双许可（rustc、cargo）；PyO3 同为 MIT / Apache-2.0
- **主页**：https://www.rust-lang.org/ · https://github.com/PyO3/maturin

### Inno Setup 6（安装包编译器）
- **许可**：Inno Setup 专有许可（可免费用于非商业用途）
- **主页**：https://jrsoftware.org/isinfo.php

---

## 项目自有资源

- **应用图标**（`view_icon.ico` / `utils/embedded_icons.py` 内嵌 base64）：
  本项目自有资源，经 `tools/remove_white_bg.py` 处理（去除白色背景）。
- **界面图标**：来源为 Qt 标准图标集或本项目绘制，详见 `utils/embedded_icons.py` 内注释。

---

## 完整许可证文本

各组件的许可证全文随对应 Python 包的 `dist-info/licenses/` 目录分发，
亦可在下列位置取得：

- PySide6 / shiboken6：`site-packages/pyside6-*/licenses/`、`shiboken6-*/licenses/`
- PyMuPDF：`site-packages/pymupdf-*/COPYING`
- pillow：`site-packages/pillow-*/licenses/`
- pillow-heif：`site-packages/pillow_heif-*/licenses/`
- PyInstaller：`site-packages/pyinstaller-*/licenses/`
- **本项目自身**：AGPL-3.0 官方全文 —— 见 `LICENSE`，或
  `https://www.gnu.org/licenses/agpl-3.0.txt`
