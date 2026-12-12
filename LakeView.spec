# -*- mode: python ; coding: utf-8 -*-
#
# onefile 备用打包配置（产出单个 view.exe）。
#
# 正式发布包请使用 lake_view.spec：LakeViewInstaller.iss 只消费它的
# onedir 产物 dist\view\，本文件不参与安装程序生成。
#
# 若修改本文件，请与 lake_view.spec 保持同步，尤其注意：
#   - hiddenimports 必须包含 'fitz'：gui/pdf_renderer.py 顶层 import fitz，
#     缺少它会导致打包后的 exe 启动即崩溃；
#   - icon 与 EXE 名称按本配置的定位保持为 view。

a = Analysis(
    ['viewer.py'],
    pathex=[],
    binaries=[],
    datas=[('view_icon.ico', '.'),
          ('pdf_icon.ico', '.'),
          ('error_icon.png', '.'),
          ('stop_icon.png', '.')],
    hiddenimports=['fitz', 'pymupdf'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='view',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['view_icon.ico'],
    version='version_info.py',
)
