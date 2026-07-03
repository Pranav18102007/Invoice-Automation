"""
pdf_reader.py

Future job:
Take a PDF file (from gmail_watcher.py) and extract its raw text.
Detect whether the PDF is "digital" (text is already embedded and can be
read directly) or "scanned" (an image of a document with no embedded
text). If it's scanned, fall back to OCR (Optical Character Recognition)
to pull the text out of the image. Return plain text either way so
ai_extractor.py can process it.

Current implementation:
Opens each PDF straight from bytes (no temp files), checks every page for
real embedded text, and decides per-document whether it can be read as
plain text or needs to be handed off to an AI vision model as page
images. The actual "send image to vision model" step is NOT implemented
here - that lives in ai_extractor.py. This file's job stops at producing
either text or page images.
"""

import fitz  # PyMuPDF

# --- Configuration constants ------------------------------------------------

# A page is considered "scanned" (no usable embedded text) if it yields
# fewer than this many non-whitespace characters. A real invoice page
# almost always has way more than 50 characters of text (vendor name,
# line items, totals, etc.), so anything under this is most likely an
# empty/near-empty text layer - i.e. a photo or scan with no real text
# baked into the PDF, just pixels.
MIN_CHARS_PER_PAGE = 50

# DPI (dots per inch) used when rendering a page to a PNG image for the
# vision fallback path. PDFs default to 72 DPI internally; 150-200 is a
# good middle ground - sharp enough for a vision model to read small
# invoice text, without producing huge, slow-to-process images.
RENDER_DPI = 150


# --- Core per-PDF processing --------------------------------------------------


def process_pdf(pdf_bytes, filename):
    """
    Process a single PDF (given as raw bytes) and decide how it should be
    read: as plain text, or as images for a vision model.

    Detection logic (see explanation below the code):
    - We check EACH page individually for how much real text it contains.
    - If EVERY page has enough text, the whole document is treated as
      digital ("text" mode) and we return the extracted text.
    - If ANY page looks scanned, we don't trust partial text extraction
      for this document - we render EVERY page to a PNG image instead
      ("vision" mode), so a vision model can read pages consistently.
    """
    # fitz.open() can read directly from an in-memory bytes object when
    # you tell it the filetype - no need to save anything to disk first.
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")

    page_texts = []
    page_char_counts = []

    for page in doc:
        text = page.get_text()
        page_texts.append(text)
        # .strip() so a page full of blank lines/whitespace doesn't
        # falsely count as "has text".
        page_char_counts.append(len(text.strip()))

    page_count = doc.page_count

    # A page "looks scanned" if its real text is shorter than our threshold.
    any_page_scanned = any(count < MIN_CHARS_PER_PAGE for count in page_char_counts)
    mode = "vision" if any_page_scanned else "text"

    if mode == "text":
        full_text = "\n\n".join(page_texts)
        images = []
    else:
        full_text = ""
        images = _render_pages_to_png(doc)

    doc.close()

    return {
        "filename": filename,
        "mode": mode,
        "page_count": page_count,
        "text": full_text,
        "images": images,
        "char_count": len(full_text),
    }


def _render_pages_to_png(doc):
    """Render every page of an open PyMuPDF document to PNG bytes."""
    # PDF coordinates assume 72 DPI. To render at RENDER_DPI instead, we
    # scale up by that ratio using a zoom matrix.
    zoom = RENDER_DPI / 72
    matrix = fitz.Matrix(zoom, zoom)

    images = []
    for page in doc:
        pixmap = page.get_pixmap(matrix=matrix)
        images.append(pixmap.tobytes("png"))

    return images


# --- Batch processing (Part 1 output -> processed PDFs) ---------------------


def process_all(emails):
    """
    Run process_pdf() on every PDF attachment across a list of emails
    (the structure returned by gmail_watcher.watch_inbox()).

    Returns a flat list of result dicts, one per PDF, each carrying along
    message_id/subject/sender/date so we don't lose track of which email
    a given invoice came from.
    """
    results = []

    for email in emails:
        for attachment in email.get("attachments", []):
            result = process_pdf(attachment["data"], attachment["filename"])
            result["message_id"] = email.get("message_id")
            result["subject"] = email.get("subject")
            result["sender"] = email.get("sender")
            result["date"] = email.get("date")
            results.append(result)

    return results


if __name__ == "__main__":
    from gmail_watcher import watch_inbox

    emails = watch_inbox()
    results = process_all(emails)

    if not results:
        print("No PDFs to process.")
    else:
        for result in results:
            print(
                f"{result['filename']}: mode={result['mode']}, "
                f"pages={result['page_count']}, chars={result['char_count']}"
            )
