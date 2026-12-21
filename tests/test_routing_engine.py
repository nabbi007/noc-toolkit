import dataclasses
import io
import json
from pathlib import Path

import pytest

from noctk.cli import main, move_bare_number_flags, run_parse
from noctk.parsers.routing_engine import (
    CpuSplit,
    RoutingEngine,
    RoutingEngineReport,
    only_busy,
    parse_routing_engine,
    parse_uptime,
)
from noctk.registry import FilterValueError, ParseError, discover_parsers, registry

DATA = Path(__file__).parent / "data"
SINGLE = DATA / "routing_engine_single_idle.txt"
DUAL = DATA / "routing_engine_dual.txt"
BUSY = DATA / "routing_engine_busy_master.txt"
RANDOM = DATA / "random_text.txt"
SAMPLES = [SINGLE, DUAL, BUSY]

DAY = 86400
REJECT = "not 'show chassis routing-engine' output"


def load(path: Path) -> RoutingEngineReport:
    return parse_routing_engine(path.read_text(encoding="utf-8"))


# --- single idle RE -------------------------------------------------------


def test_single_idle_re() -> None:
    (engine,) = load(SINGLE).routing_engines
    assert engine == RoutingEngine(
        slot=None,
        mastership=None,
        cpu_5sec=CpuSplit(user=1, background=0, kernel=2, interrupt=0, idle=97),
        cpu_1min=CpuSplit(user=1, background=0, kernel=2, interrupt=0, idle=97),
        cpu_5min=CpuSplit(user=1, background=0, kernel=1, interrupt=0, idle=98),
        cpu_15min=CpuSplit(user=1, background=0, kernel=1, interrupt=0, idle=98),
        memory_used_percent=41,
        temperature_c=37,
        cpu_temperature_c=47,
        uptime_seconds=171 * DAY + 13 * 3600 + 31 * 60 + 6,
        last_reboot_reason="Router rebooted after a normal shutdown.",
        model="RE-MX80",
        start_time="2026-07-02 22:14:09 UTC",
    )
    assert (engine.cpu_used_percent, engine.cpu_used_from) == (3, "1 min")
    assert engine.cpu is None
    assert not engine.is_busy()


# --- dual RE --------------------------------------------------------------


def test_dual_re_slots_and_mastership() -> None:
    engines = load(DUAL).routing_engines
    assert [(e.slot, e.mastership) for e in engines] == [(0, "Master"), (1, "Backup")]


def test_dual_re_master() -> None:
    master = load(DUAL).routing_engines[0]
    assert master.cpu_5sec == CpuSplit(
        user=4, background=0, kernel=3, interrupt=1, idle=92
    )
    assert (master.cpu_used_percent, master.cpu_used_from) == (7, "1 min")
    assert master.model == "RE-S-1800x4"
    assert master.start_time == "2026-09-14 03:20:01 UTC"
    assert master.cpu_15min == CpuSplit(
        user=3, background=0, kernel=2, interrupt=0, idle=95
    )
    assert master.memory_used_percent == 23
    assert (master.temperature_c, master.cpu_temperature_c) == (33, 42)
    assert master.uptime_seconds == 98 * DAY + 8 * 3600 + 27 * 60 + 14
    assert master.last_reboot_reason == "0x1:power cycle/failure"


def test_dual_re_backup_has_its_own_values() -> None:
    backup = load(DUAL).routing_engines[1]
    assert backup.cpu_5sec == CpuSplit(
        user=0, background=0, kernel=1, interrupt=0, idle=99
    )
    assert (backup.cpu_used_percent, backup.cpu_used_from) == (1, "1 min")
    assert backup.model == "RE-S-1800x4"
    assert backup.start_time == "2026-11-30 01:05:40 UTC"
    assert backup.cpu_15min == CpuSplit(
        user=0, background=0, kernel=0, interrupt=0, idle=100
    )
    assert backup.memory_used_percent == 17
    assert (backup.temperature_c, backup.cpu_temperature_c) == (31, 38)
    assert backup.uptime_seconds == 21 * DAY + 10 * 3600 + 41 * 60 + 35
    assert backup.last_reboot_reason == "Router rebooted after a normal shutdown."


def test_dual_re_neither_is_busy() -> None:
    assert not any(e.is_busy() for e in load(DUAL).routing_engines)


# --- busy master ----------------------------------------------------------


def test_busy_master_has_high_kernel_cpu() -> None:
    master, backup = load(BUSY).routing_engines
    assert (master.slot, master.mastership) == (0, "Master")
    assert master.cpu_5sec == CpuSplit(
        user=9, background=0, kernel=71, interrupt=12, idle=8
    )
    assert master.cpu_1min == CpuSplit(
        user=11, background=0, kernel=64, interrupt=10, idle=15
    )
    assert master.cpu_5min == CpuSplit(
        user=8, background=0, kernel=39, interrupt=6, idle=47
    )
    # 1 min average (85%), not the 5 sec reading (92%).
    assert (master.cpu_used_percent, master.cpu_used_from) == (85, "1 min")
    assert master.memory_used_percent == 54
    assert master.is_busy()
    assert backup.cpu_used_percent == 1
    assert not backup.is_busy()


# --- older and other layouts ----------------------------------------------

OLD_STYLE = """\
Routing Engine status:
  Slot 0:
    Current state                  Master
    Election priority              Master (default)
    Temperature                 45 degrees C / 113 degrees F
    CPU temperature             50 degrees C / 122 degrees F
    DRAM                      3584 MB
    Memory utilization          85 percent
    CPU utilization:
      User                       6 percent
      Background                 0 percent
      Kernel                     9 percent
      Interrupt                  1 percent
      Idle                      84 percent
    Model                          RE-S-2000
    Uptime                         1 day, 1 hour, 1 minute, 1 second
    Last reboot reason             0x2:watchdog
"""


def test_single_cpu_block_of_older_releases_is_the_cpu_reading() -> None:
    (engine,) = parse_routing_engine(OLD_STYLE).routing_engines
    assert engine.cpu == CpuSplit(user=6, background=0, kernel=9, interrupt=1, idle=84)
    assert (engine.cpu_5sec, engine.cpu_1min) == (None, None)
    assert (engine.cpu_5min, engine.cpu_15min) == (None, None)
    assert (engine.cpu_used_percent, engine.cpu_used_from) == (16, "no interval")
    assert engine.model == "RE-S-2000"
    assert engine.start_time is None
    assert engine.uptime_seconds == DAY + 3600 + 60 + 1
    assert engine.last_reboot_reason == "0x2:watchdog"
    assert engine.is_busy()  # Memory at 85%, CPU only 16%.


def test_total_memory_line_gives_the_memory_percent() -> None:
    (engine,) = parse_routing_engine(
        "Routing Engine status:\n"
        "    Temperature                 41 degrees C / 105 degrees F\n"
        "    Total memory              2048 MB Max   717 MB used ( 35 percent)\n"
        "      Control plane memory    1150 MB Max   564 MB used ( 49 percent)\n"
    ).routing_engines
    assert engine.memory_used_percent == 35
    assert engine.temperature_c == 41
    assert engine.cpu_temperature_c is None


def test_header_alone_leaves_everything_empty() -> None:
    (engine,) = parse_routing_engine("Routing Engine status:\n").routing_engines
    assert engine == RoutingEngine()
    assert (engine.cpu_used_percent, engine.cpu_used_from) == (None, None)
    assert not engine.is_busy(0)


def test_odd_values_are_left_empty() -> None:
    (engine,) = parse_routing_engine(
        "Routing Engine status:\n"
        "  Slot A:\n"
        "    Temperature                 hot\n"
        "    Memory utilization          lots\n"
        "    5 sec CPU utilization:\n"
        "      User                       ? percent\n"
        "    Uptime                         a long time\n"
    ).routing_engines
    assert engine == RoutingEngine(cpu_5sec=CpuSplit())
    assert (engine.cpu_used_percent, engine.cpu_used_from) == (None, None)


def test_cpu_used_without_an_idle_line_is_the_sum_of_the_rest() -> None:
    assert CpuSplit(user=10, kernel=30, interrupt=5).used == 45
    assert CpuSplit().used is None


def test_windows_line_endings_are_accepted() -> None:
    text = BUSY.read_text(encoding="utf-8").replace("\n", "\r\n")
    assert parse_routing_engine(text) == load(BUSY)


@pytest.mark.parametrize("path", SAMPLES)
def test_output_cut_off_at_any_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for end in range(len(lines) + 1):
        try:
            report = parse_routing_engine("\n".join(lines[:end]))
        except ParseError:
            assert end < 2  # Only before the first Routing Engine status line.
        else:
            assert report.routing_engines


@pytest.mark.parametrize("path", SAMPLES)
def test_dropping_any_single_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for skip in range(len(lines)):
        try:
            parse_routing_engine("\n".join(lines[:skip] + lines[skip + 1 :]))
        except ParseError:
            assert lines[skip] == "Routing Engine status:"
            assert lines.count("Routing Engine status:") == 1


# --- uptime ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("98 days, 8 hours, 27 minutes, 14 seconds", 98 * DAY + 30434),
        ("1 day, 1 hour, 1 minute, 1 second", 90061),
        ("14 minutes, 52 seconds", 892),
        ("3 hours, 5 seconds", 10805),
        ("41 seconds", 41),
        ("0 seconds", 0),
        ("", None),
        ("soon", None),
        ("3 weeks, 2 days", None),
        ("2 days, 2 days", None),
        ("-1 days", None),
    ],
)
def test_parse_uptime(text: str, expected: int | None) -> None:
    assert parse_uptime(text) == expected


# --- busy -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("idle", "memory", "percent", "expected"),
    [
        (21, 10, 80.0, False),  # 79% CPU
        (20, 10, 80.0, True),  # exactly 80% CPU
        (90, 79, 80.0, False),
        (90, 80, 80.0, True),  # exactly 80% memory
        (5, 10, 96.0, False),
        (5, 10, 95.0, True),
        (None, 90, 80.0, True),
        (10, None, 80.0, True),
        (None, None, 80.0, False),
    ],
)
def test_is_busy_at_or_above_the_threshold(
    idle: int | None, memory: int | None, percent: float, expected: bool
) -> None:
    cpu = None if idle is None else CpuSplit(idle=idle)
    engine = RoutingEngine(cpu_1min=cpu, memory_used_percent=memory)
    assert engine.is_busy(percent) is expected


@pytest.mark.parametrize(
    ("engine", "used", "source"),
    [
        (
            RoutingEngine(
                cpu_5sec=CpuSplit(idle=8),
                cpu_1min=CpuSplit(idle=40),
                cpu_5min=CpuSplit(idle=1),
                cpu_15min=CpuSplit(idle=2),
            ),
            60,
            "1 min",
        ),
        (
            RoutingEngine(cpu_5sec=CpuSplit(idle=8), cpu_5min=CpuSplit(idle=1)),
            92,
            "5 sec",
        ),
        # A 1 min block with no figures in it does not count as being there.
        (RoutingEngine(cpu_5sec=CpuSplit(idle=8), cpu_1min=CpuSplit()), 92, "5 sec"),
        (RoutingEngine(cpu=CpuSplit(idle=30)), 70, "no interval"),
        (
            RoutingEngine(cpu_5min=CpuSplit(idle=1), cpu_15min=CpuSplit(idle=2)),
            None,
            None,
        ),
        (RoutingEngine(), None, None),
    ],
)
def test_cpu_used_is_the_1_min_average_then_5_sec(
    engine: RoutingEngine, used: int | None, source: str | None
) -> None:
    assert (engine.cpu_used_percent, engine.cpu_used_from) == (used, source)


def test_busy_goes_by_the_1_min_average_not_the_5_sec_spike() -> None:
    spike = RoutingEngine(cpu_5sec=CpuSplit(idle=2), cpu_1min=CpuSplit(idle=60))
    assert not spike.is_busy()
    sustained = RoutingEngine(cpu_5sec=CpuSplit(idle=90), cpu_1min=CpuSplit(idle=15))
    assert sustained.is_busy()


def test_cpu_used_cannot_be_passed_in() -> None:
    with pytest.raises(TypeError):
        RoutingEngine(cpu_used_percent=5)  # type: ignore[call-arg]


def test_missing_1_min_block_falls_back_to_5_sec_when_parsing() -> None:
    lines = BUSY.read_text(encoding="utf-8").splitlines()
    start = lines.index("    1 min CPU utilization:")
    master = parse_routing_engine(
        "\n".join(lines[:start] + lines[start + 6 :])
    ).routing_engines[0]
    assert master.cpu_1min is None
    assert (master.cpu_used_percent, master.cpu_used_from) == (92, "5 sec")


def test_only_busy_keeps_the_busy_master_by_default() -> None:
    report = load(BUSY)
    filtered = only_busy(report)
    assert [e.slot for e in filtered.routing_engines] == [0]
    assert filtered.busy_percent == 80.0
    assert report.busy_percent is None
    assert len(report.routing_engines) == 2


@pytest.mark.parametrize("path", [SINGLE, DUAL])
def test_only_busy_drops_idle_res(path: Path) -> None:
    assert only_busy(load(path)).routing_engines == ()


@pytest.mark.parametrize(
    ("percent", "slots"), [(86.0, []), (85.0, [0]), (18.0, [0, 1]), (0.0, [0, 1])]
)
def test_only_busy_with_another_threshold(percent: float, slots: list[int]) -> None:
    filtered = only_busy(load(BUSY), percent)
    assert [e.slot for e in filtered.routing_engines] == slots
    assert filtered.busy_percent == percent


@pytest.mark.parametrize("percent", [-1.0, 100.5, float("inf"), float("nan")])
def test_only_busy_refuses_a_threshold_that_is_not_a_percentage(
    percent: float,
) -> None:
    with pytest.raises(FilterValueError, match="not a percentage between 0 and 100"):
        only_busy(load(BUSY), percent)


# --- errors ---------------------------------------------------------------


def test_random_text_file_is_rejected() -> None:
    with pytest.raises(ParseError, match=REJECT):
        load(RANDOM)


@pytest.mark.parametrize(
    "name",
    [
        "interfaces_extensive_errors.txt",
        "optics_10g_healthy.txt",
        "bgp_summary_healthy.txt",
    ],
)
def test_other_command_output_is_rejected(name: str) -> None:
    with pytest.raises(ParseError, match=REJECT):
        load(DATA / name)


@pytest.mark.parametrize("text", ["", "\n\n", "Routing Engine status: fine\n"])
def test_text_without_a_routing_engine_is_rejected(text: str) -> None:
    with pytest.raises(ParseError, match=REJECT):
        parse_routing_engine(text)


# --- registration and CLI -------------------------------------------------


def test_registered_as_routing_engine() -> None:
    discover_parsers()
    info = registry.get("routing-engine")
    assert info.command == "show chassis routing-engine"
    assert info.func is parse_routing_engine
    assert info.render is not None
    assert list(info.filters) == ["busy"]
    assert info.filters["busy"].default == 80.0


def test_cli_text_for_single_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "routing-engine", str(SINGLE)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "RE",
        "  CPU used:         3% (1 min)",
        "  Memory used:      41%",
        "  Temperature:      37 C",
        "  CPU temperature:  47 C",
        "  Uptime:           14823066s (171d 13:31:06)",
        "  Start time:       2026-07-02 22:14:09 UTC",
        "  Last reboot:      Router rebooted after a normal shutdown.",
        "  Model:            RE-MX80",
        "",
        "  CPU %   USER  BACKGROUND  KERNEL  INTERRUPT  IDLE",
        "  5 sec   1     0           2       0          97",
        "  1 min   1     0           2       0          97",
        "  5 min   1     0           1       0          98",
        "  15 min  1     0           1       0          98",
    ]


def test_cli_text_for_dual_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "routing-engine", str(DUAL)]) == 0
    first, second = capsys.readouterr().out.split("\n\nRE1")
    assert first.splitlines()[:3] == [
        "RE0  Master",
        "  CPU used:         7% (1 min)",
        "  Memory used:      23%",
    ]
    assert second.splitlines()[0] == "  Backup"
    assert "  Uptime:           1852895s (21d 10:41:35)" in second.splitlines()
    assert "BUSY" not in first + second


def test_cli_text_for_busy_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "routing-engine", str(BUSY)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "RE0  Master  BUSY"
    assert lines[1] == "  CPU used:         85% (1 min)"
    assert "  5 sec   9     0           71      12         8" in lines
    assert "  1 min   11    0           64      10         15" in lines
    assert "  Start time:       2026-10-19 02:11:48 UTC" in lines
    assert "  Model:            RE-S-1800x4" in lines
    assert "RE1  Backup" in lines


def test_cli_text_for_a_header_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bare.txt"
    path.write_text("Routing Engine status:\n")
    assert main(["parse", "routing-engine", str(path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["RE", "  CPU used:         -"]
    assert lines[-3:] == [
        "  Start time:       -",
        "  Last reboot:      -",
        "  Model:            -",
    ]


def test_cli_text_for_an_older_release_with_one_cpu_block(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "old.txt"
    path.write_text(OLD_STYLE)
    assert main(["parse", "routing-engine", str(path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["RE0  Master  BUSY", "  CPU used:         16% (no interval)"]
    assert lines[-2:] == [
        "  CPU %        USER  BACKGROUND  KERNEL  INTERRUPT  IDLE",
        "  no interval  6     0           9       1          84",
    ]


def test_cli_text_falls_back_to_5_sec_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = BUSY.read_text(encoding="utf-8").splitlines()
    start = lines.index("    1 min CPU utilization:")
    path = tmp_path / "no_1min.txt"
    path.write_text("\n".join(lines[:start] + lines[start + 6 :]))
    assert main(["parse", "routing-engine", str(path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "  CPU used:         92% (5 sec)"
    assert not any(line.startswith("  1 min ") for line in out[:14])


@pytest.mark.parametrize("path", SAMPLES)
def test_cli_json_matches_the_parsed_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "routing-engine", str(path), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    expected = json.loads(json.dumps(dataclasses.asdict(load(path))))
    assert json.loads(captured.out) == expected


def test_cli_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["parse", "routing-engine", str(BUSY), "--format", "json", "--busy"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "routing_engines": [
            {
                "slot": 0,
                "mastership": "Master",
                "cpu_5sec": {
                    "user": 9,
                    "background": 0,
                    "kernel": 71,
                    "interrupt": 12,
                    "idle": 8,
                },
                "cpu_1min": {
                    "user": 11,
                    "background": 0,
                    "kernel": 64,
                    "interrupt": 10,
                    "idle": 15,
                },
                "cpu_5min": {
                    "user": 8,
                    "background": 0,
                    "kernel": 39,
                    "interrupt": 6,
                    "idle": 47,
                },
                "cpu_15min": {
                    "user": 5,
                    "background": 0,
                    "kernel": 18,
                    "interrupt": 3,
                    "idle": 74,
                },
                "memory_used_percent": 54,
                "temperature_c": 44,
                "cpu_temperature_c": 61,
                "uptime_seconds": 63 * DAY + 9 * 3600 + 12 * 60 + 3,
                "last_reboot_reason": "0x1:power cycle/failure",
                "model": "RE-S-1800x4",
                "start_time": "2026-10-19 02:11:48 UTC",
                "cpu": None,
                "cpu_used_percent": 85,
                "cpu_used_from": "1 min",
            }
        ],
        "busy_percent": 80.0,
    }


def test_cli_json_without_busy_has_no_threshold(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "routing-engine", str(SINGLE), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["busy_percent"] is None
    assert data["routing_engines"][0]["slot"] is None
    assert data["routing_engines"][0]["mastership"] is None


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(BUSY.read_text(encoding="utf-8")))
    assert main(["parse", "routing-engine", "--busy", "-"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("RE0  Master  BUSY\n")
    assert "RE1" not in out


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_random_text_is_one_error_line_not_a_traceback(
    fmt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "routing-engine", str(RANDOM), "--format", fmt]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: {REJECT}: no 'Routing Engine status:' line found\n"
    )


# --- the --busy flag ------------------------------------------------------


@pytest.mark.parametrize(
    "tail",
    [
        [str(BUSY), "--busy"],
        ["--busy", str(BUSY)],
        [str(BUSY), "--busy", "80"],
        ["--busy", "80", str(BUSY)],
        ["--busy=80", str(BUSY)],
        ["--busy", str(BUSY), "--format", "text"],
    ],
)
def test_cli_busy_flag_shows_only_the_busy_master(
    tail: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "routing-engine", *tail]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.startswith("RE0  Master  BUSY\n")
    assert "RE1" not in captured.out


@pytest.mark.parametrize("path", [SINGLE, DUAL])
def test_cli_busy_flag_when_nothing_is_busy(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "routing-engine", str(path), "--busy"]) == 0
    assert capsys.readouterr().out == (
        "No Routing Engine at or above 80% CPU or memory.\n"
    )


def test_cli_busy_with_a_higher_threshold_hides_the_master(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "routing-engine", "--busy", "92.5", str(BUSY)]) == 0
    assert capsys.readouterr().out == (
        "No Routing Engine at or above 92.5% CPU or memory.\n"
    )


def test_cli_busy_with_a_lower_threshold_marks_what_it_kept(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "routing-engine", str(DUAL), "--busy", "20"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("RE0  Master  BUSY\n")  # Memory 23%.
    assert "RE1" not in out


def test_cli_json_with_busy_threshold(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["parse", "routing-engine", str(BUSY), "--format", "json", "--busy", "10"]
    assert main(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["busy_percent"] == 10.0
    assert [e["slot"] for e in data["routing_engines"]] == [0, 1]


@pytest.mark.parametrize("value", ["150", "-5", "nan"])
def test_cli_busy_threshold_must_be_a_percentage(
    value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "routing-engine", str(BUSY), f"--busy={value}"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("noctk: error: --busy: ")
    assert captured.err.endswith("is not a percentage between 0 and 100\n")


def test_cli_busy_threshold_must_be_a_number(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["parse", "routing-engine", str(BUSY), "--busy=high"])
    assert exc.value.code == 2
    assert "argument --busy: invalid float value: 'high'" in capsys.readouterr().err


def test_cli_busy_flag_is_refused_by_other_parsers(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ["parse", "optics", str(DATA / "optics_10g_healthy.txt"), "--busy"]
    assert main(args) == 2
    assert "the optics parser has no --busy option" in capsys.readouterr().err


def test_run_parse_refuses_a_number_for_a_plain_filter(
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = str(DATA / "optics_10g_healthy.txt")
    assert run_parse("optics", path, "text", ["warn"], {"warn": 5.0}) == 2
    assert capsys.readouterr().err == (
        "noctk: error: the optics parser's --warn takes no number\n"
    )


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["parse", "x", "--busy", "f.txt"], ["parse", "x", "f.txt", "--busy"]),
        (
            ["parse", "x", "--busy", "90", "f.txt"],
            ["parse", "x", "--busy", "90", "f.txt"],
        ),
        (["parse", "x", "f.txt", "--busy"], ["parse", "x", "f.txt", "--busy"]),
        (["parse", "x", "--busy=90", "f.txt"], ["parse", "x", "--busy=90", "f.txt"]),
        (["parse", "x", "--busy", "-"], ["parse", "x", "-", "--busy"]),
        (
            ["parse", "x", "--busy", "--format", "json", "f.txt"],
            ["parse", "x", "--format", "json", "f.txt", "--busy"],
        ),
        (["parse", "x", "--warn", "f.txt"], ["parse", "x", "--warn", "f.txt"]),
        ([], []),
    ],
)
def test_move_bare_number_flags(argv: list[str], expected: list[str]) -> None:
    assert move_bare_number_flags(argv) == expected


def test_cli_parse_help_describes_the_busy_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["parse", "--help"])
    assert exc.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert (
        "--busy [NUMBER] routing-engine: show only Routing Engines with CPU or "
        "memory at or above NUMBER percent (default 80)"
    ) in out
