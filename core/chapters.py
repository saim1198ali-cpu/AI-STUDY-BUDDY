"""Work out which chapter/unit every page of a (scanned) book belongs to.

Signals used, strongest first:
  1. a chapter map typed by the administrator (always wins, see parse_map)
  2. running footers such as "Unit 3: Programming Fundamentals"
  3. unit/chapter opener pages ("UNIT 4" followed by the title)
  4. exercise numbers: "EXERCISE 4.2" can only appear inside chapter 4 (great for maths books)
Chapters must run 1, 2, 3 ... in order, which rejects most OCR mistakes."""
import re
from collections import Counter

# running footer/header such as "Unit 3: Programming Fundamentals >"
FOOT = re.compile(r"(?:unit|chapter|lesson)\s*[-:.]?\s*(\d{1,2})\s*[:.\-]\s*([^<>\n|]{3,80})", re.I)
# an opener such as "UNIT 4" / "Chapter 4" on its own line, optionally followed by the title line
HEAD = re.compile(r"^[ \t]*(?:unit|chapter|lesson)[ \t]*[-:.]?[ \t]*(\d{1,2})[ \t]*$(?:\s*\n[ \t]*([^\n]{3,70}))?", re.I | re.M)
EXER = re.compile(r"^[ \t]*(?:review[ \t]+)?exercise[ \t]*(\d{1,2})[ \t]*[.,:\-]?[ \t]*(\d{1,2})?\b", re.I | re.M)


def _is_contents(t):
    return bool(re.search(r"table of contents|^\s*contents\s*$", t[:300], re.I | re.M)) or len(re.findall(r"\.{5,}", t)) >= 5


def _clean_title(t):
    t = re.sub(r"\s+", " ", t or "").strip(" .:-|>")
    return t if re.search(r"[A-Za-z؀-ۿ]{3}", t) else ""


def exercise_label(m, chapter=None):
    """EXER match -> '4.2' (or 'Review 4'). Handles OCR reading '4.2' as '42' when the chapter is known."""
    full = m.group(0).lower()
    a, b = m.group(1), m.group(2)
    if "review" in full and not b:
        return f"Review {a}"
    if b is None and len(a) == 2 and chapter and a.startswith(str(chapter)) and len(str(chapter)) == 1:
        a, b = a[0], a[1]
    if b is None:
        return None
    return f"{int(a)}.{int(b)}"


def detect_chapters(texts):
    n = len(texts)
    explicit = [None] * n        # (chapter, title) from footers / openers
    exer = [None] * n            # chapter number implied by an exercise marker
    skip = [False] * n
    for i, t in enumerate(texts):
        if _is_contents(t):
            skip[i] = True
            continue
        m = FOOT.findall(t[-250:]) or FOOT.findall(t[:250])
        if m:
            explicit[i] = (int(m[-1][0]), _clean_title(m[-1][1]))
            continue
        m = HEAD.search(t[:400])
        if m:
            explicit[i] = (int(m.group(1)), _clean_title(m.group(2)))
            continue
        e = EXER.search(t)
        if e:
            a = e.group(1)
            exer[i] = [int(a)] + ([int(a[0])] if len(a) == 2 and not e.group(2) else [])   # "EXERCISE 11" may be 1.1
    out, cur = [None] * n, None
    titles = {}
    for i in range(n):
        if skip[i]:
            continue
        cands = [explicit[i][0]] if explicit[i] else (exer[i] or [])
        for cand in cands:
            if (cand == cur) or (cur is None and cand <= 3) or (cur is not None and cur < cand <= cur + 2):
                cur = cand
                if explicit[i] and explicit[i][1]:
                    titles.setdefault(cand, Counter())[explicit[i][1]] += 1
                break
        out[i] = cur
    # the page(s) right before an opener ("Learning outcomes" pages) belong to the opener's chapter
    for i in range(n - 1):
        if out[i] is None and out[i + 1] is not None and not skip[i] and "learning outcomes" in texts[i][:800].lower():
            out[i] = out[i + 1]
    best = {k: v.most_common(1)[0][0] for k, v in titles.items()}
    return [(c, best.get(c, "")) if c else (None, "") for c in out]


_DIG = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_MAPLINE = re.compile(r"^\s*(\d{1,3})\s*[,\t|;]\s*(.*?)\s*[,\t|;]\s*(\d{1,4})\s*$")


_OFFSET = re.compile(r"^\s*(?:offset|shift|add)\s*[:=]\s*([+-]?\d{1,3})\s*$", re.I | re.M)


def map_offset(text):
    """A line  'offset: 4'  in the chapter map box means: add 4 to every page number written there
    (so you can type the PRINTED page numbers of the contents page and set the shift once)."""
    m = _OFFSET.search((text or "").translate(_DIG))
    return int(m.group(1)) if m else 0


def parse_map(text):
    """'1, Real Numbers, 9' lines -> [(chapter, title, start_page)] sorted by start page.
    Tolerant: the title may contain commas, bullets or tabs; Urdu digits are accepted; bad lines are ignored."""
    rows, off = [], map_offset(text)
    for line in (text or "").translate(_DIG).splitlines():
        m = _MAPLINE.match(line)
        if m:
            title = re.sub(r"^[\s•·●▪‣\-–—*]+", "", m.group(2)).strip()
            rows.append((int(m.group(1)), re.sub(r"\s+", " ", title), int(m.group(3))))
            continue
        m = re.match(r"^\s*(\d{1,3})\s*[,\t|;]\s*(\d{1,4})\s*$", line)          # "1, 9" (no title)
        if m:
            rows.append((int(m.group(1)), "", int(m.group(2))))
    return sorted([(c, tt, s + off) for c, tt, s in rows if s + off >= 1], key=lambda r: r[2])


def apply_map(rows, n_pages):
    """-> [(chapter, title)] for pages 1..n_pages. Pages before the first start page are front matter (None)."""
    out = [(None, "")] * n_pages
    for k, (c, t, start) in enumerate(rows):
        end = rows[k + 1][2] - 1 if k + 1 < len(rows) else n_pages
        for p in range(max(start, 1), min(end, n_pages) + 1):
            out[p - 1] = (c, t or f"Unit {c}")
    return out


def make_map(chs):
    """Detected chapters -> text for the Book.chapter_map box, so the administrator can correct it."""
    seen, lines = set(), []
    for i, (c, t) in enumerate(chs):
        if c and c not in seen:
            seen.add(c)
            lines.append(f"{c}, {t or 'Unit ' + str(c)}, {i + 1}")
    return "\n".join(lines)


EXLINE = re.compile(r"^\s*(?:(review|miscellaneous|misc\.?)\s*(?:exercise)?|exercise)\s*(\d{1,2}\s*[.,]\s*\d{1,2}|\d{1,2})?\s*[,\t|;:]\s*(\d+)\s*(?:[-,;]\s*(\d+))?\s*$", re.I)


def parse_exercises(text, rows, n_pages):
    """Lines such as  'exercise 1.1, 12'  /  'exercise 1.2, 20-22'  /  'Miscellaneous exercise, 25'  in the chapter map box
    -> [(chapter, label, first_page, last_page)]. The chapter is the unit that contains the first page."""
    found, off = [], map_offset(text)
    for line in (text or "").translate(_DIG).splitlines():
        m = EXLINE.match(line)
        if not m:
            continue
        kind, num, a, b = m.group(1), m.group(2), int(m.group(3)) + off, m.group(4)
        b = str(int(b) + off) if b else None
        ch = next((c for c, _t, start in reversed(rows) if start <= a), None)
        if ch is None or a > n_pages:
            continue                                         # before the first unit / outside the book: ignore
        if kind or not num:
            label = f"Review {ch}"
        else:
            x, y = re.split(r"\s*[.,]\s*", num) if re.search(r"[.,]", num) else (num[0], num[1:] or "0")
            label = f"{int(x)}.{int(y)}"
        found.append((ch, label, a, int(b) if b else None))
    found.sort(key=lambda f: f[2])
    out = []
    for k, (ch, label, a, b) in enumerate(found):
        nxt = found[k + 1][2] - 1 if k + 1 < len(found) else n_pages
        unit_end = next((s - 1 for _c, _t, s in rows if s > a), n_pages)         # never run into the next unit
        end = b or max(a, min(nxt, unit_end, a + 5))
        out.append((ch, label, a, min(max(end, a), n_pages)))
    return out
