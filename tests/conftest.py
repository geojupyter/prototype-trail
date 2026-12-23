from __future__ import annotations

from pathlib import Path

import pytest

from trail.watchdog import WatchdogSession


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
