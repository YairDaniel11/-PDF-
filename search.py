"""חיפוש בתוכן.

שלב 1: FTS5 (טוקנייזר trigram) מוצא את העמודים שמכילים את המחרוזות.
שלב 2: ביטוי רגולרי בודק את אופן ההתאמה שנבחר ובונה קטע תצוגה.

אופני התאמה:
  word   - מילה שלמה, מותר לפניה עד 3 אותיות שימוש (ו ה ב כ ל מ ש).
           "שבת" מוצא את "בשבת" ו"והשבת" אבל לא את "שבתאי".
  part   - חלק ממילה (כל מקום שבו המחרוזת מופיעה).
  exact  - מילה שלמה בדיוק, בלי אותיות שימוש.
אופני צירוף:
  phrase - המילים ברצף אחד (ברירת מחדל).
  all    - כל המילים באותו עמוד, בכל סדר.
  any    - לפחות אחת מהמילים.
  near   - כל המילים, במרחק של עד N מילים זו מזו.
אפשרות נוספת: spelling = כתיב מלא וחסר (ו' וי' אופציונליות בכל מקום במילה).
"""
import re
import time

import database as dbm
from textnorm import normalize

MAX_RESULTS = 2000
TIME_BUDGET = 8.0      # שניות; אחר כך מחזירים את מה שנמצא
SNIPPET_BEFORE = 70
SNIPPET_AFTER = 110

PREFIX = "[ובכלמשה]{0,3}"
WORD_CHAR = r"[^\W_]"  # אות או ספרה (כולל עברית)


def _fts_term(s):
    return '"' + s.replace('"', '""') + '"'


MAX_TRIGRAMS = 16


def _trigram_query(term):
    """מחרוזת -> AND של השלשות שלה (האינדקס שומר שלשות בלי מיקומים)."""
    grams = list(dict.fromkeys(term[i:i + 3] for i in range(len(term) - 2)))
    if len(grams) > MAX_TRIGRAMS:  # מספיק מדגם; הביטוי הרגולרי בודק את השאר
        step = len(grams) / float(MAX_TRIGRAMS)
        grams = [grams[int(i * step)] for i in range(MAX_TRIGRAMS)]
    return "(" + " AND ".join(_fts_term(g) for g in grams) + ")"


def _spelling(term):
    """כתיב מלא וחסר: "שבת" מוצא גם "שבית", ו"חכמה" מוצא גם "חוכמה"."""
    out = []
    letters = list(term)
    for i, ch in enumerate(letters):
        if ch in "וי":
            out.append(ch + "?")
        elif ch == " ":
            out.append(r"\s+")
            continue
        else:
            out.append(re.escape(ch))
        nxt = letters[i + 1] if i + 1 < len(letters) else " "
        if "\u05d0" <= ch <= "\u05ea" and "\u05d0" <= nxt <= "\u05ea":
            out.append("[וי]{0,2}")
    return "".join(out)


def _term_regex(term, match, spelling=False):
    t = _spelling(term) if spelling else re.escape(term).replace(r"\ ", r"\s+")
    if match == "part":
        return t
    if match == "exact":
        return r"(?<!%s)%s(?!%s)" % (WORD_CHAR, t, WORD_CHAR)
    return r"(?<!%s)%s%s(?!%s)" % (WORD_CHAR, PREFIX, t, WORD_CHAR)


def build_query(q, match="word", combine="phrase", spelling=False):
    """מחזיר (שאילתת FTS או None, רשימת ביטויים רגולריים, מצב צירוף)."""
    nq = normalize(q)
    if not nq:
        return None, [], combine
    if combine == "phrase":
        terms = [nq]
    else:
        terms = list(dict.fromkeys(nq.split(" ")))
    if combine == "near" and len(terms) < 2:
        combine = "all"
    regs = [re.compile(_term_regex(t, match, spelling), re.IGNORECASE) for t in terms]
    if spelling:
        return None, regs, combine  # האותיות במסמך שונות מהשאילתה, אין סינון FTS
    if dbm.TRIGRAM:
        fts_terms = [_trigram_query(t) for t in terms if len(t) >= 3]
        if combine == "any" and len(fts_terms) != len(terms):
            fts = None  # מילה קצרה בצירוף "או": אין דרך לסנן ב-FTS
        else:
            fts = (" OR " if combine == "any" else " AND ").join(fts_terms) or None
    else:
        words = [w for t in terms for w in t.split(" ")]
        fts = (" OR " if combine == "any" else " AND ").join(_fts_term(w) for w in words) or None
    return fts, regs, combine


def make_snippet(content, regs, before=SNIPPET_BEFORE, after=SNIPPET_AFTER):
    """קטע סביב ההתאמה הראשונה, כרשימת [טקסט, האם_מודגש] (בלי HTML)."""
    spans = []
    for r in regs:
        spans.extend(m.span() for m in r.finditer(content))
    if not spans:
        return [[content[:before + after], False]], 0
    spans.sort()
    first = spans[0][0]
    start = max(0, first - before)
    end = min(len(content), spans[0][1] + after)
    if start > 0:
        sp = content.find(" ", start, first)
        start = sp + 1 if sp != -1 else start
    if end < len(content):
        sp = content.rfind(" ", spans[0][1], end)
        end = sp if sp != -1 else end
    out, pos = [], start
    for a, b in spans:
        if a < pos or a >= end:
            continue
        b = min(b, end)
        if a > pos:
            out.append([content[pos:a], False])
        out.append([content[a:b], True])
        pos = b
    if pos < end:
        out.append([content[pos:end], False])
    if start > 0:
        out.insert(0, ["…", False])
    if end < len(content):
        out.append(["…", False])
    return out, len(spans)


def _near(content, regs, distance):
    """כל המילים מופיעות בחלון של distance מילים לכל היותר."""
    word_starts = [0] + [m.end() for m in re.finditer(" ", content)]
    import bisect
    positions = []
    for r in regs:
        pos = [bisect.bisect_right(word_starts, m.start()) for m in r.finditer(content)]
        if not pos:
            return False
        positions.append(pos)
    for p0 in positions[0]:
        if all(any(abs(p - p0) <= distance for p in pl) for pl in positions[1:]):
            return True
    return False


def _matches(content, regs, combine, distance=10):
    if combine == "any":
        return any(r.search(content) for r in regs)
    if combine == "near":
        return _near(content, regs, distance)
    return all(r.search(content) for r in regs)


def search(db, q, match="word", combine="phrase", scope=None, file_id=None, limit=MAX_RESULTS,
           spelling=False, distance=10, context=30):
    if match not in ("word", "part", "exact"):
        match = "word"
    if combine not in ("phrase", "all", "any", "near"):
        combine = "phrase"
    distance = max(1, min(int(distance or 10), 100))
    context = max(5, min(int(context or 30), 200))
    before, after = context * 2, context * 4  # בערך 6 תווים למילה, רוב הקטע אחרי ההתאמה
    fts, regs, combine = build_query(q, match, combine, spelling)
    if not regs:
        return {"results": [], "total": 0, "truncated": False}

    where, params = [], []
    if fts:
        where.append("pages MATCH ?")
        params.append(fts)
    if file_id:
        where.append("pages.rowid BETWEEN ? AND ?")
        params += [dbm.page_rowid(file_id, 0), dbm.page_rowid(file_id, dbm.PAGE_SPAN - 1)]
    sql = "SELECT rowid, content FROM pages"
    if where:
        sql += " WHERE " + " AND ".join(where)

    scope_ids = None
    started = time.time()
    results, truncated = [], False
    with db.read() as conn:
        if scope:
            like = scope.rstrip("/").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
            scope_ids = {r[0] for r in conn.execute(
                "SELECT id FROM files WHERE path LIKE ? ESCAPE '\\'", (like,))}
        files = {}
        for rowid, content in conn.execute(sql, params):
            fid, page = dbm.rowid_split(rowid)
            if scope_ids is not None and fid not in scope_ids:
                continue
            if not _matches(content, regs, combine, distance):
                continue
            if fid not in files:
                files[fid] = conn.execute("SELECT path, filename, folder FROM files WHERE id=?",
                                          (fid,)).fetchone()
            f = files[fid]
            if f is None:
                continue
            snip, hits = make_snippet(content, regs, before, after)
            results.append({"id": fid, "name": f["filename"], "folder": f["folder"],
                            "path": f["path"], "page": page, "hits": hits, "snippet": snip})
            if len(results) >= limit or time.time() - started > TIME_BUDGET:
                truncated = True
                break
    results.sort(key=lambda r: (r["folder"].lower(), r["name"].lower(), r["page"]))
    return {"results": results, "total": len(results), "truncated": truncated,
            "query": normalize(q)}


def page_terms(q, combine="phrase"):
    """המילים שיש לסמן בתוך הספר (עבור המציג)."""
    nq = normalize(q)
    if not nq:
        return []
    return [nq] if combine == "phrase" else list(dict.fromkeys(nq.split(" ")))
