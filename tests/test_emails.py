import io
import re
from pathlib import Path

import pytest

import noctk.emails
from noctk.cli import main, run_email
from noctk.emails import (
    EMAILS,
    GREETING,
    SIGNATURE,
    Circuit,
    check_date,
    check_field,
    email_provider,
    issue,
    provider_email,
)
from noctk.registry import ParseError
from noctk.tickets import ticket_bgp
from noctk.triage import SUMMARY, BgpTriage, PeerProblem, triage_bgp

DATA = Path(__file__).parent / "data"
RANDOM = DATA / "random_text.txt"
CIRCUIT = Circuit("WAC-LAG-ACC-001", "Lagos-Accra 10G", "21/12/2026")
SUBJECT = "Incident Report - WAC-LAG-ACC-001 (Lagos-Accra 10G) Link Issue - 21/12/2026"
ARGS = [
    "--circuit",
    CIRCUIT.circuit_id,
    "--route",
    CIRCUIT.route,
    "--date",
    CIRCUIT.date,
]

PROBLEM_SAMPLES = {
    "bgp_summary_stuck.txt": "2 BGP sessions: down",
    "bgp_summary_flapping.txt": "2 BGP sessions: down, flapping",
    "bgp_neighbor_stuck.txt": "BGP session down",
    "bgp_neighbor_flapping.txt": "2 BGP sessions: down, flapping",
}
HEALTHY_SAMPLES = ["bgp_summary_healthy.txt", "bgp_neighbor_healthy.txt"]


def read(name: str) -> str:
    return (DATA / name).read_text(encoding="utf-8")


def sentences(text: str) -> list[str]:
    return re.split(r"(?<=\.) (?=[A-Z0-9])", text)


def body_sentences(email: str) -> str:
    """The paragraph between the details block and the sign-off."""
    paragraphs = email.split("\n\n")
    return paragraphs[3]


def problem(address: str, rank: int) -> PeerProblem:
    return PeerProblem(
        rank=rank,
        address=address,
        asn=65000 + rank,
        description=None,
        problem="down",
        state="Active",
        last_up_down=f"{rank}:00",
        flaps=0,
        last_error=None,
        reason="not used",
    )


# --- the whole email, exactly ---------------------------------------------


def test_exact_email_for_one_down_peer() -> None:
    assert email_provider(read("bgp_neighbor_stuck.txt"), CIRCUIT) == (
        f"Subject: {SUBJECT}\n"
        "\n"
        "Hello [Recipient],\n"
        "\n"
        "Circuit ID: WAC-LAG-ACC-001\n"
        "Issue: BGP session down\n"
        "\n"
        "BGP peer 192.0.2.21 (AS 64521, TRANSIT-B backup link) is in state "
        "Active. It has flapped 3 times and the last error was Hold Timer "
        "Expired Error.\n"
        "\n"
        "Regards,\n"
        "Illiasu Abubakar, NOC Engineer, WACREN"
    )


# --- every problem sample -------------------------------------------------


@pytest.mark.parametrize(("name", "expected_issue"), PROBLEM_SAMPLES.items())
def test_layout_for_each_sample(name: str, expected_issue: str) -> None:
    email = email_provider(read(name), CIRCUIT)
    lines = email.splitlines()
    assert lines[0] == f"Subject: {SUBJECT}"
    assert lines[1] == ""
    assert lines[2] == GREETING == "Hello [Recipient],"
    assert lines[4] == "Circuit ID: WAC-LAG-ACC-001"
    assert lines[5] == f"Issue: {expected_issue}"
    assert lines[-1] == SIGNATURE == "Illiasu Abubakar, NOC Engineer, WACREN"


@pytest.mark.parametrize("name", PROBLEM_SAMPLES)
def test_body_is_one_or_two_sentences_of_the_ticket_text(name: str) -> None:
    text = read(name)
    found = sentences(body_sentences(email_provider(text, CIRCUIT)))
    assert 1 <= len(found) <= 2
    # Two problems or fewer: the email repeats the ticket text word for word.
    assert " ".join(found) == ticket_bgp(text)


@pytest.mark.parametrize("name", PROBLEM_SAMPLES)
def test_no_guess_at_cause_and_no_requests(name: str) -> None:
    email = email_provider(read(name), CIRCUIT).lower()
    words = set(re.findall(r"[a-z]+", email))
    guesses = {"because", "cause", "caused", "likely", "probably", "suspect", "due"}
    asks = {"power", "check", "verify", "please", "kindly", "other", "circuits"}
    assert not words & (guesses | asks)


@pytest.mark.parametrize("name", HEALTHY_SAMPLES)
def test_healthy_output_writes_no_email(name: str) -> None:
    with pytest.raises(ParseError, match=r"^No BGP problems found, no email needed\.$"):
        email_provider(read(name), CIRCUIT)


def test_no_peers_writes_no_email() -> None:
    with pytest.raises(ParseError, match="No BGP peers in the output, no email"):
        provider_email(BgpTriage(SUMMARY, 0, ()), CIRCUIT)


def test_random_text_raises_the_triage_error() -> None:
    with pytest.raises(ParseError, match="not 'show bgp summary' or"):
        email_provider(RANDOM.read_text(encoding="utf-8"), CIRCUIT)


# --- more than two peers: still two sentences -----------------------------


def test_many_peers_are_worst_peer_then_the_rest() -> None:
    triage = BgpTriage(
        SUMMARY, 9, tuple(problem(f"192.0.2.{n}", n) for n in range(1, 5))
    )
    email = provider_email(triage, CIRCUIT)
    assert "Issue: 4 BGP sessions: down\n" in email
    first, second = sentences(body_sentences(email))
    assert first.startswith("BGP peer 192.0.2.1 (AS 65001) ")
    assert second == (
        "3 more peers also have problems: 192.0.2.2 (AS 65002, Active), "
        "192.0.2.3 (AS 65003, Active), 192.0.2.4 (AS 65004, Active)."
    )


def test_issue_lists_each_kind_once_worst_first() -> None:
    triage = triage_bgp(read("bgp_neighbor_flapping.txt"))
    assert issue(triage) == "2 BGP sessions: down, flapping"


# --- reuse ----------------------------------------------------------------


def test_email_runs_the_triage_once_and_no_parser_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def counting(text: str) -> BgpTriage:
        calls.append(text)
        return triage_bgp(text)

    monkeypatch.setattr(noctk.emails, "triage_bgp", counting)
    text = read("bgp_neighbor_stuck.txt")
    email_provider(text, CIRCUIT)
    assert calls == [text]
    assert not hasattr(noctk.emails, "parse_bgp_summary")
    assert not hasattr(noctk.emails, "parse_bgp_neighbor")


def test_emails_table() -> None:
    assert list(EMAILS) == ["provider"]
    assert EMAILS["provider"] is email_provider


# --- date and field checks ------------------------------------------------


@pytest.mark.parametrize("value", ["21/12/2026", "29/02/2028", "01/01/2000"])
def test_real_dates_pass(value: str) -> None:
    assert check_date(value) == value


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("31/02/2026", "not a real date"),
        ("29/02/2027", "not a real date"),
        ("00/01/2026", "not a real date"),
        ("12/13/2026", "not a real date"),
        ("1/2/2026", "not a DD/MM/YYYY date"),
        ("2026-12-21", "not a DD/MM/YYYY date"),
        ("21/12/26", "not a DD/MM/YYYY date"),
        ("21/12/2026 ", "not a DD/MM/YYYY date"),
        ("", "not a DD/MM/YYYY date"),
    ],
)
def test_bad_dates_fail(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        check_date(value)


def test_field_is_stripped() -> None:
    assert check_field("  Lagos-Accra 10G ", "route") == "Lagos-Accra 10G"


@pytest.mark.parametrize("value", ["", "   ", "A\nB", "A\rB"])
def test_empty_or_multi_line_field_fails(value: str) -> None:
    with pytest.raises(ValueError, match="route must"):
        check_field(value, "route")


# --- CLI ------------------------------------------------------------------


@pytest.mark.parametrize("name", PROBLEM_SAMPLES)
def test_cli_email_for_each_sample(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["email", "provider", str(DATA / name), *ARGS]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == email_provider(read(name), CIRCUIT) + "\n"


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(read("bgp_neighbor_stuck.txt")))
    assert main(["email", "provider", "-", *ARGS]) == 0
    assert capsys.readouterr().out.startswith(f"Subject: {SUBJECT}\n")


@pytest.mark.parametrize("name", HEALTHY_SAMPLES)
def test_cli_healthy_is_one_error_line(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = DATA / name
    assert main(["email", "provider", str(path), *ARGS]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {path}: No BGP problems found, no email needed.\n"
    )


def test_cli_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "nope.txt"
    assert main(["email", "provider", str(missing), *ARGS]) == 2
    assert capsys.readouterr().err.startswith(
        f"noctk: error: {missing}: cannot read file:"
    )


def test_cli_impossible_date_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    path = str(DATA / "bgp_neighbor_stuck.txt")
    with pytest.raises(SystemExit) as exc:
        main(["email", "provider", path, *ARGS[:4], "--date", "31/02/2026"])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "argument --date: '31/02/2026' is not a real date" in captured.err


def test_cli_empty_circuit_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    path = str(DATA / "bgp_neighbor_stuck.txt")
    with pytest.raises(SystemExit) as exc:
        main(["email", "provider", path, "--circuit", " ", *ARGS[2:]])
    assert exc.value.code == 2
    assert "argument --circuit: circuit ID must not be empty" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize("missing", ["--circuit", "--route", "--date"])
def test_cli_each_option_is_required(
    missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    i = ARGS.index(missing)
    args = ARGS[:i] + ARGS[i + 2 :]
    with pytest.raises(SystemExit) as exc:
        main(["email", "provider", str(RANDOM), *args])
    assert exc.value.code == 2
    assert f"the following arguments are required: {missing}" in (
        capsys.readouterr().err
    )


def test_cli_unknown_email_is_refused_by_argparse(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["email", "rca", str(RANDOM), *ARGS])
    assert exc.value.code == 2
    assert "invalid choice: 'rca'" in capsys.readouterr().err


def test_run_email_unknown_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_email("rca", str(RANDOM), CIRCUIT) == 2
    assert capsys.readouterr().err == (
        "noctk: error: no email named 'rca' (available: provider)\n"
    )
