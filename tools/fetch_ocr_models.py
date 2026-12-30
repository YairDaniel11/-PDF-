"""מוריד את כל קובצי זיהוי הטקסט שהתוכנה מציעה ובודק את ה-sha256 שלהם.
משמש בבדיקות האוטומטיות, כדי לוודא שהכתובות עדיין תקינות.
    python tools/fetch_ocr_models.py <תיקייה>
"""
import hashlib
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server import OCR_MODELS  # noqa: E402


def main(dest):
    os.makedirs(dest, exist_ok=True)
    bad = 0
    for name, m in OCR_MODELS.items():
        with urllib.request.urlopen(m["url"], timeout=120) as r:
            data = r.read()
        digest = hashlib.sha256(data).hexdigest()
        ok = digest == m["sha"]
        print("%-18s %5.1f MB  %s" % (name, len(data) / 1e6, "ok" if ok else "SHA MISMATCH " + digest))
        if ok:
            with open(os.path.join(dest, name + ".traineddata"), "wb") as f:
                f.write(data)
        else:
            bad += 1
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main(sys.argv[1])
