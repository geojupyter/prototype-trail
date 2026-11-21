from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from trail import Trail
from trail.dir import Dir
from trail.event import AddDirEvent, Event, WatchdogEvent
from trail.jupyter.event import JupyterEvent


def append_sample_jupyter_event(trail: Trail) -> JupyterEvent:
    """Append a Jupyter event with nested metadata to the log and return it."""
    event = JupyterEvent(
        schema='test',
        data={
            'verb': 'updated',
            'path': '/full/path/to/map.jgis',
            'metadata': {'label': 'full attributes'},
        },
    )
    trail.events.append(event)
    return event


def test_old_records_default_to_unaccepted() -> None:
    trail = Trail()
    event: JupyterEvent = append_sample_jupyter_event(trail)
    data = event.to_record()
    del data['is_accepted']
    restored = Event.from_record(trail=trail, **data)
    assert isinstance(restored, JupyterEvent)
    assert restored.is_accepted is False


def test_rejecting_directory_registration_keeps_remaining_entry_type(tmp_path: Path) -> None:
    maps = tmp_path / 'maps'
    maps.mkdir()
    (tmp_path / '.ontrail').write_text('maps/\n')
    trail = Trail(tmp_path)
    maps_dir: Dir = trail.dirs[maps]
    added = next(event for event in trail.events if event.entry is maps_dir)
    assert isinstance(added, AddDirEvent)

    def deletions() -> list[WatchdogEvent]:
        """Return the logged events for the deletion of `maps`."""
        out = [
            event
            for event in trail.events
            if (
                isinstance(event, WatchdogEvent)
                and event.event_type == 'deleted'
                and event.entry is maps_dir
            )
        ]
        return out

    async def run() -> None:
        async with trail.watchdog.session:
            maps.rmdir()
            async with asyncio.timeout(5):
                while not deletions():
                    await asyncio.sleep(0.01)

    asyncio.run(run())
    deleted, = deletions()
    trail.events.finalize([deleted.id], [added.id])
    reopened = Trail(tmp_path)
    assert not reopened.assets
    assert reopened.events[deleted.id].entry is reopened.dirs[maps]
    assert reopened.dirs[maps].id == added.entry.id
    assert added.id not in reopened.events


@pytest.mark.parametrize('mutation', ['delete', 'clear', 'finalize'])
def test_watch_does_not_skip_arrivals_after_removing_events(mutation: str) -> None:
    async def run() -> None:
        trail = Trail()
        first: JupyterEvent = append_sample_jupyter_event(trail)
        append_sample_jupyter_event(trail)
        watching = trail.events.watch(timeout=1)
        if mutation == 'delete':
            del trail.events[first.id]
        elif mutation == 'clear':
            trail.events.clear()
        else:
            trail.events.finalize([], [first.id])
        new: JupyterEvent = append_sample_jupyter_event(trail)
        assert await anext(watching) is new
        following: JupyterEvent = append_sample_jupyter_event(trail)
        del trail.events[new.id]
        assert await anext(watching) is following
        await watching.aclose()
        assert not trail.events.watch.waiters

    asyncio.run(run())


def test_selected_events_have_independent_watcher_positions() -> None:
    async def run() -> None:
        trail = Trail()
        first: JupyterEvent = append_sample_jupyter_event(trail)
        append_sample_jupyter_event(trail)
        watching = trail.events.watch(timeout=1)
        selected = trail.events.select[:1]
        selected.clear()
        assert first.id in trail.events.positions
        new: JupyterEvent = append_sample_jupyter_event(trail)
        assert await anext(watching) is new
        await watching.aclose()

    asyncio.run(run())
