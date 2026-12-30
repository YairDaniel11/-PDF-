# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

block_cipher = None

datas = [
    ('templates', 'templates'),
    ('static', 'static'),
    ('MyPdf.V1.0.0.4.Portable', 'MyPdf.V1.0.0.4.Portable'),
    ('tesseract', 'tesseract'),
]
datas += collect_data_files('fitz')
datas += collect_data_files('webview')

binaries = []
binaries += collect_dynamic_libs('fitz')

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        'webview',
        'webview.platforms.winforms',
        'clr',
        'pythonnet',
        'fitz',
        'flask',
        'jinja2',
        'werkzeug',
        'werkzeug.serving',
        'werkzeug.routing',
        'werkzeug.exceptions',
        'sqlite3',
        'tkinter',
        'tkinter.filedialog',
        'pytesseract',
        'pyautogui',
        'PIL',
        'PIL.Image',
        'pyscreeze',
        'pygetwindow',
        'sumatra_host',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['matplotlib', 'numpy', 'pandas', 'PyQt5', 'wx'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='מציג PDF מתקדם',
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
    icon='static/favicon.ico',
    uac_admin=False,
)
