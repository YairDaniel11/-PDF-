"""סריקת תיקיות ואינדוקס טקסט.

קריאת ה-PDF רצה בתהליכים נפרדים (ProcessPoolExecutor) ולא בחוטים:
PyMuPDF לא בטוחה לשימוש מכמה חוטים, ובתהליכים נפרדים קובץ פגום שמפיל
את MuPDF מפיל רק את התהליך שלו. הכתיבה למסד נעשית מחוט אחד בלבד.
"""
import concurrent.futures as cf
import json
import logging
import os
import threading

import database as dbm
from textnorm import final_letter_counts, looks_reversed, normalize, reverse_lines

log = logging.getLogger("indexer")

MAX_ATTEMPTS = 2  # קובץ שהפיל את תהליך הקריאה פעמיים מסומן כשגוי


# ---------------- נתיבים ----------------
def norm_path(p):
    p = os.path.normpath(os.path.expanduser(p)).replace("\\", "/")
    if len(p) > 1 and p.endswith("/") and not p.endswith(":/"):
        p = p[:-1]
    return p


def _cmp(p):
    return os.path.normcase(p).replace("\\", "/")


def dedupe_roots(paths):
    """מסיר כפילויות ותיקיות שכבר כלולות בתיקייה אחרת ברשימה."""
    out = []
    for p in sorted({norm_path(x) for x in paths if x}, key=len):
        c = _cmp(p)
        if any(c == _cmp(r) or c.startswith(_cmp(r).rstrip("/") + "/") for r in out):
            continue
        out.append(p)
    return out


def is_under(path, roots):
    c = _cmp(path)
    for r in roots:
        rc = _cmp(r).rstrip("/")
        if c == rc or c.startswith(rc + "/"):
            return True
    return False


# ---------------- קריאת PDF (בתהליך נפרד) ----------------
def _lower_priority():
    """תהליכי הקריאה רצים בעדיפות נמוכה כדי לא להאט את המחשב."""
    try:
        if os.name == "nt":
            import ctypes
            BELOW_NORMAL = 0x00004000
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), BELOW_NORMAL)
        else:
            os.nice(10)
    except Exception:
        pass


def extract_pdf_text(path):
    """מחזיר (סטטוס, מספר_עמודים, [(עמוד, טקסט_מנורמל)], שגיאה, דגלים).

    דגל FLAG_REVERSED: הטקסט בקובץ שמור בסדר הפוך ותוקן לפני האינדוקס."""
    try:
        import pymupdf as fitz
    except ImportError:  # גרסאות ישנות של PyMuPDF
        import fitz
    try:
        fitz.TOOLS.mupdf_display_errors(False)
    except Exception:
        pass
    try:
        with fitz.open(path) as doc:
            if doc.needs_pass:
                return dbm.ST_ERROR, 0, [], "מוגן בסיסמה", 0
            raw = []
            count = doc.page_count
            starts = ends = 0
            for i in range(count):
                try:
                    text = doc.load_page(i).get_text("text")
                except Exception:
                    continue
                if text and text.strip():
                    s, e = final_letter_counts(text)
                    starts += s
                    ends += e
                    raw.append((i + 1, text))
            reversed_doc = looks_reversed(counts=(starts, ends))
            pages = []
            for n, text in raw:
                text = normalize(reverse_lines(text) if reversed_doc else text)
                if len(text) > 3:
                    pages.append((n, text))
            flags = dbm.FLAG_REVERSED if reversed_doc else 0
            return (dbm.ST_INDEXED if pages else dbm.ST_NO_TEXT), count, pages, None, flags
    except Exception as e:
        return dbm.ST_ERROR, 0, [], str(e)[:300], 0


OCR_DPI = 250


def extract_ocr_text(path, tessdata, lang):
    """זיהוי טקסט בספר סרוק בעזרת Tesseract שמובנה ב-PyMuPDF.
    צריך רק את קובץ השפה (למשל heb.traineddata) בתיקייה tessdata."""
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    try:
        fitz.TOOLS.mupdf_display_errors(False)
    except Exception:
        pass
    try:
        with fitz.open(path) as doc:
            if doc.needs_pass:
                return dbm.ST_ERROR, 0, [], "מוגן בסיסמה", dbm.FLAG_OCR_TRIED
            pages = []
            for i in range(doc.page_count):
                try:
                    page = doc.load_page(i)
                    tp = page.get_textpage_ocr(language=lang, dpi=OCR_DPI, full=True, tessdata=tessdata)
                    text = normalize(page.get_text("text", textpage=tp))
                except Exception:
                    continue
                if len(text) > 3:
                    pages.append((i + 1, text))
            if not pages:
                return dbm.ST_NO_TEXT, doc.page_count, [], None, dbm.FLAG_OCR_TRIED
            return dbm.ST_INDEXED, doc.page_count, pages, None, dbm.FLAG_OCR | dbm.FLAG_OCR_TRIED
    except Exception as e:
        return dbm.ST_NO_TEXT, 0, [], str(e)[:300], dbm.FLAG_OCR_TRIED


def ocr_languages(tessdata):
    """רשימת קובצי השפה שיש בתיקייה (בלי הסיומת)."""
    try:
        return sorted(f[:-12] for f in os.listdir(tessdata) if f.endswith(".traineddata"))
    except OSError:
        return []


# ---------------- המנוע ----------------
class Indexer:
    def __init__(self, db, tree_file, ocr=None):
        self.db = db
        self.tree_file = tree_file
        # ocr: פונקציה שמחזירה (תיקיית tessdata, שפה) כשזיהוי טקסט מופעל, או None
        self.ocr = ocr
        self._scan_lock = threading.Lock()
        self._index_lock = threading.Lock()
        self._stop = threading.Event()
        self.scan_status = {"is_scanning": False, "done": False, "total_files": 0, "error": None}
        self.index_status = {"is_indexing": False, "done": False, "processed": 0,
                             "total_files": 0, "current": "", "errors": 0, "no_text": 0,
                             "ocr": False, "ocr_found": 0}

    # ----- סריקה -----
    def scan(self, root_paths):
        if not self._scan_lock.acquire(blocking=False):
            return False
        self.scan_status.update(is_scanning=True, done=False, error=None)
        try:
            self._scan(dedupe_roots(root_paths))
        except Exception as e:
            log.exception("scan failed")
            self.scan_status["error"] = str(e)
        finally:
            self.scan_status.update(is_scanning=False, done=True)
            self._scan_lock.release()
        return True

    def _scan(self, roots):
        with self.db.read() as conn:
            known = {r["path"]: (r["id"], r["mod_time"], r["size"])
                     for r in conn.execute("SELECT id, path, mod_time, size FROM files")}

        found = {}
        for root in roots:
            if not os.path.isdir(root):
                continue
            stack = [root]
            while stack:
                d = stack.pop()
                try:
                    it = os.scandir(d)
                except OSError:
                    continue
                with it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                stack.append(e.path)
                            elif e.name.lower().endswith(".pdf") and e.is_file():
                                st = e.stat()
                                p = e.path.replace("\\", "/")
                                found[p] = (e.name, os.path.dirname(p), st.st_mtime, st.st_size)
                        except OSError:
                            continue
                self.scan_status["total_files"] = len(found)

        inserts, updates, deletes = [], [], []
        for p, (name, folder, mtime, size) in found.items():
            old = known.get(p)
            if old is None:
                inserts.append((p, name, folder, mtime, size))
            elif old[1] != mtime or old[2] != size:
                updates.append((old[0], mtime, size))
        deletes = [v[0] for p, v in known.items() if p not in found]

        with self.db.write() as conn:
            conn.executemany("INSERT OR IGNORE INTO files (path, filename, folder, mod_time, size) "
                             "VALUES (?,?,?,?,?)", inserts)
            for fid, mtime, size in updates:
                dbm.Database.delete_pages(conn, fid)
                conn.execute("UPDATE files SET mod_time=?, size=?, status=0, attempts=0, "
                             "page_count=0, error=NULL WHERE id=?", (mtime, size, fid))
            for fid in deletes:  # בגרסה הקודמת הטקסט של קבצים שנמחקו נשאר לתמיד
                dbm.Database.delete_pages(conn, fid)
                conn.execute("DELETE FROM files WHERE id=?", (fid,))

        with self.db.read() as conn:
            rows = conn.execute("SELECT id, path, filename, status FROM files").fetchall()
        tree = build_tree(rows, roots)
        tmp = self.tree_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"tree": tree, "count": len(rows), "roots": roots}, f, ensure_ascii=False)
        os.replace(tmp, self.tree_file)
        log.info("scan: %d files (+%d ~%d -%d)", len(found), len(inserts), len(updates), len(deletes))

    # ----- אינדוקס -----
    def stop(self):
        self._stop.set()

    def index(self):
        if not self._index_lock.acquire(blocking=False):
            return False
        self._stop.clear()
        st = self.index_status
        st.update(is_indexing=True, done=False, processed=0, current="", errors=0, no_text=0,
                  ocr=False, ocr_found=0)
        try:
            self._index()
            if not self._stop.is_set():
                self._ocr_pass()
        except Exception:
            log.exception("index failed")
        finally:
            st.update(is_indexing=False, done=True, current="")
            self._index_lock.release()
        return True

    def _ocr_pass(self):
        """ספרים סרוקים: זיהוי טקסט, רק אם המשתמש הפעיל ויש קובץ שפה."""
        opts = self.ocr() if self.ocr else None
        if not opts:
            return
        tessdata, lang = opts
        with self.db.read() as conn:
            tasks = [(r["id"], r["path"], r["filename"], r["mod_time"]) for r in conn.execute(
                "SELECT id, path, filename, mod_time FROM files WHERE status=? AND (flags & ?)=0 ORDER BY size",
                (dbm.ST_NO_TEXT, dbm.FLAG_OCR_TRIED))]
        if not tasks:
            return
        st = self.index_status
        st.update(ocr=True, processed=0, total_files=len(tasks), current="")
        # זיהוי טקסט כבד: מעט תהליכים, כדי שהמחשב יישאר זמין
        workers = max(1, min((os.cpu_count() or 2) // 2, 2))
        self._run_pool(tasks, workers, lambda t: (extract_ocr_text, t[1], tessdata, lang))

    def _index(self):
        st = self.index_status
        with self.db.read() as conn:
            tasks = [(r["id"], r["path"], r["filename"], r["mod_time"]) for r in conn.execute(
                "SELECT id, path, filename, mod_time FROM files WHERE status=0 ORDER BY size")]
        st["total_files"] = len(tasks)
        if not tasks:
            return
        workers = max(1, min((os.cpu_count() or 2) - 1, 4))
        self._run_pool(tasks, workers, lambda t: (extract_pdf_text, t[1]))

    def _run_pool(self, tasks, workers, job):
        """מריץ עבודה על רשימת קבצים בתהליכים נפרדים, ושורד קריסה של תהליך."""
        ocr_mode = self.index_status.get("ocr")
        queue = list(reversed(tasks))  # pop() מהסוף = הקטנים קודם
        while queue and not self._stop.is_set():
            pool = cf.ProcessPoolExecutor(max_workers=workers, initializer=_lower_priority)
            running = {}
            broken = False
            try:
                while (queue or running) and not self._stop.is_set():
                    while queue and len(running) < workers * 2:
                        t = queue.pop()
                        fn, *args = job(t)
                        running[pool.submit(fn, *args)] = t
                    done, _ = cf.wait(list(running), timeout=0.5, return_when=cf.FIRST_COMPLETED)
                    for fut in done:
                        t = running.pop(fut)
                        try:
                            result = fut.result()
                        except cf.process.BrokenProcessPool:
                            broken = True
                            self._crashed(t)
                            continue
                        except Exception as e:
                            result = (dbm.ST_ERROR, 0, [], str(e)[:300], 0)
                        self._store(t, result)
                    if broken:
                        # התהליך קרס: כל הקבצים שהיו בתהליך נחשבים לניסיון כושל אחד
                        for t in running.values():
                            self._crashed(t)
                        running.clear()
                        break
            finally:
                pool.shutdown(wait=not broken, cancel_futures=True)
            if not broken:
                break
            with self.db.read() as conn:  # בונים מחדש את התור ממה שעוד ממתין
                if ocr_mode:
                    sql = ("SELECT id, path, filename, mod_time FROM files WHERE status=%d AND (flags & %d)=0 "
                           "ORDER BY size DESC" % (dbm.ST_NO_TEXT, dbm.FLAG_OCR_TRIED))
                else:
                    sql = "SELECT id, path, filename, mod_time FROM files WHERE status=0 ORDER BY size DESC"
                queue = [(r["id"], r["path"], r["filename"], r["mod_time"]) for r in conn.execute(sql)]

    def _crashed(self, t):
        fid = t[0]
        with self.db.write() as conn:
            if self.index_status.get("ocr"):  # קריסה בזיהוי טקסט: לא מנסים שוב את הספר הזה
                conn.execute("UPDATE files SET flags=flags|? WHERE id=?", (dbm.FLAG_OCR_TRIED, fid))
                return
            conn.execute("UPDATE files SET attempts=attempts+1 WHERE id=?", (fid,))
            conn.execute("UPDATE files SET status=?, error=? WHERE id=? AND attempts>=?",
                         (dbm.ST_ERROR, "הקובץ הפיל את מנוע הקריאה", fid, MAX_ATTEMPTS))
        log.warning("reader crashed on %s", t[1])

    def _store(self, t, result):
        fid, path, name, mtime = t
        status, count, pages, err, flags = result
        st = self.index_status
        with self.db.write() as conn:
            row = conn.execute("SELECT mod_time FROM files WHERE id=?", (fid,)).fetchone()
            if row is None or row["mod_time"] != mtime:
                return  # הקובץ נמחק או השתנה בזמן הקריאה; ייקרא שוב בסריקה הבאה
            dbm.Database.delete_pages(conn, fid)
            if pages:
                conn.executemany("INSERT INTO pages(rowid, content) VALUES (?,?)",
                                 [(dbm.page_rowid(fid, n), txt) for n, txt in pages])
            conn.execute("UPDATE files SET status=?, page_count=?, error=?, flags=? WHERE id=?",
                         (status, count, err, flags, fid))
        st["processed"] += 1
        st["current"] = name
        if flags & dbm.FLAG_OCR:
            st["ocr_found"] += 1
        if status == dbm.ST_ERROR:
            st["errors"] += 1
            log.info("index error %s: %s", path, err)
        elif status == dbm.ST_NO_TEXT:
            st["no_text"] += 1


def build_tree(rows, roots):
    """עץ תיקיות: כל שורש הוא תיקייה עליונה. קבצים מסומנים לפי מצב האינדוקס."""
    tree = []
    by_root = {}
    for r in roots:
        node = {"name": os.path.basename(r.rstrip("/")) or r, "type": "folder", "path": r, "children": []}
        by_root[r] = node
        tree.append(node)
    croots = sorted(((_cmp(r).rstrip("/") + "/", r) for r in roots), key=lambda x: -len(x[0]))
    folders = {}
    for row in rows:
        p = row["path"]
        cp = _cmp(p)
        root = next((r for c, r in croots if cp.startswith(c)), None)
        if root is None:
            continue
        rel = p[len(root.rstrip("/")) + 1:]
        parts = rel.split("/")
        parent = by_root[root]
        acc = root.rstrip("/")
        for part in parts[:-1]:
            acc = acc + "/" + part
            node = folders.get(acc)
            if node is None:
                node = {"name": part, "type": "folder", "path": acc, "children": []}
                folders[acc] = node
                parent["children"].append(node)
            parent = node
        parent["children"].append({"name": row["filename"], "type": "file", "id": row["id"],
                                   "s": row["status"]})
    return tree
