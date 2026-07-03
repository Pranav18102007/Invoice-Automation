# Gmail Invoice Automation

A Python application that watches a Gmail inbox for incoming invoice
emails, extracts PDF attachments, reads their content (with OCR fallback
for scanned documents), uses OpenAI to turn the raw text into structured
invoice data, validates that data, and stores the results (PDF in Google
Drive, record in Airtable). A small Flask web interface allows viewing
processed invoices.

## Architecture flow

```
gmail_watcher.py   -> watches Gmail, extracts PDF attachments
        |
        v
pdf_reader.py       -> extracts text from PDF (digital or OCR fallback)
        |
        v
ai_extractor.py     -> sends text to OpenAI, returns structured invoice JSON
        |
        v
validator.py        -> validates data, scores confidence, flags anomalies
        |
        v
storage.py          -> uploads PDF to Google Drive, creates Airtable record

main.py              -> orchestrates the pipeline above, in order
app.py                -> Flask web UI to browse processed invoices
config.py             -> loads settings/API keys from .env
logger.py             -> shared logging used across all modules
```

## Status

Project skeleton only - no functional logic implemented yet.
