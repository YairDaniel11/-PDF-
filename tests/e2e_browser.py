"""בדיקה בדפדפן אמיתי (Chromium דרך Playwright): ממשק, מציג PDF.js וחיפוש.

רץ ב-GitHub Actions. הרצה מקומית:
    pip install playwright && python -m playwright install chromium
    python tests/e2e_browser.py
"""
import html
import os
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="apdf-e2e-")
os.environ["ADVANCEDPDF_DATA"] = os.path.join(TMP, "data")

try:
    import pymupdf as fitz
except ImportError:
    import fitz
from playwright.sync_api import expect, sync_playwright

import config
import database
import indexer
import server


def make_pdf(path, pages, toc=None):
    doc = fitz.open()
    for text in pages:
        doc.new_page().insert_htmlbox(fitz.Rect(40, 40, 550, 800), '<p dir="rtl" style="font-size:16px">%s</p>' % html.escape(text))
    if toc:
        doc.set_toc(toc)
    doc.save(path)
    doc.close()


def main():
    lib = os.path.join(TMP, "lib", "ספרים")
    os.makedirs(lib)
    make_pdf(os.path.join(lib, "ספר ראשון.pdf"),
             ["עמוד ראשון של הספר", "כאן כתוב והשבת היא מנוחה", "עמוד שלישי"],
             toc=[[1, "פתיחה", 1], [1, "פרק שבת", 2]])
    make_pdf(os.path.join(lib, "<img src=x onerror=window.hacked=1>.pdf"), ["<script>window.hacked=1</script> שבת"])

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    cfg = dict(config.DEFAULTS, root_paths=[os.path.dirname(lib)], port=port)
    db = database.Database(config.DB_PATH)
    ix = indexer.Indexer(db, config.TREE_FILE)
    app = server.create_app(server.State(db, ix, cfg, port))
    threading.Thread(target=lambda: app.run(host="127.0.0.1", port=port, threaded=True), daemon=True).start()
    time.sleep(1)
    base = "http://127.0.0.1:%d/" % port

    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        try:
            run(page, base, ix, errors)
        finally:
            page.screenshot(path=os.path.join(ROOT, "e2e-screenshot.png"))
            browser.close()
    bad = [e for e in errors if "favicon" not in e]
    if bad:
        print("console errors:\n" + "\n".join(bad))
        sys.exit(1)
    print("e2e ok")


def run(page, base, ix, errors):
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else print("console:", m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base)

    # סריקה ואינדוקס אוטומטיים, ואז העץ מציג את התיקייה
    expect(page.locator("#stats")).to_have_text("2 ספרים", timeout=30000)
    folder = page.locator(".tree-item:not([data-id])", has_text="ספרים").first
    folder.click()
    page.locator(".tree-item[data-id]", has_text="ספר ראשון").click()

    frame = page.frame_locator("#frames iframe")
    expect(frame.locator("#v-total")).to_have_text("/ 3", timeout=30000)
    expect(frame.locator(".textLayer").first).to_contain_text("עמוד", timeout=30000)
    # תוכן עניינים
    frame.locator("#v-outline").click()
    expect(frame.locator(".ol-item", has_text="פרק שבת")).to_be_visible()
    frame.locator(".ol-item", has_text="פרק שבת").click()
    expect(frame.locator("#v-page")).to_have_value("2", timeout=10000)
    time.sleep(2)  # שמירת העמוד האחרון (debounce)

    # חיפוש בתוכן
    for _ in range(60):
        if not ix.index_status["is_indexing"] and ix.index_status["done"]:
            break
        time.sleep(0.5)
    page.locator("#btn-search").click()
    page.fill("#query", "שבת")
    page.keyboard.press("Enter")
    cards = page.locator(".result-card")
    expect(cards).to_have_count(2, timeout=15000)
    expect(page.locator(".result-card", has_text="ספר ראשון").locator("mark")).to_have_text("והשבת")
    # שם קובץ זדוני מוצג כטקסט ולא כ-HTML
    expect(page.locator(".result-title", has_text="<img src=x onerror=window.hacked=1>.pdf")).to_have_count(1)
    assert page.evaluate("window.hacked") is None
    card = page.locator(".result-card", has_text="ספר ראשון")
    card.click()
    img = card.locator(".preview-box img")
    expect(img).to_be_visible(timeout=15000)
    page.wait_for_function("img => img.complete && img.naturalWidth > 0", arg=img.element_handle(), timeout=15000)
    card.dblclick()
    time.sleep(3)
    print("frame src:", page.evaluate("[...document.querySelectorAll('#frames iframe')].map(f => f.src)"))
    print("find box:", frame.locator("#v-find").input_value(), "| count:", frame.locator("#v-find-count").inner_text())
    expect(frame.locator("#v-find-count")).to_contain_text("מתוך", timeout=20000)
    expect(frame.locator(".textLayer .highlight").first).to_be_visible(timeout=20000)

    # העמוד האחרון נשמר
    hist = page.evaluate("fetch('/api/history').then(r => r.json())")
    assert hist and hist[0]["page"] == 2, hist

    # הודעת הטעינה לא חוזרת אחרי שהספר נפתח
    expect(frame.locator("#v-msg")).to_be_hidden(timeout=10000)

    # סמל התוכנה
    icon = page.evaluate("fetch(document.querySelector('link[rel=icon]').href).then(r => r.status + ' ' + r.headers.get('content-type'))")
    assert icon.startswith("200 image/"), icon

    # ערכת לילה, וכפתורי השמירה נמצאים בתוך חלון ההגדרות ונראים במסך
    page.locator("#btn-settings").click()
    inside = page.evaluate("""() => {
      const box = document.querySelector('#settings-modal .modal');
      const btn = document.getElementById('btn-save-settings');
      const r = box.getBoundingClientRect(), b = btn.getBoundingClientRect();
      return box.contains(btn) && r.top >= 0 && r.bottom <= innerHeight && b.bottom <= r.bottom;
    }""")
    assert inside, "settings footer outside the modal"
    # מסך נמוך של מחשב נייד: החלון עדיין שלם, וכפתור ערכת הנושא הימני לא חתוך
    page.set_viewport_size({"width": 1366, "height": 650})
    fits = page.evaluate("""() => {
      const box = document.querySelector('#settings-modal .modal').getBoundingClientRect();
      const area = document.querySelector('#settings-modal .modal-scroll-area').getBoundingClientRect();
      const first = document.querySelector('.theme-btn[data-theme="0"]').getBoundingClientRect();
      return box.top >= 0 && box.bottom <= innerHeight && first.right + 2 <= area.right;
    }""")
    page.locator("#settings-modal .modal-scroll-area").evaluate("e => e.scrollTop = 140")
    page.screenshot(path=os.path.join(ROOT, "e2e-settings.png"))
    assert fits, "settings modal does not fit or the theme button is cut"
    page.set_viewport_size({"width": 1400, "height": 900})
    page.locator(".theme-btn[data-theme='2']").click()
    page.locator("#btn-save-settings").click()
    assert "t-2" in frame.locator("body").get_attribute("class")


if __name__ == "__main__":
    main()
