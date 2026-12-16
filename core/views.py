import hashlib, json, random, re
import markdown
from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from .models import Book
from .ai import ask, ask_json, AIError
from .utils import build_context, catalog, ready_books
from . import study as st

BASE_SYS = ("You are Study Buddy, a patient, expert teacher. Base your answer on the supplied book excerpts and follow "
            "the book's terminology. The excerpts are OCR text of a scanned book and may be incomplete or messy: if they "
            "do not cover the topic well (or are empty), complete the answer with accurate, standard knowledge of the "
            "topic at the student's class level. Never refuse and never say the book lacks it. "
            "Write in simple language suitable for the student's class level.")


def md(text):
    return markdown.markdown(text, extensions=["extra", "sane_lists"])


def _student(request):
    return request.session.get("student")


def home(request):
    error, cat = "", catalog()
    if request.method == "POST":
        d = {k: request.POST.get(k, "").strip() for k in ("name", "class", "subject", "chapter", "topic")}
        chs = {str(n): t for n, t in cat.get(d["class"], {}).get(d["subject"], [])}
        if st.mode_of(d["subject"]) and not d["topic"]:
            d["topic"] = "Whole unit"                   # maths / english / urdu work on the whole unit
        if not all(d.values()):
            error = "Please fill in every field."
        elif d["chapter"] not in chs:
            error = "That chapter was not found for the selected class and subject."
        else:
            d["chapter"] = int(d["chapter"])
            d["chapter_title"] = chs[str(d["chapter"])]
            request.session["student"] = d
            request.session["chat"] = []
            return redirect("menu")
    return render(request, "core/home.html", {"error": error, "catalog": cat, "post": request.POST})


def menu(request):
    s = _student(request)
    if not s:
        return redirect("home")
    mode = st.mode_of(s["subject"])
    info = st.MODE_INFO.get(mode)
    return render(request, "core/menu.html", {"s": s, "mode": mode, "info": info,
                                              "papers": len(st.paper_list(s)), "web": st.has_gemini()})


def _guard(request, query_extra=""):
    s = _student(request)
    if not s:
        return None, None, None
    ctx, found = build_context(s, s["topic"] + " " + query_extra)
    return s, ctx, found


def _urdu_book(s, ctx):
    """True when the book is in Urdu: Urdu-script subject, or most letters of the excerpts are Arabic-script."""
    from .ocr import is_urdu_subject
    if is_urdu_subject(s["subject"]):
        return True
    letters = re.findall(r"[A-Za-z\u0600-\u06FF]", ctx or "")
    return len(letters) > 80 and sum(1 for c in letters if c >= "\u0600") / len(letters) > 0.4


def _prompt_head(s, ctx):
    lang = ("LANGUAGE: this textbook is in URDU. Write the ENTIRE answer in clear, simple Urdu script (questions, options, "
            "explanations, notes). Keep Quranic verses, hadith text and names exactly as in the book. Only JSON keys stay in English.\n\n"
            if _urdu_book(s, ctx) else "")
    return (lang + f"Student: {s['name']}, Class {s['class']}, Subject {s['subject']}, "
            f"Chapter/Unit {s['chapter']} {s.get('chapter_title', '')}, Topic: {s['topic']}\n\n"
            f"BOOK EXCERPTS (OCR text, may contain small typos - fix them silently):\n"
            f"{ctx or '(No matching book text found - use your own accurate knowledge of the topic.)'}\n\n")


def _text_tool(request, title, instruction, template="core/result.html"):
    from django.core.cache import cache
    s, ctx, found = _guard(request)
    if not s:
        return redirect("home")
    error, html = "", ""
    key = "tool:" + hashlib.md5(f"{title}|{s['class']}|{s['subject']}|{s['chapter']}|{s['topic'].lower()}".encode()).hexdigest()
    if not found:
        error = "The book for this class and subject has not been uploaded yet."
    elif request.GET.get("new") != "1" and cache.get(key):
        html = cache.get(key)                       # same topic asked before -> instant
    else:
        try:
            html = md(ask(BASE_SYS, [{"role": "user", "content": _prompt_head(s, ctx) + instruction}]))
            cache.set(key, html, 6 * 3600)
        except AIError as e:
            error = str(e)
    return render(request, template, {"s": s, "title": title, "html": html, "error": error})


def notes(request):
    s = _student(request)
    if s and st.mode_of(s["subject"]):
        return redirect("study")                        # maths / english / urdu have their own notes
    return _text_tool(request, "Notes",
        "Write clear, well-organised study notes on this topic for this chapter: headings, key definitions, "
        "bullet points, important formulas/dates/examples, and a short 'Remember this' summary at the end. "
        "Mention page numbers like (p. 12) where useful.")


def concepts(request):
    return _text_tool(request, "Conceptual Questions",
        "Create 10 conceptual (understanding / why / how / application) questions on this topic. "
        "After each question give a model answer with a short explanation, based on the book. Do not ask for plain definitions "
        "or recall; every question must need reasoning.")


QUALITY = (
    "QUESTION QUALITY RULES for every MCQ:\n"
    "- Test UNDERSTANDING, not memory or spelling. Use a mix of: (1) why/how reasoning, (2) a short real-life "
    "scenario the student must apply the concept to, (3) 'which statement is TRUE/FALSE' where wrong options are "
    "common misconceptions, (4) cause-and-effect or prediction (for programming/maths: what is the output, what happens "
    "next, which step has the error), (5) compare/contrast of two ideas.\n"
    "- STRICTLY FORBIDDEN: fill-in-the-blank, missing letter/word, 'complete the sentence', spelling or acronym-"
    "expansion questions, 'according to the passage/figure/page', questions about page or figure numbers, and the "
    "options 'all of the above' / 'none of the above'.\n"
    "- Every question must be fully understandable on its own, exactly 4 options, exactly one clearly correct, "
    "the 3 wrong options plausible and similar in length/style.\n"
    "- The 'explanation' (1-2 sentences) says WHY the answer is right and why the most tempting wrong option is wrong.\n"
    "- Facts must come from the book excerpts; do not invent facts. Do not repeat earlier questions.")

BAD_OPT = re.compile(r"^(all|none) of (the|these) (above|options)", re.I)


def clean_mcqs(items):
    """Validate AI output, drop broken/low-quality questions and shuffle options (AI tends to put the answer at B/C)."""
    out = []
    for q in items if isinstance(items, list) else []:
        try:
            text, opts = str(q["q"]).strip(), [str(o).strip() for o in q["options"]]
            if len(opts) != 4 or not all(opts) or len(set(o.lower() for o in opts)) != 4:
                continue
            if re.search(r"_{2,}|\.{4,}|missing (letter|word)|fill in the blank|complete the (sentence|word)", text, re.I):
                continue
            if any(BAD_OPT.match(o) for o in opts):
                continue
            ans = q.get("answer", 0)
            if isinstance(ans, str):
                t = ans.strip()
                ans = "ABCD".index(t[0].upper()) if t and t[0].upper() in "ABCD" and (len(t) == 1 or t[1] in ").:") \
                    else next((i for i, o in enumerate(opts) if o.lower() == t.lower()), -1)
            ans = int(ans)
            if not 0 <= ans <= 3:
                continue
            order = list(range(4)); random.shuffle(order)
            out.append({"q": text, "options": [opts[i] for i in order], "answer": order.index(ans),
                        "explanation": str(q.get("explanation", "")).strip()})
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def _json_tool(request, title, template, instruction, kind):
    s, ctx, found = _guard(request)
    if not s:
        return redirect("home")
    error, data = "", None
    if not found:
        error = "The book for this class and subject has not been uploaded yet."
    else:
        try:
            for attempt in range(2):
                raw = ask_json(BASE_SYS, _prompt_head(s, ctx) + instruction +
                               f"\n(Variation code {random.randint(1000, 9999)} - make these questions different from any previous set.)")
                if kind == "quiz":
                    items = raw.get("questions") or raw.get("mcqs") or [] if isinstance(raw, dict) else raw
                    data = clean_mcqs(items)
                    ok = len(data) >= 5
                else:
                    data = {"mcqs": clean_mcqs(raw.get("mcqs", [])), "short": [
                        x for x in raw.get("short", []) if isinstance(x, dict) and x.get("q")]}
                    ok = len(data["mcqs"]) >= 5 and len(data["short"]) >= 3
                if ok:
                    break
            if not ok:
                data, error = None, "The AI could not make good questions this time. Please press New quiz / Try again."
            elif kind == "worksheet":
                for q in data["mcqs"]:
                    q["opts"] = list(zip("ABCD", q["options"]))
                    q["letter"] = "ABCD"[q["answer"]]
        except AIError as e:
            error = str(e)
    return render(request, template, {"s": s, "title": title, "data": data, "error": error})


MCQ_FMT = '{"q": "...", "options": ["...","...","...","..."], "answer": 0, "explanation": "..."} (answer = index 0-3)'


def quiz(request):
    return _json_tool(request, "Online Quiz", "core/quiz.html",
        "Create a quiz of 10 conceptual MCQs on this topic.\n" + QUALITY + "\n"
        f'Return JSON: {{"questions": [ {MCQ_FMT} x10 ]}}', "quiz")


def worksheet(request):
    return _json_tool(request, "Worksheet", "core/worksheet.html",
        "Create a worksheet with exactly 10 conceptual MCQs and 5 short-answer questions.\n" + QUALITY + "\n"
        "Short-answer questions must also test understanding (explain why/how, differentiate, justify, trace/apply to a "
        "small example), each with a concise model answer of 2-4 sentences.\n"
        f'Return JSON: {{"mcqs": [ {MCQ_FMT} x10 ], "short": [ {{"q": "...", "answer": "..."}} x5 ]}}', "worksheet")


def chat(request):
    s = _student(request)
    if not s:
        return redirect("home")
    history = [{"role": m["role"], "html": md(m["content"]) if m["role"] == "assistant" else m["content"]}
               for m in request.session.get("chat", [])]
    return render(request, "core/chat.html", {"s": s, "history": history})


CHAT_SYS = (
    "You are Study Buddy, a friendly, highly knowledgeable AI tutor and general-purpose assistant - think of a real "
    "AI model like ChatGPT or Gemini that also happens to know the student's textbook.\n"
    "Student: {name}, Class {cls}, studying {subject}, currently on Chapter/Unit {ch} ({topic}).\n\n"
    "RULES:\n"
    "1. Answer ANY question the student asks, whether or not it is in the book or syllabus: other subjects, general "
    "knowledge, maths, coding, homework, exam tips, career advice, even casual chat. NEVER say you can only answer "
    "from the book and never refuse just because something is off-syllabus.\n"
    "2. If the BOOK EXCERPTS below are relevant, base your answer on them, use the book's terminology and cite pages "
    "like (p. 12). Then go beyond the book where it helps: step-by-step reasoning, analogies, worked examples.\n"
    "3. If the excerpts are empty or not relevant, simply answer from your own knowledge like a normal AI assistant. "
    "You may add a brief 'this is outside your book, but...' only when that is genuinely useful. Do not apologise.\n"
    "4. Match the question: a short question gets a short answer, a greeting gets a friendly reply, 'explain in "
    "detail' gets a detailed one. Understand follow-ups using the conversation so far. Only add a quick check-your-"
    "understanding question when you have just taught a concept, not on every reply.\n"
    "5. Use Markdown (lists, bold, tables, fenced code blocks). Write maths in plain text.\n"
    "6. Be honest. If you are not sure, say so. Never invent page numbers or facts.\n"
    "7. Reply in the language the student writes in (English, Urdu or Roman Urdu), keeping technical terms in English.\n\n"
    "BOOK EXCERPTS (scanned-book OCR text, may contain small typos - ignore the typos):\n{ctx}")


@require_POST
def chat_send(request):
    s = _student(request)
    if not s:
        return JsonResponse({"error": "Session expired. Please start again."}, status=400)
    msg = json.loads(request.body or "{}").get("message", "").strip()
    if not msg:
        return JsonResponse({"error": "Empty message."}, status=400)
    hist = request.session.get("chat", [])[-12:]
    last_q = next((m["content"] for m in reversed(hist) if m["role"] == "user"), "")   # for follow-ups like "explain more"
    query = msg if len(msg.split()) >= 6 else f"{msg} {last_q}"     # short follow-ups ("explain more") need history
    ctx, _found = build_context(s, query, limit=20000, whole_book=True)
    system = CHAT_SYS.format(name=s["name"], cls=s["class"], subject=s["subject"], ch=s["chapter"],
                             topic=s["topic"], ctx=ctx or "(No part of the book matches this question.)")
    try:
        reply = ask(system, hist + [{"role": "user", "content": msg}], 3000, temp=0.7)
    except AIError as e:
        return JsonResponse({"error": str(e)})
    hist += [{"role": "user", "content": msg}, {"role": "assistant", "content": reply}]
    request.session["chat"] = hist[-20:]
    return JsonResponse({"html": md(reply)})


def chat_reset(request):
    request.session["chat"] = []
    return redirect("chat")


# ----------------------------------------------------------------------------- maths / english / urdu guides, past papers
def study(request):
    s = _student(request)
    if not s:
        return redirect("home")
    mode = st.mode_of(s["subject"])
    if not mode:
        return redirect("notes")
    sections = st.plan(s, mode)
    has_pages = bool(st.student_pages(s))
    return render(request, "core/study.html", {
        "s": s, "mode": mode, "title": st.MODE_INFO[mode][0], "sections": sections, "has_pages": has_pages,
        "cfg": {"url": "/study/part/", "queue": "all"}, "rtl": mode in ("urdu", "islamiat")})


def study_part(request):
    s = _student(request)
    if not s:
        return JsonResponse({"error": "Session expired. Please start again."})
    mode = st.mode_of(s["subject"])
    try:
        sec, i = request.GET.get("sec", ""), int(request.GET.get("i", 0))
        return JsonResponse({"html": st.run_part(s, mode, sec, i, fresh=request.GET.get("new") == "1")})
    except (AIError, ValueError) as e:
        return JsonResponse({"error": str(e)})
    except Exception as e:                                # never show a stack trace to a student
        return JsonResponse({"error": f"Something went wrong while reading the pages ({type(e).__name__}). Please try again."})


def papers(request):
    s = _student(request)
    if not s:
        return redirect("home")
    return render(request, "core/papers.html", {
        "s": s, "sections": st.paper_plan(s), "n_papers": len(st.paper_list(s)),
        "web": not st.paper_list(s) and st.has_gemini(),
        "cfg": {"url": "/papers/part/", "queue": "all"}})


def papers_part(request):
    s = _student(request)
    if not s:
        return JsonResponse({"error": "Session expired. Please start again."})
    try:
        return JsonResponse({"html": st.run_paper_part(s, request.GET.get("sec", ""), fresh=request.GET.get("new") == "1", i=int(request.GET.get("i", 0)))})
    except (AIError, ValueError) as e:
        return JsonResponse({"error": str(e)})
    except Exception as e:
        return JsonResponse({"error": f"Something went wrong while reading the papers ({type(e).__name__}). Please try again."})


# ----------------------------------------------------------------------------- question paper (80 MCQs + 7 short + 3 long)
def qpaper_start(request):
    """Chooser: paper of the topic, of the whole unit, or of the whole book (FBISE pattern)."""
    s = _student(request)
    if not s:
        return redirect("home")
    from . import qpaper
    return render(request, "core/qpaper_start.html", {
        "s": s, "info": qpaper.start_info(s), "mcq": qpaper.MCQ_TOTAL, "short": qpaper.SHORT_TOTAL, "long": qpaper.LONG_TOTAL})


def qpaper_make(request):
    s = _student(request)
    if not s:
        return redirect("home")
    from . import qpaper
    from .ocr import is_urdu_subject
    scope = request.GET.get("scope", "unit")
    if scope not in qpaper.SCOPES:
        scope = "unit"
    try:
        plan = qpaper.new_plan(s, scope)
    except AIError as e:
        return render(request, "core/qpaper.html", {"s": s, "error": str(e), "scope": scope})
    return render(request, "core/qpaper.html", {
        "s": s, "plan": plan, "scope": scope, "sections": qpaper.sections(plan), "total": qpaper.TOTAL_MARKS,
        "cfg": {"url": "/qpaper/part/", "queue": "all", "pid": plan["pid"]}, "rtl": is_urdu_subject(s["subject"]),
        "blueprint": [u for u in plan["units"] if u["mcq"] or u["short"] or u["long"]]})


def qpaper_part(request):
    s = _student(request)
    if not s:
        return JsonResponse({"error": "Session expired. Please start again."})
    from . import qpaper
    try:
        kind, _, pid = request.GET.get("sec", "").partition(":")
        return JsonResponse({"html": qpaper.run_part(s, pid, kind, int(request.GET.get("i", 0)),
                                                       fresh=request.GET.get("new") == "1")})
    except (AIError, ValueError) as e:
        return JsonResponse({"error": str(e)})
    except Exception as e:                                # never show a stack trace to a student
        return JsonResponse({"error": f"Something went wrong while writing the paper ({type(e).__name__}). Please try again."})

