"""Load noctk settings from ~/.noctk.toml and NOCTK_* environment variables.

Precedence, lowest to highest: built-in defaults, the TOML file, environment
variables. Command-line flags are applied on top by the CLI.

Example ``~/.noctk.toml``::

    log_level = "INFO"
    output_format = "json"
    netbox_url = "https://netbox.example.net"
    timezone = "Africa/Lagos"
"""

import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

from noctk.downtime import DowntimeError, load_zone

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
OutputFormat = Literal["text", "json", "md"]

LOG_LEVELS: tuple[LogLevel, ...] = get_args(LogLevel)
OUTPUT_FORMATS: tuple[OutputFormat, ...] = get_args(OutputFormat)

CONFIG_FILENAME = ".noctk.toml"

# Environment variable -> Config field.
ENV_VARS: dict[str, str] = {
    "NOCTK_LOG_LEVEL": "log_level",
    "NOCTK_OUTPUT_FORMAT": "output_format",
    "NOCTK_NETBOX_URL": "netbox_url",
    "NOCTK_TIMEZONE": "timezone",
}


class ConfigError(Exception):
    """The config file or an environment variable could not be used."""


@dataclass(frozen=True, slots=True)
class Config:
    log_level: LogLevel = "WARNING"
    output_format: OutputFormat = "text"
    netbox_url: str | None = None
    timezone: str = "UTC"
    """IANA time zone name for times typed on the command line."""


def default_config_path() -> Path:
    """Return ``~/.noctk.toml`` for the current user."""
    return Path.home() / CONFIG_FILENAME


def load_config(
    path: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Config:
    """Build a Config from the TOML file and the environment.

    With ``path=None`` the default file is used and a missing file is fine.
    An explicit ``path`` must exist. ``env`` defaults to ``os.environ``.
    Raises ConfigError with the file path or variable name on any bad input.
    """
    explicit = path is not None
    file_path = path if path is not None else default_config_path()
    values: dict[str, Any] = {}

    data = _read_toml(file_path, required=explicit)
    unknown = sorted(set(data) - set(ENV_VARS.values()))
    if unknown:
        allowed = ", ".join(ENV_VARS.values())
        raise ConfigError(
            f"{file_path}: unknown setting(s) {', '.join(unknown)} (allowed: {allowed})"
        )
    for key, raw in data.items():
        values[key] = _VALIDATORS[key](raw, f"{file_path}: {key}")

    environ = os.environ if env is None else env
    for var, field in ENV_VARS.items():
        raw = environ.get(var, "")
        if raw:  # Empty means unset.
            values[field] = _VALIDATORS[field](raw, var)

    return Config(**values)


def _read_toml(path: Path, *, required: bool) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError:
        if required:
            raise ConfigError(f"{path}: config file not found") from None
        return {}
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read config file: {exc.strerror}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path}: config file is not valid UTF-8") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from None


def _require_str(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(
            f"{where} must be a string, got {type(value).__name__} {value!r}"
        )
    return value.strip()


def _validate_log_level(value: object, where: str) -> LogLevel:
    text = _require_str(value, where).upper()
    for level in LOG_LEVELS:
        if level == text:
            return level
    raise ConfigError(f"{where} must be one of {', '.join(LOG_LEVELS)}, got {value!r}")


def _validate_output_format(value: object, where: str) -> OutputFormat:
    text = _require_str(value, where).lower()
    for fmt in OUTPUT_FORMATS:
        if fmt == text:
            return fmt
    raise ConfigError(
        f"{where} must be one of {', '.join(OUTPUT_FORMATS)}, got {value!r}"
    )


def _validate_url(value: object, where: str) -> str:
    text = _require_str(value, where)
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(
            f"{where} must be an http:// or https:// URL with a host, got {value!r}"
        )
    return text


def _validate_timezone(value: object, where: str) -> str:
    text = _require_str(value, where)
    try:
        load_zone(text)
    except DowntimeError as exc:
        raise ConfigError(f"{where}: {exc}") from None
    return text


_VALIDATORS: dict[str, Callable[[object, str], Any]] = {
    "log_level": _validate_log_level,
    "output_format": _validate_output_format,
    "netbox_url": _validate_url,
    "timezone": _validate_timezone,
}
