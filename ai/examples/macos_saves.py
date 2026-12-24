"""Print how many notebook saves through a Jupyter server are logged a second time, as a write of their own."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.getcwd())
COUNT = 12


async def one_project(url: str, token: str, root: Path, index: int, rests: list[float], results: list) -> None:
    """Save one notebook after each rest. Note the records of each save."""
    from tests.jupyter.test_server_live import NOTEBOOK, request_jupyter_server, wait_until
    from trail import Trail
    from trail.event import FileAccessEvent
    from trail.jupyter.notebook import ContentsServiceV1Event
    from trail.jupyter.session import JupyterSession

    project = root / f'p{index}'
    project.mkdir()
    (project / '.ontrail').write_text('./\n*.ipynb\n')
    (project / 'analysis.ipynb').write_text(json.dumps(NOTEBOOK))
    trail = Trail(project)
    trail.jupyter.connect(url=url, token=token, root=root)
    claims = []
    claim = JupyterSession.claim

    def noted_claim(event: FileAccessEvent) -> bool:
        """Note how long after the last save the file session started."""
        run = trail.jupyter.session.runs.get(Path(event.src_path))
        is_claimed = claim(trail.jupyter.session, event)
        late = None
        if run is not None:
            late = event.started.timestamp() - run.saves[-1]
        claims.append((late, is_claimed))
        return is_claimed

    trail.jupyter.session.claim = noted_claim
    async with trail.watchdog.session, trail.jupyter.session:
        await wait_until(lambda: any(server.state == 'subscribed' for server in trail.jupyter.session.servers.values()))
        await asyncio.sleep(index * 0.4)
        for number, rest in enumerate(rests):
            await asyncio.sleep(rest)
            previous = len(trail.events)
            claims.clear()
            cells = [{'cell_type': 'markdown', 'id': 'c', 'metadata': {}, 'source': 'x' * (index + number + 1)}]
            body = {'type': 'notebook', 'format': 'json', 'content': {**NOTEBOOK, 'cells': cells}}
            await request_jupyter_server(f'{url}api/contents/p{index}/analysis.ipynb', 'PUT', body)
            await asyncio.sleep(3)
            writes = [event for event in trail.events.select[previous:] if isinstance(event, FileAccessEvent)]
            results.append((rest, len(writes), list(claims)))
    saves = sum(event.saves for event in trail.events if isinstance(event, ContentsServiceV1Event))
    if saves != len(rests):
        print(f'p{index}: {saves} saves logged, {len(rests)} made')


async def every_project(url: str, token: str, root: Path, rests: list[float]) -> list:
    """Run all projects at once."""
    from tests.jupyter.test_server_live import wait_until_server_answers

    await wait_until_server_answers(url)
    results = []
    async with asyncio.TaskGroup() as group:
        for index in range(COUNT):
            group.create_task(one_project(url, token, root, index, rests, results))
    return results


def main() -> None:
    """Start a server and save through it."""
    import trail

    sys.stdout.reconfigure(line_buffering=True)
    print(trail.__file__)
    root = Path(os.path.realpath(tempfile.mkdtemp(prefix='macos-saves-', dir=sys.argv[1])))
    rests = [float(rest) for rest in sys.argv[2].split(',')]
    os.environ['JUPYTER_RUNTIME_DIR'] = str(root / 'runtime')
    (root / 'runtime').mkdir()
    from tests.jupyter.test_server_live import TOKEN, running_jupyter_server

    try:
        with running_jupyter_server(root) as url:
            results = asyncio.run(every_project(url, TOKEN, root, rests))
        for rest in sorted(set(rests)):
            chosen = [result for result in results if result[0] == rest]
            twice = sum(result[1] > 0 for result in chosen)
            late = sorted(round(1000 * late) for result in chosen for late, _ in result[2] if late is not None)
            none = sum(not result[2] for result in chosen)
            print(f'{rest:4} s of rest: {twice} of {len(chosen)} saves logged twice, {none} without a file event. '
                  f'The file event came {late} ms after the save')
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
