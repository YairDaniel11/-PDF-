"""הגדרות ונתיבים. כל קבצי הנתונים נשמרים בתיקייה אחת (AppData)."""
import json
import os
import sys
import tempfile
import threading

APP_NAME = "AdvancedPDF"
VERSION = "2.0"
DEFAULT_PORT = 5001

DATA_DIR = os.environ.get("ADVANCEDPDF_DATA") or os.path.join(
    os.getenv("APPDATA") or os.path.expanduser("~"), "AdvancedPDF_Data")
os.makedirs(DATA_DIR, exist_ok=True)

DB_PATH = os.path.join(DATA_DIR, "library.db")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
TREE_FILE = os.path.join(DATA_DIR, "tree.json")
LOG_FILE = os.path.join(DATA_DIR, "app.log")
BROWSER_PROFILE = os.path.join(DATA_DIR, "browser-profile")
TESSDATA_DIR = os.path.join(DATA_DIR, "tessdata")  # קובצי שפה לזיהוי טקסט (OCR), אופציונלי

if getattr(sys, "frozen", False):
    BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

TEMPLATE_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")

DEFAULTS = {
    "root_paths": [],
    "theme_mode": 0,       # 0 בהירה, 1 כהה, 2 לילה (היפוך צבעים בתוך ה-PDF)
    "auto_index": True,    # אינדוקס ברקע מיד אחרי הסריקה
    "port": DEFAULT_PORT,
    "ocr_enabled": False,  # זיהוי טקסט בספרים סרוקים, רק אם המשתמש בחר
    "ocr_lang": "",        # ריק = מודל ברירת המחדל (דפוס ישן של HeOCR)
}

_lock = threading.Lock()


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    if not isinstance(cfg["root_paths"], list):
        cfg["root_paths"] = []
    cfg["root_paths"] = [p for p in cfg["root_paths"] if isinstance(p, str) and p.strip()]
    return cfg


def save_config(cfg):
    """כתיבה לקובץ זמני והחלפה, כדי שקריסה באמצע לא תשאיר הגדרות שבורות."""
    with _lock:
        fd, tmp = tempfile.mkstemp(dir=DATA_DIR, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            os.replace(tmp, CONFIG_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
