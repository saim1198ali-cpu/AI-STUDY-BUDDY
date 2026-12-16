"""OCR for scanned books. Uses Tesseract if installed (best quality), otherwise the
pip-only RapidOCR engine (works with no extra install, a bit slower/less accurate)."""
import os, re, shutil

_engine = {"name": None, "obj": None}
WIN_PATHS = [r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"]


def _tesseract():
    exe = shutil.which("tesseract") or next((p for p in WIN_PATHS if os.path.exists(p)), None)
    if not exe:
        return None
    try:
        import pytesseract
        pytesseract.pytesseract.tesseract_cmd = exe
        pytesseract.get_tesseract_version()          # make sure it really runs
        return pytesseract
    except Exception:
        return None


def _rapid():
    try:                                              # Python < 3.13 package
        from rapidocr_onnxruntime import RapidOCR
        return "rapidocr_old", RapidOCR()
    except Exception:
        pass
    try:                                              # newer package (Python 3.13+)
        from rapidocr import RapidOCR
        return "rapidocr_new", RapidOCR()
    except Exception:
        return None, None


def _init():
    if _engine["name"]:
        return
    t = _tesseract()
    if t:
        _engine.update(name="tesseract", obj=t)
        return
    kind, obj = _rapid()
    if obj:
        _engine.update(name=kind, obj=obj)
        return
    raise RuntimeError("No OCR engine found. Install Tesseract (see README) or run: pip install -r requirements.txt")


def engine_name():
    _init()
    return "tesseract" if _engine["name"] == "tesseract" else "rapidocr"


# Websites stamp their name on every page (e.g. "studyplusplus.com (study++)"): remove it from the text.
WATERMARK = re.compile(r"study\s*plus\s*plus|study\s*\+\s*\+|www\.[a-z0-9\-]+\.(?:com|pk|net|org)|[a-z0-9\-]+\.(?:com|pk)\b", re.I)


def clean_text(text):
    lines = [ln for ln in (text or "").splitlines() if not WATERMARK.search(ln)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


URDU_WORDS = ("urdu", "اردو", "islam", "اسلام", "deeniyat", "دینیات", "quran", "قرآن", "nazra")


def is_urdu_subject(subject):
    """Subjects whose book is printed in Urdu script (Urdu, Islamiat, ...)."""
    s = (subject or "").lower()
    return any(w in s for w in URDU_WORDS)


def tess_langs():
    t = _tesseract()
    try:
        return set(t.get_languages(config="")) if t else set()
    except Exception:
        return set()


def ocr_workers():
    """How many pages to read at the same time (Tesseract runs as separate processes, so it scales with CPU cores)."""
    _init()
    cpus = os.cpu_count() or 2
    if _engine["name"] == "tesseract":
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")       # one thread per Tesseract process, many processes
        return max(1, min(6, cpus - 1 if cpus > 2 else cpus))
    return 1                                                  # RapidOCR already uses all cores by itself


def ocr_image(img, urdu=False):
    _init()
    name = _engine["name"]
    if name == "tesseract":
        lang = "eng"
        if urdu and "urd" in tess_langs():
            lang = "urd+eng"
        return _engine["obj"].image_to_string(img, lang=lang, config="--psm 3")
    import numpy as np
    arr = np.array(img.convert("RGB"))
    if name == "rapidocr_old":
        res, _ = _engine["obj"](arr)
        return "\n".join(r[1] for r in (res or []))
    out = _engine["obj"](arr)
    return "\n".join(getattr(out, "txts", None) or [])
