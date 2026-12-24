# Why Trail's file events fail on macOS, and how to read them

Trail records what happens to a project's files. On Linux it learns this from inotify, the kernel's interface for file notifications, through the Python library watchdog. On macOS, watchdog reads FSEvents instead, Apple's interface for file changes. FSEvents reports less than inotify and reports it in another form. Ten of Trail's file event tests fail there in nearly every CI run.

This report explains what FSEvents tells a program, which of its properties breaks which test, and what Trail can and cannot record on a Mac. It continues the [report on native file events](11-5-1-native-file-events.md) and [corrects one of its conclusions](#correction-to-the-report-of-11-5). The [plan](../plan/12-23-1-macos-support.md) describes the observer Trail has for macOS on the branch `macos`. The [working note](../notes/12-23-1-macos-support.md) holds the full evidence.

No Mac was available for this work. The statements below rest on three sources, and each says which one it uses:

| Source | What it shows |
|---|---|
| Eight CI runs on GitHub's machines with macOS 26, from 2026-11-15 to 2026-12-12 | What fails on a real Mac without the new observer |
| The source code of the macOS kernel, XNU (`xnu-12377.121.6`), and of watchdog 7.1.1 | When the kernel posts an event, and what watchdog makes of it |
| A stand-in for FSEvents that runs Trail's test suite on Linux | What Trail makes of events of the documented kind |

One part stays out of sight. The daemon `fseventsd` carries the kernel's events to programs, and its source is closed. What it changes on the way is known only from Apple's guide and from other projects' reports.

## Summary

- Seven of the ten tests fail for one reason. FSEvents repeats what happened to a file earlier with each new event, and watchdog reports the old part as new. A dataset that is deleted is then logged as created first.
- The other three fail for a reason each. watchdog accepts a watch on a folder that does not exist. Changes are still on their way when Trail stops. The two halves of a rename can reach Trail in either order.
- FSEvents does tell when a program is done writing. The kernel posts the event for changed content when a file that was written to is closed. Trail can end the record of a write as it does on Linux, without administrator rights.
- The flags of an event do not tell what just happened. Trail's observer takes an event as a hint to look at a path. It compares the path with what it held before and reports the difference.
- On the stand-in, watchdog's observer fails the same ten tests as on the real machines. Trail's observer passes the whole suite, except for a test of the welcome message that also fails on Linux without this branch.
- Some things stay different from Linux. macOS does not report reads, and a change to an existing file is seen only when the program closes it.
- Nothing of this has run on a Mac yet. A [probe script and a list of questions](#what-only-a-mac-can-answer) are ready for the first one.

## How a change reaches Trail

This section follows a change from the program that makes it to Trail, and then goes through the properties of FSEvents that matter to Trail.

### From a program to a record

Read the diagram from the top. The dashed box is what watchdog does by itself. Trail's observer takes its place on the branch.

```mermaid
flowchart TD
    program["a program writes data.csv and closes it"] --> kernel["macOS kernel (XNU)"]
    kernel -- "one note per creation, rename, deletion, and close after a write" --> daemon["fseventsd"]
    daemon -- "batches of path, inode number and flags" --> extension["watchdog's C extension"]
    extension --> trail["Trail's MacObserver: compares each path with what it held before"]
    extension --> watchdog["watchdog's FSEventsEmitter: one event for each flag"]
    trail --> handler["Trail's Handler and session"]
    watchdog -.-> handler
    handler --> log["record in .trail/events.jsonl"]
    classDef replaced stroke-dasharray: 5 4
    class watchdog replaced
```

An entry of a batch names a path and an inode number, and has a set of flags. The inode number identifies a file or folder on its disk, whatever its name is. The flags say what happened, such as `Created`, `Modified`, `Renamed` and `Removed`. Apple's full names are longer, such as `kFSEventStreamEventFlagItemModified`.

### How FSEvents differs from inotify

| | inotify on Linux | FSEvents on macOS |
|---|---|---|
| A program opens or reads a file | `opened`, then `closed_no_write` | nothing |
| A program writes to a file | `modified` for each write, then `closed` | one event with `Modified`, when the program closes the file |
| A file is renamed | two notifications with a common number, which watchdog joins into one `moved` | two events with `Renamed`, one for each path. Only the inode number connects them |
| What one event says | one thing that just happened | all that happened to the item at this path lately, as one set of flags |
| Order | the order of the changes | not guaranteed, also not across batches |
| What a watch covers | one folder | a folder and everything below it, always |
| When an event comes | at once | later. In all eight CI runs, the first of three deletions had arrived after 50 ms |
| Changes from before the watch began | never reported | the last ones may be reported |
| Too many changes at once | the rest is dropped, and one notification says so | one event, `MustScanSubDirs`, names a folder to look at again |

### FSEvents says when a writer is done

In the kernel, the function that closes a file posts the event for changed content. It does so only if something was written through that opening of the file ([`vn_close`](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/bsd/vfs/vfs_vnops.c#L886-L893)). There is no event for a single write, and none for `fsync`. A write of more than 0 bytes counts, and so does emptying the file or changing its length. Apple describes this in a [comment of another function](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/bsd/kern/ubc_subr.c#L2250-L2270): "Normally the content modified fsevent is posted when a file is closed and only if it's written to via conventional means."

`Modified` is therefore the counterpart of inotify's `closed`, and it is stricter. inotify reports `closed` for every file that was opened for writing. FSEvents reports `Modified` only if something was written. Two cases differ:

- A file that is changed through a memory map gets the event when the map is removed. The same comment says that it can come although nothing changed.
- A file that is created and closed with nothing in it gets only `Created`.

Apple's documentation for programmers does not say when the event is sent, so this could change. The file watching library of Rust has a [report of the same behavior](https://github.com/notify-rs/notify/issues/147) on a real Mac.

### Old flags come back

FSEvents adds to the flags of an item at a path and does not take the old ones away. An event says what has happened to the item over some time, not what happened now. The next table shows three changes to a file and a folder that existed before the watch began. The last two columns are what watchdog's observer and Trail's made of the same events of the stand-in.

| Change | Flags | watchdog's events | Trail's events |
|---|---|---|---|
| The permissions of `data.csv` change | `Created`, `Modified`, `InodeMetaMod` | `created`, `modified` | none |
| A program writes `data.csv` | `Created`, `Modified`, `InodeMetaMod` | `modified` | `modified`, `closed` |
| `cube.zarr` is renamed to `renamed.zarr` | old path: `Created`, `Renamed`. New path: `Renamed` | `created cube.zarr`, `moved`, and `moved` again for each file inside | `moved` |

The first two rows have the same flags, and only the second one is a write. Nothing in the event tells them apart. The size and the modification time of the file do.

watchdog leaves out a repeated `created` if it saw the inode number since the watch began. It cannot do so for files that were there before, and these are most files of a project.

### A rename is two events

The events of the old and the new path can come in two batches. If the two paths are in two watched folders, they come through two watches. watchdog looks for the second event only within the same batch of the same watch. If it finds none, it reports the old path as deleted or the new one as created.

A rename onto an existing file has one more trap. Many programs save this way: they write a temporary file and rename it onto the old one. The kernel then names the inode number of the *replaced* file with the new path ([`renameat_internal`](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/bsd/vfs/vfs_syscalls.c#L10035-L10041)). Whether `fseventsd` passes on that number is unknown.

### Names come as the program typed them

By default, a macOS disk does not tell `data.csv` from `Data.csv`, nor two encodings of `é` from each other. When a file was written, the kernel reports its name on the disk. When one was created, renamed or deleted, it reports the name the program used ([`renameat_internal`](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/bsd/vfs/vfs_syscalls.c#L9606-L9634)). A program that deletes `DATA.CSV` thus causes an event for a path that Trail may track as `data.csv`.

## What failed on GitHub's Macs

34 tests failed at least once in the eight runs. The ten tests of the first table are about file events, and they are what the new observer has to fix.

### The ten file event tests

| Cause | Tests | Runs |
|---|---|---|
| Old flags are reported as new events. An extra `created` comes first | `test_an_access_is_recorded_before_the_dirasset_is_deleted`, `test_a_dirasset_renamed_in_its_parent_keeps_its_id`, `test_an_ancestor_rename_records_the_access_at_the_old_path`, `test_rewriting_a_dirasset_in_place_keeps_its_id`, `test_deleting_a_dirs_directory_is_logged_once`, `test_renaming_a_dirs_directory_is_logged_against_the_dir`, `test_a_handler_exception_does_not_stop_dispatch` | 8 of 8 |
| watchdog accepts a watch on a folder that does not exist, so Trail does not warn about it | `test_a_vanished_directory_fails_only_its_own_watch` | 8 of 8 |
| A change had not arrived when Trail stopped | `test_stop_keeps_the_events_watchdog_already_read` | 7 of 8 |
| The deletion at the old place came before the creation at the new one. Trail recognizes a moved dataset only in the other order | `test_a_dirasset_moved_between_watches_keeps_its_id` | 6 of 8 |

The runs show the first cause directly. A test that deletes a dataset expects the records `access, deleted` and gets `created, access, deleted`.

The last cause was confirmed on the stand-in with watchdog's observer. In 12 runs of the test, it failed in the four in which the deletion came first and passed in the other eight. On Linux, watchdog holds the old path of a rename back for half a second, so the creation always comes first.

### The other failures

| Tests | Runs | Cause |
|---|---|---|
| Twelve tests in `test_rule.py` and `test_scopes.py` | 6 of 8 | They used the literal path `/home/user/project`. macOS resolves it to `/System/Volumes/Data/home/user/project`. They are already fixed on `slice/ai` |
| Eight Jupyter tests | 1 of 8 | Files were missing in that commit |
| `test_renamed_file_keeps_its_resource_id` | 1 of 8 | An `AddAssetEvent` came before the rename, and the test did not expect one. The seven later runs passed |
| `test_stopping_records_every_open_access` | 1 of 8 | Two changes arrived out of order |
| `test_ignored_folders_keep_events_for_explicitly_tracked_assets` | 1 of 8 | An expected event did not come. It also fails on the stand-in with watchdog's observer |
| `test_the_message_opens_with_the_welcome_and_ends_with_the_paths` | 1 of 8 | Not related to macOS. It also fails on Linux on `slice/ai` |

## Which source of events to use

Four sources can tell Trail of file changes on macOS. Trail's observer uses the second one.

| Source | What speaks for it | What speaks against it |
|---|---|---|
| FSEvents through watchdog's own observer | Nothing to write | Reports old news, loses the end of a write, breaks renames between watches |
| FSEvents through watchdog, translated by Trail | Same installation, no special rights, tells when a file was closed after a write | Trail has to keep the state of the paths it tracks |
| kqueue, which watchdog also supports | Reports each write | Opens every watched file and folder. watchdog's documentation calls it "a very heavyweight way to monitor file systems". It has no event for a close |
| Endpoint Security | Reports reads, writes and closes, with the process | Needs a permission that Apple grants, a signed program and in most cases administrator rights. See the [report of 11-5](11-5-1-native-file-events.md#macos-endpoint-security) |

Other tools take the same way as the second row. Meta's file watcher Watchman and the watcher of the Dart language treat FSEvents as a hint and compare folders with what they knew. The kernel's authors expect this. [Another comment](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/bsd/vfs/vfs_syscalls.c#L10042-L10048) in the source says that "FSEvents clients should only take the events as a hint".

The cost is small. Trail's observer takes about 16 µs for a new file on this machine, and about 1 µs for an event from outside the watched folder.

## Observed results

All runs are from 2026-12-23, on Linux, with the final code of the branch. They ran the whole test suite. "Trail's observer" and "watchdog's observer" ran on the stand-in, `tests/fsevents_simulation.py`. The first environment is Python 3.12 with the packages of Trail's CI. The second one is Python 3.13 and also has GDAL, geopandas and a Jupyter server.

| Mode | Passed | Skipped | Failed |
|---|---|---|---|
| Linux, inotify | 429 | 12 | 1 |
| Trail's observer | 427 | 26 | 1 |
| Trail's observer, each event 50 ms late, replaced files named in renames | 427 | 26 | 1 |
| Trail's observer, each event 150 ms late | 427 | 26 | 1 |
| Trail's observer, on a disk that ignores case | 430 | 23 | 1 |
| Trail's observer, changes of the last 50 ms before a watch repeated | 426 | 26 | 2 |
| Trail's observer, events shuffled, six runs | 426 to 427 | 26 | 1 to 2 |
| watchdog's observer | 414 | 26 | 14 |
| watchdog's observer, each event 50 ms late | 413 | 26 | 15 |
| With GDAL and Jupyter: Linux, inotify | 436 | 5 | 1 |
| With GDAL and Jupyter: Trail's observer | 434 | 19 | 1 |
| With GDAL and Jupyter: Trail's observer, 50 ms late | 434 | 19 | 1 |
| With GDAL and Jupyter: watchdog's observer | 419 | 19 | 16 |

- The one failure in every row is `test_the_message_opens_with_the_welcome_and_ends_with_the_paths`. It fails on `slice/ai` too.
- The two runs with watchdog's observer without GDAL together fail all ten tests of the [first table](#the-ten-file-event-tests). This is the main evidence that the stand-in behaves like a Mac where it matters.
- With shuffled events, one more test failed in two of the six runs. In one, a deleted dataset was logged as deleted before its last files were, and a second access was logged after it. In the other, a write that was reported after the rename of its dataset was not logged. The datasets kept their identity in both.
- With repeated changes, a dataset made just before the watch was logged as accessed.
- More tests are skipped on the stand-in, since macOS does not report reads.

## What stays different from Linux

These limits come from FSEvents itself. They hold with Trail's observer.

| What happens | What Trail does on macOS |
|---|---|
| A program reads a file | Nothing is logged |
| A program writes to an existing file and keeps it open, such as QGIS with a GeoPackage | Logged when the program closes the file. The record starts at that time |
| A new file is written over a long time | One record, as on Linux. Trail looks at the file every 2 s until it is closed or has not changed for 10 s |
| A new file stays empty | Registered after 10 s |
| A file is rewritten with the same size and modification time | Not logged. Disks with the old format HFS+ keep the time only to the second |
| A known file is written and deleted at once | Only the deletion is logged |
| Two changes come at nearly the same time | They can be logged in the wrong order. A write reported after its dataset was renamed is not logged |
| A dataset such as `cube.zarr` was written just before Trail started to watch it | Its last changes can be logged as an access |
| A change is made just before the program ends | Lost if Trail's session is not stopped, or if the machine is so busy that the event takes longer than 0.25 s |
| More happens than FSEvents can report | Trail warns, compares the paths it knows and scans the folder for new files |
| A file is tracked under two spellings of its name | It counts as two assets. The plan has this as an [open step](../plan/12-23-1-macos-support.md#one-file-tracked-under-two-spellings) |
| Another computer changes a file on a network drive | Not seen. FSEvents reports only what this computer does |

## What only a Mac can answer

The stand-in follows the documentation and the kernel's source. It cannot show what `fseventsd` does with the events. These questions stay open:

- How long does an event take to arrive, on a laptop and under load? `stop()` waits 0.25 s for the last ones.
- Which inode number comes with a rename onto an existing file?
- Which spelling of a name do the events use?
- Which changes from before a watch are repeated?
- When does FSEvents drop events in a burst, and which folder does it name?
- Does a write through a memory map cause an event?

The script [`ai/examples/macos_probe.py`](../examples/macos_probe.py) makes these changes on a Mac and prints the events. The plan [maps each answer to the code it affects](../plan/12-23-1-macos-support.md#questions-for-a-mac).

A Mac is needed for it. Apple's license allows macOS in a virtual machine only on Apple's own hardware. GitHub's machines are the other option, and using them means pushing the branch.

## Correction to the report of 11-5

The report of 11-5 says that ["ordinary-permission alternatives do not report writable closes"](11-5-1-native-file-events.md#ordinary-permission-alternatives-do-not-report-writable-closes), and that replacing watchdog "would not supply a close boundary". That was based on Apple's documentation, which does not mention when `Modified` is sent. The kernel's source shows that this event *is* the close boundary for files that were written to.

Two parts of its conclusion still hold. FSEvents says nothing about reads or about the process. A program that keeps a file open cannot be told from one that does nothing.

The table under "Available information" in that report also breaks off after the rows for macOS. Every copy in the repository has the same gap.

## Sources

- XNU at the tag [`xnu-12377.121.6`](https://github.com/apple-oss-distributions/xnu/tree/xnu-12377.121.6), and Apple's guide to [using the FSEvents framework](https://developer.apple.com/library/mac/documentation/Darwin/Conceptual/FSEvents_ProgGuide/UsingtheFSEventsFramework/UsingtheFSEventsFramework.html)
- watchdog: the [emitter for FSEvents](https://github.com/gorakhargosh/watchdog/blob/v7.1.1/src/watchdog/observers/fsevents.py), its [notes on repeated flags](https://github.com/gorakhargosh/watchdog/pull/754), a report on [events in the wrong order](https://github.com/gorakhargosh/watchdog/issues/243) and one on [files saved by Office](https://github.com/gorakhargosh/watchdog/issues/770)
- Other watchers that use FSEvents: [Watchman](https://github.com/facebook/watchman/blob/main/watchman/watcher/fsevents.cpp), [Dart](https://github.com/dart-lang/tools/tree/main/pkgs/watcher), [Parcel](https://github.com/parcel-bundler/watcher/blob/master/src/macos/FSEventsBackend.cc) and [notify](https://github.com/notify-rs/notify/issues/147)
- Trail's CI logs of the eight runs, listed in the [working note](../notes/12-23-1-macos-support.md)
