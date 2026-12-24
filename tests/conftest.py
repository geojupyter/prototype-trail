from __future__ import annotations

from pathlib import Path

import pytest

from trail.trail import Trail
from trail.watchdog import WatchdogSession


def pytest_configure(config: pytest.Config) -> None:
    """Register the `init_record` marker."""
    config.addinivalue_line('markers', 'init_record: keep the initialized record of a new project')


@pytest.fixture(autouse=True)
def skip_initialized_record_unless_marked(
        request: pytest.FixtureRequest,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    A new project logs an initialized record first. Tests that count positions in a new project's
    log predate it, so it is left out unless a test is marked `init_record`.
    """
    if request.node.get_closest_marker('init_record') is None:
        monkeypatch.setattr(Trail, '_log_init', lambda self: None)


@pytest.fixture(autouse=True)
def zero_watchdog_settle_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set the watchdog settle wait to 0 so tests stop quickly."""
    monkeypatch.setattr(WatchdogSession, 'settle', 0)


@pytest.fixture(autouse=True)
def isolate_jupyter_runtime_dir(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep Jupyter runtime files in `tmp_path`, so tests ignore the user's servers."""
    monkeypatch.setenv('JUPYTER_RUNTIME_DIR', str(tmp_path / 'runtime'))
