"""בדיקות: נרמול, סריקה, אינדוקס, חיפוש ואבטחת השרת.

הרצה:  python -m pytest -q tests
"""
import os
import shutil
import sys
import tempfile
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="apdf-test-")
os.environ["ADVANCEDPDF_DATA"] = os.path.join(TMP, "data")

try:
    import pymupdf as fitz
except ImportError:  # גרסאות ישנות של PyMuPDF
    import fitz

import config  # noqa: E402
import database  # noqa: E402
import indexer  # noqa: E402
import search  # noqa: E402
import server  # noqa: E402
from textnorm import normalize  # noqa: E402

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]
FONT = next((f for f in FONT_CANDIDATES if os.path.exists(f)), None)


def make_pdf(path, pages, visual=False):
    """visual=True: טקסט נשמר בסדר הפוך, כמו בחלק מקובצי ה-PDF העבריים הישנים."""
    import html
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        if not text:
            continue
        if visual:
            page.insert_text((50, 100), text, fontfile=FONT, fontname="heb", fontsize=12)
        else:
            page.insert_htmlbox(fitz.Rect(40, 40, 550, 800), '<p dir="rtl">%s</p>' % html.escape(text))
    doc.save(path)
    doc.close()


@pytest.fixture(scope="module")
def library():
    lib = os.path.join(TMP, "lib")
    sub = os.path.join(lib, "תורה")
    os.makedirs(sub, exist_ok=True)
    make_pdf(os.path.join(sub, "בראשית.pdf"), [
        "בְּרֵאשִׁית בָּרָא אֱלֹהִים אֵת הַשָּׁמַיִם",
        "וַיְכֻלּוּ הַשָּׁמַיִם וְהָאָרֶץ ביום השביעי שבת",
        "ספר החוכמה והשבת הגדולה",
    ])
    make_pdf(os.path.join(lib, "שו״ע.pdf"), ["הלכות שבת ושבתאי בשבת", "מלאכות אסורות ביום שבת קודש"])
    make_pdf(os.path.join(lib, "סרוק.pdf"), ["", ""])
    make_pdf(os.path.join(lib, "הפוך.pdf"), ["אלהים עשה את השמים ואת הארץ מן הים"], visual=True)
    with open(os.path.join(lib, "פגום.pdf"), "wb") as f:
        f.write(b"%PDF-1.4 this is not really a pdf")
    bad = "<img src=x onerror=alert(1)>" if os.name != "nt" else "x' onerror='alert(1)"  # ב-Windows אסור < > בשמות
    os.makedirs(os.path.join(lib, bad), exist_ok=True)
    make_pdf(os.path.join(lib, bad, "x.pdf"), ["<script>alert(1)</script> טקסט"])
    db = database.Database(os.path.join(TMP, "test.db"))
    ix = indexer.Indexer(db, os.path.join(TMP, "tree.json"))
    assert ix.scan([lib])
    assert ix.index()
    return lib, db, ix


# ---------- נרמול ----------
def test_normalize_removes_niqqud_and_cantillation():
    assert normalize("בְּרֵאשִׁ֖ית בָּרָ֣א") == "בראשית ברא"
    assert normalize("כָּל־הָעָם") == "כל העם"
    assert normalize("שו״ע") == 'שו"ע'
    assert normalize("שַׁ") == "ש"          # אות מוכנה מטווח FB1D-FB4F
    assert normalize("a\u200fb  \n c") == "ab c"


def test_dedupe_roots():
    assert indexer.dedupe_roots(["/a/b", "/a", "/a/", "/ab"]) == ["/a", "/ab"]
    assert indexer.is_under("/a/b/c.pdf", ["/a"])
    assert not indexer.is_under("/ab/c.pdf", ["/a"])


# ---------- אינדוקס ----------
def test_index_statuses(library):
    lib, db, ix = library
    with db.read() as conn:
        rows = {r["filename"]: r for r in conn.execute("SELECT * FROM files")}
    assert rows["בראשית.pdf"]["status"] == database.ST_INDEXED
    assert rows["בראשית.pdf"]["page_count"] == 3
    assert rows["סרוק.pdf"]["status"] == database.ST_NO_TEXT
    assert rows["פגום.pdf"]["status"] == database.ST_ERROR
    assert ix.index_status["errors"] == 1 and ix.index_status["no_text"] == 1


def test_visual_order_pdf_is_fixed(library):
    _, db, _ = library
    assert ("הפוך.pdf", 1) in results(db, "השמים ואת הארץ")
    with db.read() as conn:
        assert conn.execute("SELECT flags FROM files WHERE filename='הפוך.pdf'").fetchone()[0] == database.FLAG_REVERSED
        assert conn.execute("SELECT flags FROM files WHERE filename='בראשית.pdf'").fetchone()[0] == 0


def results(db, q, **kw):
    return [(r["name"], r["page"]) for r in search.search(db, q, **kw)["results"]]


def test_search_ignores_niqqud(library):
    _, db, _ = library
    assert ("בראשית.pdf", 1) in results(db, "בראשית ברא")


def test_search_prefix_letters(library):
    _, db, _ = library
    r = results(db, "שבת")
    assert ("שו״ע.pdf", 1) in r          # "שבת", "בשבת"
    assert ("בראשית.pdf", 3) in r         # "והשבת"
    # "שבתאי" לבדו לא נחשב התאמה במצב מילה
    hits = search.search(db, "שבת")["results"]
    page1 = next(x for x in hits if x["name"] == "שו״ע.pdf" and x["page"] == 1)
    marked = [t for t, h in page1["snippet"] if h]
    assert "שבתאי" not in marked


def test_search_exact_and_part(library):
    _, db, _ = library
    assert ("בראשית.pdf", 3) not in results(db, "שבת", match="exact")
    assert ("שו״ע.pdf", 1) in results(db, "שבתא", match="part")


def test_search_combine_modes(library):
    _, db, _ = library
    assert results(db, "ברא השמים", combine="phrase") == []
    assert ("בראשית.pdf", 1) in results(db, "השמים ברא", combine="all")
    assert set(results(db, "בראשית מלאכות", combine="any")) >= {("בראשית.pdf", 1), ("שו״ע.pdf", 2)}
    assert ("שו״ע.pdf", 2) in results(db, "מלאכות קודש", combine="near", distance=5)
    assert ("שו״ע.pdf", 2) not in results(db, "מלאכות קודש", combine="near", distance=2)


def test_search_spelling(library):
    _, db, _ = library
    assert ("בראשית.pdf", 3) not in results(db, "חכמה")
    assert ("בראשית.pdf", 3) in results(db, "חכמה", spelling=True)


def test_search_short_terms_and_scope(library):
    lib, db, _ = library
    assert results(db, "הלכות", scope=os.path.join(lib, "תורה").replace("\\", "/")) == []
    assert results(db, "הלכות", scope=lib.replace("\\", "/"))


def test_snippet_is_plain_segments(library):
    _, db, _ = library
    r = search.search(db, "טקסט")["results"][0]
    assert all(isinstance(t, str) and isinstance(h, bool) for t, h in r["snippet"])


def test_rescan_removes_deleted_and_reindexes_changed(library):
    lib, db, ix = library
    p = os.path.join(lib, "זמני.pdf")
    make_pdf(p, ["מילה ייחודית אחת"])
    ix.scan([lib]); ix.index()
    assert results(db, "ייחודית")
    time.sleep(0.05)
    make_pdf(p, ["מילה אחרת לגמרי"])
    os.utime(p, (time.time() + 5, time.time() + 5))
    ix.scan([lib]); ix.index()
    assert not results(db, "ייחודית") and results(db, "לגמרי")
    os.remove(p)
    ix.scan([lib])
    assert not results(db, "לגמרי")
    with db.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM pages WHERE content LIKE '%לגמרי%'").fetchone()[0] == 0


def test_migration_from_v1(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE files (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE, filename TEXT, mod_time REAL, scanned INTEGER DEFAULT 0);
        CREATE VIRTUAL TABLE pages USING fts5(file_id UNINDEXED, page_num UNINDEXED, content);
        CREATE TABLE favorites (path TEXT PRIMARY KEY);
        CREATE TABLE history (path TEXT PRIMARY KEY, last_access REAL);
        INSERT INTO files (path, filename, mod_time, scanned) VALUES ('/x/a.pdf', 'a.pdf', 1, 1);
        INSERT INTO favorites VALUES ('/x/a.pdf');
        INSERT INTO history VALUES ('/x/a.pdf', 5);
    """)
    c.commit(); c.close()
    db = database.Database(path)
    with db.read() as conn:
        assert conn.execute("SELECT status FROM files").fetchone()[0] == 0
        assert conn.execute("SELECT page FROM history").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM favorites").fetchone()[0] == 1


# ---------- שרת ----------
@pytest.fixture(scope="module")
def client(library):
    lib, db, ix = library
    cfg = dict(config.DEFAULTS, root_paths=[lib])
    st = server.State(db, ix, cfg, 5999)
    app = server.create_app(st)
    app.testing = True
    raw = app.test_client()

    class C:
        def get(self, url, **kw):
            kw.setdefault("base_url", "http://127.0.0.1:5999")
            return raw.get(url, **kw)

        def post(self, url, **kw):
            kw.setdefault("base_url", "http://127.0.0.1:5999")
            return raw.post(url, **kw)
    return C(), db


def file_id(db, name):
    with db.read() as conn:
        return conn.execute("SELECT id FROM files WHERE filename=?", (name,)).fetchone()[0]


def test_file_only_by_id_inside_library(client):
    c, db = client
    fid = file_id(db, "בראשית.pdf")
    r = c.get("/file/%d" % fid)
    assert r.status_code == 200 and r.data.startswith(b"%PDF")
    r = c.get("/file/%d" % fid, headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and len(r.data) == 10
    assert c.get("/file/999999").status_code == 404
    assert c.get("/pdf?path=/etc/passwd").status_code == 404   # הנתיב הישן לא קיים יותר


def test_cross_site_requests_blocked(client):
    c, _ = client
    assert c.get("/api/init", base_url="http://evil.example:5999").status_code == 403
    assert c.get("/api/init", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/api/index/clear", json={}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post("/api/index/stop", data="x", content_type="text/plain").status_code == 415
    assert c.get("/api/index/clear").status_code == 405


def test_csp_header(client):
    c, _ = client
    r = c.get("/")
    assert r.status_code == 200
    assert "script-src 'self'" in r.headers["Content-Security-Policy"]
    assert b"onclick=" not in r.data


def test_api_search_and_preview(client):
    c, db = client
    r = c.get("/api/search?q=" + "שבת").get_json()
    assert r["total"] >= 2
    fid = file_id(db, "שו״ע.pdf")
    img = c.get("/api/preview/%d/1?q=%s" % (fid, "שבת"))
    assert img.status_code == 200 and img.data[:4] == b"\x89PNG"
    assert c.get("/api/preview/%d/99" % fid).status_code == 404


def test_history_and_favorites(client):
    c, db = client
    fid = file_id(db, "בראשית.pdf")
    assert c.post("/api/history/log", json={"id": fid, "page": 3}).status_code == 200
    assert c.get("/api/book/%d" % fid).get_json()["last_page"] == 3
    assert c.post("/api/favorites/toggle", json={"id": fid}).get_json()["added"] is True
    favs = c.get("/api/favorites").get_json()
    assert favs[0]["id"] == fid
    assert c.post("/api/favorites/toggle", json={"id": fid}).get_json()["added"] is False


def test_export_csv(client):
    c, _ = client
    r = c.get("/api/export.csv")
    assert r.status_code == 200
    text = r.data.decode("utf-8-sig")
    assert "בראשית.pdf" in text and "סרוק, בלי טקסט" in text


def teardown_module(module):
    shutil.rmtree(TMP, ignore_errors=True)


TESSDATA = os.environ.get("APDF_TESSDATA", "")


def _ocr_models():
    try:
        return sorted(f[:-12] for f in os.listdir(TESSDATA) if f.endswith(".traineddata")) or ["none"]
    except OSError:
        return ["none"]


@pytest.mark.parametrize("model", _ocr_models())
def test_ocr_scanned_book(tmp_path, model):
    if model == "none":
        pytest.skip("אין קובץ שפה לזיהוי טקסט")
    lib = tmp_path / "lib"
    lib.mkdir()
    src = fitz.open()
    pg = src.new_page()
    pg.insert_htmlbox(fitz.Rect(40, 40, 550, 800), '<p dir="rtl" style="font-size:22px">בראשית ברא אלהים את השמים ואת הארץ</p>')
    pix = pg.get_pixmap(dpi=200)
    scan = fitz.open()
    sp = scan.new_page(width=pg.rect.width, height=pg.rect.height)
    sp.insert_image(sp.rect, pixmap=pix)
    scan.save(str(lib / "סרוק.pdf"))
    db = database.Database(str(tmp_path / "o.db"))
    ix = indexer.Indexer(db, str(tmp_path / "tree.json"))
    ix.scan([str(lib)])
    ix.index()
    assert results(db, "השמים") == []
    ix.ocr = lambda: (TESSDATA, model)
    ix.index()
    assert ("סרוק.pdf", 1) in results(db, "השמים")
    with db.read() as conn:
        flags = conn.execute("SELECT flags FROM files").fetchone()[0]
    assert flags & database.FLAG_OCR


def test_api_ocr_lists_models(client):
    c, _ = client
    o = c.get("/api/ocr").get_json()
    names = [m["name"] for m in o["models"]]
    assert "heocr_oldprint" in names and "heb" in names
    assert o["lang"] == "heocr_oldprint" and o["enabled"] is False
