"""Command-line entry point for noctk."""

import argparse
import dataclasses
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from noctk import __version__
from noctk.config import ConfigError, default_config_path, load_config
from noctk.logging_setup import configure_logging
from noctk.registry import (
    ParseError,
    UnknownParserError,
    discover_parsers,
    registry,
)

log = logging.getLogger(__name__)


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
    discover_parsers()
    flags: dict[str, list[str]] = {}
    for info in registry.all():
        for flag, parser_filter in info.filters.items():
            flags.setdefault(flag, []).append(f"{info.name}: {parser_filter.help}")
    for flag, helps in sorted(flags.items()):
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


def run_parse(
    parser_name: str,
    file: str,
    output_format: str,
    filters: Sequence[str] = (),
) -> int:
    """Parse ``file`` with the named parser and print the result.

    ``filters`` names the parser's filters to apply before printing.
    Returns 0 on success, 1 if the file is not what the parser expects, and
    2 for an unknown parser, a filter the parser does not have, an
    unreadable file or an unsupported format.
    """
    discover_parsers()
    try:
        info = registry.get(parser_name)
    except UnknownParserError as exc:
        return fail(str(exc))
    for flag in filters:
        if flag not in info.filters:
            return fail(f"the {parser_name} parser has no --{flag} option")
    if output_format not in ("text", "json"):
        return fail(
            f"parse cannot print {output_format!r} output yet; "
            f"pass --format text or --format json"
        )
    try:
        if file == "-":
            text = sys.stdin.read()
        else:
            text = Path(file).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return fail(f"{file}: cannot read file: {exc.strerror}")
    try:
        result = info.func(text)
    except ParseError as exc:
        return fail(f"{file}: {exc}", code=1)
    for flag in filters:
        result = info.filters[flag].apply(result)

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
    args = parser.parse_args(argv)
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
        )
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
