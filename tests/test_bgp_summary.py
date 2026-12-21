import io
import json
import logging
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.parsers.bgp_summary import (
    BgpSummary,
    PeerRoutes,
    RibTotals,
    parse_bgp_summary,
)
from noctk.registry import ParseError, discover_parsers, registry

DATA = Path(__file__).parent / "data"
HEALTHY = DATA / "bgp_summary_healthy.txt"
STUCK = DATA / "bgp_summary_stuck.txt"
FLAPPING = DATA / "bgp_summary_flapping.txt"

PEER_HEADER = (
    "Peer                     AS      InPkt     OutPkt    OutQ   Flaps "
    "Last Up/Dwn State|#Active/Received/Accepted/Damped...\n"
)


def load(path: Path) -> BgpSummary:
    return parse_bgp_summary(path.read_text(encoding="utf-8"))


def minimal(peer_lines: str, peers: int = 1) -> str:
    return f"Groups: 1 Peers: {peers} Down peers: 0\n{PEER_HEADER}{peer_lines}"


# --- healthy sample -------------------------------------------------------


def test_healthy_totals() -> None:
    summary = load(HEALTHY)
    assert (summary.groups, summary.peer_count, summary.down_peers) == (4, 6, 0)
    assert summary.tables == (
        RibTotals("inet.0", 1842, 1210, 0, 0, 0, 0),
        RibTotals("inet6.0", 426, 301, 0, 0, 0, 0),
    )


def test_healthy_has_ipv4_and_ipv6_peers_all_established() -> None:
    summary = load(HEALTHY)
    assert [p.address for p in summary.peers] == [
        "192.0.2.1",
        "192.0.2.5",
        "198.51.100.9",
        "2001:db8:0:1::1",
        "2001:db8:0:2::5",
        "2001:db8:ffff:10::9",
    ]
    assert all(p.established for p in summary.peers)
    assert [p.asn for p in summary.peers] == [
        64512,
        64513,
        4200000001,
        64512,
        64513,
        4200000001,
    ]


def test_healthy_ipv4_peer_fields() -> None:
    peer = load(HEALTHY).peers[1]
    assert peer.address == "192.0.2.5"
    assert peer.in_packets == 91022
    assert peer.out_packets == 91310
    assert peer.out_queue == 0
    assert peer.flaps == 1
    assert peer.last_up_down == "2w1d 11:40:02"
    assert peer.state == "Established"
    assert peer.routes == (PeerRoutes(None, 410, 620, 618, 0),)
    assert (peer.received, peer.accepted) == (620, 618)


def test_healthy_ipv6_peer_counts_come_from_the_table_line() -> None:
    peer = load(HEALTHY).peers[3]
    assert peer.state == "Established"
    assert peer.routes == (PeerRoutes("inet6.0", 160, 214, 214, 0),)
    assert (peer.received, peer.accepted) == (214, 214)


def test_healthy_long_ipv6_address_wrapped_onto_its_own_line() -> None:
    peer = load(HEALTHY).peers[5]
    assert peer.address == "2001:db8:ffff:10::9"
    assert peer.asn == 4200000001
    assert peer.last_up_down == "3d 2:15:12"
    assert peer.routes == (PeerRoutes("inet6.0", 43, 72, 72, 0),)


def test_healthy_peer_counts_add_up_to_the_table_totals() -> None:
    summary = load(HEALTHY)
    v4 = [p for p in summary.peers if ":" not in p.address]
    v6 = [p for p in summary.peers if ":" in p.address]
    assert sum(p.received or 0 for p in v4) == summary.tables[0].total_paths
    assert sum(p.received or 0 for p in v6) == summary.tables[1].total_paths


# --- stuck sample ---------------------------------------------------------


def test_stuck_totals_with_table_name_on_the_counts_line() -> None:
    summary = load(STUCK)
    assert (summary.groups, summary.peer_count, summary.down_peers) == (3, 5, 2)
    assert [(t.name, t.total_paths, t.active_paths) for t in summary.tables] == [
        ("inet.0", 770, 540),
        ("inet6.0", 96, 96),
    ]


def test_stuck_peers_in_active_and_connect() -> None:
    peers = {p.address: p for p in load(STUCK).peers}
    active = peers["192.0.2.21"]
    connect = peers["198.51.100.33"]
    assert (active.state, active.flaps, active.last_up_down) == (
        "Active",
        0,
        "3:41:07",
    )
    assert (connect.state, connect.flaps, connect.last_up_down) == (
        "Connect",
        2,
        "47:12",
    )
    for peer in (active, connect):
        assert not peer.established
        assert peer.routes == ()
        assert peer.received is None
        assert peer.accepted is None


def test_stuck_down_peer_count_matches_the_header() -> None:
    summary = load(STUCK)
    assert sum(not p.established for p in summary.peers) == summary.down_peers


def test_stuck_established_peers_still_have_counts() -> None:
    peers = {p.address: p for p in load(STUCK).peers}
    assert peers["192.0.2.17"].received == 450
    assert peers["192.0.2.17"].last_up_down == "28w4d21h"
    assert peers["2001:db8:a::2"].routes == (PeerRoutes("inet6.0", 96, 96, 96, 0),)


# --- flapping sample ------------------------------------------------------


def test_flapping_totals() -> None:
    summary = load(FLAPPING)
    assert (summary.groups, summary.peer_count, summary.down_peers) == (2, 4, 1)
    assert len(summary.peers) == 4


def test_flapping_peer_is_up_with_many_flaps_and_a_short_uptime() -> None:
    peer = load(FLAPPING).peers[1]
    assert peer.address == "192.0.2.45"
    assert peer.state == "Established"
    assert peer.flaps == 37
    assert peer.last_up_down == "1:12"
    assert peer.last_up_down_seconds == 72
    assert (peer.received, peer.accepted) == (15, 15)


def test_flapping_peer_currently_down() -> None:
    peer = load(FLAPPING).peers[2]
    assert (peer.address, peer.state, peer.flaps) == ("198.51.100.61", "Active", 12)
    assert peer.last_up_down == "38"
    assert peer.last_up_down_seconds == 38
    assert peer.received is None


def test_flapping_stable_peers_have_no_flaps() -> None:
    peers = load(FLAPPING).peers
    assert [p.flaps for p in peers] == [0, 37, 12, 0]


# --- format details -------------------------------------------------------


def test_several_inline_count_groups_are_all_kept() -> None:
    summary = parse_bgp_summary(
        minimal("192.0.2.1  64512  10  10  0  0  1:00:00 5/10/9/0  1/2/2/0\n")
    )
    peer = summary.peers[0]
    assert peer.routes == (
        PeerRoutes(None, 5, 10, 9, 0),
        PeerRoutes(None, 1, 2, 2, 0),
    )
    assert (peer.received, peer.accepted) == (12, 11)


def test_peer_with_several_named_tables() -> None:
    summary = parse_bgp_summary(
        minimal(
            "192.0.2.1  64512  10  10  0  0  1:00:00 Establ\n"
            "  inet.0: 5/10/10/0\n"
            "  inet6.0: 1/2/2/0\n"
        )
    )
    assert [r.table for r in summary.peers[0].routes] == ["inet.0", "inet6.0"]
    assert summary.peers[0].received == 12


def test_no_tables_and_no_peers_is_valid() -> None:
    summary = parse_bgp_summary(minimal("", peers=0))
    assert summary.tables == ()
    assert summary.peers == ()


def test_windows_line_endings_are_accepted() -> None:
    text = HEALTHY.read_text(encoding="utf-8").replace("\n", "\r\n")
    assert parse_bgp_summary(text) == load(HEALTHY)


def test_cut_off_output_logs_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    lines = STUCK.read_text(encoding="utf-8").splitlines()
    with caplog.at_level(logging.WARNING):
        summary = parse_bgp_summary("\n".join(lines[:-3]) + "\n")
    assert len(summary.peers) == 3
    assert "header says 5 peers but 3 were listed" in caplog.text


def test_complete_output_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        load(HEALTHY)
    assert caplog.text == ""


# --- errors ---------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hello world\n",
        "Interface               Admin Link Proto    Local\nge-0/0/0  up  up\n",
    ],
)
def test_other_text_is_not_bgp_summary(text: str) -> None:
    with pytest.raises(ParseError, match="not 'show bgp summary' output"):
        parse_bgp_summary(text)


def test_bgp_not_running() -> None:
    with pytest.raises(ParseError, match="BGP is not running on this device"):
        parse_bgp_summary("noc@lab> show bgp summary\nBGP is not running\n")


def test_missing_peer_header_is_an_error() -> None:
    with pytest.raises(ParseError, match="no 'Peer  AS  InPkt"):
        parse_bgp_summary("Groups: 1 Peers: 1 Down peers: 0\n")


@pytest.mark.parametrize(
    ("peer_lines", "expected"),
    [
        ("192.0.2.1  64512  10\n", "line 3: cannot read the peer line for 192.0.2.1"),
        (
            "192.0.2.1  sixty  10  10  0  0  1:00 Active\n",
            "line 3: cannot read the peer line for 192.0.2.1",
        ),
        (
            "192.0.2.1  64512  10  10  0  0  Active\n",
            "line 3: cannot read the peer line for 192.0.2.1",
        ),
        ("this is not a peer\n", "line 3: unexpected line in the peer list"),
        ("  inet.0: 1/2/2/0\n", "line 3: unexpected line in the peer list"),
        ("2001:db8::1\n", "output ends after the address 2001:db8::1"),
    ],
)
def test_bad_peer_lines_name_the_line(peer_lines: str, expected: str) -> None:
    with pytest.raises(ParseError, match=expected):
        parse_bgp_summary(minimal(peer_lines))


def test_bad_table_line_names_the_line() -> None:
    text = (
        "Groups: 1 Peers: 0 Down peers: 0\n"
        "Table          Tot Paths  Act Paths\n"
        "inet.0  12  oops\n" + PEER_HEADER
    )
    with pytest.raises(ParseError, match="line 3: unexpected line in the table"):
        parse_bgp_summary(text)


# --- registration and CLI -------------------------------------------------


def test_registered_as_bgp_summary() -> None:
    discover_parsers()
    info = registry.get("bgp-summary")
    assert info.command == "show bgp summary"
    assert info.func is parse_bgp_summary
    assert info.render is not None


def test_cli_lists_bgp_summary(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parsers"]) == 0
    rows = [line.split(maxsplit=1) for line in capsys.readouterr().out.splitlines()]
    assert ["bgp-summary", "show bgp summary"] in rows


def test_cli_text_table_for_stuck_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "bgp-summary", str(STUCK)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "Groups: 3  Peers: 5  Down peers: 2",
        "",
        "TABLE    TOTAL PATHS  ACTIVE PATHS",
        "inet.0   770          540",
        "inet6.0  96           96",
        "",
        "PEER           AS     STATE        FLAPS  LAST UP/DOWN  RECEIVED  ACCEPTED",
        "192.0.2.17     64520  Established  0      28w4d21h      450       450",
        "192.0.2.21     64521  Active       0      3:41:07       -         -",
        "198.51.100.33  65020  Connect      2      47:12         -         -",
        "203.0.113.2    65030  Established  1      4d 8:20:16    320       320",
        "2001:db8:a::2  64520  Established  0      28w4d21h      96        96",
    ]


@pytest.mark.parametrize("path", [HEALTHY, STUCK, FLAPPING])
def test_cli_text_table_has_one_row_per_peer(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "bgp-summary", str(path)]) == 0
    out = capsys.readouterr().out
    peer_rows = out.split("\n\n")[-1].splitlines()[1:]
    assert [row.split()[0] for row in peer_rows] == [
        p.address for p in load(path).peers
    ]


@pytest.mark.parametrize("path", [HEALTHY, STUCK, FLAPPING])
def test_cli_json_matches_the_parsed_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "bgp-summary", str(path), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    data = json.loads(captured.out)
    summary = load(path)
    assert set(data) == {"groups", "peer_count", "down_peers", "tables", "peers"}
    assert data["peer_count"] == summary.peer_count
    assert data["down_peers"] == summary.down_peers
    assert [t["name"] for t in data["tables"]] == [t.name for t in summary.tables]
    assert [
        (p["address"], p["asn"], p["state"], p["flaps"]) for p in data["peers"]
    ] == [(p.address, p.asn, p.state, p.flaps) for p in summary.peers]


def test_cli_json_peer_shape(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "bgp-summary", str(FLAPPING), "--format", "json"]) == 0
    peers = json.loads(capsys.readouterr().out)["peers"]
    assert peers[1] == {
        "address": "192.0.2.45",
        "asn": 64531,
        "in_packets": 3310,
        "out_packets": 3402,
        "out_queue": 0,
        "flaps": 37,
        "last_up_down": "1:12",
        "last_up_down_seconds": 72,
        "state": "Established",
        "routes": [
            {
                "table": None,
                "active": 2,
                "received": 15,
                "accepted": 15,
                "damped": 0,
            }
        ],
    }
    assert peers[2]["state"] == "Active"
    assert peers[2]["routes"] == []


def test_cli_format_defaults_to_the_config(
    fake_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (fake_home / ".noctk.toml").write_text('output_format = "json"\n')
    assert main(["parse", "bgp-summary", str(HEALTHY)]) == 0
    assert json.loads(capsys.readouterr().out)["groups"] == 4


def test_cli_format_flag_beats_the_config(
    fake_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (fake_home / ".noctk.toml").write_text('output_format = "json"\n')
    assert main(["parse", "bgp-summary", str(HEALTHY), "--format", "text"]) == 0
    assert capsys.readouterr().out.startswith("Groups: 4  Peers: 6")


def test_cli_md_from_config_is_a_clear_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NOCTK_OUTPUT_FORMAT", "md")
    assert main(["parse", "bgp-summary", str(HEALTHY)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "parse cannot print 'md' output yet" in captured.err


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(STUCK.read_text(encoding="utf-8")))
    assert main(["parse", "bgp-summary", "-"]) == 0
    assert capsys.readouterr().out.startswith("Groups: 3  Peers: 5")


def test_cli_wrong_input_is_one_error_line_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "interfaces.txt"
    path.write_text("Interface   Admin Link Proto\nge-0/0/0    up    up\n")
    assert main(["parse", "bgp-summary", str(path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {path}: not 'show bgp summary' output: "
        "no 'Groups: ... Peers: ... Down peers: ...' line found\n"
    )


def test_cli_damaged_peer_line_names_file_and_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bad.txt"
    path.write_text(minimal("192.0.2.1  64512  garbage\n"))
    assert main(["parse", "bgp-summary", str(path)]) == 1
    assert capsys.readouterr().err == (
        f"noctk: error: {path}: line 3: cannot read the peer line for 192.0.2.1\n"
    )


def test_cli_missing_file_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "nope.txt"
    assert main(["parse", "bgp-summary", str(path)]) == 2
    assert capsys.readouterr().err == (
        f"noctk: error: {path}: cannot read file: No such file or directory\n"
    )


def test_cli_unknown_parser_lists_the_registered_ones(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "nope", str(HEALTHY)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("noctk: error: no parser named 'nope' (registered: ")
    assert "bgp-summary" in err


def test_cli_parser_without_a_renderer_prints_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "dummy.txt"
    path.write_text(" one \n\n two\n")
    assert main(["parse", "dummy", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == ["one", "two"]
