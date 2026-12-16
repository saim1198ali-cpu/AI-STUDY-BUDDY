import threading
from django.db import connection


def start_processing(book_id):
    """Start reading in the background AFTER the admin page has saved the record (otherwise the thread can run first
    and not find the book)."""
    from django.db import transaction
    transaction.on_commit(lambda: threading.Thread(target=process_book, args=(book_id,), daemon=True).start())


def split_chapters(book, texts):
    """Chapter of every page: the administrator's chapter map wins, else automatic detection.
    Returns ([(chapter, title)], note-for-the-status-line)."""
    from .models import Book
    from .chapters import detect_chapters, parse_map, apply_map, make_map
    if book.kind == "paper":
        from .paperimport import label_pages
        labs = label_pages(texts)
        return [(1, l) for l in labs], (f" | subjects found: {', '.join(sorted(set(l for l in labs if l)))}" if any(labs) else "")
    rows = parse_map(book.chapter_map)
    if rows:
        return apply_map(rows, len(texts)), f" | chapters from your chapter map ({len(rows)})"
    chs = detect_chapters(texts)
    found = sorted({c for c, _ in chs if c})
    if not found:
        chs = [(1, "Whole book")] * len(texts)
        return chs, " | chapters NOT detected: open the book in admin and fill 'Chapter map'"
    Book.objects.filter(pk=book.pk).update(chapter_map=make_map(chs))     # shown in admin so it can be corrected
    note = f" | {len(found)} chapters detected"
    if len(found) < 2 and len(texts) > 60:
        note += " (looks too few: check 'Chapter map' in admin)"
    return chs, note


def process_book(book_id):
    from .models import Book, Page
    from .chapters import detect_chapters, parse_map, apply_map, make_map
    from .ocr import clean_text
    from .ocr import ocr_image, engine_name, ocr_workers
    try:
        book = Book.objects.get(pk=book_id)
        book.status, book.message, book.pages_done = "processing", "", 0
        book.save(update_fields=["status", "message", "pages_done"])
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(book.pdf.path)
        n = len(pdf)
        Book.objects.filter(pk=book.pk).update(total_pages=n)
        texts, failed = [""] * n, 0
        from .ocr import is_urdu_subject
        urdu = is_urdu_subject(book.subject)
        workers = ocr_workers()
        done = 0
        # Pages are rendered one by one here (pdfium is not thread-safe) but OCR runs on several CPU cores at once.
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for start in range(0, n, workers * 3):
                futs = {}
                for i in range(start, min(n, start + workers * 3)):
                    try:
                        page = pdf[i]
                        try:
                            texts[i] = clean_text(page.get_textpage().get_text_range() or "")   # drops "studyplusplus.com" stamps
                        except Exception:
                            pass
                        if len(texts[i].strip()) < 40:          # scanned page -> OCR
                            img = page.render(scale=2.3).to_pil().convert("L")
                            futs[pool.submit(ocr_image, img, urdu)] = i
                        else:
                            done += 1
                    except Exception:
                        failed += 1
                        done += 1
                for f in as_completed(futs):
                    i = futs[f]
                    try:
                        texts[i] = clean_text(f.result())
                    except RuntimeError as e:               # OCR engine missing: stop with a clear message
                        if "OCR engine" in str(e):
                            raise
                        failed += 1
                    except Exception:
                        failed += 1                          # one bad page must not kill the whole book
                    done += 1
                    Book.objects.filter(pk=book.pk).update(pages_done=min(done, n))
                Book.objects.filter(pk=book.pk).update(pages_done=min(done, n))
        chs, note = split_chapters(book, texts)
        Page.objects.filter(book=book).delete()
        # every page is kept (even a blank-OCR one) because the AI can still read the page IMAGE later
        Page.objects.bulk_create([Page(book=book, number=i + 1, chapter=c, chapter_title=(t or "")[:120], text=tx)
                                  for i, (tx, (c, t)) in enumerate(zip(texts, chs))])
        if book.kind == "paper" and len({c[1] for c in chs if c[1]}) < 3:
            # a scanned PDF joining many subjects: OCR could not read enough headers -> let the AI look at the page images
            Book.objects.filter(pk=book.pk).update(message="Reading is done. Now the AI is finding which pages belong to which subject (a few minutes)...")
            try:
                from .study import ai_label
                ai_label(book, list(Page.objects.filter(book=book).order_by("number")))
                subs = sorted(set(Page.objects.filter(book=book).exclude(chapter_title="").values_list("chapter_title", flat=True)))
                note += f" | subjects found by AI: {', '.join(subs) or 'none'}"
            except Exception as e:
                note += f" | AI could not label the subjects ({str(e)[:90]}): use the action 'Label the subject of every page with AI'"
        if book.kind == "paper":
            from .paperimport import is_combined, split_paper
            if is_combined(book) and Page.objects.filter(book=book).exclude(chapter_title="").values("chapter_title").distinct().count() >= 3:
                try:
                    made = split_paper(book)
                    note += f" | split into {made} papers, one per subject (see the list)" if made else ""
                except Exception as e:
                    note += f" | could not split by subject ({str(e)[:80]})"
        msg = f"OCR engine: {engine_name()}" + (f" ({failed} page(s) could not be read)" if failed else "") + note
        Book.objects.filter(pk=book.pk).update(status="ready", pages_done=n, message=msg)
    except Exception as e:
        Book.objects.filter(pk=book_id).update(status="failed", message=str(e)[:500])
    finally:
        connection.close()
