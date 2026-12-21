import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from noctk.config import ENV_VARS


@pytest.fixture(autouse=True)
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the home folder at an empty temp dir and clear NOCTK_* variables.

    This runs for every test, so no test can read the real ~/.noctk.toml or
    pick up settings from the developer's shell.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    return home


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    """Undo any logging configuration a test applied to the root logger."""
    root = logging.getLogger()
    handlers = root.handlers[:]
    level = root.level
    yield
    for handler in root.handlers[:]:
        if handler not in handlers:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)
