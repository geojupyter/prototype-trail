from __future__ import annotations

import asyncio
import json
import os
import pickle
from pathlib import Path

import pytest

from trail import Trail
from trail.jupyter.server import JSON, JSONs, Secret, Server, normalize_url


def write_server_runtime_file(
        directory: Path,
        root: Path,
        *,
        token: str = 'runtime-secret',
        url: str = 'http://localhost:8888/base/',
        pid: int | None = None,
) -> Path:
    """Write a `jpserver-<pid>.json` runtime file, as a running Jupyter server does."""
    directory.mkdir(parents=True, exist_ok=True)
    if pid is None:
        pid = os.getpid()
    path = directory / f'jpserver-{pid}.json'
    data = {
        'url': url,
        'root_dir': str(root),
        'token': token,
        'pid': pid,
    }
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


def test_runtime_refresh_replaces_changed_details_and_skips_partial_files(
        trail: Trail,
        tmp_path: Path,
) -> None:
    files = JSONs(tmp_path / 'runtime')
    entries = files.data
    path = write_server_runtime_file(files.directory, tmp_path)
    (files.directory / 'jpserver-0.json').write_text('{', encoding='utf-8')
    files.refresh()
    assert len(files) == 1
    info = files[path]
    assert info.is_running
    assert info.token.value == 'runtime-secret'
    assert 'runtime-secret' not in repr(files)
    files.refresh()
    assert files[path] is info

    stat = path.stat()
    write_server_runtime_file(files.directory, tmp_path, token='new-secret')
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    files.refresh()
    assert files[path].token.value == 'new-secret'

    stat = path.stat()
    write_server_runtime_file(files.directory, tmp_path, token='alt-secret')
    assert path.stat().st_size == stat.st_size
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    files.refresh()
    assert files[path].token.value == 'alt-secret'
    path.unlink()
    files.refresh()
    assert not files
    assert files.data is entries
    # no: we should use `jsons` instead of `files`


def test_runtime_discovery_skips_unix_sockets_and_reads_password_flag(
        trail: Trail,
        tmp_path: Path,
) -> None:
    files = trail.jupyter.jsons
    path = write_server_runtime_file(files.directory, tmp_path, token='')
    data = json.loads(path.read_text(encoding='utf-8'))
    data['sock'] = '/tmp/jupyter.sock'
    data['password'] = True
    path.write_text(json.dumps(data), encoding='utf-8')

    servers = trail.jupyter.session.servers
    servers.refresh()
    assert not files
    assert not servers

    data['sock'] = ''
    path.write_text(json.dumps(data), encoding='utf-8')
    servers.refresh()
    assert files[path].is_password_protected
    server = servers[files[path].url]
    assert server.state == 'available'
    assert server.last_error == 'A token is required for password-protected servers'


def test_stale_process_and_deleted_file_stop_a_server(
        trail: Trail,
        tmp_path: Path,
) -> None:
    files = trail.jupyter.jsons
    path = write_server_runtime_file(files.directory, tmp_path, pid=999999999)
    servers = trail.jupyter.session.servers
    servers.refresh()
    server = next(iter(servers.values()))
    assert server.state == 'stopped'
    path.unlink()
    servers.refresh()
    assert server.is_stopped
    # no: title claims too much; does not actually test deleting a live server


def test_runtime_restart_on_same_url_replaces_credentials(
        trail: Trail,
        tmp_path: Path,
) -> None:
    files = trail.jupyter.jsons
    write_server_runtime_file(files.directory, tmp_path)
    servers = trail.jupyter.session.servers
    servers.refresh()
    first: Server = next(iter(servers.values()))
    write_server_runtime_file(files.directory, tmp_path, token='replacement-secret')
    servers.refresh()
    second: Server = next(iter(servers.values()))
    assert second is not first
    assert first.state == 'stopped'
    assert second.headers() == {'Authorization': 'token replacement-secret'}
    assert 'replacement-secret' not in repr(servers)
    assert 'replacement-secret' not in second.endpoint


def test_stale_runtime_file_cannot_hide_a_live_server(
        trail: Trail,
        tmp_path: Path,
) -> None:
    files = trail.jupyter.jsons
    write_server_runtime_file(files.directory, tmp_path)
    write_server_runtime_file(files.directory, tmp_path, token='stale', pid=999999999)
    servers = trail.jupyter.session.servers
    servers.refresh()
    server = next(iter(servers.values()))
    assert server.is_running
    assert server.json.pid == os.getpid()
    assert server.json.token.value == 'runtime-secret'


def test_project_overlap_and_map_scope(
        trail: Trail,
        tmp_path: Path,
) -> None:
    jupyter = trail.jupyter
    assert jupyter.overlaps(tmp_path)
    assert jupyter.overlaps(tmp_path.parent)
    assert jupyter.overlaps(tmp_path / 'nested')
    assert not jupyter.overlaps(tmp_path.parent / 'unrelated')
    assert jupyter.is_inside(tmp_path)
    assert jupyter.is_inside(tmp_path / 'nested')
    assert not jupyter.is_inside(tmp_path.parent)


def test_secrets_and_base_urls() -> None:
    secret = Secret('sensitive-value')
    assert repr(secret) == '<secret>'
    assert str(secret) == '<secret>'
    with pytest.raises(TypeError, match='cannot be pickled'):
        pickle.dumps(secret)
    assert normalize_url('https://localhost:8888/user/a') == 'https://localhost:8888/user/a/'
    for url in ('http://x/?token=secret', 'http://user:secret@x/', 'ftp://x/', 'http://x/#secret'):
        with pytest.raises(ValueError):
            normalize_url(url)
    info = JSON(url='http://localhost/', root=Path('/tmp'), token=secret)
    assert 'sensitive-value' not in repr(info)


def test_session_is_explicit_and_deletion_makes_a_fresh_run(trail: Trail) -> None:
    jupyter = trail.jupyter
    session = jupyter.session
    assert not session.is_active
    assert not session.start()

    async def run() -> None:
        assert session.start()
        assert session.start()
        assert session.is_active
        task = session.task
        del jupyter.session
        assert jupyter.session is not session
        await asyncio.gather(task, return_exceptions=True)
        assert not session.is_active
        async with jupyter.session:
            assert jupyter.session.is_active
        assert not jupyter.session.is_active
        assert trail.lock.fd is None

    asyncio.run(run())
