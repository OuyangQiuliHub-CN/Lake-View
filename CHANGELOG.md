# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.8.4] - 2026-12-13

修复已知问题，提升用户体验。

- 修复安装时后台更新服务未注册：`sc create` 的 `binPath=` 需把「exe + 参数」包在同一引号内

## [1.8.3] - 2026-12-13

修复已知问题，提升用户体验。

## [1.8.2] - 2026-12-13

### 新增

- **`.lkp` 独立更新包**（Lake 更新安装包）：ZIP + `manifest.json`（`format: lakeview-update`）
  - 双击 `.lkp` 弹「Lake View 更新包安装器」：目标版本 / 构建号 / 更新类型 / 从当前版本升级 / 更新日志 / EULA 同意
  - 校验 6 条（含**路径穿越拦截**、逐文件 sha256、版本必须更高）；全部通过才落 `pending_update`，**任一不符一个字节不写**
  - 安装后提示「程序退出后应用」，可「立即重启应用」（先由独立更新器替换载荷再拉起）
  - 命名：补丁 `KB<年份><发布日><类型>.lkp`（功能 1 / 质量 5 / 安全 4）；**年度更新无 KB 前缀**（`27H1.lkp`）
  - 补丁索引 `patches/index.xml`（随仓库分发，固定 raw 地址）
- **`Lvus` 后台更新服务**：`Lake View Update Service`，自动启动
  - `ctypes` 直接实现 `StartServiceCtrlDispatcherW`（零新依赖），无 Qt、无单实例
  - 每 6 小时（可配）检查补丁索引 → 下载到 `%ProgramData%\LakeView\downloads\` → 写 `ready.json`
  - 日志 `%ProgramData%\LakeView\service.log`（1 MB × 3 滚动）
  - 安装器自动 `sc create/description/start`，卸载时 `sc stop/delete`

### 变更

- 版本号 **1.8.2**（副 tag **26H12**（2026 年 12 月））
- 主程序启动时清理已应用的 `pending_update`（避免反复提示有更新）

## [1.8.1] - 2026-12-13

### 新增

- **`.lag` 语言包扩展系统**（ZIP：`manifest.json` + `lang.json` + `EULA.txt`）
  - 设置 → 通用 → 语言包：**导入 / 卸载**；内置简体中文不可卸载（保证至少保留一个）
  - **`.lag` 文件关联**：双击弹「Lake View 扩展包安装器」（EULA 全文 + 同意勾选，未勾选不能安装）
  - 程序已运行时双击 `.lag` 走单实例转发，同样弹安装器，不会静默退出
  - 校验 7 条（格式 / 版本 / BCP-47 代码 / 词条非空 / 单条长度 / 词条数 / 体积），安装时重新校验、原子写入
- **安装后现代 Windows 通知（Toast）**：用**新装语言包自己的语言**询问是否立即切换
  「应用 / 稍后」两个按钮 + 提醒图标；点「应用」写配置并可直接重启生效
- **语言包独立仓库** [`Lake-View-LangPacks`](https://github.com/OuyangQiuliHub-CN/Lake-View-LangPacks)：
  改译法、加语言只动那个仓库，不必重发 166 MB 主程序
  - 设置 → 更新 →「检查语言包更新」拉索引 → 比对版本 → 下载校验 sha256/size → 走同一安装器
  - 与程序差异更新是两条独立链路（`install_manifest.json` 含 `.lag`，程序更新只下变化的那几个）
- **语言代码改 BCP-47**：`zh-CN` / `zh-TW` / `en-US` / `en-GB`（美式与英式分开），
  旧 `zh_CN` / `en` 自动归一化；文件名大小写不敏感

### 变更

- **语言包外置为 `.lag` 格式**，随安装包分发，也可从独立仓库在线获取
  - 查找顺序：`~/.lake_view/langs` → 安装目录 `_internal/langs` → 源码 `langs/`
  - 用户可直接编辑 JSON 改译法，无需重新打包；坏文件自动跳过、退回内置表
- **英文全量覆盖**：213 条（AST 精确提取的 178 条用户可见文本已 100% 有译文）
  - 覆盖范围从「控件构造文本」扩展到状态栏、消息框、提示、关于页 HTML、多行整段说明
- 繁体中文 153 条（自动转换 + 术语覆盖）

## [1.8.0] - 2026-12-13

### 新增

- **界面多语言**：简体中文 / 繁體中文 / English。设置 → 通用 →「界面语言」切换，重启生效
  - 实现方式：词典 + 控件树遍历（`utils/i18n.py`），无需改动 1200+ 处硬编码文本
  - 繁中全量 827 条（自动转换 + 术语覆盖）；英文 139 条核心 UI（菜单/按钮/标签/设置项）
- **安装器多语言**：简体中文 / 繁體中文 / English，按系统界面语言自动选择
- **差异更新基线**：构建时生成 `install_manifest.json`，随安装包分发，供逐文件 sha256 比对

### 变更

- 版本号升至 **1.8.0**

### 修复

- 安装器 `[Languages]` 原先声明名为 `chinese` 却指向**英文**语言文件，向导骨架一直是英文
- 联系邮箱统一为 `ouyang_developer2018@outlook.com`（原先 3 处误写为 `qyangqiulihub@`）

## [1.7.0] - 2026-12-12 — 首个正式发布版

> 本版是 Lake View 的**第一个正式发布版**，采用 **Release / Beta 双通道**滚动发布。

### Added
- **Release / Beta 双通道发布**：安装包区分正式版与 Beta 测试版（文件名带 `-Beta` 后缀），
  设置页与更新检查可选择所在通道
- **自动更新检查**（全新实现，`utils/auto_update.py`）：查询 GitHub Releases，
  按 Release / Beta 通道分别比对版本；支持 **HTTP/HTTPS 代理**与系统代理回退
- **差异化更新**（`utils/updater.py`）：服务端提供逐文件 sha256 清单，
  客户端只下载**变化的文件**而非整包；支持断点续传、sha256 校验、失败文件单独重试
- **一键更新**：后台静默下载 → 应用内提示 → 主进程退出 → 独立更新器进程替换文件 → 拉起新版本
  （用 `view.exe --apply-update` 自举为更新器，绕开 Windows「运行中 exe 被锁」的死结）
- **设置页「视觉效果」分组**：全局模糊透明 / 放映背景模糊透明 / 查看视图背景模糊透明 三个独立开关
- **查看菜单新增「查看视图背景模糊透明」**选项
- **崩溃报告大幅增强**（`utils/crash_report.py`）：完整调用栈（打包后无源码也能逐帧定位）、
  异常链、顶层帧局部变量快照、运行时上下文、**崩溃前最近的程序日志尾部**
- **批注笔形光标**：批注模式（画笔 / 荧光笔）下使用自绘的笔形光标，落笔点为笔尖
- **批注浮动工具栏可拖动**：可自由拖动，拖到顶部区域自动吸附停靠到标签页栏下方
- **版本控制**：项目纳入 git 管理（此前无版本控制）
- `LICENSE`（AGPL-3.0-or-later）与 `THIRD-PARTY-NOTICES.md`，随安装包分发

### Changed
- **Qt 绑定由 PyQt6 迁移到 PySide6**（6.12.0）：因 **AGPL-3.0 与 GPL-3.0 互不兼容**，
  且项目依赖 PyMuPDF（AGPL-3.0），PyQt6（GPL-3.0-only）与之一并存即无法用单一
  copyleft 许可合规分发。PySide6 为 LGPL-3.0，可被 AGPL-3.0 作品合法链接。
  迁移只涉及绑定导入方式与少量 API 差异，业务逻辑不变
- **控件观感回到 Windows 原生**（1.6.0 期间的 Fusion 全局风格被否）：改用 `QProxyStyle`
  —— 底风格为系统原生（`QWindows11Style`），**仅滚动条**委托 Fusion 绘制，
  从而去掉经典 Win32 滚动条的方块箭头，同时保持 1.5.0 的原生控件观感
- **滚动条轨道不再绘制灰色 groove**（Fusion 默认会画不透明灰底，与内容形成割裂色带），
  轨道透明融入背景
- 设置对话框**不可再用鼠标拖动改变大小**；移除分组框的灰色背景框；移除多余描述文字
- 设置对话框自身支持模糊透明效果
- **移除「文件 > 关于」菜单项**（版本与许可信息迁移到安装向导与 `THIRD-PARTY-NOTICES.md`）
- 「全屏模式下禁用模糊透明效果」语义修正为 **F11 全屏**（原误按窗口最大化实现）
- 依赖声明对齐构建解释器实际版本，并补列此前遗漏的 `PyQt6-WebEngine` 与 `pillow-heif`；
  构建期依赖拆到 `requirements-dev.txt`

### Fixed
- **修复启动黑帧**：启动时先 Mica → 再黑一下 → 才是透明模糊。根因是 GPU 探测约 170ms
  完成，而启动画面要显示到首屏就绪（最长 2.5s），期间 `_apply_mica_after_show()` 写 DWM
  属性触发 `winId()` **强制创建原生窗口**，打断「启动画面 → 主窗口」过渡。
  改为窗口未真正显示时（`windowHandle()` 为 None）只准备表面，等 `showEvent` 再挂 DWM
- **修复 Acrylic 被自己覆盖回 Mica**（用户二次反馈"依旧没效果"的真因）：`gui/lake_view.py`
  有**两处** `MicaBackdrop.apply()`，主题刷新那处是无参调用、用默认 2(Mica) 覆盖回材质。
  修法两层：调用点显式传材质类型 + `apply()` 无参时**沿用实例上次材质**
- **修复材质挂载与 GPU 探测解耦**：材质判定不再依赖 `caps.mica_ok`
  （`dx12_ok` 与 DWM 材质无关），探测失败不再把已挂好的材质关掉
- **修复打开图片必崩** `RuntimeError: wrapped C/C++ object of type QLabel has been deleted`
- **修复 EcoQoS 从未生效**：`IdleEcoController` 不是 `QObject` 子类，
  `installEventFilter` 抛 `TypeError`（每次启动刷屏）
- **修复设置页打开总是朝下**：显式按父窗口中心定位并夹取到屏幕可视区内
  （延后一拍定位，避免 `QDialog::adjustPosition()` 期间 `frameGeometry` 未稳导致 29px 偏移）
- **修复「Windows 设置 > 默认应用」看不到 Lake View**：补注册 `ActivatableClasses`
  可激活应用（此前只注册了任务栏分组用的旧式 AUMID）
- 修复 `import fitz` 向 stdout 打印弃用警告（会污染缩略图 worker 的 JSON 协议通道）
- 修复批注浮动工具栏边缘锯齿（QSS 半透明圆角无抗锯齿，改为 `paintEvent` 自绘）

### 1.7.0 发布前收尾（同日）

- **Qt 绑定迁移：PyQt6 → PySide6**（`utils/qt_binding.py` 新增绑定选择层）
  - 合规原因：PyQt6 是 GPL-3.0-only，与 PyMuPDF 的 AGPL-3.0 **互不兼容**；
    PySide6 是 LGPL-3.0，AGPLv3 项目可合法链接。打包产物**只含 PySide6**，
    并在构建期校验「不得出现 PyQt6/PyQt5」
  - 保留 PyQt5 回退分支（已冻结的 Win7 遗留版）
  - `pyqtSignal` 等别名由兼容层导出，13 个文件、40+ 处信号定义无需改动
- **修复 DWM 材质「写入成功却不渲染」**：`DwmExtendFrameIntoClientArea` 必须在
  `DwmSetWindowAttribute(38, SYSTEMBACKDROP)` **之前**调用。顺序反了时两个调用
  都返回 `0x00000000`、`backdrop_readback` 也读到 3，但画面完全无模糊 —— 极难察觉
- **修复打包版打开图片时主视图区全黑**：`QScrollArea.setViewport()` 会删除旧视口，
  而 `setWidget()` 把滚动控件 reparent 到视口之下 → 换视口时 `QLabel` 被连带销毁。
  CPU 回退路径同样调 `setViewport()`，所以「关掉 GPU 加速」也救不回来
- **修复滚动条仍是旧样式**：Qt 6 已移除 `PE_ScrollBarGroove`，轨道底改由
  `CE_ScrollBarAddPage/SubPage` 绘制；且只委托绘制不够，`PM_ScrollBarExtent`
  必须一并改用 Fusion 的值，否则滑块仍是原生尺寸
- **修复视图区背景变黑**：`setPalette(QPalette())` 的默认调色板所有角色都是黑色；
  且「视图背景透明」在没有 alpha 表面兜底时会显示为纯黑
- **窗口尺寸按 Qt 官方 High-DPI 口径计算**：一律用逻辑像素，尺寸取
  `min(设计值, availableGeometry() - 边框)`，最小尺寸也不得超出可用区
  （本机可用区 1536×816，原 `min 940×700` + 设计高 860 会把窗口顶出屏幕）
- **窗口首次显示按可用区居中**（Qt 默认按整屏放置，任务栏占底部导致视觉偏下）
- **菜单栏/标签栏不再透出桌面**：本环境 `baseStyle` 是 `QCommonStyle`，
  它不绘制 QMenuBar/QTabBar 背景，改用控件级 QSS 补齐并加悬停/按下反馈
- **重画应用图标**：多尺寸分级绘制（16–32 用简化版保证清晰，40+ 用精细版），
  并提供 `tools/draw_app_icon.py`、`tools/remove_bg_by_seed.py` 两个工具
- **安装器不再注册默认打开方式**：`.pdf/.md/.txt/.html/.htm` 的默认值写入全部停用，
  默认应用交由用户在「Windows 设置 > 默认应用」选择（程序内保留直达入口）
- **设置页恢复系统默认窗口样式**（不申请 alpha 表面、不挂 DWM 材质、不设样式表）
- 新增 `CONTRIBUTING.md`；`LICENSE` 由占位文本替换为 **AGPL-3.0 全文**
- 修复 `build.py` 的产物清理在文件被占用时会 fallback 到 `shutil.rmtree`
  （批量删除会被安全策略拦截），改为纯 `os.rename`

## [1.6.0] - 2026-12-11 — 未公开发布（内部迭代）

### Added
- 设置页新增「启用模糊透明效果」「在全屏模式下禁用模糊透明效果」开关
- 缩略图渲染独立为子进程（`view.exe --thumbnail-worker`），主进程崩溃不影响缩略图
- 裸机原生扩展（Rust）试点：纯算法 + PNG 编码下沉，`cargo check` 类型/借用检查通过

### Changed
- 材质由 Mica 改为 Acrylic（`_BACKDROP_TYPE=3`）；薄纱 alpha 120→70、侧栏 110→64

### Fixed
- 修复云母「从未生效」：`_set_attr` 用 `hasattr(value,"_obj")` 判断指针，
  `ctypes.c_int` 没有该属性 → 每次抛 `ArgumentError` 被吞
- 修复 `WA_TranslucentBackground` 设置时机（必须在 `show()` 之前）

## [1.5.0] - 2026-12-11 — 未公开发布（内部迭代）

### Added
- **HEIF / HEIC 查看**：`pillow_heif` 解码，`.heic/.heif` 纳入文件关联目录
- **动图播放**：GIF / 动态 WebP / APNG 走 QMovie（显式 `start()`，否则静止首帧）
- **iPhone 实况照片**：HEIC + 同名 MOV → QMediaPlayer 播放动态部分
- 崩溃窗口「重新启动程序」修复（冻结时剥离 `sys.argv[0]` + `--relaunch-wait <pid>`）

### Fixed
- 修复 `RuntimeError: wrapped C/C++ object ... has been deleted`（`qt_safe.defer` + `sip.isdeleted` 守卫）
- 移除 `lakeview://` 自定义协议
- 修复图标绑定错误

## [1.4.0] - 2026-10-20 — 未公开发布（内部迭代）

### Added
- 安装包按通道发布（正式 / 测试），文件关联按 4 组 ProgID 收敛
- 升级安装流程：注册表探测旧安装路径 → 静默卸载 → 复用目录

### Fixed
- 修复 Inno Setup 卸载后残留空壳注册表键（`HKCR` 合并视图只删得到部分层，改显式按 HKLM 删）
- 修复任务栏图标在部分 Windows 构建上不刷新（改用独立 `.ico` + `SHChangeNotify`）

## [1.3.0] - 2026-11-28

### Added
- 初始版本发布

- 支持 PDF 文件预览
- 现代化 UI 界面
- 单实例运行支持
- 触屏与笔触（手写笔）支持：单指拖拽平移、双指捏合缩放（锚定手势焦点并同步平移）、手写笔按下拖拽平移/框选文本、笔尖悬停显示精确光标（橡皮擦笔尖单独光标）。触屏/笔触与鼠标/滚轮交互互不干扰。**仅 M 版（PyQt6 / Win10+）提供**，已用 `QT_VERSION == 6` 守卫，冻结的 C 版（PyQt5）不激活此特性。
- Markdown 文档查看：新增 `.md` 文件打开与渲染（基于 `QTextBrowser` 的 `setMarkdown`，零额外依赖）。复用主窗口统一渲染器接口（鸭子类型），支持滚轮/按钮/自定义缩放、阅读位置保持、UTF-8/GBK 编码容错；单页流动文档，故禁用翻页类菜单与放映、保存为图片。**仅 M 版（PyQt6）迭代**，C 版冻结不纳入。
- 打开文件对话框：文件类型下拉移除「所有文件 (*.*)」，改为「受支持的所有文件 (*.pdf *.md)」作为默认项，仅筛选 PDF 与 Markdown（`*.pdf` / `*.md`）；Windows 原生对话框下非 PDF/MD 文件被隐藏，仅保留文件夹用于导航。
- TXT 纯文本文档支持：新增 `TextRenderer`（复用文本渲染器接口，`setPlainText` 原样显示，不解析 Markdown），入口守门、打开对话框、同文件夹导航、开始页缩略图图标与文件关联目录同步加入 `.txt`。
- 安装向导按 4 组列出可选文件关联（PDF / MD / TXT / HTML-MHTML）：PDF 与 Markdown **默认勾选**，TXT 与网页默认不勾选，图片类型不出现在列表里；新增 `Lake View.Text` / `Lake View.Web` 分组 ProgID 与 `txt_icon.ico` / `web_icon.ico`。
- `lakeview://` 协议默认注册（HKCU），并在「应用 > 默认应用」中登记 AUMID 与程序描述；设置页新增直达 Windows 默认应用开关页的按钮。

### Changed
- C 版（Win7 兼容版 / PyQt5）冻结：仅随「一体安装包」分发，**不再进行任何更新、迭代或维护**（1.2.0 为最终版本）。除非特别声明，新功能 / 迭代默认仅针对 **M 版（PyQt6 / Win10+）**；C 版构建能力保留（`python build.py --tag C`），但默认构建仅产出 M 版。
- 放弃对 32 位（x86）Windows 操作系统的支持；仅支持 64 位（x64 / ARM64）。M（Win10+）与 C（Win7–8.1）两种风味均为 64 位构建，32 位系统安装会被安装程序拦截。
- 安装前系统校验新增两项：① 目标磁盘可用空间不足 300 MB 时拒绝安装；② 检测到 Lake View（view.exe）正在运行时提示先关闭再继续，避免文件被占用导致安装失败。
- 设置页「系统」页改为以**实际生效**的系统关联状态初始化勾选（`UserChoice` → `HKCU\Software\Classes\<ext>` → `HKCR`），不再依赖安装向导写下的值。说明：Windows「可打开网站的应用」页仅列出 MSIX 包注册的 AppURIHandler，传统 Win32 安装包无法加入，lakeview 链接开关改由「默认应用」页管理。
- **安装向导的文件关联收敛为 4 组**（用户 2026-11-29 决定）：`[Tasks]` 只保留 `assoc_pdf` / `assoc_md` / `assoc_txt` / `assoc_web` 四项——**PDF 与 MD 默认勾选**，TXT 与 HTML/MHTML 网页默认不勾选，其余 20 项（含全部图片类型）任务删除；`[Registry]` 只写这 7 个扩展名的默认值、4 个分组 ProgID（`Lake View.PDF/MD/Text/Web`）与 `OpenWithProgIDs`，**不再写 `Lake View.Image`、不写任何图片扩展名的默认值**；`ApplySelectedAssociations()` 保留但收敛为这 7 个扩展名（勾选则清 `UserChoice` 让 HKCR 生效，未勾选只撤销本产品 ProgID）。`Applications\view.exe`（含 `SupportedTypes` 全部 24 项，仅供「打开方式」枚举）、AUMID、`lakeview://` 协议、卸载信息与 `ChangesAssociations=yes` 保持不变。
- **文件关联以「安装勾选 + 设置页手动调整」为准**：设置「系统」页只列出 7 个非图片类型（`.pdf/.txt/.md/.html/.htm/.xhtml/.mhtml`），**图片文件不出现在勾选列表、也不会被注册为默认打开方式**（界面新增说明：需要时可在资源管理器「打开方式」中选择）；配置里没有记录时按默认勾选 PDF / MD（与安装向导默认一致）。
- 按文档格式收敛功能可用性：「保存当前页为图片」「放映 / 放映设置」仅 PDF 可用（含入口函数二次守卫）；左侧栏仅 PDF（页码缩略图）与图片（同文件夹图片）可用，Markdown / TXT / HTML 隐藏侧栏并置灰开关，不再做同文件夹文件列表。顺带修复空 QListWidget 布尔值为 False 导致 `_update_page_list` 提前返回、侧栏状态不更新的既有问题。
- 开始页「最近打开」改为左侧栏 `file:///` URL 链接列表：不显示任何图标或缩略图卡片，不再读取、生成或落盘任何最近文件缩略图（PDF 阅读页码缩略图与图片侧栏缩略图不受影响）；点击链接仍打开对应文件。

### Deprecated

### Removed
- 早期非 PDF 解析能力清理（项目定位调整为纯 PDF 查看器）

### Fixed
- 修复打开 `.md` 文档时崩溃（`QTextEdit` 没有 `setOpenLinks` / `anchorClicked`）：Markdown 渲染器改用 `QTextBrowser`（其子类，API 齐全）。
- 修复命令行 / 文件关联打开 `.md` 被入口守卫拒绝（`仅支持 .pdf`）：`viewer.py` 扩展名白名单扩展为 PDF 与 Markdown，错误信息同步更新。
- 修复打开文件误带同文件夹其它文件：删除旧「同文件夹文件列表」实现与点击打开哨兵，图片渲染器增加扩展名守卫，非图片路径不再触发目录扫描。
- 修复 Markdown / TXT / HTML 出现侧栏：新增统一格式门控 `_page_list_allowed()`，侧栏显示、菜单开关、竖屏方向恢复、放映退出恢复均强制隐藏非 PDF/图片侧栏；补修 `_on_page_list_current_changed` / `_select_current_page_in_list` 中空 QListWidget 布尔判断坑。
- 修复安装向导文件关联未按用户勾选生效：移除对 PDF / MD 的强制重勾与 `checkedonce` 升级覆盖，并清除 Win10/11 的 HKCU `UserChoice` 残留。（后续按用户 2026-11-29 决定收敛为 4 组：PDF / MD 默认勾选，TXT / 网页可选，图片不注册默认关联；`lakeview://` 协议注册保持不变。）
- 修复 TXT 与图片文件图标缺失：应用内「系统」页改按类型写分组 ProgID（PDF/MD/TXT/Web/Image）及对应专属图标，不再把所有类型指向通用 `LakeView.Document`；新增 `image_icon.ico`、`web_icon.ico`，并按 PDF/MD 的折角文档风格重做 `txt_icon.ico`。安装脚本在 `Applications\view.exe\SupportedTypes` 注册全部 24 种扩展名，保证「打开方式」列表能列出本程序（安装期只写向导勾选的 4 组默认关联，图片不写任何默认关联）。
- 修复「用「打开方式 → Lake View」选定 TXT 后，TXT 图标依旧是应用通用图标」：根因是 Win10/11 的 `UserChoice` 优先级高于 `HKCU\Software\Classes\<ext>`，而此前只写后者、从不清理前者。现在 `FileExts\<ext>\UserChoice` 的 `ProgId` 会作为生效值参与判断，应用设置时按需生成受白名单约束的 `delete_key` 操作清理它（仅限 `FileExts\<ext>\UserChoice`，其它键一律拒绝）；删除后 Windows 回落到分组 ProgID `Lake View.Text`，TXT / 图片即可显示专属图标。
- 修复设置页「系统」页把已由本程序打开的扩展名显示为未勾选：初始勾选态与诊断改用**实际生效**的 ProgID（`UserChoice` → `HKCU\Software\Classes\<ext>` → `HKCR`），`read_own_associations()` 改为严格判定（仅分组 ProgID 算「已正确绑定」），用于发现「能打开但图标不对」的漂移态。
- 修复关联写入后 Explorer 仍显示旧图标：应用成功后与启动自愈后调用 `SHChangeNotify(SHCNE_ASSOCCHANGED | SHCNF_FLUSH)` 刷新外壳关联与图标缓存。
- 启动自愈 `repair_legacy_bindings()` 的触发条件扩展为「`UserChoice` ∈ {`Applications\view.exe`, `LakeView.Document`} **或** 生效 ProgID == `LakeView.Document`」：`.tga/.xpm/.tif/.svg` 这类旧版本留下的通用 ProgID 残留（本程序确实在打开、图标却是通用图标）也会在启动时自动升级为对应分组 ProgID 并清理 `UserChoice`；生效 ProgID 指向别家程序的扩展名一律不碰，找不到专属 ICO 则跳过，只在 HKCU 内写入。
- 修复安装向导「未勾选撤销」与「卸载清理」只清 HKCR、漏掉 HKCU 侧的问题：真实机器上应用内设置页 / 旧版本会把默认值写到 `HKCU\Software\Classes\<ext>`（优先级高于 HKCR），取消勾选后仍会继续生效（如残留 `HKCU\Software\Classes\.pdf = 'Lake View.PDF'`、`HKCU\Software\Classes\.tga = 'LakeView.Document'`）。现在 `ApplySelectedAssociations()` 的未勾选分支与卸载清理 `RemoveOwnAssociationValues()` 都对 **HKCR 与 HKCU 两侧逐值比对**：仅当默认值确属本产品（`Lake View.PDF/.MD/.Text/.Web/.Image` 或旧通用 `LakeView.Document`）才删除该**值**，并显式删除两侧 `OpenWithProgIDs` 下本产品的值；`<ext>` 键本身一律不删（可能含别家程序数据），`Applications\view.exe` 也绝不作默认值判定条件（它是 Windows 为「打开方式」生成的 app 级 ProgID）。
- 修复安装脚本 `assoc_pdf` 与其余三项不一致：补上 `Check: ShouldInstallM`（任务行 + 7 行 PDF `[Registry]`），使 4 组关联任务的写入条件完全对齐。
- 清理 `utils/file_association.py` 中 `repair_legacy_bindings()` 在 `return` 之后的死代码（重复的 12 行修复循环与 `SHChangeNotify` 调用），避免误读与维护风险。
- 修复 `apply_association_plan()` 的删除白名单与实际删除目标可能不一致：现在校验与删除统一使用归一化后的键路径（`/` → `\`、去掉首尾多余反斜杠），杜绝「校验通过 A、实际删 B」的错位。


### Security

### Changed in 1.3.0
- 版本号从 1.2.0 升级到 1.3.0；安装包文件名改为 `Lake View_<版本>.<构建号>.exe`（如 `Lake View_1.3.0.20260920.exe`），版本号与构建号用点号分隔，构建号不再被误读为版本号的一部分。

## [1.2.0] - 2026-09-17

### Added
- 将选定页（当前页）保存为图片（支持 PNG/JPEG，固定高分辨率输出）
- 应用内独立打印页：配置打印机 / 页码范围 / 份数 / 方向 / 彩色黑白，提交真实打印任务出纸

### Changed
- 菜单 放大 / 缩小 / 指定放大倍率 / 重置为适应窗口 恢复显示快捷键提示（内嵌 `\t` 文本 + `setShortcut` 双保险）
- 保存当前页为图片不再询问分辨率，固定以 1500 输出（渲染失败自动回退 500）
- 不再重复打开同一文件：若文件已在某标签页打开，直接切换到该标签页并将主窗口置顶 + 闪烁任务栏（`QApplication.alert`）
- 打印对话框重做：左侧选项 / 右侧逐页滚动预览；**打开时才渲染预览**，每页基础图缓存到临时文件，
  切换方向/颜色仅做内存变换不重渲染 PDF，关闭对话框时清理临时文件

### Fixed
- 修复 PyQt6 下打印提交因 `pageRect()` 必须传 `Unit` 参数而失败的兼容问题
- 修复打印设置页 `QPrinter.setOrientation` 在 PyQt6 已被移除导致的 `AttributeError`，
  改用 `setPageOrientation(QPageLayout.Orientation.*)`（PyQt5/6 双兼容）
- 修复 `QPrinter.setCopies` 在 PyQt5/6 均不存在导致的 `AttributeError`，改用 `setCopyCount`
- 打印预览与打印统一使用作用域枚举 `QImage.Format.Format_RGB888` / `Format_Grayscale8`（两版均支持）

