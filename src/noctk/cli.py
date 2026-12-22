"""Command-line entry point for noctk."""

import argparse
import dataclasses
import json
import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from noctk import __version__
from noctk.config import ConfigError, default_config_path, load_config
from noctk.downtime import DowntimeError, downtime, load_zone
from noctk.emails import EMAILS, Circuit, check_date, check_field
from noctk.logging_setup import configure_logging
from noctk.registry import (
    FilterValueError,
    ParseError,
    UnknownParserError,
    discover_parsers,
    registry,
)
from noctk.reports import REPORTS
from noctk.tickets import TICKETS
from noctk.triage import TRIAGES

log = logging.getLogger(__name__)


class _NumberFilter(argparse.Action):
    """``--flag [NUMBER]``: note the filter and, if given, its number."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        flag = self.option_strings[0].removeprefix("--")
        namespace.filters = [*(namespace.filters or []), flag]
        if values is not None:
            namespace.filter_values = {**(namespace.filter_values or {}), flag: values}


def _is_number(token: str) -> bool:
    try:
        float(token)
    except ValueError:
        return False
    return True


def number_filter_flags() -> set[str]:
    """Return every ``--flag`` that takes an optional number."""
    discover_parsers()
    return {
        f"--{flag}"
        for info in registry.all()
        for flag, parser_filter in info.filters.items()
        if parser_filter.default is not None
    }


def move_bare_number_flags(argv: Sequence[str]) -> list[str]:
    """Move ``--flag`` to the end when what follows it is not a number.

    argparse would otherwise take the next word as the flag's number, so
    ``parse routing-engine --busy FILE`` would read FILE as the threshold.
    """
    flags = number_filter_flags()
    kept: list[str] = []
    moved: list[str] = []
    for i, token in enumerate(argv):
        bare = token in flags and i + 1 < len(argv) and not _is_number(argv[i + 1])
        (moved if bare else kept).append(token)
    return kept + moved


def _checked(check: Callable[[str, str], str], name: str) -> Callable[[str], str]:
    """An argparse ``type`` that runs ``check`` and reports its ValueError."""

    def convert(value: str) -> str:
        try:
            return check(value, name)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from None

    return convert


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="noctk",
        description="Read router output and make NOC reports.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        type=lambda value: Path(value).expanduser(),
        help="read settings from PATH instead of ~/.noctk.toml",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="show debug log messages",
    )
    parser.add_argument(
        "--log-json",
        action="store_true",
        help="print log messages to stderr as one JSON object per line",
    )
    subcommands = parser.add_subparsers(dest="subcommand", metavar="COMMAND")
    subcommands.add_parser(
        "parsers",
        help="list the registered parsers",
        description="List every registered parser and the command it handles.",
    )
    parse = subcommands.add_parser(
        "parse",
        help="parse saved router output",
        description="Parse a file of router command output and print the result.",
    )
    parse.add_argument(
        "parser_name",
        metavar="PARSER",
        help="parser to use; 'noctk parsers' lists them",
    )
    parse.add_argument(
        "file",
        metavar="FILE",
        help="file holding the command output, or - for standard input",
    )
    parse.add_argument(
        "--format",
        dest="output_format",
        choices=("text", "json"),
        help="output format (default: output_format from the config, else text)",
    )
    report = subcommands.add_parser(
        "report",
        help="write a short plain-text message from saved router output",
        description=(
            "Parse a file of router command output and print a short message "
            "to paste to a provider or colleague."
        ),
    )
    report.add_argument(
        "report_name",
        metavar="REPORT",
        choices=sorted(REPORTS),
        help=f"report to write: {', '.join(sorted(REPORTS))}",
    )
    report.add_argument(
        "file",
        metavar="FILE",
        help="file holding the command output, or - for standard input",
    )
    ticket = subcommands.add_parser(
        "ticket",
        help="write 2 to 4 plain sentences for a ticket from saved router output",
        description=(
            "Parse a file of router command output and print a few plain "
            "sentences to paste into a ticket."
        ),
    )
    ticket.add_argument(
        "ticket_name",
        metavar="WHAT",
        choices=sorted(TICKETS),
        help=f"ticket to write: {', '.join(sorted(TICKETS))}",
    )
    ticket.add_argument(
        "file",
        metavar="FILE",
        help="file holding the command output, or - for standard input",
    )
    email = subcommands.add_parser(
        "email",
        help="write an incident email to a provider from saved router output",
        description=(
            "Parse a file of router command output and print an incident "
            "email, subject line first, to send to the circuit provider."
        ),
    )
    email.add_argument(
        "email_name",
        metavar="WHAT",
        choices=sorted(EMAILS),
        help=f"email to write: {', '.join(sorted(EMAILS))}",
    )
    email.add_argument(
        "file",
        metavar="FILE",
        help="file holding the command output, or - for standard input",
    )
    email.add_argument(
        "--circuit",
        required=True,
        metavar="ID",
        type=_checked(check_field, "circuit ID"),
        help="circuit ID, as the provider knows it",
    )
    email.add_argument(
        "--route",
        required=True,
        metavar="ROUTE",
        type=_checked(check_field, "route"),
        help="route and capacity, such as 'Lagos-Accra 10G'",
    )
    email.add_argument(
        "--date",
        required=True,
        metavar="DD/MM/YYYY",
        type=_checked(lambda value, _name: check_date(value), "date"),
        help="date of the incident",
    )
    outage = subcommands.add_parser(
        "downtime",
        help="print how long an outage has lasted",
        description=(
            "Print the time from --start to --end, or to now, such as 4h35m "
            "or 2d 3h10m. Both times are wall-clock times in --tz."
        ),
    )
    outage.add_argument(
        "--start",
        required=True,
        metavar="'DD/MM/YYYY HH:MM'",
        help="when the outage began",
    )
    outage.add_argument(
        "--end",
        metavar="'DD/MM/YYYY HH:MM'",
        help="when it ended (default: now)",
    )
    outage.add_argument(
        "--tz",
        metavar="ZONE",
        help="IANA time zone of the times, such as Africa/Lagos "
        "(default: timezone from the config, else UTC)",
    )
    triage = subcommands.add_parser(
        "triage",
        help="rank what is wrong in saved router output, worst first",
        description=(
            "Parse a file of router command output and list the problems in "
            "it, worst first."
        ),
    )
    triage.add_argument(
        "triage_name",
        metavar="WHAT",
        choices=sorted(TRIAGES),
        help=f"what to triage: {', '.join(sorted(TRIAGES))}",
    )
    triage.add_argument(
        "file",
        metavar="FILE",
        help="file holding the command output, or - for standard input",
    )
    triage.add_argument(
        "--format",
        dest="output_format",
        choices=("text", "json"),
        help="output format (default: output_format from the config, else text)",
    )
    discover_parsers()
    flags: dict[str, list[str]] = {}
    for info in registry.all():
        for flag, parser_filter in info.filters.items():
            flags.setdefault(flag, []).append(f"{info.name}: {parser_filter.help}")
    takes_number = number_filter_flags()
    parse.set_defaults(filters=None, filter_values=None)
    for flag, helps in sorted(flags.items()):
        if f"--{flag}" in takes_number:
            parse.add_argument(
                f"--{flag}",
                action=_NumberFilter,
                nargs="?",
                type=float,
                metavar="NUMBER",
                help="; ".join(helps),
            )
        else:
            parse.add_argument(
                f"--{flag}",
                dest="filters",
                action="append_const",
                const=flag,
                help="; ".join(helps),
            )
    return parser


def fail(message: str, code: int = 2) -> int:
    print(f"noctk: error: {message}", file=sys.stderr)
    return code


def read_input(file: str) -> str | None:
    """Return the text of ``file``, or of standard input for ``-``.

    Prints an error and returns None if the file cannot be read.
    """
    try:
        if file == "-":
            return sys.stdin.read()
        return Path(file).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        fail(f"{file}: cannot read file: {exc.strerror}")
        return None


def run_message(
    kind: str, makers: Mapping[str, Callable[[str], str]], name: str, file: str
) -> int:
    """Print the message ``makers[name]`` writes for ``file``.

    ``kind`` names the command in errors (``report``, ``ticket``). Returns 0
    on success, 1 if the file is not what the message's parser expects, and
    2 for an unknown name or an unreadable file.
    """
    make = makers.get(name)
    if make is None:
        known = ", ".join(sorted(makers))
        return fail(f"no {kind} named {name!r} (available: {known})")
    text = read_input(file)
    if text is None:
        return 2
    try:
        print(make(text))
    except ParseError as exc:
        return fail(f"{file}: {exc}", code=1)
    return 0


def run_report(report_name: str, file: str) -> int:
    """Print the named report for ``file``; see run_message."""
    return run_message("report", REPORTS, report_name, file)


def run_ticket(ticket_name: str, file: str) -> int:
    """Print the named ticket text for ``file``; see run_message."""
    return run_message("ticket", TICKETS, ticket_name, file)


def run_email(email_name: str, file: str, circuit: Circuit) -> int:
    """Print the named email for ``file`` and ``circuit``; see run_message."""

    def with_circuit(make: Callable[[str, Circuit], str]) -> Callable[[str], str]:
        return lambda text: make(text, circuit)

    makers = {name: with_circuit(make) for name, make in EMAILS.items()}
    return run_message("email", makers, email_name, file)


def run_downtime(start: str, end: str | None, tz: str | None, default_tz: str) -> int:
    """Print the outage length; ``tz`` is --tz, ``default_tz`` the config's.

    Returns 0, or 2 for any bad input.
    """
    try:
        if tz is not None:
            try:
                load_zone(tz)
            except DowntimeError as exc:
                raise DowntimeError(f"--tz: {exc}") from None
        print(downtime(start, end, tz or default_tz))
    except DowntimeError as exc:
        return fail(str(exc))
    return 0


def run_triage(triage_name: str, file: str, output_format: str) -> int:
    """Print the named triage of ``file``.

    Returns 0 on success, problems found or not; 1 if the file is not what
    the triage expects; 2 for an unknown triage, an unreadable file or an
    unsupported format.
    """
    triage = TRIAGES.get(triage_name)
    if triage is None:
        known = ", ".join(sorted(TRIAGES))
        return fail(f"no triage named {triage_name!r} (available: {known})")
    if output_format not in ("text", "json"):
        return fail(
            f"triage cannot print {output_format!r} output yet; "
            f"pass --format text or --format json"
        )
    text = read_input(file)
    if text is None:
        return 2
    try:
        result = triage.run(text)
    except ParseError as exc:
        return fail(f"{file}: {exc}", code=1)
    if output_format == "text":
        print(triage.render(result))
    else:
        print(json.dumps(dataclasses.asdict(result), indent=2))
    return 0


def run_parse(
    parser_name: str,
    file: str,
    output_format: str,
    filters: Sequence[str] = (),
    filter_values: Mapping[str, float] | None = None,
) -> int:
    """Parse ``file`` with the named parser and print the result.

    ``filters`` names the parser's filters to apply before printing;
    ``filter_values`` holds the number given with a filter that takes one,
    by filter name. Returns 0 on success, 1 if the file is not what the
    parser expects, and 2 for an unknown parser, a filter the parser does
    not have, a number a filter cannot use, an unreadable file or an
    unsupported format.
    """
    values = filter_values or {}
    discover_parsers()
    try:
        info = registry.get(parser_name)
    except UnknownParserError as exc:
        return fail(str(exc))
    for flag in filters:
        if flag not in info.filters:
            return fail(f"the {parser_name} parser has no --{flag} option")
        if flag in values and info.filters[flag].default is None:
            return fail(f"the {parser_name} parser's --{flag} takes no number")
    if output_format not in ("text", "json"):
        return fail(
            f"parse cannot print {output_format!r} output yet; "
            f"pass --format text or --format json"
        )
    text = read_input(file)
    if text is None:
        return 2
    try:
        result = info.func(text)
    except ParseError as exc:
        return fail(f"{file}: {exc}", code=1)
    for flag in filters:
        parser_filter = info.filters[flag]
        if parser_filter.default is None:
            result = parser_filter.apply(result)
            continue
        try:
            result = parser_filter.apply(
                result, values.get(flag, parser_filter.default)
            )
        except FilterValueError as exc:
            return fail(f"--{flag}: {exc}")

    if output_format == "text" and info.render is not None:
        print(info.render(result))
    else:
        if dataclasses.is_dataclass(result) and not isinstance(result, type):
            result = dataclasses.asdict(result)
        print(json.dumps(result, indent=2))
    return 0


def list_parsers() -> int:
    discover_parsers()
    parsers = registry.all()
    if not parsers:
        print("No parsers registered.")
        return 0
    width = max(len("NAME"), *(len(info.name) for info in parsers))
    print(f"{'NAME':<{width}}  COMMAND")
    for info in parsers:
        print(f"{info.name:<{width}}  {info.command}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(
        move_bare_number_flags(sys.argv[1:] if argv is None else argv)
    )
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        return fail(str(exc))
    configure_logging(
        verbose=args.verbose,
        level=config.log_level,
        json_logs=args.log_json,
    )
    log.debug("noctk %s started", __version__)
    log.debug("config file: %s", args.config or default_config_path())
    if args.subcommand == "parsers":
        return list_parsers()
    if args.subcommand == "parse":
        return run_parse(
            args.parser_name,
            args.file,
            args.output_format or config.output_format,
            args.filters or (),
            args.filter_values,
        )
    if args.subcommand == "triage":
        return run_triage(
            args.triage_name, args.file, args.output_format or config.output_format
        )
    if args.subcommand == "report":
        return run_report(args.report_name, args.file)
    if args.subcommand == "ticket":
        return run_ticket(args.ticket_name, args.file)
    if args.subcommand == "downtime":
        return run_downtime(args.start, args.end, args.tz, config.timezone)
    if args.subcommand == "email":
        circuit = Circuit(args.circuit, args.route, args.date)
        return run_email(args.email_name, args.file, circuit)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
