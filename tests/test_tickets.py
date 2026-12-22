import io
import re
from pathlib import Path

import pytest

import noctk.tickets
from noctk.cli import main, run_ticket
from noctk.registry import ParseError
from noctk.tickets import (
    HEALTHY,
    NO_PEERS,
    TICKETS,
    bgp_sentences,
    bgp_ticket,
    ticket_bgp,
)
from noctk.triage import NEIGHBOR, SUMMARY, BgpTriage, PeerProblem, triage_bgp

DATA = Path(__file__).parent / "data"
RANDOM = DATA / "random_text.txt"

EXPECTED = {
    "bgp_summary_healthy.txt": HEALTHY,
    "bgp_neighbor_healthy.txt": HEALTHY,
    "bgp_summary_stuck.txt": (
        "BGP peer 198.51.100.33 (AS 65020) has been in state Connect for 47:12 "
        "and has flapped 2 times. "
        "BGP peer 192.0.2.21 (AS 64521) has been in state Active for 3:41:07 "
        "and has not flapped."
    ),
    "bgp_summary_flapping.txt": (
        "BGP peer 198.51.100.61 (AS 65040) has been in state Active for 38 "
        "and has flapped 12 times. "
        "BGP peer 192.0.2.45 (AS 64531) has been Established for 1:12 "
        "and has flapped 37 times."
    ),
    "bgp_neighbor_stuck.txt": (
        "BGP peer 192.0.2.21 (AS 64521, TRANSIT-B backup link) is in state Active. "
        "It has flapped 3 times and the last error was Hold Timer Expired Error."
    ),
    "bgp_neighbor_flapping.txt": (
        "BGP peer 198.51.100.61 (AS 65040) is in state Active and has flapped "
        "12 times, last error Cease. "
        "BGP peer 192.0.2.45 (AS 64531, CUSTOMER-B site 2) is Established and "
        "has flapped 37 times, last error Cease."
    ),
}
PROBLEM_SAMPLES = [name for name, text in EXPECTED.items() if text != HEALTHY]


def read(name: str) -> str:
    return (DATA / name).read_text(encoding="utf-8")


def sentences(text: str) -> list[str]:
    """Split on a full stop followed by a space and a new sentence.

    Addresses such as 192.0.2.21 have no space after their dots.
    """
    return re.split(r"(?<=\.) (?=[A-Z0-9])", text)


def problem(
    address: str = "192.0.2.9",
    *,
    asn: int | None = 65009,
    description: str | None = None,
    kind: str = "down",
    state: str | None = "Active",
    last_up_down: str | None = None,
    flaps: int | None = 0,
    last_error: str | None = None,
    rank: int = 1,
) -> PeerProblem:
    return PeerProblem(
        rank=rank,
        address=address,
        asn=asn,
        description=description,
        problem=kind,
        state=state,
        last_up_down=last_up_down,
        flaps=flaps,
        last_error=last_error,
        reason="not used by the ticket",
    )


def one(p: PeerProblem, command: str = SUMMARY) -> str:
    return bgp_ticket(BgpTriage(command, 5, (p,)))


# --- the existing samples -------------------------------------------------


@pytest.mark.parametrize(("name", "expected"), EXPECTED.items())
def test_ticket_for_each_sample(name: str, expected: str) -> None:
    assert ticket_bgp(read(name)) == expected


@pytest.mark.parametrize("name", PROBLEM_SAMPLES)
def test_ticket_is_2_to_4_plain_sentences_on_one_line(name: str) -> None:
    text = ticket_bgp(read(name))
    assert 2 <= len(sentences(text)) <= 4
    assert "\n" not in text
    assert not re.match(r"^\s*([-*•#]|\d+[.)])\s", text)


@pytest.mark.parametrize("name", PROBLEM_SAMPLES)
def test_ticket_names_no_cause(name: str) -> None:
    words = set(re.findall(r"[a-z]+", ticket_bgp(read(name)).lower()))
    guesses = {"because", "cause", "caused", "likely", "probably", "suspect", "due"}
    assert not words & guesses


def test_several_peers_are_worst_first_one_sentence_each() -> None:
    text = ticket_bgp(read("bgp_summary_stuck.txt"))
    first, second = sentences(text)
    assert first.startswith("BGP peer 198.51.100.33 ")
    assert second.startswith("BGP peer 192.0.2.21 ")


def test_summary_has_no_last_error_so_none_is_mentioned() -> None:
    assert "error" not in ticket_bgp(read("bgp_summary_stuck.txt"))


# --- one peer: state sentence, then flaps and last error ------------------


def test_one_down_peer_with_time_and_no_flaps() -> None:
    assert one(problem(last_up_down="2w1d 11:40:02")) == (
        "BGP peer 192.0.2.9 (AS 65009) has been in state Active for 2w1d 11:40:02. "
        "It has not flapped."
    )


def test_one_flap_is_once() -> None:
    assert one(problem(flaps=1)).endswith(" It has flapped once.")


def test_one_flapping_peer_from_the_summary() -> None:
    p = problem(kind="flapping", state="Established", last_up_down="1:12", flaps=9)
    assert one(p) == (
        "BGP peer 192.0.2.9 (AS 65009) has been Established for 1:12. "
        "It has flapped 9 times."
    )


def test_one_peer_with_zero_accepted_prefixes() -> None:
    p = problem(
        kind="no-accepted-prefixes",
        state="Established",
        last_up_down="3d 2:15:40",
        flaps=1,
    )
    assert one(p) == (
        "BGP peer 192.0.2.9 (AS 65009) has been Established for 3d 2:15:40 but "
        "has 0 accepted prefixes. It has flapped once."
    )


def test_one_peer_with_a_last_error_but_no_flap_count() -> None:
    p = problem(flaps=None, last_error="Cease")
    assert one(p, NEIGHBOR) == (
        "BGP peer 192.0.2.9 (AS 65009) is in state Active. The last error was Cease."
    )


def test_one_peer_with_neither_still_gives_two_sentences() -> None:
    text = one(problem(flaps=None, asn=None, state=None), NEIGHBOR)
    assert text == (
        "BGP peer 192.0.2.9 is not Established. "
        "The output shows no flap count or last error."
    )
    assert len(sentences(text)) == 2


# --- many peers -----------------------------------------------------------


def peers(count: int) -> tuple[PeerProblem, ...]:
    return tuple(
        problem(f"192.0.2.{n}", asn=65000 + n, rank=n, last_up_down=f"{n}:00")
        for n in range(1, count + 1)
    )


def test_four_peers_are_four_sentences() -> None:
    text = bgp_ticket(BgpTriage(SUMMARY, 9, peers(4)))
    assert [s.split()[2] for s in sentences(text)] == [
        "192.0.2.1",
        "192.0.2.2",
        "192.0.2.3",
        "192.0.2.4",
    ]


def test_more_than_four_peers_name_the_rest_in_a_fourth_sentence() -> None:
    rest = (
        problem("192.0.2.5", asn=65005, kind="flapping", state="Established", flaps=6),
        problem(
            "192.0.2.6", asn=None, kind="no-accepted-prefixes", state="Established"
        ),
    )
    text = bgp_ticket(BgpTriage(SUMMARY, 9, (*peers(4), *rest)))
    found = sentences(text)
    assert len(found) == 4
    assert [s.split()[2] for s in found[:3]] == ["192.0.2.1", "192.0.2.2", "192.0.2.3"]
    assert found[3] == (
        "3 more peers also have problems: 192.0.2.4 (AS 65004, Active), "
        "192.0.2.5 (AS 65005, 6 flaps), 192.0.2.6 (0 accepted prefixes)."
    )


# --- healthy and empty ----------------------------------------------------


def test_healthy_line_is_exact() -> None:
    assert HEALTHY == "No BGP problems found, no ticket needed."
    assert bgp_ticket(BgpTriage(SUMMARY, 6, ())) == HEALTHY


def test_no_peers_is_not_called_healthy() -> None:
    assert bgp_ticket(BgpTriage(SUMMARY, 0, ())) == NO_PEERS


# --- reuse of the triage --------------------------------------------------


def test_ticket_runs_the_triage_once_and_no_parser_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def counting(text: str) -> BgpTriage:
        calls.append(text)
        return triage_bgp(text)

    monkeypatch.setattr(noctk.tickets, "triage_bgp", counting)
    text = read("bgp_neighbor_stuck.txt")
    assert ticket_bgp(text) == EXPECTED["bgp_neighbor_stuck.txt"]
    assert calls == [text]
    assert not hasattr(noctk.tickets, "parse_bgp_summary")
    assert not hasattr(noctk.tickets, "parse_bgp_neighbor")


def test_random_text_raises_the_triage_error() -> None:
    with pytest.raises(ParseError, match="not 'show bgp summary' or"):
        ticket_bgp(RANDOM.read_text(encoding="utf-8"))


def test_tickets_table() -> None:
    assert list(TICKETS) == ["bgp"]
    assert TICKETS["bgp"] is ticket_bgp


# --- CLI ------------------------------------------------------------------


@pytest.mark.parametrize(("name", "expected"), EXPECTED.items())
def test_cli_ticket_for_each_sample(
    name: str, expected: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ticket", "bgp", str(DATA / name)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == expected + "\n"


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(read("bgp_neighbor_stuck.txt")))
    assert main(["ticket", "bgp", "-"]) == 0
    assert capsys.readouterr().out == EXPECTED["bgp_neighbor_stuck.txt"] + "\n"


def test_cli_random_text_is_one_error_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["ticket", "bgp", str(RANDOM)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: not 'show bgp summary' or 'show bgp neighbor' "
        "output: no 'Groups: ... Peers: ...' line or 'Peer: <address> AS ...' "
        "line found\n"
    )


def test_cli_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "nope.txt"
    assert main(["ticket", "bgp", str(missing)]) == 2
    assert capsys.readouterr().err.startswith(
        f"noctk: error: {missing}: cannot read file:"
    )


def test_cli_unknown_ticket_is_refused_by_argparse(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["ticket", "isis", str(RANDOM)])
    assert exc.value.code == 2
    assert "invalid choice: 'isis'" in capsys.readouterr().err


def test_run_ticket_unknown_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_ticket("isis", str(RANDOM)) == 2
    assert capsys.readouterr().err == (
        "noctk: error: no ticket named 'isis' (available: bgp)\n"
    )


def test_cli_ticket_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["ticket", "--help"])
    assert exc.value.code == 0
    assert "ticket to write: bgp" in " ".join(capsys.readouterr().out.split())


def test_bgp_sentences_needs_room_for_two() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        bgp_sentences(BgpTriage(SUMMARY, 9, peers(3)), 1)
