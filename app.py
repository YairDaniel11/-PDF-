"""מציג PDF מתקדם - נקודת הכניסה.

שומרים את החלק העליון של הקובץ קל: ב-Windows תהליכי האינדוקס מריצים
את הקובץ הזה מחדש, ולכן כל העבודה הכבדה נמצאת בתוך main().
"""
import multiprocessing
import os
import sys


def _setup_logging():
    import logging
    import logging.handlers
    import config
    if sys.stdout is None:  # תוכנה בלי חלון קונסולה (PyInstaller --windowed)
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    handler = logging.handlers.RotatingFileHandler(config.LOG_FILE, maxBytes=1_000_000,
                                                   backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


def _port_owner(port):
    """None = פנוי, "self" = כבר רץ מופע של התוכנה, "other" = תוכנה אחרת."""
    import json
    import socket
    import urllib.request
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return None
    except OSError:
        pass
    finally:
        s.close()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:%d/api/ping" % port, timeout=2) as r:
            if json.load(r).get("app") == "AdvancedPDF":
                return "self"
    except Exception:
        pass
    return "other"


def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _find_browser():
    import shutil
    for name in ("chrome", "google-chrome", "chromium", "chromium-browser", "msedge"):
        p = shutil.which(name)
        if p:
            return p
    if os.name == "nt":
        cands = []
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"),
                     os.environ.get("LOCALAPPDATA")):
            if base:
                cands += [os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
                          os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")]
        for p in cands:
            if os.path.exists(p):
                return p
    return None


def _open_window(url, wait):
    """פותח חלון אפליקציה עם פרופיל נפרד. מחזיר את התהליך, או None אם נפתח דפדפן רגיל."""
    import subprocess
    import webbrowser
    import config
    browser = _find_browser()
    if browser:
        args = [browser, "--app=" + url, "--user-data-dir=" + config.BROWSER_PROFILE,
                "--no-first-run", "--no-default-browser-check", "--start-maximized",
                "--disable-features=Translate", "--lang=he"]
        try:
            return subprocess.Popen(args)
        except OSError:
            pass
    webbrowser.open(url)
    return None


def main():
    import logging
    import threading
    import time

    import config
    _setup_logging()
    log = logging.getLogger("app")

    cfg = config.load_config()
    no_browser = "--no-browser" in sys.argv or os.environ.get("ADVANCEDPDF_NO_BROWSER") == "1"
    port = int(os.environ.get("ADVANCEDPDF_PORT") or cfg.get("port") or config.DEFAULT_PORT)
    owner = _port_owner(port)
    if owner == "self":
        # כבר רץ מופע: רק פותחים חלון נוסף אליו
        if not no_browser:
            _open_window("http://127.0.0.1:%d/" % port, wait=False)
        return
    if owner == "other":
        port = _free_port()
        cfg["port"] = port
        config.save_config(cfg)
        log.info("port busy, using %d", port)

    import database
    import indexer
    import server

    db = database.Database(config.DB_PATH)
    ix = indexer.Indexer(db, config.TREE_FILE, ocr=lambda: server.ocr_options(cfg))
    state = server.State(db, ix, cfg, port)
    app = server.create_app(state)
    url = "http://127.0.0.1:%d/" % port

    def watch(proc):
        if proc is not None:
            proc.wait()
            # הדפדפן נסגר. אם בכל זאת עוד יש דופק (חלון שנפתח למופע הקיים), ממשיכים להמתין.
            time.sleep(5)
        while True:
            if time.time() - state.last_heartbeat > (20 if proc is not None else 120):
                log.info("window closed, exiting")
                ix.stop()
                os._exit(0)
            time.sleep(2)

    if not no_browser:
        def launch():
            time.sleep(0.4)
            proc = _open_window(url, wait=True)
            watch(proc)
        threading.Thread(target=launch, daemon=True).start()

    log.info("starting on %s", url)
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
