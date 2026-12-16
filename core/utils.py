import math, re
from collections import Counter
from .models import Book, Page

STOP = set("the and for are but not you all any can had her was one our out has have his how its may new now old see "
           "two way who did get use that this with from they will what when where which while would there their "
           "about explain tell please give show make does into than then them these those been being some such "
           "very more most also just like want need help why write solve tell state define describe list example examples".split())


def ready_books():
    return Book.objects.filter(status="ready", kind="book")


def ready_papers():
    return Book.objects.filter(status="ready", kind="paper")


def catalog():
    """{class: {subject: [[chapter, title], ...]}} for the home-page dropdowns."""
    out = {}
    for b in ready_books():
        subj = out.setdefault(b.class_level, {}).setdefault(b.subject, {})
        for c, t in b.pages.exclude(chapter=None).values_list("chapter", "chapter_title").distinct():
            if c not in subj or (t and not subj[c]):
                subj[c] = t
    return {c: {s: [[n, t] for n, t in sorted(chs.items())] for s, chs in subs.items()} for c, subs in out.items()}


def _stem(w):
    for suf in ("ing", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[:-len(suf)]
    return w


def _tokens(text, drop_stop=True):
    words = re.findall(r"[a-z0-9]{3,}", text.lower())
    if drop_stop:                                   # for queries: ignore filler words and pure numbers
        words = [w for w in words if w not in STOP and not w.isdigit()]
    return [_stem(w) for w in words]


_CACHE = {}


def _page_counts(p):
    """Word counts of a page, cached in memory so searching a big scanned book stays fast."""
    k = (p.pk, len(p.text))
    c = _CACHE.get(k)
    if c is None:
        if len(_CACHE) > 20000:
            _CACHE.clear()
        c = _CACHE[k] = Counter(_tokens(p.text, drop_stop=False))
    return c


def _rank(pages, query, chapter=None, boost=1.0, min_cover=0.0):
    """TF-IDF style relevance score of each page for the query. Returns [(score, page)]."""
    q = set(_tokens(query))
    if not q:
        return [(0.0, p) for p in pages]
    counts = [_page_counts(p) for p in pages]
    n = len(pages)
    df = {w: sum(1 for c in counts if w in c) for w in q}
    out = []
    for p, c in zip(pages, counts):
        hit = [w for w in q if c.get(w)]
        s = sum((1 + math.log(c[w])) * (math.log((n + 1) / (df[w] + 0.5)) + 0.1) for w in hit)
        if len(hit) < math.ceil(min_cover * len(q)):
            s = 0.0                                  # page only matches a stray word of the question
        if chapter is not None and p.chapter == chapter:
            s *= boost
        out.append((s, p))
    return out


def _pack(ranked, limit, min_score=None):
    ranked = sorted(ranked, key=lambda x: -x[0])
    chosen, size = [], 0
    for s, p in ranked:
        if min_score is not None and s <= min_score:
            break
        if size + len(p.text) > limit and chosen:
            break
        chosen.append(p)
        size += len(p.text)
    chosen.sort(key=lambda p: (p.book_id, p.number))
    return "\n\n".join(f"[Page {p.number}]\n{p.text}" for p in chosen)


def build_context(student, query="", limit=28000, whole_book=False):
    """Pick the most relevant book pages for the student's class/subject.

    whole_book=False (notes/quiz/worksheet): pages of the chosen chapter, best matches for the topic first.
    whole_book=True  (chatbot): search the WHOLE book; pages of the current chapter get a boost. If nothing in
    the book matches the question the context is empty, so the AI answers from its own knowledge.
    Returns (context_text, book_exists)."""
    from .ai import context_chars
    limit = min(limit, context_chars())
    pages = list(Page.objects.filter(book__in=ready_books().filter(
        class_level__iexact=student["class"], subject__iexact=student["subject"])))
    if not pages:
        return "", False
    if whole_book:
        ranked = _rank(pages, query, chapter=student["chapter"], boost=1.5, min_cover=0.4)
        top = max((x for x, _ in ranked), default=0.0)
        return _pack(ranked, limit, min_score=max(0.0, top * 0.4)), True
    scope = [p for p in pages if p.chapter == student["chapter"]] or pages
    ranked = _rank(scope, query)
    if _tokens(query) and max((x for x, _ in ranked), default=0.0) <= 0 and scope is not pages:
        ranked = _rank(pages, query, min_cover=0.5)          # topic is not in that chapter: look in the whole book
    if _tokens(query) and max((x for x, _ in ranked), default=0.0) <= 0:
        return "", True                                       # nothing in the book matches: AI uses its own knowledge
    return _pack(ranked, limit, min_score=0.0), True
