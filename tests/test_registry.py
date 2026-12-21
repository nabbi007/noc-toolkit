import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.registry import (
    Filter,
    ParserRegistrationError,
    Registry,
    UnknownParserError,
    discover_parsers,
    registry,
)


@pytest.fixture
def reg() -> Registry:
    return Registry()


@pytest.fixture
def empty_global_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[Registry]:
    """Swap the global registry's contents for an empty dict during the test."""
    monkeypatch.setattr(registry, "_parsers", {})
    yield registry


def test_register_stores_name_command_and_function(reg: Registry) -> None:
    @reg.register(name="bgp-summary", command="show bgp summary")
    def parse(text: str) -> str:
        return text.upper()

    info = reg.get("bgp-summary")
    assert info.name == "bgp-summary"
    assert info.command == "show bgp summary"
    assert info.func is parse
    assert info.func("ok") == "OK"
    assert "bgp-summary" in reg
    assert len(reg) == 1


def test_decorator_returns_the_function_unchanged(reg: Registry) -> None:
    def parse(text: str) -> str:
        return text

    assert reg.register(name="a", command="show a")(parse) is parse


def test_all_is_sorted_by_name(reg: Registry) -> None:
    for name in ("zeta", "alpha", "mid"):
        reg.register(name=name, command=f"show {name}")(lambda text: text)
    assert [info.name for info in reg.all()] == ["alpha", "mid", "zeta"]


def test_duplicate_name_is_a_clear_error_and_keeps_the_first(reg: Registry) -> None:
    @reg.register(name="optics", command="show interfaces diagnostics optics")
    def first(text: str) -> str:
        return "first"

    def second(text: str) -> str:
        return "second"

    with pytest.raises(ParserRegistrationError) as exc:
        reg.register(name="optics", command="show something else")(second)

    message = str(exc.value)
    assert "parser name 'optics' is already registered" in message
    assert "first" in message
    assert "second" in message
    assert reg.get("optics").func is first
    assert len(reg) == 1


def test_same_command_under_different_names_is_allowed(reg: Registry) -> None:
    reg.register(name="a", command="show x")(lambda text: text)
    reg.register(name="b", command="show x")(lambda text: text)
    assert len(reg) == 2


@pytest.mark.parametrize(
    ("name", "command", "expected"),
    [
        ("", "show x", "parser name must not be empty"),
        ("  ", "show x", "parser name must not be empty"),
        ("x", "", "parser 'x': command must not be empty"),
    ],
)
def test_empty_name_or_command_is_an_error(
    reg: Registry, name: str, command: str, expected: str
) -> None:
    with pytest.raises(ParserRegistrationError, match=expected):
        reg.register(name=name, command=command)


def test_filters_are_stored_with_the_parser(reg: Registry) -> None:
    shout = Filter(help="upper-case the result", apply=str.upper)
    reg.register(name="a", command="show a", filters={"shout": shout})(
        lambda text: text
    )
    assert reg.get("a").filters == {"shout": shout}
    assert reg.get("a").filters["shout"].apply("ok") == "OK"


def test_filter_takes_no_number_unless_it_has_a_default(reg: Registry) -> None:
    plain = Filter(help="x", apply=lambda result: result)
    numbered = Filter(help="x", apply=lambda result, n: result * int(n), default=2)
    reg.register(name="a", command="show a", filters={"p": plain, "n": numbered})(
        lambda text: text
    )
    assert reg.get("a").filters["p"].default is None
    assert reg.get("a").filters["n"].default == 2
    assert reg.get("a").filters["n"].apply("ab", 3) == "ababab"


def test_parser_without_filters_has_none(reg: Registry) -> None:
    reg.register(name="a", command="show a")(lambda text: text)
    assert reg.get("a").filters == {}


@pytest.mark.parametrize("flag", ["format", "help", "Down", "--down", "a b", ""])
def test_unusable_filter_name_is_an_error(reg: Registry, flag: str) -> None:
    with pytest.raises(ParserRegistrationError, match="cannot be used as a filter"):
        reg.register(
            name="a",
            command="show a",
            filters={flag: Filter(help="x", apply=lambda result: result)},
        )
    assert len(reg) == 0


def test_get_unknown_name_lists_what_is_registered(reg: Registry) -> None:
    reg.register(name="a", command="show a")(lambda text: text)
    with pytest.raises(UnknownParserError) as exc:
        reg.get("nope")
    assert str(exc.value) == "no parser named 'nope' (registered: a)"


def test_discover_finds_the_builtin_dummy_parser() -> None:
    discover_parsers()
    info = registry.get("dummy")
    assert info.command == "show dummy"
    assert info.func("  one \n\n two\n") == ["one", "two"]


def test_discover_twice_does_not_raise() -> None:
    discover_parsers()
    discover_parsers()


def test_discover_imports_every_module_in_a_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    empty_global_registry: Registry,
) -> None:
    pkg = tmp_path / "fake_parsers"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    for name in ("one", "two"):
        (pkg / f"{name}.py").write_text(
            "from noctk.registry import register\n"
            f'@register(name="{name}", command="show {name}")\n'
            "def parse(text: str) -> str:\n"
            "    return text\n"
        )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        discover_parsers("fake_parsers")
    finally:
        for mod in [m for m in sys.modules if m.startswith("fake_parsers")]:
            del sys.modules[mod]
    assert [info.name for info in empty_global_registry.all()] == ["one", "two"]


def test_cli_parsers_lists_the_dummy_parser(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parsers"]) == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert lines[0].split() == ["NAME", "COMMAND"]
    assert ["dummy", "show", "dummy"] in [line.split() for line in lines]
    assert captured.err == ""


def test_cli_parsers_output_is_sorted_and_aligned(
    monkeypatch: pytest.MonkeyPatch,
    empty_global_registry: Registry,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("noctk.cli.discover_parsers", lambda: None)
    empty_global_registry.register(name="lldp-neighbors", command="show lldp")(
        lambda text: text
    )
    empty_global_registry.register(name="bgp", command="show bgp summary")(
        lambda text: text
    )
    assert main(["parsers"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "NAME            COMMAND",
        "bgp             show bgp summary",
        "lldp-neighbors  show lldp",
    ]


def test_cli_parsers_with_nothing_registered(
    monkeypatch: pytest.MonkeyPatch,
    empty_global_registry: Registry,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("noctk.cli.discover_parsers", lambda: None)
    assert main(["parsers"]) == 0
    assert capsys.readouterr().out == "No parsers registered.\n"


def test_cli_global_flags_work_before_the_subcommand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--verbose", "parsers"]) == 0
    captured = capsys.readouterr()
    assert "dummy" in captured.out
    assert "DEBUG noctk.cli" in captured.err


def test_cli_help_mentions_the_parsers_command(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([]) == 0
    assert "parsers" in capsys.readouterr().out
