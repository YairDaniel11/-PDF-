# -*- mode: python ; coding: utf-8 -*-
# בנייה:  python tools/fetch_pdfjs.py  ואז  python -m PyInstaller AdvancedPDF.spec --noconfirm
# תיקייה (onedir) ולא קובץ יחיד: עולה מהר יותר ומקבל פחות אזעקות שווא מאנטי־וירוס.
import os

datas = [
    ("templates", "templates"),
    ("static", "static"),
]
assert os.path.exists(os.path.join("static", "vendor", "pdfjs", "pdf.min.mjs")), \
    "PDF.js חסר: הריצו קודם python tools/fetch_pdfjs.py"

a = Analysis(
    ["app.py"],
    datas=datas,
    hiddenimports=["server", "indexer", "database", "search", "textnorm", "config",
                   "tkinter", "tkinter.filedialog"],
    excludes=["matplotlib", "numpy", "pandas", "PyQt5", "PySide6", "wx", "IPython", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="AdvancedPDF",
    console=False,
    icon=os.path.join("static", "favicon.ico") if os.path.exists(os.path.join("static", "favicon.ico")) else None,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="AdvancedPDF", upx=False)
