# Study Buddy (Django + SQLite)

Students enter name, class, subject, chapter/unit and topic, then get: **Notes**, **Online Quiz**, **Worksheet**
(10 MCQs + 5 short questions), **Conceptual Questions**, a full **Question Paper** (80 MCQs + 7 short + 3 long), or a **Chatbot**.
Only the admin logs in (/admin/). Books are uploaded once by the admin - students never upload anything.

## HOW TO RUN (step by step)
1. Install **Python 3.10 or newer** from python.org (Windows: tick "Add Python to PATH" in the installer).
2. Unzip this folder anywhere.
3. Start it:
   - **Windows:** double-click `run.bat`
   - **Linux / Mac:** open a terminal in the folder and run `./run.sh`
   (First start takes a few minutes: it creates the `venv` folder and installs packages. Next starts are fast.)
4. Open **http://127.0.0.1:8000/** for students and **http://127.0.0.1:8000/admin/** for the admin.
   Admin login: username `admin`, password `Admin@12345` (change it: `python manage.py changepassword admin`).
5. **Connect the free AI (5 minutes, do BOTH keys - this stops the "server busy / 503" errors):**
   1. **Gemini key:** https://aistudio.google.com -> sign in with Google -> "Get API key" (free, no card).
   2. **Groq key:** https://console.groq.com -> sign up -> "API Keys" -> Create (free, no card).
      (Groq is not the same as xAI's "Grok", which is paid.)
   3. Admin -> **AI settings** -> open the entry -> paste the Gemini key and the Groq key -> Save.
      "Main AI" = which one is tried first. If it is busy (503) or out of free quota (429), the other one answers
      automatically, so students never see the error. One key also works, but is less reliable.
   4. In the AI settings list tick the entry -> action **Test AI connection** -> Go. Each key is tested separately.
   (Ollama = fully offline option if you install it from ollama.com; choose it as Main AI.)
6. Go to the student page, select Class 12 -> Computer Science -> a unit, type a topic and use the five options.

Stop the server with Ctrl+C. Start again later with the same run file.

## What the five options do
- **Notes** - organised notes from the book pages of the chosen chapter/topic.
- **Online Quiz** - 10 *conceptual* MCQs (why/how, real-life scenarios, true/false statements, predict-the-output,
  compare ideas). No fill-in-the-blank / missing-letter / spelling questions. Options are shuffled so the correct
  answer is not always in the same place; every answer has an explanation. "New quiz" makes a different set.
- **Worksheet** - 10 conceptual MCQs + 5 short questions, printable, answers can be hidden/shown.
- **Conceptual Questions** - 10 reasoning questions with model answers.
- **Chatbot** - works like a normal AI assistant. It searches the WHOLE book (current chapter first) and uses it
  with page numbers when relevant. If the question is outside the book/syllabus (other subjects, general
  knowledge, maths, coding, casual chat, Urdu/Roman-Urdu) it just answers it like Gemini/ChatGPT would.

## Question paper: 80 MCQs + 7 short + 3 long (new)
Student menu -> **Question paper**. Three kinds, all made from the book:
- **This topic** - only the book pages that match the topic the student typed.
- **Whole unit** - the whole chapter the student chose.
- **Whole book (FBISE pattern)** - one paper over EVERY unit of the book. Each unit gets its share of the questions and the
  paper runs in unit order, like a board paper. Open "Paper plan" at the top to see how many questions each unit got.
Marks: MCQ 1, short question 4, long question 8 (parts (a) 4 + (b) 4) = **132 marks**. The pattern (80/7/3, marks, 10 MCQs per
AI call) is set at the top of `core/qpaper.py` if you ever want to change it.
- The paper is written part by part (8 parts of 10 MCQs, then the short questions, then 3 long questions) and appears on the
  page as it is ready: about 5-6 minutes in all. Do not close the page meanwhile. **Show answers** gives the answer key,
  **Print** prints it (answers stay hidden), **New paper** makes a different one, and each section has "Write this section again".
- **FBISE weightage (optional, recommended for the whole-book paper):** Admin -> Books -> open the book -> **Paper weightage**.
  One line per unit: `unit number, weight` (for example `1, 10` then `2, 14`; only the proportions matter - use the chapter-wise
  marks of the FBISE scheme of studies). If left empty the questions are shared in proportion to the size of each unit in the book.
  The app does not contain the official FBISE scheme: you enter it, so the numbers are exactly the ones you trust.
- **Scanned books / OCR:** the paper uses the OCR text of the book (Tesseract, or RapidOCR if Tesseract is not installed). A page the
  first reading could not read is OCR-ed again on the spot and the text is saved. For Mathematics (formulas) and for pages that
  stay unreadable, the AI also looks at the page images when a Gemini key is set.
- After copying the new files run `run.bat` / `run.sh` as usual: it runs `migrate`, which adds the "Paper weightage" box.

## Scanned books (image PDFs)
Admin -> Books -> Add -> title, class, subject, PDF -> Save. The book is read in the background with OCR
(several pages are read at the same time on your CPU cores; about 1-4 seconds per page; a 120-page book takes a few minutes up to ~15 min).
Refresh the Books list until status = **Ready**. Keep the server running meanwhile.
- Chapters/units are found from headings/footers like "Unit 3: ..." or "Chapter 3". If none are found the whole
  book becomes one unit called "Whole book", so it still works. Fix wrongly detected chapters in Admin -> Pages,
  or use the Books action "Re-detect chapters".
- OCR quality: **Tesseract** is used if installed (best). Windows installer: https://github.com/UB-Mannheim/tesseract/wiki
  (install, keep the default path). Linux: `sudo apt install tesseract-ocr`. Mac: `brew install tesseract`.
  Without Tesseract the built-in RapidOCR is used automatically (works, slightly less accurate).
- Use clear scans (150-300 dpi, straight pages) for the best results.

## Maths, English, Urdu and Past papers (new)
The **first option on the menu changes with the subject** (Computer, Biology, Physics, Chemistry... keep the normal Notes).
Type the subject in Admin exactly as `Mathematics`, `English` or `Urdu` (the word only has to be contained in it).
- **Mathematics** - key formulas, then every exercise of the unit (Exercise 1.1, 1.2 ... Review) solved step by step.
  The AI looks at the **page images**, so scanned maths (fractions, roots, number lines) is read correctly.
  First visit to a unit: one-time "Finding the exercises" step (about 1 minute), then each exercise opens as a section.
  Exercise missing or half solved? Use the "From page / to page" box at the bottom.
- **English** - the lesson translated into Urdu paragraph by paragraph, difficult words, and every exercise
  question answered.
- **Urdu** - lesson summary and difficult words; for a poem/ghazal the tashreeh verse by verse, plus exercise answers.
- Results appear part by part (about 2 book pages each) and are saved for 24 h, so a second open is instant.
- These three need a **Gemini key** to read page images (best for scans and Urdu). Groq has a weaker image model.
- **Past papers** - nothing to upload. With a Gemini key the app searches the internet for **Federal Board (FBISE)**
  papers of the student's class and subject (about 2019-2025), lists the questions on the chosen unit/topic per year,
  then counts which ones repeat and in which years, with links to the pages it used. It only reports what the web
  search really found; years it could not open are listed as "not found". Open the links to verify important numbers.
  Takes about a minute and is saved for a week. (Optional: if you do upload papers in Admin -> Past papers, those are
  read instead and the counts come only from your files.) Without a Gemini key you only get a marked AI estimate.

## Fixing chapters of a scanned book (all books in one "Whole book"?)
The app now finds units from: footers/openers ("Unit 3"), and exercise numbers ("EXERCISE 4.2" is in unit 4).
Check Admin -> Books -> your book -> **Chapter map**: the app fills in what it found. If it is wrong or empty, type one
line per unit: `unit number, title, first PDF page` (e.g. `1, Real Numbers, 9`). Then select the book -> action
**Apply the chapter map** (no need to re-read the PDF). The PDF page number is the position in the PDF viewer, not the printed number.
A watermark such as "studyplusplus.com" is ignored.

## Sample book included
"Computer Science Grade 12" is already read and loaded: units 1, 2, 3 and 8 (your sample file only contains those).

## Notes
- Free AI tiers have daily/per-minute limits and sometimes get busy; with both keys the app switches by itself. Google may use free-tier data to improve its
  products - avoid real student details (use first names).
- Before real deployment set a new SECRET_KEY and DEBUG=False in studybuddy/settings.py.
