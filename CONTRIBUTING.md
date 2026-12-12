# 参与贡献

感谢你关注 Lake View。欢迎提交问题报告、改进建议与代码。

## 报告问题

请尽量提供可复现的信息，缺少这些会让排查成本成倍增加：

- **程序版本**（关于页可见）与安装方式（安装包 / 源码运行）
- **Windows 版本**（`winver` 里的 build 号）
- **显示缩放比例**（设置 > 显示 > 缩放，例如 125%）
- **复现步骤**：打开什么类型的文件、点了什么、期望看到什么、实际看到什么
- **截图或日志**：日志位于 `%USERPROFILE%\.lake_view\logs\lakeview.log`

如果问题是「功能不生效」而非崩溃，请附截图——很多视觉相关问题（材质、滚动条、
透明度）只能从截图判断。

## 开发环境

```
Python 3.10+（推荐 3.14）
Qt 绑定：PySide6 6.12.x（LGPL-3.0）
PDF 引擎：PyMuPDF（AGPL-3.0）
```

搭建：

```bash
pip install -r requirements.txt      # 运行时依赖
pip install -r requirements-dev.txt  # 构建期依赖（PyInstaller 等）
```

> **Qt 绑定说明**：项目以 AGPL-3.0-or-later 发布，依赖的 PyMuPDF 也是 AGPL-3.0。
> **AGPL-3.0 与 GPL-3.0 互不兼容**，因此 Qt 绑定必须使用 Qt 官方的
> **PySide6（LGPL-3.0）**，而不能用 PyQt6（GPL-3.0-only）。
> 代码里通过 `gui/_qt_compat.py` 与 `utils/qt_binding.py` 做绑定抽象，
> 保持 PyQt5 回退能力（仅用于已冻结的 Win7 遗留分支）。

## 代码约定

- **Qt 绑定抽象**：业务代码只写 `from gui._qt_compat import ...`，
  不要直接 `import PySide6`。需要惰性导入重型模块时用
  `utils.qt_binding.qt_module("WebEngineWidgets")` 这类入口。
- **信号名**：沿用 `pyqtSignal` 风格（由兼容层提供别名），与 PySide6 的
  `Signal` 同源，两种绑定下都能跑。
- **注册表**：任何写注册表的操作都必须可回滚，并且**不得静默抢占默认关联**。
- **注释写「为什么」**：涉及平台差异、Qt 行为陷阱、时序要求的地方，
  请把踩过的坑写进注释 —— 这类知识比代码本身更容易丢失。

## 测试

项目根目录的 `qa_*.py` 是回归套件，每个都是独立可执行脚本：

```bash
# 无头环境（CI / 无显示器）
export QT_QPA_PLATFORM=offscreen
python qa_deleted_widget_guard_tests.py
```

约定：

- 文件名以 `qa_` 前缀，**退出码 0 = 全部通过**；
- 断言失败要打印实际值，不要只打印 "failed"；
- 修 Bug 时优先补一条能锁住该 Bug 的断言。

提交前请至少跑一遍与你改动相关的套件。

## 构建

```bash
python build.py --no-installer   # 只产出 dist/view-M/view.exe
python build.py                  # 完整产出安装包 setup/release/Lake View_*.exe
```

构建前会清理旧产物；被清理的内容会移入 `build_trash/`（不删除，便于回查）。

## 提交代码

- 一个提交只做一件事，提交信息用中文描述**改了什么、为什么改**；
- 涉及视觉/平台行为的变化，请附截图或真机验证结论；
- **不要提交**构建产物（`dist/`、`build/`）、日志（`*.log`）、
  一次性探针（`_qa*.py`）——这些已在 `.gitignore` 中排除。

## 许可

本项目以 **GNU Affero General Public License v3.0 or later** 发布。
**提交代码即表示你同意以同一许可授权你的贡献**（见 `LICENSE`）。

第三方组件的许可信息见 `THIRD-PARTY-NOTICES.md`。
