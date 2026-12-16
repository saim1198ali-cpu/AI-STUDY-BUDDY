"""Chapter map made by the AI from the book's own table of contents (works for scanned books of any subject).

1. Gemini reads the first pages as images and lists the units/lessons with their PRINTED page numbers.
2. It reads the printed page numbers of a few sample pages, which gives the offset between PDF page and printed page.
3. start PDF page = printed page + offset  ->  the lines of the chapter map."""
import re
from statistics import median
from .ai import ask_json, AIError
from .study import page_jpeg, SYS
from .chapters import make_map

FRONT = 14


def _chunks(items, n):
    return [items[i:i + n] for i in range(0, len(items), n)]


CONTENTS_TASK = (
    "These are pages {nums} (PDF page numbers, in this order) from the beginning of a school textbook. Find the TABLE OF CONTENTS "
    "(فہرست / Contents) if it is on these pages. List every unit / chapter / lesson (سبق، باب، یونٹ، نظم، غزل، حمد، نعت...) in "
    "the order printed, with the PAGE NUMBER printed next to it in the contents. Number them 1, 2, 3 ... in order of appearance "
    "(if a unit number is printed use it). Write each title exactly as printed, in its own script. Skip things that are not lessons "
    "(preface, index, answers, glossary). If these pages contain no table of contents return an empty list.\n"
    'Return JSON: {"units": [{"no": 1, "title": "...", "page": 9}]}')

OFFSET_TASK = (
    "These are pages {nums} (PDF page numbers, in this order) of a school textbook. For each page read the page number PRINTED on the "
    "page itself (usually at the bottom or top corner; it may be in Urdu digits ۱۲۳). If a page has no printed number use null.\n"
    'Return JSON: {"pages": [{"pdf_page": 40, "printed": 31}]}')


def _digits(v):
    s = str(v).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    m = re.search(r"\d+", s)
    return int(m.group()) if m else None


def _fill(task, nums):
    return task.replace("{nums}", ", ".join(map(str, nums)))


def make_ai_map(book, total_pages):
    """-> map text ('1, Title, 9' lines) for the book. Raises AIError with a plain-words reason."""
    units = {}
    for chunk in _chunks(list(range(1, min(total_pages, FRONT) + 1)), 5):
        imgs = [page_jpeg(book, n, scale=1.2, quality=70, max_side=1400) for n in chunk]
        raw = ask_json(SYS, _fill(CONTENTS_TASK, chunk), 3000, temp=0.0, images=imgs)
        for u in (raw.get("units") or []) if isinstance(raw, dict) else []:
            pg = _digits(u.get("page")) if isinstance(u, dict) else None
            title = re.sub(r"\s+", " ", str(u.get("title", ""))).strip(" .:-")
            if pg and title:
                units.setdefault(title, pg)
    rows = sorted(units.items(), key=lambda kv: kv[1])
    if len(rows) < 2:
        raise AIError("No table of contents was found on the first pages of this book.")
    # PDF page <-> printed page: read three spread-out pages
    last_printed = rows[-1][1]
    sample = sorted({max(1, int(total_pages * f)) for f in (0.25, 0.5, 0.75)})
    sample = [n for n in sample if n > FRONT] or sample
    imgs = [page_jpeg(book, n, scale=1.2, quality=70, max_side=1400) for n in sample]
    raw = ask_json(SYS, _fill(OFFSET_TASK, sample), 800, temp=0.0, images=imgs)
    diffs = []
    for e in (raw.get("pages") or []) if isinstance(raw, dict) else []:
        try:
            pr = _digits(e.get("printed"))
            if pr:
                diffs.append(int(e["pdf_page"]) - pr)
        except (KeyError, TypeError, ValueError):
            pass
    if not diffs:
        raise AIError("The printed page numbers could not be read, so the PDF page of each unit is unknown.")
    off = int(median(diffs))
    lines, prev = [], 0
    for i, (title, pg) in enumerate(rows, 1):
        start = pg + off
        if start <= prev or start > total_pages:
            continue                                  # impossible number: skip rather than write a wrong map
        lines.append(f"{i}, {title.replace(',', ' ')}, {start}")
        prev = start
    if len(lines) < 2:
        raise AIError("The page numbers found were not consistent. Fill the chapter map by hand.")
    return "\n".join(lines), off, len(rows)
