"""מוריד את PDF.js (pdfjs-dist) מ-npm ומעתיק ל-static/vendor/pdfjs.

מריצים פעם אחת לפני הרצה מקוד המקור או לפני בנייה:
    python tools/fetch_pdfjs.py
הגרסה וה-sha256 קבועים, כך שהקובץ שירד תמיד זהה ונבדק.
"""
import hashlib
import io
import os
import shutil
import sys
import tarfile
import urllib.request

VERSION = "5.7.284"
URL = "https://registry.npmjs.org/pdfjs-dist/-/pdfjs-dist-%s.tgz" % VERSION
SHA256 = "f14db72530dec74fe666910e246242b9bb698df30f0e06622c4471b340a0413d"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "static", "vendor", "pdfjs")

# מקור בתוך החבילה -> יעד. משתמשים בגרסת legacy, שעובדת גם בדפדפנים ישנים יותר.
FILES = {
    "legacy/build/pdf.min.mjs": "pdf.min.mjs",
    "legacy/build/pdf.worker.min.mjs": "pdf.worker.min.mjs",
    "legacy/web/pdf_viewer.mjs": "pdf_viewer.mjs",
    "legacy/web/pdf_viewer.css": "pdf_viewer.css",
    "LICENSE": "LICENSE",
}
DIRS = {
    "legacy/web/images/": "images/",
    "cmaps/": "cmaps/",
    "standard_fonts/": "standard_fonts/",
    "wasm/": "wasm/",
    "iccs/": "iccs/",
}


def main(tgz_path=None):
    if tgz_path:
        with open(tgz_path, "rb") as f:
            data = f.read()
    else:
        print("downloading", URL)
        with urllib.request.urlopen(URL, timeout=120) as r:
            data = r.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != SHA256:
        sys.exit("sha256 mismatch: %s" % digest)
    if os.path.isdir(DEST):
        shutil.rmtree(DEST)
    os.makedirs(DEST)
    count = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile() or not m.name.startswith("package/"):
                continue
            name = m.name[len("package/"):]
            if ".." in name.split("/"):
                continue
            target = FILES.get(name)
            if target is None:
                for src, dst in DIRS.items():
                    if name.startswith(src) and "/" not in name[len(src):]:
                        target = dst + name[len(src):]
                        break
            if target is None:
                continue
            out = os.path.join(DEST, *target.split("/"))
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with tar.extractfile(m) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            count += 1
    with open(os.path.join(DEST, "VERSION"), "w") as f:
        f.write(VERSION + "\n")
    print("pdf.js %s: %d files -> %s" % (VERSION, count, DEST))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
