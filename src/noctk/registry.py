"""Parser registry: each parser registers itself with a decorator.

To add a parser, drop a module into ``noctk/parsers/`` containing::

    from noctk.registry import register

    @register(name="bgp-summary", command="show bgp summary")
    def parse_bgp_summary(text: str) -> ...:
        ...  # raise ParseError if the text is not what the parser expects

Every module in that package is imported by ``discover_parsers()``, so the
CLI never needs editing.
"""

import importlib
import pkgutil
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

ParserFunc = Callable[[str], Any]

PARSERS_PACKAGE = "noctk.parsers"


RenderFunc = Callable[[Any], str]


_FILTER_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_RESERVED_FILTER_NAMES = frozenset({"format", "help"})


class ParseError(Exception):
    """The text given to a parser is not the output it expects."""


class ParserRegistrationError(Exception):
    """A parser could not be registered."""


class FilterValueError(ValueError):
    """The number given to a filter is not one it can use."""


class UnknownParserError(KeyError):
    """No parser is registered under the requested name."""

    def __str__(self) -> str:
        return str(self.args[0])


@dataclass(frozen=True, slots=True)
class Filter:
    """An optional ``--flag`` for ``noctk parse`` that narrows a parser's result.

    ``apply`` takes the parser's result and returns a result of the same
    type, so the filter works for text and JSON output alike.

    A filter with a ``default`` takes an optional number on the command line
    (``--busy`` or ``--busy 90``). Its ``apply`` is called with the result
    and that number, and raises FilterValueError for a number it cannot use.
    """

    help: str
    apply: Callable[..., Any]
    default: float | None = None


@dataclass(frozen=True, slots=True)
class ParserInfo:
    name: str
    command: str
    func: ParserFunc
    render: RenderFunc | None = None
    """Turns the parser's result into plain text; None means print JSON."""
    filters: Mapping[str, Filter] = field(default_factory=dict)
    """Flags ``noctk parse`` offers for this parser, by name without ``--``."""

    @property
    def origin(self) -> str:
        """Where the parser function is defined, as ``module.function``."""
        return f"{self.func.__module__}.{self.func.__qualname__}"


class Registry:
    """Parsers by name."""

    def __init__(self) -> None:
        self._parsers: dict[str, ParserInfo] = {}

    def register[F: ParserFunc](
        self,
        *,
        name: str,
        command: str,
        render: RenderFunc | None = None,
        filters: Mapping[str, Filter] | None = None,
    ) -> Callable[[F], F]:
        """Return a decorator that registers a parser and leaves it unchanged.

        ``name`` is the unique short name; ``command`` is the router command
        whose output the parser reads; ``render`` optionally formats the
        parser's result as plain text for ``noctk parse``; ``filters`` maps
        flag names to Filters, each offered as ``noctk parse --<name>``. Raises
        ParserRegistrationError if the name is already taken or either value
        is empty.
        """
        if not name.strip():
            raise ParserRegistrationError("parser name must not be empty")
        if not command.strip():
            raise ParserRegistrationError(f"parser {name!r}: command must not be empty")
        for flag in filters or {}:
            if not _FILTER_NAME_RE.match(flag) or flag in _RESERVED_FILTER_NAMES:
                raise ParserRegistrationError(
                    f"parser {name!r}: {flag!r} cannot be used as a filter name"
                )

        def decorator(func: F) -> F:
            info = ParserInfo(
                name=name,
                command=command,
                func=func,
                render=render,
                filters=dict(filters or {}),
            )
            existing = self._parsers.get(name)
            if existing is not None:
                raise ParserRegistrationError(
                    f"parser name {name!r} is already registered by "
                    f"{existing.origin}; cannot register {info.origin} "
                    f"under the same name"
                )
            self._parsers[name] = info
            return func

        return decorator

    def get(self, name: str) -> ParserInfo:
        try:
            return self._parsers[name]
        except KeyError:
            known = ", ".join(sorted(self._parsers)) or "none"
            raise UnknownParserError(
                f"no parser named {name!r} (registered: {known})"
            ) from None

    def all(self) -> list[ParserInfo]:
        """Return every registered parser, sorted by name."""
        return sorted(self._parsers.values(), key=lambda info: info.name)

    def __contains__(self, name: object) -> bool:
        return name in self._parsers

    def __len__(self) -> int:
        return len(self._parsers)


registry = Registry()
register = registry.register


def discover_parsers(package: str = PARSERS_PACKAGE) -> None:
    """Import every module in ``package`` so its parsers register themselves."""
    pkg = importlib.import_module(package)
    for module in pkgutil.iter_modules(pkg.__path__, prefix=f"{package}."):
        importlib.import_module(module.name)
