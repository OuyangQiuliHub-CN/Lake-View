# -*- mode: python ; coding: utf-8 -*-

import glob
import os
import sys
import sysconfig

# M(PyQt6/Py3.13) 与 C(PyQt5/Py3.8) 双风味共用本 spec：解释器环境里可能同时装着
# 两个 Qt 绑定（如 M 的 venv 也装了 PyQt5），而源码里有 PyQt5/PyQt6 兼容回退 import，
# PyInstaller 会把两者都收进依赖图并因"禁止双 Qt 绑定"直接中止。这里按运行本 spec
# 的解释器版本判定本风味想要的绑定，排除另一个。
if sys.version_info < (3, 9):
    _qt_excludes = ['PyQt6']   # C 风味：Win7/PyQt5
else:
    # M 风味：PySide6（LGPL）。**必须同时排除 PyQt6 与 PyQt5** —— PyQt6 是
    # GPL-3.0-only，一旦被误打包会直接破坏本项目的 AGPL-3.0 合规。
    _qt_excludes = ['PyQt6', 'PyQt5']


def _collect_heif_binaries():
    """收集 pillow_heif 的二进制依赖（HEIF/HEIC 解码必需）。

    ``pillow_heif`` 把 ``libheif-<hash>.dll``（libheif 本体）和
    ``_pillow_heif.cp313-win_amd64.pyd``（扩展模块）**平铺在 site-packages
    根目录**，不在 ``pillow_heif`` 包内，因此 PyInstaller 的
    ``collect_dynamic_libs('pillow_heif')`` 抓不到它们，必须手动按文件名收集。
    环境里没有 pillow_heif（如 C 风味 Win7 包）时只打印一行提示，不中止构建。

    Returns:
        list: ``(源文件绝对路径, 目标目录)`` 二元组列表，直接喂给 Analysis.binaries。
    """
    candidates = []
    for key in ('purelib', 'platlib'):
        path = sysconfig.get_paths().get(key)
        if path and path not in candidates:
            candidates.append(path)
    found = []
    seen = set()
    patterns = ('libheif*.dll', '_pillow_heif*.pyd', 'libheif*.pyd')
    for root in candidates:
        for pattern in patterns:
            for src in sorted(glob.glob(os.path.join(root, pattern))):
                if src in seen:
                    continue
                seen.add(src)
                found.append((src, '.'))
    if not found:
        print('[spec] 未找到 libheif/_pillow_heif 二进制：'
              'HEIF/HEIC 解码将在冻结包中不可用（其余格式不受影响）')
    else:
        for src, _dst in found:
            print('[spec] 打包 HEIF 依赖: %s' % os.path.basename(src))
    return found


def _media_hiddenimports():
    """惰性导入的媒体依赖：只声明当前环境里**实际存在**的模块。

    ``pillow_heif``（HEIF/HEIC 解码）与 ``QtMultimedia``（实况照片播放）都是
    运行时才 import，PyInstaller 静态分析看不到，需要显式 hiddenimport；但
    不同风味环境未必都装了它们，直接写死会让 PyInstaller 报
    "Hidden import not found"。这里先用 ``find_spec`` 探测再声明。

    Returns:
        list: 需要在 Analysis.hiddenimports 里兜底的模块名列表。
    """
    import importlib.util
    wanted = ['pillow_heif', 'PIL', 'PIL.Image', 'utils.native_encode',
              'lakeview_native']
    if sys.version_info < (3, 9):
        wanted += ['PyQt5.QtMultimedia', 'PyQt5.QtMultimediaWidgets']
    else:
        wanted += ['PySide6.QtMultimedia', 'PySide6.QtMultimediaWidgets']
        # ⚠️ GPU 加速视口（QOpenGLWidget）在 PySide6 里位于独立模块
        #    PySide6.QtOpenGLWidgets，是**运行时惰性导入**，静态分析看不到。
        #    漏打会造成：qt_module("OpenGLWidgets") 返回 None → 上层若没判空
        #    就抛 AttributeError → gui.lake_view 整体导入失败 →
        #    viewer.py 拿不到 _IMAGE_EXTS → 图片被误判为"不支持的文件格式"
        #    （2026-12-12 真实踩过）。
        wanted += ['PySide6.QtOpenGLWidgets']
        # 打印对话框用 QtPrintSupport（gui/print_page.py）
        wanted += ['PySide6.QtPrintSupport']
    out = []
    for name in wanted:
        try:
            if importlib.util.find_spec(name) is not None:
                out.append(name)
            else:
                print('[spec] 跳过不存在的可选模块: %s' % name)
        except Exception:
            print('[spec] 跳过无法探测的可选模块: %s' % name)
    return out


def _collect_native_binaries():
    """收集 1.6.0 Rust 缩略图编码扩展（``lakeview_native*.pyd``）。

    ``maturin`` 装进 venv 后，.pyd 位于 site-packages 根目录；PyInstaller
    静态分析看不到惰性 import，必须显式收集。未构建/未安装时只 print 警告，
    构建不失败——运行时 ``utils.native_encode`` 会自动回退纯 Python 实现。

    Returns:
        list: ``(源文件绝对路径, 目标目录)`` 二元组列表。
    """
    candidates = []
    for key in ('purelib', 'platlib'):
        path = sysconfig.get_paths().get(key)
        if path and path not in candidates:
            candidates.append(path)
    found = []
    seen = set()
    for root in candidates:
        for pattern in ('lakeview_native*.pyd', 'lakeview_native*.dll'):
            for src in sorted(glob.glob(os.path.join(root, pattern))):
                if src in seen:
                    continue
                seen.add(src)
                found.append((src, '.'))
    if not found:
        print('[spec] 未找到 lakeview_native*.pyd：缩略图编码将回退纯 Python 实现')
    else:
        for src, _dst in found:
            print('[spec] 打包原生扩展: %s' % os.path.basename(src))
    return found


a = Analysis(
    ['viewer.py'],
    pathex=[],
    binaries=_collect_heif_binaries() + _collect_native_binaries(),
    # 把 view_icon.ico 打进 onedir 根目录：运行时 _setup_app_icon 用 QIcon(ico_path)
    # 加载多尺寸图标（任务栏/任务管理器需要 16/32/48/256 多尺寸，单尺寸会空白）。
    # 注意 icon= 仅把图标嵌进 exe 的 Windows 资源，QIcon(exe_path) 在 Qt 下读不出来，
    # 所以必须额外把 .ico 文件也带上。
    datas=[('view_icon.ico', '.'),
          ('pdf_icon.ico', '.'),
          ('md_icon.ico', '.'),
          ('txt_icon.ico', '.'),
          ('image_icon.ico', '.'),
          ('web_icon.ico', '.'),
          ('error_icon.png', '.'),
          ('stop_icon.png', '.')],
    # 语言包（.lag）**不在这里打**：build.py 的 build_lang_packs() 在
    # PyInstaller 之后把 .lag 复制进 dist/view-M/langs/ 与 _internal/langs/。
    # 若在此处再放一份，langs/*.json 源数据也会被打进安装包（用户看到多余文件），
    # 且 .lag 会重复两份、互相覆盖。
    # C 风味（Py3.8 / <3.12）的 setuptools 内置 jaraco.context 在模块顶部无条件
    # `from backports import tarfile`；PyInstaller 不会自动收集命名空间包 backports，
    # 必须显式 hiddenimport，否则冻结后启动报 ModuleNotFoundError: No module named 'backports'。
    # M 风味（Py3.14.7 / >=3.12）走标准库 tarfile 分支，无需此包。
    hiddenimports=['fitz', 'pymupdf']
                 + (['backports', 'backports.tarfile'] if sys.version_info < (3, 9) else [])
                 # Phase 2 缩略图预读子进程 / 客户端（懒导入，静态分析可能漏，显式兜底）
                 + ['gui.thumbnail_service', 'utils.thumbnail_worker', 'utils.eco_qos']
                 # B4/B5 设置对话框与文件关联模块（惰性/间接导入，静态分析可能漏）
                 + ['gui.settings_dialog', 'utils.file_association']
                 # 多语言翻译表：utils/i18n.py 里用 try/except 动态 import，
                 # PyInstaller 静态分析不会收录，必须显式兜底，否则打包后
                 # 繁中/英文界面直接退化成简体（而且不报错，很难发现）。
                 + ['utils.i18n', 'utils.i18n_zh_TW', 'utils.i18n_en']
                 # 现代通知（语言包安装后询问是否应用）：winrt 是运行时动态
                 # 加载的 WinRT 绑定，PyInstaller 扫不到，漏了 Toast 全失效。
                 + ['utils.toast',
                    'winrt.windows.ui.notifications',
                    'winrt.windows.data.xml.dom']
                 # SOCKS4/5 代理（PySocks 的 urllib handler 是运行期动态导入）
                 + ['socks', 'sockshandler', 'utils.proxy']
                 # 开始页「最近打开」缩略图缓存（开始页懒导入，静态分析可能漏）
                 + ['utils.thumb_cache']
                 # GPU 能力探测（ctypes，禁 import Qt，仅在设置页/主窗口懒导入）
                 + ['utils.gpu_caps', 'gui.mica_backdrop']
                 # HTML 查看（PySide6 WebEngine）懒导入：静态分析收集不到，
                 # 必须显式 hiddenimport 触发 PyInstaller 的 QtWebEngine 钩子
                 # （该钩子负责打包 QtWebEngineProcess.exe 与相关资源）。
                 + ['PySide6.QtWebEngineWidgets', 'PySide6.QtWebEngineCore',
                    'PySide6.QtWebChannel']
                 # HEIF/HEIC 解码（utils.image_decode 里惰性 import pillow_heif）
                 # 与实况照片播放（gui.image_renderer 里惰性 import QtMultimedia）
                 # 都是运行时才 import，静态分析看不到，显式兜底（按环境探测）。
                 + _media_hiddenimports(),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_qt_excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='view',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['view_icon.ico'],
    version='version_info.py',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='view',
)
