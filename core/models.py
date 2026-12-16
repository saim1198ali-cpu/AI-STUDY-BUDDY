from django.db import models


class Book(models.Model):
    STATUS = [("queued", "Queued"), ("processing", "Reading PDF…"), ("ready", "Ready"), ("failed", "Failed")]
    title = models.CharField(max_length=200)
    class_level = models.CharField("Class", max_length=50, help_text="e.g. 12")
    subject = models.CharField(max_length=100, help_text="e.g. Computer Science")
    pdf = models.FileField(upload_to="books/", help_text="Normal or scanned PDF. Scanned pages are read with OCR automatically.")
    kind = models.CharField(max_length=5, default="book", choices=[("book", "Textbook"), ("paper", "Past paper")])
    year = models.CharField(max_length=20, blank=True, help_text="Past papers only, e.g. 2023 (or '2023 Annual')")
    chapter_map = models.TextField(
        "Chapter map", blank=True,
        help_text="Optional but 100% reliable. Units: one line each  ->  unit number, title, first PDF page  (e.g.  1, Real Numbers, 9).  "
                  "Exercises (optional): one line each  ->  exercise 1.1, 12   or   exercise 1.2, 20-22   or   Miscellaneous exercise, 25. "
                  "An exercise belongs to the unit that contains its page. Pages are PDF page numbers (as in your PDF viewer). "
                  "Leave empty to let the app detect units itself.")
    paper_weightage = models.TextField(
        "Paper weightage (FBISE)", blank=True,
        help_text="Optional. How many parts of a whole-book question paper each unit gets, e.g. the chapter-wise marks of the FBISE scheme of studies. "
                  "One line per unit:  unit number, weight   (e.g.  1, 10  then  2, 14). Only the proportions matter. "
                  "Leave empty and the questions are shared in proportion to the size of each unit in the book.")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=12, choices=STATUS, default="queued")
    total_pages = models.PositiveIntegerField(default=0)
    pages_done = models.PositiveIntegerField(default=0)
    message = models.CharField(max_length=500, blank=True)

    def __str__(self):
        return f"{self.title} (Class {self.class_level} - {self.subject})"


class PastPaper(Book):
    """Past exam papers are stored as Books of kind='paper' (same OCR pipeline) but managed separately."""
    class Meta:
        proxy = True
        verbose_name = "past paper"
        verbose_name_plural = "past papers"


class Page(models.Model):
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="pages")
    number = models.PositiveIntegerField()
    chapter = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    chapter_title = models.CharField(max_length=120, blank=True)
    text = models.TextField()

    class Meta:
        ordering = ["book", "number"]

    def __str__(self):
        return f"{self.book.title} p.{self.number}"


class Exercise(models.Model):
    """An exercise ("EXERCISE 1.1") of a textbook unit and the PDF pages it sits on. Found once by the AI (it reads
    the page images, because OCR cannot read the printed banner) and then remembered."""
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="exercises")
    chapter = models.PositiveIntegerField(db_index=True)
    label = models.CharField(max_length=20)
    first_page = models.PositiveIntegerField()
    last_page = models.PositiveIntegerField()

    class Meta:
        ordering = ["book", "chapter", "first_page"]

    def __str__(self):
        return f"{self.book.title}: Exercise {self.label} (pages {self.first_page}-{self.last_page})"


class AISetting(models.Model):
    PROVIDERS = [("gemini", "Google Gemini"), ("groq", "Groq"), ("ollama", "Ollama (local, no key)")]
    provider = models.CharField("Main AI (tried first)", max_length=10, choices=PROVIDERS, default="gemini",
                                help_text="If the main AI is busy or rate-limited, the other one with a key is used automatically.")
    gemini_key = models.TextField("Gemini keys", blank=True,
                                  help_text="Free at aistudio.google.com -> Get API key. You can paste SEVERAL keys, one per line (use a different Google account for each: every account has its own free limit).")
    groq_key = models.TextField("Groq keys", blank=True,
                                help_text="Free at console.groq.com -> API Keys. SEVERAL keys allowed, one per line (one per account).")
    api_key = models.CharField(max_length=300, blank=True, editable=False)   # old single-key field (kept for upgrades)
    model_name = models.CharField(max_length=100, blank=True,
                                  help_text="Leave blank - the best available model is chosen automatically.")

    class Meta:
        verbose_name = "AI setting"
        verbose_name_plural = "AI settings"

    def __str__(self):
        return "AI settings (Gemini + Groq with automatic backup)"

    @classmethod
    def get(cls):
        return cls.objects.first() or cls.objects.create()
