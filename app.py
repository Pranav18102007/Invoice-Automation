"""
app.py

Future job:
Provide a small Flask-based web interface so processed invoices can be
viewed in a browser (e.g. a list/table of invoices pulled from
storage.py's Airtable records, with links to the original PDFs on
Google Drive). Separate from main.py's background processing
pipeline - this is the human-facing view layer.

Current implementation:
A dashboard page ("/") that reads every record out of the Airtable
"Invoices" table, computes summary statistics (total spend, GST,
review/duplicate counts, average confidence, spend by category), and
renders them via templates/invoices.html. A "Run Pipeline" button
("/run") kicks off main.run_pipeline() in a background thread so the
page stays responsive while it works. Each invoice row links to
"/invoice/<record_id>", a detail page showing every field for that one
invoice, including its parsed line items.
"""

import json
import threading

from flask import Flask, flash, redirect, render_template, url_for

from pyairtable import Api

from config import AIRTABLE_API_KEY, AIRTABLE_BASE_ID, FLASK_DEBUG, FLASK_SECRET_KEY
from main import run_pipeline

# --- Configuration constants -------------------------------------------------

# Same table storage.py writes to - kept as its own constant here (rather
# than importing storage.py) so this file only pulls in what it actually
# needs: Airtable read access. storage.py additionally sets up Gmail and
# Drive auth, which this dashboard has no reason to touch.
AIRTABLE_TABLE_NAME = "Invoices"

# --- Flask app + Airtable client ---------------------------------------------

# Flask(__name__) creates the web application object. Passing __name__
# lets Flask figure out where this file lives, so it knows where to look
# for the "templates/" and "static/" folders alongside it.
app = Flask(__name__)

# flash() (used by the "Run Pipeline" button below) stores its message
# in a signed cookie between requests, and signing requires a secret
# key. This now comes from config.py (which reads it from .env's
# FLASK_SECRET_KEY) instead of being a fixed string in this file -
# anyone who could read this source code would otherwise be able to
# forge/tamper with session cookies for any deployment using it.
app.secret_key = FLASK_SECRET_KEY

# Built once at startup and reused for every request - credentials come
# from config.py (which loaded them from .env), never hardcoded here.
_airtable_api = Api(AIRTABLE_API_KEY)
invoices_table = _airtable_api.table(AIRTABLE_BASE_ID, AIRTABLE_TABLE_NAME)

# --- Background pipeline run state --------------------------------------------
#
# A "thread" is a separate line of execution running inside the same
# Python process, alongside the main one that's handling web requests.
# We run the (slow - OpenAI calls, Drive uploads, Airtable writes) full
# pipeline in a background thread so the web request that triggered it
# can return immediately, instead of the browser sitting there frozen,
# waiting, for however long the whole pipeline takes to finish.
#
# pipeline_running is a flag shared between requests: the "/run" route
# checks/sets it, and the background thread clears it when done.
# Because multiple requests could theoretically check/set this flag at
# the exact same instant, we guard every read-and-write of it with a
# Lock - only one thread can hold the lock at a time, so "check if a
# run is in progress, then start one" happens as one atomic step
# instead of two threads both seeing "not running" and starting a
# double run.
#
# NOTE: this is a deliberately simple stand-in. A real production
# system would hand this work off to a proper task queue (e.g. Celery
# with Redis) that tracks job status durably and can retry/scale across
# multiple processes or machines. A plain background thread like this
# does not survive the Flask process restarting (debug=True's
# auto-reloader included) - if the app restarts mid-run, that in-memory
# "it's running" state is simply lost.
pipeline_lock = threading.Lock()
pipeline_running = False


# --- Small formatting/number helpers -----------------------------------------


def _to_number(value):
    """Treat anything that isn't already a real number as 0, so sums never crash
    on a field that's missing, blank, or unexpectedly a string."""
    return value if isinstance(value, (int, float)) else 0


def _format_currency(amount):
    """
    Format a number as a rupee amount with a ₹ prefix and thousands
    separators, e.g. 1234567 -> "₹1,234,567". This uses standard
    (Western) comma grouping rather than true Indian lakh/crore
    grouping - simple and readable, without over-engineering a rarely-
    needed formatting rule.
    """
    return f"₹{amount:,.0f}"


# --- Computing the dashboard's stats from raw Airtable records --------------


def _compute_stats(records):
    """
    Take the raw list of Airtable records (as returned by table.all())
    and boil them down into the numbers the dashboard displays. Every
    field is read with .get() and run through _to_number() where it's
    used in a sum, so a record with a missing/blank field just
    contributes 0 instead of crashing the whole page.
    """
    all_fields = [record.get("fields", {}) for record in records]
    total_invoices = len(all_fields)

    total_spend = sum(_to_number(fields.get("Grand Total")) for fields in all_fields)

    total_gst = sum(
        _to_number(fields.get("CGST"))
        + _to_number(fields.get("SGST"))
        + _to_number(fields.get("IGST"))
        for fields in all_fields
    )

    needs_review_count = sum(1 for fields in all_fields if fields.get("Needs Review"))
    needs_review_rate = (
        round(needs_review_count / total_invoices * 100, 1) if total_invoices else 0
    )

    duplicate_count = sum(
        1 for fields in all_fields if fields.get("Duplicate Status") == "Duplicate"
    )

    confidence_scores = [
        fields.get("Confidence Score")
        for fields in all_fields
        if isinstance(fields.get("Confidence Score"), (int, float))
    ]
    avg_confidence = (
        round(sum(confidence_scores) / len(confidence_scores), 2)
        if confidence_scores
        else 0
    )

    # Spend by category: add up "Grand Total" per category, then figure
    # out each category's size relative to the BIGGEST category (as a
    # percentage) - that percentage becomes a CSS bar's width in the
    # template, giving us a simple bar chart with no JS charting library.
    category_totals = {}
    for fields in all_fields:
        category = fields.get("Category") or "Uncategorized"
        category_totals[category] = category_totals.get(
            category, 0
        ) + _to_number(fields.get("Grand Total"))

    sorted_categories = sorted(
        category_totals.items(), key=lambda item: item[1], reverse=True
    )
    max_category_total = sorted_categories[0][1] if sorted_categories else 0

    spend_by_category = [
        {
            "category": category,
            "amount_formatted": _format_currency(amount),
            "percent": round((amount / max_category_total) * 100, 1)
            if max_category_total
            else 0,
        }
        for category, amount in sorted_categories
    ]

    return {
        "total_invoices": total_invoices,
        "total_spend_formatted": _format_currency(total_spend),
        "total_gst_formatted": _format_currency(total_gst),
        "needs_review_count": needs_review_count,
        "needs_review_rate": needs_review_rate,
        "duplicate_count": duplicate_count,
        "avg_confidence": avg_confidence,
        "spend_by_category": spend_by_category,
    }


def _build_invoice_rows(records):
    """Turn raw Airtable records into the simple per-row dicts the table needs."""
    rows = []

    for record in records:
        fields = record.get("fields", {})
        confidence = fields.get("Confidence Score")

        rows.append(
            {
                # Airtable's own record id (e.g. "recXXXXXXXXXXXXXX") -
                # this is what /invoice/<record_id> uses to look this
                # exact row back up, so the detail page link below can
                # find its way back to the right record.
                "id": record.get("id"),
                "vendor": fields.get("Vendor") or "—",
                "invoice_number": fields.get("Invoice Number") or "—",
                "grand_total": _format_currency(_to_number(fields.get("Grand Total"))),
                "category": fields.get("Category") or "Uncategorized",
                "confidence": round(confidence, 2)
                if isinstance(confidence, (int, float))
                else None,
                "needs_review": bool(fields.get("Needs Review")),
                "pdf_url": fields.get("PDF URL"),
            }
        )

    return rows


def _build_invoice_detail(record):
    """
    Turn ONE raw Airtable record into everything invoice_detail.html
    needs to display: every extracted field, formatted for reading, plus
    the invoice's line items (recovered by parsing the "Invoice JSON"
    field storage.py saved back when this invoice was first processed).
    """
    fields = record.get("fields", {})

    # "Invoice JSON" holds the COMPLETE invoice dict as a JSON string
    # (see storage.py's save_invoice) - line items aren't their own
    # Airtable column, so this is the only place they still exist.
    # json.loads can fail if the field is empty or was somehow saved as
    # something unparseable - in that case we just show no line items
    # instead of crashing the whole detail page.
    line_items = []
    raw_json = fields.get("Invoice JSON")
    if raw_json:
        try:
            parsed_invoice = json.loads(raw_json)
            line_items = parsed_invoice.get("line_items") or []
        except (json.JSONDecodeError, TypeError):
            line_items = []

    # "Validation Errors" was saved as one newline-joined string - split
    # it back into a list of individual messages for display, dropping
    # any stray blank lines.
    raw_validation_errors = fields.get("Validation Errors") or ""
    validation_errors = [
        line for line in raw_validation_errors.split("\n") if line.strip()
    ]

    confidence = fields.get("Confidence Score")

    return {
        "vendor": fields.get("Vendor") or "—",
        "invoice_number": fields.get("Invoice Number") or "—",
        "invoice_date": fields.get("Invoice Date") or "—",
        "due_date": fields.get("Due Date") or "—",
        "vendor_gst": fields.get("Vendor GST") or "—",
        "customer": fields.get("Customer") or "—",
        "category": fields.get("Category") or "Uncategorized",
        "subtotal": _format_currency(_to_number(fields.get("Subtotal"))),
        "cgst": _format_currency(_to_number(fields.get("CGST"))),
        "sgst": _format_currency(_to_number(fields.get("SGST"))),
        "igst": _format_currency(_to_number(fields.get("IGST"))),
        "discount": _format_currency(_to_number(fields.get("Discount"))),
        "shipping": _format_currency(_to_number(fields.get("Shipping"))),
        "grand_total": _format_currency(_to_number(fields.get("Grand Total"))),
        "currency": fields.get("Currency") or "—",
        "confidence": round(confidence, 2)
        if isinstance(confidence, (int, float))
        else None,
        "needs_review": bool(fields.get("Needs Review")),
        "duplicate_status": fields.get("Duplicate Status") or "—",
        "summary_one_line": fields.get("Summary One Line") or "—",
        "summary_medium": fields.get("Summary Medium") or "—",
        "summary_detailed": fields.get("Summary Detailed") or "—",
        "validation_errors": validation_errors,
        "pdf_url": fields.get("PDF URL"),
        "line_items": line_items,
    }


# --- Routes --------------------------------------------------------------------
#
# A "route" is just a mapping from a URL path to a Python function
# (a "view"). @app.route("/") means "when a browser requests the site's
# root URL, run the function defined right below this decorator."


@app.route("/")
def index():
    """
    The dashboard's home page. Fetches every invoice record from
    Airtable, computes the summary stats and per-invoice table rows,
    and hands both to the HTML template.
    """
    records = invoices_table.all()
    stats = _compute_stats(records)
    invoices = _build_invoice_rows(records)

    # render_template() loads templates/invoices.html and fills in its
    # {{ ... }} and {% ... %} placeholders using the keyword arguments
    # given here. "stats=stats" makes a variable called `stats` (with
    # everything in that dict) available inside the template - this is
    # the entire mechanism by which Python data "reaches" the HTML page.
    return render_template(
        "invoices.html",
        stats=stats,
        invoices=invoices,
        pipeline_running=pipeline_running,
    )


def _run_pipeline_in_background():
    """
    The actual function that runs inside the background thread. Wrapped
    in try/finally so that no matter HOW run_pipeline() finishes -
    completes normally, or raises an error partway through - we always
    flip pipeline_running back to False afterward. Without the
    "finally", a crashed run would leave the flag stuck on True forever,
    and the "Run Pipeline" button would refuse to work again until the
    whole app was restarted.
    """
    global pipeline_running
    try:
        run_pipeline()
    finally:
        with pipeline_lock:
            pipeline_running = False


@app.route("/run", methods=["POST"])
def run_pipeline_route():
    """
    Handle the "Run Pipeline" button. If a run is already in progress,
    redirect back with a message instead of starting a second one. If
    not, mark a run as in-progress, start it on a background thread, and
    redirect back to the dashboard IMMEDIATELY - we don't wait for
    run_pipeline() to finish, since that could take anywhere from
    seconds to minutes depending on how many invoices there are.
    """
    global pipeline_running

    # Checking pipeline_running and then setting it to True has to
    # happen as ONE uninterruptible step - this "with" block holds the
    # lock for both, so two browser tabs clicking the button at nearly
    # the same instant can't both see "not running" and both start a
    # pipeline run.
    with pipeline_lock:
        if pipeline_running:
            flash("Pipeline is already running - please wait for it to finish.")
            return redirect(url_for("index"))
        pipeline_running = True

    # daemon=True means this thread won't stop Python from exiting on
    # its own (e.g. if you Ctrl+C the dev server) - it just gets
    # abandoned along with the rest of the process rather than blocking
    # shutdown.
    thread = threading.Thread(target=_run_pipeline_in_background, daemon=True)
    thread.start()

    flash("Pipeline started - this runs in the background, refresh in a moment.")
    return redirect(url_for("index"))


@app.route("/invoice/<record_id>")
def invoice_detail(record_id):
    """
    Show every field for ONE invoice, looked up by its Airtable record
    id (the same id _build_invoice_rows tucked into each dashboard row).
    invoices_table.get() raises an error if the id doesn't exist or is
    malformed - we catch that broadly and treat it the same as "not
    found," so a bad/old link shows a friendly message instead of a
    crash page.
    """
    try:
        record = invoices_table.get(record_id)
    except Exception:
        record = None

    if record is None:
        return render_template("invoice_detail.html", found=False)

    invoice = _build_invoice_detail(record)
    return render_template("invoice_detail.html", found=True, invoice=invoice)


if __name__ == "__main__":
    # debug mode is now driven by FLASK_DEBUG from .env, not hardcoded -
    # this reads as a plain string (env vars are always strings), so we
    # explicitly check it against the usual "truthy" spellings rather
    # than relying on Python's normal truthiness (which would treat the
    # STRING "false" as True, since any non-empty string is truthy).
    # debug=True gives auto-reload on code changes and detailed
    # in-browser error pages - genuinely useful locally, but it MUST be
    # off (FLASK_DEBUG=false) anywhere else this app might run, since
    # debug mode can leak source code, environment variables, and even
    # allow arbitrary code execution through its interactive debugger
    # if an error page is ever reachable by someone other than you.
    debug_mode = FLASK_DEBUG.strip().lower() in ("true", "1", "yes")
    app.run(debug=debug_mode, host="127.0.0.1", port=5000)
