"""
validator.py

Future job:
Check the structured invoice data (from ai_extractor.py) for correctness
and completeness. Assign a confidence score to the extraction, flag
missing or malformed fields, and detect anomalies (e.g. unusually large
totals, duplicate invoice numbers, mismatched line-item math) before the
data is allowed to reach storage.py.

Current implementation:
Runs a set of DETERMINISTIC checks (plain arithmetic, regex, date parsing
- no AI involved) against each extracted invoice. This exists because
the AI's own extraction_confidence is just the model's self-reported
opinion of itself, which can be wrong or overconfident. This validator
is a second, independent, 100%-reproducible opinion: the same invoice
always produces the same errors/warnings, which the AI's judgment alone
cannot guarantee. It only FLAGS problems (validation_errors,
validation_warnings, needs_review) - it never drops or blocks an
invoice. A human makes the final call on anything flagged.
"""

import re
from datetime import datetime

# --- Configuration constants -------------------------------------------------

# Rupee-rounding tolerance for all arithmetic comparisons below. Invoice
# totals are often off by a few paise/rupees due to rounding at each
# step (tax rounding, discount rounding, etc.), so comparing with exact
# equality would flag almost every real invoice as "broken". Anything
# within this tolerance is treated as "matches".
MATH_TOLERANCE = 1.0

# Standard Indian GSTIN format (15 characters total), broken down:
#   2 digits   -> state code (e.g. "27" for Maharashtra)
#   5 letters  -> first 5 characters of the PAN
#   4 digits   -> next 4 characters of the PAN
#   1 letter   -> last character of the PAN
#   1 char     -> entity number for this PAN within the state (1-9 or A-Z)
#   'Z'        -> fixed literal character by convention
#   1 char     -> checksum digit/letter
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

# A total above this is flagged for human eyes, even if the math is
# internally consistent - big numbers are where mistakes (or fraud) are
# most costly, so they deserve a second look regardless of confidence.
HIGH_AMOUNT_THRESHOLD = 1_000_000

# If final_confidence drops below this, the invoice is routed for review.
REVIEW_THRESHOLD = 0.7

# Confidence penalties: an "error" is a broken arithmetic invariant (the
# numbers genuinely don't add up) - a strong signal something is wrong,
# so it costs more. A "warning" is a softer signal (odd format, unusual
# amount) that's often still a perfectly valid invoice, so it costs less.
ERROR_PENALTY = 0.15
WARNING_PENALTY = 0.05


# --- Small helpers ------------------------------------------------------------


def _is_number(value):
    """True for int/float values, but not for booleans (True/False are
    technically ints in Python, which would silently break comparisons)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _approx_equal(a, b, tolerance=MATH_TOLERANCE):
    return abs(a - b) <= tolerance


def _parse_date(value):
    """
    Try a handful of common invoice date formats and return a
    datetime.date, or None if the value is missing/unparseable. We try
    several formats because different invoice generators format dates
    differently (ISO, Indian dd/mm/yyyy, US mm/dd/yyyy, spelled-out
    month names, etc.) and the AI just copies whatever text it saw.
    """
    if not value or not isinstance(value, str):
        return None

    formats = (
        "%Y-%m-%d",   # 2024-01-15 (ISO)
        "%d-%m-%Y",   # 15-01-2024 (common in India)
        "%d-%m-%y",   # 15-01-24
        "%d/%m/%Y",   # 15/01/2024
        "%d/%m/%y",   # 12/01/26
        "%m/%d/%Y",   # 01/15/2024 (US style, tried after dd/mm)
        "%m/%d/%y",   # 01/15/24 (US style, tried after dd/mm)
        "%d-%b-%Y",   # 04-Sep-2025 / 15-Apr-2026
        "%d %B %Y",   # 15 January 2024
        "%d %b %Y",   # 15 Jan 2024
        "%B %d, %Y",  # January 15, 2024
        "%b %d, %Y",  # Jan 15, 2024
    )

    for fmt in formats:
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue

    return None


# --- Main validation function --------------------------------------------------


def validate_invoice(invoice):
    """
    Run deterministic checks against one extracted invoice dict and
    return the SAME dict with validation fields added:
    validation_passed, validation_errors, validation_warnings,
    needs_review, final_confidence.

    Every check below is written to skip itself gracefully (rather than
    crash) when a field it needs is null/missing - a missing field is
    not itself an arithmetic error, it's just something we can't check.
    """
    errors = []
    warnings = []

    subtotal = invoice.get("subtotal")
    tax_amount = invoice.get("tax_amount")
    cgst = invoice.get("cgst")
    sgst = invoice.get("sgst")
    igst = invoice.get("igst")
    discount = invoice.get("discount")
    shipping_charges = invoice.get("shipping_charges")
    total_amount = invoice.get("total_amount")
    line_items = invoice.get("line_items") or []

    # --- MATH CHECK 1: subtotal + tax + shipping - discount ≈ total_amount
    # This is the core "does the grand total actually add up" check.
    # Missing discount/shipping are treated as 0 rather than skipping
    # the whole check, since most invoices simply don't have them.
    if _is_number(subtotal) and _is_number(tax_amount) and _is_number(total_amount):
        discount_value = discount if _is_number(discount) else 0
        shipping_value = shipping_charges if _is_number(shipping_charges) else 0
        expected_total = subtotal + tax_amount + shipping_value - discount_value

        if not _approx_equal(expected_total, total_amount):
            errors.append(
                f"subtotal + tax + shipping - discount = {expected_total:.2f}, "
                f"but total_amount is {total_amount:.2f}"
            )

    # --- MATH CHECK 2: cgst + sgst + igst ≈ tax_amount
    # Only runs if at least one GST component is present - an invoice
    # with no GST breakdown at all (e.g. a flat "tax_amount" only) isn't
    # wrong, it just doesn't give us anything to cross-check.
    gst_components_present = any(_is_number(v) for v in (cgst, sgst, igst))
    if gst_components_present and _is_number(tax_amount):
        gst_sum = sum(v for v in (cgst, sgst, igst) if _is_number(v))
        if not _approx_equal(gst_sum, tax_amount):
            errors.append(
                f"cgst + sgst + igst = {gst_sum:.2f}, "
                f"but tax_amount is {tax_amount:.2f}"
            )

    # --- MATH CHECK 3: sum of line_items' line_total ≈ subtotal
    # Only trustworthy if EVERY line item has a numeric line_total - a
    # partial sum (missing some items) would be misleadingly low and
    # could raise a false alarm, so we require full data before checking.
    if line_items and all(_is_number(li.get("line_total")) for li in line_items):
        if _is_number(subtotal):
            line_items_sum = sum(li.get("line_total") for li in line_items)
            if not _approx_equal(line_items_sum, subtotal):
                errors.append(
                    f"line items sum to {line_items_sum:.2f}, "
                    f"but subtotal is {subtotal:.2f}"
                )

    # --- MATH CHECK 4: each line item's quantity * unit_price ≈ line_total
    # --- MATH CHECK 5 (folded in below): no negative quantity/unit_price/line_total
    for index, item in enumerate(line_items, start=1):
        description = item.get("description") or f"item {index}"
        quantity = item.get("quantity")
        unit_price = item.get("unit_price")
        line_total = item.get("line_total")

        if _is_number(quantity) and _is_number(unit_price) and _is_number(line_total):
            expected_line_total = quantity * unit_price
            if not _approx_equal(expected_line_total, line_total):
                errors.append(
                    f"line item '{description}': quantity * unit_price = "
                    f"{expected_line_total:.2f}, but line_total is {line_total:.2f}"
                )

        for field_name, value in (
            ("quantity", quantity),
            ("unit_price", unit_price),
            ("line_total", line_total),
        ):
            if _is_number(value) and value < 0:
                errors.append(
                    f"line item '{description}' has a negative {field_name} ({value})"
                )

    if _is_number(total_amount) and total_amount < 0:
        errors.append(f"total_amount is negative ({total_amount})")

    # --- FORMAT CHECK: GSTIN shape
    # Missing GST is a completeness concern (see missing_information from
    # the AI), not a format problem - so we only warn when a GST value
    # IS present but doesn't look like a real GSTIN.
    for label in ("vendor_gst", "customer_gst"):
        value = invoice.get(label)
        if value and isinstance(value, str) and not GSTIN_REGEX.match(value.strip().upper()):
            warnings.append(f"{label} '{value}' does not look like a valid GSTIN")

    # --- FORMAT CHECK: dates parse, and due_date is not before invoice_date
    raw_invoice_date = invoice.get("invoice_date")
    raw_due_date = invoice.get("due_date")
    invoice_date = _parse_date(raw_invoice_date)
    due_date = _parse_date(raw_due_date)

    if raw_invoice_date and invoice_date is None:
        warnings.append(f"invoice_date '{raw_invoice_date}' could not be parsed as a date")
    if raw_due_date and due_date is None:
        warnings.append(f"due_date '{raw_due_date}' could not be parsed as a date")
    if invoice_date and due_date and due_date < invoice_date:
        warnings.append(f"due_date ({due_date}) is earlier than invoice_date ({invoice_date})")

    # --- SANITY CHECK: unusually high amount
    if _is_number(total_amount) and total_amount > HIGH_AMOUNT_THRESHOLD:
        warnings.append(
            f"total_amount ({total_amount:.2f}) is unusually high, review recommended"
        )

    # --- SANITY CHECK: the AI itself wasn't confident this is an invoice
    is_invoice = invoice.get("is_invoice")
    if is_invoice is False:
        warnings.append("document was not classified as an invoice")

    # --- Confidence scoring -----------------------------------------------
    # Start from the AI's own self-reported confidence, then dock points
    # for every problem OUR independent checks found. This is what makes
    # final_confidence more trustworthy than extraction_confidence alone:
    # it blends the model's opinion with objective, reproducible evidence.
    base_confidence = invoice.get("extraction_confidence")
    if not _is_number(base_confidence):
        base_confidence = 0.0

    final_confidence = (
        base_confidence
        - (len(errors) * ERROR_PENALTY)
        - (len(warnings) * WARNING_PENALTY)
    )
    final_confidence = max(0.0, min(1.0, final_confidence))

    validation_passed = len(errors) == 0
    needs_review = bool(errors) or final_confidence < REVIEW_THRESHOLD or is_invoice is False

    # Note: invoice["anomalies"] (set by ai_extractor.py) is left exactly
    # as-is here. That's the AI's own opinion of what looks wrong; these
    # validation_* fields are our separate, deterministic opinion. Both
    # are kept so downstream code (and a human reviewer) can see both.
    invoice["validation_passed"] = validation_passed
    invoice["validation_errors"] = errors
    invoice["validation_warnings"] = warnings
    invoice["needs_review"] = needs_review
    invoice["final_confidence"] = round(final_confidence, 3)

    return invoice


def validate_all(invoices):
    """Run validate_invoice() on every invoice and print a summary line each."""
    results = []

    for invoice in invoices:
        validated = validate_invoice(invoice)
        results.append(validated)

        issue_count = len(validated["validation_errors"]) + len(validated["validation_warnings"])
        print(
            f"{validated.get('filename')}: "
            f"passed={validated['validation_passed']}, "
            f"needs_review={validated['needs_review']}, "
            f"final_confidence={validated['final_confidence']}, "
            f"issues={issue_count}"
        )

    return results


def print_validation_details(invoices):
    """Print every validation_error and validation_warning for each invoice."""
    for invoice in invoices:
        print(invoice.get("filename"))

        errors = invoice.get("validation_errors") or []
        if errors:
            for error in errors:
                print(f"  ERROR: {error}")
        else:
            print("  no errors")

        warnings = invoice.get("validation_warnings") or []
        if warnings:
            for warning in warnings:
                print(f"  WARNING: {warning}")
        else:
            print("  no warnings")


if __name__ == "__main__":
    from ai_extractor import extract_all
    from gmail_watcher import watch_inbox
    from pdf_reader import process_all

    emails = watch_inbox()
    processed_pdfs = process_all(emails)
    invoices = extract_all(processed_pdfs)

    if not invoices:
        print("No invoices to validate.")
    else:
        validate_all(invoices)
        print_validation_details(invoices)
