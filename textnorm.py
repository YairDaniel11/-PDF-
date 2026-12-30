"""נרמול טקסט לחיפוש: הסרת ניקוד וטעמים, איחוד גרש/גרשיים ורווחים.

אותה פונקציה רצה גם בזמן האינדוקס וגם על מילות החיפוש, כך שחיפוש בלי
ניקוד מוצא טקסט מנוקד, ו"שו"ע" מוצא גם את הגרשיים העבריים.
"""
import re
import unicodedata

# סימנים שהופכים לרווח (מקף עליון, פסק, סוף פסוק) או לגרש/גרשיים רגילים.
_TRANSLATE = {
    0x05BE: " ",   # מקף עליון
    0x05C0: " ",   # פסק
    0x05C3: " ",   # סוף פסוק
    0x05F3: "'",   # גרש עברי
    0x05F4: '"',   # גרשיים עבריים
    0x2018: "'", 0x2019: "'", 0x201B: "'", 0x2032: "'",
    0x201C: '"', 0x201D: '"', 0x201F: '"', 0x2033: '"',
    0x00A0: " ", 0x2007: " ", 0x202F: " ",
    0x00AD: None,  # מקף רך
    0x200B: None, 0x200C: None, 0x200D: None, 0x200E: None, 0x200F: None,
    0x202A: None, 0x202B: None, 0x202C: None, 0x202D: None, 0x202E: None,
    0x2066: None, 0x2067: None, 0x2068: None, 0x2069: None, 0xFEFF: None,
}

_SPACES = re.compile(r"\s+")
# סימנים מצורפים: ניקוד וטעמים עבריים (0591-05C7) וסימנים לטיניים/ערביים נפוצים.
_MARKS = re.compile("[\u0300-\u036f\u0483-\u0489\u0591-\u05c7\u0610-\u061a\u064b-\u065f\u0670"
                    "\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f]")


def normalize(text):
    """מחזיר טקסט בלי ניקוד, טעמים וסימני כיווניות, עם רווח אחד בין מילים."""
    if not text:
        return ""
    text = text.translate(_TRANSLATE)
    # NFKD מפרק גם אותיות "מוכנות" (כמו שׁ או אַ מטווח FB1D-FB4F) לאות + סימן.
    text = unicodedata.normalize("NFKD", text)
    text = _MARKS.sub("", text)
    return _SPACES.sub(" ", text).strip().lower()


# ---------- טקסט עברי בסדר "ויזואלי" (הפוך) ----------
# בחלק מקובצי ה-PDF העבריים (בעיקר ישנים) הטקסט שמור מימין לשמאל הפוך,
# והחילוץ מחזיר "תישארב" במקום "בראשית". מזהים זאת לפי אותיות סופיות:
# בטקסט תקין הן בסוף מילה, בטקסט הפוך הן בתחילתה.
_FINALS = "ךםןףץ"
_HEB_WORD = re.compile(r"[\u05d0-\u05ea]{2,}")
_LTR_RUN = re.compile(r"[0-9A-Za-z][0-9A-Za-z.,:/\-]*[0-9A-Za-z]|[0-9A-Za-z]")
_MIRROR = str.maketrans("()[]{}<>", ")(][}{><")


def final_letter_counts(text):
    """(מילים שמתחילות באות סופית, מילים שמסתיימות באות סופית)."""
    start = end = 0
    for w in _HEB_WORD.findall(text):
        if w[0] in _FINALS:
            start += 1
        if w[-1] in _FINALS:
            end += 1
    return start, end


def looks_reversed(text=None, counts=None):
    start, end = counts if counts is not None else final_letter_counts(text)
    return (start >= 3 and start > end * 2) or (start >= 2 and end == 0)


def _reverse_line(line):
    rev = line[::-1].translate(_MIRROR)
    # מספרים ומילים לועזיות חוזרים לכיוון הנכון
    return _LTR_RUN.sub(lambda m: m.group(0)[::-1], rev)


def reverse_lines(text):
    return "\n".join(_reverse_line(l) for l in text.split("\n"))


def fix_visual_order(text):
    """מחזיר (טקסט, האם_תוקן)."""
    if not looks_reversed(text):
        return text, False
    return reverse_lines(text), True
