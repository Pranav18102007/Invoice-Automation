"""
ai_extractor.py

Future job:
Take the raw invoice text (from pdf_reader.py) and send it to an OpenAI
model with a prompt asking it to pull out structured invoice fields
(e.g. vendor name, invoice number, date, line items, total amount).
Parse the model's response into a structured JSON object that the rest
of the app (validator.py, storage.py) can work with.

Current implementation:
Sends each processed PDF (from pdf_reader.process_all) to an OpenAI
model - as plain text if it was digital, or as page images if it needed
the vision fallback - and uses OpenAI's Structured Outputs feature so
the model is forced to return JSON matching our exact invoice schema.
"""

import base64
import json

from openai import OpenAI

from config import OPENAI_API_KEY
from retry_utils import retry

# --- Configuration constants -------------------------------------------------

# gpt-4o-mini is cheap and vision-capable (it can read page images, not
# just text), which is why we can use the SAME model for both "text"
# mode and "vision" mode documents. Kept as a constant so it's a
# one-line change to upgrade later (e.g. to "gpt-4o").
MODEL = "gpt-4.1-mini"

# One client, reused for every request. It reads OPENAI_API_KEY from
# config.py, which in turn loaded it from your local .env file - the
# key itself never appears anywhere in this source code.
client = OpenAI(api_key=OPENAI_API_KEY)


# --- Fixed category list (used inside the schema below) ---------------------

INVOICE_CATEGORIES = [
    "Office Supplies", "Travel", "Hotel", "Software", "Subscription",
    "Consulting", "Legal", "Marketing", "Food", "Electronics",
    "Manufacturing", "Medical", "Construction", "Fuel", "Vehicle",
    "Freight", "Utilities", "Others",
]


# --- JSON schema the model's response MUST match -----------------------------
#
# This is passed to OpenAI as "Structured Outputs". Unlike a normal
# prompt request (where the model might return prose, markdown, or
# slightly-off JSON), Structured Outputs makes the API layer itself
# enforce the shape of the response - it will not return anything that
# doesn't validate against this schema. See the explanation after the
# code for how "strict" mode changes what we're allowed to write here.

INVOICE_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "is_invoice": {
            "type": "boolean",
            "description": "True only if this document is genuinely an invoice.",
        },
        "invoice_confidence": {
            "type": "number",
            "description": "0-1 confidence that this document is an invoice.",
        },
        "vendor_name": {"type": ["string", "null"]},
        "invoice_number": {"type": ["string", "null"]},
        "invoice_date": {"type": ["string", "null"]},
        "due_date": {"type": ["string", "null"]},
        "vendor_gst": {"type": ["string", "null"]},
        "customer_name": {"type": ["string", "null"]},
        "customer_gst": {"type": ["string", "null"]},
        "address": {"type": ["string", "null"]},
        "currency": {"type": ["string", "null"]},
        "subtotal": {"type": ["number", "null"]},
        "tax_amount": {"type": ["number", "null"]},
        "cgst": {"type": ["number", "null"]},
        "sgst": {"type": ["number", "null"]},
        "igst": {"type": ["number", "null"]},
        "discount": {"type": ["number", "null"]},
        "shipping_charges": {"type": ["number", "null"]},
        "total_amount": {"type": ["number", "null"]},
        "payment_method": {"type": ["string", "null"]},
        "purchase_order_number": {"type": ["string", "null"]},
        "payment_status": {"type": ["string", "null"]},
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "description": {"type": ["string", "null"]},
                    "quantity": {"type": ["number", "null"]},
                    "unit_price": {"type": ["number", "null"]},
                    "line_total": {"type": ["number", "null"]},
                },
                "required": ["description", "quantity", "unit_price", "line_total"],
            },
        },
        "total_item_count": {"type": ["integer", "null"]},
        "invoice_category": {
            "type": ["string", "null"],
            "enum": INVOICE_CATEGORIES + [None],
        },
        "vendor_category": {
            "type": ["string", "null"],
            "description": "Short free-text description of the vendor's business type.",
        },
        "summary_one_line": {"type": ["string", "null"]},
        "summary_medium": {"type": ["string", "null"]},
        "summary_detailed": {"type": ["string", "null"]},
        "anomalies": {
            "type": "array",
            "items": {"type": "string"},
            "description": "e.g. missing GST, unusually high amount, negative "
                            "quantity, missing date, invalid GST format, "
                            "suspicious totals, tax mismatch.",
        },
        "missing_information": {
            "type": "array",
            "items": {"type": "string"},
        },
        "extraction_confidence": {
            "type": "number",
            "description": "0-1 confidence in the overall extraction quality.",
        },
    },
    "required": [
        "is_invoice", "invoice_confidence", "vendor_name", "invoice_number",
        "invoice_date", "due_date", "vendor_gst", "customer_name", "customer_gst",
        "address", "currency", "subtotal", "tax_amount", "cgst", "sgst", "igst",
        "discount", "shipping_charges", "total_amount", "payment_method",
        "purchase_order_number", "payment_status", "line_items", "total_item_count",
        "invoice_category", "vendor_category", "summary_one_line", "summary_medium",
        "summary_detailed", "anomalies", "missing_information",
        "extraction_confidence",
    ],
}

RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "invoice_extraction",
        "strict": True,
        "schema": INVOICE_JSON_SCHEMA,
    },
}


# --- System prompt: how the model should read and map fields ----------------

SYSTEM_PROMPT = f"""You are an expert at reading invoices, bills, and
receipts from many countries and formats (including Indian GST invoices)
and extracting them into a fixed structured format.

First decide whether the document is genuinely an invoice/bill at all
(set is_invoice and invoice_confidence accordingly). It might instead be
a purchase order, a delivery note, a random letter, or an unrelated PDF -
in that case set is_invoice to false, still fill in whatever fields you
can, and leave the rest null.

Real invoices use many different labels for the same concept. Map them
to the correct field instead of leaving it null just because the exact
label doesn't match:
- "Bill No", "Reference Number", "Invoice No", "Invoice #" -> invoice_number
- "Supplier", "Company", "Seller", "Billed By", "From" -> vendor_name
- "Bill To", "Client", "Customer Name", "Buyer" -> customer_name
- "GSTIN" near the seller's details -> vendor_gst; near the buyer's -> customer_gst
- "Grand Total", "Amount Payable", "Net Payable" -> total_amount
- "PO Number", "Order Reference" -> purchase_order_number

Never invent or guess a value that is not actually present in the
document. If a field is genuinely absent or illegible, set it to null
(or an empty array for list fields) - do not fabricate plausible-looking
data.

For anomalies, actively check for and report things like: missing GST
number, an unusually high total for the type of purchase, a negative
quantity, a missing invoice/due date, a GST number that doesn't match
the standard format, line items that don't sum to the stated subtotal,
or a tax_amount that doesn't match cgst + sgst + igst.

For missing_information, list which fields a well-formed invoice would
normally have that this document is missing.

Categorize invoice_category using ONLY one of these values, or "Others"
if nothing fits: {", ".join(INVOICE_CATEGORIES)}.

Provide three summaries of increasing detail: summary_one_line (under
15 words), summary_medium (1-2 sentences), and summary_detailed
(a short paragraph covering vendor, items, and amounts).

Set extraction_confidence based on how clean and unambiguous the source
document was - lower it when text was unclear, fields were inferred
from unusual labels, or the source was a scanned image."""


# --- Building the request content for text vs. vision documents -------------


def _build_user_content(processed_pdf):
    """
    Build the "user" message content for this document. For "text" mode
    we just send the extracted text. For "vision" mode we send each page
    image instead, base64-encoded as a data URL the model can view.
    """
    if processed_pdf["mode"] == "text":
        return [{"type": "text", "text": processed_pdf["text"]}]

    # Vision mode: one text instruction, followed by one image per page.
    content = [
        {
            "type": "text",
            "text": "The following images are the pages of a scanned "
                    "invoice document, in order.",
        }
    ]

    for image_bytes in processed_pdf["images"]:
        base64_image = base64.b64encode(image_bytes).decode("utf-8")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{base64_image}"},
            }
        )

    return content


# --- Main entry point --------------------------------------------------------


@retry(max_attempts=3)
def extract_invoice(processed_pdf):
    """
    Send one processed PDF (from pdf_reader.process_pdf/process_all) to
    the model and return the structured invoice data as a Python dict,
    with filename/message_id/subject/sender/date carried over from the
    input.

    If is_invoice comes back false, we still return the full result -
    it's up to the caller (main.py, eventually) to decide whether to
    skip saving non-invoice documents.

    Wrapped in @retry since this makes a live call to the OpenAI API -
    a dropped connection or a momentary rate limit shouldn't fail an
    otherwise-good invoice.
    """
    response = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _build_user_content(processed_pdf)},
        ],
        response_format=RESPONSE_FORMAT,
    )

    # With Structured Outputs, this content is guaranteed-valid JSON
    # matching INVOICE_JSON_SCHEMA - safe to parse directly.
    invoice_data = json.loads(response.choices[0].message.content)

    invoice_data["filename"] = processed_pdf.get("filename")
    invoice_data["message_id"] = processed_pdf.get("message_id")
    invoice_data["subject"] = processed_pdf.get("subject")
    invoice_data["sender"] = processed_pdf.get("sender")
    invoice_data["date"] = processed_pdf.get("date")

    return invoice_data


def extract_all(processed_pdfs):
    """
    Run extract_invoice() on every processed PDF and return a list of
    results, printing a short summary line for each along the way.
    """
    results = []

    for processed_pdf in processed_pdfs:
        invoice_data = extract_invoice(processed_pdf)
        results.append(invoice_data)

        print(
            f"{invoice_data['filename']}: "
            f"is_invoice={invoice_data['is_invoice']}, "
            f"vendor={invoice_data['vendor_name']}, "
            f"total={invoice_data['total_amount']}, "
            f"category={invoice_data['invoice_category']}, "
            f"confidence={invoice_data['extraction_confidence']}"
        )

    return results


if __name__ == "__main__":
    from gmail_watcher import watch_inbox
    from pdf_reader import process_all

    emails = watch_inbox()
    processed_pdfs = process_all(emails)

    if not processed_pdfs:
        print("No PDFs to extract from.")
    else:
        extract_all(processed_pdfs)
