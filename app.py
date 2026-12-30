import os
import sys
import time
import threading
import json
import sqlite3
import re
import io
import subprocess
import unicodedata
from urllib.parse import unquote
from concurrent.futures import ThreadPoolExecutor, as_completed
from flask import Flask, render_template, jsonify, send_from_directory, request, send_file, redirect
import fitz  # PyMuPDF

# ---------------- Configuration & Setup ----------------
DATA_DIR = os.path.join(os.getenv('APPDATA', os.getcwd()), "AdvancedPDF_Data")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "library.db")

def get_base_dir():
    """מחזיר את תיקיית הבסיס - עובד גם ב-EXE וגם ב-Python"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(sys.argv[0]))

def get_tesseract_path():
    """מוצא את נתיב Tesseract - מתוך ה-EXE או מהמחשב"""
    if getattr(sys, 'frozen', False):
        base = sys._MEIPASS
        bundled = os.path.join(base, 'tesseract', 'tesseract.exe')
        if os.path.exists(bundled):
            tessdata = os.path.join(base, 'tesseract', 'tessdata')
            os.environ['TESSDATA_PREFIX'] = tessdata
            return bundled
    base_dir = get_base_dir()
    for tp in [
        r'C:\Program Files\Tesseract-OCR\tesseract.exe',
        r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
        os.path.join(base_dir, 'tesseract', 'tesseract.exe'),
    ]:
        if os.path.exists(tp):
            tessdata = os.path.join(os.path.dirname(tp), 'tessdata')
            if os.path.exists(tessdata):
                os.environ['TESSDATA_PREFIX'] = tessdata
            return tp
    return None

def get_tessdata_path():
    """מוצא את תיקיית tessdata"""
    if getattr(sys, 'frozen', False):
        base = sys._MEIPASS
        bundled = os.path.join(base, 'tesseract', 'tessdata')
        if os.path.exists(bundled):
            return bundled
    base_dir = get_base_dir()
    for tp in [
        r'C:\Program Files\Tesseract-OCR\tessdata',
        os.path.join(base_dir, 'tesseract', 'tessdata'),
    ]:
        if os.path.exists(tp):
            return tp
    return None
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
TREE_FILE = os.path.join(DATA_DIR, "tree.json")
LAST_PAGES_FILE = os.path.join(DATA_DIR, "last_pages.json")
SEARCH_HISTORY_FILE = os.path.join(DATA_DIR, "search_history.json")

if getattr(sys, 'frozen', False):
    template_folder = os.path.join(sys._MEIPASS, 'templates')
    static_folder = os.path.join(sys._MEIPASS, 'static')
    app = Flask(__name__, template_folder=template_folder, static_folder=static_folder)
else:
    app = Flask(__name__, static_folder='static')

current_config = {'root_paths': [], 'theme_mode': 0, 'viewer_mode': 'builtin'}
scan_status = {'is_scanning': False, 'total_files': 0, 'done': False}
indexer_status = {'is_indexing': False, 'total_files': 0, 'processed': 0, 'current': '', 'done': False, 'stop_flag': False}
server_status = {'last_heartbeat': time.time()}

# ---------------- Database Helpers ----------------
def normalize_book_path(path):
    """מנרמל נתיב ספר לשמירה/קריאה עקבית במסד."""
    if not path:
        return ''
    try:
        p = str(path)
    except Exception:
        return ''
    p = unquote(p).replace('\\\\', '/').replace('\\', '/').strip()
    # הסרת תווי כיוון בלתי-נראים שעלולים לגרום לחוסר התאמה בין מחרוזות
    p = p.replace('\u200e', '').replace('\u200f', '').replace('\u202a', '').replace('\u202b', '').replace('\u202c', '')
    p = unicodedata.normalize('NFC', p)
    if p.startswith('/') and (len(p) < 2 or p[1] != '/'):
        p = 'D:' + p
    return p

def get_db_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn

def load_last_pages_map():
    try:
        if os.path.exists(LAST_PAGES_FILE):
            with open(LAST_PAGES_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}

def save_last_pages_map(data):
    try:
        with open(LAST_PAGES_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass

def get_last_page_from_file(normalized_path):
    pages = load_last_pages_map()
    v = pages.get(normalized_path, 1)
    try:
        v = int(v)
    except Exception:
        v = 1
    return v if v > 0 else 1

def upsert_last_page_in_file(normalized_path, page):
    pages = load_last_pages_map()
    old_v = pages.get(normalized_path, 1)
    try:
        old_v = int(old_v)
    except Exception:
        old_v = 1
    new_v = page if page > old_v else old_v
    pages[normalized_path] = new_v
    save_last_pages_map(pages)

def get_last_page_for_path(conn, normalized_path):
    """מחזיר עמוד אחרון, עם fallback לרשומות ישנות שלא נורמלו."""
    c = conn.cursor()
    row = c.execute("SELECT last_page FROM history WHERE path=?", (normalized_path,)).fetchone()
    if row and row['last_page']:
        try:
            return int(row['last_page'])
        except Exception:
            return 1

    # fallback: התאמה לפי נרמול בצד פייתון (ל-DB ישן עם נתיבים שונים)
    rows = c.execute("SELECT path, last_page FROM history").fetchall()
    best = 1
    for r in rows:
        rp = normalize_book_path(r['path'])
        if rp == normalized_path:
            try:
                lp = int(r['last_page']) if r['last_page'] else 1
            except Exception:
                lp = 1
            if lp > best:
                best = lp
    return best

def init_db():
    try:
        with get_db_connection() as conn:
            c = conn.cursor()
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            
            c.execute('''CREATE TABLE IF NOT EXISTS files (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            path TEXT UNIQUE, filename TEXT, mod_time REAL, scanned INTEGER DEFAULT 0)''')
            try:
                c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(file_id UNINDEXED, page_num UNINDEXED, content)")
            except Exception: pass
            c.execute('''CREATE TABLE IF NOT EXISTS favorites (path TEXT PRIMARY KEY)''')
            c.execute('''CREATE TABLE IF NOT EXISTS history (path TEXT PRIMARY KEY, last_access REAL, last_page INTEGER DEFAULT 1)''')
            # הוספת עמודה אם לא קיימת (למשתמשים עם DB ישן)
            try:
                c.execute("ALTER TABLE history ADD COLUMN last_page INTEGER DEFAULT 1")
            except Exception: pass
            conn.commit()
    except Exception as e:
        print(f"DB Init Error: {e}")
        
def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                current_config.update(json.load(f))
        except: pass

def save_config():
    try:
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(current_config, f)
    except: pass

# ---------------- File Scanning Logic ----------------
def scan_files_on_disk(root_paths):
    # הגנה: אם אין נתיבים, אל תמחק כלום מה-DB
    if not root_paths:
        return [], []

    valid_roots = []
    sorted_paths = sorted([os.path.normpath(p).replace('\\', '/') for p in root_paths], key=len)
    for p in sorted_paths:
        if not any(p.startswith(v + '/') for v in valid_roots) and p not in valid_roots:
            valid_roots.append(p)

    # שלב 1: קרא את ה-DB מהר ותסגור את החיבור
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT path, mod_time FROM files")
        db_files = {row['path']: row['mod_time'] for row in c.fetchall()}

    # שלב 2: סרוק את הדיסק ללא DB פתוח
    flat_list = []
    found_paths = set()
    to_insert = []
    to_update = []

    for root_p in valid_roots:
        if not os.path.exists(root_p): continue
        for root, _, files in os.walk(root_p):
            for f in files:
                if not f.lower().endswith('.pdf'): continue
                full_p = os.path.join(root, f).replace('\\', '/')
                found_paths.add(full_p)
                try: mtime = os.path.getmtime(full_p)
                except OSError: mtime = 0
                if full_p not in db_files:
                    to_insert.append((full_p, f, mtime))
                elif db_files[full_p] != mtime:
                    to_update.append((mtime, full_p))
                flat_list.append({'n': f, 'p': full_p, 'd': os.path.basename(root)})

    # שלב 3: כתוב ל-DB בפעולה אחת קצרה
    try:
        with get_db_connection() as conn:
            c = conn.cursor()
            if to_insert: c.executemany("INSERT OR IGNORE INTO files (path, filename, mod_time) VALUES (?,?,?)", to_insert)
            if to_update: c.executemany("UPDATE files SET mod_time=?, scanned=0 WHERE path=?", to_update)
            to_delete = [(p,) for p in db_files if p not in found_paths]
            if to_delete:
                # מחק מ-files וגם מ-pages (האינדקס)
                file_ids = []
                for (p,) in to_delete:
                    row = c.execute("SELECT id FROM files WHERE path=?", (p,)).fetchone()
                    if row:
                        file_ids.append((row[0],))
                c.executemany("DELETE FROM files WHERE path=?", to_delete)
                if file_ids:
                    c.executemany("DELETE FROM pages WHERE file_id=?", file_ids)
            conn.commit()
    except Exception as e:
        print(f"Disk Scan DB Write Error: {e}")

    return flat_list, valid_roots


def build_directory_tree(flat_list, valid_roots):
    tree = []
    for item in flat_list:
        parent_root = next((r for r in valid_roots if item['p'].startswith(r)), "")
        if parent_root:
            rel_path = os.path.relpath(item['p'], parent_root).replace('\\', '/')
        else:
            rel_path = item['n']

        parts = rel_path.split('/')
        curr_list = tree

        for part in parts[:-1]:
            found = next((c for c in curr_list if c.get('name') == part and c.get('type') == 'folder'), None)
            if not found:
                found = {'name': part, 'type': 'folder', 'children': []}
                curr_list.append(found)
            curr_list = found['children']

        curr_list.append({'name': item['n'], 'type': 'file', 'path': item['p']})

    return tree


def file_scan_worker():
    global scan_status
    scan_status.update({'is_scanning': True, 'done': False})
    try:
        flat_list, valid_roots = scan_files_on_disk(current_config['root_paths'])
        tree = build_directory_tree(flat_list, valid_roots)
        with open(TREE_FILE, 'w', encoding='utf-8') as f:
            json.dump({'tree': tree, 'flat': flat_list}, f)
    except Exception as e:
        print(f"Scan Worker Error: {e}")
    finally:
        scan_status.update({'done': True, 'is_scanning': False})


# ---------------- Indexing Logic (Multi-threaded) ----------------

PAGES_CHUNK_SIZE = 100   # כמה עמודים לכתוב ל-DB בכל פעם (מונע צבירת RAM)
MAX_PAGE_TEXT_LEN = 8000 # תו מקסימלי לעמוד (חוסך זיכרון ב-FTS)

def _flush_pages_batch(fid, batch, conn):
    """כותב batch של עמודים ל-DB ומרוקן את הרשימה."""
    if not batch:
        return
    c = conn.cursor()
    c.executemany("INSERT INTO pages VALUES (?,?,?)", batch)
    batch.clear()

def index_single_pdf(task):
    """
    סורק קובץ PDF אחד בצורה בטוחה לזיכרון:
    - כותב ל-DB בחתיכות (chunks) כדי שקבצים של 2000+ עמודים לא יצברו RAM.
    - פותח חיבור DB אחד לכל הקובץ ומשתמש ב-transaction אחד.
    - מגביל אורך טקסט לעמוד כדי למנוע שורות ענק ב-FTS.
    """
    fid, path, fname = task
    if indexer_status.get('stop_flag'):
        return False
    try:
        fitz.TOOLS.mupdf_display_errors(False)
        has_text = False

        with get_db_connection() as conn:
            conn.execute("PRAGMA synchronous=OFF")   # מהיר יותר בתוך transaction
            conn.execute("DELETE FROM pages WHERE file_id=?", (fid,))
            batch = []

            with fitz.open(path) as doc:
                for page_num, page in enumerate(doc, start=1):
                    if indexer_status.get('stop_flag'):
                        return False
                    try:
                        text = page.get_text("text")
                    except Exception:
                        continue
                    if text and len(text.strip()) > 3:
                        clean = re.sub(r'\s+', ' ', text).strip()
                        # חיתוך טקסט ארוך מדי
                        if len(clean) > MAX_PAGE_TEXT_LEN:
                            clean = clean[:MAX_PAGE_TEXT_LEN]
                        batch.append((fid, page_num, clean))
                        has_text = True

                    # כתיבה ל-DB כל PAGES_CHUNK_SIZE עמודים — מונע צבירת RAM
                    if len(batch) >= PAGES_CHUNK_SIZE:
                        _flush_pages_batch(fid, batch, conn)

            # כתיבת שארית
            _flush_pages_batch(fid, batch, conn)
            conn.execute("UPDATE files SET scanned=1 WHERE id=?", (fid,))

        return True
    except fitz.FileDataError:
        # קובץ פגום — נסמן כסרוק כדי שלא ינסה שוב
        try:
            with get_db_connection() as conn:
                conn.execute("UPDATE files SET scanned=1 WHERE id=?", (fid,))
        except Exception:
            pass
        return False
    except Exception:
        return False


def content_indexer_worker():
    """
    מנהל את תהליך האינדוקס הכולל:
    - מגביל threads לפי CPU ולא יותר מ-4 כדי למנוע נעילות DB.
    - מעבד קבצים מהקטן לגדול (קבצים קטנים מסתיימים מהר ומשחררים threads).
    - מבצע WAL checkpoint כל 500 קבצים כדי לשמור על DB קומפקטי.
    - מוסיף GC מפורש כדי לשחרר זיכרון של PyMuPDF.
    """
    import gc
    global indexer_status
    indexer_status.update({'is_indexing': True, 'processed': 0, 'done': False, 'stop_flag': False})
    try:
        with get_db_connection() as conn:
            c = conn.cursor()
            c.execute("SELECT id, path, filename FROM files WHERE scanned=0")
            tasks = [(t['id'], t['path'], t['filename']) for t in c.fetchall()]

        indexer_status['total_files'] = len(tasks)

        # מיון: קבצים קטנים קודם — threads מתפנים מהר יותר
        tasks.sort(key=lambda t: os.path.getsize(t[1]) if os.path.exists(t[1]) else 0)

        # מגבילים ל-4 threads מקסימום: יותר מזה גורם לנעילות DB ולצריכת RAM גבוהה
        cpu_count = os.cpu_count() or 2
        max_workers = max(2, min(cpu_count - 1, 4))

        checkpoint_counter = 0

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(index_single_pdf, task): task for task in tasks}
            for future in as_completed(futures):
                if indexer_status['stop_flag']:
                    executor.shutdown(wait=False, cancel_futures=True)
                    break

                indexer_status['processed'] += 1
                task_info = futures[future]
                indexer_status['current'] = task_info[2]
                checkpoint_counter += 1

                try:
                    future.result()
                except Exception:
                    pass

                # GC כל 50 קבצים — PyMuPDF משאיר אובייקטים בזיכרון
                if checkpoint_counter % 50 == 0:
                    gc.collect()

                # WAL checkpoint כל 500 קבצים — מונע ניפוח של קובץ ה-WAL
                if checkpoint_counter % 500 == 0:
                    try:
                        with get_db_connection() as conn:
                            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                    except Exception:
                        pass

    except Exception as e:
        print(f"Indexer Worker Error: {e}")
    finally:
        # checkpoint סופי לאחר סיום
        try:
            with get_db_connection() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        indexer_status.update({'done': True, 'is_indexing': False, 'current': ''})


def monitor_shutdown():
    start_time = time.time()
    while True:
        time.sleep(1)
        if time.time() - start_time < 15: continue
        if time.time() - server_status['last_heartbeat'] > 30: os._exit(0)

# ---------------- Flask Routes ----------------
@app.route('/favicon.ico')
def favicon():
    return send_from_directory(os.path.join(app.root_path, 'static'), 'favicon.ico', mimetype='image/x-icon')

@app.route('/pdfjs/<path:filename>')
def pdfjs_files(filename):
    """מגיש קבצי PDF.js"""
    pdfjs_dir = os.path.join(app.root_path, 'static', 'pdfjs')
    return send_from_directory(pdfjs_dir, filename)


@app.route('/')
def index():
    from flask import make_response
    resp = make_response(render_template('index.html'))
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp

@app.route('/scan_start')
def scan_start():
    if not scan_status['is_scanning']:
        t = threading.Thread(target=file_scan_worker, daemon=True)
        t.daemon = True
        t.start()
    return jsonify({'status': 'started'})

@app.route('/scan_status')
def get_scan_status():
    with get_db_connection() as conn:
        c = conn.cursor()
        count = c.execute("SELECT COUNT(id) FROM files").fetchone()[0]
    scan_status['total_files'] = count
    return jsonify(scan_status)


@app.route('/index_start')
def index_start():
    if not indexer_status['is_indexing']:
        threading.Thread(target=content_indexer_worker, daemon=True).start()
    return jsonify({'status': 'started'})


@app.route('/index_stop')
def index_stop():
    indexer_status['stop_flag'] = True
    return jsonify({'status': 'stopping'})


@app.route('/index_status')
def get_index_status():
    return jsonify(indexer_status)


@app.route('/index_report')
def index_report():
    """מחזיר דו"ח על מצב האינדקס"""
    with get_db_connection() as conn:
        c = conn.cursor()
        # סה"כ קבצים
        total = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        # קבצים שנסרקו בהצלחה (scanned=1)
        indexed = c.execute("SELECT COUNT(*) FROM files WHERE scanned=1").fetchone()[0]
        # קבצים שנכשלו (scanned=-1)
        failed = c.execute("SELECT COUNT(*) FROM files WHERE scanned=-1").fetchone()[0]
        # ממתינים (scanned=0)
        pending = c.execute("SELECT COUNT(*) FROM files WHERE scanned=0").fetchone()[0]
        # רשימת קבצים
        files = c.execute("""
            SELECT filename, path, scanned 
            FROM files 
            ORDER BY scanned ASC, filename ASC
        """).fetchall()
    
    return jsonify({
        'total': total,
        'indexed': indexed,
        'failed': failed,
        'pending': pending,
        'files': [{'name': f['filename'], 'path': f['path'], 'status': f['scanned']} for f in files]
    })


@app.route('/get_folders')
def get_folders():
    """מחזיר רשימת תיקיות ייחודיות מהספרייה"""
    with get_db_connection() as conn:
        c = conn.cursor()
        files = c.execute("SELECT path FROM files").fetchall()
    
    folders = set()
    for f in files:
        folder = '/'.join(f['path'].replace('\\', '/').split('/')[:-1])
        if folder:
            folders.add(folder)
    
    return jsonify({'folders': sorted(list(folders))})

@app.route('/clear_index')
def clear_index():
    # סימון לאינדקסר לעצור כדי שלא ינעל את בסיס הנתונים
    indexer_status['stop_flag'] = True 
    
    def do_clear():
        time.sleep(0.5) # המתנה קלה לשחרור נעילות קיימות
        try:
            conn = get_db_connection()
            c = conn.cursor()
            c.execute("DROP TABLE IF EXISTS pages")
            c.execute("CREATE VIRTUAL TABLE pages USING fts5(file_id UNINDEXED, page_num UNINDEXED, content)")
            c.execute("UPDATE files SET scanned=0")
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
            conn.close() # סגירת החיבור בסיום
        except Exception as e:
            print(f"Clear index error: {e}")
            
    threading.Thread(target=do_clear, daemon=True).start()
    return jsonify({'status': 'ok'})

@app.route('/search')
def search():
    q = request.args.get('q', '').strip()
    folders_param = request.args.get('folders', '')
    mode = request.args.get('mode', 'exact')          # exact | near | any
    near_dist = request.args.get('near_dist', '10')   # מרחק ל-NEAR
    prefix = request.args.get('prefix', '0')          # 1 = כתיב מלא/חסר (prefix search)
    strip_nikud = request.args.get('strip_nikud', '0') # 1 = התעלם מאותיות שימוש
    snippet_words = max(10, min(200, int(request.args.get('snippet_words', '40'))))

    if not q:
        return jsonify([])

    # הסרת ניקוד ואותיות שימוש אם נדרש
    def normalize(text):
        if strip_nikud == '1':
            # הסר ניקוד (U+05B0–U+05C7) ואותיות שימוש וכו'
            import unicodedata
            text = ''.join(c for c in text if not unicodedata.category(c) == 'Mn')
        return text

    q = normalize(q)

    # בניית שאילתת FTS5
    def build_fts_query(q, mode, near_dist, prefix):
        words = q.split()
        if not words:
            return '""'

        if prefix == '1':
            # כל מילה עם * בסוף — מוצא גם כתיב מלא וחסר
            words = [w.rstrip('*') + '*' for w in words]

        if mode == 'exact' or len(words) == 1:
            if len(words) == 1:
                return words[0] if prefix == '1' else f'"{q.replace(chr(34), chr(34)+chr(34))}"'
            return f'"{q.replace(chr(34), chr(34)+chr(34))}"'
        elif mode == 'near':
            terms = ' '.join(words)
            return f'NEAR({terms}, {near_dist})'
        elif mode == 'any':
            return ' OR '.join(words)
        return f'"{q}"'

    fts_q = build_fts_query(q, mode, near_dist, prefix)

    # סינון תיקיות
    selected_folders = []
    if folders_param:
        try:
            import json as _json
            selected_folders = _json.loads(folders_param)
        except:
            pass

    query = f"""SELECT f.path, f.filename, p.page_num, snippet(pages, 2, '<MARK>', '</MARK>', '...', {snippet_words}) as snip
               FROM pages p JOIN files f ON p.file_id = f.id WHERE p.content MATCH ? LIMIT 10000"""
    res = []
    try:
        conn = sqlite3.connect(DB_PATH, timeout=60.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        try:
            c = conn.cursor()
            c.execute(query, (fts_q,))
            rows = c.fetchall()
            for r in rows:
                if selected_folders:
                    path_normalized = r['path'].replace('\\', '/')
                    if not any(path_normalized.startswith(f.replace('\\', '/')) for f in selected_folders):
                        continue
                res.append({
                    'path': r['path'], 'name': r['filename'],
                    'folder': os.path.basename(os.path.dirname(r['path'])),
                    'page': r['page_num'], 'snippet': r['snip']
                })
        finally:
            conn.close()
    except Exception as e:
        print(f"Search error: {e}")
        return jsonify({'error': str(e)}), 500
    return jsonify(res)


@app.route('/fav_toggle', methods=['POST'])
def fav_toggle():
    path = (request.json or {}).get('path')
    if not path:  
        return jsonify({'status': 'error'}), 400
    added = False
    with get_db_connection() as conn:
        c = conn.cursor()
        try:
            c.execute("INSERT INTO favorites (path) VALUES (?)", (path,))
            added = True
        except sqlite3.IntegrityError:
            c.execute("DELETE FROM favorites WHERE path=?", (path,))
        conn.commit()
    return jsonify({'status': 'ok', 'added': added})


@app.route('/fav_list')
def fav_list():
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT path FROM favorites")
        res = [{'path': r['path'], 'name': os.path.basename(r['path'])} for r in c.fetchall()]
    return jsonify(res)


@app.route('/history_log', methods=['POST'])
def history_log():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        try:
            data = json.loads((request.get_data(cache=False) or b'{}').decode('utf-8'))
        except Exception:
            data = {}
    path = normalize_book_path((data or {}).get('path'))
    if path:
        with get_db_connection() as conn:
            c = conn.cursor()
            c.execute("INSERT OR REPLACE INTO history (path, last_access, last_page) VALUES (?, ?, COALESCE((SELECT last_page FROM history WHERE path=?), 1))", (path, time.time(), path))
            conn.commit()
    return jsonify({'status': 'ok'})


@app.route('/save_page', methods=['POST'])
def save_page():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        try:
            data = json.loads((request.get_data(cache=False) or b'{}').decode('utf-8'))
        except Exception:
            data = {}
    path = normalize_book_path(data.get('path', ''))
    page = data.get('page', 1)
    print(f"[save_page] path='{path}' page={page}")
    if not path or not page:
        return jsonify({'status': 'ok'})
    try:
        page = int(page)
    except Exception:
        page = 1
    if page < 1:
        page = 1

    with get_db_connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(history)").fetchall()]
        if 'last_page' not in cols:
            conn.execute("ALTER TABLE history ADD COLUMN last_page INTEGER DEFAULT 1")
        existing = conn.execute("SELECT last_page FROM history WHERE path=?", (path,)).fetchone()
        existing_page = int(existing['last_page']) if existing and existing['last_page'] else 1
        # הגנה מדריסה: אם כבר נשמר עמוד גבוה, אל תדרוס אותו חזרה ל-1
        if page <= 1 and existing_page > 1:
            page = existing_page
        conn.execute("""
            INSERT INTO history (path, last_access, last_page)
            VALUES (?, datetime('now'), ?)
            ON CONFLICT(path) DO UPDATE SET last_page=excluded.last_page, last_access=datetime('now')
        """, (path, page))
        conn.commit()
    upsert_last_page_in_file(path, page)
    print(f"[save_page] SAVED path='{path}' page={page}")
    return jsonify({'status': 'ok'})


@app.route('/get_last_page')
def get_last_page():
    path = normalize_book_path(request.args.get('path', ''))
    if not path:
        return jsonify({'page': 1})
    with get_db_connection() as conn:
        c = conn.cursor()
        cols = [r[1] for r in c.execute("PRAGMA table_info(history)").fetchall()]
        if 'last_page' not in cols:
            return jsonify({'page': get_last_page_from_file(path)})
        page = get_last_page_for_path(conn, path)
    file_page = get_last_page_from_file(path)
    best_page = max(page if page > 0 else 1, file_page if file_page > 0 else 1)
    return jsonify({'page': best_page})


@app.route('/get_history')
def get_history():
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT path, last_page FROM history ORDER BY last_access DESC LIMIT 500")
        res = [{'path': r['path'], 'name': os.path.basename(r['path']), 'page': r['last_page'] or 1} for r in c.fetchall()]
    return jsonify(res)
    
    
@app.route('/history_remove', methods=['POST'])
def history_remove():
    path = (request.json or {}).get('path')
    if path:
        with get_db_connection() as conn:
            conn.execute("DELETE FROM history WHERE path=?", (path,))
            conn.commit()
    return jsonify({'status': 'ok'})

@app.route('/history_clear_all', methods=['POST'])
def history_clear_all():
    with get_db_connection() as conn:
        conn.execute("DELETE FROM history")
        conn.commit()
    return jsonify({'status': 'ok'})

@app.route('/search_history_get')
def search_history_get():
    try:
        if os.path.exists(SEARCH_HISTORY_FILE):
            with open(SEARCH_HISTORY_FILE, 'r', encoding='utf-8') as f:
                return jsonify(json.load(f))
    except Exception:
        pass
    return jsonify([])

@app.route('/search_history_save', methods=['POST'])
def search_history_save():
    data = request.get_json(silent=True) or []
    try:
        with open(SEARCH_HISTORY_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500
    return jsonify({'status': 'ok'})

@app.route('/fav_clear_all', methods=['POST'])
def fav_clear_all():
    with get_db_connection() as conn:
        conn.execute("DELETE FROM favorites")
        conn.commit()
    return jsonify({'status': 'ok'})

@app.route('/export_files_list', methods=['POST'])
def export_files_list():
    data = request.get_json() or {}
    files = data.get('files', [])
    fmt = data.get('format', 'txt')
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        if fmt == 'csv':
            path = filedialog.asksaveasfilename(
                title='שמור רשימת ספרים',
                defaultextension='.csv',
                filetypes=[('CSV files', '*.csv'), ('All files', '*.*')],
                initialfile='רשימת_ספרים.csv'
            )
        else:
            path = filedialog.asksaveasfilename(
                title='שמור רשימת ספרים',
                defaultextension='.txt',
                filetypes=[('Text files', '*.txt'), ('All files', '*.*')],
                initialfile='רשימת_ספרים.txt'
            )
        root.destroy()
        if not path:
            return jsonify({'status': 'cancelled'})
        if fmt == 'csv':
            import csv
            with open(path, 'w', newline='', encoding='utf-8-sig') as f:
                writer = csv.writer(f)
                writer.writerow(['שם קובץ', 'נתיב מלא'])
                for p in files:
                    writer.writerow([os.path.basename(p), p])
        else:
            with open(path, 'w', encoding='utf-8-sig') as f:
                f.write('\n'.join(files))
        return jsonify({'status': 'ok', 'path': path})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)})

@app.route('/open_in_mypdf', methods=['POST'])
def open_in_mypdf():
    """פותח קובץ PDF ב-MyPdf.exe"""
    data = request.get_json()
    path = data.get('path', '')
    page = data.get('page', 1)
    
    if not path or not os.path.exists(path):
        return jsonify({'status': 'error', 'message': 'File not found'})
    
    # נתיב ל-MyPdf.exe - יחסי לתיקיית הפרויקט
    mypdf_exe = os.path.join(get_base_dir(), 'MyPdf.V1.0.0.4.Portable', 'MyPdf.exe')
    
    if not os.path.exists(mypdf_exe):
        return jsonify({'status': 'error', 'message': 'MyPdf.exe not found'})
    
    try:
        subprocess.Popen([mypdf_exe, path], 
                        cwd=os.path.dirname(mypdf_exe))
        return jsonify({'status': 'ok'})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)})


@app.route('/pdf')
def get_pdf():
    path = request.args.get('path')
    q = request.args.get('q', '')
    mode = request.args.get('mode', 'exact')  # exact | near | any
    if not path or not os.path.exists(path): return "File not found", 404
    try:
        if q:
            doc = fitz.open(path)
            words = [w.strip() for w in q.split() if len(w.strip()) > 1]
            for page in doc:
                if mode == 'exact':
                    # חיפוש צירוף מדויק
                    for inst in page.search_for(q):
                        page.add_highlight_annot(inst)
                elif mode in ('near', 'any'):
                    # הדגש כל מילה בנפרד - רק מילים שלמות
                    page_text = page.get_text("words")  # [(x0,y0,x1,y1,word,block,line,word_idx)]
                    for word_info in page_text:
                        word_on_page = word_info[4].strip()
                        # נקה ניקוד וסימני פיסוק מהמילה בדף
                        clean_word = re.sub(r'[\u0591-\u05C7\W]', '', word_on_page)
                        for search_word in words:
                            clean_search = re.sub(r'[\u0591-\u05C7\W]', '', search_word)
                            if clean_word == clean_search:
                                rect = fitz.Rect(word_info[0], word_info[1], word_info[2], word_info[3])
                                page.add_highlight_annot(rect)
                                break
                else:
                    for inst in page.search_for(q):
                        page.add_highlight_annot(inst)
            pdf_bytes = doc.tobytes(garbage=4, deflate=True)
            doc.close()
            resp = send_file(io.BytesIO(pdf_bytes), mimetype='application/pdf')
        else:
            resp = send_file(path, mimetype='application/pdf')
        resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        resp.headers['Pragma'] = 'no-cache'
        resp.headers['Access-Control-Allow-Origin'] = '*'
        return resp
    except Exception as e:
        print(f"PDF error: {e}")
        return "Error", 500


@app.route('/pdf_viewer_pdfjs')
def pdf_viewer_pdfjs():
    """תמיד מחזיר PDF.js - לחיפוש עם ניווט לעמוד"""
    path = request.args.get('path', '')
    q = request.args.get('q', '')
    page = request.args.get('page', '1')
    toolbar = request.args.get('toolbar', '1')  # 0 = הסתר סרגל
    from urllib.parse import quote
    pdf_url = f"/pdf?path={quote(path, safe='')}&q={quote(q, safe='')}&_t={int(time.time())}"
    pdfjs_dir = os.path.join(app.root_path, 'static', 'pdfjs')
    viewer_path = os.path.join(pdfjs_dir, 'web', 'viewer.html')
    with open(viewer_path, 'r', encoding='utf-8') as f:
        html = f.read()
    html = html.replace('src="../build/pdf.mjs"',   'src="/pdfjs/build/pdf.mjs"')
    html = html.replace('href="viewer.css"',         'href="/pdfjs/web/viewer.css"')
    html = html.replace('src="viewer.mjs"',          'src="/pdfjs/web/viewer.mjs"')
    html = html.replace('href="locale/locale.json"', 'href="/pdfjs/web/locale/locale.json"')
    hide_toolbar = 'document.getElementById("toolbarContainer") && (document.getElementById("toolbarContainer").style.display="none"); document.getElementById("secondaryToolbar") && (document.getElementById("secondaryToolbar").style.display="none"); document.querySelector(".toolbar") && (document.querySelector(".toolbar").style.display="none");' if toolbar == '0' else ''
    inject = f'<script>window.defaultUrl = "{pdf_url}"; window.addEventListener("load", function(){{ {hide_toolbar} }});</script>\n'
    # הוסף #page=N ל-HTML כדי ש-PDF.js יקרא אותו מה-hash
    html = html.replace('<script src="/pdfjs/web/viewer.mjs"', inject + '<script src="/pdfjs/web/viewer.mjs"')
    # הוסף את ה-page hash לאחר טעינת ה-HTML
    if int(page) > 1:
        html = html.replace('</body>', f'<script>window.location.hash = "page={page}";</script></body>')
    resp = app.response_class(response=html, mimetype='text/html')
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/pdf_viewer')
def pdf_viewer():
    """תצוגה 2 - PDF.js עם סרגל פשוט + שמירת עמוד"""
    path = request.args.get('path', '')
    q = request.args.get('q', '')
    page = request.args.get('page', '1')
    from urllib.parse import quote
    pdf_url = f"/pdf?path={quote(path, safe='')}&q={quote(q, safe='')}&_t={int(time.time())}"
    pdfjs_dir = os.path.join(app.root_path, 'static', 'pdfjs')
    viewer_path = os.path.join(pdfjs_dir, 'web', 'viewer.html')
    with open(viewer_path, 'r', encoding='utf-8') as f:
        html = f.read()
    html = html.replace('src="../build/pdf.mjs"',   'src="/pdfjs/build/pdf.mjs"')
    html = html.replace('href="viewer.css"',         'href="/pdfjs/web/viewer.css"')
    html = html.replace('src="viewer.mjs"',          'src="/pdfjs/web/viewer.mjs"')
    html = html.replace('href="locale/locale.json"', 'href="/pdfjs/web/locale/locale.json"')
    inject = f'<script>window.defaultUrl = "{pdf_url}";</script>\n'
    html = html.replace('<script src="/pdfjs/web/viewer.mjs"', inject + '<script src="/pdfjs/web/viewer.mjs"')
    if int(page) > 1:
        html = html.replace('</body>', f'<script>window.location.hash = "page={page}";</script></body>')
    resp = app.response_class(response=html, mimetype='text/html')
    resp.headers['Cache-Control'] = 'no-store'
    return resp
    resp = app.response_class(response=html, mimetype='text/html')
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/preview_page')
def preview_page():
    path = request.args.get('path')
    page_num = int(request.args.get('page', 1))
    q = request.args.get('q', '')
    mode = request.args.get('mode', 'exact')
    if not path or not os.path.exists(path): return "File not found", 404
    try:
        with fitz.open(path) as doc:
            with fitz.open() as new_doc:
                new_doc.insert_pdf(doc, from_page=page_num-1, to_page=page_num-1)
                if q:
                    page = new_doc[0]
                    if mode in ('near', 'any'):
                        # הדגש כל מילה בנפרד
                        words = [w.strip() for w in q.split() if len(w.strip()) > 1]
                        page_words = page.get_text("words")
                        for word_info in page_words:
                            clean_word = re.sub(r'[\u0591-\u05C7\W]', '', word_info[4])
                            for sw in words:
                                if clean_word == re.sub(r'[\u0591-\u05C7\W]', '', sw):
                                    page.add_highlight_annot(fitz.Rect(word_info[0], word_info[1], word_info[2], word_info[3]))
                                    break
                    else:
                        for inst in page.search_for(q):
                            page.add_highlight_annot(inst)
                pdf_bytes = new_doc.tobytes(garbage=4, deflate=True)
            return send_file(io.BytesIO(pdf_bytes), mimetype='application/pdf')
    except: return "Error", 500

@app.route('/thumb')
def thumb():
    """מחזיר תמונת PNG של העמוד הראשון של PDF"""
    path = request.args.get('path')
    if not path or not os.path.exists(path): return "File not found", 404
    try:
        with fitz.open(path) as doc:
            page = doc[0]
            mat = fitz.Matrix(0.5, 0.5)
            pix = page.get_pixmap(matrix=mat)
            img_bytes = pix.tobytes('png')
        resp = send_file(io.BytesIO(img_bytes), mimetype='image/png')
        resp.headers['Cache-Control'] = 'public, max-age=3600'
        return resp
    except: return "Error", 500

@app.route('/backup_index', methods=['POST'])
def backup_index():
    """גיבוי האינדקס לקובץ שהמשתמש בוחר"""
    try:
        import shutil
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        dest = filedialog.asksaveasfilename(
            title="שמור גיבוי אינדקס",
            defaultextension=".db",
            filetypes=[("SQLite Database", "*.db"), ("All Files", "*.*")],
            initialfile="index_backup.db"
        )
        root.destroy()
        if dest:
            return jsonify({'status': 'ok', 'path': dest})
        return jsonify({'status': 'cancelled'})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)})


@app.route('/backup_index_do')
def backup_index_do():
    """מבצע גיבוי עם דיווח התקדמות (SSE)"""
    dest = request.args.get('dest', '')
    if not dest or not os.path.exists(DB_PATH):
        return "error", 400

    total = os.path.getsize(DB_PATH)
    chunk = 512 * 1024  # 512KB

    def generate():
        try:
            copied = 0
            with open(DB_PATH, 'rb') as src_f, open(dest, 'wb') as dst_f:
                while True:
                    buf = src_f.read(chunk)
                    if not buf:
                        break
                    dst_f.write(buf)
                    copied += len(buf)
                    pct = int(copied * 100 / total) if total else 100
                    yield f"data: {pct}\n\n"
            yield "data: done\n\n"
        except Exception as e:
            yield f"data: error:{e}\n\n"

    from flask import Response
    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/restore_index', methods=['POST'])
def restore_index():
    """שחזור אינדקס מקובץ גיבוי"""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        src = filedialog.askopenfilename(
            title="בחר קובץ גיבוי אינדקס",
            filetypes=[("SQLite Database", "*.db"), ("All Files", "*.*")]
        )
        root.destroy()
        if not src or not os.path.exists(src):
            return jsonify({'status': 'cancelled'})

        # עצור אינדקסר
        indexer_status['stop_flag'] = True
        time.sleep(1)

        # שחזר על ידי העתקת נתונים מהגיבוי לתוך ה-DB הפתוח
        src_conn = sqlite3.connect(src, timeout=30)
        with get_db_connection() as dst_conn:
            dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            # מחק ובנה מחדש את טבלת pages
            dst_conn.execute("DROP TABLE IF EXISTS pages")
            dst_conn.execute("CREATE VIRTUAL TABLE pages USING fts5(file_id UNINDEXED, page_num UNINDEXED, content)")
            # מחק ובנה מחדש את טבלת files
            dst_conn.execute("DELETE FROM files")
            # העתק files
            rows = src_conn.execute("SELECT id, path, filename, mod_time, scanned FROM files").fetchall()
            dst_conn.executemany("INSERT OR IGNORE INTO files (id, path, filename, mod_time, scanned) VALUES (?,?,?,?,?)", rows)
            # העתק pages בחתיכות
            offset = 0
            chunk = 5000
            while True:
                rows = src_conn.execute(f"SELECT file_id, page_num, content FROM pages LIMIT {chunk} OFFSET {offset}").fetchall()
                if not rows:
                    break
                dst_conn.executemany("INSERT INTO pages VALUES (?,?,?)", rows)
                offset += chunk
            dst_conn.commit()
        src_conn.close()
        return jsonify({'status': 'ok', 'path': src})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)})


@app.route('/ocr_capture', methods=['POST'])
def ocr_capture():
    """מפעיל OCR על אזור שנבחר במסך"""
    print("[OCR] Starting ocr_capture")
    try:
        import pytesseract
        import pyautogui
        from PIL import Image
        import tkinter as tk
        import threading
        
        # נתיב ל-Tesseract
        tesseract_paths = [
            r'C:\Program Files\Tesseract-OCR\tesseract.exe',
            r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
        ]
        for tp in tesseract_paths:
            if os.path.exists(tp):
                pytesseract.pytesseract.tesseract_cmd = tp
                break
        
        result = {'text': '', 'status': 'ok'}
        
        # פתח חלון שקוף לבחירת אזור
        root = tk.Tk()
        root.attributes('-fullscreen', True)
        root.attributes('-alpha', 0.3)
        root.attributes('-topmost', True)
        root.configure(bg='gray')
        root.title('בחר אזור לסריקה - ESC לביטול')
        
        canvas = tk.Canvas(root, cursor='cross', bg='gray')
        canvas.pack(fill='both', expand=True)
        
        start_x = start_y = end_x = end_y = 0
        rect = None
        
        def on_press(e):
            nonlocal start_x, start_y, rect
            start_x, start_y = e.x, e.y
            rect = canvas.create_rectangle(start_x, start_y, start_x, start_y, 
                                          outline='red', width=2)
        
        def on_drag(e):
            nonlocal end_x, end_y
            end_x, end_y = e.x, e.y
            canvas.coords(rect, start_x, start_y, end_x, end_y)
        
        def on_release(e):
            nonlocal end_x, end_y
            end_x, end_y = e.x, e.y
            root.destroy()
        
        def on_escape(e):
            result['status'] = 'cancelled'
            root.destroy()
        
        canvas.bind('<ButtonPress-1>', on_press)
        canvas.bind('<B1-Motion>', on_drag)
        canvas.bind('<ButtonRelease-1>', on_release)
        root.bind('<Escape>', on_escape)
        root.mainloop()
        
        if result['status'] == 'cancelled':
            return jsonify({'status': 'cancelled'})
        
        # צלם את האזור שנבחר
        x1, y1 = min(start_x, end_x), min(start_y, end_y)
        x2, y2 = max(start_x, end_x), max(start_y, end_y)
        
        if x2 - x1 < 10 or y2 - y1 < 10:
            return jsonify({'status': 'error', 'message': 'האזור קטן מדי'})
        
        # צלם את האזור - עם DPI awareness לדיוק מקסימלי
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except:
            pass
        
        # צלם את האזור
        import tempfile
        tmp = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
        tmp.close()
        tmp_path = tmp.name
        print(f"[OCR] Region: {x1},{y1} -> {x2},{y2}, tmp: {tmp_path}")

        screenshot_img = pyautogui.screenshot(region=(x1, y1, x2-x1, y2-y1))
        screenshot_img.save(tmp_path)
        print(f"[OCR] Screenshot saved")

        text = ''

        # נסה Tesseract עם תיקון קידוד
        tess = get_tesseract_path()
        print(f"[OCR] Tesseract path: {tess}")
        if tess:
            import pytesseract
            pytesseract.pytesseract.tesseract_cmd = tess
            # עקוף את בעיית הקידוד - הרץ tesseract ישירות
            import subprocess as _sp
            tessdata = get_tessdata_path()
            env = os.environ.copy()
            if tessdata:
                # אם הנתיב מכיל עברית, נעתיק לנתיב קצר
                import tempfile as _tf, shutil as _sh
                short_tessdata = os.path.join(_tf.gettempdir(), 'tessdata_ocr')
                if not os.path.exists(short_tessdata):
                    _sh.copytree(tessdata, short_tessdata)
                env['TESSDATA_PREFIX'] = short_tessdata
            try:
                result = _sp.run(
                    [tess, tmp_path, 'stdout', '-l', 'heb+eng', '--psm', '6'],
                    capture_output=True, env=env, timeout=30,
                    creationflags=_sp.CREATE_NO_WINDOW if hasattr(_sp, 'CREATE_NO_WINDOW') else 0
                )
                print(f"[OCR] Tesseract returncode: {result.returncode}, stdout bytes: {len(result.stdout)}, stderr: {result.stderr[:100]}")
                # נסה קידודים שונים
                for enc in ['utf-8', 'utf-8-sig', 'windows-1255', 'cp1255', 'latin-1']:
                    try:
                        t = result.stdout.decode(enc).strip()
                        if t:
                            text = t
                            break
                    except Exception:
                        continue
            except Exception as te:
                print(f"[OCR] Tesseract error: {te}")

        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        
        # שלח גם את התמונה כ-base64 לתצוגה
        import base64
        from io import BytesIO
        img_buffer = BytesIO()
        screenshot_display = pyautogui.screenshot(region=(x1, y1, x2-x1, y2-y1))
        screenshot_display.save(img_buffer, format='PNG')
        img_b64 = base64.b64encode(img_buffer.getvalue()).decode('utf-8')
        
        return jsonify({'status': 'ok', 'text': text, 'image': img_b64})
        
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)})


@app.route('/file_open_location', methods=['POST'])
def file_open_location():
    """פותח את מיקום הקובץ/תיקייה בסייר Windows"""
    path = request.json.get('path', '').replace('/', '\\')
    if os.path.isdir(path):
        subprocess.Popen(f'explorer "{path}"', shell=True)
    elif os.path.exists(path):
        subprocess.Popen(f'explorer /select,"{path}"', shell=True)
    elif os.path.exists(os.path.dirname(path)):
        subprocess.Popen(f'explorer "{os.path.dirname(path)}"', shell=True)
    return jsonify({'status': 'ok'})


@app.route('/file_rename', methods=['POST'])
def file_rename():
    """שינוי שם קובץ"""
    path = request.json.get('path', '')
    new_name = request.json.get('new_name', '')
    if not path or not new_name or not os.path.exists(path):
        return jsonify({'status': 'error'})
    try:
        dir_path = os.path.dirname(path)
        new_path = os.path.join(dir_path, new_name)
        if not new_name.lower().endswith('.pdf'):
            new_path += '.pdf'
        os.rename(path, new_path)
        return jsonify({'status': 'ok', 'new_path': new_path})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)})


@app.route('/file_delete', methods=['POST'])
def file_delete():
    """מחיקת קובץ לסל המיחזור"""
    path = request.json.get('path', '')
    if not path or not os.path.exists(path):
        return jsonify({'status': 'error'})
    try:
        import send2trash
        send2trash.send2trash(path)
        return jsonify({'status': 'ok'})
    except ImportError:
        # אם send2trash לא מותקן - מחק ישירות
        os.remove(path)
        return jsonify({'status': 'ok'})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)})


@app.route('/browse')
def browse():
    try:
        if getattr(sys, 'frozen', False):
            import tkinter as tk
            from tkinter import filedialog
            result = {'path': ''}
            def ask():
                root = tk.Tk()
                root.withdraw()
                root.attributes('-topmost', True)
                result['path'] = filedialog.askdirectory()
                root.destroy()
            t = threading.Thread(target=ask)
            t.start()
            t.join()
            if result['path']:
                return jsonify({'status': 'ok', 'path': result['path'].replace('\\', '/')})
        else:
            cmd = [sys.executable, '-c', "import tkinter as tk, sys; from tkinter import filedialog; root=tk.Tk(); root.withdraw(); root.attributes('-topmost', True); path=filedialog.askdirectory(); root.destroy(); sys.stdout.buffer.write(path.encode('utf-8'))"]
            kwargs = {}
            if os.name == 'nt': kwargs['creationflags'] = 0x08000000
            path = subprocess.check_output(cmd, **kwargs).decode('utf-8').strip()
            if path:
                return jsonify({'status': 'ok', 'path': path.replace('\\', '/')})
    except: pass
    return jsonify({'status': 'cancel'})

@app.route('/update_paths', methods=['POST'])
def update_paths():
    current_config['root_paths'] = request.json.get('paths', [])
    save_config()
    return jsonify({'status': 'ok'})


@app.route('/save_prefs', methods=['POST'])
def save_prefs():
    current_config['theme_mode'] = request.json.get('theme_mode', 0)
    if 'sidebar_collapsed' in request.json:
        current_config['sidebar_collapsed'] = request.json['sidebar_collapsed']
    if 'tab_mode' in request.json:
        current_config['tab_mode'] = request.json['tab_mode']
    if 'viewer_mode' in request.json:
        current_config['viewer_mode'] = request.json['viewer_mode']
    if 'fullscreen_mode' in request.json:
        current_config['fullscreen_mode'] = request.json['fullscreen_mode']
    save_config()
    return jsonify({'status': 'ok'})


@app.route('/save_tabs', methods=['POST'])
def save_tabs():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        try:
            data = json.loads((request.get_data(cache=False) or b'{}').decode('utf-8'))
        except Exception:
            data = {}
    current_config['open_tabs'] = data.get('tabs', [])
    # שמור רק open_tabs - לא לדרוס שאר ההגדרות
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                saved = json.load(f)
        else:
            saved = dict(current_config)
        saved['open_tabs'] = current_config['open_tabs']
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(saved, f, ensure_ascii=False)
    except Exception as e:
        print(f"save_tabs error: {e}")
        # fallback - שמור הכל
        save_config()
    return jsonify({'status': 'ok'})


@app.route('/get_tree')
def get_tree():
    if os.path.exists(TREE_FILE):
        try:
            with open(TREE_FILE, 'r', encoding='utf-8') as f:
                return jsonify(json.load(f))
        except: pass
    return jsonify({'tree': [], 'flat': []})


@app.route('/get_init')
def get_init():
    open_tabs = current_config.get('open_tabs', [])
    # שמרנות נגד דריסה לעמוד 1: בחר את העמוד הגבוה בין config ל-DB
    try:
        with get_db_connection() as conn:
            for tab in open_tabs:
                path = normalize_book_path(tab.get('path', ''))
                if path:
                    tab['path'] = path
                    tab_page_raw = tab.get('page')
                    try:
                        saved_page = int(tab_page_raw)
                    except Exception:
                        saved_page = 0
                    db_page = get_last_page_for_path(conn, path)
                    file_page = get_last_page_from_file(path)
                    best_page = max(saved_page, db_page, file_page)
                    if best_page > 0:
                        tab['page'] = best_page
    except Exception as e:
        print(f"get_init page restore error: {e}")

    return jsonify({
        'paths': current_config['root_paths'],
        'theme_mode': current_config['theme_mode'],
        'sidebar_collapsed': current_config.get('sidebar_collapsed', 0),
        'tab_mode': current_config.get('tab_mode', 0),
        'open_tabs': open_tabs,
        'viewer_mode': current_config.get('viewer_mode', 'builtin'),
        'fullscreen_mode': current_config.get('fullscreen_mode', 0)
    })


@app.route('/heartbeat')
def heartbeat():
    server_status['last_heartbeat'] = time.time()
    return jsonify({'status': 'ok'})

@app.route('/set_fullscreen', methods=['POST'])
def set_fullscreen():
    enable = request.json.get('enable', True)
    try:
        import ctypes
        user32 = ctypes.windll.user32
        # מצא את חלון התוכנה לפי כותרת
        hwnd = user32.FindWindowW(None, 'מציג PDF מתקדם')
        if hwnd:
            if enable:
                # שמור מצב נוכחי ועבור ל-fullscreen אמיתי
                SW_MAXIMIZE = 3
                # קבל גודל המסך המלא
                screen_w = user32.GetSystemMetrics(0)
                screen_h = user32.GetSystemMetrics(1)
                # הסר border ועבור ל-fullscreen
                GWL_STYLE = -16
                WS_POPUP = 0x80000000
                user32.SetWindowLongW(hwnd, GWL_STYLE, WS_POPUP)
                user32.SetWindowPos(hwnd, -1, 0, 0, screen_w, screen_h, 0x0040)
            else:
                # חזור למצב רגיל
                GWL_STYLE = -16
                WS_OVERLAPPEDWINDOW = 0x00CF0000
                user32.SetWindowLongW(hwnd, GWL_STYLE, WS_OVERLAPPEDWINDOW)
                SW_MAXIMIZE = 3
                user32.ShowWindow(hwnd, SW_MAXIMIZE)
    except Exception as e:
        print(f"Fullscreen error: {e}")
    return jsonify({'status': 'ok'})


def start_flask():
    """מפעיל את Flask בthread נפרד — pywebview חייב לרוץ ב-main thread."""
    app.run(port=5001, debug=False, threaded=True, use_reloader=False)

def wait_for_server(url, timeout=15):
    """ממתין עד שהשרת מוכן לפני פתיחת החלון."""
    import urllib.request
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except Exception:
            time.sleep(0.1)
    return False

if __name__ == '__main__':
    init_db()
    load_config()

    # Flask רץ ב-thread רקע
    flask_thread = threading.Thread(target=start_flask, daemon=True)
    flask_thread.start()

    # ממתינים שהשרת יהיה מוכן
    wait_for_server("http://127.0.0.1:5001")

    import hashlib
    cache_bust = hashlib.md5(str(time.time()).encode()).hexdigest()[:8]

    import webview
    
    window = webview.create_window(
        title='מציג PDF מתקדם',
        url=f'http://127.0.0.1:5001/?v={cache_bust}',
        width=1400,
        height=900,
        min_size=(800, 600),
        resizable=True,
        text_select=True,
        maximized=True,
    )
    webview.start(debug=False)
    # כשהחלון נסגר - סגור את כל התהליך
    os._exit(0)