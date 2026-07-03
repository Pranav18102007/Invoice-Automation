# Gmail Invoice Automation

An end-to-end, AI-powered invoice processing pipeline in Python. It watches a Gmail
inbox for incoming invoices, extracts and reads their PDFs (automatically detecting
scanned vs. digital documents), uses an LLM to turn them into structured data,
**independently validates that data with deterministic checks**, and stores the results
in Airtable with a Flask dashboard for review.

Originally prototyped as a no-code Make.com workflow, then rebuilt from scratch as
modular Python to remove the per-operation cost ceiling and gain full control over the
logic — including a validation layer that catches extraction errors the AI itself misses.

---

## Why this project is more than "connect GPT to invoices"

- **Automatic scanned-vs-digital detection** — text is extracted directly from digital
  PDFs (fast, free); only genuinely scanned/image PDFs are routed to the vision model,
  keeping cost minimal.
- **A deterministic validation layer** — the AI's self-reported confidence is just an
  opinion. A separate, reproducible layer cross-checks every invoice with arithmetic
  (does subtotal + tax = total? do line items sum correctly?), GST-format rules, and
  anomaly thresholds — and **flags confident-but-wrong extractions for human review**.
- **Flag, don't block** — nothing is silently dropped; uncertain invoices are recorded
  and marked for review, the way real accounts-payable systems work.
- **Fail-safe design** — emails are only marked "processed" *after* a successful save,
  so a mid-pipeline crash never loses or double-processes an invoice.
- **Retry with exponential backoff** — transient API failures are retried automatically;
  genuinely broken invoices fail cleanly and retry on the next run.
- **Cost-aware** — measured at **~₹0.17 (~$0.002) per invoice**. See
  [COST_ANALYSIS.md](./COST_ANALYSIS.md).

---

## Architecture

```
Gmail (invoice arrives)
        │
        ▼
gmail_watcher.py   ── watches Gmail, filters to PDF invoices, extracts attachments
        │
        ▼
pdf_reader.py      ── extracts text; auto-detects digital vs. scanned;
        │              renders pages to images for the vision path when needed
        ▼
ai_extractor.py    ── sends text OR page images to OpenAI (Structured Outputs);
        │              returns 30+ structured fields as guaranteed-valid JSON
        ▼
validator.py       ── deterministic math / GST-format / anomaly checks;
        │              computes an evidence-based final confidence score
        ▼
storage.py         ── uploads PDF to Google Drive, checks for duplicates,
        │              creates the Airtable record, labels the email
        ▼
Airtable  +  Flask dashboard (app.py)

main.py    ── orchestrates the full pipeline in order
config.py  ── loads settings & secrets from .env
logger.py  ── centralized logging (console + file)
retry_utils.py ── reusable retry decorator with exponential backoff
```

---

## Tech stack

| Area | Tool |
|---|---|
| Language | Python 3.13 |
| Email | Gmail API (OAuth 2.0) |
| PDF text + rendering | PyMuPDF |
| AI extraction | OpenAI `gpt-4.1-mini` (text + vision), Structured Outputs |
| Validation | Custom deterministic layer (`re`, `datetime`) |
| Storage | Google Drive API + Airtable (pyairtable) |
| Web UI | Flask + Jinja2 + HTML/CSS |

---

## Features

- Gmail-triggered processing with duplicate-prevention via labels
- Digital-vs-scanned PDF detection with vision OCR fallback
- Intelligent field mapping (e.g. "Bill No" / "Reference No" → `invoice_number`)
- Extraction of 30+ fields: vendor, GST numbers, line items, CGST/SGST/IGST, totals,
  category, three-tier summaries, anomaly flags, and confidence
- Deterministic validation: arithmetic checks, GSTIN format, anomaly detection
- Duplicate invoice detection against previously stored records
- Web dashboard: spend stats, GST totals, spend-by-category, needs-review flags,
  per-invoice detail pages, and a background "Run Pipeline" trigger

---

## Setup

> Requires Python 3.13. Credentials are read from a local `.env` file (never committed).

1. **Clone and enter the project**
   ```bash
   git clone <your-repo-url>
   cd invoice-automation
   ```

2. **Create and activate a virtual environment**
   ```bash
   python -m venv venv
   venv\Scripts\Activate.ps1      # Windows PowerShell
   # source venv/bin/activate     # macOS/Linux
   ```

3. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure secrets** — copy `.env.example` to `.env` and fill in real values:
   ```
   OPENAI_API_KEY=...
   AIRTABLE_API_KEY=...
   AIRTABLE_BASE_ID=...
   GOOGLE_DRIVE_FOLDER_ID=...
   FLASK_SECRET_KEY=...      # python -c "import secrets; print(secrets.token_hex(32))"
   FLASK_DEBUG=true
   ```
   You will also need a Google Cloud OAuth **Desktop** client saved as `credentials.json`
   in the project root (Gmail API + Drive API enabled), and an Airtable base with a table
   named `Invoices`.

5. **Run the pipeline** (processes new invoices once)
   ```bash
   python main.py
   ```

6. **Launch the dashboard**
   ```bash
   python app.py
   # open http://127.0.0.1:5000
   ```

---

## Security notes

- Secrets live only in `.env` (gitignored). `credentials.json` and `token.json` are never
  committed.
- Flask `debug` and `secret_key` are environment-driven; debug must be `false` in
  production.
- Uploaded PDFs are shared "anyone with the link" for demo simplicity; a production
  deployment should restrict access to specific users/domains or use signed URLs
  (documented in `storage.py`).

---

## Cost & analysis

A data-grounded breakdown of running costs, scaling, and optimization tradeoffs is in
[COST_ANALYSIS.md](./COST_ANALYSIS.md).

---

## Known limitations

- LLM extraction on poor-quality scans is imperfect and non-deterministic; the validation
  layer exists precisely to flag these for human review rather than trusting them blindly.
- The "Run Pipeline" button uses a background thread — a production system would use a
  proper task queue (e.g. Celery). Scheduling for unattended runs is handled at the OS
  level (cron / Task Scheduler) or via a hosting platform's scheduler.