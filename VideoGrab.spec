# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['vgrab.py'],
    pathex=[],
    binaries=[],
    datas=[('vgrab', 'vgrab')],
    hiddenimports=['vgrab.gui', 'vgrab.cli', 'vgrab.fetcher', 'vgrab.downloader', 'vgrab.extract', 'vgrab.util', 'vgrab.proxy', 'vgrab.sniffer', 'vgrab.certs', 'cryptography', 'cryptography.x509', 'cryptography.hazmat.primitives.ciphers'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['numpy', 'PIL', 'matplotlib', 'pandas', 'scipy', 'unittest', 'pydoc', 'test'],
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
    name='VideoGrab',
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
)
