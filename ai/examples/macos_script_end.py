"""Print how often a change is logged that a script makes right before it ends, without stopping its Trail."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT = '''
import asyncio, sys, time, warnings
from pathlib import Path
warnings.simplefilter('ignore')
from trail import Trail

folder, change, rest, pause, how = Path(sys.argv[1]), sys.argv[2], float(sys.argv[3]), float(sys.argv[4]), sys.argv[5]

async def main():
    data = folder / 'data.csv'
    data.write_text('old\\n')
    trail = Trail(folder)
    trail.ontrail(data)
    await asyncio.sleep(rest)
    if change == 'write':
        data.write_text('longer\\n')
    elif change == 'delete':
        data.unlink()
    else:
        (folder / 'new.csv').write_text('new\\n')
    if pause:
        await asyncio.sleep(pause)
    if how == 'stop':
        await trail.watchdog.session.stop()

asyncio.run(main())
'''


def is_logged(change: str, rest: float, pause: float, how: str) -> bool:
    """Run the script once, and look for the change in the log it leaves."""
    folder = Path(tempfile.mkdtemp(prefix='script-end-', dir=sys.argv[1]))
    try:
        subprocess.run([sys.executable, '-c', SCRIPT, str(folder), change, str(rest), str(pause), how], check=True, stdout=subprocess.DEVNULL)
        lines = []
        for path in (folder / '.trail').rglob('*.jsonl'):
            lines += path.read_text().splitlines()
        text = '\n'.join(lines)
        if change == 'delete':
            return any(json.loads(line).get('event_type') == 'deleted' for line in lines)
        if change == 'new':
            return 'new.csv' in text
        return any(json.loads(line).get('event_type') == 'modified' or 'modified' in json.dumps(json.loads(line).get('accesses', json.loads(line))) for line in lines)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main() -> None:
    count = int(sys.argv[2])
    rests = [float(value) for value in sys.argv[3].split(',')]
    cases = [(change, rest, pause, how) for how in sys.argv[5].split(',') for rest in rests for pause in [float(value) for value in sys.argv[6].split(',')] for change in ('write', 'delete', 'new')]
    with ThreadPoolExecutor(int(sys.argv[4])) as pool:
        found = {case: [pool.submit(is_logged, *case) for _ in range(count)] for case in cases}
        for (change, rest, pause, how), results in found.items():
            total = sum(result.result() for result in results)
            print(f'{how:5} after {rest:4} s of rest and {pause:4} s before the end: {change:6} logged {total} of {count}', flush=True)


if __name__ == '__main__':
    main()
