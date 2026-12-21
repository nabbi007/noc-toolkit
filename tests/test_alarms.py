import dataclasses
import io
import json
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.parsers.alarms import (
    CHASSIS,
    SYSTEM,
    Alarm,
    AlarmOutput,
    AlarmsReport,
    command_name,
    only_major,
    parse_alarms,
)
from noctk.registry import ParseError, discover_parsers, registry

DATA = Path(__file__).parent / "data"
NONE = DATA / "alarms_none.txt"
MIXED = DATA / "alarms_mixed.txt"
BOTH = DATA / "alarms_both_commands.txt"
RANDOM = DATA / "random_text.txt"
SAMPLES = [NONE, MIXED, BOTH]

REJECT = "not 'show chassis alarms' or 'show system alarms' output"

FAN = Alarm("2026-12-21 06:42:17 UTC", "Major", "Fan Tray 1 Fan 3 Failed", CHASSIS)
PEM_FAIL = Alarm("2026-12-21 06:41:55 UTC", "Major", "PEM 2 Input Failure", CHASSIS)
PEM_GONE = Alarm("2026-12-18 23:10:04 UTC", "Minor", "PEM 3 Not Present", CHASSIS)
LICENSE = Alarm(
    "2026-12-19 00:00:12 UTC",
    "Minor",
    "License for feature scale-subscriber(52) usage exceeds the license count",
    SYSTEM,
)
RESCUE = Alarm(
    "2026-11-02 11:47:30 UTC", "Minor", "Rescue configuration is not set", SYSTEM
)
FPC = Alarm("2026-12-21 03:05:51 UTC", "Major", "FPC 2 Major Errors", CHASSIS)


def load(path: Path) -> AlarmsReport:
    return parse_alarms(path.read_text(encoding="utf-8"))


# --- samples --------------------------------------------------------------


def test_no_alarms() -> None:
    assert load(NONE) == AlarmsReport(
        outputs=(AlarmOutput(command=CHASSIS, reported_count=0),)
    )
    assert load(NONE).alarms == ()


def test_mixed_major_and_minor_from_both_commands() -> None:
    assert load(MIXED) == AlarmsReport(
        outputs=(
            AlarmOutput(CHASSIS, 3, (FAN, PEM_FAIL, PEM_GONE)),
            AlarmOutput(SYSTEM, 2, (LICENSE, RESCUE)),
        )
    )


def test_mixed_flat_list_keeps_each_alarms_command() -> None:
    assert [(a.description, a.command) for a in load(MIXED).alarms] == [
        ("Fan Tray 1 Fan 3 Failed", CHASSIS),
        ("PEM 2 Input Failure", CHASSIS),
        ("PEM 3 Not Present", CHASSIS),
        (LICENSE.description, SYSTEM),
        ("Rescue configuration is not set", SYSTEM),
    ]


def test_both_commands_one_with_alarms_one_without() -> None:
    assert load(BOTH) == AlarmsReport(
        outputs=(
            AlarmOutput(CHASSIS, 1, (FPC,)),
            AlarmOutput(SYSTEM, 0),
        )
    )


# --- layouts --------------------------------------------------------------


def test_output_without_a_prompt_line_has_no_command() -> None:
    report = parse_alarms(
        "1 alarms currently active\n"
        "Alarm time               Class  Description\n"
        "2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors\n"
    )
    (output,) = report.outputs
    assert (output.command, output.reported_count) == (None, 1)
    assert output.alarms == (dataclasses.replace(FPC, command=None),)


def test_rows_left_by_match_are_read() -> None:
    report = parse_alarms(
        "noc@mx-edge2-lab> show chassis alarms | match Major\n"
        "2026-12-21 06:42:17 UTC  Major  Fan Tray 1 Fan 3 Failed\n"
        "2026-12-21 06:41:55 UTC  Major  PEM 2 Input Failure\n"
    )
    assert report.outputs == (AlarmOutput(CHASSIS, None, (FAN, PEM_FAIL)),)


def test_header_without_a_count_line() -> None:
    lines = MIXED.read_text(encoding="utf-8").splitlines()
    lines.remove("3 alarms currently active")
    chassis = parse_alarms("\n".join(lines)).outputs[0]
    assert (chassis.reported_count, len(chassis.alarms)) == (None, 3)


def test_output_under_another_command_is_skipped() -> None:
    report = parse_alarms(
        "noc@r1> show chassis alarms\n"
        "No alarms currently active\n"
        "noc@r1> show log chassisd | match alarm\n"
        "Dec 21 06:42:17 r1 chassisd: 1 alarms currently active\n"
        "2026-12-21 06:42:17 UTC  Major  Fan Tray 1 Fan 3 Failed\n"
        "noc@r1> show system alarms\n"
        "No alarms currently active\n"
    )
    assert report.outputs == (
        AlarmOutput(CHASSIS, 0),
        AlarmOutput(SYSTEM, 0),
    )


def test_same_command_pasted_twice_gives_two_outputs() -> None:
    text = NONE.read_text(encoding="utf-8")
    assert parse_alarms(text + text).outputs == (
        AlarmOutput(CHASSIS, 0),
        AlarmOutput(CHASSIS, 0),
    )


def test_two_tables_without_prompt_lines_are_two_outputs() -> None:
    report = parse_alarms(
        "1 alarms currently active\n"
        "Alarm time               Class  Description\n"
        "2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors\n"
        "Alarm time               Class  Description\n"
        "2026-11-02 11:47:30 UTC  Minor  Rescue configuration is not set\n"
    )
    assert [(o.reported_count, len(o.alarms)) for o in report.outputs] == [
        (1, 1),
        (None, 1),
    ]


@pytest.mark.parametrize(
    ("time", "alarm_class", "description"),
    [
        ("2026-12-21 06:42:17 UTC", "Major", "Fan Tray 1 Fan 3 Failed"),
        ("2026-12-21 06:42:17 CET", "Minor", "PEM 3 Not Present"),
        ("2026-12-21 06:42:17 GMT+1", "Major", "FPC 2 Major Errors"),
        ("2026-12-21 06:42:17", "Minor", "Rescue configuration is not set"),
        # Without a time zone, a description that starts with a class word
        # must not shift the columns.
        ("2026-12-21 06:42:17", "Major", "Minor errors on FPC 0"),
        ("2026-12-21 06:42:17 UTC", "Minor", "Major errors cleared on PIC 1/0"),
    ],
)
def test_row_columns(time: str, alarm_class: str, description: str) -> None:
    (alarm,) = parse_alarms(f"{time}  {alarm_class}  {description}\n").alarms
    assert (alarm.time, alarm.alarm_class, alarm.description) == (
        time,
        alarm_class,
        description,
    )


def test_banners_and_more_prompts_are_skipped() -> None:
    report = parse_alarms(
        "{master}\n"
        "noc@r1> show chassis alarms\n"
        "1 alarms currently active\n"
        "---(more)---\n"
        "Alarm time               Class  Description\n"
        "2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors\n"
        "{master}\n"
    )
    assert report.outputs == (AlarmOutput(CHASSIS, 1, (FPC,)),)


def test_windows_line_endings_are_accepted() -> None:
    text = MIXED.read_text(encoding="utf-8").replace("\n", "\r\n")
    assert parse_alarms(text) == load(MIXED)


# --- command names --------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("show chassis alarms", CHASSIS),
        ("show system alarms", SYSTEM),
        ("show chassis alarms | no-more", CHASSIS),
        ("show chassis alarms | match Major", CHASSIS),
        ("sh chas al", CHASSIS),
        ("sho sys alarm", SYSTEM),
        ("SHOW CHASSIS ALARMS", CHASSIS),
        ("show ch alarms", None),  # Too short to tell from other words.
        ("show chassis hardware", None),
        ("show system uptime", None),
        ("show chassis alarms extra", None),
        ("show alarms", None),
        ("", None),
    ],
)
def test_command_name(typed: str, expected: str | None) -> None:
    assert command_name(typed) == expected


# --- unreadable lines -----------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "2026-12-21 06:42:17 UTC  Critical  FPC 2 Offline",
        "21/12/2026 06:42  Major  FPC 2 Major Errors",
        "Hostname: mx-edge2-lab",
    ],
)
def test_line_inside_an_alarm_output_that_cannot_be_read_raises(bad: str) -> None:
    text = (
        "noc@r1> show chassis alarms\n"
        "2 alarms currently active\n"
        "Alarm time               Class  Description\n"
        "2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors\n"
        f"{bad}\n"
    )
    with pytest.raises(ParseError, match=f"line 5: cannot read {bad!r}"):
        parse_alarms(text)


@pytest.mark.parametrize("path", SAMPLES)
def test_output_cut_off_at_any_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for end in range(len(lines) + 1):
        try:
            report = parse_alarms("\n".join(lines[:end]))
        except ParseError as exc:
            assert REJECT in str(exc)  # Only before the first count line.
            assert not any("currently active" in line for line in lines[:end])
        else:
            assert report.outputs


@pytest.mark.parametrize("path", SAMPLES)
def test_dropping_any_single_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for skip in range(len(lines)):
        try:
            parse_alarms("\n".join(lines[:skip] + lines[skip + 1 :]))
        except ParseError as exc:
            # Only a no-alarm output can lose its one readable line.
            assert lines[skip] == "No alarms currently active"
            assert REJECT in str(exc)


# --- the major filter -----------------------------------------------------


def test_only_major_keeps_major_alarms_and_their_outputs() -> None:
    report = load(MIXED)
    filtered = only_major(report)
    assert filtered == AlarmsReport(
        outputs=(AlarmOutput(CHASSIS, 3, (FAN, PEM_FAIL)),), major_only=True
    )
    assert not report.major_only
    assert len(report.alarms) == 5


def test_only_major_on_both_commands_drops_the_empty_system_output() -> None:
    assert only_major(load(BOTH)).outputs == (AlarmOutput(CHASSIS, 1, (FPC,)),)


def test_only_major_when_there_is_none() -> None:
    assert only_major(load(NONE)) == AlarmsReport(outputs=(), major_only=True)


def test_is_major_goes_by_the_class() -> None:
    assert FAN.is_major
    assert not RESCUE.is_major


# --- errors ---------------------------------------------------------------


def test_random_text_file_is_rejected() -> None:
    with pytest.raises(ParseError, match=REJECT):
        load(RANDOM)


@pytest.mark.parametrize(
    "name",
    [
        "routing_engine_dual.txt",
        "optics_100g_low_rx_lane.txt",
        "interfaces_extensive_errors.txt",
        "bgp_summary_healthy.txt",
    ],
)
def test_other_command_output_is_rejected(name: str) -> None:
    with pytest.raises(ParseError, match=REJECT):
        load(DATA / name)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n\n",
        "noc@r1> show chassis alarms\n",
        "Some alarms currently active\n",
        "noc@r1> show chassis hardware\n1 alarms currently active\n",
    ],
)
def test_text_without_alarm_output_is_rejected(text: str) -> None:
    with pytest.raises(ParseError, match=REJECT):
        parse_alarms(text)


# --- registration and CLI -------------------------------------------------


def test_registered_as_alarms() -> None:
    discover_parsers()
    info = registry.get("alarms")
    assert info.command == "show chassis alarms / show system alarms"
    assert info.func is parse_alarms
    assert info.render is not None
    assert list(info.filters) == ["major"]
    assert info.filters["major"].default is None


def test_cli_text_for_no_alarms(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "alarms", str(NONE)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == "show chassis alarms: no alarms active\n"


def test_cli_text_for_mixed(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "alarms", str(MIXED)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "show chassis alarms: 3 alarms active",
        "  TIME                     CLASS  DESCRIPTION",
        "  2026-12-21 06:42:17 UTC  Major  Fan Tray 1 Fan 3 Failed",
        "  2026-12-21 06:41:55 UTC  Major  PEM 2 Input Failure",
        "  2026-12-18 23:10:04 UTC  Minor  PEM 3 Not Present",
        "",
        "show system alarms: 2 alarms active",
        "  TIME                     CLASS  DESCRIPTION",
        "  2026-12-19 00:00:12 UTC  Minor  License for feature "
        "scale-subscriber(52) usage exceeds the license count",
        "  2026-11-02 11:47:30 UTC  Minor  Rescue configuration is not set",
    ]


def test_cli_text_for_both_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "alarms", str(BOTH)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "show chassis alarms: 1 alarm active",
        "  TIME                     CLASS  DESCRIPTION",
        "  2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors",
        "",
        "show system alarms: no alarms active",
    ]


@pytest.mark.parametrize(
    ("text", "heading"),
    [
        (
            "2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors\n",
            "Alarms (no command line): 1 alarm listed",
        ),
        (
            "noc@r1> show chassis alarms\n"
            "3 alarms currently active\n"
            "Alarm time               Class  Description\n"
            "2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors\n",
            "show chassis alarms: 3 alarms active, 1 listed (output may be cut off)",
        ),
    ],
)
def test_cli_text_headings(
    text: str, heading: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "alarms.txt"
    path.write_text(text)
    assert main(["parse", "alarms", str(path)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == heading


@pytest.mark.parametrize("path", SAMPLES)
def test_cli_json_matches_the_parsed_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "alarms", str(path), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    expected = json.loads(json.dumps(dataclasses.asdict(load(path))))
    assert json.loads(captured.out) == expected


def test_cli_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "alarms", str(BOTH), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "outputs": [
            {
                "command": "show chassis alarms",
                "reported_count": 1,
                "alarms": [
                    {
                        "time": "2026-12-21 03:05:51 UTC",
                        "alarm_class": "Major",
                        "description": "FPC 2 Major Errors",
                        "command": "show chassis alarms",
                    }
                ],
            },
            {
                "command": "show system alarms",
                "reported_count": 0,
                "alarms": [],
            },
        ],
        "major_only": False,
    }


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(BOTH.read_text(encoding="utf-8")))
    assert main(["parse", "alarms", "-"]) == 0
    assert capsys.readouterr().out.startswith("show chassis alarms: 1 alarm active\n")


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_random_text_is_one_error_line_not_a_traceback(
    fmt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "alarms", str(RANDOM), "--format", fmt]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: {REJECT}: no 'alarms currently active' line, "
        "'Alarm time  Class  Description' header or alarm rows found\n"
    )


def test_cli_unreadable_line_is_one_error_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bad.txt"
    path.write_text(
        "1 alarms currently active\n2026-12-21 06:42:17 UTC  Critical  FPC 2 Offline\n"
    )
    assert main(["parse", "alarms", str(path)]) == 1
    assert capsys.readouterr().err == (
        f"noctk: error: {path}: line 2: cannot read "
        "'2026-12-21 06:42:17 UTC  Critical  FPC 2 Offline'\n"
    )


# --- the --major flag -----------------------------------------------------


@pytest.mark.parametrize("order", ["after", "before"])
def test_cli_major_flag_on_mixed(
    order: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tail = [str(MIXED), "--major"] if order == "after" else ["--major", str(MIXED)]
    assert main(["parse", "alarms", *tail]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "show chassis alarms: 2 Major of 3 alarms active",
        "  TIME                     CLASS  DESCRIPTION",
        "  2026-12-21 06:42:17 UTC  Major  Fan Tray 1 Fan 3 Failed",
        "  2026-12-21 06:41:55 UTC  Major  PEM 2 Input Failure",
    ]


def test_cli_major_flag_on_both_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "alarms", str(BOTH), "--major"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "show chassis alarms: 1 Major of 1 alarm active",
        "  TIME                     CLASS  DESCRIPTION",
        "  2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors",
    ]


def test_cli_major_flag_when_there_is_none(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "alarms", str(NONE), "--major"]) == 0
    assert capsys.readouterr().out == "No Major alarms.\n"


def test_cli_major_flag_on_rows_without_a_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "rows.txt"
    path.write_text("2026-12-21 03:05:51 UTC  Major  FPC 2 Major Errors\n")
    assert main(["parse", "alarms", str(path), "--major"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == (
        "Alarms (no command line): 1 Major"
    )


def test_cli_json_with_major_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "alarms", str(MIXED), "--format", "json", "--major"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["major_only"] is True
    (output,) = data["outputs"]
    assert output["command"] == "show chassis alarms"
    assert output["reported_count"] == 3
    assert [a["description"] for a in output["alarms"]] == [
        "Fan Tray 1 Fan 3 Failed",
        "PEM 2 Input Failure",
    ]


def test_cli_major_flag_is_refused_by_other_parsers(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ["parse", "optics", str(DATA / "optics_10g_healthy.txt"), "--major"]
    assert main(args) == 2
    assert "the optics parser has no --major option" in capsys.readouterr().err


def test_cli_parse_help_describes_the_major_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["parse", "--help"])
    assert exc.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "--major alarms: show only Major alarms" in out
