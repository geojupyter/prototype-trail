from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4

import pytest
from tornado.httpclient import AsyncHTTPClient, HTTPRequest

from trail import Trail
from trail.event import FileAccessEvent
from trail.jupyter.notebook import ContentsServiceV1Event
from trail.jupyter.session import JupyterSession

# a token per test process, so a test never talks to another process's server
TOKEN = f'trail-{uuid4().hex}'
NOTEBOOK = {'cells': [], 'metadata': {}, 'nbformat': 4, 'nbformat_minor': 5}


async def request_jupyter_server(
        url: str,
        method: str = 'GET',
        body: dict | None = None,
) -> dict | list:
    """Send an authorized request to the server and return its decoded JSON reply."""
    data = None
    if body is not None:
        data = json.dumps(body)
    request = HTTPRequest(
        url,
        method=method,
        body=data,
        headers={'Authorization': f'token {TOKEN}'},
        allow_nonstandard_methods=True,
    )
    response = await AsyncHTTPClient().fetch(request)
    if not response.body:
        return {}
    out = json.loads(response.body)
    return out


@contextmanager
def running_jupyter_server(root: Path) -> Iterator[str]:
    """Run `jupyter_server` on a free port, rooted at `root`. Yield its URL."""
    pytest.importorskip('jupyter_server')
    # the server picks a free port and writes its url to its runtime file
    server = subprocess.Popen(
        [
            sys.executable, '-m', 'jupyter_server',
            '--ServerApp.port=0',
            '--ServerApp.ip=127.0.0.1',
            f'--IdentityProvider.token={TOKEN}',
            f'--ServerApp.root_dir={root}',
            '--ServerApp.open_browser=False',
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    runtime = Path(os.environ['JUPYTER_RUNTIME_DIR']) / f'jpserver-{server.pid}.json'
    try:
        deadline = time.monotonic() + 30
        url = None
        # the file can exist before the server has written it
        while url is None:
            assert server.poll() is None, 'the server exited'
            assert time.monotonic() < deadline, 'the server wrote no runtime file'
            with suppress(OSError, ValueError, KeyError):
                url = json.loads(runtime.read_text(encoding='utf-8'))['url']
            time.sleep(0.1)
        yield url
    finally:
        server.terminate()
        server.wait(10)


async def wait_until(
        predicate: Callable[[], bool],
        timeout: float = 30,
) -> None:
    """Poll `predicate()` until true. Raise TimeoutError after `timeout` seconds."""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.05)


async def wait_until_server_answers(url: str) -> None:
    """Poll `api/status` until the server answers."""
    async with asyncio.timeout(30):
        while True:
            try:
                await request_jupyter_server(f'{url}api/status')
                return
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.2)


def make_project_with_notebook(tmp_path: Path) -> Path:
    """Make a project folder that tracks `*.ipynb` and holds `analysis.ipynb`."""
    root = tmp_path.resolve() / 'project'
    root.mkdir()
    (root / '.ontrail').write_text('./\n*.ipynb\n', encoding='utf-8')
    (root / 'analysis.ipynb').write_text(json.dumps(NOTEBOOK), encoding='utf-8')
    return root


@pytest.mark.skipif(sys.platform != 'linux', reason='only inotify reports closes')
def test_saves_through_the_server_are_one_record_with_their_writes(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_project_with_notebook(tmp_path)
    monkeypatch.setattr(JupyterSession, 'interval', 0.2)
    trail = Trail(root)
    path = root / 'analysis.ipynb'

    async def run(url: str) -> None:
        await wait_until_server_answers(url)
        trail.jupyter.connect(url=url, token=TOKEN, root=root)
        session = trail.watchdog.session
        session.fold_settle = 0.2
        async with session, trail.jupyter.session:
            server = trail.jupyter.session.servers[url]
            await wait_until(lambda: server.state == 'subscribed')
            for count in range(3):
                cells = [{'cell_type': 'markdown', 'id': f'c{count}', 'metadata': {}, 'source': 'x' * count}]
                body = {'type': 'notebook', 'format': 'json', 'content': {**NOTEBOOK, 'cells': cells}}
                await request_jupyter_server(f'{url}api/contents/analysis.ipynb', 'PUT', body)
                await asyncio.sleep(0.4)
            # the last save's file session ends before the run is logged
            await asyncio.sleep(0.5)

    with running_jupyter_server(root) as url:
        asyncio.run(run(url))
    [saved] = [
        event
        for event in trail.events
        if isinstance(event, ContentsServiceV1Event)
    ]
    assert saved.saves == 3
    assert saved.writes == 3
    assert saved.entry is trail.assets[path]
    rewrites = [
        event
        for event in trail.events
        if isinstance(event, FileAccessEvent)
        and event.src_path == str(path)
        and event.event_type == 'modified'
    ]
    assert rewrites == []
