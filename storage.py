"""
storage.py

Future job:
Handle persistence of processed invoices. Upload the original PDF file
to Google Drive, generate a shareable link for it, and create a
corresponding record in Airtable (containing the structured invoice
data plus the Drive share link) so processed invoices are stored and
easy to browse.

Current implementation:
Uploads each invoice's PDF to a Google Drive folder, checks Airtable for
a duplicate invoice number, creates the Airtable record (base "Invoice
Python", table "Invoices"), and - ONLY if that save succeeds - labels
the source Gmail email "invoice-processed" so it's never re-processed.
"""

import io
import json
from email.utils import parsedate_to_datetime

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from pyairtable import Api
from pyairtable.formulas import match

import os

# Reusing validator.py's date parser (rather than writing a second one
# here) since it already knows how to handle every date format we've
# seen the AI return (ISO, dd-mm-yyyy, "04-Sep-2025", "12/01/26", etc.).
from validator import _parse_date as validator_parse_date
from retry_utils import retry

from config import AIRTABLE_API_KEY, AIRTABLE_BASE_ID, GOOGLE_DRIVE_FOLDER_ID
from logger import get_logger

log = get_logger(__name__)

# --- Configuration constants -------------------------------------------------

CREDENTIALS_FILE = "credentials.json"
TOKEN_FILE = "token.json"

# gmail_watcher.py only ever requested "gmail.modify". This module ALSO
# needs Drive access, so we request the two scopes TOGETHER here. Google
# grants scopes per-token, based on what was actually approved on the
# consent screen at login time - it does not "add" a scope to an
# existing token later just because some other script asks for it.
#
# IMPORTANT: if you already have a token.json from running
# gmail_watcher.py before this file existed, it was authorized with
# gmail.modify ONLY. Delete token.json once and re-run any script that
# authenticates (this one or gmail_watcher.py) - the next browser login
# will ask you to approve BOTH permissions, and the resulting token.json
# will work for every module from then on.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/drive.file",
]

# Table name inside the Airtable base. The base itself ("Invoice Python")
# is identified by AIRTABLE_BASE_ID from config.py, not by this name -
# the name is just how you'd find it by eye in the Airtable UI.
AIRTABLE_TABLE_NAME = "Invoices"

# Gmail label applied to an email once it has been successfully saved.
# search_invoice_emails() in gmail_watcher.py excludes this label from
# its query, which is what actually prevents re-processing.
PROCESSED_LABEL_NAME = "invoice-processed"

# --- Airtable client -----------------------------------------------------------

_airtable_api = Api(AIRTABLE_API_KEY)
invoices_table = _airtable_api.table(AIRTABLE_BASE_ID, AIRTABLE_TABLE_NAME)


# --- Google auth (Drive) --------------------------------------------------------

# Cached so we only run the OAuth/token-loading logic once per program
# run, even though upload_pdf_to_drive() may be called once per invoice.
_drive_service = None


def get_drive_service():
    """
    Authenticate with Google and return a Drive API service object.
    Same OAuth pattern as gmail_watcher.get_gmail_service() (reuse a
    saved token.json if we have one, refresh it if it's just expired,
    otherwise run the interactive browser login) - see the SCOPES
    comment above for why this needs its own combined scope list.
    """
    global _drive_service
    if _drive_service is not None:
        return _drive_service

    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)

        with open(TOKEN_FILE, "w") as token_file:
            token_file.write(creds.to_json())

    _drive_service = build("drive", "v3", credentials=creds)
    return _drive_service


@retry(max_attempts=3)
def upload_pdf_to_drive(pdf_bytes, filename):
    """
    Upload a PDF (raw bytes) to the configured Google Drive folder, make
    it viewable by anyone with the link, and return that link.

    Wrapped in @retry since this is a live call to the Drive API - a
    dropped connection shouldn't fail an otherwise-good invoice.
    """
    service = get_drive_service()

    file_metadata = {
        "name": filename,
        "parents": [GOOGLE_DRIVE_FOLDER_ID],
    }
    # Upload straight from an in-memory buffer - no temp file needed.
    media = MediaIoBaseUpload(
        io.BytesIO(pdf_bytes), mimetype="application/pdf", resumable=False
    )

    uploaded_file = (
        service.files()
        .create(body=file_metadata, media_body=media, fields="id, webViewLink")
        .execute()
    )

    # By default a newly uploaded file is only visible to us. Adding an
    # "anyone with the link, read-only" permission is what makes the
    # webViewLink actually openable by whoever looks at the Airtable
    # record later.
    #
    # SECURITY TRADEOFF: "anyone with the link" means exactly that -
    # ANYONE who obtains this URL (not just people you intended to share
    # it with) can view the PDF, with no login required. There's no
    # audit trail of who actually opened it, and the link doesn't
    # expire. That's an acceptable tradeoff for this project/demo, where
    # the goal is simple, frictionless sharing of invoice PDFs. For
    # genuinely sensitive invoice data in a real deployment, prefer
    # restricting access to specific users/Google Workspace domains
    # (role="reader", type="user"/"domain" instead of "anyone"), or
    # generating short-lived signed URLs instead of a permanent public
    # link. Not changed here - just documenting the tradeoff.
    service.permissions().create(
        fileId=uploaded_file["id"],
        body={"type": "anyone", "role": "reader"},
    ).execute()

    return uploaded_file["webViewLink"]


# --- Duplicate check --------------------------------------------------------


def is_duplicate(invoice_number):
    """
    Return True if an Airtable record with this exact "Invoice Number"
    already exists. An invoice with no number at all can't be matched
    against anything, so we treat that case as "not a duplicate" rather
    than guessing.
    """
    if not invoice_number:
        return False

    # match() builds a safe Airtable formula string (handles quoting for
    # us) - avoids hand-building formula text that could break on
    # invoice numbers containing quotes or special characters.
    formula = match({"Invoice Number": invoice_number})
    existing_records = invoices_table.all(formula=formula, max_records=1)
    return len(existing_records) > 0


# --- Saving to Airtable --------------------------------------------------------


def _parse_email_date(raw_date_header):
    """
    Convert a raw email "Date" header (e.g. "Wed, 2 Jul 2026 10:15:00
    +0530") into a "YYYY-MM-DD" string. Airtable's "Received Date" field
    is a plain Date column (no time component) - sending a full
    timestamp gets rejected with INVALID_VALUE_FOR_COLUMN, so we keep
    only the date portion via .date().isoformat(). Returns None if the
    header is missing or unparseable.
    """
    if not raw_date_header:
        return None
    try:
        return parsedate_to_datetime(raw_date_header).date().isoformat()
    except (TypeError, ValueError):
        return None


def _normalize_invoice_date(raw_date_value):
    """
    Convert an AI-extracted date string (e.g. "04-Sep-2025", "12/01/26")
    into a "YYYY-MM-DD" string Airtable's Date fields accept. Reuses
    validator.py's own date parser, since it already handles every
    format we've seen these fields come back as - no point duplicating
    that logic here. Returns None (so the field gets omitted rather than
    sent as a bad value) if the date can't be parsed.
    """
    parsed_date = validator_parse_date(raw_date_value)
    if parsed_date is None:
        return None
    return parsed_date.isoformat()


@retry(max_attempts=3)
def save_invoice(invoice, pdf_url, is_dup):
    """
    Map a validated invoice dict onto the exact Airtable field names and
    create one record. Fields whose value is None/empty are left out of
    the request entirely, so Airtable just shows them as blank rather
    than us sending an explicit null.

    Wrapped in @retry since this is a live call to the Airtable API - a
    dropped connection shouldn't fail an otherwise-good invoice.
    """
    fields = {}

    def add(field_name, value):
        # Note: 0 and 0.0 are valid amounts (e.g. no discount), so we
        # only skip actual None/empty-string - never "falsy" values.
        if value is not None and value != "":
            fields[field_name] = value

    add("Vendor", invoice.get("vendor_name"))
    add("Invoice Number", invoice.get("invoice_number"))
    add("Invoice Date", _normalize_invoice_date(invoice.get("invoice_date")))
    add("Due Date", _normalize_invoice_date(invoice.get("due_date")))
    add("Vendor GST", invoice.get("vendor_gst"))
    add("Customer", invoice.get("customer_name"))
    add("Category", invoice.get("invoice_category"))
    add("Subtotal", invoice.get("subtotal"))
    add("CGST", invoice.get("cgst"))
    add("SGST", invoice.get("sgst"))
    add("IGST", invoice.get("igst"))
    add("Discount", invoice.get("discount"))
    add("Shipping", invoice.get("shipping_charges"))
    add("Grand Total", invoice.get("total_amount"))
    add("Currency", invoice.get("currency"))
    add("Payment Status", invoice.get("payment_status"))
    add("Confidence Score", invoice.get("final_confidence"))
    add("Summary One Line", invoice.get("summary_one_line"))
    add("Summary Medium", invoice.get("summary_medium"))
    add("Summary Detailed", invoice.get("summary_detailed"))
    add("PDF URL", pdf_url)
    add("Email Subject", invoice.get("subject"))
    add("Sender Email", invoice.get("sender"))
    add("Received Date", _parse_email_date(invoice.get("date")))

    # These three always have a definite value (never "missing"), so
    # they're set directly instead of going through add()'s skip-if-empty
    # logic - an unset checkbox/select would just be misleading here.
    fields["Needs Review"] = bool(invoice.get("needs_review"))
    fields["Duplicate Status"] = "Duplicate" if is_dup else "Unique"
    fields["Invoice JSON"] = json.dumps(invoice, indent=2)
    fields["Validation Errors"] = "\n".join(invoice.get("validation_errors") or [])

    # "Invoice ID" and "Processing Timestamp" are Airtable-generated
    # (autonumber / created-time) - we never write to them.
    return invoices_table.create(fields)


# --- Labeling the source email -------------------------------------------------

_processed_label_id = None


def _get_or_create_label_id(service, label_name):
    """Find the Gmail label's id by name, creating the label if needed."""
    global _processed_label_id
    if _processed_label_id is not None:
        return _processed_label_id

    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    for label in labels:
        if label["name"] == label_name:
            _processed_label_id = label["id"]
            return _processed_label_id

    created_label = (
        service.users()
        .labels()
        .create(
            userId="me",
            body={
                "name": label_name,
                "labelListVisibility": "labelShow",
                "messageListVisibility": "show",
            },
        )
        .execute()
    )
    _processed_label_id = created_label["id"]
    return _processed_label_id


def mark_email_processed(service, message_id):
    """Add the "invoice-processed" label to an email, creating it first if needed."""
    label_id = _get_or_create_label_id(service, PROCESSED_LABEL_NAME)
    service.users().messages().modify(
        userId="me", id=message_id, body={"addLabelIds": [label_id]}
    ).execute()


# --- Orchestration -------------------------------------------------------------


def store_all(validated_invoices, pdf_bytes_lookup, gmail_service):
    """
    For each validated invoice: upload its PDF to Drive, check for a
    duplicate invoice number, save the Airtable record, and - only if
    that save succeeded - label the source email as processed.

    pdf_bytes_lookup should be a dict of {filename: raw_pdf_bytes},
    built from the same attachments pdf_reader.py processed earlier.

    Each invoice is handled in its own try/except so one bad invoice
    (a failed upload, a missing field, an Airtable hiccup) can't take
    down the rest of the batch. A failed invoice is simply left
    unlabeled, so gmail_watcher.py will pick it up again next run.
    """
    results = []

    for invoice in validated_invoices:
        filename = invoice.get("filename")

        try:
            pdf_bytes = pdf_bytes_lookup.get(filename)
            if pdf_bytes is None:
                raise ValueError(f"no PDF bytes provided for '{filename}'")

            pdf_url = upload_pdf_to_drive(pdf_bytes, filename)
            duplicate = is_duplicate(invoice.get("invoice_number"))
            save_invoice(invoice, pdf_url, duplicate)

            # Labeling happens LAST, and only after the line above
            # completed without raising - see the explanation after
            # this file for why that order matters.
            mark_email_processed(gmail_service, invoice.get("message_id"))

            log.info(
                f"Saved invoice {filename} "
                f"(duplicate={'yes' if duplicate else 'no'}, "
                f"needs_review={invoice.get('needs_review')})"
            )
            results.append({"filename": filename, "saved": True, "duplicate": duplicate})

        except Exception as error:
            log.error(f"Failed to save {filename}: {error}")
            results.append(
                {"filename": filename, "saved": False, "duplicate": False, "error": str(error)}
            )

    return results
