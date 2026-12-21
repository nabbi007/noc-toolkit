import io
import json
import logging
from datetime import datetime, timedelta

import pytest

from noctk.cli import main
from noctk.logging_setup import configure_logging

log = logging.getLogger("noctk.test")


def emit_all_levels() -> None:
    log.debug("debug message")
    log.info("info message")
    log.warning("warning message")


def test_default_is_warning_level_plain_text_on_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging()
    emit_all_levels()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "WARNING noctk.test: warning message\n"


def test_verbose_shows_debug_as_plain_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(verbose=True)
    emit_all_levels()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == [
        "DEBUG noctk.test: debug message",
        "INFO noctk.test: info message",
        "WARNING noctk.test: warning message",
    ]


def test_json_prints_one_object_per_line_on_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(json_logs=True)
    emit_all_levels()
    log.error("two\nlines")
    captured = capsys.readouterr()
    assert captured.out == ""
    records = [json.loads(line) for line in captured.err.splitlines()]
    assert [set(record) for record in records] == [
        {"time", "level", "logger", "message"}
    ] * 2
    assert [(r["level"], r["logger"], r["message"]) for r in records] == [
        ("WARNING", "noctk.test", "warning message"),
        ("ERROR", "noctk.test", "two\nlines"),
    ]
    assert datetime.fromisoformat(records[0]["time"]).utcoffset() == timedelta(0)


def test_json_with_verbose_includes_debug() -> None:
    stream = io.StringIO()
    configure_logging(verbose=True, json_logs=True, stream=stream)
    emit_all_levels()
    levels = [json.loads(line)["level"] for line in stream.getvalue().splitlines()]
    assert levels == ["DEBUG", "INFO", "WARNING"]


def test_json_includes_exception_on_one_line() -> None:
    stream = io.StringIO()
    configure_logging(json_logs=True, stream=stream)
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("failed")
    (line,) = stream.getvalue().splitlines()
    record = json.loads(line)
    assert record["message"] == "failed"
    assert "ValueError: boom" in record["exception"]


def test_reconfiguring_replaces_the_handler() -> None:
    first = io.StringIO()
    second = io.StringIO()
    configure_logging(stream=first)
    configure_logging(stream=second)
    log.warning("once")
    assert first.getvalue() == ""
    assert second.getvalue() == "WARNING noctk.test: once\n"


def test_cli_default_logs_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert capsys.readouterr().err == ""


def test_cli_verbose_flag_logs_debug(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--verbose"]) == 0
    assert capsys.readouterr().err.startswith("DEBUG noctk.cli: noctk ")


def test_cli_log_json_flag_logs_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--verbose", "--log-json"]) == 0
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert records
    assert all(r["level"] == "DEBUG" for r in records)
    assert all(r["logger"] == "noctk.cli" for r in records)
