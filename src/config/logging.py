"""structlog configuration.

Console-pretty in dev, JSON on stdout in prod.  Standard-library logging is
routed through the same pipeline so ccxt / Telethon / SQLAlchemy output is
scrubbed and correlated too.
"""

from __future__ import annotations

import contextlib
import logging
import sys
from typing import TextIO

import structlog

from src.config.settings import Settings
from src.observability.logging_ctx import merge_context
from src.security.scrub import scrub_processor

# Libraries that are chatty at INFO and say nothing useful.
_NOISY = {
    "aiogram.event": logging.WARNING,
    "aiosqlite": logging.WARNING,
    "asyncio": logging.WARNING,
    "ccxt": logging.WARNING,
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
    "telethon": logging.WARNING,
    "uvicorn.access": logging.WARNING,
}


def _utf8_stream(stream: TextIO) -> TextIO:
    """Make a text stream UTF-8, tolerantly.

    A Windows console defaults to a legacy codepage (cp1256 on a Persian
    system), and this application logs Persian channel titles, profile names and
    error text. Without this, the first line containing Persian raises
    ``UnicodeEncodeError`` *inside the logging handler* -- which swallows the
    message and prints a traceback instead.

    ``backslashreplace`` rather than ``strict``: a log line is diagnostics, and
    mangling one character beats losing the whole record. Guarded by ``hasattr``
    because pytest and some supervisors replace stdout with an object that has
    no ``reconfigure``.
    """
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(encoding="utf-8", errors="backslashreplace")
    return stream


def force_utf8_stdio() -> None:
    """Make ``print()`` safe for Persian text.

    Every operator-facing script in ``scripts/`` prints channel titles, signal
    text and deny reasons, and all three are usually Persian. On a Windows
    console that is cp1256 by default, ``print()`` of a Persian title raises
    ``UnicodeEncodeError`` and takes the whole script down -- which is exactly
    what ``list_dialogs.py`` did the first time it met a real channel list,
    after successfully fetching everything it was asked for.

    Scripts that call :func:`configure_logging` get this for free; the ones that
    only print call this directly.
    """
    _utf8_stream(sys.stdout)
    _utf8_stream(sys.stderr)


def configure_logging(settings: Settings) -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    shared: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        merge_context,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
        scrub_processor,
    ]

    if settings.log_format == "json":
        renderer: structlog.typing.Processor = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty())

    pre_chain: list[structlog.typing.Processor] = [
        *shared,
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=[
            *shared,
            structlog.processors.format_exc_info,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler(_utf8_stream(sys.stdout))
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(processor=renderer, foreign_pre_chain=pre_chain)
    )

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)

    for name, noisy_level in _NOISY.items():
        logging.getLogger(name).setLevel(max(level, noisy_level))


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.stdlib.get_logger(name)
