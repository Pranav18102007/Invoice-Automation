"""
main.py

Future job:
Act as the orchestrator/entry point for the invoice processing
pipeline. Ties all the pieces together in order: watch Gmail for new
PDF attachments (gmail_watcher), extract their text (pdf_reader), send
that text to the AI for structured extraction (ai_extractor), validate
the result (validator), and finally store the PDF and data
(storage) - with logging (logger) and configuration (config) wired in
throughout.

Current implementation:
This is the single entry point meant to replace running gmail_watcher.py,
pdf_reader.py, ai_extractor.py, validator.py, and storage.py one at a
time by hand (which is how each was tested in isolation while being
built). Running `python main.py` now does the entire pipeline in one go.
"""

from ai_extractor import extract_all
from gmail_watcher import get_gmail_service, watch_inbox
from logger import get_logger
from pdf_reader import process_all
from storage import store_all
from validator import validate_all

log = get_logger(__name__)


def _build_pdf_bytes_lookup(emails):
    """
    Build a {filename: raw_pdf_bytes} lookup from gmail_watcher's raw
    output.

    Why this has to happen here, in main.py: the actual PDF bytes only
    ever exist inside each email's "attachments" list, straight out of
    gmail_watcher.py. From pdf_reader.py onward, every stage only passes
    along filename/message_id/subject/sender/date - not the raw bytes,
    since none of those stages (text extraction, AI extraction,
    validation) actually needed the original file again. But
    storage.py's store_all() DOES need the raw bytes again, to upload
    each PDF to Google Drive. So we capture them here, right where
    they're still available, and carry them alongside the pipeline to
    hand off at the very end.
    """
    pdf_bytes_lookup = {}

    for email in emails:
        for attachment in email.get("attachments", []):
            # NOTE: keyed by filename only. If two different emails both
            # have an attachment with the exact same filename (e.g. two
            # vendors who both send "invoice.pdf"), the later one will
            # silently overwrite the earlier one's bytes in this dict.
            # Fine for now - worth revisiting (e.g. keying by
            # message_id + filename) if that ever actually happens.
            pdf_bytes_lookup[attachment["filename"]] = attachment["data"]

    return pdf_bytes_lookup


def run_pipeline():
    """
    Run the full invoice-processing pipeline end to end: Gmail -> PDF
    reading -> AI extraction -> validation -> storage. Prints progress
    as it goes, then a final summary.
    """
    # Authenticate with Google once and reuse this same service object
    # for both reading the inbox and, later, labeling processed emails
    # in storage.py - no need to log in twice in one run.
    gmail_service = get_gmail_service()

    log.info("Checking inbox for new invoice emails...")
    emails = watch_inbox()

    if not emails:
        log.info("No new invoice emails found. Nothing to do.")
        return

    pdf_bytes_lookup = _build_pdf_bytes_lookup(emails)

    log.info("Reading PDF attachments...")
    processed_pdfs = process_all(emails)

    if not processed_pdfs:
        log.info("No PDF attachments to process. Nothing to do.")
        return

    log.info("Extracting invoice data with AI...")
    invoices = extract_all(processed_pdfs)

    log.info("Validating extracted invoices...")
    validated_invoices = validate_all(invoices)

    needs_review_count = sum(
        1 for invoice in validated_invoices if invoice.get("needs_review")
    )

    log.info("Saving invoices to Drive and Airtable...")
    store_results = store_all(validated_invoices, pdf_bytes_lookup, gmail_service)

    saved_count = sum(1 for result in store_results if result.get("saved"))
    failed_count = len(store_results) - saved_count
    # Read straight from store_all()'s own results instead of asking
    # is_duplicate() again - this is the actual outcome of the save
    # (computed once, at save time), not a stale check made beforehand.
    duplicate_count = sum(1 for result in store_results if result.get("duplicate"))

    log.info("=== Pipeline summary ===")
    log.info(f"Invoices processed: {len(validated_invoices)}")
    log.info(f"Saved successfully: {saved_count}")
    log.info(f"Needed review:      {needs_review_count}")
    log.info(f"Duplicates:         {duplicate_count}")
    log.info(f"Failed to save:     {failed_count}")


if __name__ == "__main__":
    # A top-level safety net: if ANYTHING above raises (a network error,
    # a missing config value, an unexpected API response), we want a
    # clear message instead of a raw Python traceback dumped on the user.
    try:
        run_pipeline()
    except Exception as error:
        log.error(f"Pipeline failed: {error}")
