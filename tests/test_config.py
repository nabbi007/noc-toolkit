import dataclasses
import logging
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.config import Config, ConfigError, default_config_path, load_config


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_tests_use_fake_home_not_the_real_one(fake_home: Path) -> None:
    assert default_config_path() == fake_home / ".noctk.toml"
    assert Path("~").expanduser() == fake_home


def test_defaults_when_no_file_and_no_env() -> None:
    assert load_config() == Config(
        log_level="WARNING", output_format="text", netbox_url=None, timezone="UTC"
    )


def test_reads_default_file_from_home(fake_home: Path) -> None:
    write(
        fake_home / ".noctk.toml",
        'log_level = "INFO"\n'
        'output_format = "json"\n'
        'netbox_url = "https://netbox.example.net"\n',
    )
    assert load_config() == Config(
        log_level="INFO",
        output_format="json",
        netbox_url="https://netbox.example.net",
    )


def test_partial_file_keeps_other_defaults(tmp_path: Path) -> None:
    path = write(tmp_path / "c.toml", 'output_format = "md"\n')
    assert load_config(path) == Config(output_format="md")


def test_values_are_normalised(tmp_path: Path) -> None:
    path = write(tmp_path / "c.toml", 'log_level = " debug "\noutput_format = "JSON"\n')
    config = load_config(path)
    assert config.log_level == "DEBUG"
    assert config.output_format == "json"


def test_env_overrides_file(tmp_path: Path) -> None:
    path = write(
        tmp_path / "c.toml",
        'log_level = "INFO"\n'
        'output_format = "json"\n'
        'netbox_url = "https://file.example.net"\n',
    )
    env = {
        "NOCTK_LOG_LEVEL": "error",
        "NOCTK_OUTPUT_FORMAT": "md",
        "NOCTK_NETBOX_URL": "http://env.example.net:8000",
    }
    assert load_config(path, env=env) == Config(
        log_level="ERROR",
        output_format="md",
        netbox_url="http://env.example.net:8000",
    )


def test_env_is_read_from_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOCTK_LOG_LEVEL", "INFO")
    assert load_config().log_level == "INFO"


def test_empty_env_var_is_treated_as_unset(tmp_path: Path) -> None:
    path = write(tmp_path / "c.toml", 'log_level = "INFO"\n')
    assert load_config(path, env={"NOCTK_LOG_LEVEL": ""}).log_level == "INFO"


def test_config_is_frozen() -> None:
    config = Config()
    with pytest.raises(dataclasses.FrozenInstanceError):
        config.log_level = "DEBUG"  # type: ignore[misc]


def test_missing_explicit_file_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "nope.toml"
    with pytest.raises(ConfigError, match="config file not found") as exc:
        load_config(path)
    assert str(path) in str(exc.value)


def test_bad_toml_names_file_and_line(tmp_path: Path) -> None:
    path = write(tmp_path / "c.toml", 'log_level = "INFO"\nthis is not toml\n')
    with pytest.raises(ConfigError) as exc:
        load_config(path)
    message = str(exc.value)
    assert message.startswith(f"{path}: invalid TOML: ")
    assert "line 2" in message


def test_non_utf8_file_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_bytes(b'log_level = "\xff"\n')
    with pytest.raises(ConfigError, match="not valid UTF-8") as exc:
        load_config(path)
    assert str(path) in str(exc.value)


def test_unreadable_path_is_an_error(fake_home: Path) -> None:
    (fake_home / ".noctk.toml").mkdir()
    with pytest.raises(ConfigError, match="cannot read config file") as exc:
        load_config()
    assert str(fake_home / ".noctk.toml") in str(exc.value)


def test_unknown_key_is_an_error(tmp_path: Path) -> None:
    path = write(tmp_path / "c.toml", 'log_levle = "INFO"\n')
    with pytest.raises(ConfigError) as exc:
        load_config(path)
    assert str(exc.value).startswith(f"{path}: unknown setting(s) log_levle")


@pytest.mark.parametrize(
    ("toml", "expected"),
    [
        ('log_level = "LOUD"', "log_level must be one of DEBUG, INFO, WARNING"),
        ("log_level = 10", "log_level must be a string, got int 10"),
        ('output_format = "xml"', "output_format must be one of text, json, md"),
        ("output_format = true", "output_format must be a string, got bool"),
        ('netbox_url = "netbox.example.net"', "netbox_url must be an http://"),
        ('netbox_url = "ftp://netbox.example.net"', "netbox_url must be an http://"),
        ('netbox_url = "https://"', "netbox_url must be an http://"),
        ('timezone = "Lagos"', "timezone: unknown time zone 'Lagos'"),
        ("timezone = 1", "timezone must be a string, got int 1"),
    ],
)
def test_bad_file_value_names_file_and_key(
    tmp_path: Path, toml: str, expected: str
) -> None:
    path = write(tmp_path / "c.toml", toml + "\n")
    with pytest.raises(ConfigError) as exc:
        load_config(path)
    assert str(exc.value).startswith(f"{path}: {expected}")


@pytest.mark.parametrize(
    ("var", "value", "expected"),
    [
        ("NOCTK_LOG_LEVEL", "LOUD", "NOCTK_LOG_LEVEL must be one of"),
        ("NOCTK_OUTPUT_FORMAT", "xml", "NOCTK_OUTPUT_FORMAT must be one of"),
        ("NOCTK_NETBOX_URL", "netbox", "NOCTK_NETBOX_URL must be an http://"),
        ("NOCTK_TIMEZONE", "Mars/Base", "NOCTK_TIMEZONE: unknown time zone"),
    ],
)
def test_bad_env_value_names_the_variable(var: str, value: str, expected: str) -> None:
    with pytest.raises(ConfigError) as exc:
        load_config(env={var: value})
    assert str(exc.value).startswith(expected)


def test_cli_config_flag_sets_log_level(tmp_path: Path) -> None:
    path = write(tmp_path / "c.toml", 'log_level = "INFO"\n')
    assert main(["--config", str(path)]) == 0
    assert logging.getLogger().level == logging.INFO


def test_cli_verbose_overrides_config_log_level(tmp_path: Path) -> None:
    path = write(tmp_path / "c.toml", 'log_level = "ERROR"\n')
    assert main(["--config", str(path), "--verbose"]) == 0
    assert logging.getLogger().level == logging.DEBUG


def test_cli_uses_home_config_by_default(fake_home: Path) -> None:
    write(fake_home / ".noctk.toml", 'log_level = "ERROR"\n')
    assert main([]) == 0
    assert logging.getLogger().level == logging.ERROR


def test_cli_config_flag_expands_tilde(fake_home: Path) -> None:
    write(fake_home / "other.toml", 'log_level = "INFO"\n')
    assert main(["--config", "~/other.toml"]) == 0
    assert logging.getLogger().level == logging.INFO


def test_cli_bad_config_prints_error_and_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path / "c.toml", "log_level = [\n")
    assert main(["--config", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"noctk: error: {path}: invalid TOML: ")
    assert "Traceback" not in captured.err


def test_cli_missing_config_flag_file_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "missing.toml"
    assert main(["--config", str(path)]) == 2
    assert capsys.readouterr().err == (f"noctk: error: {path}: config file not found\n")


def test_cli_bad_env_value_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NOCTK_OUTPUT_FORMAT", "xml")
    assert main([]) == 2
    assert "NOCTK_OUTPUT_FORMAT must be one of" in capsys.readouterr().err


def test_timezone_from_file_then_env(tmp_path: Path) -> None:
    path = write(tmp_path / "c.toml", 'timezone = " Africa/Lagos "\n')
    assert load_config(path).timezone == "Africa/Lagos"
    env = {"NOCTK_TIMEZONE": "Europe/London"}
    assert load_config(path, env=env).timezone == "Europe/London"
