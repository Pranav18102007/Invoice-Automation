"""
retry_utils.py

Future job:
Provide a small, reusable way to retry operations that talk to external
services (OpenAI, Google Drive, Airtable, Gmail) when they fail with a
transient error (a dropped connection, a momentary rate limit, a slow
server) rather than a real, permanent problem. Used across ai_extractor.py
and storage.py wherever a single network call shouldn't be allowed to
fail the whole invoice just because of a one-off hiccup.

Current implementation:
A single decorator, retry(), that wraps a function and re-runs it on
failure using exponential backoff (waiting longer between each attempt),
up to a maximum number of attempts, before finally giving up and
re-raising the original error.
"""

import functools
import time

from logger import get_logger

log = get_logger(__name__)


def retry(max_attempts=3, initial_delay=1.0, backoff=2.0, exceptions=(Exception,)):
    """
    Decorator factory - use as @retry(max_attempts=3) above a function
    that makes an external API call.

    Exponential backoff, explained: instead of retrying instantly (which
    just hammers a struggling server again right away) or waiting a
    fixed amount of time every time, each failed attempt waits LONGER
    than the last - here, the delay doubles: 1s, then 2s, then 4s, and
    so on (delay *= backoff after each wait). This gives a temporarily
    overloaded or slow service increasing room to recover, instead of
    us pounding it with retries at a constant rate.

    After max_attempts total tries have all failed, we deliberately
    re-raise the last exception instead of swallowing it. Retrying
    forever (or silently giving up) would be wrong here: if an invoice
    is genuinely broken (bad data, a permanent auth failure, a real bug)
    rather than facing a transient network blip, it needs to fail
    cleanly and visibly. Re-raising lets the caller's own try/except
    (e.g. storage.py's store_all loop) catch it as a real failure, log
    it, and leave that invoice's email unlabeled so it's picked up and
    tried again on the NEXT full pipeline run - rather than this
    decorator looping forever on a problem retrying can never fix.
    """

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            delay = initial_delay

            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)
                except exceptions as error:
                    if attempt == max_attempts:
                        # Out of retries - let the caller handle/log this
                        # as a final failure. No warning logged here, so
                        # we don't double-log what the caller will
                        # already report.
                        raise

                    log.warning(
                        f"Attempt {attempt}/{max_attempts} for "
                        f"{func.__name__} failed: {error}, "
                        f"retrying in {delay}s..."
                    )
                    time.sleep(delay)
                    delay *= backoff

        return wrapper

    return decorator
