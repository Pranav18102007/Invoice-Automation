"""
config.py

Future job:
Load application settings and secret API keys (OpenAI, Airtable, Gmail,
Google Drive) from a local .env file, and expose them to the rest of
the app as a single, importable settings object. Keeps secrets out of
source code and out of version control.

Current implementation:
Uses python-dotenv to read a local ".env" file (never committed - see
.gitignore) into environment variables, then reads each setting out with
os.getenv(). Other modules should import the constants below (e.g.
`from config import OPENAI_API_KEY`) rather than reading os.environ or
python-dotenv directly themselves.
"""

import os

from dotenv import load_dotenv

# Reads the ".env" file in the project root (if present) and loads its
# key=value lines into the process's environment variables. If no .env
# file exists yet, this simply does nothing (no error) - os.getenv()
# calls below will then just return None / their defaults.
load_dotenv()

# --- OpenAI ---
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

# --- Airtable ---
AIRTABLE_API_KEY = os.getenv("AIRTABLE_API_KEY")
AIRTABLE_BASE_ID = os.getenv("AIRTABLE_BASE_ID")

# --- Gmail / Google API ---
GMAIL_CREDENTIALS_FILE = os.getenv("GMAIL_CREDENTIALS_FILE", "credentials.json")
GMAIL_TOKEN_FILE = os.getenv("GMAIL_TOKEN_FILE", "token.json")

# --- Google Drive ---
GOOGLE_DRIVE_FOLDER_ID = os.getenv("GOOGLE_DRIVE_FOLDER_ID")

# --- Flask ---
#
# FLASK_SECRET_KEY signs Flask's session cookie (used by app.py's
# flash() messages). If it's missing from .env, we fall back to an
# obviously-fake placeholder rather than crashing - fine for a quick
# local test, but this fallback must never be what's actually running
# anywhere another person can reach the app, since anyone who read this
# source file would know it.
#
# To generate a real, random secret key for your .env file, run:
#   python -c "import secrets; print(secrets.token_hex(32))"
# and put the output in .env as FLASK_SECRET_KEY=<that value>.
FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dev-only-insecure-placeholder-key")

# FLASK_DEBUG controls Flask's debug mode (auto-reload + detailed
# in-browser error pages). Defaults to "false" if not set at all, so a
# forgotten/missing .env value fails SAFE (debug off) rather than
# accidentally exposing debug mode. app.py is what actually parses this
# string into a real boolean - this just passes the raw text through.
FLASK_DEBUG = os.getenv("FLASK_DEBUG", "false")


def load_config():
    """Return all loaded settings as a dict - handy for a quick sanity check."""
    return {
        "OPENAI_API_KEY": OPENAI_API_KEY,
        "AIRTABLE_API_KEY": AIRTABLE_API_KEY,
        "AIRTABLE_BASE_ID": AIRTABLE_BASE_ID,
        "GMAIL_CREDENTIALS_FILE": GMAIL_CREDENTIALS_FILE,
        "GMAIL_TOKEN_FILE": GMAIL_TOKEN_FILE,
        "GOOGLE_DRIVE_FOLDER_ID": GOOGLE_DRIVE_FOLDER_ID,
        "FLASK_SECRET_KEY": FLASK_SECRET_KEY,
        "FLASK_DEBUG": FLASK_DEBUG,
    }


if __name__ == "__main__":
    # Quick manual check: run `python config.py` to see which settings
    # were actually picked up from .env, WITHOUT printing secret values.
    for key, value in load_config().items():
        print(f"{key}: {'<set>' if value else '<missing>'}")
