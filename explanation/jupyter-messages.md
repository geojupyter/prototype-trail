---
title: "🗺️ Matching Jupyter messages to assets"
---

JupyterGIS reports what happens in a map through Jupyter Server's [event feed](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/server.py#L365). Each message
names the map by its path and the client by its [`subject`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/message.py#L176). Trail has to decide which [tracked
asset](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/asset.py#L25) the message is about before it can record an [event](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/event.py#L60). [`Message`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/message.py#L49) in
[`message.py`](../src/trail/jupyter/message.py) does this.


## JupyterGIS sends stale map paths

- JupyterGIS messages name their map by path. After a rename, some views keep sending the old path
- Each message also has a `subject`, the client ID of the view that sent it. Trail stores which asset each client had open, in [`server.subject2asset`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/server.py#L264)
- If the client is in there, the stale path does not matter. If it is not, Trail only has the path, and can pick the wrong asset


## Reproduction

Open a map, then do any of these. The view keeps sending the old path:

- Rename the map in a second browser, or a colleague's browser
- Rename the map outside JupyterLab, e.g. with `mv`, `git mv`, a file manager or a program
- Rename the map while it is shown in a notebook
- Rename a parent folder that has special characters in its name, e.g. `maps (old)/` to `archive/` while `maps (old)/city.jGIS` is open
	- JupyterLab [uses the folder name as a regex](https://github.com/jupyterlab/jupyterlab/blob/88e8203f85997960fa3f6f0a20b7eb7e6921bf49/packages/docregistry/src/context.ts#L487), so it reads `(old)` as a group and does not update the path

The path is updated if the map is open in a tab and the rename went through the same JupyterLab.


## Lookup order

Trail uses the first of these that finds an asset:

1. [`server.subject2asset[subject]`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/server.py#L264) is the asset this client was last matched to. It follows the
   map through a rename, even if a new file takes the old path.
2. [`trail.events.moved_from(path)`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/event.py#L907) is the asset that most recently moved away from the path.
   Trail only looks here if no file exists at the path.
3. [`trail.assets[path]`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/trail.py#L124) is the asset at the path now.

If none of them finds an asset but a file exists at the path, Trail checks whether [`.ontrail`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/ontrail.py#L142)
[tracks that file](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/message.py#L234). If no file exists, the message is skipped as [`file missing`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/message.py#L41).


## Wrong asset

A notebook has asset A open, and [keeps sending `map.jGIS`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/message.py#L154):

| Step                            | Asset A          | Asset B        | Asset for `map.jGIS` | Why                                                      |
| ------------------------------- | ---------------- | -------------- | -------------------- | -------------------------------------------------------- |
| 1. Notebook opens A             | `map.jGIS`       |                | A                    | A is at the path. The client is added to `subject2asset` |
| 2. A is renamed                 | **`first.jGIS`** |                | A                    | The client is in `subject2asset`                         |
| 3. B is created at the old path | `first.jGIS`     | **`map.jGIS`** | A                    | The client is in `subject2asset`                         |
| 4. Trail restarts               | `first.jGIS`     | `map.jGIS`     | ❌ **B**, should be A | `subject2asset` is empty. B is at the path               |

The same, but B is also renamed before the restart:

| Step                            | Asset A          | Asset B           | Asset for `map.jGIS` | Why                                                                 |
| ------------------------------- | ---------------- | ----------------- | -------------------- | ------------------------------------------------------------------- |
| 1. Notebook opens A             | `map.jGIS`       |                   | A                    | A is at the path. The client is added to `subject2asset`            |
| 2. A is renamed                 | **`first.jGIS`** |                   | A                    | The client is in `subject2asset`                                    |
| 3. B is created at the old path | `first.jGIS`     | **`map.jGIS`**    | A                    | The client is in `subject2asset`                                    |
| 4. B is renamed                 | `first.jGIS`     | **`second.jGIS`** | A                    | The client is in `subject2asset`                                    |
| 5. Trail restarts               | `first.jGIS`     | `second.jGIS`     | ❌ **B**, should be A | `subject2asset` is empty. No file is at the path, and [B had it last](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/event.py#L907) |

- [`message.py`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/message.py#L154) has a [`todo`](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/message.py#L196) to replace the [client lookup](https://github.com/geojupyter/prototype-trail/blob/0ad129c7a49032da6baf273fe097bbfcb23a9ebc/src/trail/jupyter/message.py#L195) when room IDs are available
