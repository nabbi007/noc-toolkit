"""Logging configuration for the noctk command line."""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import TextIO

TEXT_FORMAT = "%(levelname)s %(name)s: %(message)s"


class JsonFormatter(logging.Formatter):
    """Format each record as one JSON object on a single line."""

    def format(self, record: logging.LogRecord) -> str:
        time = datetime.fromtimestamp(record.created, tz=UTC)
        payload = {
            "time": time.isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class _NoctkHandler(logging.StreamHandler[TextIO]):
    """Marks the handler installed by configure_logging."""


def configure_logging(
    *,
    verbose: bool = False,
    level: int | str = logging.WARNING,
    json_logs: bool = False,
    stream: TextIO | None = None,
) -> None:
    """Send root-logger output to stderr.

    The level is ``level`` (WARNING by default), or DEBUG when ``verbose`` is
    set. Output is plain
    text, or one JSON object per line when ``json_logs`` is set. Calling this
    again replaces the earlier configuration instead of adding a second handler.
    """
    root = logging.getLogger()
    for old in [h for h in root.handlers if isinstance(h, _NoctkHandler)]:
        root.removeHandler(old)
        old.close()

    handler = _NoctkHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(
        JsonFormatter() if json_logs else logging.Formatter(TEXT_FORMAT)
    )
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else level)
