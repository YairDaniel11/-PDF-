"""מסד הנתונים: קבצים, טקסט העמודים (FTS5), מועדפים והיסטוריה.

מבנה טבלת העמודים: rowid = מזהה_קובץ * PAGE_SPAN + מספר_עמוד.
כך מחיקה או החלפה של כל העמודים של קובץ היא טווח rowid אחד (מהיר),
ולא סריקה של כל הטבלה כמו בגרסה הקודמת.
"""
import contextlib
import sqlite3
import threading

SCHEMA_VERSION = 2
PAGE_SPAN = 1 << 20  # עד מיליון עמודים לקובץ

# מצב אינדוקס של קובץ
ST_PENDING = 0    # עוד לא אונדקס
ST_INDEXED = 1    # יש טקסט
ST_NO_TEXT = 2    # אין שכבת טקסט (כנראה ספר סרוק)
ST_ERROR = 3      # פגום, מוגן בסיסמה או קרס בקריאה

FLAG_REVERSED = 1  # הטקסט בקובץ שמור בסדר הפוך (ויזואלי) ותוקן באינדוקס
FLAG_OCR = 2       # הטקסט זוהה בזיהוי טקסט (OCR) מתוך ספר סרוק
FLAG_OCR_TRIED = 4  # ניסינו זיהוי טקסט ולא נמצא טקסט


def page_rowid(file_id, page_num):
    return file_id * PAGE_SPAN + page_num


def rowid_split(rowid):
    return rowid // PAGE_SPAN, rowid % PAGE_SPAN


def has_trigram():
    """הטוקנייזר trigram קיים מ-SQLite 3.34. בלעדיו נופלים ל-unicode61."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(c, tokenize='trigram')")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


TRIGRAM = has_trigram()
# detail=none: אינדקס קטן בהרבה (בערך 40% מגודל הטקסט). השאילתה בנויה כ-AND של
# שלשות אותיות, והבדיקה המדויקת נעשית אחר כך בביטוי רגולרי (search.py).
_PAGES_DDL = ("CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(content, tokenize='trigram', detail=none)"
              if TRIGRAM else
              "CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(content, tokenize='unicode61 remove_diacritics 2')")


class Database:
    def __init__(self, path):
        self.path = path
        self._write_lock = threading.Lock()
        self._init()

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=OFF")
        return conn

    @contextlib.contextmanager
    def read(self):
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def write(self):
        """כותב אחד בכל פעם, בטרנזקציה אחת. מונע "database is locked"."""
        with self._write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init(self):
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            cols = {r[1] for r in conn.execute("PRAGMA table_info(files)")}
            if cols and version < SCHEMA_VERSION:
                self._migrate_v1(conn, cols)
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT UNIQUE NOT NULL,
                    filename TEXT NOT NULL,
                    folder TEXT NOT NULL DEFAULT '',
                    mod_time REAL NOT NULL DEFAULT 0,
                    size INTEGER NOT NULL DEFAULT 0,
                    status INTEGER NOT NULL DEFAULT 0,
                    page_count INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    flags INTEGER NOT NULL DEFAULT 0,
                    error TEXT
                );
                CREATE INDEX IF NOT EXISTS files_status ON files(status);
                CREATE TABLE IF NOT EXISTS favorites (path TEXT PRIMARY KEY, added REAL);
                CREATE TABLE IF NOT EXISTS history (
                    path TEXT PRIMARY KEY, last_access REAL, page INTEGER NOT NULL DEFAULT 1);
            """)
            conn.execute(_PAGES_DDL)
            conn.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _migrate_v1(conn, cols):
        """מעבר מגרסה 1.4: הטקסט נבנה מחדש (נרמול חדש), מועדפים והיסטוריה נשמרים."""
        conn.execute("DROP TABLE IF EXISTS pages")
        for name, ddl in (("folder", "TEXT NOT NULL DEFAULT ''"),
                          ("size", "INTEGER NOT NULL DEFAULT 0"),
                          ("status", "INTEGER NOT NULL DEFAULT 0"),
                          ("page_count", "INTEGER NOT NULL DEFAULT 0"),
                          ("attempts", "INTEGER NOT NULL DEFAULT 0"),
                          ("flags", "INTEGER NOT NULL DEFAULT 0"),
                          ("error", "TEXT")):
            if name not in cols:
                conn.execute("ALTER TABLE files ADD COLUMN %s %s" % (name, ddl))
        conn.execute("UPDATE files SET status=0, attempts=0, mod_time=0")
        hcols = {r[1] for r in conn.execute("PRAGMA table_info(history)")}
        if hcols and "page" not in hcols:
            conn.execute("ALTER TABLE history ADD COLUMN page INTEGER NOT NULL DEFAULT 1")
        fcols = {r[1] for r in conn.execute("PRAGMA table_info(favorites)")}
        if fcols and "added" not in fcols:
            conn.execute("ALTER TABLE favorites ADD COLUMN added REAL")

    # ---------- עמודים ----------
    @staticmethod
    def delete_pages(conn, file_id):
        conn.execute("DELETE FROM pages WHERE rowid BETWEEN ? AND ?",
                     (page_rowid(file_id, 0), page_rowid(file_id, PAGE_SPAN - 1)))

    def clear_index(self):
        with self.write() as conn:
            conn.execute("DROP TABLE IF EXISTS pages")
            conn.execute(_PAGES_DDL)
            conn.execute("UPDATE files SET status=0, attempts=0, page_count=0, error=NULL")
        # VACUUM מחוץ לטרנזקציה: מקטין את הקובץ בדיסק אחרי המחיקה.
        with self._write_lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
            finally:
                conn.close()
