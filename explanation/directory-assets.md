---
title: "🗂️ Directory assets"
---

Some datasets are directories, such as a Zarr store or a File Geodatabase. Trail tracks such a
directory as one asset, a [`DirAsset`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L196). Reading or writing it touches many files, and Trail
records that as one [`DirectoryAccessEvent`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/event.py#L480):

- The access is [`opened`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/watchdog.py#L256) if files were only opened, and `modified` otherwise.
- Its [`count`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/event.py#L503) holds the number of events of each type: opened, created, modified, moved and
  deleted. Writing one file can cause several `modified` events.


## Which files count

Libraries also create files that are not part of the dataset. These must not turn a read into a
write:

- Zarr writes a chunk to a temporary `.partial` file, then renames it into place. Trail [counts
  this as one modification](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/watchdog.py#L516).
- Reading a File Geodatabase can create and delete a lock file, such as
  `_gdb.host.1234.5678.sr.lock`. Trail counts only the opens.

[`.offtrail`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/offtrail.py#L90) ignores [dotfiles by default](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/offtrail/default.txt#L1), but the lock file above does not start with a dot.
A list of every temporary file of every format would never be complete. Trail lists the files
that do belong to each format instead, in [`DirAsset.suffix2children`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L205) in
[`asset.py`](../src/trail/asset.py). Any other file inside the directory is treated as an
ordinary file and is not counted.

| Format  | Members                                                                                                                                          | Not members, for example (to be fixed)                          |
| ------- | ------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------- |
| [`.zarr`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L206) | Chunks: numbers joined by dots, such as `0` or `1.2.3`<br>v3 metadata: `zarr.json`<br>v2 metadata: `.zarray`, `.zattrs`, `.zgroup`, `.zmetadata` | `0.0.<id>.partial`<br>Missed: `c.1.0`, `c`                      |
| [`.n5`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L207)   | Chunks: any whole number, such as `0`<br>Metadata: `attributes.json`                                                                             | `attributes.json.<id>.partial`                                  |
| [`.gdb`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L208)  | Tables: `a00000001.gdbtable`, `.gdbtablx`<br>Indexes: `.gdbindexes`, `.spx`, `.atx`<br>Others: `.freelist`, `.horizon`, `gdb`, `timestamps`      | `_gdb.host.1234.5678.sr.lock`<br>`a00000009._compress.gdbtable` |
| [`.safe`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L213) | Images: `.jp2`, `.tif`, `.tiff`, `.png`, `.jpg`, `.jpeg`<br>Metadata: `.safe`, `.xml`, `.xsd`, `.gml`, `.kml`, `.json`, `.htm`, `.html`          | `B02.jp2.aux.xml`                                               |


## Why `.offtrail` cannot replace the mapping

- Members:
	- A script changes `cube.zarr` by writing the chunk `cube.zarr/c/0/0`
	- If we [offtrailed](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/offtrail.py#L90) `c/0/0`, we'd have no [`Event`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/event.py#L60) for `cube.zarr`
- Temporary files:
	- A user only reads `roads.gdb`, but the library creates and deletes `_gdb.host.1234.5678.sr.lock` inside it
	- If we count the lock file, the log says `modified` instead of `opened`:
		- A [`DirAsset`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L196) is only logged as [`opened`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/watchdog.py#L256) if nothing in it was created, modified, moved or deleted
	- We can't add `*.lock` to [`.offtrail`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/offtrail.py#L90) because of cases like `uv.lock`, `pixi.lock`, and `poetry.lock`
	- A narrower `*.gdb/**/*.lock` only covers this case. Zarr also writes `.partial` files, and it will be tedious to keep writing such patterns
- A project's `.offtrail` goes stale when a library changes its file names
- Leaves room for user error


## Zarr file names

Trail [compares the last part of a file's path](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/watchdog.py#L593), so the chunk `c/1/0` is matched by its name `0`.

| File                              | Example                         | Matched | Defined by                                                                                             |
| --------------------------------- | ------------------------------- | ------- | ------------------------------------------------------------------------------------------------------ |
| v3 metadata                       | `zarr.json`                     | Yes     | [v3 core](https://zarr-specs.readthedocs.io/en/latest/v3/core/index.html)                              |
| v3 chunk, `/` separator (default) | `c/1/0`                         | Yes     | [v3 chunk keys](https://zarr-specs.readthedocs.io/en/latest/v3/chunk-key-encodings/default/index.html) |
| v3 chunk, `.` separator           | `c.1.0`                         | Not yet | [v3 chunk keys](https://zarr-specs.readthedocs.io/en/latest/v3/chunk-key-encodings/default/index.html) |
| v3 chunk of a scalar              | `c`                             | Not yet | [v3 chunk keys](https://zarr-specs.readthedocs.io/en/latest/v3/chunk-key-encodings/default/index.html) |
| v2 metadata                       | `.zarray`, `.zattrs`, `.zgroup` | Yes     | [v2](https://zarr-specs.readthedocs.io/en/latest/v2/v2.0.html)                                         |
| v2 consolidated metadata          | `.zmetadata`                    | Yes     | [xarray](https://docs.xarray.dev/en/stable/internals/zarr-encoding-spec.html)                          |
| v2 chunk                          | `1.0` or `1/0`                  | Yes     | [v2](https://zarr-specs.readthedocs.io/en/latest/v2/v2.0.html)                                         |

A read or write of a file that is not matched is missing from the access. A future Zarr version
could add names that Trail does not know.


## When the regex misses a member

- If the regex misses a member, we [log it as a separate asset](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L523). For example, it misses [Zarr v3 chunks](https://zarr-specs.readthedocs.io/en/latest/v3/chunk-key-encodings/default/index.html) named like `c.0.0`. Rewriting two of them logs an [`AddAssetEvent`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/event.py#L192) for each:

  ```text
  AddAssetEvent  cube.zarr/c.0.0
  AddAssetEvent  cube.zarr/c.0.1
  ```

  It should log one [`DirectoryAccessEvent`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/event.py#L480):

  ```text
  DirectoryAccessEvent  cube.zarr  modified
  ```
