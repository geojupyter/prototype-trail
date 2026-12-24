# Plan: Trail on macOS

Trail should record the same history of a project on a Mac as on Linux, as far as macOS tells it what happens. Today, ten tests of file events fail there. This plan gives Trail its own observer for macOS, which reads the same events as before and draws other conclusions from them.

The [report](../report/12-23-1-macos-support.md) explains why the tests fail and what macOS tells a program. The [working note](../notes/12-23-1-macos-support.md) has the evidence, the commands and the attempts that failed.

## Overview

- The goal is that file, folder and dataset events on macOS become the same records as on Linux. Reads stay invisible, since macOS does not report them.
- All steps below are implemented on the local branch `macos`, one commit each. They were tested on Linux, with a stand-in for macOS's events. Nothing has run on a Mac.
- Trail takes an event of macOS only as a hint to look at a path. It keeps what each path held, looks again when an event names the path, and reports the difference.
- The new code is in `src/trail/observer.py` and `src/trail/macos/`. `src/trail/watchdog.py` changes in five methods. Linux keeps watchdog's own observer and its present behavior.
- What comes next is a run of the test suite and of the [probe script](../examples/macos_probe.py) on a Mac, to answer the [open questions](#questions-for-a-mac).

## Status

Each step is one commit and leaves the test suite passing, except for a test of the welcome message that also fails on `slice/ai`.

- [x] Step 1: Report, plan and working note
- [x] Step 2: Compare each path with what it held before (`trail.macos.states`, `trail.macos.translate`)
- [x] Step 3: Watch directories on macOS with Trail's own observer (`trail.observer`, `trail.macos.observer`)
- [x] Step 4: Wait for the last changes when a session stops
- [x] Step 5: Keep a long write of a new file in one record
- [x] Step 6: Recover when macOS dropped events
- [x] Step 7: Follow files under names macOS does not tell apart
- [x] Step 8: Run the test suite on Linux with a stand-in for FSEvents
- [x] Step 9: A script that shows what a real Mac reports
- [x] Step 10: Run the tests of writes, and the CI, on macOS
- [x] Step 11: Keep a deletion that is found while a session stops
- [x] Step 12: Look only as far as a watch goes after macOS dropped events
- [x] Step 13: Let the stand-in name a replaced file, as a Mac does
- [x] Step 14: Wait for the last change itself when a session stops, not for a fixed time
- [x] Step 15: Test more of what GitHub's Macs showed
- [ ] Open: Run the suite and the probe on a Mac
- [ ] Open: One file tracked under two spellings

## What exists without this branch

Trail watches directories with watchdog, a Python library that uses the events of each operating system. The run of the watcher is a [`WatchdogSession`](../../src/trail/watchdog.py#L892). It owns a watchdog *observer*, which reads the system's events on its own thread. The observer passes them to Trail's [`Handler`](../../src/trail/watchdog.py#L662), which queues them for the event loop. The session then folds the events of a file into one record per write.

On macOS, watchdog's observer reads FSEvents. FSEvents repeats old news with each event and reports a rename as two unconnected events. watchdog takes each event at its word. A deleted dataset is therefore logged as created and then deleted. The CI ran only on Linux for this reason, and the tests of real writes were skipped everywhere else.

## How it fits together

Two new parts do the work. The module [`trail.observer`](../../src/trail/observer.py) picks the observer for the platform. The package [`trail.macos`](../../src/trail/macos/__init__.py) holds the observer for macOS in three modules:

| Module | What it holds |
|---|---|
| [`trail.macos.states`](../../src/trail/macos/states.py) | `State`, what a path holds, and `States`, what each path held when Trail last looked |
| [`trail.macos.translate`](../../src/trail/macos/translate.py) | `Translator`, which compares paths with their states and returns watchdog's events. It makes no macOS call, so its tests run anywhere |
| [`trail.macos.observer`](../../src/trail/macos/observer.py) | `MacObserver`, the watchdog observer that feeds the `Translator`. It can only be imported on macOS |

### Objects and how to reach them

Everything is reached from a `Trail`. Solid arrows are attributes, and the dotted arrow is a lookup by key.

```mermaid
flowchart TD
    trail(["Trail"]) -- ".watchdog" --> watchdog(["Watchdog"])
    watchdog -- ".session" --> session(["WatchdogSession"])
    session -- ".observer" --> observer(["MacObserver"])
    session -- ".handler" --> handler(["Handler"])
    observer -- ".translator" --> translator(["Translator"])
    translator -- ".states" --> states(["States"])
    states -. "[path]" .-> state(["State"])
```

### The way of a change

Read the diagram from the top. The names on the arrows are what is passed on.

```mermaid
flowchart TD
    fsevents["FSEvents, one stream for each watch"] -- "paths, inode numbers, flags" --> emitter["_MacEmitter.events_callback"]
    emitter -- "Native events of one batch" --> dispatch["MacObserver.dispatch_events"]
    dispatch --> translate["Translator.translate"]
    translate -- "FileModifiedEvent, FileMovedEvent and so on" --> handler["Handler.on_any_event"]
    handler --> records["WatchdogSession folds them into records"]
```

All batches go through one queue to one thread. A rename between two watched folders reaches the `Translator` as two batches, and it can still put the two halves together.

## Choosing the observer

`trail.observer` is the only place that asks for the platform. The session calls its four functions and does not know which observer it has.

| Function | What it does on macOS | Elsewhere |
|---|---|---|
| [`observer_for(session)`](../../src/trail/observer.py#L21) | Returns a new `MacObserver` | Returns watchdog's own observer |
| [`is_behind(observer)`](../../src/trail/observer.py#L35) | Whether `Handler` is still to be told of a change that was read | Whether watchdog's queue holds events |
| [`catch_up(observer, folder)`](../../src/trail/observer.py#L49) | Waits until every change made before the call was read | Returns at once |
| [`pin(observer, paths)`](../../src/trail/observer.py#L66) | Tells the observer which paths Trail tracks | Does nothing |

The Windows branch adds a module with the same name for the same purpose. [Overlap with the Windows branch](#overlap-with-the-windows-branch) shows how the two fit together.

## What each path held

The `Translator` can only report a difference if it knows what a path held before. This is kept in two classes.

A [`State`](../../src/trail/macos/states.py#L13) describes one path at one time:

| Field | Meaning |
|---|---|
| `device`, `inode` | Which item it is. A file keeps both when it is written or renamed |
| `is_directory` | Whether it is a folder |
| `is_link` | Whether it is a symlink, or a file with a second hard link |
| `size`, `mtime` | How the last write left it. `mtime` is None while the end of a write is still to be reported |

`State.is_same_item` compares the first two. `State.is_same_write` compares the size and the modification time.

[`States`](../../src/trail/macos/states.py#L91) maps paths to their `State`. The session calls [`States.pin`](../../src/trail/macos/states.py#L145) with the path of every asset and Dir whenever they change. These paths and the folders above them are kept for as long as Trail tracks them. The states of all other paths are kept until 4,096 newer ones came.

A path that is already pinned is not looked at again when the paths are pinned anew. A write may have happened whose event is still on its way. That event has to find the old state, or the write would go unnoticed.

## From events to changes

[`Translator.translate`](../../src/trail/macos/translate.py#L192) takes the events of one batch and returns watchdog's events. It works in this order:

1. Items that left a path are reported first. If a program deletes a folder and makes it again, the old files are then deleted before the new ones appear.
2. What is at each path now is compared with its state. Outer folders come before inner ones, and files come last. A folder that moved is then known before the files that moved with it.
3. Paths that were only renamed to another case are reported as moved.

### A path that holds something

The method [`_compare`](../../src/trail/macos/translate.py#L457) decides what is reported for a path that holds a file or folder now. The questions run down the left, and the results are on the right.

```mermaid
flowchart TD
    start["an event names a path that holds an item"] --> same{{"is it the item that the path held before?"}}
    same -- "no" --> moved{{"is it known at another path that is gone now?"}}
    same -- "yes" --> write["modified and closed, if it has the flag Modified and another size or mtime"]
    moved -- "no" --> tracked{{"does Trail track a file at the path?"}}
    moved -- "yes" --> move["moved"]
    tracked -- "no" --> flags{{"does it have the flag Created or Renamed?"}}
    tracked -- "yes" --> saved["modified and closed: a program saved it by putting a new file in its place"]
    flags -- "yes" --> created["created, then modified and closed if it was written"]
    flags -- "no" --> unknown["modified and closed, if it was written"]
    write ~~~ move
    move ~~~ saved
    saved ~~~ unknown
```

A known item is reported as written only with the flag `Modified`. Its size can change before that, while the program still has the file open. Apart from this, the flags count only at the end, for a path that Trail knows nothing about.

### A path that holds nothing

If the event has the flag `Removed`, the item is reported as deleted at once. If not, it was renamed, and its new path may come in a later batch. The path is then *held* for half a second. If the item shows up at another path in that time, it moved. If it does not, it left every watched folder and is reported as deleted. watchdog gives a rename on Linux the same half second.

### A folder that moved

FSEvents reports the rename of a folder for the folder only. If one of its files is written right after, the event of the file can come first. It names a path in a folder that Trail does not know yet.

[`_outermost`](../../src/trail/macos/translate.py#L639) handles both. When an item turns up at a new path, it goes up both paths for as long as the folders above are the same item too. The move of the outermost folder is what gets reported, such as `moved cube.zarr renamed.zarr`. All states below it get their new paths.

### A file that a program replaces

Many programs save by writing a temporary file and renaming it onto the old one. The tracked file then has another inode number, but it is still the same file to the user. A tracked path that holds a new file is therefore reported as written, not as deleted and created. It also covers a second way of saving, in which the old file is first moved aside.

## The observer

[`MacObserver`](../../src/trail/macos/observer.py#L96) extends watchdog's `FSEventsObserver`. watchdog still opens the streams, runs their threads and holds the watches. Three things differ:

- [`_MacEmitter`](../../src/trail/macos/observer.py#L24) queues each batch as it is. FSEvents always reports everything below a folder. For a watch that is not recursive, the emitter keeps only the folder and what is directly in it.
- [`schedule`](../../src/trail/macos/observer.py#L142) raises `FileNotFoundError` for a missing folder. Trail then warns that the folder is not watched. It also watches the folder under the name it has on the disk.
- [`dispatch_events`](../../src/trail/macos/observer.py#L204) waits for the next batch, or until the `Translator` has something to report without one, such as a deletion after the half second. It gives up a path that vanished only if no further batch is waiting, since the next one may tell where the item went.

A batch that cannot be translated is logged as an error and skipped. An exception would otherwise end the only thread that serves all watches.

## What changes in a session

The session needs four changes for events that come late, get lost or are not reported at all.

### The last changes before a stop

FSEvents delivers a change some time after it was made. On GitHub's Macs, this took about 11 ms while a folder was in use. After 20 s without a change, it took up to 0.7 s. A script that computes for a while, saves its result and stops at once would lose the result.

[`WatchdogSession.stop`](../../src/trail/watchdog.py#L1116) therefore begins with this:

```python
        # a change made just before the call may still be on its way
        await catch_up(self.observer, self._trail.dir)
```

[`MacObserver.catch_up`](../../src/trail/macos/observer.py#L161) sets the times of the project's `.trail` folder, as a mark. FSEvents reports the mark like any other change, and it reports changes in the order in which they were made. When the mark comes, all earlier changes have come too. The observer does not pass the mark on, so it does not end up in the log.

Apple does not promise this order. It held on GitHub's Macs in 800 trials with 16 kinds of changes, among them renames, copies, databases and writes through a memory map.

#### How the mark ends the wait

Read the diagram from the top. Solid arrows are calls, and dashed arrows are what comes back.

```mermaid
sequenceDiagram
    participant program as a script
    participant session as the session
    participant observer as MacObserver
    participant macos as macOS
    program->>macos: writes result.csv
    program->>session: stop()
    session->>observer: catch_up(.trail)
    observer->>macos: sets the times of .trail
    macos-->>observer: result.csv was written
    macos-->>observer: the times of .trail were set
    observer-->>session: every change before the call was read
```

A watch on a folder elsewhere does not cover `.trail`, so it never reads the mark. If there is one, the wait lasts a second longer, `MacObserver.delivery_time`. A Trail that is kept only in memory has no `.trail`, and there the wait is this second alone. If a mark does not come, `catch_up` stops waiting for it after 5 s.

#### Changes that are read but not logged yet

The session then waits until the observer has passed on all that it read, as before. On macOS, [`MacObserver.is_holding`](../../src/trail/macos/observer.py#L125) tells whether it has. A change first waits in the queue, then possibly as a held path, and last until `Handler` was told of it. Each stage begins before the one before it ends, so no change is overlooked in between.

### Long writes

macOS reports nothing about a file while a program writes to it. A new file of a long export would be registered after 10 quiet seconds, and its end would be logged as a second write.

The `Translator` therefore looks at a new file every 2 s until it is closed or has not changed for 10 s ([`_grow`](../../src/trail/macos/translate.py#L520)). If the file changed, it reports `modified`. The whole write stays one record, as on Linux.

It also reports such a file as `opened`, so the session knows that a writer still has it. No program was seen to open it, so the event is marked as synthetic. [`Handler.count`](../../src/trail/watchdog.py#L734) does not count these in the access of a dataset.

### Dropped events

If too much happens at once, FSEvents drops events and names a folder to look at again. The `Translator` then compares every path that it knows in this folder ([`_recall`](../../src/trail/macos/translate.py#L322)). Writes, moves and deletions of tracked files are found this way.

New files are not found, because the `Translator` does not know them. For a folder that is watched with everything in it, it reports the folder as `modified`, an event that Trail never gets otherwise. [`WatchdogSession.apply_directory`](../../src/trail/watchdog.py#L1586) then warns that changes were lost and scans the folder. watchdog 7.1.1 has an `EventsLostEvent` for Linux and Windows, which could end in the same method later.

The parent of a project is different. It is watched only to see the project itself renamed or deleted, and it can be a home folder in which much happens that Trail has no interest in. If its events are dropped, the `Translator` compares only the known paths directly in it. The session does not warn or scan. The project has a watch of its own, which reports its own losses.

### Names that macOS does not tell apart

By default, `data.csv` and `Data.csv` are the same file on a Mac. A program can delete `DATA.CSV`, and the event has the name as the program typed it. [`States.spelled`](../../src/trail/macos/states.py#L181) returns the path that Trail knows for any other spelling. It checks that both names lead to the same item, since some disks do tell them apart.

If a rename changes only the spelling, both names still find the file. The `Translator` then looks at the list of names in the folder, and reports `moved data.csv Data.csv` if the new one is there.

## How it was tested

The tests are in three parts. The report has the [results](../report/12-23-1-macos-support.md#observed-results).

| Part | What it checks | Where it runs |
|---|---|---|
| [`tests/macos/test_states.py`](../../tests/macos/test_states.py), [`tests/macos/test_translate.py`](../../tests/macos/test_translate.py) | The rules. Real files are changed, and the events are built by the test | Linux and macOS |
| [`tests/macos/test_observer.py`](../../tests/macos/test_observer.py) | What real changes become | macOS, or Linux with the stand-in |
| [`tests/fsevents_simulation.py`](../../tests/fsevents_simulation.py) | Runs the whole suite on a stand-in for FSEvents | Linux |

The stand-in is a pytest plugin that stays off unless it is asked for. It watches the test folder with inotify and delivers the changes in the form of FSEvents:

```bash
python -m pytest -p tests.fsevents_simulation
```

Its options make it less kind. They delay events, shuffle them, or repeat the changes from before a watch. `--fsevents-observer watchdog` runs the suite with watchdog's own observer, which fails the same tests as on GitHub's Macs. The plugin is in a commit of its own and nothing else needs it, so it can be dropped.

## Questions for a Mac

The stand-in behaves as the documentation and the kernel's source describe. Only a Mac shows whether that is right. The first two commands need a checkout of the branch, and the third needs only the script:

```bash
python -m pip install -e . --group dev
python -m pytest
python ai/examples/macos_probe.py ~/projects
```

The script makes a new folder in the one it is given, changes files in it, prints the events and deletes the folder. It takes about a minute. The disk matters, so the folder should be one in which projects are kept.

| Question | Heading in the output | If it is not as expected |
|---|---|---|
| Is a write reported at the close, and not before? | "It is written and synced, but not closed" should show nothing | If it is reported earlier, a long write can end too soon. `Translator._write` would then report `modified` without `closed` |
| How long do events take? | "Delay of 50 of 50 writes" | Set `MacObserver.delivery_time` to about twice the longest delay |
| Which inode number comes with a replaced file? | "staged.csv is renamed onto new.csv" | Nothing to do. Both cases are handled and tested |
| Does setting a folder's times mark the end of all earlier events? | "A file is written, and the times of the folder are set again" | If the folder always comes last, `stop()` can wait for this event and not for a fixed time |
| Which changes from before a watch are repeated? | "Changes from before a stream started that it reports" | A dataset that was written in this time can be logged as accessed when a session starts. If the time is longer than about a second, the IDs of the events could tell old from new |
| Can the halves of a rename come in two batches, or in the wrong order? | "200 files are written and renamed at once" | Nothing to do up to half a second. Otherwise raise `Translator.hold` |
| When are events dropped, and which folder is named? | "20000 files are written" | Nothing to do if a folder is named. If files are missing and nothing is named, the limits in the report need a new row |
| How are names spelled? | "data.csv is written as DATA.csv" and the lines after it, and "A composed name is made" | Correct `States.spelled` or `_path_on_disk` |
| Is a write through a memory map reported? | "It is written through a memory map" | Add it to the limits in the report |
| Does a rename change the file's ctime? | "the rename changed its ctime" | Nothing depends on it. If it does not, the ctime could tell a write from a rename |

A run of the test suite answers the first question for Trail as a whole. It also runs `tests/macos/test_observer.py` against the real FSEvents.

GitHub's machines can run the suite too. The branch turns `macos-latest` on in [`test.yml`](../../.github/workflows/test.yml#L14). For this the branch has to be pushed to `prototype-trail`, which is public.

## One file tracked under two spellings

This step is open. It concerns code that both platforms share, so it is better done after the branch is on top of your current work.

If a user tracks `Data.csv` and later `data.csv` on a Mac, Trail has two assets for one file, and its events go to one of them. The cause is that `Path.resolve()` keeps a name as it was typed there.

A function that returns the name on the disk would fix it. [`_path_on_disk`](../../src/trail/macos/observer.py#L259) does this for folders already. The function would take the place of `.expanduser().resolve()` where Trail reads a path that a user typed. There are about 25 such places, most of them in `entry.py`, `asset.py`, `rule.py`, `trail.py` and the console. The module `trail.paths`, which the Windows branch adds, would be a place for it.

## Bringing the branch onto your current work

`macos` begins with a snapshot commit. It has the content of `slice/ai` at `655b86ea` as a single commit on top of `slice/review`. The commits of the plan follow it.

### Rebase

This puts the commits of the plan on the current `slice/ai` and leaves the snapshot out:

```bash
git rebase --onto slice/ai 'macos^{/^Snapshot of slice/ai}' macos
```

Any other branch can take the place of `slice/ai`. `git range-diff` with the old position of `macos` shows afterwards what the rebase changed.

### Why the branch does not start from the commits of slice/ai

The queue on `slice/ai` is rewritten with jj, and jj also rewrites what is built on it. Tests on a copy of the repository gave two results. A branch directly on `slice/ai` is rebased with every rewrite, and conflicts end up in it as commits that plain Git cannot use. A branch on *old* commits of the queue is worse. The next `jj git import` brings these old commits back into `slice/ai`.

For the same reason, the rebase above is best done once the queue is no longer rewritten, or onto the branch it was merged into.

### Overlap with the Windows branch

The branch `windows` is developed in parallel. It starts from a snapshot commit of its own, with the same content. Git does not know that the two are the same, so a merge of the branches would stop at conflicts in 21 files. A rebase stops only at steps 3 and 10:

```bash
git rebase --onto windows 'macos^{/^Snapshot of slice/ai}' macos
```

| Step | File | macOS | Windows | How to resolve |
|---|---|---|---|---|
| 3 | `src/trail/observer.py` | new, four functions | new, two functions | Keep the Windows version. Put the platform `darwin` first in `observer_for`, as shown below, and add the other functions |
| 3 | `src/trail/watchdog.py` | the import and five methods | the import and three methods | Only the import conflicts. Take the longer line |
| 10 | `tests/test_writers.py`, `tests/jupyter/test_server_live.py` | run on Linux and macOS | run on Linux and Windows | Run on all three |
| 10 | `.github/workflows/test.yml` | adds `macos-latest` | adds `windows-latest` | Add both |

`observer_for` then begins as follows. The rest is the Windows version without a change:

```python
def observer_for(session: WatchdogSession) -> BaseObserver:
    if sys.platform == 'darwin':
        from trail.macos.observer import MacObserver

        out = MacObserver()
        return out
    if sys.platform != 'win32':
        from watchdog.observers import Observer

        out = Observer()
        return out
    from trail.windows.observer import WindowsObserver
```

This was tried in a copy of the repository on 2026-12-23, with `windows` at `2fef428e`. The suite of both branches together gave 504 passed, 20 skipped and 1 failed on Linux, and 502, 34 and 1 with the stand-in for FSEvents. The failure is the test of the welcome message, which also fails on `slice/ai`.

## Alternatives that were left out

| Alternative | Why it was left out |
|---|---|
| Change watchdog instead | Its emitter has no place for what a path held before. The fix would also have to wait for a release. A way to receive the raw events could still be offered to the project later |
| Drop repeated events by the creation time of a file | This time says when the file was made, not when the event was sent. It cannot tell a write from a change of permissions |
| Scan the folders regularly | It needs no events, but it costs a scan of the project every few seconds and does not show when a write ends |
| Use Endpoint Security | It also reports reads and the program behind them, but it needs a permission from Apple. The [report of 11-5](../report/11-5-1-native-file-events.md#macos-endpoint-security) describes it |

## Acceptance checks

- On Linux, the suite gives the same result as on `slice/ai`.
- On a Mac, the ten tests named in the [report](../report/12-23-1-macos-support.md#the-ten-file-event-tests) pass, and so does `tests/macos/`.
- On a Mac, saving a GeoPackage from a notebook gives one record. Deleting and rewriting a zarr store gives `access`, `deleted`, `created`, `access` and keeps the ID of the store.
- The probe script runs to the end, and its answers are entered in the table under [Questions for a Mac](#questions-for-a-mac).

The first check is done. The other three need a Mac.
