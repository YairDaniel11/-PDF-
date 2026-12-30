"""שרת Flask מקומי. מאזין רק ל-127.0.0.1.

הגנות:
  * קבצים מוגשים רק לפי מזהה מתוך הספרייה, אף פעם לא לפי נתיב חופשי.
  * בקשות מאתרים אחרים נחסמות (בדיקת Host, Origin ו-Sec-Fetch-Site),
    כך שדף זדוני בדפדפן לא יכול להפעיל פעולות או לקרוא נתונים.
  * כל פעולה שמשנה משהו היא POST עם JSON.
"""
import io
import logging
import os
import sys
import threading
import time

from flask import Flask, abort, jsonify, render_template, request, send_file
from werkzeug.exceptions import HTTPException

import config
import database as dbm
import indexer as idx
import search as srch

log = logging.getLogger("server")
_fitz_lock = threading.Lock()  # PyMuPDF לא בטוחה לכמה חוטים


_HF = "https://huggingface.co/HeOCR/%s/resolve/%s/%s.traineddata"
# קובצי שפה לזיהוי טקסט. כולם רצים ב-Tesseract שמובנה ב-PyMuPDF, בלי התקנה נוספת.
# מודלי HeOCR (heocr.org) הם כוונון של המודל העברי של Tesseract על סריקות עבריות, ברישיון Apache-2.0.
# הכתובות קבועות לגרסה מסוימת, וכל קובץ נבדק ב-sha256 לפני שמירה.
OCR_MODELS = {
    "heocr_oldprint": {
        "title": "דפוס ישן (HeOCR)", "desc": "ספרי קודש וספרים ישנים סרוקים", "mb": 5.7,
        "url": _HF % ("heocr-tess-oldprint", "57d1addb7dd5bfc4c1ef94c0862f4a75990a75ba", "heocr-tess-oldprint-v1.2"),
        "sha": "a60a51ca5764d02b632d43dde2dd04dd307d4e055f44eab098a5daca2c927ebf"},
    "heocr_modern": {
        "title": "מודרני (HeOCR)", "desc": "ספרים ומסמכים חדשים", "mb": 5.7,
        "url": _HF % ("heocr-tess-modern", "e1467be8efaba0b2878a31d878eb2085eb70548c", "heocr-tess-modern-v1.0"),
        "sha": "17b957f3998d334efda3208bdd49e334e7c4d4da760291e73fec7b013d5ca680"},
    "heocr_pointed": {
        "title": "מנוקד (HeOCR)", "desc": "טקסט עם ניקוד", "mb": 5.7,
        "url": _HF % ("heocr-tess-pointed", "729d1dd7202b29dae8985bcaa229788aa13c0256", "heocr-tess-pointed-v1.0"),
        "sha": "55440680250a183c875211ae18d5b502cccfe761ef3fbd9121a1fda236418bdb"},
    "heocr_literature": {
        "title": "ספרות (HeOCR)", "desc": "ספרות וטקסט רציף", "mb": 5.7,
        "url": _HF % ("heocr-tess-literature", "ccac07846d66dcf6d408df3633a561916ea0b6b8", "heocr-tess-literature-v1.1"),
        "sha": "bd371300fb4b33c13a5c9cf17f40da9e36e1cc05e2430ced3ddb92ac7fc95083"},
    "heb": {
        "title": "Tesseract הרגיל", "desc": "המודל העברי המקורי של Tesseract", "mb": 3.7,
        "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/e12c65a915945e4c28e237a9b52bc4a8f39a0cec/heb.traineddata",
        "sha": "dbaa827aea6bc21215638447f17783a1004987c2d0bf5573d111fee397abdae5"},
}
DEFAULT_OCR_MODEL = "heocr_oldprint"


def ocr_options(cfg):
    """(תיקיית tessdata, שפה) אם זיהוי טקסט מופעל ויש קובץ שפה מתאים, אחרת None."""
    if not cfg.get("ocr_enabled"):
        return None
    lang = cfg.get("ocr_lang") or DEFAULT_OCR_MODEL
    have = set(idx.ocr_languages(config.TESSDATA_DIR))
    parts = [x for x in lang.split("+") if x]
    if not parts or not all(x in have for x in parts):
        return None
    return config.TESSDATA_DIR, "+".join(parts)


class State:
    def __init__(self, db, indexer, cfg, port):
        self.db = db
        self.indexer = indexer
        self.cfg = cfg
        self.port = port
        self.last_heartbeat = time.time()
        self.pdfjs = os.path.exists(os.path.join(config.STATIC_DIR, "vendor", "pdfjs", "pdf.min.mjs"))


def _fix_mimetypes():
    """ב-Windows הרישום לפעמים ממפה .js ל-text/plain ו-.mjs לשום דבר, ואז הדפדפן
    מסרב לטעון את המציג. קובעים את הסוגים במפורש."""
    import mimetypes
    for ext, kind in ((".js", "text/javascript"), (".mjs", "text/javascript"), (".css", "text/css"),
                      (".wasm", "application/wasm"), (".svg", "image/svg+xml"), (".json", "application/json"),
                      (".ico", "image/x-icon")):
        mimetypes.add_type(kind, ext)


def create_app(state):
    _fix_mimetypes()
    app = Flask(__name__, template_folder=config.TEMPLATE_DIR, static_folder=config.STATIC_DIR)
    app.config["JSON_AS_ASCII"] = False
    app.json.ensure_ascii = False
    allowed_hosts = {"127.0.0.1:%d" % state.port, "localhost:%d" % state.port}

    # ---------- אבטחה ----------
    @app.before_request
    def guard():
        if request.host not in allowed_hosts:
            abort(403)  # הגנה מפני DNS rebinding
        site = request.headers.get("Sec-Fetch-Site")
        if site and site not in ("same-origin", "none"):
            abort(403)
        origin = request.headers.get("Origin")
        if origin and origin not in ("http://" + h for h in allowed_hosts):
            abort(403)
        if request.method == "POST" and not request.is_json:
            abort(415)

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        if resp.mimetype == "text/html":
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                "worker-src 'self' blob:; font-src 'self' data: blob:; connect-src 'self'; object-src 'none'; "
                "frame-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def body():
        return request.get_json(silent=True) or {}

    def file_row(fid):
        with state.db.read() as conn:
            row = conn.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
        if row is None or not os.path.isfile(row["path"]):
            abort(404)
        if not idx.is_under(row["path"], idx.dedupe_roots(state.cfg["root_paths"])):
            abort(404)
        return row

    def book(path):
        """פרטי ספר לפי נתיב, למועדפים ולהיסטוריה (רק אם הוא עדיין בספרייה)."""
        with state.db.read() as conn:
            r = conn.execute("SELECT id, filename, folder FROM files WHERE path=?", (path,)).fetchone()
        return r

    # ---------- דפים ----------
    @app.route("/")
    def index():
        return render_template("index.html", version=config.VERSION, pdfjs=state.pdfjs)

    @app.route("/viewer")
    def viewer():
        return render_template("viewer.html", version=config.VERSION)

    @app.route("/favicon.ico")
    def favicon():
        if os.path.exists(os.path.join(config.STATIC_DIR, "favicon.ico")):
            return app.send_static_file("favicon.ico")
        return app.send_static_file("favicon.svg")

    # ---------- קבצים ----------
    @app.route("/file/<int:fid>")
    def get_file(fid):
        row = file_row(fid)
        # conditional=True תומך ב-Range: המציג טוען רק את החלקים שצריך
        resp = send_file(row["path"], mimetype="application/pdf", conditional=True,
                         download_name=row["filename"], max_age=0)
        resp.headers["Content-Disposition"] = "inline"
        return resp

    @app.route("/api/preview/<int:fid>/<int:page>")
    def preview(fid, page):
        """תמונת עמוד אחד, עם סימון מילות החיפוש. מהיר יותר מבניית PDF חדש."""
        row = file_row(fid)
        q = request.args.get("q", "")
        combine = request.args.get("combine", "phrase")
        terms = srch.page_terms(q, combine)
        try:
            import pymupdf as fitz
        except ImportError:  # גרסאות ישנות של PyMuPDF
            import fitz
        from textnorm import normalize
        with _fitz_lock:
            try:
                with fitz.open(row["path"]) as doc:
                    if page < 1 or page > doc.page_count:
                        abort(404)
                    pg = doc.load_page(page - 1)
                    if terms:
                        words = pg.get_text("words")
                        nterms = [t.split(" ") for t in terms]
                        flat = {w for t in nterms for w in t}
                        for w in words:
                            nw = normalize(w[4])
                            if nw and any(t in nw or t in nw[::-1] for t in flat):
                                annot = pg.add_highlight_annot(fitz.Rect(w[:4]))
                                annot.update()
                    zoom = max(0.5, min(2.5, 1100.0 / max(pg.rect.width, 1)))
                    pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), annots=True)
                    data = pix.tobytes("png")
            except HTTPException:
                raise
            except Exception:
                log.exception("preview failed")
                abort(500)
        return send_file(io.BytesIO(data), mimetype="image/png", max_age=300)

    # ---------- ספרייה ----------
    @app.route("/api/init")
    def api_init():
        return jsonify(paths=state.cfg["root_paths"], theme_mode=state.cfg["theme_mode"],
                       auto_index=state.cfg["auto_index"], version=config.VERSION, pdfjs=state.pdfjs)

    @app.route("/api/scan", methods=["POST"])
    def api_scan():
        def run():
            state.indexer.scan(state.cfg["root_paths"])
            if state.cfg.get("auto_index"):
                state.indexer.index()
        if not state.indexer.scan_status["is_scanning"]:
            threading.Thread(target=run, daemon=True).start()
        return jsonify(status="started")

    @app.route("/api/status")
    def api_status():
        with state.db.read() as conn:
            counts = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM files GROUP BY status")}
        return jsonify(scan=state.indexer.scan_status, index=state.indexer.index_status,
                       counts={"pending": counts.get(0, 0), "indexed": counts.get(1, 0),
                               "no_text": counts.get(2, 0), "error": counts.get(3, 0)})

    @app.route("/api/tree")
    def api_tree():
        try:
            with open(config.TREE_FILE, "rb") as f:
                data = f.read()
            return app.response_class(data, mimetype="application/json")
        except OSError:
            return jsonify(tree=[], count=0, roots=[])

    @app.route("/api/index/start", methods=["POST"])
    def api_index_start():
        if not state.indexer.index_status["is_indexing"]:
            threading.Thread(target=state.indexer.index, daemon=True).start()
        return jsonify(status="started")

    @app.route("/api/index/stop", methods=["POST"])
    def api_index_stop():
        state.indexer.stop()
        return jsonify(status="stopping")

    @app.route("/api/index/clear", methods=["POST"])
    def api_index_clear():
        state.indexer.stop()

        def run():
            for _ in range(600):  # מחכים שהאינדוקס ייעצר (עד דקה)
                if not state.indexer.index_status["is_indexing"]:
                    break
                time.sleep(0.1)
            state.db.clear_index()
        threading.Thread(target=run, daemon=True).start()
        return jsonify(status="ok")

    @app.route("/api/backup", methods=["POST"])
    def api_backup():
        """גיבוי עקבי של המסד (גם בזמן שהוא פתוח), בעזרת backup של SQLite."""
        dest = pick_file(save=True)
        if not dest:
            return jsonify(status="cancel")
        import sqlite3
        try:
            src = sqlite3.connect(state.db.path)
            out = sqlite3.connect(dest)
            with out:
                src.backup(out)
            out.close()
            src.close()
        except Exception as e:
            log.exception("backup failed")
            return jsonify(status="error", message=str(e))
        return jsonify(status="ok", path=dest)

    @app.route("/api/restore", methods=["POST"])
    def api_restore():
        src_path = pick_file(save=False)
        if not src_path:
            return jsonify(status="cancel")
        import sqlite3
        try:
            src = sqlite3.connect("file:%s?mode=ro" % src_path, uri=True)
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"files", "pages", "history", "favorites"} <= tables:
                src.close()
                return jsonify(status="error", message="הקובץ שנבחר אינו גיבוי של התוכנה")
            state.indexer.stop()
            for _ in range(300):
                if not state.indexer.index_status["is_indexing"]:
                    break
                time.sleep(0.1)
            with state.db._write_lock:
                dst = sqlite3.connect(state.db.path)
                src.backup(dst)
                dst.close()
            src.close()
            dbm.Database(state.db.path)  # הסבה אוטומטית אם הגיבוי מגרסה ישנה
        except Exception as e:
            log.exception("restore failed")
            return jsonify(status="error", message=str(e))
        threading.Thread(target=lambda: state.indexer.scan(state.cfg["root_paths"]), daemon=True).start()
        return jsonify(status="ok")

    # ---------- זיהוי טקסט (OCR), אופציונלי ----------
    @app.route("/api/ocr")
    def api_ocr():
        have = idx.ocr_languages(config.TESSDATA_DIR)
        models = [dict(name=k, title=v["title"], desc=v["desc"], mb=v["mb"], installed=k in have)
                  for k, v in OCR_MODELS.items()]
        extra = [x for x in have if x not in OCR_MODELS]  # קבצים שהמשתמש הוסיף בעצמו
        return jsonify(enabled=bool(state.cfg.get("ocr_enabled")),
                       lang=state.cfg.get("ocr_lang") or DEFAULT_OCR_MODEL,
                       models=models, extra=extra, languages=have,
                       ready=ocr_options(dict(state.cfg, ocr_enabled=True)) is not None,
                       folder=config.TESSDATA_DIR)

    @app.route("/api/ocr/download", methods=["POST"])
    def api_ocr_download():
        """מוריד את קובץ השפה העברית, ובודק שהוא זהה לקובץ המקורי (sha256)."""
        import hashlib
        import urllib.request
        name = body().get("lang", DEFAULT_OCR_MODEL)
        if name not in OCR_MODELS:
            abort(400)
        url, sha = OCR_MODELS[name]["url"], OCR_MODELS[name]["sha"]
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                data = r.read(50 * 1024 * 1024)
        except Exception as e:
            log.warning("ocr download failed: %s", e)
            return jsonify(status="error", message="ההורדה נכשלה. בדקו את החיבור לאינטרנט.")
        if hashlib.sha256(data).hexdigest() != sha:
            return jsonify(status="error", message="הקובץ שהורד אינו תקין.")
        os.makedirs(config.TESSDATA_DIR, exist_ok=True)
        tmp = os.path.join(config.TESSDATA_DIR, name + ".traineddata.tmp")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, os.path.join(config.TESSDATA_DIR, name + ".traineddata"))
        return jsonify(status="ok", languages=idx.ocr_languages(config.TESSDATA_DIR))

    @app.route("/api/ocr/folder", methods=["POST"])
    def api_ocr_folder():
        """פותח את תיקיית קובצי השפה, כדי להוסיף מודלים (למשל לכתב רש"י)."""
        os.makedirs(config.TESSDATA_DIR, exist_ok=True)
        try:
            import subprocess
            if os.name == "nt":
                os.startfile(config.TESSDATA_DIR)
            else:
                subprocess.Popen(["xdg-open", config.TESSDATA_DIR])
        except OSError:
            abort(500)
        return jsonify(status="ok")

    @app.route("/api/problems")
    def api_problems():
        with state.db.read() as conn:
            rows = conn.execute("SELECT id, filename, folder, status, error FROM files "
                                "WHERE status IN (2,3) ORDER BY status, folder, filename LIMIT 1000").fetchall()
        return jsonify([dict(r) for r in rows])

    # ---------- חיפוש ----------
    @app.route("/api/search")
    def api_search():
        q = request.args.get("q", "").strip()[:200]
        fid = request.args.get("file", type=int)
        res = srch.search(state.db, q, match=request.args.get("match", "word"),
                          combine=request.args.get("combine", "phrase"),
                          scope=request.args.get("scope") or None, file_id=fid,
                          spelling=request.args.get("spelling") == "1",
                          distance=request.args.get("distance", 10, type=int),
                          context=request.args.get("context", 30, type=int))
        res["indexing"] = state.indexer.index_status["is_indexing"]
        return jsonify(res)

    @app.route("/api/book/<int:fid>")
    def api_book(fid):
        row = file_row(fid)
        with state.db.read() as conn:
            h = conn.execute("SELECT page FROM history WHERE path=?", (row["path"],)).fetchone()
            fav = conn.execute("SELECT 1 FROM favorites WHERE path=?", (row["path"],)).fetchone()
        return jsonify(id=fid, name=row["filename"], folder=row["folder"], path=row["path"],
                       status=row["status"], pages=row["page_count"],
                       reversed=bool(row["flags"] & dbm.FLAG_REVERSED),
                       ocr=bool(row["flags"] & dbm.FLAG_OCR),
                       last_page=h["page"] if h else 1, favorite=bool(fav))

    @app.route("/api/reveal", methods=["POST"])
    def api_reveal():
        """פותח את התיקייה של הספר בסייר הקבצים, עם הקובץ מסומן."""
        row = file_row(int(body().get("id") or 0))
        path = os.path.normpath(row["path"])
        try:
            if os.name == "nt":
                import subprocess
                subprocess.Popen('explorer /select,"%s"' % path)
            elif sys.platform == "darwin":
                import subprocess
                subprocess.Popen(["open", "-R", path])
            else:
                import subprocess
                subprocess.Popen(["xdg-open", os.path.dirname(path)])
        except OSError:
            abort(500)
        return jsonify(status="ok")

    @app.route("/api/export.csv")
    def api_export():
        """רשימת כל הספרים בספרייה, לקובץ CSV שנפתח באקסל."""
        import csv
        names = {0: "ממתין לאינדוקס", 1: "נמצא בחיפוש", 2: "סרוק, בלי טקסט", 3: "שגיאה"}
        buf = io.StringIO()
        buf.write("\ufeff")  # BOM כדי שאקסל יציג עברית נכון
        w = csv.writer(buf)
        w.writerow(["שם הספר", "תיקייה", "עמודים", "גודל (MB)", "מצב"])
        with state.db.read() as conn:
            for r in conn.execute("SELECT filename, folder, page_count, size, status FROM files ORDER BY folder, filename"):
                w.writerow([r["filename"], r["folder"], r["page_count"] or "", round((r["size"] or 0) / 1048576, 1),
                            names.get(r["status"], "")])
        resp = app.response_class(buf.getvalue().encode("utf-8"), mimetype="text/csv")
        resp.headers["Content-Disposition"] = "attachment; filename=library.csv"
        return resp

    # ---------- מועדפים והיסטוריה ----------
    def _list(sql):
        out = []
        with state.db.read() as conn:
            for r in conn.execute(sql):
                b = conn.execute("SELECT id, filename, folder FROM files WHERE path=?", (r["path"],)).fetchone()
                out.append({"path": r["path"], "id": b["id"] if b else None,
                            "name": b["filename"] if b else os.path.basename(r["path"]),
                            "folder": b["folder"] if b else "",
                            "page": r["page"] if "page" in r.keys() else None})
        return out

    @app.route("/api/favorites")
    def api_favorites():
        return jsonify(_list("SELECT path FROM favorites ORDER BY added DESC"))

    @app.route("/api/favorites/toggle", methods=["POST"])
    def api_fav_toggle():
        fid = body().get("id")
        path = body().get("path")
        if fid:
            path = file_row(int(fid))["path"]
        if not path:
            abort(400)
        with state.db.write() as conn:
            if conn.execute("SELECT 1 FROM favorites WHERE path=?", (path,)).fetchone():
                conn.execute("DELETE FROM favorites WHERE path=?", (path,))
                added = False
            else:
                conn.execute("INSERT INTO favorites(path, added) VALUES (?,?)", (path, time.time()))
                added = True
        return jsonify(added=added)

    @app.route("/api/history")
    def api_history():
        return jsonify(_list("SELECT path, page FROM history ORDER BY last_access DESC LIMIT 50"))

    @app.route("/api/history/log", methods=["POST"])
    def api_history_log():
        b = body()
        row = file_row(int(b.get("id") or 0))
        page = max(1, int(b.get("page") or 1))
        with state.db.write() as conn:
            conn.execute("INSERT INTO history(path, last_access, page) VALUES (?,?,?) "
                         "ON CONFLICT(path) DO UPDATE SET last_access=excluded.last_access, page=excluded.page",
                         (row["path"], time.time(), page))
        return jsonify(status="ok")

    @app.route("/api/history/remove", methods=["POST"])
    def api_history_remove():
        path = body().get("path")
        if path:
            with state.db.write() as conn:
                conn.execute("DELETE FROM history WHERE path=?", (path,))
        return jsonify(status="ok")

    @app.route("/api/history/clear", methods=["POST"])
    def api_history_clear():
        with state.db.write() as conn:
            conn.execute("DELETE FROM history")
        return jsonify(status="ok")

    # ---------- הגדרות ----------
    @app.route("/api/settings", methods=["POST"])
    def api_settings():
        b = body()
        changed_paths = False
        if "paths" in b and isinstance(b["paths"], list):
            new = idx.dedupe_roots([p for p in b["paths"] if isinstance(p, str) and p.strip()])
            changed_paths = new != idx.dedupe_roots(state.cfg["root_paths"])
            state.cfg["root_paths"] = new
        if "theme_mode" in b and b["theme_mode"] in (0, 1, 2):
            state.cfg["theme_mode"] = b["theme_mode"]
        if "auto_index" in b:
            state.cfg["auto_index"] = bool(b["auto_index"])
        ocr_turned_on = False
        if "ocr_enabled" in b:
            ocr_turned_on = bool(b["ocr_enabled"]) and not state.cfg.get("ocr_enabled")
            state.cfg["ocr_enabled"] = bool(b["ocr_enabled"])
        if isinstance(b.get("ocr_lang"), str) and all(x.isalnum() or x in "_-+" for x in b["ocr_lang"]):
            if b["ocr_lang"] != state.cfg.get("ocr_lang"):
                ocr_turned_on = ocr_turned_on or bool(state.cfg.get("ocr_enabled"))
                with state.db.write() as conn:  # שפה אחרת: מנסים שוב את הספרים שלא זוהו
                    conn.execute("UPDATE files SET flags=flags & ~? WHERE status=?",
                                 (dbm.FLAG_OCR_TRIED, dbm.ST_NO_TEXT))
            state.cfg["ocr_lang"] = b["ocr_lang"]
        config.save_config(state.cfg)
        if ocr_turned_on and not changed_paths and ocr_options(state.cfg):
            threading.Thread(target=state.indexer.index, daemon=True).start()
        return jsonify(status="ok", paths=state.cfg["root_paths"], rescan=changed_paths)

    @app.route("/api/check_path", methods=["POST"])
    def api_check_path():
        p = body().get("path", "")
        ok = isinstance(p, str) and bool(p.strip()) and os.path.isdir(os.path.expanduser(p.strip()))
        return jsonify(ok=ok, path=idx.norm_path(p.strip()) if ok else "")

    @app.route("/api/browse", methods=["POST"])
    def api_browse():
        path = pick_folder()
        if path:
            return jsonify(status="ok", path=idx.norm_path(path))
        return jsonify(status="cancel")

    # ---------- חיים ----------
    @app.route("/api/ping")
    def api_ping():
        return jsonify(app=config.APP_NAME, version=config.VERSION)

    @app.route("/api/heartbeat", methods=["POST"])
    def api_heartbeat():
        state.last_heartbeat = time.time()
        return jsonify(status="ok")

    return app


def _tk_dialog(fn):
    """מריץ חלון בחירה של tkinter בחוט נפרד ומחכה לתשובה."""
    result = {}

    def run():
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            result["v"] = fn(root)
        finally:
            root.destroy()
    t = threading.Thread(target=run)
    t.start()
    t.join()
    return result.get("v") or ""


def pick_file(save):
    from tkinter import filedialog
    types = [("גיבוי מציג PDF", "*.db"), ("כל הקבצים", "*.*")]
    try:
        if save:
            return _tk_dialog(lambda r: filedialog.asksaveasfilename(
                parent=r, title="שמירת גיבוי האינדקס", defaultextension=".db", filetypes=types,
                initialfile="AdvancedPDF-backup-%s.db" % time.strftime("%Y-%m-%d")))
        return _tk_dialog(lambda r: filedialog.askopenfilename(parent=r, title="בחירת קובץ גיבוי", filetypes=types))
    except Exception:
        log.exception("file dialog failed")
        return ""


def pick_folder():
    """חלון בחירת תיקייה של Windows (דרך tkinter)."""
    try:
        if getattr(sys, "frozen", False):
            result = {}

            def ask():
                import tkinter as tk
                from tkinter import filedialog
                root = tk.Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                result["path"] = filedialog.askdirectory(title="בחירת תיקייה לספרייה")
                root.destroy()
            t = threading.Thread(target=ask)
            t.start()
            t.join()
            return result.get("path") or ""
        import subprocess
        code = ("import tkinter as tk, sys; from tkinter import filedialog; r=tk.Tk(); r.withdraw(); "
                "r.attributes('-topmost', True); p=filedialog.askdirectory(); r.destroy(); "
                "sys.stdout.buffer.write((p or '').encode('utf-8'))")
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
        return subprocess.check_output([sys.executable, "-c", code], **kw).decode("utf-8").strip()
    except Exception:
        log.exception("folder dialog failed")
        return ""
