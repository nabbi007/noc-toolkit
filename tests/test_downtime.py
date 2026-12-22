from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

import noctk.downtime
from noctk.cli import main
from noctk.downtime import (
    DowntimeError,
    downtime,
    format_length,
    load_zone,
    outage_length,
    parse_local,
)

# 21/12/2026 15:30 UTC is 16:30 in Lagos (UTC+1, no daylight saving).
NOW = datetime(2026, 12, 21, 15, 30, 42, tzinfo=UTC)


def fixed_now() -> datetime:
    return NOW


# --- formatting -----------------------------------------------------------


@pytest.mark.parametrize(
    ("length", "expected"),
    [
        (timedelta(0), "0h00m"),
        (timedelta(seconds=59), "0h00m"),
        (timedelta(minutes=5), "0h05m"),
        (timedelta(hours=4, minutes=35), "4h35m"),
        (timedelta(hours=4, minutes=35, seconds=59), "4h35m"),
        (timedelta(hours=23, minutes=59), "23h59m"),
        (timedelta(days=1), "1d 0h00m"),
        (timedelta(days=2, hours=3, minutes=10), "2d 3h10m"),
        (timedelta(days=40, hours=12), "40d 12h00m"),
    ],
)
def test_format_length(length: timedelta, expected: str) -> None:
    assert format_length(length) == expected


def test_format_length_refuses_negative() -> None:
    with pytest.raises(ValueError, match="negative"):
        format_length(timedelta(minutes=-1))


# --- with an end time -----------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("21/12/2026 10:00", "21/12/2026 14:35", "4h35m"),
        ("21/12/2026 10:00", "21/12/2026 10:00", "0h00m"),
        # Across midnight.
        ("21/12/2026 22:10", "22/12/2026 02:45", "4h35m"),
        # Across a month end, in a 30-day month.
        ("30/11/2026 22:10", "01/12/2026 02:45", "4h35m"),
        # Across February in a leap year and a common year.
        ("28/02/2028 23:00", "01/03/2028 01:00", "1d 2h00m"),
        ("28/02/2027 23:00", "01/03/2027 01:00", "2h00m"),
        # Across a year end.
        ("29/12/2026 21:00", "01/01/2027 00:10", "2d 3h10m"),
    ],
)
def test_lengths_in_lagos(start: str, end: str, expected: str) -> None:
    assert downtime(start, end, "Africa/Lagos") == expected


def test_same_result_in_utc_when_zone_has_no_clock_change() -> None:
    args = ("30/11/2026 22:10", "01/12/2026 02:45")
    assert downtime(*args, "UTC") == downtime(*args, "Africa/Lagos")


def test_spring_forward_night_is_an_hour_shorter() -> None:
    # Europe/London skips 01:00-02:00 on 29/03/2026.
    assert downtime("28/03/2026 23:00", "29/03/2026 03:00", "Europe/London") == (
        "3h00m"
    )


def test_fall_back_night_is_an_hour_longer() -> None:
    # Europe/London repeats 01:00-02:00 on 25/10/2026.
    assert downtime("24/10/2026 23:00", "25/10/2026 03:00", "Europe/London") == (
        "5h00m"
    )


def test_repeated_time_is_the_first_of_the_two() -> None:
    zone = load_zone("Europe/London")
    first = parse_local("25/10/2026 01:30", zone, "--start")
    assert first.astimezone(UTC) == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)


def test_skipped_time_is_refused() -> None:
    with pytest.raises(DowntimeError) as exc:
        downtime("29/03/2026 01:30", "29/03/2026 03:00", "Europe/London")
    assert str(exc.value) == (
        "--start: 29/03/2026 01:30 does not exist in Europe/London "
        "(the clocks skipped it)"
    )


def test_start_after_end_is_refused() -> None:
    with pytest.raises(DowntimeError) as exc:
        downtime("22/12/2026 00:05", "21/12/2026 23:55", "Africa/Lagos")
    assert str(exc.value) == "--start 22/12/2026 00:05 is after --end 21/12/2026 23:55"


# --- without an end time: the injected clock ------------------------------


def test_no_end_measures_to_now_in_the_zone() -> None:
    # 16:30 Lagos time now; seconds are dropped.
    assert downtime("21/12/2026 11:55", None, "Africa/Lagos", fixed_now) == "4h35m"
    assert downtime("21/12/2026 11:55", None, "UTC", fixed_now) == "3h35m"


def test_no_end_across_a_month_end() -> None:
    assert downtime("30/11/2026 16:30", None, "Africa/Lagos", fixed_now) == (
        "21d 0h00m"
    )


def test_now_in_another_zone_is_compared_correctly() -> None:
    def now_in_tokyo() -> datetime:
        return NOW.astimezone(timezone(timedelta(hours=9)))

    assert downtime("21/12/2026 11:55", None, "Africa/Lagos", now_in_tokyo) == ("4h35m")


def test_start_in_the_future_is_refused() -> None:
    with pytest.raises(DowntimeError) as exc:
        downtime("21/12/2026 16:31", None, "Africa/Lagos", fixed_now)
    assert str(exc.value) == (
        "--start 21/12/2026 16:31 is after the current time "
        "(21/12/2026 16:30 Africa/Lagos)"
    )


def test_naive_now_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="aware"):
        outage_length("21/12/2026 10:00", None, "UTC", lambda: datetime(2026, 12, 21))


def test_default_clock_is_looked_up_when_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(noctk.downtime, "utc_now", fixed_now)
    assert downtime("21/12/2026 15:00", None, "UTC") == "0h30m"


def test_real_clock_is_aware_utc() -> None:
    now = noctk.downtime.utc_now()
    assert now.utcoffset() == timedelta(0)


# --- bad input ------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("31/11/2026 10:00", "is not a real date and time"),
        ("29/02/2027 10:00", "is not a real date and time"),
        ("21/13/2026 10:00", "is not a real date and time"),
        ("21/12/2026 24:00", "is not a real date and time"),
        ("21/12/2026 10:60", "is not a real date and time"),
        ("21/12/2026", "is not DD/MM/YYYY HH:MM"),
        ("1/12/2026 10:00", "is not DD/MM/YYYY HH:MM"),
        ("21/12/2026 9:00", "is not DD/MM/YYYY HH:MM"),
        ("2026-12-21 10:00", "is not DD/MM/YYYY HH:MM"),
        ("21/12/2026 10:00:00", "is not DD/MM/YYYY HH:MM"),
        (" 21/12/2026 10:00", "is not DD/MM/YYYY HH:MM"),
        ("", "is not DD/MM/YYYY HH:MM"),
    ],
)
def test_bad_times_are_refused(value: str, message: str) -> None:
    with pytest.raises(DowntimeError) as exc:
        parse_local(value, load_zone("UTC"), "--end")
    assert str(exc.value) == f"--end: {value!r} {message}"


@pytest.mark.parametrize(
    "name", ["Africa/Lagoss", "africa/lagos", "Africa", "", "../etc/passwd", "/x"]
)
def test_unknown_zones_are_refused(name: str) -> None:
    with pytest.raises(DowntimeError) as exc:
        load_zone(name)
    assert str(exc.value) == (
        f"unknown time zone {name!r} (use an IANA name such as Africa/Lagos)"
    )


# --- CLI ------------------------------------------------------------------


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(["downtime", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_cli_prints_the_length(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(
        capsys,
        "--start",
        "30/11/2026 22:10",
        "--end",
        "01/12/2026 02:45",
        "--tz",
        "Africa/Lagos",
    ) == (0, "4h35m\n", "")


def test_cli_no_end_uses_the_clock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(noctk.downtime, "utc_now", fixed_now)
    assert run(capsys, "--start", "21/12/2026 11:55", "--tz", "Africa/Lagos") == (
        0,
        "4h35m\n",
        "",
    )


def test_cli_defaults_to_utc(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(noctk.downtime, "utc_now", fixed_now)
    assert run(capsys, "--start", "21/12/2026 11:55")[1] == "3h35m\n"


def test_cli_zone_from_config_file(
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (fake_home / ".noctk.toml").write_text('timezone = "Africa/Lagos"\n')
    monkeypatch.setattr(noctk.downtime, "utc_now", fixed_now)
    assert run(capsys, "--start", "21/12/2026 11:55")[1] == "4h35m\n"


def test_cli_zone_from_env_and_tz_flag_wins(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NOCTK_TIMEZONE", "Africa/Lagos")
    monkeypatch.setattr(noctk.downtime, "utc_now", fixed_now)
    assert run(capsys, "--start", "21/12/2026 11:55")[1] == "4h35m\n"
    assert run(capsys, "--start", "21/12/2026 11:55", "--tz", "UTC")[1] == ("3h35m\n")


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (
            ["--start", "21/12/2026 10:00", "--end", "21/12/2026 09:59"],
            "--start 21/12/2026 10:00 is after --end 21/12/2026 09:59",
        ),
        (
            ["--start", "31/02/2026 10:00", "--end", "21/12/2026 09:59"],
            "--start: '31/02/2026 10:00' is not a real date and time",
        ),
        (
            ["--start", "21/12/2026 10:00", "--end", "21-12-2026 11:00"],
            "--end: '21-12-2026 11:00' is not DD/MM/YYYY HH:MM",
        ),
        (
            ["--start", "21/12/2026 10:00", "--tz", "Africa/Lagoss"],
            "--tz: unknown time zone 'Africa/Lagoss' "
            "(use an IANA name such as Africa/Lagos)",
        ),
    ],
)
def test_cli_bad_input_is_one_error_line(
    args: list[str], error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, *args) == (2, "", f"noctk: error: {error}\n")


def test_cli_bad_config_zone_names_the_file(
    fake_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = fake_home / ".noctk.toml"
    path.write_text('timezone = "Lagos"\n')
    code, out, err = run(capsys, "--start", "21/12/2026 10:00")
    assert (code, out) == (2, "")
    assert err == (
        f"noctk: error: {path}: timezone: unknown time zone 'Lagos' "
        "(use an IANA name such as Africa/Lagos)\n"
    )


def test_cli_start_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["downtime"])
    assert exc.value.code == 2
    assert "the following arguments are required: --start" in (capsys.readouterr().err)
