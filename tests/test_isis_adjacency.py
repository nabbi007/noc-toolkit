import dataclasses
import json
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.parsers.isis_adjacency import (
    Adjacency,
    IsisAdjacencies,
    only_down,
    parse_isis_adjacency,
)
from noctk.registry import ParseError, discover_parsers, registry

DATA = Path(__file__).parent / "data"
HEALTHY = DATA / "isis_adjacency_healthy.txt"
STUCK = DATA / "isis_adjacency_stuck.txt"
DETAIL = DATA / "isis_adjacency_detail.txt"
RANDOM = DATA / "random_text.txt"
SAMPLES = [HEALTHY, STUCK, DETAIL]

HEADER = "Interface             System         L State        Hold (secs) SNPA\n"
NOT_ISIS = "not 'show isis adjacency' output"


def load(path: Path) -> IsisAdjacencies:
    return parse_isis_adjacency(path.read_text(encoding="utf-8"))


# --- healthy sample -------------------------------------------------------


def test_healthy_sample() -> None:
    assert load(HEALTHY) == IsisAdjacencies(
        adjacencies=(
            Adjacency("ae0.0", "core2-ams", 2, "Up", 24),
            Adjacency("ae1.0", "core1-fra", 2, "Up", 21),
            Adjacency("ae2.0", "core1-lon", 2, "Up", 26),
            Adjacency("et-0/1/0.0", "edge1-ams", 2, "Up", 19),
            Adjacency("et-0/1/1.0", "edge2-ams", 2, "Up", 22),
            Adjacency("xe-0/2/0.0", "rr1-ams", 2, "Up", 7, "2c:6b:f5:3a:91:c2"),
            Adjacency("xe-0/2/0.0", "rr2-ams", 2, "Up", 25, "2c:6b:f5:3a:a4:17"),
        )
    )


def test_healthy_sample_has_nothing_down() -> None:
    report = load(HEALTHY)
    assert all(adj.is_up for adj in report.adjacencies)
    assert only_down(report) == IsisAdjacencies(adjacencies=(), down_only=True)


# --- stuck sample ---------------------------------------------------------


def test_stuck_sample() -> None:
    assert load(STUCK).adjacencies == (
        Adjacency("ae0.0", "core1-fra", 2, "Up", 23),
        Adjacency("ae3.0", "core2-ams", 2, "Up", 20),
        Adjacency("et-0/1/0.0", "edge1-fra", 2, "Initializing", 25),
        Adjacency("et-0/1/1.0", "edge2-fra", 2, "Down", 0),
        Adjacency("xe-0/2/0.0", "rr1-fra", 2, "Up", 8, "2c:6b:f5:7e:10:c2"),
        Adjacency("xe-0/2/1.0", "1920.0000.2031", 2, "Up", 26),
    )


def test_stuck_sample_only_down_keeps_initializing_and_down() -> None:
    report = load(STUCK)
    filtered = only_down(report)
    assert filtered.down_only
    assert not report.down_only
    assert len(report.adjacencies) == 6
    assert [(adj.system, adj.state) for adj in filtered.adjacencies] == [
        ("edge1-fra", "Initializing"),
        ("edge2-fra", "Down"),
    ]


# --- detail sample --------------------------------------------------------


def test_detail_sample() -> None:
    assert load(DETAIL).adjacencies == (
        Adjacency("ae0.0", "core2-lon", 2, "Up", 22),
        Adjacency("ae2.0", "core1-ams", 2, "Up", 25),
        Adjacency("et-0/1/0.0", "edge1-lon", 2, "Initializing", 26),
        Adjacency("xe-0/2/0.0", "rr1-lon", 2, "Up", 7, "2c:6b:f5:9d:02:c2"),
        Adjacency("xe-0/2/1.0", "agg1-lon", 3, "Up", 20),
    )


def test_detail_sample_only_down() -> None:
    assert only_down(load(DETAIL)).adjacencies == (
        Adjacency("et-0/1/0.0", "edge1-lon", 2, "Initializing", 26),
    )


def test_detail_and_plain_forms_of_the_same_adjacencies_agree() -> None:
    plain = parse_isis_adjacency(
        HEADER
        + "ae0.0                 core2-lon      2  Up                   22\n"
        + "xe-0/2/0.0            rr1-lon        1  Down                  0"
        + "  2c:6b:f5:9d:02:c2\n"
    )
    detail = parse_isis_adjacency(
        "core2-lon\n"
        "  Interface: ae0.0, Level: 2, State: Up, Expires in 22 secs\n"
        "  Circuit type: 2, Speaks: IP, IPv6\n"
        "rr1-lon\n"
        "  Interface: xe-0/2/0.0, Level: 1, State: Down, Expires in 0 secs\n"
        "  Circuit type: 1, Speaks: IP, MAC address: 2c:6b:f5:9d:02:c2\n"
    )
    assert plain == detail


# --- format details -------------------------------------------------------


@pytest.mark.parametrize("state", ["New", "One-way", "Initializing", "Rejected"])
def test_every_state_other_than_up_counts_as_not_up(state: str) -> None:
    report = parse_isis_adjacency(f"ge-0/0/0.0  r1  2  {state}  12\n")
    (adj,) = report.adjacencies
    assert (adj.state, adj.is_up) == (state, False)
    assert only_down(report).adjacencies == (adj,)


def test_rows_without_the_header() -> None:
    report = parse_isis_adjacency(
        "noc@core1-ams> show isis adjacency | match Down\n"
        "et-0/1/1.0            edge2-fra      2  Down                  0\n"
    )
    assert report.adjacencies == (Adjacency("et-0/1/1.0", "edge2-fra", 2, "Down", 0),)


def test_long_system_name_that_pushes_the_columns() -> None:
    report = parse_isis_adjacency(
        HEADER + "ae0.0                 core2-ams.example.net 2  Up            24\n"
    )
    assert report.adjacencies[0].system == "core2-ams.example.net"


def test_text_before_the_output_and_more_prompts_are_ignored() -> None:
    for path, marker in ((STUCK, "et-0/1/0.0 "), (DETAIL, "edge1-lon\n")):
        text = path.read_text(encoding="utf-8")
        assert marker in text
        noisy = "Last login: today\nsome banner\n" + text.replace(
            marker, "---(more)---\n" + marker, 1
        )
        assert parse_isis_adjacency(noisy) == load(path)


@pytest.mark.parametrize("path", SAMPLES)
def test_windows_line_endings_are_accepted(path: Path) -> None:
    text = path.read_text(encoding="utf-8").replace("\n", "\r\n")
    assert parse_isis_adjacency(text) == load(path)


@pytest.mark.parametrize("path", SAMPLES)
def test_output_cut_off_at_any_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for end in range(len(lines) + 1):
        try:
            parse_isis_adjacency("\n".join(lines[:end]))
        except ParseError as exc:
            assert NOT_ISIS in str(exc) or "no 'Interface:' line" in str(exc)


# --- errors ---------------------------------------------------------------


def test_random_text_file_is_rejected() -> None:
    with pytest.raises(ParseError, match=NOT_ISIS):
        load(RANDOM)


@pytest.mark.parametrize(
    "path",
    sorted(p.name for p in DATA.glob("*.txt") if not p.name.startswith("isis_")),
)
def test_other_command_output_is_rejected(path: str) -> None:
    with pytest.raises(ParseError, match=NOT_ISIS):
        parse_isis_adjacency((DATA / path).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "text", ["", "\n\n", "ae0.0 is up\n", "Interface: ae0.0\n", "ae0.0 r1 4 Up 20\n"]
)
def test_text_without_adjacencies_is_rejected(text: str) -> None:
    with pytest.raises(ParseError, match=NOT_ISIS):
        parse_isis_adjacency(text)


def test_isis_not_running_has_its_own_message() -> None:
    text = "noc@edge1-lab> show isis adjacency\nIS-IS instance is not running\n"
    with pytest.raises(ParseError, match=r"^IS-IS is not running on this device$"):
        parse_isis_adjacency(text)


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ("ae0.0  r1  2  Up  24\nthis is not an adjacency\n", "line 3: cannot read"),
        ("ae0.0  r1  2  Up\n", "line 2: cannot read"),
        ("ae0.0  r1  2  Up  soon\n", "line 2: cannot read"),
        ("ae0.0  r1  5  Up  24\n", "line 2: cannot read"),
        ("ae0.0  r1  2  Up  24  0:5:85:8f:c8:bd  extra\n", "line 2: cannot read"),
    ],
)
def test_bad_rows_name_the_line(lines: str, expected: str) -> None:
    with pytest.raises(ParseError, match=expected):
        parse_isis_adjacency(HEADER + lines)


GOOD_BLOCK = "r1\n  Interface: ae0.0, Level: 2, State: Up, Expires in 22 secs\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            GOOD_BLOCK + "r2\n  Interface: ae1.0, Level: 2, State: Up\n",
            "line 4: cannot read 'Interface: ae1.0, Level: 2, State: Up'",
        ),
        (
            GOOD_BLOCK + "  Interface: ae1.0, Level: 2, State: Up, Expires in 9 secs\n",
            "line 3: cannot read",
        ),
        (
            "  Interface: ae1.0, Level: 2, State: Up, Expires in 9 secs\n",
            "line 1: cannot read",
        ),
        (
            GOOD_BLOCK + "r2\n  Priority: 0, Up/Down transitions: 1\nr3\n",
            "line 3: no 'Interface:' line for adjacency 'r2'",
        ),
        (GOOD_BLOCK + "r2\n", "line 3: no 'Interface:' line for adjacency 'r2'"),
    ],
)
def test_bad_detail_blocks_name_the_line(text: str, expected: str) -> None:
    with pytest.raises(ParseError, match=expected):
        parse_isis_adjacency(text)


# --- registration and CLI -------------------------------------------------


def test_registered_as_isis_adjacency_with_a_down_filter() -> None:
    discover_parsers()
    info = registry.get("isis-adjacency")
    assert info.command == "show isis adjacency"
    assert info.func is parse_isis_adjacency
    assert info.render is not None
    assert list(info.filters) == ["down"]


def test_cli_lists_isis_adjacency(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parsers"]) == 0
    rows = [line.split(maxsplit=1) for line in capsys.readouterr().out.splitlines()]
    assert ["isis-adjacency", "show isis adjacency"] in rows


def test_cli_text_for_healthy_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "isis-adjacency", str(HEALTHY)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "Adjacencies: 7  up: 7  not up: 0",
        "",
        "INTERFACE   SYSTEM     LEVEL  STATE  HOLD  SNPA",
        "ae0.0       core2-ams  2      Up     24",
        "ae1.0       core1-fra  2      Up     21",
        "ae2.0       core1-lon  2      Up     26",
        "et-0/1/0.0  edge1-ams  2      Up     19",
        "et-0/1/1.0  edge2-ams  2      Up     22",
        "xe-0/2/0.0  rr1-ams    2      Up     7     2c:6b:f5:3a:91:c2",
        "xe-0/2/0.0  rr2-ams    2      Up     25    2c:6b:f5:3a:a4:17",
    ]


def test_cli_text_for_stuck_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "isis-adjacency", str(STUCK)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Adjacencies: 6  up: 4  not up: 2",
        "",
        "INTERFACE   SYSTEM          LEVEL  STATE         HOLD  SNPA",
        "ae0.0       core1-fra       2      Up            23",
        "ae3.0       core2-ams       2      Up            20",
        "et-0/1/0.0  edge1-fra       2      Initializing  25",
        "et-0/1/1.0  edge2-fra       2      Down          0",
        "xe-0/2/0.0  rr1-fra         2      Up            8     2c:6b:f5:7e:10:c2",
        "xe-0/2/1.0  1920.0000.2031  2      Up            26",
    ]


def test_cli_text_for_detail_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "isis-adjacency", str(DETAIL)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Adjacencies: 5  up: 4  not up: 1",
        "",
        "INTERFACE   SYSTEM     LEVEL  STATE         HOLD  SNPA",
        "ae0.0       core2-lon  2      Up            22",
        "ae2.0       core1-ams  2      Up            25",
        "et-0/1/0.0  edge1-lon  2      Initializing  26",
        "xe-0/2/0.0  rr1-lon    2      Up            7     2c:6b:f5:9d:02:c2",
        "xe-0/2/1.0  agg1-lon   3      Up            20",
    ]


@pytest.mark.parametrize("order", ["after", "before"])
def test_cli_down_flag_for_stuck_sample(
    order: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tail = [str(STUCK), "--down"] if order == "after" else ["--down", str(STUCK)]
    assert main(["parse", "isis-adjacency", *tail]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "Adjacencies not Up: 2",
        "",
        "INTERFACE   SYSTEM     LEVEL  STATE         HOLD  SNPA",
        "et-0/1/0.0  edge1-fra  2      Initializing  25",
        "et-0/1/1.0  edge2-fra  2      Down          0",
    ]


def test_cli_down_flag_for_detail_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "isis-adjacency", str(DETAIL), "--down"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Adjacencies not Up: 1",
        "",
        "INTERFACE   SYSTEM     LEVEL  STATE         HOLD  SNPA",
        "et-0/1/0.0  edge1-lon  2      Initializing  26",
    ]


def test_cli_down_flag_when_everything_is_up(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "isis-adjacency", str(HEALTHY), "--down"]) == 0
    assert capsys.readouterr().out == "No adjacency is in a state other than Up.\n"


@pytest.mark.parametrize("path", SAMPLES)
def test_cli_json_matches_the_parsed_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "isis-adjacency", str(path), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    expected = json.loads(json.dumps(dataclasses.asdict(load(path))))
    assert json.loads(captured.out) == expected


def test_cli_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "isis-adjacency", str(HEALTHY), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"adjacencies", "down_only"}
    assert data["down_only"] is False
    assert data["adjacencies"][0] == {
        "interface": "ae0.0",
        "system": "core2-ams",
        "level": 2,
        "state": "Up",
        "hold": 24,
        "snpa": None,
    }
    assert data["adjacencies"][-1]["snpa"] == "2c:6b:f5:3a:a4:17"


def test_cli_json_with_down_flag(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["parse", "isis-adjacency", str(STUCK), "--format", "json", "--down"]
    assert main(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["down_only"] is True
    assert [(a["interface"], a["state"]) for a in data["adjacencies"]] == [
        ("et-0/1/0.0", "Initializing"),
        ("et-0/1/1.0", "Down"),
    ]


@pytest.mark.parametrize("extra", [[], ["--down"], ["--format", "json"]])
def test_cli_random_text_is_one_error_line_not_a_traceback(
    extra: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "isis-adjacency", str(RANDOM), *extra]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: not 'show isis adjacency' output: "
        "no 'Interface  System  L  State' header, adjacency rows or "
        "'Interface: ..., Level: ...' lines found\n"
    )


def test_cli_damaged_row_names_file_and_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bad.txt"
    path.write_text(HEADER + "ae0.0  r1  2  Up  24\ngarbage here\n")
    assert main(["parse", "isis-adjacency", str(path)]) == 1
    assert capsys.readouterr().err == (
        f"noctk: error: {path}: line 3: cannot read 'garbage here'\n"
    )


def test_cli_parse_help_describes_the_down_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["parse", "--help"])
    assert exc.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "isis-adjacency: show only the adjacencies that are not Up" in out
