# Working note: Trail on macOS

This note is for AI sessions that continue the work. The [plan](../plan/12-23-1-macos-support.md) describes the design, and the [report](../report/12-23-1-macos-support.md) the findings. Here are the evidence, commands, rejected attempts and open questions. Labels: *observed* means seen in a run or a log, *source* means read in source code, *deduced* means concluded from these, *open* means unknown.

## State on 2026-12-23

- Branch `macos` in the worktree `trail-macos`. Its first commit is a snapshot of `slice/ai` at `655b86ea` on top of `slice/review` at `0ad129c7`. `slice/ai` contained everything of `slice/review`, so it needed no rebase first.
- All steps of the plan are implemented. *Observed* on Linux only. Nothing has run on a Mac, and the branch was not pushed.
- Environment 1: `.venv` of the worktree, Python 3.12, watchdog 7.1.1, installed with `pip install -e . --group dev` as in the CI.
- Environment 2: a conda environment with Python 3.13, watchdog 7.1.0, GDAL, geopandas, rasterio, zarr and jupyter_server, with `PYTHONPATH=src`.
- `tests/test_init.py::TestInit::test_the_message_opens_with_the_welcome_and_ends_with_the_paths` fails on `slice/ai` too, locally and in the CI run 51483099979 (Linux, "1 failed, 381 passed, 8 skipped"). It has nothing to do with macOS.

## macOS runs in the CI

The runs are on `geojupyter/prototype-trail`, image `macos-26-arm64`, Python 3.12. `gh run list` defaults to the upstream repository, so `-R geojupyter/prototype-trail` is needed. A log is fetched with `gh api repos/geojupyter/prototype-trail/actions/jobs/<job>/logs`. GitHub deletes logs after 90 days.

| Job | Date | Commit | watchdog | Failed | Passed | Skipped |
|---|---|---|---|---|---|---|
| 132753244600 | 2026-11-15 | `13dc2bfc` | 7.1.0 | 11 | 221 | 12 |
| 135253443633 | 2026-11-19 | `62cea648` | 7.1.0 | 20 | 344 | 21 |
| 144892696115 | 2026-12-04 | `a267a97d` | 7.1.1 | 21 | 241 | 12 |
| 144915811182 | 2026-12-04 | `6bba10f1` | 7.1.1 | 21 | 241 | 12 |
| 144935833203 | 2026-12-04 | `05aa656c` | 7.1.1 | 23 | 239 | 12 |
| 150584632310 | 2026-12-12 | `b40157ca` | 7.1.1 | 21 | 241 | 12 |
| 150584632801 | 2026-12-12 | `974046a2` | 7.1.1 | 22 | 240 | 12 |
| 150584645408 | 2026-12-12 | `30c3c4bf` | 7.1.1 | 22 | 240 | 12 |

- `test_stop_keeps_the_events_watchdog_already_read` deletes three files, waits 50 ms and stops. It logged 2 of 3 in six runs and 1 of 3 in 144935833203. It passed in 150584632310. The first deletion was there in all eight runs. This is the only evidence for `MacObserver.delivery_time`.
- `test_a_dirasset_moved_between_watches_keeps_its_id` passed in 144892696115 and 144915811182 only.
- `tests/test_details.py` and `tests/jupyter/test_message.py` never ran on macOS. `test_kernels`, `test_server_live`, `test_feed`, `test_folds`, `test_writers` and `test_events` ran only on 11-19.

## The kernel's source

All from XNU `xnu-12377.121.6`. The code is an implementation detail. Apple's documentation does not promise any of it.

| Finding | Where |
|---|---|
| Closing a file posts `FSE_CONTENT_MODIFIED` if `FWASWRITTEN` is set | `bsd/vfs/vfs_vnops.c`, `vn_close`, 886–893 |
| `FWASWRITTEN` is set by a write of more than 0 bytes | `bsd/kern/sys_generic.c`, 614 |
| It is also set by `O_TRUNC` on an existing file, and by `ftruncate` | `bsd/vfs/vfs_syscalls.c`, 4981–4986 and 8801 |
| `open` clears `O_TRUNC` for a file that it creates. `open(new, 'w').close()` gives only `Created` | `bsd/vfs/vfs_vnops.c`, 738–741 |
| Removing a writable mapping posts `FSE_CONTENT_MODIFIED`, even without a change | `bsd/kern/ubc_subr.c`, `ubc_unmap`, 2250–2270 |
| `fsync` posts nothing | no `add_fsevent` in its code |
| A rename posts one kernel event with both paths. With an existing target, the second identity is the one of the replaced file | `bsd/vfs/vfs_syscalls.c`, `renameat_internal`, 9582–9590 and 10034–10061 |
| Names in renames, deletions and creations are the canonical parent plus the name as typed | same file, 9606–9634, 6560 and 10596 |
| Names in writes are the stored path (`vn_getpath_no_firmlink`) | `bsd/vfs/vfs_fsevents.c`, 886 |
| A rename that changes only the case is not skipped | `renameat_internal`: same vnode as source and target, other name |
| Setting the times of a file or folder posts `FSE_STAT_CHANGED`, also with unchanged values. Changing permissions posts `FSE_CHOWN` | `bsd/vfs/kpi_vfs.c`, `vnode_setattr`, 3205–3245 |
| A repeated `STAT_CHANGED` or `CONTENT_MODIFIED` of the same process within a second is merged | `vfs_fsevents.c`, `add_fsevent` |
| The kernel waits 10 ms or for 16 events before it wakes a reader. It holds 4,096 events. A reader that is not Apple's loses its queue at 3/4 | `vfs_fsevents.c`, 176, 1481, 1525 and 1564 |

`fseventsd` sits between this and the FSEvents API. *Open*: how much it delays, which identity it passes on for a replaced file, and whether it changes the spelling of names.

## Flags

Values of `kFSEventStreamEventFlag…`: MustScanSubDirs 0x1, UserDropped 0x2, KernelDropped 0x4, EventIdsWrapped 0x8, HistoryDone 0x10, RootChanged 0x20, Mount 0x40, Unmount 0x80. Items: Created 0x100, Removed 0x200, InodeMetaMod 0x400, Renamed 0x800, Modified 0x1000, FinderInfoMod 0x2000, ChangeOwner 0x4000, XattrMod 0x8000, IsFile 0x10000, IsDir 0x20000, IsSymlink 0x40000, OwnEvent 0x80000, IsHardlink 0x100000, IsLastHardlink 0x200000, Cloned 0x400000.

Flags of one item at one path add up (watchdog [PR 754](https://github.com/gorakhargosh/watchdog/pull/754)). A save by Office gives two events with `Renamed` at one path ([770](https://github.com/gorakhargosh/watchdog/issues/770)).

## What other watchers do

- Dart: "MacOS events from a native watcher can arrive out of order, including in different batches", and "The native watcher can emit events from before the watch started". It lists the folders again.
- Watchman: scans recursively after a rename and after `MustScanSubDirs`, and uses cookie files to know that all earlier events have come.
- Parcel: compares with a known tree. It opens a path with `fcntl(F_GETPATH)` "to detect file renames that only affect case".
- notify: [issue 147](https://github.com/notify-rs/notify/issues/147) describes that a write is reported when the file is closed.

## watchdog on macOS

- 6.0.0 does not wait in `start()` until the stream runs, so changes right after `schedule` can be missed. 7.0.0 (2026-10-31) gives each emitter its own stream. 7.1.0 waits. Hence `watchdog>=7.1` for macOS in `pyproject.toml`.
- 7.1.1 adds `EventsLostEvent` for inotify and Windows, not for FSEvents.
- The C extension passes paths as `str` and an inode number as `int` or None. The annotation in `FSEventsEmitter.events_callback` says `list[bytes]` and `list[int]`, so a type checker rejects the override in `_MacEmitter`.
- A stream always covers everything below its folder. The parent of a project is watched for the project's own rename, so events of a whole home folder can reach Python. *Observed*: 1.2 µs for an event that is dropped, 16 µs for one that is translated.
- `FSEventsEmitter` compares inode numbers in `_fs_view` to drop a repeated `created`. Files from before the watch are not in it, and the set never shrinks.

## The stand-in

`tests/fsevents_simulation.py` replaces `_watchdog_fsevents` by a module with the same two classes. A daemon thread watches the temporary folder with inotify and posts FSEvents-like events: flags add up per path and inode number, a rename is two events, `Modified` comes at the close, folders that go away give `RootChanged`.

```bash
python -m pytest -p tests.fsevents_simulation                                   # Trail's observer
python -m pytest -p tests.fsevents_simulation --fsevents-observer watchdog      # watchdog's own
python -m pytest -p tests.fsevents_simulation --fsevents-delay 0.05 --fsevents-replaced-inode
python -m pytest -p tests.fsevents_simulation --fsevents-shuffle 102
python -m pytest -p tests.fsevents_simulation --fsevents-replay 0.05
python -m pytest -p tests.fsevents_simulation --fsevents-trace trace.txt        # writes every batch
```

Known differences from a Mac:

- inotify does not tell the inode number of a deleted item. The daemon remembers it, and invents a negative number if it never saw the item.
- Linux gives a freed inode number to the next new file. The daemon hides this for a file at the same path.
- The time resolution of modification times on Linux is a few milliseconds. About one run in 120 under heavy load, `test_ignored_folders_keep_events_for_explicitly_tracked_assets` writes twice within it and the second write is not seen.
- Clones and drops do not occur. `test_dropped_events_are_told_of_the_watched_folder` builds those batches.

## Results by mode

Counts are in the report. The tests that fail besides `test_init`:

| Mode | Failing tests |
|---|---|
| Trail's observer: normal, 50 ms late with replaced inodes, 150 ms late, ignoring case | none |
| Replay of 50 ms | `test_a_dirasset_moved_between_watches_keeps_its_id`: an `access` for the store that the test had just written |
| Shuffle 101, 103, 104, 105 | none |
| Shuffle 102 | `test_an_access_is_recorded_before_the_dirasset_is_deleted`: the folder's deletion before those of its files, so a second `access` follows |
| Shuffle 106 with replaced inodes | `test_a_dirasset_renamed_in_its_parent_keeps_its_id`: the write came after the folder's rename and is not logged |
| watchdog's observer | the first nine of the ten CI tests, `TestLongWrite`, two of `TestStop`, `test_ignored_folders_…` |
| watchdog's observer, 50 ms late | the same and `test_stop_keeps_the_events_watchdog_already_read` |
| watchdog's observer, environment 2 | also `test_a_geotiff_rewritten_by_rasterio`, `test_a_shapefile_written_by_gdal` and `test_saves_through_the_server_are_one_record_with_their_writes`. `test_a_dirasset_moved_between_watches_keeps_its_id` passes or fails by chance |
| Trail's observer without `States.spelled`, normal folder | 2 tests of `TestSpellings` |
| Trail's observer without `States.spelled`, folder that ignores case | 8 tests of `TestSpellings` and 2 of `TestMacObserver` |

With 24 processes at once, a delay and environment 2, `TestStop::test_a_file_that_left_every_watched_folder_is_deleted` failed once because an event took longer than 0.25 s. It passed 24 times with fewer processes.

## A folder that ignores case on Linux

The runs "on a disk that ignores case" used a small FUSE file system, written with `mfusepy` 3.2.0. It passes each call to a normal folder and first looks up every name of the path by its folded form. A rename stores the new name as it was given, and `create`, `mkdir` and `rename` keep the spelling of an existing item. The caches of FUSE have to be off (`attr_timeout=0, entry_timeout=0, negative_timeout=0, use_ino=True`), or the old spelling still answers after a rename. ext4 with the `casefold` feature is the other way, and it needs root.

```python
def real(self, path: str) -> str:
    """Return the path in the normal folder, each name as it is stored."""
    real = self.root
    for name in path.strip('/').split('/'):
        candidate = os.path.join(real, name)
        if not os.path.lexists(candidate):
            for other in os.listdir(real):
                if fold(other) == fold(name):
                    candidate = os.path.join(real, other)
                    break
        real = candidate
    return real
```

The suite runs there with `TMPDIR=<mount> python -m pytest -p tests.fsevents_simulation`.

## Branches on a queue that jj rewrites

Tested with jj 0.48.0 in new repositories and on a copy of Trail's `.git`:

| Branch | What a rewrite of the queue does to it |
|---|---|
| On top of `slice/ai`, imported by jj | It is rebased each time, and its worktree is left without a branch |
| The same, and the rewrite conflicts with it | It is exported with `.jjconflict-*` trees, which plain Git cannot use |
| On old commits of the queue | The next `jj git import` puts the old commits back into `slice/ai`. On the copy: 7 replaced, 12 rebased, 11 with conflicts |
| Committed while a rewrite is under way | The export warns, and jj then has divergent changes |
| On a snapshot commit on `slice/review` | The queue and the branch stay as they are. If a rewrite is under way, jj warns once and may show the bookmark as `macos??` |

## Rehearsal of the rebase

*Observed* on 2026-12-23 in a clone of the repository:

- `git rebase --onto slice/ai 'macos^{/^Snapshot of slice/ai}' macos` gave the same ten commits without a conflict, with `slice/ai` still at `655b86ea`.
- `git merge-tree --write-tree macos windows` lists 21 files with conflicts. The merge base is `slice/review`, since each branch has a snapshot commit of its own. With `--merge-base=<snapshot>` it lists the five files of the table in the plan.
- `git rebase --onto windows 'macos^{/^Snapshot of slice/ai}' macos` stopped at steps 3 and 10. The results after the resolution are in the plan.
- The suite was run for the tree of each step, on Linux for steps 1 to 10 and with the stand-in for steps 3 to 8 and 10. Only `test_init` failed. For steps 3 to 6, the stand-in's import of `fold` was replaced by `os.path.normcase`, since `fold` comes with step 7.

## Rejected attempts

| Attempt | Why it was rejected |
|---|---|
| Creation time as a filter for old `Created` flags | The time says when the file was made, not when the event was sent. A repeated event looks the same as a new one |
| ctime as a sign of a write | A rename and a change of permissions also change it. On HFS+, a rename does not ([2008](https://lists.apple.com/archives/darwin-dev/2008/Jun/msg00126.html), [2012](https://lists.apple.com/archives/filesystem-dev/2012/Sep/msg00012.html)) |
| `modified` from the flags alone | A change of permissions repeats `Modified`, see the table in the report |
| `opened` as a real event for new files | It was counted as a read of the dataset. It is synthetic now and is not counted |
| Sorting the files of a batch by depth | It changed the order of records. Only folders are sorted |

## Open questions and ideas

- `stop()` waits a fixed 0.25 s. `FSEventStreamFlushSync` would be exact, but watchdog's extension does not offer it. Setting the watched folder's own times to their old values posts an event (*source*), which could mark that all earlier ones have come. The probe tests this.
- A descriptor of the root opened with `O_EVTONLY` and `F_GETPATH` would tell where a renamed root went. Trail logs a root that left all watches as deleted.
- `kqueue` with `NOTE_WRITE` on tracked files could show writes to files that stay open, at one open descriptor for each file.
- Endpoint Security is described in the [report of 11-5](../report/11-5-1-native-file-events.md#macos-endpoint-security).
- `WatchdogSession.consume` keeps the directory events it has seen in one call and drops an identical second one. If a folder is deleted, made and deleted again within one call, the last deletion is dropped. This is on Linux too and was not touched.
- The report of 11-5 is damaged in its first table ("ral files during one save."), in every copy.
