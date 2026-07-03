"""
logger.py

Future job:
Provide a single, shared logging setup used by every other module in
this project (gmail_watcher, pdf_reader, ai_extractor, validator,
storage, main, app). Ensures log messages have a consistent format,
consistent log level, and are written to a common location (e.g. a log
file) instead of each module configuring logging separately.

Current implementation:
get_logger(name) returns a Python logging.Logger that writes every
message to BOTH the console and a shared log file, in a consistent
"timestamp | level | module | message" format - so console output stays
useful during development while invoice_automation.log builds up a
permanent, searchable history across every run.
"""

import logging

# --- Configuration constants -------------------------------------------------

LOG_FILE = "invoice_automation.log"

# timestamp | level | module name | the actual message
LOG_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# INFO and above (INFO, WARNING, ERROR, CRITICAL) get logged by default.
# DEBUG-level messages are suppressed unless this is changed - useful
# for normal runs where DEBUG detail would just be noise.
DEFAULT_LEVEL = logging.INFO


def get_logger(name):
    """
    Return a logger configured to write to both the console and
    invoice_automation.log. Call this once per module, near the top,
    as: log = get_logger(__name__) - __name__ becomes the "module name"
    column in every line this logger writes.

    When to use which level:
    - log.info(...)    Normal, expected progress ("Saved invoice X",
                        "Found 3 new emails"). The default, everyday level.
    - log.warning(...)  Something looks off but the pipeline can keep
                        going (e.g. a validation warning, a missing
                        optional field). Worth a human's attention later,
                        not urgent right now.
    - log.error(...)    An operation actually failed (a failed API call,
                        a save that didn't happen). Should get looked at.
    """
    logger = logging.getLogger(name)

    # logging.getLogger(name) returns the SAME Logger object every time
    # it's called with the same name - so without this check, if
    # get_logger("storage") is called more than once (e.g. storage.py
    # gets imported by both main.py and by you running it directly to
    # test), we'd attach a second console handler and a second file
    # handler to the same logger. Every subsequent log.info(...) call
    # would then print/write twice, then three times, and so on. This
    # early return makes get_logger() safe to call as many times as you
    # want with the same name - handlers only ever get added once.
    if logger.handlers:
        return logger

    logger.setLevel(DEFAULT_LEVEL)

    formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # mode="a" (append) so log history accumulates across separate runs
    # of the pipeline, instead of each run wiping out the last one.
    file_handler = logging.FileHandler(LOG_FILE, mode="a", encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # Without this, messages would ALSO bubble up to Python's root
    # logger. If anything else in the process (a library, a future
    # logging.basicConfig() call) ever attaches its own handler to the
    # root logger, our messages would get printed a second time through
    # that handler too. Setting propagate = False keeps this logger's
    # output confined to the two handlers we just added above.
    logger.propagate = False

    return logger
