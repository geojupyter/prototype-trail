from __future__ import annotations

import json
from pathlib import Path

import pytest

from trail import Trail
from trail.jupyter.kernels import Kernels
from trail.jupyter.notebook import KernelSessionEvent
from trail.jupyter.server import Server

FIXTURE = Path(__file__).parent / 'fixtures' / 'iopub.json'


@pytest.fixture
def kernels(
        trail: Trail,
        monkeypatch: pytest.MonkeyPatch,
) -> Kernels:
    """The session's Kernels, patched so that no websocket connects."""
    monkeypatch.setattr(Kernels, '_connect', lambda self, kernel: None)
    out = trail.jupyter.session.kernels
    return out


def write_and_track_empty_notebook(
        trail: Trail,
        name: str = 'analysis.ipynb',
) -> Path:
    """Write an empty notebook in the project, track it and return its path."""
    path = trail.dir.parent / name
    path.write_text('{}', encoding='utf-8')
    trail.assets.add({path: None})
    return path


def test_captured_iopub_detects_a_kernel_restart(
        trail: Trail,
        server: Server,
        kernels: Kernels,
) -> None:
    write_and_track_empty_notebook(trail)
    kernels._update(server, [{'path': 'analysis.ipynb', 'kernel': {'id': 'K1', 'name': 'python3'}}])
    kernel = kernels.data[server.json.url, 'K1']
    messages = json.loads(FIXTURE.read_text(encoding='utf-8'))
    for payload in messages:
        kernels._receive(kernel, json.dumps(payload))
    sessions = trail.events.select('cls=KernelSessionEvent')
    assert [event.verb for event in sessions] == ['attached', 'restarted']


def test_sessions_attach_and_detach_notebooks(
        trail: Trail,
        server: Server,
        kernels: Kernels,
) -> None:
    first = write_and_track_empty_notebook(trail, 'a.ipynb')
    write_and_track_empty_notebook(trail, 'b.ipynb')
    kernels._update(server, [{'path': 'a.ipynb', 'kernel': {'id': 'K1', 'name': 'python3'}}])
    kernels._update(server, [
        {'path': 'a.ipynb', 'kernel': {'id': 'K1', 'name': 'python3'}},
        {'path': 'b.ipynb', 'kernel': {'id': 'K2', 'name': 'python3'}},
    ])
    # a.ipynb was renamed, so the server reports its new path on the same kernel
    first.rename(first.with_name('renamed.ipynb'))
    kernels._update(server, [
        {'path': 'renamed.ipynb', 'kernel': {'id': 'K1', 'name': 'python3'}},
        {'path': 'b.ipynb', 'kernel': {'id': 'K2', 'name': 'python3'}},
    ])
    kernels._update(server, [{'path': 'renamed.ipynb', 'kernel': {'id': 'K1', 'name': 'python3'}}])
    logged = [
        (event.verb, event.server_path, event.kernel_id)
        for event in trail.events
        if isinstance(event, KernelSessionEvent)
    ]
    assert logged == [
        ('attached', 'a.ipynb', 'K1'),
        ('attached', 'b.ipynb', 'K2'),
        ('attached', 'renamed.ipynb', 'K1'),
        ('detached', 'a.ipynb', 'K1'),
        ('detached', 'b.ipynb', 'K2'),
    ]
    assert (server.json.url, 'K2') not in kernels.data


def test_a_later_run_does_not_attach_a_logged_session_again(
        trail: Trail,
        server: Server,
        kernels: Kernels,
) -> None:
    write_and_track_empty_notebook(trail, 'a.ipynb')
    write_and_track_empty_notebook(trail, 'b.ipynb')
    sessions = [
        {'path': 'a.ipynb', 'kernel': {'id': 'K1', 'name': 'python3'}},
        {'path': 'b.ipynb', 'kernel': {'id': 'K1', 'name': 'python3'}},
    ]
    kernels._update(server, sessions)
    reopened = Trail(trail.dir)
    later = reopened.jupyter.session.kernels
    # b.ipynb was closed while Trail was not running
    later._update(server, sessions[:1])
    logged = [
        (event.verb, event.server_path)
        for event in reopened.events
        if isinstance(event, KernelSessionEvent)
    ]
    assert logged == [('attached', 'a.ipynb'), ('attached', 'b.ipynb'), ('detached', 'b.ipynb')]


def test_a_placeholder_session_is_not_a_notebook(
        trail: Trail,
        server: Server,
        kernels: Kernels,
) -> None:
    # JupyterLab starts a new notebook's kernel under a made-up path, then renames the session
    placeholder = '8a00f17e-3036-4608-be85-cd3fceba4b19'
    kernels._update(server, [{'path': placeholder, 'kernel': {'id': 'K1', 'name': 'python3'}}])
    write_and_track_empty_notebook(trail, 'Untitled.ipynb')
    kernels._update(server, [{'path': 'Untitled.ipynb', 'kernel': {'id': 'K1', 'name': 'python3'}}])
    kernels._update(server, [])
    logged = [
        (event.verb, event.server_path)
        for event in trail.events
        if isinstance(event, KernelSessionEvent)
    ]
    assert logged == [('attached', 'Untitled.ipynb'), ('detached', 'Untitled.ipynb')]
