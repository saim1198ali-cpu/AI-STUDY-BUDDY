"""Past papers from a web link. One FBISE PDF holds the papers of ALL subjects, so every page gets a subject label
(Page.chapter_title) and the Past papers page only reads the pages of the student's subject."""
import re, urllib.parse, urllib.request

CLASS_BY_CODE = {"SSC-I": "9", "SSC-II": "10", "HSSC-I": "11", "HSSC-II": "12"}
COMBINED = re.compile(r"^\s*(all|combined|every|multiple|mixed)", re.I)

# longest names first so "Computer Science" wins over "Science"
SUBJECTS = ["Computer Science", "Pakistan Studies", "Islamic Studies", "General Science", "Further Mathematics",
            "Principles of Accounting", "Physical Education", "Home Economics", "Fine Arts", "Mathematics", "Physics",
            "Chemistry", "Biology", "English", "Urdu", "Islamiat", "Economics", "Statistics", "Education", "Psychology",
            "Sociology", "Geography", "Accounting", "Commerce", "Civics", "Arabic", "Persian", "Punjabi", "Sindhi", "Pashto",
            "Banking", "Business", "Philosophy", "History", "Nazra Quran", "Quran"]
ALIAS = {"math": "mathematics", "maths": "mathematics", "islamic": "islamiat", "islamic studies": "islamiat",
         "pak studies": "pakistan studies", "pakistan study": "pakistan studies", "cs": "computer science",
         "computer": "computer science", "اردو": "urdu", "اسلامیات": "islamiat", "انگریزی": "english"}
MARKERS = re.compile(r"time\s*allowed|total\s*marks|max(?:imum)?\.?\s*marks|roll\s*(?:no|number)|subject|paper\s*code|"
                     r"annual\s*20|supplementary|hssc|ssc|part\s*[-–]?\s*(?:i|ii)\b|question\s*paper|candidate", re.I)
_SUBJ_RE = re.compile(r"(?<![a-z])(" + "|".join(re.escape(s) for s in SUBJECTS) + r")(?![a-z])", re.I)


def norm(s):
    s = re.sub(r"\s+", " ", (s or "").strip().lower())
    return ALIAS.get(s, s)


def subject_matches(label, subject):
    a, b = norm(label), norm(subject)
    return bool(a and b and a == b)


def is_combined(paper):
    return bool(COMBINED.match(paper.subject or "")) or not (paper.subject or "").strip()


def derive(url):
    """URL -> dict(class, year, title, name) guessed from names like .../2026/HSSC-II-1_Annual.pdf"""
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    name = path.rsplit("/", 1)[-1] or "paper.pdf"
    year = (re.search(r"(20\d\d|19\d\d)", path) or [None, ""])[1]
    code = re.search(r"(HSSC|SSC)[\s_\-]*(II|I)\b", name, re.I)
    cls = CLASS_BY_CODE.get(f"{code.group(1).upper()}-{code.group(2).upper()}", "") if code else ""
    sess = (re.search(r"(annual|supplementary|supply)", name, re.I) or [None, ""])[1].capitalize()
    title = " ".join(x for x in ["FBISE", code.group(0).upper().replace(" ", "-") if code else "", year, sess] if x)
    return {"class": cls, "year": (year + (" " + sess if sess else "")).strip(), "title": title, "name": name}


def download(url, limit=200 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (StudyBuddy)"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read(limit + 1)
    except Exception as e:
        raise ValueError(f"Could not download it ({type(e).__name__}). Check the link and the internet connection.")
    if len(data) > limit:
        raise ValueError("The file is larger than 200 MB.")
    if not data[:1024].lstrip().startswith(b"%PDF"):
        raise ValueError("The link is not a PDF file.")
    return data


def label_pages(texts):
    """Subject of every page from the paper header ('' when unknown). A page starts a new paper only if its first lines show
    a subject name together with a paper-header word (Time allowed, Marks, Roll No ...); other pages continue the last paper."""
    out, cur = [], ""
    for t in texts:
        head = (t or "")[:700]
        m = _SUBJ_RE.search(head) if MARKERS.search(head) else None
        if m:
            cur = " ".join(w.capitalize() for w in m.group(1).split())
        out.append(cur)
    return out


def _slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_") or "subject"


def split_paper(book):
    """One PDF that joins many subjects -> one past paper per subject (own PDF, own pages, text copied: no new OCR).
    The original is kept as an archive entry (subject 'Archive (split)') so nothing is lost. Returns how many were made."""
    import os
    from collections import OrderedDict
    import pypdfium2 as pdfium
    from django.conf import settings
    from .models import Book, Page
    groups = OrderedDict()
    for p in Page.objects.filter(book=book).order_by("number"):
        if p.chapter_title:
            groups.setdefault(p.chapter_title, []).append(p)
    if len(groups) < 2:
        return 0
    base = book.title.split(" – ")[0]
    Book.objects.filter(kind="paper", title__startswith=base + " – ", class_level=book.class_level, year=book.year).delete()   # re-split
    src = pdfium.PdfDocument(book.pdf.path)
    out_dir = os.path.join(settings.MEDIA_ROOT, "books")
    os.makedirs(out_dir, exist_ok=True)
    made = 0
    try:
        for label, pages in groups.items():
            name = f"{_slug(base)}_{_slug(label)}.pdf"
            new = pdfium.PdfDocument.new()
            new.import_pages(src, [p.number - 1 for p in pages])
            new.save(os.path.join(out_dir, name))
            new.close()
            child = Book.objects.create(title=f"{base} – {label}", class_level=book.class_level, subject=label, kind="paper",
                                        year=book.year, pdf=f"books/{name}", status="ready", total_pages=len(pages),
                                        pages_done=len(pages), message="split from the combined paper")
            Page.objects.bulk_create([Page(book=child, number=i + 1, chapter=1, chapter_title=label, text=p.text)
                                      for i, p in enumerate(pages)])
            made += 1
    finally:
        src.close()
    Book.objects.filter(pk=book.pk).update(subject="Archive (split)")
    return made
