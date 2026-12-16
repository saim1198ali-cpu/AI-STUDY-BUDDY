"""Subject-specific study guides and past-paper analysis.

Maths   -> key concepts + every exercise of the chapter, solved step by step from the PAGE IMAGES.
English -> the whole lesson translated into Urdu paragraph by paragraph + every exercise question answered.
Urdu    -> summary of the lesson; if it is a poem, a tashreeh of every verse.
Other subjects keep the old notes tool (views.notes).

Work is split into small "parts" (about two book pages each) that the browser loads one after another, so the
student sees results appear in real time and one slow AI call never freezes the page."""
import hashlib, io, json, re
import markdown
from django.core.cache import cache
from .ai import ask, ask_json, ask_web, has_gemini, AIError
from .chapters import EXER, exercise_label
from .models import Page, Exercise
from .utils import build_context, ready_books, ready_papers

PAGES_PER_PART = 2
MAX_PARTS = 16
VERSION = "v5"


def md(text):
    return markdown.markdown(text, extensions=["extra", "sane_lists", "fenced_code"])


def mode_of(subject):
    s = (subject or "").lower()
    if "math" in s:
        return "maths"
    if "english" in s:
        return "english"
    if "urdu" in s or "اردو" in (subject or ""):
        return "urdu"
    if "islam" in s or "اسلام" in (subject or "") or "deeniyat" in s or "دینیات" in (subject or ""):
        return "islamiat"
    return None


MODE_INFO = {
    "maths": ("Notes + solved exercises", "Key formulas, then every exercise of the unit solved step by step.", "about 30 s per exercise"),
    "english": ("Translation + Q&A", "The lesson translated into Urdu, then every exercise question answered.", "about 20 s per page"),
    "urdu": ("Summary / Tashreeh", "Lesson summary, and for a poem the tashreeh of every verse.", "about 20 s per page"),
    "islamiat": ("Urdu notes + Q&A", "Lesson notes in Urdu: translation and tashreeh of ayat and ahadith, key points, exercise answers.", "about 20 s per page"),
}

SYS = ("You are Study Buddy, an expert, careful teacher of Pakistani school textbooks (Federal Board / provincial boards). "
       "You are given scanned pages of the student's textbook. A grey diagonal website watermark (for example "
       "'studyplusplus.com') is printed over the pages: ignore it completely. Read the page carefully and base your "
       "work on what is really printed there. Never refuse, never say you cannot read it: do your best and, if a "
       "word is unclear, use the most sensible reading. Write clean Markdown.")


# ----------------------------------------------------------------------------- pages and images
def student_pages(s):
    """All Page rows of the student's chapter, in book order."""
    books = ready_books().filter(class_level__iexact=s["class"], subject__iexact=s["subject"])
    return list(Page.objects.filter(book__in=books, chapter=s["chapter"]).select_related("book").order_by("book_id", "number"))


def page_jpeg(book, number, scale=1.7, quality=74, max_side=1800):
    """JPEG bytes of one PDF page (rendered on demand; nothing is stored)."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(book.pdf.path)
    try:
        img = pdf[number - 1].render(scale=scale).to_pil().convert("L")
    finally:
        pdf.close()
    if max(img.size) > max_side:
        k = max_side / max(img.size)
        img = img.resize((int(img.width * k), int(img.height * k)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _chunks(items, n):
    return [items[i:i + n] for i in range(0, len(items), n)]


def _span(pages):
    a, b = pages[0].number, pages[-1].number
    return f"Page {a}" if a == b else f"Pages {a}–{b}"


# ----------------------------------------------------------------------------- maths: exercises
def exercises(pages, chapter):
    """[(label, first_page_number, last_page_number)] for the exercises found in the chapter's OCR text."""
    found = []
    for p in pages:
        for m in EXER.finditer(p.text or ""):
            lab = exercise_label(m, chapter)
            if not lab:
                continue
            if not lab.startswith("Review") and not lab.startswith(f"{chapter}."):
                continue                                          # "Exercise 7.1" printed inside chapter 3 = a reference
            if lab not in [f[0] for f in found]:
                found.append((lab, p.number))
    out = []
    last = pages[-1].number if pages else 0
    for k, (lab, start) in enumerate(found):
        nxt = found[k + 1][1] if k + 1 < len(found) else last + 1
        end = max(start, min(nxt - 1 if nxt > start else start, start + PAGES_PER_PART))      # an exercise rarely spans > 3 pages
        out.append((lab, start, end))
    return out


def exercise_list(s, pages):
    """Exercises of the student's unit: the ones the AI found (saved) or, failing that, what OCR could read."""
    rows = list(Exercise.objects.filter(book__in={p.book_id for p in pages}, chapter=s["chapter"]).order_by("first_page"))
    if rows:
        return [(r.label, r.first_page, r.last_page) for r in rows], True
    return exercises(pages, s["chapter"]), False


SCAN_TASK = (
    "You see {k} consecutive pages of a Class {cls} Mathematics textbook (Unit {ch}), as small images. The images are, in order, "
    "PDF pages {nums}. For EACH page decide whether it holds questions of a numbered exercise: a boxed section with a banner "
    "such as 'EXERCISE 1.1' or 'Review Exercise 1' followed by numbered questions (1., 2., 3. ... with parts (i), (ii)...). "
    "The questions may start on that page or continue from the page before (numbered questions with no banner, directly after an "
    "exercise page, belong to the same exercise). Pages with only theory, definitions or worked examples are not exercise pages.\n"
    "The last page of the previous group belonged to: {prev}.\n"
    'Return JSON: {"pages": [{"page": <pdf page number>, "exercise": "1.1" or "Review 1" or null}]} with one entry per page. '
    "The label is the exercise number printed in its banner.")


def _save_exercises(s, pages, found, err):
    if not found:
        raise AIError(str(err) + " Meanwhile you can still use the page-number box at the bottom of the page.")
    Exercise.objects.filter(book=pages[0].book, chapter=s["chapter"]).delete()
    for lab, a, b in found:
        Exercise.objects.create(book=pages[0].book, chapter=s["chapter"], label=lab, first_page=a, last_page=b)
    return found


def scan_exercises(s):
    """AI pass over the unit's pages (small images, 10 per call). Saves and returns [(label, first, last)]."""
    pages = student_pages(s)
    if not pages:
        raise AIError("No pages found for this unit.")
    per_page, prev = {}, "no exercise"
    for chunk in _chunks(pages, 10):
        try:
            imgs = [page_jpeg(p.book, p.number, scale=0.95, quality=62, max_side=1000) for p in chunk]
        except Exception as e:
            raise AIError(f"Could not open the book PDF ({e}).")
        task = SCAN_TASK
        for k, v in {"k": len(chunk), "cls": s["class"], "ch": s["chapter"], "nums": [p.number for p in chunk], "prev": prev}.items():
            task = task.replace("{" + k + "}", str(v))
        try:
            raw = ask_json(SYS, task, 2500, temp=0.0, images=imgs)
        except AIError as err:
            if re.search(r"busy|limit|rejected", str(err)):
                raise
            return _save_exercises(s, pages, exercises(pages, s["chapter"]), err)     # no AI can see images: use the OCR text
        for e in raw.get("pages", []) if isinstance(raw, dict) else []:
            try:
                n, lab = int(e["page"]), e.get("exercise")
            except (KeyError, TypeError, ValueError):
                continue
            if lab and str(lab).strip().lower() not in ("null", "none", ""):
                lab = re.sub(r"(?i)^(review\s*)?exercise\s*", lambda m: "Review " if m.group(1) else "", str(lab).strip()).strip()
                if lab:
                    per_page[n] = lab
        prev = per_page.get(chunk[-1].number, "no exercise")
    by_label = {}
    for n, lab in per_page.items():
        by_label.setdefault(lab, []).append(n)
    book = pages[0].book
    Exercise.objects.filter(book=book, chapter=s["chapter"]).delete()
    out = []
    for lab, ns in sorted(by_label.items(), key=lambda kv: min(kv[1])):
        out.append((lab, min(ns), max(ns)))
        Exercise.objects.create(book=book, chapter=s["chapter"], label=lab, first_page=min(ns), last_page=max(ns))
    return out


# ----------------------------------------------------------------------------- sections and parts
def get_section(s, mode, sec):
    """-> {"title", "parts": [{"kind", "pages": [Page]}]} for a section id such as 'concepts', 'ex:1.1', 'pg:12-15', 'main'."""
    pages = student_pages(s)
    if sec == "concepts":
        return {"title": "Key concepts and formulas", "parts": [{"kind": "concepts", "pages": []}]}
    if sec == "find":
        return {"title": "Finding the exercises", "parts": [{"kind": "find", "pages": []}]}
    if sec.startswith("ex:"):
        lab = sec[3:]
        ex = next((e for e in exercise_list(s, pages)[0] if e[0] == lab), None)
        if not ex:
            raise AIError("That exercise was not found in this unit.")
        sel = [p for p in pages if ex[1] <= p.number <= ex[2]]
        return {"title": ("Exercise " + lab) if not lab.startswith("Review") else lab + " exercise",
                "parts": [{"kind": "solve", "pages": c, "label": lab} for c in _chunks(sel, PAGES_PER_PART)]}
    m = re.fullmatch(r"pg:(\d+)-(\d+)", sec)
    if m:
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        first = pages[0].book if pages else next(iter(ready_books().filter(class_level__iexact=s["class"],
                                                                         subject__iexact=s["subject"])), None)
        sel = list(Page.objects.filter(book=first, number__gte=a, number__lte=min(b, a + 7)).select_related("book").order_by("number")) if first else []
        if not sel:
            raise AIError("Those page numbers are not in the book.")
        return {"title": f"Pages {a}–{b}", "parts": [{"kind": "solve", "pages": c, "label": None} for c in _chunks(sel, PAGES_PER_PART)]}
    if sec == "main":
        sel = pages[:MAX_PARTS * PAGES_PER_PART]
        kind = {"english": "english", "urdu": "urdu", "islamiat": "islamiat"}[mode]
        parts = [{"kind": kind, "pages": c} for c in _chunks(sel, PAGES_PER_PART)]
        if mode in ("urdu", "islamiat") and len(parts) > 1:
            parts.append({"kind": "urdu_final", "pages": sel})
        return {"title": MAIN_TITLE[mode], "parts": parts}
    raise AIError("Unknown section.")


MAIN_TITLE = {"english": "Translation and exercise answers", "urdu": "Summary and tashreeh", "islamiat": "Urdu notes and exercise answers"}


def plan(s, mode):
    """Sections shown on the study page. Each: id, title, n (parts), auto (start loading by itself), pages label."""
    pages = student_pages(s)
    out = []
    if mode == "maths":
        out.append({"id": "concepts", "title": "Key concepts and formulas", "n": 1, "auto": True, "sub": "from your unit"})
        exs, saved = exercise_list(s, pages)
        if not saved and pages:                       # first visit to this unit: let the AI look at the pages once
            out.append({"id": "find", "title": "Finding the exercises of this unit", "n": 1, "auto": True,
                        "sub": "one-time, about 1 minute", "reload": True})
        for lab, a, b in exs:
            n = len(_chunks([p for p in pages if a <= p.number <= b], PAGES_PER_PART))
            out.append({"id": "ex:" + lab, "title": ("Exercise " + lab) if not lab.startswith("Review") else lab + " exercise",
                        "n": max(n, 1), "auto": False, "sub": f"page {a}" if a == b else f"pages {a}–{b}",
                        "open": bool(re.search(r"(?<![\d.])" + re.escape(lab) + r"(?![\d])", s.get("topic", "")))})
    else:
        n = len(_chunks(pages[:MAX_PARTS * PAGES_PER_PART], PAGES_PER_PART))
        out.append({"id": "main", "title": MAIN_TITLE[mode],
                    "n": n + (1 if mode in ("urdu", "islamiat") and n > 1 else 0), "auto": True,
                    "sub": f"{len(pages)} page(s) of this unit" if pages else ""})
    return out


# ----------------------------------------------------------------------------- prompts
MATHS_FMT = (
    "Write like a model board-exam answer. For every numbered question: a heading '### Q<number>', then each part "
    "(i), (ii) ... on its own line with the full working step by step (one step per line) and the final answer in bold "
    "as '**Ans:** ...'. Write maths in plain Unicode text, never LaTeX or $ signs: √8, x², a/b, ≤, ≥, ≠, π, ∈, ½. "
    "Number-line questions: say exactly where each point goes (give decimal estimates such as √8 ≈ 2.83) and draw a "
    "small text number line inside a ``` code block. 'Identify the property' questions: name the property exactly as the "
    "textbook does (e.g. Multiplicative identity, Commutative property of addition, Transitive property). Check your "
    "arithmetic twice before writing the answer.")


def _solve_prompt(part, prev_tail):
    lab = part.get("label")
    where = (f"the questions of **EXERCISE {lab}**" if lab and not lab.startswith("Review") else
             f"the questions of the **{lab} exercise**" if lab else "every numbered question of every exercise")
    cont = (f"\nThe previous part of this exercise ended with:\n\"\"\"{prev_tail}\"\"\"\nContinue after it; do not repeat questions already solved.\n"
            if prev_tail else "")
    return (f"These pages come from the Class {{cls}} Mathematics textbook, Unit {{ch}} ({{title}}). Find {where} on these "
            "pages (the numbered questions inside the exercise box, not the worked examples or theory) and SOLVE EVERY "
            "question and every sub-part, in order. If the exercise started on an earlier page, keep the printed question numbers."
            + cont + "\n" + MATHS_FMT +
            "\nIf these pages contain no question of the exercise at all, reply with exactly: NONE")


ENGLISH_TASK = (
    "These are consecutive scanned pages of a lesson from the Class {cls} English textbook (Unit {ch}: {title}). Do the following, "
    "only for what is really on these pages, in page order:\n"
    "1. READING TEXT (story, essay, letter...): go paragraph by paragraph. Write the English paragraph first, then directly under "
    "it its translation into simple, natural Urdu, introduced by '**اردو ترجمہ:**'. Translate EVERYTHING, do not skip or shorten. "
    "Keep the lesson heading and the writer's name too.\n"
    "1b. If the lesson is a POEM: first give 'Poet:' and 'Theme:' in one line each. Then go STANZA by STANZA: the stanza exactly as printed, "
    "then '**اردو ترجمہ:**' (a faithful Urdu translation), then '**Paraphrase:**' (the same stanza in simple prose English, 2-4 lines), "
    "and '**تشریح:**' only where the meaning needs explaining. After the last stanza add '## Central idea' (3-4 lines in English and "
    "a short Urdu version), '## Poetic devices' (simile, metaphor, personification, alliteration, imagery, repetition... each with the "
    "example line from the poem) and '## Rhyme scheme' (for example ABAB, with the rhyming words).\n"
    "2. DIFFICULT WORDS: a small table 'Word | Urdu meaning' for the 6-10 hardest words of these pages.\n"
    "3. EXERCISES (comprehension questions, MCQs, true/false, fill in the blanks, vocabulary, grammar, writing tasks, "
    "summary, paragraph or letter writing): copy each question and give its complete, correct solution under it as "
    "'**Answer:**'. Answers to comprehension questions must be full sentences based on the lesson. For writing tasks "
    "write a model answer. Add the Urdu meaning of the answer only for the long questions.\n"
    "If a part is not on these pages, skip it silently. Use headings '## Translation' (for a poem '## Poem: translation and paraphrase'), '## Difficult words', '## Exercise' as needed.")

URDU_TASK = (
    "یہ جماعت {cls} کی اردو کتاب کے سبق (یونٹ {ch}: {title}) کے مسلسل اسکین صفحات ہیں۔ صرف انہی صفحات کی بنیاد پر، "
    "صاف اور آسان اردو میں لکھیں:\n"
    "۱۔ پہلے بتائیں کہ یہ نثر ہے یا نظم/غزل/حمد/نعت، اور عنوان اور مصنف/شاعر کا نام (اگر لکھا ہو)۔\n"
    "۲۔ اگر **نثر** ہے: '## خلاصہ' کے تحت سبق کا مکمل خلاصہ (واضح نکات میں)، '## مشکل الفاظ کے معنی' (جدول: لفظ | معنی)، "
    "اور '## سبق کا پیغام'۔\n"
    "۳۔ اگر **نظم یا غزل** ہے: '## تشریح' کے تحت ہر شعر/بند کو الگ الگ لکھیں (اصل شعر پہلے، پھر اس کی سادہ تشریح، یعنی مفہوم اور "
    "مطلب)، پھر '## مشکل الفاظ کے معنی' اور '## مرکزی خیال'۔\n"
    "۴۔ اگر صفحات پر **مشقی سوالات** ہوں (مختصر سوالات، خالی جگہ، درست/غلط، کثیر انتخابی، جملے بنانا، "
    "الفاظ کے معنی) تو '## مشق کے جوابات' کے تحت ہر سوال لکھ کر مکمل جواب دیں۔\n"
    "جو حصہ ان صفحات پر نہیں ہے اسے چھوڑ دیں۔ جواب مکمل اردو میں ہو۔")

ISLAMIAT_TASK = (
    "یہ جماعت {cls} کی اسلامیات کی کتاب کے سبق (یونٹ {ch}: {title}) کے مسلسل اسکین صفحات ہیں۔ صرف انہی صفحات کی بنیاد پر، "
    "صاف اور آسان اردو میں امتحان کے لیے نوٹس لکھیں:\n"
    "۱۔ '## عنوان اور مرکزی موضوع': سبق کا عنوان اور ایک دو جملوں میں موضوع۔\n"
    "۲۔ اگر صفحات پر **قرآنی آیات** ہوں: '## آیات کا ترجمہ و تشریح' کے تحت ہر آیت (اصل متن جیسا چھپا ہے)، پھر 'ترجمہ:'، پھر 'تشریح:' "
    "(مفہوم اور سبق آموز نکات)، اور اگر کتاب میں شانِ نزول یا حوالہ دیا ہو تو وہ بھی۔\n"
    "۳۔ اگر **احادیث** ہوں: ہر حدیث (متن جیسا چھپا ہے)، ترجمہ، تشریح، اور راوی کا نام اگر لکھا ہو۔\n"
    "۴۔ '## اہم نکات': باقی مضمون کا نکتہ وار، مکمل اور ترتیب وار خلاصہ (تعریفات، دلائل، تاریخ، نام، تعداد جیسے کتاب میں ہیں)۔\n"
    "۵۔ '## مشکل الفاظ کے معنی' (جدول: لفظ | معنی) صرف اگر صفحات پر ایسے الفاظ ہوں۔\n"
    "۶۔ اگر صفحات پر **مشق/سوالات** ہوں (کثیر انتخابی، خالی جگہیں، درست/غلط، مختصر سوالات، تفصیلی سوالات) تو '## مشق کے جوابات' کے تحت ہر "
    "سوال لکھ کر اس کا مکمل جواب دیں۔ تفصیلی سوالات کے جواب نکات کے ساتھ ۸ سے ۱۰ سطروں میں۔\n"
    "اہم: آیت یا حدیث وہی لکھیں جو صفحات پر چھپی ہے، اپنی طرف سے کوئی آیت، حدیث یا حوالہ نہ بنائیں۔ اگر کوئی لفظ واضح نہ ہو تو "
    "سب سے مناسب پڑھت اختیار کریں۔ جو حصہ ان صفحات پر نہیں ہے اسے چھوڑ دیں۔ پورا جواب اردو میں ہو۔")

URDU_FINAL = (
    "نیچے ایک سبق کے حصہ وار نوٹس ہیں۔ ان کی بنیاد پر آخر میں لکھیں: '## پورے سبق کا مکمل خلاصہ' (۸ سے ۱۰ جملے)، "
    "'## مرکزی خیال'، اور اگر یہ نظم/غزل ہے تو '## مجموعی تشریح' (۴ سے ۶ جملے)۔ کوئی نئی بات اپنی طرف سے نہ بنائیں۔\n\n{notes}")


def _fmt(txt, s):
    return txt.replace("{cls}", str(s["class"])).replace("{ch}", str(s["chapter"])).replace("{title}", s.get("chapter_title") or "")


def _vision_or_text(system, user, pages, s, max_tokens, temp):
    """Ask the AI with the page IMAGES (best for scans, maths and Urdu). If no AI can see images, use the OCR text."""
    err = None
    imgs = []
    try:
        imgs = [page_jpeg(p.book, p.number) for p in pages]
    except Exception as e:                           # missing PDF file etc.
        err = AIError(f"Could not open the book PDF to read the page ({e}).")
    if imgs:
        try:
            return ask(system, [{"role": "user", "content": user, "images": imgs}], max_tokens, temp=temp)
        except AIError as e:
            err = e
            if re.search(r"busy|limit|rejected", str(e)):
                raise                                 # nothing wrong with the images: a text retry would fail the same way
    text = "\n\n".join(f"[Page {p.number}]\n{p.text}" for p in pages if (p.text or "").strip())
    if len(text) >= 80:
        return ask(system, [{"role": "user", "content": user + "\n\nOCR TEXT of the pages (may contain mistakes, "
                                                                "formulas may be garbled; fix them using your own knowledge):\n" + text}],
                   max_tokens, temp=temp)
    raise err or AIError("These pages could not be read.")


def _pkey(s, mode, sec, i, part):
    nums = ",".join(f"{p.book_id}.{p.number}" for p in part["pages"])
    return "sp:" + hashlib.md5(f"{VERSION}|{mode}|{sec}|{i}|{nums}|{s['class']}|{s['subject']}|{s['chapter']}|"
                               f"{s['topic'] if part['kind'] == 'concepts' else ''}".encode()).hexdigest()


def run_part(s, mode, sec, i, fresh=False):
    """Generate (or fetch from cache) part i of a section. Returns HTML."""
    secd = get_section(s, mode, sec)
    parts = secd["parts"]
    if not 0 <= i < len(parts):
        raise AIError("No such part.")
    part = parts[i]
    key = _pkey(s, mode, sec, i, part)
    hit = None if fresh else cache.get(key)
    if hit:
        return hit["html"]
    kind = part["kind"]
    if kind == "find":
        found = scan_exercises(s)
        if not found:
            body = ('<p>The AI could not see any exercise in this unit. Use the <b>page numbers box</b> at the bottom of the page '
                    'to solve the pages you choose.</p>')
        else:
            items = "".join(f"<li><b>Exercise {l}</b>: page {a}" + (f"–{b}" if b != a else "") + "</li>" if not l.startswith("Review")
                            else f"<li><b>{l} exercise</b>: page {a}" + (f"–{b}" if b != a else "") + "</li>" for l, a, b in found)
            body = f"<p>Found {len(found)} exercise(s). Opening them now…</p><ul>{items}</ul><!--reload-->"
        out = ""
        cache.set(key, {"html": body, "md": ""}, 60)
        return body
    if kind == "concepts":
        if s["topic"].lower() in ("whole unit", ""):
            ctx = "\n\n".join(f"[Page {p.number}]\n{p.text}" for p in student_pages(s) if (p.text or "").strip())[:12000]
        else:
            ctx, _ = build_context(s, s["topic"] + " " + (s.get("chapter_title") or ""), limit=12000)
        out = ask(SYS, [{"role": "user", "content":
                  f"Class {s['class']} Mathematics, Unit {s['chapter']} {s.get('chapter_title', '')}. Focus: {s['topic']}.\n"
                  f"BOOK TEXT (OCR, may be messy):\n{ctx or '(none)'}\n\n"
                  "Write compact revision notes for this unit: definitions, rules and properties, every important formula "
                  "(plain Unicode text, no LaTeX), 2-3 short worked examples, and a 'Common mistakes' list. "
                  "Use headings and bullet points."}], 3500, temp=0.3)
        body = md(out)
    elif kind == "urdu_final":      # also used by islamiat
        notes = []
        for j in range(len(parts) - 1):
            h = cache.get(_pkey(s, mode, sec, j, parts[j]))
            if h:
                notes.append(h["md"])
        if not notes:
            raise AIError("Load the earlier parts first.")
        out = ask(SYS, [{"role": "user", "content": _fmt(URDU_FINAL, s).replace("{notes}", "\n\n".join(notes)[:14000])}], 2000, temp=0.3)
        body = md(out)
    else:
        prev_tail = ""
        if kind == "solve" and i > 0:
            prev = cache.get(_pkey(s, mode, sec, i - 1, parts[i - 1]))
            prev_tail = (prev or {}).get("md", "")[-400:]
        if kind == "solve":
            user = _fmt(_solve_prompt(part, prev_tail), s)
        elif kind == "english":
            user = _fmt(ENGLISH_TASK, s)
        elif kind == "islamiat":
            user = _fmt(ISLAMIAT_TASK, s)
        else:
            user = _fmt(URDU_TASK, s)
        out = _vision_or_text(SYS, user, part["pages"], s, 12000 if kind == "solve" else 9000, 0.2 if kind == "solve" else 0.3)
        if kind == "solve" and out.strip().upper().startswith("NONE"):
            out = ""
            body = f'<p class="muted">No exercise questions on {_span(part["pages"]).lower()}.</p>'
        else:
            body = md(out)
        if out:
            body = f'<div class="partpg">{_span(part["pages"])}</div>' + body
    cache.set(key, {"html": body, "md": locals().get("out", "")}, 24 * 3600)
    return body


# ----------------------------------------------------------------------------- past papers
def paper_list(s):
    """Past papers of the student's class: those of the subject itself and not-yet-split PDFs that join all subjects."""
    from .paperimport import is_combined, subject_matches
    ps = ready_papers().filter(class_level__iexact=s["class"]).order_by("-year", "title")
    return [p for p in ps if subject_matches(p.subject, s["subject"]) or (is_combined(p) and p.subject.strip().lower() != "archive (split)")]


LABEL_TASK = (
    "You see {k} consecutive pages (PDF pages {nums}, in this order) of a PDF that joins the examination papers of many "
    "subjects. For EACH page say which subject's paper it belongs to (Physics, Chemistry, Biology, Mathematics, Computer Science, "
    "English, Urdu, Islamiat, Pakistan Studies ...). A paper starts on a page with a header (subject, time allowed, marks) and "
    "continues on the next pages until the next header. The previous page belonged to: {prev}.\n"
    'Return JSON: {"pages": [{"page": <pdf page number>, "subject": "Physics"}]} with one entry per page.')


def ai_label(paper, pages):
    """Subject of every page, read from the page images (used when the text header could not be understood)."""
    prev, labels = "unknown", {}
    for chunk in _chunks(pages, 8):
        imgs = [page_jpeg(p.book, p.number, scale=0.9, quality=60, max_side=1000) for p in chunk]
        task = LABEL_TASK
        for k, v in {"k": len(chunk), "nums": [p.number for p in chunk], "prev": prev}.items():
            task = task.replace("{" + k + "}", str(v))
        raw = ask_json(SYS, task, 2000, temp=0.0, images=imgs)
        for e in raw.get("pages", []) if isinstance(raw, dict) else []:
            try:
                labels[int(e["page"])] = str(e.get("subject") or "").strip()
            except (KeyError, TypeError, ValueError):
                pass
        prev = labels.get(chunk[-1].number) or prev
    for p in pages:
        p.chapter_title = labels.get(p.number, "")[:120]
    Page.objects.bulk_update(pages, ["chapter_title"])


def paper_pages(paper, s):
    """Pages of a paper that belong to the student's subject (a combined PDF holds all subjects)."""
    from .paperimport import is_combined, subject_matches
    pages = list(paper.pages.order_by("number"))
    if not is_combined(paper):
        return pages[:12]
    if len({p.chapter_title for p in pages if p.chapter_title}) < 3:     # too few headers were read from the text
        ai_label(paper, pages)
    sel = [p for p in pages if subject_matches(p.chapter_title, s["subject"])]
    if not sel:
        raise AIError(f"The {paper.year or paper.title} paper has no pages labelled {s['subject']}. Administrator: open /admin/ -> "
                      "Pages and check the 'Chapter title' column (the subject of each page), or run the action 'Label the subject of every page with AI'.")
    return sel[:14]


def paper_plan(s):
    ps = paper_list(s)
    if not ps:
        if has_gemini():
            return [{"id": "web", "title": "Federal Board (FBISE) past papers found on the internet", "n": 2}]
        return [{"id": "memory", "title": "Typical board-exam questions on this topic", "n": 1}]
    return [{"id": f"p{p.pk}", "title": p.year or p.title, "n": 1} for p in ps] + [{"id": "sum", "title": "Repeat analysis", "n": 1}]


PAPER_TASK = (
    "These are pages of a past examination paper ({year}) for Class {cls} {subject}. The student is studying Unit {ch} "
    "'{title}', topic: '{topic}'.\n"
    "List EVERY question in the paper (MCQs, short and long questions, all parts) that tests this unit/topic or "
    "its sub-topics. Do not invent questions; copy what is printed. Return JSON only:\n"
    '{"questions": [{"no": "Q.2(iv)", "type": "MCQ|Short|Long", "marks": 1, "text": "the question in one line (plain text)", '
    '"concept": "2-6 word name of the exact skill/concept tested, written the same way every time"}]}\n'
    'If nothing in these pages is related, return {"questions": []}.')


def paper_questions(s, paper, fresh=False):
    """Questions of one past paper related to the student's unit/topic (cached)."""
    key = "pq:" + hashlib.md5(f"{VERSION}|{paper.pk}|{s['subject'].lower()}|{s['chapter']}|{s['topic'].lower()}".encode()).hexdigest()
    if not fresh and cache.get(key) is not None:
        return cache.get(key)
    pages = paper_pages(paper, s)
    sub = {"year": paper.year or paper.title, "cls": s["class"], "subject": s["subject"], "ch": s["chapter"],
           "title": s.get("chapter_title") or "", "topic": s["topic"]}
    task = PAPER_TASK
    for k, v in sub.items():
        task = task.replace("{" + k + "}", str(v))
    qs = []
    for chunk in _chunks(pages, 4):
        imgs = []
        try:
            imgs = [page_jpeg(p.book, p.number, scale=1.9) for p in chunk]
        except Exception:
            pass
        text = "\n\n".join(f"[Page {p.number}]\n{p.text}" for p in chunk if (p.text or "").strip())
        if imgs:
            try:
                raw = ask_json(SYS, task, 4000, temp=0.1, images=imgs)
            except AIError as e:
                if re.search(r"busy|limit|rejected", str(e)) or len(text) < 80:
                    raise
                raw = ask_json(SYS, task + "\n\nOCR TEXT:\n" + text, 4000, temp=0.1)
        elif len(text) >= 80:
            raw = ask_json(SYS, task + "\n\nOCR TEXT:\n" + text, 4000, temp=0.1)
        else:
            raise AIError("This paper has no readable pages.")
        qs += [q for q in (raw.get("questions") or []) if isinstance(q, dict) and q.get("text")]
    cache.set(key, qs, 24 * 3600)
    return qs


FBISE_EXAM = {"9": "SSC Part-I (Class 9)", "10": "SSC Part-II (Class 10)", "11": "HSSC Part-I (Class 11 / 1st year)",
              "12": "HSSC Part-II (Class 12 / 2nd year)"}


def web_papers(s, topic_line, fresh=False):
    """Step 1: Gemini searches the internet for FBISE papers of this class/subject and lists the questions on the topic."""
    key = "wp:" + hashlib.md5(f"{VERSION}|{s['class']}|{s['subject'].lower()}|{topic_line.lower()}".encode()).hexdigest()
    hit = None if fresh else cache.get(key)
    if hit:
        return hit
    exam = FBISE_EXAM.get(str(s["class"]).strip(), f"Class {s['class']}")
    text, src = ask_web(
        "You are a careful researcher of Pakistani board examination papers. You only report what you actually find in web pages.",
        f"Use Google Search to find past examination papers of the Federal Board of Intermediate and Secondary Education (FBISE, "
        f"Islamabad) for {exam}, subject {s['subject']}, from the most recent years you can find (aim for 2025 back to 2019; "
        f"annual and supplementary papers; sites such as fbise.edu.pk, eduvision.edu.pk, ilmkidunya.com, mathcity.org, "
        f"pakstudy or similar paper archives). Only FBISE papers: ignore Punjab, Sindh, KPK and other boards.\n"
        f"The student is studying: {topic_line}.\n"
        "For EVERY year you could read, list the questions of that paper that test this unit/topic: question number, type "
        "(MCQ / short / long), marks if shown, and the question text copied as exactly as you can. Group by year, newest first: "
        "'### 2024 (Annual)'. If you find a year's paper but it has no question on this topic, say so. If you cannot open a "
        "year's paper, list it under '### Not found' - NEVER guess or invent a question, a year or a number. At the end, name "
        "the websites you used.", 7000)
    out = {"text": text, "src": src}
    cache.set(key, out, 7 * 24 * 3600)
    return out


def run_paper_part(s, sec, fresh=False, i=0):
    topic_line = f"{s.get('chapter_title') or 'Unit ' + str(s['chapter'])} – {s['topic']}"
    if sec == "memory":
        out = ask(SYS, [{"role": "user", "content":
                  f"No past papers have been uploaded for Class {s['class']} {s['subject']}. For the unit/topic '{topic_line}', list from your "
                  "general knowledge the kinds of questions that are asked again and again in Pakistani board papers (Federal/Punjab boards), "
                  "with a rough frequency word (very often / often / sometimes) and typical marks. START with this exact warning in bold: "
                  "'**These are AI estimates, not read from real past papers. Upload the papers in Admin to get exact counts.**' "
                  "Do not invent specific years or paper numbers."}], 2500, temp=0.3)
        return md(out)
    if sec == "web":
        found = web_papers(s, topic_line, fresh)                       # step 1 (cached a week)
        if i == 0:
            links = "".join(f'<li><a href="{_e(u)}" target="_blank" rel="noopener">{_e(tt)}</a></li>' for tt, u in found["src"][:12])
            return (md(found["text"]) + ('<p class="muted">Pages the AI used (open them to check):</p><ul>' + links + "</ul>" if links else "")
                    + '<p class="muted">Found by an internet search, not by a person: check the links before you rely on a number.</p>')
        out = ask(SYS, [{"role": "user", "content":
                  f"Unit/topic: {topic_line}. Below are notes on the FBISE past papers found on the internet (questions of this topic, grouped by year).\n"
                  f"{found['text'][:14000]}\n\n"
                  "Write a REPEAT ANALYSIS using ONLY these notes:\n"
                  "## Summary: how many different years were found, in how many of them this topic had questions, total questions.\n"
                  "## Repeated questions table: columns Question / concept | Years it appeared | Times | Type and marks. Group questions that ask the "
                  "same thing (even if worded differently), sort by Times, highest first. 'Times' = number of different years; the Years column lists exactly those years.\n"
                  "## Pattern: usual number of MCQs / short / long questions and marks for this topic.\n"
                  "## What to prepare first: 3-5 bullet points ranked by how often they repeated.\n"
                  "Never add a year or a question that is not in the notes. Years listed as 'Not found' are NOT evidence of absence: say so. "
                  "If few years were found, say the evidence is limited."}], 3000, temp=0.2)
        return md(out)
    papers = {f"p{p.pk}": p for p in paper_list(s)}
    if sec in papers:
        p = papers[sec]
        qs = paper_questions(s, p, fresh)
        if not qs:
            return f'<p class="muted">No question on this topic found in the {p.year or p.title} paper.</p>'
        rows = "".join(f"<tr><td>{_e(q.get('no',''))}</td><td>{_e(q.get('type',''))}</td><td>{_e(q.get('marks',''))}</td>"
                       f"<td>{_e(q['text'])}</td></tr>" for q in qs)
        return (f'<p><b>{len(qs)}</b> related question(s) found.</p><table><thead><tr><th>No.</th><th>Type</th><th>Marks</th>'
                f"<th>Question</th></tr></thead><tbody>{rows}</tbody></table>")
    if sec == "sum":
        data, failed = {}, []
        for k, p in papers.items():
            try:
                data[p.year or p.title] = [{"no": q.get("no"), "type": q.get("type"), "marks": q.get("marks"),
                                            "text": q.get("text"), "concept": q.get("concept")} for q in paper_questions(s, p, False)]
            except AIError:
                failed.append(p.year or p.title)
        if not data:
            raise AIError("None of the papers could be read yet. Wait for the papers above to finish, then try again.")
        n_with = sum(1 for v in data.values() if v)
        out = ask(SYS, [{"role": "user", "content":
                  f"Unit/topic: {topic_line}. Below are the questions on this topic found in {len(data)} past papers (JSON, key = year).\n"
                  f"{json.dumps(data, ensure_ascii=False)[:14000]}\n\n"
                  "Write a REPEAT ANALYSIS using ONLY this data:\n"
                  "## Summary: in how many of the papers the topic appeared, and how many questions in total.\n"
                  "## Repeated questions table: columns Question / concept | Years it appeared | Times | Type and marks. Group questions that ask the "
                  "same thing (even if worded differently) and sort by Times, highest first. 'Times' = number of different papers; the Years "
                  "column must list exactly those years.\n"
                  "## Pattern: how many MCQs / short / long questions this topic usually gets and the usual marks.\n"
                  "## What to prepare first: 3-5 bullet points ranked by how often they repeated, with the reason.\n"
                  "Never invent a year or a question that is not in the data. If only a few papers exist say the evidence is limited."}],
                  3000, temp=0.2)
        note = (f'<p class="muted">Papers that could not be read: {", ".join(map(_e, failed))}.</p>' if failed else "")
        return md(out) + note
    raise AIError("Unknown section.")


def _e(x):
    return (str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
