"""
gmail_watcher.py

Future job:
Connect to the Gmail account (via the Gmail API), watch the inbox for new
incoming emails, read each email's content, and pull out any file
attachments. Filter those attachments so only PDF files are kept and
passed along to the rest of the pipeline (pdf_reader.py). Non-PDF
attachments and irrelevant emails should be ignored.

Current implementation:
Authenticates with Gmail via OAuth, searches the inbox for unprocessed
emails with PDF attachments, downloads those attachments, prints a
summary, and returns the collected data as a list of dictionaries.
Labeling emails as "processed" happens in a later step (not here).
"""

import base64
import os

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# --- Configuration constants ---------------------------------------------

# Path to the OAuth "Desktop app" client secret file downloaded from
# Google Cloud Console. This identifies OUR APP to Google, not the user.
CREDENTIALS_FILE = "credentials.json"

# Where the user's personal login token gets cached after the first
# successful login, so we don't have to open a browser every run.
TOKEN_FILE = "token.json"

# gmail.modify = read messages AND change labels (needed later to mark
# emails as processed). It does NOT allow sending mail or deleting.
#
# drive.file is included here too, even though this file never touches
# Drive itself, because storage.py needs it and both modules share the
# same token.json. Whichever module authenticates FIRST is the one that
# determines what the token actually gets granted - so if this list
# doesn't match storage.py's, main.py (which calls get_gmail_service()
# before storage.py ever runs) would create a Gmail-only token and every
# later Drive upload would fail with an "insufficient scope" error.
# Keeping both scope lists identical means either module can authenticate
# first and the resulting token.json works for the whole pipeline.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/drive.file",
]

# Gmail search query, same syntax as typing into the Gmail search bar.
# Kept as a constant so it's easy to tweak without hunting through code.
SEARCH_QUERY = "in:inbox has:attachment filename:pdf -label:invoice-processed"


# --- Authentication --------------------------------------------------------


def get_gmail_service():
    """
    Authenticate with the Gmail API and return a ready-to-use service object.

    How this works (OAuth 2.0 "installed app" flow):
    1. If token.json already exists, we load the saved credentials from
       last time instead of logging in again.
    2. If those saved credentials have expired but include a refresh
       token, we silently refresh them (no browser needed).
    3. Otherwise (first run, or refresh not possible), we start the full
       OAuth flow: a browser tab opens, you log into your Google account,
       and you approve the permissions this app is asking for (SCOPES).
    4. Whatever credentials we end up with get saved back to token.json
       so next time we can skip straight to step 1.
    """
    creds = None

    # Step 1: reuse a previously saved login, if we have one.
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    # Step 2/3: if we don't have valid credentials, get new ones.
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            # Access tokens expire after about an hour; the refresh
            # token lets us get a new one without bothering the user.
            creds.refresh(Request())
        else:
            # No saved login at all (or it can't be refreshed) -> run
            # the full interactive OAuth flow. This opens a browser
            # window pointed at Google's consent screen.
            flow = InstalledAppFlow.from_client_secrets_file(
                CREDENTIALS_FILE, SCOPES
            )
            creds = flow.run_local_server(port=0)

        # Step 4: cache the credentials (including the refresh token)
        # so future runs don't need the browser again.
        with open(TOKEN_FILE, "w") as token_file:
            token_file.write(creds.to_json())

    # Build the actual Gmail API client using these credentials.
    return build("gmail", "v1", credentials=creds)


# --- Searching for matching emails -----------------------------------------


def search_invoice_emails(service):
    """
    Search the inbox using SEARCH_QUERY and return a list of matching
    message IDs. Handles pagination in case there are more results than
    fit on a single page.
    """
    message_ids = []
    page_token = None

    while True:
        response = (
            service.users()
            .messages()
            .list(userId="me", q=SEARCH_QUERY, pageToken=page_token)
            .execute()
        )

        message_ids.extend(m["id"] for m in response.get("messages", []))

        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return message_ids


# --- Reading one email's details --------------------------------------------


def _get_header(headers, name):
    """Find a header's value (e.g. 'Subject') from Gmail's header list."""
    for header in headers:
        if header["name"].lower() == name.lower():
            return header["value"]
    return ""


def _iter_message_parts(payload):
    """
    Gmail messages are structured as a tree of MIME "parts" (e.g. a
    multipart/mixed part containing a multipart/alternative part
    containing the actual text and attachment parts). This walks that
    tree recursively and yields only the leaf parts, where attachment
    data actually lives.
    """
    sub_parts = payload.get("parts")
    if sub_parts:
        for sub_part in sub_parts:
            yield from _iter_message_parts(sub_part)
    else:
        yield payload


def _decode_base64url(data):
    """Gmail encodes attachment bytes as base64url; decode back to raw bytes."""
    # Gmail sometimes omits the '=' padding base64 normally requires,
    # so we add it back before decoding.
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded)


def _extract_pdf_attachments(service, message_id, payload):
    """
    Walk a message's parts, download every attachment, and return only
    the ones that look like PDFs (filename ends in .pdf, case-insensitive).
    """
    attachments = []

    for part in _iter_message_parts(payload):
        filename = part.get("filename")
        if not filename or not filename.lower().endswith(".pdf"):
            continue

        body = part.get("body", {})

        if "attachmentId" in body:
            # Larger attachments are stored separately; fetch them by ID.
            attachment = (
                service.users()
                .messages()
                .attachments()
                .get(userId="me", messageId=message_id, id=body["attachmentId"])
                .execute()
            )
            raw_data = attachment["data"]
        elif "data" in body:
            # Small attachments can come inlined directly in the part.
            raw_data = body["data"]
        else:
            # No retrievable data for this part; skip it.
            continue

        file_bytes = _decode_base64url(raw_data)

        attachments.append(
            {
                "filename": filename,
                "mime_type": part.get("mimeType", "application/octet-stream"),
                "data": file_bytes,
                "size": len(file_bytes),
            }
        )

    return attachments


def fetch_email_data(service, message_id):
    """
    Fetch full details for a single message: id, subject, sender, date,
    and its PDF attachments (with actual file bytes).
    """
    message = (
        service.users()
        .messages()
        .get(userId="me", id=message_id, format="full")
        .execute()
    )

    headers = message["payload"].get("headers", [])
    pdf_attachments = _extract_pdf_attachments(
        service, message_id, message["payload"]
    )

    return {
        "message_id": message_id,
        "subject": _get_header(headers, "Subject"),
        "sender": _get_header(headers, "From"),
        "date": _get_header(headers, "Date"),
        "attachments": pdf_attachments,
    }


# --- Main entry point --------------------------------------------------------


def watch_inbox():
    """
    Authenticate, search the inbox for unprocessed emails with PDF
    attachments, print a summary of what was found, and return the
    collected data as a list of dictionaries (for main.py to use later).

    Does NOT label or otherwise modify any emails yet.
    """
    service = get_gmail_service()

    try:
        message_ids = search_invoice_emails(service)
    except HttpError as error:
        print(f"Gmail search failed: {error}")
        return []

    if not message_ids:
        print("No new invoice emails found (nothing matched the search query).")
        return []

    results = []

    for message_id in message_ids:
        try:
            email_data = fetch_email_data(service, message_id)
        except HttpError as error:
            print(f"Skipping message {message_id} - failed to fetch it: {error}")
            continue

        if not email_data["attachments"]:
            # The search query already filters for PDF filenames, but we
            # double-check here in case something odd slipped through.
            continue

        results.append(email_data)

        print(f"Subject: {email_data['subject']}")
        print(f"From:    {email_data['sender']}")
        for attachment in email_data["attachments"]:
            print(f"  - {attachment['filename']} ({attachment['size']} bytes)")
        print()

    if not results:
        print("Matched emails were found, but none had usable PDF attachments.")

    return results


if __name__ == "__main__":
    watch_inbox()
