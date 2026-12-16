import re
from django import forms
from django.contrib import admin, messages
from .models import Book, PastPaper, Page, AISetting, Exercise
from .processing import start_processing
from .chapters import detect_chapters, parse_map, apply_map, make_map, parse_exercises


@admin.register(Book)
class BookAdmin(admin.ModelAdmin):
    list_display = ("title", "class_level", "subject", "status", "progress", "uploaded_at")
    list_filter = ("class_level", "subject", "status")
    fields = ("title", "class_level", "subject", "pdf", "chapter_map", "paper_weightage")
    actions = ["reprocess", "apply_map_action", "redetect", "ai_map"]

    def get_queryset(self, request):
        return super().get_queryset(request).filter(kind="book")

    def progress(self, o):
        return f"{o.pages_done}/{o.total_pages} pages" + (f" — {o.message}" if o.message else "")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change or "pdf" in form.changed_data:
            obj.status, obj.pages_done = "queued", 0
            obj.save(update_fields=["status", "pages_done"])
            start_processing(obj.pk)
            messages.info(request, "Book uploaded. It is being read in the background (scanned books take "
                                   "a few minutes). Refresh this list to watch the status change to Ready.")
        elif "chapter_map" in form.changed_data and obj.status == "ready":
            self._apply(request, obj)                      # chapter map edited: apply it at once

    @admin.action(description="Re-read PDF again (OCR)")
    def reprocess(self, request, qs):
        for b in qs:
            b.status = "queued"; b.save(update_fields=["status"]); start_processing(b.pk)
        messages.info(request, "Re-reading started.")

    def _apply(self, request, b):
        rows = parse_map(b.chapter_map)
        if not rows:
            messages.error(request, f"{b.title}: the chapter map is empty. Write lines like  1, Real Numbers, 9  first.")
            return
        pages = list(b.pages.order_by("number"))
        by_no = dict(zip(range(1, b.total_pages + 1), apply_map(rows, b.total_pages)))
        for p in pages:
            p.chapter, p.chapter_title = by_no.get(p.number, (None, ""))
        Page.objects.bulk_update(pages, ["chapter", "chapter_title"])
        exs = parse_exercises(b.chapter_map, rows, b.total_pages)
        if exs:                                            # exercises typed in the box replace the ones found before
            Exercise.objects.filter(book=b).delete()
            Exercise.objects.bulk_create([Exercise(book=b, chapter=c, label=l, first_page=a, last_page=z) for c, l, a, z in exs])
        messages.success(request, f"{b.title}: {len(rows)} chapters applied" + (f" and {len(exs)} exercises saved." if exs else "."))

    @admin.action(description="Apply the chapter map (the box on the book page) to the saved pages")
    def apply_map_action(self, request, qs):
        for b in qs:
            self._apply(request, b)

    @admin.action(description="Detect chapters automatically again (replaces the chapter map)")
    def redetect(self, request, qs):
        for b in qs:
            pages = list(b.pages.order_by("number"))
            chs = detect_chapters([p.text for p in pages])
            if not any(c for c, _ in chs):
                messages.error(request, f"{b.title}: no chapters could be found automatically. Fill the chapter map by hand.")
                continue
            for p, (c, t) in zip(pages, chs):
                p.chapter, p.chapter_title = c, t
            Page.objects.bulk_update(pages, ["chapter", "chapter_title"])
            Book.objects.filter(pk=b.pk).update(chapter_map=make_map(chs))
            messages.success(request, f"{b.title}: chapters detected. Check them in the chapter map box.")


    @admin.action(description="Make the chapter map with AI (reads the contents pages; needs a Gemini key)")
    def ai_map(self, request, qs):
        from .mapai import make_ai_map
        from .ai import AIError
        for b in qs:
            if b.status != "ready":
                messages.error(request, f"{b.title}: wait until the book status is Ready.")
                continue
            try:
                text, off, found = make_ai_map(b, b.total_pages)
            except AIError as e:
                messages.error(request, f"{b.title}: {e}")
                continue
            except Exception as e:
                messages.error(request, f"{b.title}: could not open the PDF ({type(e).__name__}).")
                continue
            Book.objects.filter(pk=b.pk).update(chapter_map=text)
            b.chapter_map = text
            self._apply(request, b)
            messages.info(request, f"{b.title}: printed page + {off} = PDF page. Open the book and check the chapter map box once.")


class PastPaperForm(forms.ModelForm):
    links = forms.CharField(
        required=False, label="Links to paper PDFs", widget=forms.Textarea(attrs={"rows": 4, "cols": 80, "spellcheck": "false"}),
        help_text="Paste direct links to PDF files, one per line, e.g. https://www.fbise.edu.pk/Old%20Question%20Paper/2026/HSSC-II-1_Annual.pdf . "
                  "The app downloads them itself. A PDF that joins all subjects is fine: leave Subject empty (or write All) and the app "
                  "finds the pages of each subject. Class and year are taken from the file name when you leave them empty.")

    class Meta:
        model = PastPaper
        fields = ("links", "pdf", "title", "class_level", "subject", "year")

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        for f in ("pdf", "title", "class_level", "subject", "year"):
            self.fields[f].required = False
        self.downloads = []

    def clean(self):
        from .paperimport import derive, download
        d = super().clean()
        urls = [u for u in re.split(r"\s+", d.get("links") or "") if u]
        bad = [u for u in urls if not u.lower().startswith(("http://", "https://"))]
        if bad:
            raise forms.ValidationError("These are not web links: " + ", ".join(bad[:3]))
        if not urls and not d.get("pdf") and not (self.instance and self.instance.pk):
            raise forms.ValidationError("Upload a PDF or paste at least one link.")
        for u in urls:
            try:
                self.downloads.append((u, derive(u), download(u)))
            except ValueError as e:
                raise forms.ValidationError(f"{u}: {e}")
        if self.downloads:
            m = self.downloads[0][1]
            d["title"] = d.get("title") or m["title"]
            d["class_level"] = d.get("class_level") or m["class"]
            d["year"] = d.get("year") or m["year"]
            d["subject"] = d.get("subject") or "All subjects"
            if not d["class_level"]:
                raise forms.ValidationError("The class could not be read from the file name. Fill the Class box (9, 10, 11 or 12).")
        elif not d.get("pdf") and not self.instance.pk:
            pass
        if not self.downloads and (not d.get("title") or not d.get("class_level") or not d.get("subject")):
            raise forms.ValidationError("Fill title, class and subject (or paste a link and leave them empty).")
        return d


@admin.register(PastPaper)
class PastPaperAdmin(admin.ModelAdmin):
    """Past exam papers: paste a link or upload a PDF. Read with the same OCR and used by the Past papers page."""
    form = PastPaperForm
    list_display = ("title", "class_level", "subject", "year", "status", "progress")
    list_filter = ("class_level", "subject", "year", "status")
    fields = ("links", "pdf", "title", "class_level", "subject", "year")
    actions = ["reprocess", "label_ai", "split"]

    def get_queryset(self, request):
        return super().get_queryset(request).filter(kind="paper")

    def progress(self, o):
        return f"{o.pages_done}/{o.total_pages} pages" + (f" — {o.message}" if o.message else "")

    def save_model(self, request, obj, form, change):
        from django.core.files.base import ContentFile
        obj.kind = "paper"
        dl = list(getattr(form, "downloads", []))
        if dl:
            url, meta, data = dl.pop(0)
            obj.pdf.save(meta["name"], ContentFile(data), save=False)
        super().save_model(request, obj, form, change)
        started = 0
        if dl or form.cleaned_data.get("links") or not change or "pdf" in form.changed_data:
            obj.status, obj.pages_done = "queued", 0
            obj.save(update_fields=["status", "pages_done"])
            start_processing(obj.pk)
            started += 1
        for url, meta, data in dl:                      # more links = more papers
            extra = PastPaper(kind="paper", title=meta["title"], class_level=obj.class_level, subject=obj.subject,
                              year=meta["year"] or obj.year, status="queued")
            extra.pdf.save(meta["name"], ContentFile(data), save=False)
            extra.save()
            start_processing(extra.pk)
            started += 1
        if started:
            messages.info(request, f"{started} paper(s) downloaded and being read in the background. Refresh the list until the status is Ready.")

    @admin.action(description="Re-read PDF again (OCR)")
    def reprocess(self, request, qs):
        for b in qs:
            b.status = "queued"; b.save(update_fields=["status"]); start_processing(b.pk)

    @admin.action(description="Split into one paper per subject (uses the subject of each page)")
    def split(self, request, qs):
        from .paperimport import split_paper
        for b in qs:
            try:
                n = split_paper(b)
                messages.success(request, f"{b.title}: {n} papers made, one per subject." if n else
                                 f"{b.title}: fewer than 2 subjects are labelled. Run 'Label the subject of every page with AI' first.")
            except Exception as e:
                messages.error(request, f"{b.title}: could not split ({type(e).__name__}: {str(e)[:100]})")

    @admin.action(description="Label the subject of every page with AI (for PDFs that join many subjects)")
    def label_ai(self, request, qs):
        from .study import ai_label
        from .ai import AIError
        for b in qs:
            try:
                ai_label(b, list(b.pages.order_by("number")))
                subs = sorted(set(b.pages.exclude(chapter_title="").values_list("chapter_title", flat=True)))
                messages.success(request, f"{b.title}: subjects found: {', '.join(subs) or 'none'}.")
            except AIError as e:
                messages.error(request, f"{b.title}: {e}")


@admin.register(Page)
class PageAdmin(admin.ModelAdmin):
    list_display = ("book", "number", "chapter", "chapter_title")
    list_filter = ("book", "chapter")
    list_editable = ("chapter", "chapter_title")
    search_fields = ("text",)


class AIForm(forms.ModelForm):
    class Meta:
        model = AISetting
        fields = ("provider", "gemini_key", "groq_key", "model_name")
        widgets = {"gemini_key": forms.Textarea(attrs={"rows": 4, "cols": 70, "spellcheck": "false", "placeholder": "one key per line"}),
                   "groq_key": forms.Textarea(attrs={"rows": 4, "cols": 70, "spellcheck": "false", "placeholder": "one key per line"})}


@admin.register(AISetting)
class AISettingAdmin(admin.ModelAdmin):
    form = AIForm
    list_display = ("__str__", "provider", "has_gemini", "has_groq")
    actions = ["test"]

    def has_add_permission(self, request):
        return not AISetting.objects.exists()

    @admin.display(boolean=True, description="Gemini key")
    def has_gemini(self, o):
        return bool(o.gemini_key or (o.api_key and o.provider == "gemini"))

    @admin.display(boolean=True, description="Groq key")
    def has_groq(self, o):
        return bool(o.groq_key or (o.api_key and o.provider == "groq"))

    @admin.action(description="Test AI connection (tests EVERY key separately)")
    def test(self, request, qs):
        from .ai import ask, AIError, _providers, NAMES
        provs = _providers()
        if not provs:
            messages.error(request, "No key saved yet. Paste Gemini and/or Groq keys and Save first.")
        for p, k, _m in provs:
            tag = f"{NAMES[p]} key ...{k[-4:]}" if k else NAMES[p]
            try:
                r = ask("Reply with the single word OK.", [{"role": "user", "content": "Test"}], 50, only=p, only_key=k or None)
                messages.success(request, f"{tag}: working. Reply: {r.strip()[:40]}")
            except AIError as e:
                messages.error(request, f"{tag}: {str(e)[:200]}")
        if len(provs) == 1:
            messages.warning(request, "Only one key is set up. Add more keys (one per line) so the app switches "
                                      "automatically when one is busy or out of free quota.")
