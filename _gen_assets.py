# 临时脚本：重建 setup/_assets 的使用条款与自述文件（UTF-8 BOM，用后归档）
# 内容按项目记录的约定要点重建：无分隔线字符、空行分隔、64 位声明、双风味/双通道差异。
import os

OUT = r"D:\Project\Lake View\setup\_assets"
os.makedirs(OUT, exist_ok=True)

EULA = """Lake View 使用条款与开源许可协议

版本 1.7.0（首个正式发布版）
版权所有 (c) 2026 OuyangQiuli。

本软件采用 **GNU Affero General Public License v3 or later（AGPL-3.0-or-later）**
开源发布。安装或使用本软件前，请仔细阅读以下条款。安装、复制或以其他方式使用
本软件，即表示您同意接受 AGPL-3.0 的全部条款约束；若不同意，请取消安装并删除本软件。

一、许可授予

OuyangQiuli 依 AGPL-3.0 授予您使用、复制、修改与再分发本软件的自由。
您可以将其用于任何目的，包括商业用途。

二、copyleft 义务（与普通开源许可的关键差别，请务必阅读）

1. 源代码提供：分发本软件的二进制时，您**必须**同时以 AGPL-3.0 向每一位
   接收者提供本程序的**完整对应源代码**（含您做出的修改）。安装目录内已附带
   LICENSE 与 THIRD-PARTY-NOTICES.md，官方发布页同时提供源码包。
2. 网络交互条款（AGPL 第 13 条）：若您把本软件**通过网络**提供给用户使用
   （例如部署为在线服务），必须向这些用户提供本程序的完整对应源代码。
3. 衍生作品：以本程序为基础的修改版本，须同样以 AGPL-3.0 授权并提供源码。

三、知识产权

本软件（含程序、图标、界面与文档）的知识产权归 OuyangQiuli 所有，
受著作权法及国际条约保护。本协议未明确授予的权利均予保留。

四、第三方组件

本软件基于以下开源组件构建，它们依各自条款授权（完整清单见安装目录内的
THIRD-PARTY-NOTICES.md）：

  · PySide6 / Qt for Python（LGPL-3.0）与 shiboken6（LGPL-3.0）
  · Qt 本体（LGPL-3.0）
  · PyMuPDF（AGPL-3.0）
  · libheif（LGPL-2.1-or-later）
  · pillow（MIT-CMU）、pillow-heif（BSD-3-Clause）
  · pywin32（PSF）、charset-normalizer（MIT）

构建期使用的 PyInstaller 附带 **Bootloader 例外**，明确允许打包并分发专有程序，
不构成本程序的 GPL 义务。

五、禁止事项

1. 不得删除或修改软件内任何版权与许可标识；
2. 不得将本软件用于任何违法违规用途；
3. 不得以违反 AGPL-3.0 的方式分发本软件或衍生作品。

六、免责声明

本软件按"现状"提供，不附任何明示或默示的保证，包括但不限于适销性、
特定用途适用性与不侵权的保证。您须自行承担使用本软件的全部风险。

七、责任限制

在法律允许的最大范围内，OuyangQiuli 不对因使用或无法使用本软件而导致的
任何直接、间接、附带、特殊或惩罚性损失承担责任。

八、其他

AGPL-3.0 全文见安装目录内的 LICENSE 或 https://www.gnu.org/licenses/agpl-3.0.txt 。
如对本协议有任何疑问，请联系发布者 OuyangQiuli（ouyang_developer2018@outlook.com）。
"""

COMMON_TAIL = """安装说明

1. 运行安装程序，按向导提示选择安装目录（默认 C:\\Program Files\\Lake\\Lake View）；
2. 可在向导中勾选创建桌面快捷方式、关联 PDF 文件；
3. 安装前请关闭正在运行的 Lake View。

卸载说明

通过"设置 - 应用 - 安装的应用"中的卸载项，或开始菜单中的卸载快捷方式即可完成卸载。
"""

README_M = """Lake View PDF 查看器 自述文件

版本信息

版本：1.3.0（构建代号 26H9，构建号 20260920）
发布者：OuyangQiuli

软件简介

Lake View 是一款桌面 PDF 查看器，支持 PDF 文件关联、页面渲染与缩放、打印等基础能力。

系统要求

操作系统：Windows 10 及以上（64 位，x64 / ARM64），不支持 32 位（x86）系统。
运行环境：本版本基于 PyQt6 构建，无需额外安装运行库。

版本说明

本包为 M 版（正式版），面向 Windows 10 及以上用户；Windows 7–8.1 请改用 C 版安装包。
"""

README_C = """Lake View PDF 查看器 自述文件

版本信息

版本：1.2.0（构建代号 26H9，构建号 20260920）
发布者：OuyangQiuli

软件简介

Lake View 是一款桌面 PDF 查看器，支持 PDF 文件关联、页面渲染与缩放、打印等基础能力。

系统要求

操作系统：Windows 7–8.1（64 位，x64），不支持 32 位（x86）系统，Windows 10 及以上请改用 M 版安装包。
运行环境：本版本基于 PyQt5 构建，无需额外安装运行库。

版本说明

本包为 C 版（Win7 兼容版），面向 Windows 7–8.1 用户；基于 PyQt5 与 PyMuPDF 构建。
"""

TEST_NOTICE = """

测试版本提示

本包为测试版本（Test），仅供内部测试使用，不用于生产环境；可能存在不稳定因素，请勿覆盖正式版本的重要使用环境。
"""

def write(name, text):
    """写入资源文件；**已存在则跳过**。

    ⚠️ 本脚本只是「文件被外部清理误删时」的兜底生成器，它内嵌的模板文本会
    逐渐落后于真实文档（例如自述文件已经从「1.3.0 PDF 查看器」更新到
    「1.7.0 全格式文档查看器」，而模板还是旧的）。
    真源是版本库里的 `setup/_assets/*.txt`，因此这里**绝不覆盖已存在的文件**
    —— 否则 build.py 的自愈逻辑一跑就把新版文档冲回旧模板。
    """
    p = os.path.join(OUT, name)
    if os.path.exists(p):
        print("kept(已存在):", p)
        return
    with open(p, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(text)
    print("written:", p)

write("使用条款.txt", EULA)
write("自述文件.txt", README_M + COMMON_TAIL)
write("自述文件_M_R.txt", README_M + COMMON_TAIL)
write("自述文件_M_T.txt", README_M + TEST_NOTICE + COMMON_TAIL)
write("自述文件_C_R.txt", README_C + COMMON_TAIL)
write("自述文件_C_T.txt", README_C + TEST_NOTICE + COMMON_TAIL)
print("done")
