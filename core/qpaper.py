"""Question paper maker (FBISE pattern): 80 MCQs + 7 short questions + 3 long questions.

Three kinds of paper, all built from the OCR text of the scanned book:
  topic -> only the pages that match the topic the student typed
  unit  -> the whole chapter/unit the student chose
  book  -> the WHOLE book, unit by unit. Every unit gets its share of the questions (FBISE weightage entered by the
           administrator in Admin -> Books -> "Paper weightage", otherwise the size of the unit in the book).

Writing 80 MCQs in one AI call is slow and fails on free AI tiers, so the paper is made in small parts (10 MCQs per
part, then the short questions, then the 3 long questions). The browser loads the parts one after another with
static/core/progress.js and they appear in real time. Scanned pages with no readable text are OCR-ed on the spot
(Tesseract / RapidOCR from core/ocr.py) and the AI can also look at the page images (Gemini) as a last resort.
"""
import math, random, re, secrets
import markdown
from django.core.cache import cache
from django.utils.html import escape

from .ai import ask_json, has_gemini, context_chars, AIError
from .models import Page
from .ocr import is_urdu_subject
from .utils import ready_books, _rank

# ----------------------------------------------------------------------------- paper pattern (change here)
MCQ_TOTAL, SHORT_TOTAL, LONG_TOTAL = 80, 7, 3
MCQ_BATCH = 10                                   # MCQs written per AI call
MARKS = {"mcq": 1, "short": 4, "long": 8}        # marks of ONE question
LONG_SPLIT = (4, 4)                              # a long question has parts (a) and (b) with these marks
TOTAL_MARKS = MCQ_TOTAL * MARKS["mcq"] + SHORT_TOTAL * MARKS["short"] + LONG_TOTAL * MARKS["long"]
PLAN_TTL = 6 * 3600
SCOPES = ("topic", "unit", "book")

SYS = (
    "You are an experienced paper-setter of the Federal Board of Intermediate and Secondary Education (FBISE), Islamabad, "
    "writing a practice examination paper from the student's textbook. Use the supplied book excerpts (OCR text of a "
    "scanned book: it may contain small typos, fix them silently) and the book's own terminology. Questions must be "
    "correct, unambiguous and answerable from the syllabus of that book. If an excerpt is thin or garbled, complete the "
    "work with accurate, standard knowledge of the topic at the student's class level. Never refuse and never say that the "
    "book lacks something.")

MCQ_RULES = (
    "RULES for every MCQ:\n"
    "- FBISE style: a clear stem and exactly 4 options, exactly one correct, three plausible wrong options of similar length. "
    "Spread the correct answer over A, B, C and D.\n"
    "- Mix the levels like a board paper: about 30% knowledge (key term, fact, definition or formula in the book's own wording), "
    "40% understanding (why/how, cause and effect, compare/contrast), 30% application (a short scenario, a calculation, "
    "predict the output, find the error).\n"
    "- STRICTLY FORBIDDEN: fill-in-the-blank, missing letter/word, spelling or acronym-expansion questions, 'according to the "
    "passage/figure/page', page or figure numbers, and the options 'all of the above' / 'none of the above'.\n"
    "- Every stem must be understandable on its own. No two questions may test the same fact.\n"
    "- 'explanation' = one or two sentences saying why the answer is right.")


def _md(text):
    return markdown.markdown(escape(str(text or "")), extensions=["extra", "sane_lists"])


# ----------------------------------------------------------------------------- units of the book and their weight
def book_units(s):
    """{unit number: {"title": str, "pages": [page ids in book order]}} for the student's class and subject."""
    books = ready_books().filter(class_level__iexact=s["class"], subject__iexact=s["subject"])
    rows = Page.objects.filter(book__in=books, chapter__isnull=False).order_by("book_id", "number") \
        .values_list("id", "chapter", "chapter_title")
    units = {}
    for pid, ch, title in rows:
        u = units.setdefault(ch, {"title": "", "pages": []})
        u["pages"].append(pid)
        if title and not u["title"]:
            u["title"] = title
    return units


def parse_weights(text):
    """Admin lines  'unit, weight'  (e.g. '3, 12')  ->  {3: 12.0}."""
    out = {}
    for line in (text or "").splitlines():
        m = re.match(r"^\D*?(\d+)\D+?(\d+(?:\.\d+)?)", line.strip())
        if m:
            out[int(m.group(1))] = float(m.group(2))
    return out


def unit_weights(s, units):
    books = ready_books().filter(class_level__iexact=s["class"], subject__iexact=s["subject"])
    typed = parse_weights("\n".join(b.paper_weightage for b in books if b.paper_weightage))
    w = {n: typed[n] for n in typed if n in units and typed[n] > 0}
    if w:
        return w, "the FBISE weightage entered by the administrator"
    return {n: float(len(u["pages"])) for n, u in units.items()}, \
        "the size of each unit in the book (no FBISE weightage was entered for this book)"


def allocate(total, weights, minimum=0):
    """Split `total` between the keys of `weights` in proportion to their weight (largest remainder method)."""
    keys = [k for k, w in weights.items() if w > 0]
    if not keys:
        return {}
    if total < minimum * len(keys):
        minimum = 0
    out = {k: minimum for k in keys}
    left, tot = total - minimum * len(keys), sum(weights[k] for k in keys)
    quota = {k: left * weights[k] / tot for k in keys}
    for k in keys:
        out[k] += int(quota[k])
    rest = total - sum(out.values())
    for k in sorted(keys, key=lambda k: quota[k] - int(quota[k]), reverse=True)[:rest]:
        out[k] += 1
    return out


def pick_units(keys, weights, k, rng):
    """k units, distinct while possible, chosen at random but favouring heavy units (so every new paper differs)."""
    pool, out = list(keys), []
    while pool and len(out) < k:
        r, acc = rng.uniform(0, sum(weights[x] for x in pool)), 0
        for x in pool:
            acc += weights[x]
            if r <= acc:
                out.append(x)
                pool.remove(x)
                break
    while len(out) < k and keys:
        out.append(rng.choice(list(keys)))
    return sorted(out)


def topic_pages(ids, topic):
    pages = list(Page.objects.filter(pk__in=ids))
    ranked = [(sc, p) for sc, p in _rank(pages, topic, min_cover=0.5) if sc > 0]
    ranked = sorted(ranked, key=lambda x: -x[0])[:40]
    return [p.pk for p in sorted((p for _, p in ranked), key=lambda p: (p.book_id, p.number))]


# ----------------------------------------------------------------------------- the plan of one paper
def new_plan(s, scope):
    """Decide how many questions come from which unit and which pages. Saved for a few hours under a paper id."""
    rng = random.Random()
    units_all = book_units(s)
    if not units_all:
        raise AIError("The book for this class and subject has not been uploaded yet (or its chapters were not found).")
    note = basis = ""
    if scope == "book":
        weights, basis = unit_weights(s, units_all)
        use = {n: units_all[n] for n in sorted(weights)}
        mcq = allocate(MCQ_TOTAL, weights, minimum=1)
        short, long_ = pick_units(list(use), weights, SHORT_TOTAL, rng), pick_units(list(use), weights, LONG_TOTAL, rng)
        title = f"Whole book - {len(use)} units"
        if len(use) == 1 and "whole book" in next(iter(use.values()))["title"].lower():
            note = ("The chapters of this book were not detected, so the questions are spread over the whole book. "
                    "Administrator: fill the Chapter map in /admin/ -> Books for a unit-wise paper.")
    else:
        n = int(s["chapter"])
        if n not in units_all:
            raise AIError("No pages were found for this unit.")
        u = dict(units_all[n])
        title = f"Unit {n}" + (f" - {u['title']}" if u["title"] else "")
        topic = (s.get("topic") or "").strip()
        if scope == "topic" and topic and topic.lower() != "whole unit":
            narrowed = topic_pages(u["pages"], topic)
            if narrowed:
                u["pages"] = narrowed
                title += f" - {topic}"
                if len(narrowed) < 4:
                    note = (f"Only {len(narrowed)} book page(s) match this topic, so a few questions may look alike. "
                            "Choose 'Whole unit' for a broader paper.")
            else:
                note = "No page matched the topic closely, so the whole unit is used."
        use, weights = {n: u}, {n: 1.0}
        mcq, short, long_ = {n: MCQ_TOTAL}, [n] * SHORT_TOTAL, [n] * LONG_TOTAL
    units = []
    for n, u in use.items():
        units.append({"n": n, "title": u["title"], "pages": u["pages"], "mcq": mcq.get(n, 0),
                      "short": short.count(n), "long": long_.count(n)})
    slots = [(u["n"], i, u["mcq"]) for u in units for i in range(u["mcq"])]          # unit-wise order
    batches = []
    for k in range(0, len(slots), MCQ_BATCH):
        groups = []
        for n, i, t in slots[k:k + MCQ_BATCH]:
            if groups and groups[-1]["unit"] == n:
                groups[-1]["b"] = i + 1
            else:
                groups.append({"unit": n, "a": i, "b": i + 1, "t": t})
        batches.append(groups)
    plan = {"pid": secrets.token_hex(6), "scope": scope, "title": title, "units": units, "mcq_batches": batches,
            "short": short, "long": long_, "basis": basis, "note": note,
            "focus": (s.get("topic") or "") if scope == "topic" else ""}
    cache.set("qpp:" + plan["pid"], plan, PLAN_TTL)
    return plan


def sections(plan):
    pid = plan["pid"]
    return [
        {"id": f"mcq:{pid}", "n": len(plan["mcq_batches"]), "verb": "Writing",
         "title": "Section A: Multiple choice questions",
         "sub": f"{MCQ_TOTAL} questions, {MARKS['mcq']} mark each = {MCQ_TOTAL * MARKS['mcq']} marks. Fill the relevant bubble against each question."},
        {"id": f"short:{pid}", "n": 1, "verb": "Writing", "title": "Section B: Short questions",
         "sub": f"{SHORT_TOTAL} questions, {MARKS['short']} marks each = {SHORT_TOTAL * MARKS['short']} marks. Answer in 4 to 6 lines."},
        {"id": f"long:{pid}", "n": LONG_TOTAL, "verb": "Writing", "title": "Section C: Long questions",
         "sub": f"{LONG_TOTAL} questions, {MARKS['long']} marks each = {LONG_TOTAL * MARKS['long']} marks. Parts (a) and (b)."},
    ]


def start_info(s):
    """What the chooser page needs to know."""
    units = book_units(s)
    n = int(s["chapter"])
    topic = (s.get("topic") or "").strip()
    return {"has_book": bool(units), "unit_pages": len(units.get(n, {}).get("pages", [])), "n_units": len(units),
            "topic": "" if topic.lower() == "whole unit" else topic, "total": TOTAL_MARKS}


# ----------------------------------------------------------------------------- reading the pages (OCR when needed)
def ensure_text(pages, limit=6):
    """Pages whose stored text is empty (a scan the first OCR pass could not read) are OCR-ed now and the text is saved,
    so this cost is paid only once. At most `limit` pages per call."""
    done = 0
    for p in pages:
        if len((p.text or "").strip()) >= 40 or cache.get(f"qpocr:{p.pk}"):
            continue
        if done >= limit:
            break
        cache.set(f"qpocr:{p.pk}", 1, 24 * 3600)            # never retry the same page again and again
        done += 1
        try:
            import pypdfium2 as pdfium
            from .ocr import ocr_image, clean_text
            pdf = pdfium.PdfDocument(p.book.pdf.path)
            try:
                img = pdf[p.number - 1].render(scale=2.3).to_pil().convert("L")
            finally:
                pdf.close()
            txt = clean_text(ocr_image(img, is_urdu_subject(p.book.subject)))
            if len(txt.strip()) >= 20:
                Page.objects.filter(pk=p.pk).update(text=txt)
                p.text = txt
        except Exception:
            continue


def _load(ids):
    by = {p.pk: p for p in Page.objects.filter(pk__in=ids).select_related("book")}
    return [by[i] for i in ids if i in by]


def window(ids, a, b, t, min_pages=3):
    """The part of a unit's pages that questions a..b (of t) are written from."""
    n = len(ids)
    s, e = int(a / t * n), math.ceil(b / t * n)
    e = max(e, s + 1)
    need = min(n, min_pages)
    while e - s < need:
        if e < n:
            e += 1
        elif s > 0:
            s -= 1
        else:
            break
    return ids[s:e]


def fit(pages, budget, rng):
    """Pick pages spread over the window so their text fits the budget (a different pick for every new paper)."""
    good = [p for p in pages if len((p.text or "").strip()) >= 40] or list(pages)
    total = sum(len(p.text or "") for p in good)
    if total <= budget or len(good) <= 1:
        return good
    k = max(1, int(budget / (total / len(good))))
    step = len(good) / k
    off = rng.random() * step
    chosen = [good[min(len(good) - 1, int(off + i * step))] for i in range(k)]
    chosen = sorted(set(chosen), key=lambda p: (p.book_id, p.number))
    while len(chosen) > 1 and sum(len(p.text or "") for p in chosen) > budget:
        chosen.pop(rng.randrange(len(chosen)))
    return chosen


def excerpt(ids, budget, rng):
    pages = _load(ids)
    ensure_text(pages)
    pick = fit(pages, budget, rng)
    text = "\n\n".join(f"[Page {p.number}]\n{(p.text or '').strip()[:budget]}" for p in pick if (p.text or "").strip())
    return text, pick


def _budget():
    return max(6000, min(context_chars(), 16000) - 3000)


def _urdu_paper(s, sample=""):
    if is_urdu_subject(s["subject"]):
        return True
    letters = re.findall(r"[A-Za-z\u0600-\u06FF]", sample or "")
    return len(letters) > 80 and sum(1 for c in letters if c >= "\u0600") / len(letters) > 0.4


def _head(s, plan, sample):
    lang = ("LANGUAGE: this textbook is in URDU. Write the ENTIRE paper (questions, options, answers) in clear Urdu script. "
            "Keep Quranic verses, hadith text and names exactly as in the book. Only the JSON keys stay in English.\n\n"
            if _urdu_paper(s, sample) else "")
    focus = f"Focus: questions must be about this topic: {plan['focus']}.\n" if plan.get("focus") else ""
    return lang + (f"Class {s['class']}, subject {s['subject']}. Paper: {plan['title']}.\n" + focus)


def _call(s, prompt, pages, max_tokens):
    """Ask for JSON. Scans with no readable text (and maths, where OCR garbles formulas) also send page images."""
    thin = sum(len((p.text or "").strip()) for p in pages) < 300
    maths = "math" in s["subject"].lower()
    images = []
    if (thin or maths) and pages and has_gemini():
        try:
            from .study import page_jpeg
            images = [page_jpeg(p.book, p.number) for p in pages[:3]]
        except Exception:
            images = []
    if thin and not images:
        raise AIError("The text of these book pages could not be read (blank or unclear scan). Administrator: open the book in "
                      "/admin/ and run 'Re-read PDF again (OCR)', or add a Gemini key so the AI can read the page images.")
    if images:
        prompt += "\n\n(Page images of the scanned book are attached: use them where the text above is missing or garbled.)"
    try:
        return ask_json(SYS, prompt, max_tokens, 0.8, images or None)
    except AIError as e:
        if images and not re.search(r"busy|limit|rejected", str(e)):
            return ask_json(SYS, prompt, max_tokens, 0.8)             # images failed: use the text only
        raise


def _prior(pid):
    stems = cache.get("qps:" + pid) or []
    if not stems:
        return ""
    return ("\nALREADY IN THIS PAPER - do not repeat, rephrase or test the same fact as any of these:\n"
            + "\n".join("- " + x for x in stems[-70:]) + "\n")


def _remember(pid, items):
    stems = cache.get("qps:" + pid) or []
    stems += [re.sub(r"\s+", " ", x)[:90] for x in items]
    cache.set("qps:" + pid, stems[-200:], PLAN_TTL)


# ----------------------------------------------------------------------------- writing the parts
def _mcq_items(raw, groups):
    from .views import clean_mcqs
    items = raw.get("mcqs") or raw.get("questions") or [] if isinstance(raw, dict) else raw
    expect = [g["unit"] for g in groups for _ in range(g["b"] - g["a"])]
    valid = set(expect)
    out = []
    for idx, it in enumerate(items if isinstance(items, list) else []):
        good = clean_mcqs([it]) if isinstance(it, dict) else []
        if not good:
            continue
        q = good[0]
        try:
            u = int(it.get("unit"))
        except (TypeError, ValueError):
            u = None
        q["unit"] = u if u in valid else (expect[idx] if idx < len(expect) else None)
        out.append(q)
    return out


def part_mcq(s, plan, i, rng):
    groups = plan["mcq_batches"][i]
    n = sum(g["b"] - g["a"] for g in groups)
    units = {u["n"]: u for u in plan["units"]}
    per = _budget() // len(groups)
    blocks, used = [], []
    for g in groups:
        text, pick = excerpt(window(units[g["unit"]]["pages"], g["a"], g["b"], g["t"]), per, rng)
        used += pick
        blocks.append(f"=== UNIT {g['unit']}: {units[g['unit']]['title']} ({g['b'] - g['a']} questions from this unit) ===\n{text}")
    sample = "\n".join(blocks)
    plan_lines = "\n".join(f"- Unit {g['unit']}: {g['b'] - g['a']} questions" for g in groups)
    fmt = '{"mcqs": [ {"unit": <unit number>, "q": "...", "options": ["...","...","...","..."], "answer": 0, "explanation": "..."} ]}   (answer = index 0-3)'
    found = []
    for attempt in range(2):
        want = n - len(found)
        prompt = (_head(s, plan, sample) + f"Write exactly {want} multiple choice questions for Section A of the paper, "
                  f"written in this order:\n{plan_lines}\n\nBOOK EXCERPTS:\n{sample}\n\n{MCQ_RULES}\n"
                  + _prior(plan["pid"])
                  + ("\nALREADY WRITTEN FOR THIS PART - do not repeat:\n" + "\n".join("- " + q["q"][:90] for q in found) + "\n" if found else "")
                  + f"\nReturn JSON: {fmt}\n(Variation code {random.randint(1000, 9999)}.)")
        found += _mcq_items(_call(s, prompt, used, 7000), groups)[:want]
        if len(found) >= n:
            break
    if len(found) < max(5, n // 2):
        raise AIError("The AI could not write good questions for this part. Please press Try again.")
    found.sort(key=lambda q: (q["unit"] is None, q["unit"] or 0))
    _remember(plan["pid"], [q["q"] for q in found])
    return found


def part_short(s, plan, rng):
    units = {u["n"]: u for u in plan["units"]}
    chosen = plan["short"]
    per = _budget() // max(1, len(set(chosen)))
    blocks, used = [], []
    for n in sorted(set(chosen)):
        text, pick = excerpt(units[n]["pages"], per, rng)
        used += pick
        blocks.append(f"=== UNIT {n}: {units[n]['title']} ===\n{text}")
    sample = "\n".join(blocks)
    plan_lines = "\n".join(f"- Unit {n}: {chosen.count(n)} question(s)" for n in sorted(set(chosen)))
    prompt = (_head(s, plan, sample) + f"Write exactly {len(chosen)} SHORT-ANSWER questions for Section B ({MARKS['short']} marks each, "
              f"answered in 4 to 6 lines), written in this order:\n{plan_lines}\n\nBOOK EXCERPTS:\n{sample}\n\n"
              "FBISE style: mix 'Define / State', 'Differentiate between', 'Explain why / how', 'Give reasons', 'Write a short note on', "
              "'Describe with an example'. They must not look like MCQs and each must need a different idea. Where the subject has "
              "calculations or programs, at least one question may ask to solve or trace a small example (show the working in the answer). "
              "Give a model answer of 3 to 5 sentences or marking points that would earn full marks.\n" + _prior(plan["pid"]) +
              '\nReturn JSON: {"short": [ {"unit": <unit number>, "q": "...", "answer": "..."} ]}\n'
              f"(Variation code {random.randint(1000, 9999)}.)")
    raw = _call(s, prompt, used, 6000)
    items = [x for x in (raw.get("short") or raw.get("questions") or []) if isinstance(x, dict) and str(x.get("q", "")).strip()] \
        if isinstance(raw, dict) else []
    if len(items) < max(3, len(chosen) // 2):
        raise AIError("The AI could not write good short questions. Please press Try again.")
    for idx, x in enumerate(items[:len(chosen)]):
        try:
            x["unit"] = int(x.get("unit"))
        except (TypeError, ValueError):
            x["unit"] = chosen[idx] if idx < len(chosen) else None
    items = items[:len(chosen)]
    _remember(plan["pid"], [x["q"] for x in items])
    return items


def part_long(s, plan, i, rng):
    units = {u["n"]: u for u in plan["units"]}
    n = plan["long"][i]
    ids = units[n]["pages"]
    if plan["scope"] != "book":                       # 3 long questions of one unit: each from a different third of it
        ids = window(ids, i, i + 1, LONG_TOTAL, min_pages=4)
    text, pick = excerpt(ids, _budget(), rng)
    a, b = LONG_SPLIT
    prompt = (_head(s, plan, text) + f"Write ONE long question for Section C worth {MARKS['long']} marks from UNIT {n}: "
              f"{units[n]['title']}.\n\nBOOK EXCERPTS:\n{text}\n\n"
              f"FBISE style, with two parts: (a) [{a} marks] asks to explain / describe / discuss a concept in detail; "
              f"(b) [{b} marks] asks to apply, derive, solve, compare, evaluate or design. Where the subject has calculations, "
              "derivations, programs or diagrams, put them in the question and give a full worked model answer (steps, formulas, "
              "units; describe any diagram in words). The model answer must be complete enough to mark by.\n" + _prior(plan["pid"]) +
              '\nReturn JSON: {"unit": ' + str(n) + ', "parts": [ {"q": "...", "marks": ' + str(a) + ', "answer": "..."}, '
              '{"q": "...", "marks": ' + str(b) + ', "answer": "..."} ]}\n' + f"(Variation code {random.randint(1000, 9999)}.)")
    raw = _call(s, prompt, pick, 6000)
    parts = [x for x in (raw.get("parts") or []) if isinstance(x, dict) and str(x.get("q", "")).strip()] if isinstance(raw, dict) else []
    if not parts:
        raise AIError("The AI could not write a good long question. Please press Try again.")
    for k, x in enumerate(parts[:2]):
        x["marks"] = (a, b)[k]
    _remember(plan["pid"], [parts[0]["q"]])
    return {"unit": n, "parts": parts[:2]}


# ----------------------------------------------------------------------------- HTML of the parts (numbers come from CSS counters)
def _chip(unit, show):
    return f'<span class="qunit">Unit {unit}</span>' if show and unit else ""


def html_mcq(items, show_unit, first=True):
    """Bubble-sheet table: S.No | Question | A | B | C | D | four bubbles to fill. data-ok marks the right bubble (Show answers)."""
    cols = ('<colgroup><col style="width:52px"><col style="width:28%"><col style="width:12%"><col style="width:12%">'
            '<col style="width:12%"><col style="width:12%"><col style="width:150px"></colgroup>')
    head = ('<thead><tr><th>S.No</th><th>Question</th><th>A</th><th>B</th><th>C</th><th>D</th>'
            '<th><span class="bbs hd"><i>A</i><i>B</i><i>C</i><i>D</i></span></th></tr></thead>') if first else ""
    rows = []
    for q in items:
        cells = "".join(f'<td class="oc">{escape(o)}</td>' for o in q["options"])
        bubbles = ""
        for k in range(4):
            ok = ' data-ok="1"' if k == q["answer"] else ""
            bubbles += f'<span class="opt bub" role="radio" aria-checked="false" aria-label="{"ABCD"[k]}" tabindex="0" data-i="{k}"{ok}></span>'
        letter = "ABCD"[q["answer"]]
        rows.append(f'<tr class="mcq"><td class="qn"></td><td class="qtc">{_chip(q.get("unit"), show_unit)}<span class="qt">{escape(q["q"])}</span></td>'
                    f'{cells}<td><span class="bbs" role="radiogroup">{bubbles}</span></td></tr>'
                    f'<tr class="ansrow"><td colspan="7"><div class="ans"><b>Answer ({letter}).</b> {escape(q.get("explanation", ""))}</div></td></tr>'
                    f'<tr class="gap"><td colspan="7"></td></tr>')
    return f'<div class="mcqwrap"><table class="omr">{cols}{head}<tbody>{"".join(rows)}</tbody></table></div>'


def html_short(items, show_unit):
    out = []
    for q in items:
        out.append(f'<div class="wq qq"><span class="qn"></span><span class="qm">[{MARKS["short"]}]</span>{_chip(q.get("unit"), show_unit)}'
                   f'<span class="qt">{escape(str(q["q"]))}</span><div class="lines noans"></div><div class="lines noans"></div>'
                   f'<div class="ans"><b>Answer.</b> {_md(q.get("answer", ""))}</div></div>')
    return "".join(out)


def html_long(item, show_unit):
    parts = []
    for k, p in enumerate(item["parts"]):
        parts.append(f'<div class="qpart"><span class="qm">[{p["marks"]}]</span><b>({"ab"[k]})</b> <span class="qt">{escape(str(p["q"]))}</span>'
                     f'<div class="lines noans"></div><div class="lines noans"></div><div class="lines noans"></div>'
                     f'<div class="ans"><b>Answer.</b> {_md(p.get("answer", ""))}</div></div>')
    return (f'<div class="wq qq qlong"><span class="qn"></span><span class="qm">[{MARKS["long"]}]</span>{_chip(item.get("unit"), show_unit)}'
            + "".join(parts) + "</div>")


def run_part(s, pid, kind, i, fresh=False):
    """HTML of one part of the paper. Parts are cached, so opening the same paper again is instant."""
    plan = cache.get("qpp:" + pid)
    if not plan:
        raise AIError("This paper was kept only for a few hours and has expired. Press 'New paper' to make a fresh one.")
    limits = {"mcq": len(plan["mcq_batches"]), "short": 1, "long": LONG_TOTAL}
    if kind not in limits or not 0 <= i < limits[kind]:
        raise AIError("Unknown part of the paper.")
    key = f"qpc:{pid}:{kind}:{i}"
    if not fresh and cache.get(key):
        return cache.get(key)
    rng, show = random.Random(), plan["scope"] == "book"
    if kind == "mcq":
        html = html_mcq(part_mcq(s, plan, i, rng), show, first=(i == 0))
    elif kind == "short":
        html = html_short(part_short(s, plan, rng), show)
    else:
        html = html_long(part_long(s, plan, i, rng), show)
    cache.set(key, html, PLAN_TTL)
    return html
