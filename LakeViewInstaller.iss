; Lake View 安装程序
; 版本: 1.5.0
#define MyAppName "Lake View"
#define MyAppVersion "1.8.2"
#define MyAppMajorCode "26H12"
#define MyAppBuild "20261212"
; 单安装包：仅安装 M 版（正式版，Win11 25H2+）。C 版（Win7 兼容版）已于 2026-10-31 停止支持与更新，不再打包分发。
; 通道：R=正式包(默认), T=测试包（测试包单独存放且文件名带 -Test）
#ifndef MyAppChannel
#define MyAppChannel "R"
#endif
#define MyAppChannelTag ""
#if MyAppChannel == "T"
#define MyAppChannelTag "-Test"
#endif
; 自述文件展示已取消（用户 2026-10-02 决定）：安装向导不再显示 InfoBeforeFile，
; 故不再依赖 setup/_assets/自述文件_*.txt 这四份源文件。
#define MyAppPublisher "OuyangQiuli"
#define MyAppExeName "view.exe"
; ── AUMID（应用用户模型 ID）────────────────────────────────────────
; 唯一来源：任务栏分组、窗口级 AUMID、「Windows 默认应用」页的深链定位
; 三处都用它，避免字面量散落漂移。
; ⚠️ 「Windows 设置 > 默认应用」页要列出本程序，必须把 AUMID 注册到
;    HKCU\Software\Classes\ActivatableClasses\Class\<AUMID>（可激活应用）。
;    只注册旧的 AppUserModelId 子键（任务栏分组用）时，系统设置页**看不到**本程序。
#define MyAppAumid "lakeview.viewer.1"
#define MyAppAumidSlideshow "lakeview.viewer.slideshow.1"
; 默认安装位置（单一事实来源）：{commonpf}\Lake\Lake View，展开即 C:\Program Files\Lake\Lake View。
; NormalizeAppDir 幂等：若选定路径末段不是 "Lake View" 则在其后追加 \Lake View 子目录；默认值已含末段，安全。
#define MyAppDefaultDir "{commonpf}\Lake\Lake View"
#define MyAppId "8F9C7E2A-3D5B-4F6A-9E1C-0B7D8F5A6E4C"

[Setup]
; 安装向导默认跟随系统界面语言（简中/繁中/English）
LanguageDetectionMethod=uilanguage
AppId={{8F9C7E2A-3D5B-4F6A-9E1C-0B7D8F5A6E4C}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
; 默认安装位置（单一事实来源见开头 #define MyAppDefaultDir）：展开即 C:\Program Files\Lake\Lake View。
; NormalizeAppDir 幂等：末段已是 "Lake View" 则不再追加，故默认值给全路径是安全的。
DefaultDirName={#MyAppDefaultDir}
; 关键：禁用"沿用上次安装目录"（Inno 默认 yes）。默认 yes 时，升级会读取注册表中同一 AppId 的
; 上次安装路径并【替换】DefaultDirName，导致"升级迁移到新默认位置"失效（仍回到旧路径）。
; 设为 no 后，目录始终取 DefaultDirName = {#MyAppDefaultDir} = C:\Program Files\Lake\Lake View。
UsePreviousAppDir=no
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
UninstallDisplayIcon={app}\_internal\view_icon.ico
; 架构限制（安装级）：
; 仅 64 位（x64 / ARM64）；32 位（x86）系统会被 ArchitecturesAllowed 与 IsWin64 检查双重拦截，无法安装。
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesAssociations=yes
; ChangesAssociations=yes 仅用于：卸载时让 Windows 刷新外壳关联缓存。
; 安装程序本身不再注册任何默认文件关联（用户 2026-11-29 决定），因此不存在
; 需要"沿用上次勾选"的关联任务；UsePreviousTasks 仅对桌面图标 / 完成后运行生效。
UsePreviousTasks=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
#if MyAppChannel == "T"
OutputDir=setup\test
#else
OutputDir=setup\release
#endif
; 文件名格式：版本号与构建号之间用点号分隔（Lake View_1.5.0.20260920.exe），
; 避免旧格式 Lake View_1.2.020260920 让人误把构建号当成版本号的一部分。
OutputBaseFilename=Lake View_{#MyAppVersion}.{#MyAppBuild}{#MyAppChannelTag}
; 自述文件展示已取消（用户 2026-10-02）——不再设置 InfoBeforeFile。
LicenseFile=setup\_assets\使用条款.txt
SetupIconFile=view_icon.ico
SolidCompression=yes
WizardStyle=modern
; 不额外放大向导：DPI 缩放已由 Inno 自动处理，叠加 WizardSizePercent=120 会使
; 任务列表（TNewCheckListBox）行距/复选框与文字挤在一起，出现元素相互遮挡
WizardSizePercent=100,100
; 版本检查（安装级）：MinVersion=6.1 让安装程序本身能在旧系统上运行，从而由 CheckSystemRequirements
; 给出"不受支持"的中文红字提示（而非 Inno 自身的版本拒绝）。Win7-8.1 等旧系统现已不被支持（C 版已停止）。
; 精确系统门槛（仅 Win11 25H2+ 64 位可装）全交给 CheckSystemRequirements 运行时校验。
MinVersion=6.1
ShowLanguageDialog=no
DisableWelcomePage=no
DisableDirPage=no
DisableProgramGroupPage=yes
DisableFinishedPage=no
WizardImageFile=setup\_assets\wizard.png
; 右上角小图使用原透明程序图标（view_icon.ico 导出的带 alpha 的 PNG），不使用扁平合成图
WizardSmallImageFile=setup\_assets\wizard_icon.png
AppCopyright=Copyright 2026 {#MyAppPublisher}

[CustomMessages]
; 多语言：Inno 按当前 [Languages] 选择对应前缀的消息（{cm:Key} 引用）
chinesesimplified.TaskDescriptionDesktopIcon=创建桌面快捷方式
chinesesimplified.TaskDescriptionRunAfterInstall=安装完成后运行 {#MyAppName}
chinesetraditional.TaskDescriptionDesktopIcon=建立桌面捷徑
chinesetraditional.TaskDescriptionRunAfterInstall=安裝完成後執行 {#MyAppName}
english.TaskDescriptionDesktopIcon=Create a desktop shortcut
english.TaskDescriptionRunAfterInstall=Run {#MyAppName} after installation

[Languages]
; 三种语言：简体中文 / 繁體中文 / English。
; 之前只有一条 `Name: "chinese"; MessagesFile: "compiler:Default.isl"` ——
; 名字叫中文却指向**英文**语言文件，等于向导骨架一直是英文。
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "chinesetraditional"; MessagesFile: "compiler:Languages\ChineseTraditional.isl"
; 英文用 Default.isl —— Inno 的 `compiler:` 前缀指向安装根目录，
; Languages\English.isl 不在该路径下（首版写 English.isl 直接编译失败）。
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
; 扁平化任务列表（不写 GroupDescription）：避免 Inno 在 150% 高 DPI 下
; TNewCheckListBox 的"分组头与条目相互重叠"的已知渲染 bug（与 WizardSizePercent
; 触发的是同一类根因）。功能不变，仅去掉"文件关联/快捷方式/完成操作"分组标题。
; ⚠️ 2026-12-12 起：**不再提供任何「使用 Lake View 打开」勾选项**。
; 安装器完全不碰扩展名的默认值 / OpenWithProgIDs，改为在「Windows 设置 >
; 应用 > 默认应用」里统一管理（安装器只登记 Capabilities 让程序出现在那里）。
; 本程序设置页有直达按钮，跳转到同一页面。
; 不用 checkedonce：升级安装由 UsePreviousTasks=yes 沿用用户上次的勾选，
; 首次安装才使用此处的默认值。
; ↑ 已删除：安装器不再提供「使用 Lake View 打开」勾选项（统一由 Windows 设置管理）
;Name: "assoc_pdf"; Description: "将 PDF 文件使用 {#MyAppName} 打开"; Check: ShouldInstallM
; ↑ 已删除：安装器不再提供「使用 Lake View 打开」勾选项（统一由 Windows 设置管理）
;Name: "assoc_md"; Description: "将 MD 文件使用 {#MyAppName} 打开"; Check: ShouldInstallM
; ↑ 已删除：安装器不再提供「使用 Lake View 打开」勾选项（统一由 Windows 设置管理）
;Name: "assoc_txt"; Description: "将 TXT 文件使用 {#MyAppName} 打开"; Flags: unchecked; Check: ShouldInstallM
; ↑ 已删除：安装器不再提供「使用 Lake View 打开」勾选项（统一由 Windows 设置管理）
;Name: "assoc_web"; Description: "将 HTML/MHTML 网页使用 {#MyAppName} 打开"; Flags: unchecked; Check: ShouldInstallM
Name: "desktopicon"; Description: "在桌面创建快捷方式"; Flags: checkedonce
Name: "runafterinstall"; Description: "完成后运行 {#MyAppName}"; Flags: checkedonce

[Files]
; M 版二进制打进安装包；C 版已停止支持与更新，不再打包。
; 仅 M 风味，安装时无条件装入 {app} 根（ShouldInstallM 现恒为真，保留以兼容逻辑）。
Source: "dist\view-M\*"; DestDir: "{app}"; Check: ShouldInstallM; Flags: ignoreversion recursesubdirs createallsubdirs
; ── 许可文件随包分发（合规要求：许可信息必须随分发物提供）─────────────
; 注意：界面里的「文件 > 关于」已按需求移除，但许可告知义务不因此免除——
; 许可信息改由「安装目录内的 LICENSE + THIRD-PARTY-NOTICES.md」与
; 「安装向导的许可告知页」承担。详见 docs/发布前流程.md 步骤 3。
Source: "LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "THIRD-PARTY-NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; ⚠️ AppUserModelID 是 Windows 现代通知（Toast）的**硬前提**：
; 没有它，ToastNotificationManager 会静默丢弃通知（不报错、不显示），
; 语言包安装后的「是否应用」提示就永远出不来。必须与程序里
; SetCurrentProcessExplicitAppUserModelID("lakeview.viewer.1") 一致。
Name: "{autoprograms}\Lake View"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\view_icon.ico"; Comment: "Lake View Document Viewer"; AppUserModelID: "lakeview.viewer.1"
Name: "{autodesktop}\Lake View"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\view_icon.ico"; Comment: "Lake View Document Viewer"; Tasks: desktopicon; AppUserModelID: "lakeview.viewer.1"

[Registry]
; ⚠️ 2026-12-12 起：**安装器不再注册任何默认打开方式**。
; 下面 `.pdf/.md/.txt/.html/.htm` 的「默认值」写入已全部注释停用，
; 默认应用统一由用户在「Windows 设置 > 默认应用」里选择
; （程序设置页有直达入口：「在 Windows 设置中管理本程序的文件类型与链接开关」）。
; 保留的部分：InstallPath（升级判定要用）、ProgID 定义（图标/命令字典）、
; `.ext\OpenWithProgIDs`（只让本程序出现在右键「打开方式」列表里，不改默认）。

; 设置应用程序路径到注册表
Root: HKA; Subkey: "SOFTWARE\Lake View"; ValueType: string; ValueName: "InstallPath"; ValueData: "{app}"; Flags: uninsdeletevalue

; 清理可能存在的重复右键菜单项（旧版本遗留）
Root: HKCR; Subkey: ".pdf\shell\openwithlakeview"; Flags: uninsdeletekey


; ── 注册为「可处理文件类型的应用」（让本程序出现在系统默认应用列表）────────
; 为什么必须有：Windows 11 的「设置 > 应用 > 默认应用」只列出**已登记能力**的
; 应用。桌面程序的标准做法是：
;   ① HKLM\SOFTWARE\RegisteredApplications  → 指向 ② 的路径
;   ② <②>\Capabilities + \FileAssociations   → 声明「我能打开哪些扩展名」
; 只注册 AUMID 的 ActivatableClasses（UWP 机制）时，系统设置页**看不到**本程序
; ——用户反馈「点击『在 Windows 设置中管理文件类型』按钮，默认应用里没有」
; 就是这个原因（真机确认）。
;
; ⚠️ 这**不是**注册默认打开方式：只声明能力，不写任何 `.ext` 默认值、
;    不写 UserChoice。默认交给用户在设置里自己选（符合既定策略）。
Root: HKLM; Subkey: "SOFTWARE\RegisteredApplications"; ValueType: string; ValueName: "{#MyAppName}"; ValueData: "Software\{#MyAppName}\Capabilities"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#MyAppName}"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "轻量 Windows 桌面文档查看器（PDF / Markdown / 文本 / 网页 / 图片）"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities"; ValueType: string; ValueName: "ApplicationIcon"; ValueData: "{app}\{#MyAppExeName},0"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".pdf"; ValueData: "{#MyAppName}.PDF"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".txt"; ValueData: "{#MyAppName}.Text"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".md"; ValueData: "{#MyAppName}.MD"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".html"; ValueData: "{#MyAppName}.Web"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".htm"; ValueData: "{#MyAppName}.Web"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".xhtml"; ValueData: "{#MyAppName}.Web"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".mhtml"; ValueData: "{#MyAppName}.Web"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".png"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jpg"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jpeg"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jfif"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".bmp"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".gif"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".tiff"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".tif"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".webp"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".ico"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".pbm"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".pgm"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".ppm"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".wbmp"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".tga"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".svg"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".xpm"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".heic"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".heif"; ValueData: "{#MyAppName}.Image"; Flags: uninsdeletevalue; Check: ShouldInstallM

; ── 默认文件关联：只有 4 组（PDF / MD / TXT / 网页）────────────────────────
; `.ext` 默认值 + `.ext\OpenWithProgIDs` 全部绑定安装向导里的同名 Tasks：默认勾选
; 的组必然写入，未勾选（TXT/网页）的组一条都不写。**图片类型（19 种）不在此处写
; 任何默认关联**——它们只出现在上方 SupportedTypes 里（仅「打开方式」可见性）；
; 用户在资源管理器里手动选本程序后，由应用启动自愈把应用级 ProgID 升级为
; Lake View.Image 以显示正确图标。
;
; ⚠️ 5 个分组 ProgID 的**定义**（默认值描述 / DefaultIcon / shell\open\command）
; 一律**无条件写入**（不带 Tasks:）：它们只是「图标与命令的字典」，不代表任何默认
; 关联。若跟随 Tasks 写入，用户取消勾选后 ProgID 键根本不存在，启动自愈即使把
; `.jpg` 的 UserChoice 升级到 Lake View.Image 也只会得到一个空图标。

; PDF（默认勾选）
; ↑ 已停用：安装器不再注册默认打开方式，统一交由「Windows 设置 > 默认应用」
;Root: HKCR; Subkey: ".pdf"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.PDF"; Tasks: assoc_pdf; Flags: uninsdeletevalue; Check: ShouldInstallM
; ── .lag 语言包关联（双击 → 扩展包安装器）────────────────────────────
; 语言包是可分发扩展（ZIP 容器，见 docs/语言包格式.md）。`.lag` 没有其它常见
; 占用者，可以直接把默认值指向本程序；双击即走 --install-lang 路由，
; 由主进程弹「Lake View 扩展包安装器」（含 EULA 确认）。
; ── .lkp 更新包关联（双击 → 更新包安装器）──────────────────────
; 与 .lag 分工：.lag 是语言包（可热切换），.lkp 是程序本体更新包（装完需重启）。
Root: HKCR; Subkey: ".lkp"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.UpdatePackage"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.UpdatePackage"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName} 更新包"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.UpdatePackage\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\view_icon.ico"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.UpdatePackage\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" --install-package ""%1"""; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".lkp"; ValueData: "{#MyAppName}.UpdatePackage"; Flags: uninsdeletevalue; Check: ShouldInstallM

Root: HKCR; Subkey: ".lag"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.LangPack"; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.LangPack"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName} 语言包"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.LangPack\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\view_icon.ico"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.LangPack\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" --install-lang ""%1"""; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKLM; Subkey: "SOFTWARE\{#MyAppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".lag"; ValueData: "{#MyAppName}.LangPack"; Flags: uninsdeletevalue; Check: ShouldInstallM

Root: HKCR; Subkey: "{#MyAppName}.PDF"; ValueType: string; ValueName: ""; ValueData: "PDF 文件"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.PDF\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\pdf_icon.ico"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.PDF\shell"; ValueType: string; ValueName: ""; ValueData: "open"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.PDF\shell\open"; ValueType: string; ValueName: ""; ValueData: "通过 {#MyAppName} 查看PDF文档"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.PDF\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey; Check: ShouldInstallM
;Root: HKCR; Subkey: ".pdf\OpenWithProgIDs"; ValueType: string; ValueName: "{#MyAppName}.PDF"; ValueData: ""; Tasks: assoc_pdf; Flags: uninsdeletevalue; Check: ShouldInstallM

; Markdown（默认勾选，M 版专属）
; ↑ 已停用：安装器不再注册默认打开方式，统一交由「Windows 设置 > 默认应用」
;Root: HKCR; Subkey: ".md"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.MD"; Tasks: assoc_md; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.MD"; ValueType: string; ValueName: ""; ValueData: "Markdown 文件"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.MD\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\md_icon.ico"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.MD\shell"; ValueType: string; ValueName: ""; ValueData: "open"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.MD\shell\open"; ValueType: string; ValueName: ""; ValueData: "通过 {#MyAppName} 查看Markdown文档"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.MD\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey; Check: ShouldInstallM
;Root: HKCR; Subkey: ".md\OpenWithProgIDs"; ValueType: string; ValueName: "{#MyAppName}.MD"; ValueData: ""; Tasks: assoc_md; Flags: uninsdeletevalue; Check: ShouldInstallM

; TXT 纯文本文档（默认不勾选）
; ↑ 已停用：安装器不再注册默认打开方式，统一交由「Windows 设置 > 默认应用」
;Root: HKCR; Subkey: ".txt"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.Text"; Tasks: assoc_txt; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Text"; ValueType: string; ValueName: ""; ValueData: "纯文本文档"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Text\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\txt_icon.ico"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Text\shell"; ValueType: string; ValueName: ""; ValueData: "open"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Text\shell\open"; ValueType: string; ValueName: ""; ValueData: "通过 {#MyAppName} 查看文本文档"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Text\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey; Check: ShouldInstallM
;Root: HKCR; Subkey: ".txt\OpenWithProgIDs"; ValueType: string; ValueName: "{#MyAppName}.Text"; ValueData: ""; Tasks: assoc_txt; Flags: uninsdeletevalue; Check: ShouldInstallM

; 网页（HTML/MHTML，默认不勾选；1 个任务覆盖 4 个扩展名）
; ↑ 已停用：安装器不再注册默认打开方式，统一交由「Windows 设置 > 默认应用」
;Root: HKCR; Subkey: ".html"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.Web"; Tasks: assoc_web; Flags: uninsdeletevalue; Check: ShouldInstallM
; ↑ 已停用：安装器不再注册默认打开方式，统一交由「Windows 设置 > 默认应用」
;Root: HKCR; Subkey: ".htm"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.Web"; Tasks: assoc_web; Flags: uninsdeletevalue; Check: ShouldInstallM
;Root: HKCR; Subkey: ".xhtml"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.Web"; Tasks: assoc_web; Flags: uninsdeletevalue; Check: ShouldInstallM
;Root: HKCR; Subkey: ".mhtml"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}.Web"; Tasks: assoc_web; Flags: uninsdeletevalue; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Web"; ValueType: string; ValueName: ""; ValueData: "HTML/MHTML 网页"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Web\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\web_icon.ico"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Web\shell"; ValueType: string; ValueName: ""; ValueData: "open"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Web\shell\open"; ValueType: string; ValueName: ""; ValueData: "通过 {#MyAppName} 查看网页"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Web\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey; Check: ShouldInstallM
;Root: HKCR; Subkey: ".html\OpenWithProgIDs"; ValueType: string; ValueName: "{#MyAppName}.Web"; ValueData: ""; Tasks: assoc_web; Flags: uninsdeletevalue; Check: ShouldInstallM
;Root: HKCR; Subkey: ".htm\OpenWithProgIDs"; ValueType: string; ValueName: "{#MyAppName}.Web"; ValueData: ""; Tasks: assoc_web; Flags: uninsdeletevalue; Check: ShouldInstallM
;Root: HKCR; Subkey: ".xhtml\OpenWithProgIDs"; ValueType: string; ValueName: "{#MyAppName}.Web"; ValueData: ""; Tasks: assoc_web; Flags: uninsdeletevalue; Check: ShouldInstallM
;Root: HKCR; Subkey: ".mhtml\OpenWithProgIDs"; ValueType: string; ValueName: "{#MyAppName}.Web"; ValueData: ""; Tasks: assoc_web; Flags: uninsdeletevalue; Check: ShouldInstallM

; 图片分组 ProgID（**无条件注册**；不写任何图片扩展名的默认值 / OpenWithProgIDs）
; 作用域仅为「图标字典 + 打开命令」：启动自愈把用户在「打开方式」里已做出的选择
; （Applications\view.exe / LakeView.Document）升级为 Lake View.Image 时，
; 该 ProgID 必须已存在且带 image_icon.ico，否则图片图标只会变成空白。
Root: HKCR; Subkey: "{#MyAppName}.Image"; ValueType: string; ValueName: ""; ValueData: "图片文件"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Image\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\image_icon.ico"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Image\shell"; ValueType: string; ValueName: ""; ValueData: "open"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Image\shell\open"; ValueType: string; ValueName: ""; ValueData: "通过 {#MyAppName} 查看图片"; Flags: uninsdeletekey; Check: ShouldInstallM
Root: HKCR; Subkey: "{#MyAppName}.Image\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey; Check: ShouldInstallM

; 添加 NoModify 和 NoRepair 注册表项，隐藏控制面板中的修改和修复按钮
; 使用 HKA：管理员时落 HKLM、非管理员时落 HKCU，两种提权方式都能写成功
Root: HKA; Subkey: "SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppId}"; ValueType: dword; ValueName: "NoModify"; ValueData: "1"
Root: HKA; Subkey: "SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppId}"; ValueType: dword; ValueName: "NoRepair"; ValueData: "1"

; 为"打开方式"对话框与"默认应用"页补全 Lake View 的应用级注册：
; 必须有 Applications\view.exe\shell\open\command，否则 Windows 10/11 的
; "打开方式"列表与"默认应用"设置里 Lake View 不完整，双击 .md/.pdf 时会
; 弹出"你要如何打开这个文件"让你手动选择。
Root: HKCR; Subkey: "Applications\{#MyAppExeName}"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}"; Flags: uninsdeletekey
Root: HKCR; Subkey: "Applications\{#MyAppExeName}"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "{#MyAppName}"; Flags: uninsdeletekey
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\view_icon.ico"; Flags: uninsdeletekey
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey
; 把可执行文件与显式 AUMID 绑定，Windows「默认应用」页据此列出 Lake View 并给出开关
Root: HKCR; Subkey: "Applications\{#MyAppExeName}"; ValueType: string; ValueName: "AppUserModelID"; ValueData: "lakeview.viewer.1"; Flags: uninsdeletevalue

; SupportedTypes：让「打开方式 / 选择默认应用」列表能枚举到本程序。
; 与本程序是否被设为默认无关，也不注册任何默认关联（见上）；26 项全部无条件写入。
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".pdf"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".md"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".txt"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".html"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".htm"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".xhtml"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".mhtml"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".png"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".jpg"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".jpeg"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".jfif"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".bmp"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".gif"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".tiff"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".tif"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".webp"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".heic"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".heif"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".ico"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".pbm"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".pgm"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".ppm"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".wbmp"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".tga"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".svg"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCR; Subkey: "Applications\{#MyAppExeName}\SupportedTypes"; ValueType: string; ValueName: ".xpm"; ValueData: ""; Flags: uninsdeletevalue

; ── 自定义 URL 协议已移除（2026-12）──────────────────────────────────────
; 曾注册过 HKCU\Software\Classes\lakeview（URL Protocol + shell\open\command）。
; 本轮起**不再注册任何协议项**；升级用户的残留键由卸载段
; （见 InitializeUninstaller 里的 RegDeleteKeyIncludingSubkeys）清理。
;
; ── AppUserModelID 注册（任务栏图标 / 分组）────────────────────────────────
; 窗口一旦带上 AUMID，Windows 任务栏会**优先按 AUMID 查图标**；若该 AUMID
; 在系统中没有登记图标，任务栏按钮就会显示空白/默认图标（"图标丢失"的根因）。
; 因此把主程序与放映进程各自使用的 AUMID 在当前用户（HKCU，无需管理员）
; 下登记，并指向随包发布的**显式多尺寸 .ico 文件**（_internal\view_icon.ico）。
;
; 注意：原先写的是 "{app}\view.exe,0"（指向 exe 内嵌图标索引），在部分 Windows
; 构建上不稳定——任务栏缓存旧版空白图标后即便重装也不刷新。改为显式 .ico 文件
; 后，再配合安装结束时的 SHChangeNotify（见 [Code] CurStepChanged）主动刷新外壳
; 图标缓存，可彻底解决"重装后任务栏图标仍是空白"的问题。
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\{#MyAppAumid}"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\{#MyAppAumid}"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#MyAppName}"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\{#MyAppAumid}"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "PDF、Markdown、TXT、网页与图片查看器"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\{#MyAppAumid}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\view_icon.ico"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\{#MyAppAumidSlideshow}"; ValueType: string; ValueName: ""; ValueData: "{#MyAppName} 放映"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\{#MyAppAumidSlideshow}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\view_icon.ico"; Flags: uninsdeletekey

; ── 可激活应用（ActivatableClasses）────────────────────────────────
; 「设置 > 应用 > 默认应用」页列出的是**可激活应用**，Windows 查的是
; HKCR\ActivatableClasses\Class\<AUMID>。只注册上面的 AppUserModelId（任务栏
; 分组用的旧式 AUMID）时，系统设置页**根本看不到 Lake View**——这正是
; 「在 Windows 设置中管理本程序的文件类型与链接开关」点了却找不到条目的原因。
; 应用内用深链 ms-settings:defaultapps?registeredAppUserModelId=<AUMID> 打开该页。
; 用 HKCU 用户级注册，免管理员权限，对「默认应用」页同样有效。
Root: HKCU; Subkey: "Software\Classes\ActivatableClasses\Class\{#MyAppAumid}"; ValueType: string; ValueName: "DisplayName"; ValueData: "{#MyAppName}"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\ActivatableClasses\Class\{#MyAppAumid}"; ValueType: string; ValueName: "IconLocation"; ValueData: "{app}\_internal\view_icon.ico"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\ActivatableClasses\Class\{#MyAppAumid}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\view_icon.ico"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\ActivatableClasses\Class\{#MyAppAumid}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\ActivatableClasses\Class\{#MyAppAumidSlideshow}"; ValueType: string; ValueName: "DisplayName"; ValueData: "{#MyAppName} 放映"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\ActivatableClasses\Class\{#MyAppAumidSlideshow}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\_internal\view_icon.ico"; Flags: uninsdeletekey

; 文件类型关联的注册收敛为「5 个分组 ProgID 无条件定义（图标字典）+ 4 组 .ext
; 默认值按 Tasks 勾选写入」：安装程序不再询问也不写图片默认关联，改由应用内
; 「设置 > 系统」页手动勾选后写入 HKCU。图片类型（19 种）只保留在上方
; SupportedTypes 供「打开方式」选择，默认值由启动自愈在用户已选本程序时补写。

[Run]
; ── 后台更新服务 Lvus ─────────────────────────────────────────────
; 幂等：先 stop + delete（旧版可能已存在），再 create/description/start。
; 参数说明：sc 要求「start= auto」中**等号后必须有空格**；含空格的引号值在
; Inno 里写成 ""…""（Pascal 转义）。失败不阻断安装（Flags 不加 check，但
; runhidden 会吞输出），服务起不来时主程序仍能手动更新。
Filename: "{sys}\sc.exe"; Parameters: "stop Lvus"; Flags: runhidden; StatusMsg: "停止旧的更新服务…"
Filename: "{sys}\sc.exe"; Parameters: "delete Lvus"; Flags: runhidden
; ⚠️ binPath= 必须把**整个命令行（含参数）**包在一个引号里：
;    写成 binPath= ""exe"" --update-service 时，sc 会把 --update-service 当作
;    sc create 的额外参数而语法失败，服务根本建不出来（用户 2026-12-13 报）。
Filename: "{sys}\sc.exe"; Parameters: "create Lvus binPath= ""{app}\{#MyAppExeName} --update-service"" start= auto DisplayName= ""Lake View Update Service"""; Flags: runhidden; StatusMsg: "注册 Lake View Update Service…"
Filename: "{sys}\sc.exe"; Parameters: "description Lvus ""为 Lake View 提供自动更新、后台下载服务，此服务是保持查看器最新、包最新的必要服务。"""; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "start Lvus"; Flags: runhidden; StatusMsg: "启动 Lake View Update Service…"

Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent; Tasks: runafterinstall

[UninstallRun]
; 卸载必须删服务，否则遗留一个指向已删 exe 的自动启动服务（开机报错）
Filename: "{sys}\sc.exe"; Parameters: "stop Lvus"; Flags: runhidden; RunOnceId: "StopLvus"
Filename: "{sys}\sc.exe"; Parameters: "delete Lvus"; Flags: runhidden; RunOnceId: "DeleteLvus"

[Code]
var
  SysCheckMsg: string;
  SysCheckDone: Boolean;
  SysCheckLabel: TLabel;
  OldVersionFound: Boolean;
  OldVersionName: string;
  OldVersionUninstallPath: string;
  AppDir: String;                         // 规范化后的最终安装目录（存入 DirEdit 后即 {app}）
  IsCustomDir: Boolean;                   // 是否「自定义安装位置」（决定是否清空目标目录）
  InstallFlavor: String;                  // 本次安装自判风味：'M'=正式版(Win11 25H2+) / 'C'=兼容版(Win7-8.1)，由 CheckSystemRequirements 赋值
#if MyAppChannel == "T"
  { 以下三个变量仅供测试包（T 通道）的"安装前检查"页使用：
    正式包（R 通道）不创建该页，故条件声明以消除"变量未使用"编译提示。 }
  PreCheckPage: TInputOptionWizardPage;
  PreCheckMsg: TLabel;
  TestIdx: Integer;
#endif

function FindUninstallByAppId(RootKey: Integer; var UninstallPath, DisplayName: String): Boolean;
var
  SubKey, Cmd, Disp: String;
begin
  Result := False;
  SubKey := 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppId}';
  if RegQueryStringValue(RootKey, SubKey, 'UninstallString', Cmd) then
  begin
    if not RegQueryStringValue(RootKey, SubKey, 'DisplayName', Disp) then
      Disp := '{#MyAppName}';
    UninstallPath := Cmd;
    DisplayName := Disp;
    Result := True;
  end;
end;

function IsLakeProduct(const Disp: String): Boolean;
var
  U: String;
begin
  U := Uppercase(Disp);
  Result := (Pos('LAKE VIEW', U) > 0);
end;

function FindLakeViewUninstallPath(var UninstallPath, DisplayName: String): Boolean;
var
  Roots: array[0..2] of Integer;
  KeyNames: TArrayOfString;
  BaseKey, SubKey, Disp, Cmd: String;
  R, I: Integer;
begin
  Result := False;
  Roots[0] := HKLM;
  Roots[1] := HKLM32;
  Roots[2] := HKCU;

  for R := 0 to 2 do
  begin
    // 1) 固定 AppId 直接定位（本产品任意版本，最可靠）
    if FindUninstallByAppId(Roots[R], UninstallPath, DisplayName) then
      Exit;

    // 2) 按 DisplayName 扫描（覆盖改名/旧产品等）
    BaseKey := 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall';
    if RegGetSubkeyNames(Roots[R], BaseKey, KeyNames) then
    begin
      for I := 0 to GetArrayLength(KeyNames) - 1 do
      begin
        SubKey := BaseKey + '\' + KeyNames[I];
        if RegQueryStringValue(Roots[R], SubKey, 'DisplayName', Disp) then
        begin
          if IsLakeProduct(Disp) then
          begin
            if RegQueryStringValue(Roots[R], SubKey, 'UninstallString', Cmd) then
            begin
              UninstallPath := Cmd;
              DisplayName := Disp;
              Result := True;
              Exit;
            end;
          end;
        end;
      end;
    end;
  end;
end;

function RunUninstaller(const UninstallCmd: String; var ResultCode: Integer): Boolean;
var
  ExePath, Rest: String;
  P: Integer;
begin
  Result := False;
  ExePath := Trim(UninstallCmd);

  // 解析可执行文件路径（可能带引号，后面可能跟有参数）
  if (Length(ExePath) >= 2) and (ExePath[1] = '"') then
  begin
    for P := 2 to Length(ExePath) do
      if ExePath[P] = '"' then Break;
    Rest := Trim(Copy(ExePath, P + 1, Length(ExePath)));
    ExePath := Copy(ExePath, 2, P - 2);
  end
  else
  begin
    P := Pos(' ', ExePath);
    if P > 0 then
    begin
      Rest := Trim(Copy(ExePath, P + 1, Length(ExePath)));
      ExePath := Copy(ExePath, 1, P - 1);
    end;
  end;

  if ExePath = '' then Exit;

  // 先尝试普通启动（已提权 / 每用户安装可直接卸载）
  if Exec(ExePath, '/verysilent ' + Rest, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := True
  else
    // 需要提权时回退到 runas（会触发 UAC 提权提示）
    Result := ShellExec('runas', ExePath, '/verysilent ' + Rest, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

{ 通过注册表读取真实系统版本，不受应用程序兼容性"版本谎言"shim 影响。
  GetVersionEx 在缺少 supportedOS 清单时会返回 6.2(Win8) 等旧版本，导致误判；
  注册表 CurrentMajorVersionNumber / CurrentBuildNumber 始终反映真实版本。 }
function GetRealOSVersion(var Major, Minor, Build: DWORD): Boolean;
var
  MajorStr, BuildStr: String;
  BuildInt: Integer;
begin
  Result := False;
  Major := 0; Minor := 0; Build := 0;
  // 优先读取数值型 CurrentMajorVersionNumber（Win10 起提供）
  if RegQueryDWordValue(HKLM, 'SOFTWARE\Microsoft\Windows NT\CurrentVersion',
                        'CurrentMajorVersionNumber', Major) then
  begin
    RegQueryDWordValue(HKLM, 'SOFTWARE\Microsoft\Windows NT\CurrentVersion',
                       'CurrentMinorVersionNumber', Minor);
    if RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\Windows NT\CurrentVersion',
                           'CurrentBuildNumber', BuildStr) then
    begin
      BuildInt := StrToIntDef(BuildStr, 0);
      if (Major > 0) and (BuildInt > 0) then
      begin
        Build := DWORD(BuildInt);
        Result := True;
      end;
    end;
  end
  else
  begin
    // 旧系统（Win7 等）无 CurrentMajorVersionNumber：退回读取字符串型 CurrentVersion（如 "6.1"）
    if RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\Windows NT\CurrentVersion',
                           'CurrentVersion', MajorStr) then
    begin
      if Pos('.', MajorStr) > 0 then
        Major := DWORD(StrToIntDef(Copy(MajorStr, 1, Pos('.', MajorStr) - 1), 0))
      else
        Major := DWORD(StrToIntDef(MajorStr, 0));
      if RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\Windows NT\CurrentVersion',
                             'CurrentBuildNumber', BuildStr) then
      begin
        BuildInt := StrToIntDef(BuildStr, 0);
        Build := DWORD(BuildInt);
      end;
      Result := (Major > 0);
    end;
  end;
end;

function GetDiskFreeSpaceEx(lpDirectory: string; var lpFreeBytesAvailable, lpTotalBytes, lpTotalFreeBytes: Int64): Boolean;
  external 'GetDiskFreeSpaceExW@kernel32.dll stdcall';

{ 清除文件的只读属性（DelTreeContents 删除只读文件前调用）。
  Inno 的 Pascal 脚本无 FileSetAttr，直接调 kernel32.SetFileAttributesW。 }
function SetFileAttributes(lpFileName: String; dwFileAttributes: DWORD): Boolean;
  external 'SetFileAttributesW@kernel32.dll stdcall';

const
  TH32CS_SNAPPROCESS = 2;
  MAX_PATH = 260;

type
  TProcessEntry32 = record
    dwSize: DWORD;
    cntUsage: DWORD;
    th32ProcessID: DWORD;
    th32DefaultHeapID: DWORD;
    th32ModuleID: DWORD;
    cntThreads: DWORD;
    th32ParentProcessID: DWORD;
    pcPriClassBase: Longint;
    dwFlags: DWORD;
    szExeFile: array[0..MAX_PATH-1] of Char;
  end;

function CreateToolhelp32Snapshot(dwFlags, th32ProcessID: DWORD): Integer;
  external 'CreateToolhelp32Snapshot@kernel32.dll stdcall';
function Process32First(hSnapshot: Integer; var lppe: TProcessEntry32): Boolean;
  external 'Process32FirstW@kernel32.dll stdcall';
function Process32Next(hSnapshot: Integer; var lppe: TProcessEntry32): Boolean;
  external 'Process32NextW@kernel32.dll stdcall';
function CloseHandle(hObject: Integer): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

{ 刷新外壳图标 / 文件关联缓存：安装结束后调用，使新写入的 AppUserModelID
  DefaultIcon（_internal\view_icon.ico）立即生效，避免"重装后任务栏图标仍是
  旧版空白"的问题（Windows 会缓存任务栏图标，单靠注册表写入不足以刷新）。 }
procedure SHChangeNotify(dwEventID: DWORD; uFlags: UINT; dwItem1: DWORD; dwItem2: DWORD);
  external 'SHChangeNotify@shell32.dll stdcall';

{ ── 文件关联：只在 4 个分组 / 7 个扩展名上生效（与 [Tasks]、[Registry] 一致）── }
{ 图片类型（19 种）不在此列：安装器不注册图片默认关联，仅 SupportedTypes 可见。 }

function AssocTaskOfExt(const Ext: String): String;
{ 扩展名 -> 安装向导任务名；不在关联范围内的扩展名返回空串。 }
begin
  if Ext = '.pdf' then
    Result := 'assoc_pdf'
  else if Ext = '.md' then
    Result := 'assoc_md'
  else if Ext = '.txt' then
    Result := 'assoc_txt'
  else if (Ext = '.html') or (Ext = '.htm') or (Ext = '.xhtml')
          or (Ext = '.mhtml') then
    Result := 'assoc_web'
  else
    Result := '';
end;

function AssocProgIdOfExt(const Ext: String): String;
{ 扩展名 -> 本产品分组 ProgID；不在关联范围内的扩展名返回空串。 }
begin
  if Ext = '.pdf' then
    Result := '{#MyAppName}.PDF'
  else if Ext = '.md' then
    Result := '{#MyAppName}.MD'
  else if Ext = '.txt' then
    Result := '{#MyAppName}.Text'
  else if (Ext = '.html') or (Ext = '.htm') or (Ext = '.xhtml')
          or (Ext = '.mhtml') then
    Result := '{#MyAppName}.Web'
  else
    Result := '';
end;

function UserChoiceKeyOfExt(const Ext: String): String;
{ Win10/11 每用户默认程序键：优先级高于 HKCR，必须清理才让 HKCR 生效。 }
begin
  Result := 'Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\'
            + Ext + '\UserChoice';
end;

function UserChoiceProgIdOfExt(const Ext: String): String;
{ 只读 UserChoice\ProgId；不存在时返回空串。 }
var
  Value: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, UserChoiceKeyOfExt(Ext), 'ProgId', Value) then
    Result := Value;
end;

procedure ApplySelectedAssociations;
{ 按本次勾选修正 7 个扩展名的 UserChoice / 遗留默认值。
  * 勾选：清掉 HKCU UserChoice，让 [Registry] 写入的分组 ProgID 生效；
  * 未勾选：只撤销「确实由本产品写入」的默认值与 UserChoice，绝不动别家程序。
  HKCR 与 HKCU\Software\Classes 两侧都要查：应用「设置 > 系统」页 / 旧版本写的
  是 HKCU，而 HKCU 的优先级高于 HKCR。 }
var
  Exts: TStringList;
  I: Integer;
  Ext, TaskName, ProgId, CurrentValue, UserProgId, HkcuKey: String;
begin
  Exts := TStringList.Create;
  try
    Exts.Add('.pdf');
    Exts.Add('.md');
    Exts.Add('.txt');
    Exts.Add('.html');
    Exts.Add('.htm');
    Exts.Add('.xhtml');
    Exts.Add('.mhtml');
    for I := 0 to Exts.Count - 1 do
    begin
      Ext := Exts[I];
      TaskName := AssocTaskOfExt(Ext);
      ProgId := AssocProgIdOfExt(Ext);
      if (TaskName <> '') and (ProgId <> '') then
      begin
        if WizardIsTaskSelected(TaskName) then
        begin
          RegDeleteKeyIncludingSubkeys(HKCU, UserChoiceKeyOfExt(Ext));
        end
        else
        begin
          // HKCR 侧：默认值确属本产品才清除
          if RegQueryStringValue(HKCR, Ext, '', CurrentValue) then
          begin
            if Uppercase(CurrentValue) = Uppercase(ProgId) then
              RegDeleteValue(HKCR, Ext, '');
          end;
          // HKCU\Software\Classes 侧：同上（应用设置页 / 旧版本写入的位置）
          HkcuKey := 'Software\Classes\' + Ext;
          if RegQueryStringValue(HKCU, HkcuKey, '', CurrentValue) then
          begin
            if Uppercase(CurrentValue) = Uppercase(ProgId) then
              RegDeleteValue(HKCU, HkcuKey, '');
          end;
          // 两侧 OpenWithProgIDs 中的本产品值（含旧通用 ProgID 残留）
          RegDeleteValue(HKCR, Ext + '\OpenWithProgIDs', ProgId);
          RegDeleteValue(HKCR, Ext + '\OpenWithProgIDs', 'LakeView.Document');
          RegDeleteValue(HKCU, HkcuKey + '\OpenWithProgIDs', ProgId);
          RegDeleteValue(HKCU, HkcuKey + '\OpenWithProgIDs', 'LakeView.Document');
          UserProgId := UserChoiceProgIdOfExt(Ext);
          if UserProgId <> '' then
          begin
            if Uppercase(UserProgId) = Uppercase(ProgId) then
              RegDeleteKeyIncludingSubkeys(HKCU, UserChoiceKeyOfExt(Ext));
          end;
        end;
      end;
    end;
  finally
    Exts.Free;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    // 清掉废弃的旧通用 ProgID（1.4.0 及更早版本写下的）：
    // 它的 DefaultIcon 指向应用通用 view_icon.ico，一旦别家关联失效就会回落成
    // 「正确的应用 + 错误的图标」。整棵子树删除；不存在时 RegDeleteKeyIncludingSubkeys
    // 返回 False 且不报错。
    // ⚠️ 绝不能删 Applications\view.exe——那是「打开方式」枚举用的应用注册。
    RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\LakeView.Document');
    RegDeleteKeyIncludingSubkeys(HKLM, 'Software\Classes\LakeView.Document');
    // 先按本次勾选修正 UserChoice / 遗留默认值（仅 4 组 / 7 个扩展名），
    // 再通知 Explorer 刷新关联与图标缓存。
    ApplySelectedAssociations;
    // SHCNE_ASSOCCHANGED ($08000000) | SHCNF_IDLIST or SHCNF_FLUSH ($2000)。
    SHChangeNotify($08000000, $2000, 0, 0);
  end;
end;

{ 向上查找 Path 最近的已存在祖先目录。
  背景：GetDiskFreeSpaceExW 对不存在的目录返回 False（全新机器上
  commonpf 下的 Lake\Lake View 尚不存在），若把 API 失败当成"空间不足"会误拦安装。
  用纯 Pascal 逐段截取路径，避免依赖 Inno Pascal 未提供的路径处理 API。
  终点为盘符根（如 C:\），本地盘符根必然存在；异常路径退到系统盘。 }
function FindExistingAncestorDir(const Path: string): string;
var
  Current: string;
  LastSlash: Integer;
begin
  Current := RemoveBackslash(Path);
  if Current = '' then
  begin
    Result := ExpandConstant('{sd}');
    Exit;
  end;

  while not DirExists(Current) do
  begin
    { "C:" 补成 "C:\" 后必然存在，作为本地路径的递归终点 }
    if (Length(Current) = 2) and (Copy(Current, 2, 1) = ':') then
    begin
      Current := Current + '\';
      Break;
    end;

    LastSlash := Length(Current);
    while (LastSlash > 0) and (Copy(Current, LastSlash, 1) <> '\') do
      Dec(LastSlash);
    if LastSlash > 1 then
      Current := Copy(Current, 1, LastSlash - 1)   { 去掉最后一段：C:\A\B -> C:\A }
    else
    begin
      { 已到 UNC 共享根或无法继续向上：退到系统盘，仍给出一个可查询的磁盘 }
      Current := ExpandConstant('{sd}');
      Break;
    end;
  end;
  Result := Current;
end;

{ 检查目标路径所在磁盘的可用空间是否不少于 RequiredMB（MiB）。
  目标目录尚不存在时，查询其最近的存在祖先目录所在的磁盘。 }
function CheckDiskSpace(const Path: string; const RequiredMB: Int64): Boolean;
var
  FreeBytes, TotalBytes, TotalFree: Int64;
  DiskPath: string;
begin
  DiskPath := FindExistingAncestorDir(Path);
  Result := GetDiskFreeSpaceEx(DiskPath, FreeBytes, TotalBytes, TotalFree);
  if Result then
    Result := (FreeBytes div (1024 * 1024)) >= RequiredMB;
end;

{ 通过 Toolhelp 快照枚举进程，判断指定 exe 是否正在运行（不区分路径，按文件名匹配） }
function IsProcessRunning(const ExeName: string): Boolean;
var
  Snap: Integer;
  PE: TProcessEntry32;
  Target: string;
  Curr: string;
  I: Integer;
begin
  Result := False;
  Target := Uppercase(ExtractFileName(ExeName));
  Snap := CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
  if Snap = -1 then Exit;
  PE.dwSize := SizeOf(PE);
  if Process32First(Snap, PE) then
  begin
    repeat
      Curr := '';
      I := 0;
      while (I < MAX_PATH) and (PE.szExeFile[I] <> #0) do
      begin
        Curr := Curr + PE.szExeFile[I];
        I := I + 1;
      end;
      if Uppercase(Curr) = Target then
      begin
        Result := True;
        Break;
      end;
    until not Process32Next(Snap, PE);
  end;
  CloseHandle(Snap);
end;

{ 安装风味开关：供 [Files] 段 Check 使用。现仅 M 风味随包分发，InstallFlavor 由 InitializeSetup
  按系统环境赋值（GUI 与静默安装都会执行），此处仅做比较。 }
function ShouldInstallM: Boolean;
begin
  Result := (InstallFlavor = 'M');
end;

function ShouldInstallC: Boolean;
begin
  Result := (InstallFlavor = 'C');
end;

function ClassifyOS(): String;
{ 纯环境判定：返回 'M'(Win11 25H2+) / 'X86'(32位) / 'OLD'(版本不支持或取不到版本，含 Win7-8.1 等旧系统)。
  无副作用（不写 SysCheckMsg、不做磁盘/进程校验），供 InitializeSetup（静默安全）与
  CheckSystemRequirements（GUI 拦阻）共用。
  注意："取不到版本则放行"已【有害】——放行会让 InstallFlavor 为空、[Files] 的 Check
  全 False、最终装出空壳；故取不到版本一律按 'OLD'（不支持）处理，不再放行。 }
var
  Major, Minor, Build: DWORD;
begin
  if not GetRealOSVersion(Major, Minor, Build) then
  begin
    Result := 'OLD';   // 取不到版本 → 按不支持处理（见上注释），不再放行
    Exit;
  end;
  if not IsWin64 then
  begin
    Result := 'X86';
    Exit;
  end;
  if (Major > 10) or ((Major = 10) and (Build >= 26200)) then
    Result := 'M'
  else
    Result := 'OLD';   // Win7-8.1 等旧系统不再支持（C 版已停止），统一按不支持处理
end;

function CheckSystemRequirements(): Boolean;
{ 按系统环境判定可否安装 M 版，并在 GUI 下阻止不兼容的系统安装：
  - Win11 25H2(build 26200) 及以上(64 位) -> InstallFlavor='M'（正式版, PyQt6）
  - Windows 7 / 8 / 8.1 等旧系统 -> 拒绝（C 版已停止支持与更新，不再提供兼容版）
  - 其余（Win10 全系 / Win11 21H2-24H2 / 32 位 / 低于 Win7 / 取不到版本）-> 拒绝安装
  风味判定逻辑已抽为纯函数 ClassifyOS（InitializeSetup 在静默安装下也会先跑一遍），
  本函数据其结果设置 InstallFlavor 与红字提示，并继续做磁盘空间/进程占用校验。
  注意：本函数不在 InitializeSetup 弹窗（向导尚未出现），仅返回结果并在欢迎页（父窗口）内显示。 }
var
  f: String;
begin
  Result := True;
  SysCheckMsg := '';
  InstallFlavor := '';
  f := ClassifyOS();
  if f = 'M' then
    InstallFlavor := 'M'
  else if f = 'X86' then
  begin
    SysCheckMsg := 'Lake View 仅支持 64 位（x64 / ARM64）系统，不支持 32 位系统。';
    Result := False;
  end
  else
  begin
    SysCheckMsg := '当前系统不受支持，无法安装 Lake View。' + #13#10 +
           '支持的系统：Windows 11 25H2（内部版本 26200）及以上（64 位）。';
    Result := False;
  end;

  // 额外系统环境校验：磁盘可用空间（安装解压约需 150–200MB，阈值 300MB 留余量）
  // 注意：此处只能用 {#MyAppDefaultDir}（展开为 {commonpf}\Lake\Lake View），
  // 不能用 {app} —— {app} 在欢迎页(wpWelcome)尚未初始化，ExpandConstant 会抛运行时错误。
  if Result then
  begin
    if not CheckDiskSpace(ExpandConstant('{#MyAppDefaultDir}'), 300) then
    begin
      SysCheckMsg := '安装目标磁盘可用空间不足。' + #13#10 +
             '安装 Lake View 至少需要 300 MB 可用空间。' + #13#10 +
             '请清理磁盘或选择其他安装位置后重试。';
      Result := False;
    end;
  end;

  // 额外系统环境校验：避免覆盖正在运行的实例
  if Result then
  begin
    if IsProcessRunning('view.exe') then
    begin
      SysCheckMsg := '检测到 Lake View 正在运行。' + #13#10 +
             '请先关闭 Lake View 后再继续安装，以免文件被占用导致安装失败。';
      Result := False;
    end;
  end;
end;

{ 目录规范化：去掉尾部反斜杠后，若最后一段不是 "Lake View"（大小写不敏感），
  则追加 "\Lake View"；已是则不重复追加。保证最终安装目录形如 <所选>\Lake View。 }
function NormalizeAppDir(const Chosen: String): String;
var
  S, Leaf: String;
begin
  S := RemoveBackslash(Chosen);
  Leaf := ExtractFileName(S);
  if Uppercase(Leaf) = 'LAKE VIEW' then
    Result := S
  else
    Result := S + '\Lake View';
end;

{ 判定是否为绝对路径：UNC（以 \\ 开头）或盘符绝对路径（形如 X:\...，盘符后必须紧跟反斜杠，
  以排除 X:foo 这类"盘符相对路径"）。遵守本文件"不依赖布尔 and/or 短路"的约定，用嵌套 if 而非组合条件。 }
function IsAbsolutePath(const S: String): Boolean;
begin
  Result := False;
  if Length(S) >= 2 then
  begin
    if Copy(S, 1, 2) = '\\' then
      Result := True
    else
    begin
      if Copy(S, 2, 2) = ':\' then
        Result := True;
    end;
  end;
end;

{ 判断目录是否为空（不存在也视为空）。 }
function IsDirectoryEmpty(const Dir: String): Boolean;
var
  FindRec: TFindRec;
begin
  Result := True;
  if FindFirst(AddBackslash(Dir) + '*', FindRec) then
  begin
    try
      repeat
        if FindRec.Name <> '.' then
        begin
          if FindRec.Name <> '..' then
          begin
            Result := False;
            Break;
          end;
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

{ 递归删除 Dir 内部的全部文件与子目录，保留 Dir 本身。
  只读文件先清掉只读属性再删；删除失败的残留由调用方做空目录校验兜底。 }
procedure DelTreeContents(const Dir: String);
var
  FindRec: TFindRec;
  Full: String;
begin
  if not FindFirst(AddBackslash(Dir) + '*', FindRec) then
    Exit;
  try
    repeat
      if FindRec.Name <> '.' then
      begin
        if FindRec.Name <> '..' then
        begin
          Full := AddBackslash(Dir) + FindRec.Name;
          if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
          begin
            DelTreeContents(Full);
            RemoveDir(Full);
          end
          else
          begin
            if (FindRec.Attributes and FILE_ATTRIBUTE_READONLY) <> 0 then
              SetFileAttributes(Full, 128);  // FILE_ATTRIBUTE_NORMAL，清除只读
            DeleteFile(Full);
          end;
        end;
      end;
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
{ 安装前执行（在复制文件之前）：返回空串继续，返回中文错误串则由 Inno 弹错并中止。
  1) 升级（注册表检测到已安装）：静默卸载旧版本，不询问用户。
  2) 自定义安装位置：把 <所选>\Lake View 清空后再装入（仅此子目录内部，绝不触碰父目录）。 }
var
  RC: Integer;
  Leaf: String;
  Norm: String;
begin
  Result := '';

  // 1) 升级：静默卸载旧版本（不询问）
  if OldVersionFound then
  begin
    if RunUninstaller(OldVersionUninstallPath, RC) then
    begin
      if RC <> 0 then
      begin
        Result := '卸载旧版本失败（错误码 ' + IntToStr(RC) + '），请手动卸载后重试。';
        Exit;
      end;
    end
    else
    begin
      Result := '无法启动旧版本卸载程序，请手动卸载后重试。';
      Exit;
    end;
  end;

  // 2) 目标目录清空：仅「自定义安装位置」时生效
  if IsCustomDir then
  begin
    // 前置安全检查：清空前确认目标程序未运行（否则文件被占用、删不掉）
    if IsProcessRunning('view.exe') then
    begin
      Result := '检测到 Lake View 正在运行。' + #13#10 +
                '请先关闭 Lake View 后再继续安装。';
      Exit;
    end;

    // 硬闸门（安全底线）：目标路径必须是「绝对路径」下的 <某目录>\Lake View，且长度 > 3
    // （排除盘符根）。三条任一不满足即中止；用嵌套 if 而非 and/or，遵守不依赖短路的约定。
    Norm := RemoveBackslash(AppDir);
    Leaf := ExtractFileName(Norm);
    // ① 必须是绝对路径（挡掉相对路径如 "Lake View"，避免在当前工作目录凭空建/清目录）
    if not IsAbsolutePath(Norm) then
    begin
      Result := '安全校验未通过：目标目录必须是绝对路径下的 Lake View 子目录，已中止安装以免误删。' + #13#10 + AppDir;
      Exit;
    end;
    // ② 末段必须是 "Lake View"
    if Uppercase(Leaf) <> 'LAKE VIEW' then
    begin
      Result := '安全校验未通过：目标目录不是合法的 Lake View 子目录，已中止安装以免误删。' + #13#10 + AppDir;
      Exit;
    end;
    // ③ 完整路径长度必须 > 3（排除 "C:\" 这类盘符根）
    if Length(Norm) <= 3 then
    begin
      Result := '安全校验未通过：目标目录不是合法的 Lake View 子目录，已中止安装以免误删。' + #13#10 + AppDir;
      Exit;
    end;

    // 确保子目录存在；非空则清空其内部
    ForceDirectories(AppDir);
    if not IsDirectoryEmpty(AppDir) then
    begin
      DelTreeContents(AppDir);
      if not IsDirectoryEmpty(AppDir) then
      begin
        Result := '无法清空安装目录（文件被占用或权限不足）：' + #13#10 +
                  AppDir + #13#10 +
                  '请关闭占用该目录的程序后重试。';
        Exit;
      end;
    end;
  end;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
{ 升级（检测到已安装）时跳过目录选择页——本次安装统一落在默认位置（新默认目录），不再复用旧路径原地升级；旧安装目录完全交由旧版本卸载器处理。首次安装显示目录页，让用户选择安装位置。 }
begin
  Result := False;
  if PageID = wpSelectDir then
  begin
    if OldVersionFound then
    begin
      // 双保险（运行时强制）：即使 Inno 因任何配置把 DirEdit 预填成旧路径，这里也覆盖为本次
      // 安装的默认位置，确保升级必然迁移到 {#MyAppDefaultDir}。静态侧由 UsePreviousAppDir=no 兜底。
      AppDir := ExpandConstant('{#MyAppDefaultDir}');
      WizardForm.DirEdit.Text := AppDir;
      Result := True;
    end
    else
      Result := False;
    Exit;
  end;
#if MyAppChannel == "T"
  // 测试包的"安装前检查"页保持显示（未被跳过）
  if PageID = PreCheckPage.ID then
    Result := False;
#endif
end;

function InitializeSetup(): Boolean;
{ 不弹窗。风味判定在此完成（GUI 与静默安装都会执行），保证静默安装也能复制到正确风味文件。
  静默安装且系统不支持（32 位 / 版本过低）时直接中止，避免装出空壳；
  GUI 安装不在这里中止，交给欢迎页 CurPageChanged 的红字提示（沿用原"不弹窗"设计）。 }
var
  f: String;
begin
  f := ClassifyOS();
  InstallFlavor := '';
  if f = 'M' then
    InstallFlavor := 'M'
  else if f = 'C' then
    InstallFlavor := 'C';
  if (f = 'X86') or (f = 'OLD') then
  begin
    if WizardSilent() then
    begin
      // 静默安装且系统不支持 → 直接中止，避免装出空壳
      Result := False;
      Exit;
    end;
    // GUI 安装不在这里中止，交给欢迎页 CurPageChanged 的红字提示
  end;
  Result := True;
end;

procedure InitializeWizard();
{ 创建向导内的校验/询问控件，替代 MsgBox 弹窗：
  - 欢迎页红字标签：系统需求不通过时显示原因并禁用"下一步"
  - 目录页：升级时跳过该页（见 ShouldSkipPage），安装统一落在默认位置（不再复用旧路径）
  - "安装前检查"页：仅测试包（T 通道）创建，确认测试风险；正式包不创建该页 }
begin
  // 欢迎页错误标签（系统校验失败时在父窗口显示）
  // 不能复用 WelcomeLabel2 的 Width/Height：高 DPI(150%) 下它们会把红字压成每行
  // 2~3 个汉字并向下溢出窗口底边（生产环境实测只看到"安装/目标/磁盘"）。
  // 改为：宽度按向导客户区计算、AutoSize=False + WordWrap=True 固定换行，
  // 高度按按钮高度取整倍（随 DPI 自动缩放），位置锚定在"下一步"按钮上方。
  SysCheckLabel := TLabel.Create(WizardForm);
  SysCheckLabel.Parent := WizardForm;
  SysCheckLabel.Left := WizardForm.WelcomeLabel2.Left;
  SysCheckLabel.Width := WizardForm.ClientWidth - SysCheckLabel.Left - 16;
  if SysCheckLabel.Width < 200 then
    SysCheckLabel.Width := 200;
  SysCheckLabel.WordWrap := True;
  SysCheckLabel.AutoSize := False;  // AutoSize+WordWrap 组合会横向裁字，必须关闭
  SysCheckLabel.Font.Color := clRed;
  SysCheckLabel.Font.Style := [fsBold];
  SysCheckLabel.Height := WizardForm.NextButton.Height * 4;  // 三行提示按四行预留
  SysCheckLabel.Top := WizardForm.NextButton.Top - SysCheckLabel.Height - 12;
  if SysCheckLabel.Top < WizardForm.WelcomeLabel2.Top + 40 then
    SysCheckLabel.Top := WizardForm.WelcomeLabel2.Top + 40;
  { 双保险：任何情况下都不让红字压到"下一步"按钮行 }
  if SysCheckLabel.Top + SysCheckLabel.Height > WizardForm.NextButton.Top - 8 then
    SysCheckLabel.Top := WizardForm.NextButton.Top - SysCheckLabel.Height - 8;
  SysCheckLabel.Visible := False;

  // 检测旧版本（不弹窗；升级判定依据 = 注册表检测到已安装）
  OldVersionFound := FindLakeViewUninstallPath(OldVersionUninstallPath, OldVersionName);

  // 升级：不复用旧安装路径做原地安装——本次安装统一落在 DefaultDirName（新默认位置）。
  // 因此这里禁止写 WizardForm.DirEdit.Text，让目录页保持 DefaultDirName（ShouldSkipPage 仍跳过该页）。

  // 兜底规范化：只有当 DirEdit 已被填充时才改写，避免把它写成空派生的 "\Lake View"。
  // （WizardForm.DirEdit.Text 若尚为空，稍后由 Inno 用 DefaultDirName 填充，本身已是完整正确路径。）
  // 注意：此处严禁调用 ExpandConstant('{app}')——{app} 在 InitializeWizard 阶段尚未初始化。
  if WizardForm.DirEdit.Text <> '' then
  begin
    AppDir := NormalizeAppDir(WizardForm.DirEdit.Text);
    WizardForm.DirEdit.Text := AppDir;
  end;

#if MyAppChannel == "T"
  // 安装前检查页（仅测试包需要）：用官方 TInputOptionWizardPage 封装（CreateInputOptionPage），
  // Add/Checked 由 Inno 内部自动管理布局与索引，不手工创建 TNewCheckListBox，
  // 从根上避免"手工记索引 + 空列表访问"这类脆弱点（此前曾因此崩溃）。
  PreCheckPage := CreateInputOptionPage(wpWelcome, '安装前检查',
    '请确认以下事项，然后点击"下一步"继续。', '', False, False);

  TestIdx := PreCheckPage.Add('我已知悉这是测试版本，仅供内部测试，不用于生产环境');
  PreCheckPage.Values[TestIdx] := False;

  // 页内状态/错误文本
  PreCheckMsg := TLabel.Create(PreCheckPage.Surface);
  PreCheckMsg.Parent := PreCheckPage.Surface;
  PreCheckMsg.Left := 0;
  PreCheckMsg.Top := 158;
  PreCheckMsg.Width := PreCheckPage.SurfaceWidth;
  PreCheckMsg.WordWrap := True;
  PreCheckMsg.Visible := False;
#endif
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  // 系统需求检查：在欢迎页（父窗口）内显示结果，失败则禁用"下一步"、不弹窗
  if CurPageID = wpWelcome then
  begin
    if not SysCheckDone then
    begin
      SysCheckDone := True;
      if not CheckSystemRequirements() then
      begin
        SysCheckLabel.Caption := SysCheckMsg;
        SysCheckLabel.Visible := True;
        WizardForm.NextButton.Enabled := False;
        WizardForm.CancelButton.Caption := '退出(&X)';
      end;
    end;
  end;

  // 不在 SelectTasks 页强制改写任何勾选状态：PDF / MD 的默认勾选由 [Tasks]
  // 的无 Flags 定义负责，升级沿用上次选择由 UsePreviousTasks=yes 负责，
  // 用户在向导里的真实选择优先。
end;

function NextButtonClick(CurPageID: Integer): Boolean;
{ 离开目录页时规范化安装目录（确保以 "\Lake View" 结尾）并判定是否自定义位置；
  T 通道的"安装前检查"页：未确认测试风险则红字阻断。
  旧版本卸载已改为 PrepareToInstall 中静默执行，不再在此询问。 }
begin
  Result := True;

  // 目录页：在离开时改写 DirEdit.Text，使最终 {app} 等于规范化后的 AppDir
  if CurPageID = wpSelectDir then
  begin
    AppDir := NormalizeAppDir(WizardForm.DirEdit.Text);
    WizardForm.DirEdit.Text := AppDir;
    IsCustomDir := (Uppercase(AppDir) <> Uppercase(ExpandConstant('{#MyAppDefaultDir}')));
    Result := True;
    Exit;
  end;

#if MyAppChannel == "T"
  if CurPageID = PreCheckPage.ID then
  begin
    PreCheckMsg.Visible := False;
    if not PreCheckPage.Values[TestIdx] then
    begin
      PreCheckMsg.Caption := '请勾选确认您已知悉测试版本风险后再继续。';
      PreCheckMsg.Font.Color := clRed;
      PreCheckMsg.Visible := True;
      Result := False;
      Exit;
    end;
  end;
#endif
end;

function IsOwnProgIdValue(const Value: String): Boolean;
{ 判断某个 `.ext` 默认值是否「明确由本产品写入」——卸载清理时逐值比对，绝不误删。
  注意：``Applications\view.exe`` 是 Windows 为「打开方式」自动生成的应用级
  ProgID，并不是我们写下的默认值，因此**不**列入此判定（它只在清 UserChoice 时用）。 }
var
  V: String;
begin
  V := Uppercase(Trim(Value));
  Result := (V = Uppercase('{#MyAppName}.PDF'))
         or (V = Uppercase('{#MyAppName}.MD'))
         or (V = Uppercase('{#MyAppName}.Text'))
         or (V = Uppercase('{#MyAppName}.Web'))
         or (V = Uppercase('{#MyAppName}.Image'))
         or (V = Uppercase('LakeView.Document'));
end;

procedure RemoveOwnAssociationValues;
{ 卸载清理：只删「本产品写入的值」，绝不删除 <ext> 键本身（可能含别家程序的数据）。
  覆盖 7 个关联扩展名 + 17 个图片扩展名：
    * ``HKCR\<ext>`` 与 ``HKCU\Software\Classes\<ext>`` 的默认值（逐值比对）；
    * 两侧 ``OpenWithProgIDs`` 下本产品的 4 个分组 ProgID / Lake View.Image /
      旧通用 LakeView.Document。
  为什么两侧都清：应用「设置 > 系统」页与启动自愈写的是 HKCU，且 HKCU 的优先级
  高于 HKCR，只清一侧会留下仍然生效的残留。 }
var
  Exts: TStringList;
  I: Integer;
  Ext, Key, Value: String;
begin
  Exts := TStringList.Create;
  try
    Exts.Add('.pdf');
    Exts.Add('.md');
    Exts.Add('.txt');
    Exts.Add('.html');
    Exts.Add('.htm');
    Exts.Add('.xhtml');
    Exts.Add('.mhtml');
    Exts.Add('.png');
    Exts.Add('.jpg');
    Exts.Add('.jpeg');
    Exts.Add('.jfif');
    Exts.Add('.bmp');
    Exts.Add('.gif');
    Exts.Add('.tiff');
    Exts.Add('.tif');
    Exts.Add('.webp');
    Exts.Add('.ico');
    Exts.Add('.pbm');
    Exts.Add('.pgm');
    Exts.Add('.ppm');
    Exts.Add('.wbmp');
    Exts.Add('.tga');
    Exts.Add('.svg');
    Exts.Add('.xpm');
    Exts.Add('.heic');
    Exts.Add('.heif');
    for I := 0 to Exts.Count - 1 do
    begin
      Ext := Exts[I];
      Key := 'Software\Classes\' + Ext;
      // HKCR\<ext> 默认值（仅当值确属本产品）
      if RegQueryStringValue(HKCR, Ext, '', Value) then
      begin
        if IsOwnProgIdValue(Value) then
          RegDeleteValue(HKCR, Ext, '');
      end;
      // HKCU\Software\Classes\<ext> 默认值（同上，逐值比对）
      if RegQueryStringValue(HKCU, Key, '', Value) then
      begin
        if IsOwnProgIdValue(Value) then
          RegDeleteValue(HKCU, Key, '');
      end;
      // 两侧 OpenWithProgIDs 下本产品的值（显式枚举，不按通配删除）
      RegDeleteValue(HKCR, Ext + '\OpenWithProgIDs', '{#MyAppName}.PDF');
      RegDeleteValue(HKCR, Ext + '\OpenWithProgIDs', '{#MyAppName}.MD');
      RegDeleteValue(HKCR, Ext + '\OpenWithProgIDs', '{#MyAppName}.Text');
      RegDeleteValue(HKCR, Ext + '\OpenWithProgIDs', '{#MyAppName}.Web');
      RegDeleteValue(HKCR, Ext + '\OpenWithProgIDs', '{#MyAppName}.Image');
      RegDeleteValue(HKCR, Ext + '\OpenWithProgIDs', 'LakeView.Document');
      RegDeleteValue(HKCU, Key + '\OpenWithProgIDs', '{#MyAppName}.PDF');
      RegDeleteValue(HKCU, Key + '\OpenWithProgIDs', '{#MyAppName}.MD');
      RegDeleteValue(HKCU, Key + '\OpenWithProgIDs', '{#MyAppName}.Text');
      RegDeleteValue(HKCU, Key + '\OpenWithProgIDs', '{#MyAppName}.Web');
      RegDeleteValue(HKCU, Key + '\OpenWithProgIDs', '{#MyAppName}.Image');
      RegDeleteValue(HKCU, Key + '\OpenWithProgIDs', 'LakeView.Document');
    end;
  finally
    Exts.Free;
  end;
end;

procedure InitializeUninstaller();
begin
  // 强制清理所有可能的右键菜单相关注册表项
  // 清理旧版本遗留的项
  RegDeleteKeyIncludingSubkeys(HKCR, '.pdf\shell\openwithlakeview');

  // 清理文件类型关联（含新增的 TXT / 网页 / 图片分组 ProgID）
  RegDeleteKeyIncludingSubkeys(HKCR, '{#MyAppName}.PDF');
  RegDeleteKeyIncludingSubkeys(HKCR, '{#MyAppName}.MD');
  RegDeleteKeyIncludingSubkeys(HKCR, '{#MyAppName}.Text');
  RegDeleteKeyIncludingSubkeys(HKCR, '{#MyAppName}.Web');
  RegDeleteKeyIncludingSubkeys(HKCR, '{#MyAppName}.Image');
  // 应用内「系统」页写入的 HKCU ProgID（5 个分组 ProgID + 废弃的旧通用 ProgID）
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\LakeView.Document');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\Lake View.PDF');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\Lake View.MD');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\Lake View.Text');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\Lake View.Web');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\Lake View.Image');
  // ⚠️ HKCR 是 HKLM\SOFTWARE\Classes 与 HKCU\Software\Classes 的合并视图，
  // `RegDeleteKeyIncludingSubkeys(HKCR, ...)` 在部分 Windows 版本上只删掉了子键、
  // 把「只剩一个默认值」的空壳根键留下（2026-12-11 一次真实卸载实测到）。
  // 这里再显式按 HKLM 删一遍，确保不留空壳。
  RegDeleteKeyIncludingSubkeys(HKLM, 'SOFTWARE\Classes\{#MyAppName}.PDF');
  RegDeleteKeyIncludingSubkeys(HKLM, 'SOFTWARE\Classes\{#MyAppName}.MD');
  RegDeleteKeyIncludingSubkeys(HKLM, 'SOFTWARE\Classes\{#MyAppName}.Text');
  RegDeleteKeyIncludingSubkeys(HKLM, 'SOFTWARE\Classes\{#MyAppName}.Web');
  RegDeleteKeyIncludingSubkeys(HKLM, 'SOFTWARE\Classes\{#MyAppName}.Image');
  RegDeleteKeyIncludingSubkeys(HKLM, 'SOFTWARE\Classes\LakeView.Document');
  // 关联备份（「取消勾选」时恢复原默认值用；1.5.0 起迁到独立命名空间）
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Lake View\AssocBackup');
  // 「Windows 默认应用」页用的可激活应用注册（ActivatableClasses）。
  // ⚠️ 必须显式删除：这些键带 uninsdeletevalue/uninsdeletekey 标记只清值不清
  // 子树，shell\open\command 与 DefaultIcon 会残留成空壳。
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\ActivatableClasses\Class\lakeview.viewer.1');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\ActivatableClasses\Class\lakeview.viewer.slideshow.1');
  // 已移除的自定义 URL 协议残留键（仅升级用户会有；新版不再注册任何协议）
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\lakeview');

  // 清理Applications下的关联
  RegDeleteKeyIncludingSubkeys(HKCR, 'Applications\{#MyAppExeName}');
  RegDeleteKeyIncludingSubkeys(HKLM, 'SOFTWARE\Classes\Applications\{#MyAppExeName}');

  // 清理OpenWithProgIDs（安装器只会为这 7 个扩展名写入本产品 ProgID）
  RegDeleteValue(HKCR, '.pdf\OpenWithProgIDs', '{#MyAppName}.PDF');
  RegDeleteValue(HKCR, '.md\OpenWithProgIDs', '{#MyAppName}.MD');
  RegDeleteValue(HKCR, '.txt\OpenWithProgIDs', '{#MyAppName}.Text');
  RegDeleteValue(HKCR, '.html\OpenWithProgIDs', '{#MyAppName}.Web');
  RegDeleteValue(HKCR, '.htm\OpenWithProgIDs', '{#MyAppName}.Web');
  RegDeleteValue(HKCR, '.xhtml\OpenWithProgIDs', '{#MyAppName}.Web');
  RegDeleteValue(HKCR, '.mhtml\OpenWithProgIDs', '{#MyAppName}.Web');

  // 逐值清理 7 个关联扩展名 + 17 个图片扩展名在 HKCR / HKCU 两侧的默认值与
  // OpenWithProgIDs 中本产品的值（只删值，不删 <ext> 键本身）。
  RemoveOwnAssociationValues;

  // 清理应用程序路径
  RegDeleteKeyIncludingSubkeys(HKA, 'SOFTWARE\Lake View');
end;
