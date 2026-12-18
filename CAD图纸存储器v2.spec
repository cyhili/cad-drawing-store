# -*- mode: python ; coding: utf-8 -*-
# CAD图纸存储器 V2 打包配置
# 用法: pyinstaller CAD图纸存储器v2.spec
# 模式: onedir（文件夹模式，避免每次启动解包临时目录，大幅提升启动速度）
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = []
for _mod in ('tkinterdnd2', 'pystray', 'PIL'):
    tmp_ret = collect_all(_mod)
    datas += tmp_ret[0]
    binaries += tmp_ret[1]
    hiddenimports += tmp_ret[2]

a = Analysis(
    ['CAD图纸存储器v2.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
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
    [],
    exclude_binaries=True,
    name='CAD图纸存储器V2',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='CAD图纸存储器V2',
)
