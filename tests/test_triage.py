import dataclasses
import io
import json
from collections.abc import Callable
from pathlib import Path

import pytest

import noctk.triage
from noctk.cli import main, run_triage
from noctk.parsers.bgp_neighbor import BgpNeighborReport, parse_bgp_neighbor
from noctk.parsers.bgp_summary import BgpSummary, parse_bgp_summary
from noctk.registry import ParseError
from noctk.triage import (
    FLAP_COUNT,
    NEIGHBOR,
    SUMMARY,
    TRIAGES,
    BgpTriage,
    PeerProblem,
    render_bgp_triage,
    rules_text,
    triage_bgp,
)

DATA = Path(__file__).parent / "data"
SUMMARY_HEALTHY = DATA / "bgp_summary_healthy.txt"
SUMMARY_FLAPPING = DATA / "bgp_summary_flapping.txt"
SUMMARY_STUCK = DATA / "bgp_summary_stuck.txt"
NEIGHBOR_HEALTHY = DATA / "bgp_neighbor_healthy.txt"
NEIGHBOR_FLAPPING = DATA / "bgp_neighbor_flapping.txt"
NEIGHBOR_STUCK = DATA / "bgp_neighbor_stuck.txt"
RANDOM = DATA / "random_text.txt"
SAMPLES = [
    SUMMARY_HEALTHY,
    SUMMARY_FLAPPING,
    SUMMARY_STUCK,
    NEIGHBOR_HEALTHY,
    NEIGHBOR_FLAPPING,
    NEIGHBOR_STUCK,
]

REJECT = "not 'show bgp summary' or 'show bgp neighbor' output"

SUMMARY_RULES = (
    "Rules: down = any state but Established; "
    "flapping = 3 or more flaps and up less than 24h; "
    "no accepted prefixes = Established with 0 accepted across all tables."
)
NEIGHBOR_RULES = (
    "Rules: down = any state but Established; "
    "flapping = 3 or more flaps (this output has no up time to check); "
    "no accepted prefixes = Established with 0 accepted across all tables."
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def triage(path: Path) -> BgpTriage:
    return triage_bgp(read(path))


def ranked(result: BgpTriage) -> list[tuple[int, str, str, str]]:
    return [(p.rank, p.address, p.problem, p.reason) for p in result.problems]


# --- show bgp summary samples ---------------------------------------------


def test_summary_healthy_has_no_problems() -> None:
    assert triage(SUMMARY_HEALTHY) == BgpTriage(SUMMARY, 6, ())


def test_summary_flapping_down_peer_comes_before_the_flapping_one() -> None:
    assert ranked(triage(SUMMARY_FLAPPING)) == [
        (1, "198.51.100.61", "down", "Active for 38, 12 flaps"),
        (2, "192.0.2.45", "flapping", "37 flaps, up 1:12"),
    ]


def test_summary_flapping_problem_fields() -> None:
    down = triage(SUMMARY_FLAPPING).problems[0]
    assert down == PeerProblem(
        rank=1,
        address="198.51.100.61",
        asn=65040,
        description=None,
        problem="down",
        state="Active",
        last_up_down="38",
        flaps=12,
        last_error=None,
        reason="Active for 38, 12 flaps",
    )


def test_summary_stuck_most_recently_down_first() -> None:
    result = triage(SUMMARY_STUCK)
    assert result.peer_count == 5
    assert ranked(result) == [
        (1, "198.51.100.33", "down", "Connect for 47:12, 2 flaps"),
        (2, "192.0.2.21", "down", "Active for 3:41:07"),
    ]


def test_summary_single_old_flap_is_not_flapping() -> None:
    # 203.0.113.2 in the stuck sample: 1 flap, up 4 days.
    assert "203.0.113.2" not in [p.address for p in triage(SUMMARY_STUCK).problems]


# --- show bgp neighbor samples --------------------------------------------


def test_neighbor_healthy_has_no_problems() -> None:
    assert triage(NEIGHBOR_HEALTHY) == BgpTriage(NEIGHBOR, 2, ())


def test_neighbor_flapping_uses_the_last_error() -> None:
    result = triage(NEIGHBOR_FLAPPING)
    assert ranked(result) == [
        (1, "198.51.100.61", "down", "Active, last error Cease, 12 flaps"),
        (2, "192.0.2.45", "flapping", "37 flaps, last error Cease"),
    ]
    assert [p.description for p in result.problems] == [None, "CUSTOMER-B site 2"]
    assert [p.last_error for p in result.problems] == ["Cease", "Cease"]


def test_neighbor_stuck() -> None:
    assert triage(NEIGHBOR_STUCK) == BgpTriage(
        command=NEIGHBOR,
        peer_count=1,
        problems=(
            PeerProblem(
                rank=1,
                address="192.0.2.21",
                asn=64521,
                description="TRANSIT-B backup link",
                problem="down",
                state="Active",
                last_up_down=None,
                flaps=3,
                last_error="Hold Timer Expired Error",
                reason="Active, last error Hold Timer Expired Error, 3 flaps",
            ),
        ),
    )


def test_neighbor_last_error_none_is_left_out_of_the_reason() -> None:
    text = read(NEIGHBOR_HEALTHY).replace("State: Established", "State: Connect", 1)
    (problem,) = triage_bgp(text).problems
    assert problem.last_error is None
    assert problem.reason == "Connect"


# --- zero accepted prefixes -----------------------------------------------


def test_summary_established_with_zero_accepted() -> None:
    text = read(SUMMARY_HEALTHY).replace("188/318/318/0", "0/318/0/0")
    assert ranked(triage_bgp(text)) == [
        (
            1,
            "198.51.100.9",
            "no-accepted-prefixes",
            "Established but 0 of 318 received prefixes accepted",
        )
    ]


def test_summary_established_receiving_nothing() -> None:
    text = read(SUMMARY_HEALTHY).replace("188/318/318/0", "0/0/0/0")
    (problem,) = triage_bgp(text).problems
    assert problem.reason == "Established but no prefixes received"


def test_summary_zero_accepted_is_summed_over_tables() -> None:
    # inet6.0 accepts nothing, but a second table still accepts 10.
    text = read(SUMMARY_HEALTHY).replace(
        "  inet6.0: 98/140/140/0", "  inet6.0: 0/140/0/0\n  inet.0: 5/10/10/0"
    )
    assert triage_bgp(text).problems == ()


def test_neighbor_established_with_zero_accepted() -> None:
    text = read(NEIGHBOR_HEALTHY).replace(
        "Accepted prefixes:            904", "Accepted prefixes:            0"
    )
    assert ranked(triage_bgp(text)) == [
        (
            1,
            "192.0.2.1",
            "no-accepted-prefixes",
            "Established but 0 of 904 received prefixes accepted",
        )
    ]


def test_neighbor_established_without_tables_is_not_zero_accepted() -> None:
    text = (
        "Peer: 192.0.2.9+179 AS 65001 Local: 192.0.2.10+51000 AS 64600\n"
        "  Type: External    State: Established    Flags: <Sync>\n"
    )
    assert triage_bgp(text).problems == ()


# --- ranking rules --------------------------------------------------------

THREE_KINDS = """\
Groups: 1 Peers: 5 Down peers: 2
Table          Tot Paths  Act Paths Suppressed    History Damp State    Pending
inet.0               100        100          0          0          0          0
Peer          AS  InPkt OutPkt OutQ Flaps Last Up/Dwn State|#Active/Received...
192.0.2.1  65001    100    100    0     0    1:00:00 0/50/0/0
192.0.2.2  65002    100    100    0     4      10:00 10/10/10/0
192.0.2.3  65003    100    100    0     9      20:00 10/10/10/0
192.0.2.4  65004      0      0    0     0 2d 0:00:00 Active
192.0.2.5  65005      0      0    0     1       5:00 Idle
"""


def test_down_then_flapping_then_zero_accepted() -> None:
    assert [(p.address, p.problem) for p in triage_bgp(THREE_KINDS).problems] == [
        ("192.0.2.5", "down"),  # Down 5 minutes: more recent than 2 days.
        ("192.0.2.4", "down"),
        ("192.0.2.3", "flapping"),  # 9 flaps before 4.
        ("192.0.2.2", "flapping"),
        ("192.0.2.1", "no-accepted-prefixes"),
    ]
    assert [p.rank for p in triage_bgp(THREE_KINDS).problems] == [1, 2, 3, 4, 5]


def test_down_and_flapping_peer_is_listed_once_as_down() -> None:
    problems = triage(SUMMARY_FLAPPING).problems
    assert [p.address for p in problems].count("198.51.100.61") == 1


@pytest.mark.parametrize(
    ("flaps", "up", "listed"),
    [
        (FLAP_COUNT - 1, "1:12", False),
        (FLAP_COUNT, "1:12", True),
        (37, "23:59:59", True),
        (37, "1d 0:00:00", False),  # Stable for a day: the count is history.
        (37, "11w2d 6:30:44", False),
    ],
)
def test_summary_flapping_needs_enough_flaps_and_a_recent_change(
    flaps: int, up: str, listed: bool
) -> None:
    text = read(SUMMARY_FLAPPING).replace(
        "37           1:12 2/15/15/0", f"{flaps} {up} 2/15/15/0"
    )
    addresses = [p.address for p in triage_bgp(text).problems]
    assert ("192.0.2.45" in addresses) is listed


@pytest.mark.parametrize(
    ("flaps", "listed"), [(FLAP_COUNT - 1, False), (FLAP_COUNT, True)]
)
def test_neighbor_flapping_goes_by_the_count_alone(flaps: int, listed: bool) -> None:
    text = read(NEIGHBOR_HEALTHY).replace(
        "Number of flaps: 0", f"Number of flaps: {flaps}", 1
    )
    assert bool(triage_bgp(text).problems) is listed


def test_neighbor_without_a_state_line_is_not_judged() -> None:
    text = "Peer: 192.0.2.9 AS 65001\n  Number of flaps: 9\n"
    result = triage_bgp(text)
    assert (result.peer_count, result.problems) == (1, ())


# --- reuse of the parsers -------------------------------------------------


@pytest.mark.parametrize(
    ("path", "used", "unused"),
    [
        (SUMMARY_STUCK, "parse_bgp_summary", "parse_bgp_neighbor"),
        (NEIGHBOR_STUCK, "parse_bgp_neighbor", "parse_bgp_summary"),
    ],
)
def test_only_the_matching_parser_runs_and_only_once(
    path: Path, used: str, unused: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real: dict[str, Callable[[str], BgpSummary | BgpNeighborReport]] = {
        "parse_bgp_summary": parse_bgp_summary,
        "parse_bgp_neighbor": parse_bgp_neighbor,
    }

    def counting(name: str) -> Callable[[str], BgpSummary | BgpNeighborReport]:
        def wrapped(text: str) -> BgpSummary | BgpNeighborReport:
            calls.append(name)
            return real[name](text)

        return wrapped

    for name in real:
        monkeypatch.setattr(noctk.triage, name, counting(name))
    assert triage(path).problems
    assert calls == [used]
    assert unused not in calls


# --- errors ---------------------------------------------------------------


def test_random_text_is_rejected() -> None:
    with pytest.raises(ParseError, match=REJECT):
        triage(RANDOM)


@pytest.mark.parametrize(
    "name", ["optics_10g_healthy.txt", "routing_engine_dual.txt", "alarms_mixed.txt"]
)
def test_other_command_output_is_rejected(name: str) -> None:
    with pytest.raises(ParseError, match=REJECT):
        triage(DATA / name)


def test_bgp_not_running() -> None:
    with pytest.raises(ParseError, match=r"^BGP is not running on this device$"):
        triage_bgp("noc@r1> show bgp summary\nerror: BGP is not running\n")


def test_both_outputs_in_one_file_are_refused() -> None:
    text = read(SUMMARY_HEALTHY) + read(NEIGHBOR_HEALTHY)
    with pytest.raises(ParseError, match=r"holds both .* triage one at a time"):
        triage_bgp(text)


def test_the_parsers_own_errors_come_through() -> None:
    text = read(SUMMARY_STUCK).replace("65020", "AS65020")
    with pytest.raises(ParseError, match="cannot read the peer line"):
        triage_bgp(text)


# --- text output ----------------------------------------------------------


def test_render_one_line_when_one_peer_is_healthy() -> None:
    assert render_bgp_triage(BgpTriage(NEIGHBOR, 1, ())) == (
        "show bgp neighbor: the only peer is healthy. " + NEIGHBOR_RULES
    )


def test_rules_text_follows_the_thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(noctk.triage, "FLAP_COUNT", 5)
    monkeypatch.setattr(noctk.triage, "RECENT_SECONDS", 12 * 3600)
    assert "flapping = 5 or more flaps and up less than 12h;" in rules_text(SUMMARY)
    assert "flapping = 5 or more flaps (this output" in rules_text(NEIGHBOR)


def test_rules_are_not_printed_when_there_are_problems() -> None:
    assert "Rules:" not in render_bgp_triage(triage(SUMMARY_STUCK))


@pytest.mark.parametrize(
    ("printed", "reason"),
    [
        ("2w1d 11:40:02", "Active for 2w1d 11:40:02"),
        ("28w4d21h", "Active for 28w4d21h"),
        ("3:21:05", "Active for 3:21:05"),
    ],
)
def test_down_time_is_quoted_as_junos_printed_it(printed: str, reason: str) -> None:
    text = read(SUMMARY_STUCK).replace("3:41:07 Active", f"{printed} Active")
    reasons = [p.reason for p in triage_bgp(text).problems]
    assert reason in reasons


def test_render_summary_with_no_peers() -> None:
    assert render_bgp_triage(BgpTriage(SUMMARY, 0, ())) == (
        "show bgp summary: no peers in the output."
    )


def test_render_leaves_out_the_description_column_when_empty() -> None:
    lines = render_bgp_triage(triage(SUMMARY_STUCK)).splitlines()
    assert "DESCRIPTION" not in lines[1]


def test_triages_table() -> None:
    assert list(TRIAGES) == ["bgp"]
    assert TRIAGES["bgp"].run is triage_bgp
    assert TRIAGES["bgp"].render is render_bgp_triage


# --- CLI ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "line"),
    [
        (
            SUMMARY_HEALTHY,
            "show bgp summary: all 6 peers are healthy. " + SUMMARY_RULES,
        ),
        (
            NEIGHBOR_HEALTHY,
            "show bgp neighbor: all 2 peers are healthy. " + NEIGHBOR_RULES,
        ),
    ],
)
def test_cli_healthy_file_prints_one_line(
    path: Path, line: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["triage", "bgp", str(path)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == line + "\n"


def test_cli_text_for_summary_flapping(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["triage", "bgp", str(SUMMARY_FLAPPING)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "show bgp summary: 2 problem peers of 4, worst first",
        "  #  PEER           AS     PROBLEM   REASON",
        "  1  198.51.100.61  65040  down      Active for 38, 12 flaps",
        "  2  192.0.2.45     64531  flapping  37 flaps, up 1:12",
    ]


def test_cli_text_for_summary_stuck(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["triage", "bgp", str(SUMMARY_STUCK)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "show bgp summary: 2 problem peers of 5, worst first",
        "  #  PEER           AS     PROBLEM  REASON",
        "  1  198.51.100.33  65020  down     Connect for 47:12, 2 flaps",
        "  2  192.0.2.21     64521  down     Active for 3:41:07",
    ]


def test_cli_text_for_neighbor_flapping(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["triage", "bgp", str(NEIGHBOR_FLAPPING)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "show bgp neighbor: 2 problem peers of 2, worst first",
        "  #  PEER           AS     DESCRIPTION        PROBLEM   REASON",
        "  1  198.51.100.61  65040  -                  down      "
        "Active, last error Cease, 12 flaps",
        "  2  192.0.2.45     64531  CUSTOMER-B site 2  flapping  "
        "37 flaps, last error Cease",
    ]


def test_cli_text_for_neighbor_stuck(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["triage", "bgp", str(NEIGHBOR_STUCK)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "show bgp neighbor: 1 problem peer of 1, worst first",
        "  #  PEER        AS     DESCRIPTION            PROBLEM  REASON",
        "  1  192.0.2.21  64521  TRANSIT-B backup link  down     "
        "Active, last error Hold Timer Expired Error, 3 flaps",
    ]


@pytest.mark.parametrize("path", SAMPLES)
def test_cli_json_matches_the_triage_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["triage", "bgp", str(path), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    expected = json.loads(json.dumps(dataclasses.asdict(triage(path))))
    assert json.loads(captured.out) == expected


def test_cli_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["triage", "bgp", str(NEIGHBOR_STUCK), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "command": "show bgp neighbor",
        "peer_count": 1,
        "problems": [
            {
                "rank": 1,
                "address": "192.0.2.21",
                "asn": 64521,
                "description": "TRANSIT-B backup link",
                "problem": "down",
                "state": "Active",
                "last_up_down": None,
                "flaps": 3,
                "last_error": "Hold Timer Expired Error",
                "reason": "Active, last error Hold Timer Expired Error, 3 flaps",
            }
        ],
    }


def test_cli_json_for_a_healthy_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["triage", "bgp", str(SUMMARY_HEALTHY), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "command": "show bgp summary",
        "peer_count": 6,
        "problems": [],
    }


def test_cli_format_comes_from_the_config(
    fake_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (fake_home / ".noctk.toml").write_text('output_format = "json"\n')
    assert main(["triage", "bgp", str(SUMMARY_HEALTHY)]) == 0
    assert json.loads(capsys.readouterr().out)["peer_count"] == 6


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(read(SUMMARY_STUCK)))
    assert main(["triage", "bgp", "-"]) == 0
    assert capsys.readouterr().out.startswith("show bgp summary: 2 problem peers")


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_random_text_is_one_error_line(
    fmt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["triage", "bgp", str(RANDOM), "--format", fmt]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: {REJECT}: no 'Groups: ... Peers: ...' line "
        "or 'Peer: <address> AS ...' line found\n"
    )


def test_cli_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "nope.txt"
    assert main(["triage", "bgp", str(missing)]) == 2
    assert capsys.readouterr().err.startswith(
        f"noctk: error: {missing}: cannot read file:"
    )


def test_cli_unknown_triage_is_refused_by_argparse(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["triage", "isis", str(SUMMARY_STUCK)])
    assert exc.value.code == 2
    assert "invalid choice: 'isis'" in capsys.readouterr().err


def test_run_triage_unknown_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_triage("isis", str(SUMMARY_STUCK), "text") == 2
    assert capsys.readouterr().err == (
        "noctk: error: no triage named 'isis' (available: bgp)\n"
    )


def test_run_triage_unsupported_format(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_triage("bgp", str(SUMMARY_STUCK), "md") == 2
    assert "triage cannot print 'md' output yet" in capsys.readouterr().err


def test_cli_triage_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["triage", "--help"])
    assert exc.value.code == 0
    assert "what to triage: bgp" in " ".join(capsys.readouterr().out.split())
