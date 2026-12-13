# Record JupyterGIS events from Jupyter Server event feeds

<!--
Polished from human/pr/jupyter.md, following the class-oriented format of
scratch/11-4-1-pr-draft.md.

Scope: the Jupyter feature (b40157c), the Linux-only CI change (ca67282), and the
Message and Messages simplification, squashed into one commit on main. The review base is fcf30df
("Prepare Trail review base before Jupyter event ingestion").

The reprs were produced by executing ai/examples/jupyter.ipynb against a real Jupyter Server
2.21.1 subprocess, with Python 3.12.16. That notebook registers a copy of JupyterGIS's
document/v1 schema through a small server extension and posts events to /api/events, so no
JupyterGIS install is involved. Event timestamps are UTC; Asset st_mtime is local time.
JupyterSession has no informative repr, so its section shows its state and lock holders instead.

Corrections to the notes, checked against the source:
- the runtime-file field is JSON.mtime, not m_time
- the disconnected set is Jupyter.disconnected, not Jupyter.session.disconnected; it lives for the
  process, across replaced sessions, and is not saved to disk
- the feed is read by Server.subscribe; there is no Trail.subscribe
- JSONs.refresh skips Unix-socket servers (`sock` set), not websocket servers
- in test_websocket_auth_delivery_reconnect_and_shutdown the invalid message increments
  counts.skipped['invalid message'], not counts.recorded

Repository links are relative to this file. Convert them to commit-pinned URLs for the
published version. Notebook links point at line ranges of the raw .ipynb JSON through
`?plain=1`, so GitHub shows the code view instead of the rendered notebook. Their line numbers
are those of the notebook with outputs; if the committed notebook is stripped or re-executed,
recompute them.
-->

> [!NOTE]
> 🤖 This PR is AI-generated and human-reviewed, based on [human-written notes](../../human/pr/jupyter.md).

> [!TIP]
> 📓 [`ai/examples/jupyter.ipynb`](../examples/jupyter.ipynb) demonstrates this PR against a real Jupyter Server.

This PR lets Trail record what users do in JupyterGIS. JupyterGIS posts events to Jupyter
Server, Jupyter Server broadcasts them on its event feed, and Trail subscribes to that feed and
records each message as an event on the map file's asset.

- **Server discovery:** find running Jupyter servers from their runtime files, or add one by hand with [`trail.jupyter.connect()`](../../src/trail/jupyter/jupyter.py#L61).
- **Feed subscriptions:** keep one websocket subscription per server, with reconnects, backoff, and a connection state.
- **Event recording:** resolve each message's map path to a tracked asset and record a [`JupyterEvent`](../../src/trail/jupyter/event.py#L29). Messages that cannot be attributed are skipped with a reason.
- **Shared sessions:** factor the run lifecycle out of `WatchdogSession` into a [`Session`](../../src/trail/session.py#L12) base. Watchdog and Jupyter sessions hold Trail's lock together.
- **Console:** the terminal starts both sessions, reports server state changes, and shows subscribed servers in its header.

## Event flow

An event travels from JupyterGIS to Trail's log as follows:

```mermaid
flowchart TD
    gis["JupyterGIS (browser)"] -- "POST /api/events" --> js["Jupyter Server"]
    js -. "writes at startup" .-> rt[("jpserver-*.json")]
    subgraph session ["trail.jupyter.session"]
        refresh["Servers.refresh()<br/>every 2 s"]
        sub["Server.subscribe()"]
        parse["Message.from_text()"]
        record["Message.record()"]
    end
    rt -. "JSONs.refresh()" .-> refresh
    refresh -- "starts" --> sub
    js -- "/api/events/subscribe" --> sub
    sub -- "feed text" --> parse
    parse -- "Message" --> record
    record -- "resolves" --> asset["Asset (.jGIS file)"]
    record -- "JupyterEvent.apply()" --> events[("trail.events")]
    record -- "kept" --> msgs[("server.messages")]
```

1. [`Jupyter`](../../src/trail/jupyter/jupyter.py#L18), reached as `trail.jupyter`, owns discovery and one [`JupyterSession`](../../src/trail/jupyter/session.py#L15).
2. Every 2 seconds the session calls [`Servers.refresh()`](../../src/trail/jupyter/server.py#L478). It rereads the runtime files through [`JSONs`](../../src/trail/jupyter/server.py#L142) and starts a [`Server.subscribe()`](../../src/trail/jupyter/server.py#L364) task for each eligible server.
3. `subscribe()` turns each feed message into a [`Message`](../../src/trail/jupyter/message.py#L48) with [`Message.from_text()`](../../src/trail/jupyter/message.py#L73), then calls [`Message.record()`](../../src/trail/jupyter/message.py#L136), which resolves the map file and records a `JupyterEvent`.
4. Each server keeps its latest messages in [`server.messages`](../../src/trail/jupyter/server.py#L274), a [`Messages`](../../src/trail/jupyter/message.py#L283) collection, for debugging.

## Access map

Everything in this PR is reached from a `Trail`. Solid arrows are attributes; dotted arrows are lookups by key:

```mermaid
flowchart TD
    trail(["Trail"]) -- ".jupyter" --> jupyter(["Jupyter"])
    trail -- ".events" --> events(["Events"])
    jupyter -- ".jsons" --> jsons(["JSONs"])
    jupyter -- ".manual" --> manual(["dict[str, JSON]"])
    jupyter -- ".disconnected" --> disconnected(["set[str]"])
    jupyter -- ".session" --> session(["JupyterSession"])
    jsons -. "[path]" .-> json(["JSON"])
    session -- ".servers" --> servers(["Servers"])
    servers -. "[url]" .-> server(["Server"])
    server -- ".messages" --> messages(["Messages"])
    messages -. "[id]" .-> message(["Message"])
    events -. "[id]" .-> event(["JupyterEvent"])
```

## Entry point

`Jupyter` is reached through [`Trail.jupyter`](../../src/trail/trail.py#L97), the only new attribute on `Trail`. Everything else in this PR is reached through it.

### [Jupyter(Node)](../../src/trail/jupyter/jupyter.py#L18)

`Jupyter` holds the Jupyter integration of one project: server discovery, manually added servers, and the current session. Its repr lists the servers of that session.

[`trail.jupyter: Jupyter`](../examples/jupyter.ipynb?plain=1#L186-L207)

```text
>>> trail.jupyter
Servers (0)
```

| Attribute | Meaning |
| --- | --- |
| [`session`](../../src/trail/jupyter/jupyter.py#L33) | The current `JupyterSession`. `del trail.jupyter.session` closes it and creates a fresh one |
| [`jsons`](../../src/trail/jupyter/jupyter.py#L44) | `JSONs`: the runtime files Trail discovers automatically |
| [`manual`](../../src/trail/jupyter/jupyter.py#L50) | `dict[str, JSON]`: servers added with `connect()`, by URL |
| [`disconnected`](../../src/trail/jupyter/jupyter.py#L56) | `set[str]`: URLs closed by `disconnect()`. Excluded from automatic reconnection |
| [`on_notice`](../../src/trail/jupyter/jupyter.py#L22) | Callback for status text such as state changes. The console prints it |
| [`on_message`](../../src/trail/jupyter/jupyter.py#L24) | Callback for each kept `Message` |

- [`Jupyter.connect(url=, token=, root=)`](../../src/trail/jupyter/jupyter.py#L61) adds a server Trail cannot discover, such as one in a container, to `manual`.
  - `url` is the server's HTTP(S) base URL, such as `http://localhost:8888/` or `http://localhost:8888/jupyter/`.
  - `token` is its authentication token, or an empty string.
  - `root` is the server's document root as Trail sees it. Feed messages name files relative to it. Discovery reads it from `root_dir` in the runtime file.
- [`Jupyter.disconnect(url)`](../../src/trail/jupyter/jupyter.py#L86) closes the server's feed and adds its URL to `disconnected`. The set lives on `Jupyter`, not the session, so later refreshes and replacement sessions in the same process do not reconnect. It is not saved to disk. `connect()` removes the URL again.
- [`Jupyter.overlaps(root)`](../../src/trail/jupyter/jupyter.py#L94) decides whether a discovered server can name a tracked file. Servers that do not overlap stay `available` and are not subscribed. [`Jupyter.is_inside(folder)`](../../src/trail/jupyter/jupyter.py#L112) decides whether a new map file belongs to the project.
- A failing `on_notice` or `on_message` callback only warns.

After a [disconnect](../examples/jupyter.ipynb?plain=1#L717-L737), `connect()` reattaches the same server. The manual details differ from the runtime file's, so the server is replaced by a new `Server` with the next number:

[`trail.jupyter.manual: dict[str, JSON]`](../examples/jupyter.ipynb?plain=1#L738-L762)

```text
>>> trail.jupyter.manual
{'http://127.0.0.1:43913/': JSON(url='http://127.0.0.1:43913/', root=PosixPath('/tmp/trail-jupyter-ts19as0a/project'), path=None, pid=None, mtime=0.0, is_password_protected=False)}
```

---

## Server discovery

Jupyter Server writes `jpserver-<pid>.json` to its runtime directory at startup and removes it at shutdown. `jupyter --paths` lists that directory; `JUPYTER_RUNTIME_DIR` overrides it.

- `JSON` holds the connection details of one server.
- `Secret` hides its token.
- `JSONs` reads the runtime files into `JSON` instances.

### [JSON](../../src/trail/jupyter/server.py#L87)

`JSON` is a frozen dataclass of one server's connection details, from its runtime file or from `connect()`.

[`trail.jupyter.jsons[path]: JSON`](../examples/jupyter.ipynb?plain=1#L232-L273)

```text
>>> info = next(iter(trail.jupyter.jsons.values()))
>>> info
JSON(url='http://127.0.0.1:43913/', root=PosixPath('/tmp/trail-jupyter-ts19as0a/project'), path=PosixPath('/tmp/trail-jupyter-ts19as0a/runtime/jpserver-310177.json'), pid=310177, mtime=1796354587.8447666, is_password_protected=False)
>>> info.token
<secret>
>>> info.is_running
True
```

| Field | Meaning |
| --- | --- |
| `url` | Base HTTP(S) URL, normalized by [`normalize_url()`](../../src/trail/jupyter/server.py#L51) and used as the server key |
| `root` | Document root. Feed paths are relative to it |
| `token` | Authentication token as a `Secret`. Excluded from the repr and from equality |
| `path` | Runtime file the details came from, or `None` for `connect()` |
| `pid` | Server process ID from the runtime file |
| `mtime` | Runtime file modification time, in seconds since the epoch |
| `is_password_protected` | Whether a password is configured. Trail can still connect with a token |

- [`JSON.is_running`](../../src/trail/jupyter/server.py#L116) is always `True` for a manually added server, even before a connection succeeds. For a discovered server it is `False` if the PID is invalid, the process has exited or is a zombie, or the PID was reused by a process started after the runtime file was written.
- [`normalize_url()`](../../src/trail/jupyter/server.py#L51) adds the trailing slash and rejects a token query string, `user:password@host` credentials, non-HTTP schemes, and fragments.

### [Secret](../../src/trail/jupyter/server.py#L67)

`Secret` holds a token. Its repr and string are `<secret>`, and pickling it raises `TypeError`, so tokens cannot reach reprs, logs, or the event log.

### [JSONs(Mapping[Path, JSON])](../../src/trail/jupyter/server.py#L142)

`JSONs` maps runtime file paths to their `JSON`.

[`trail.jupyter.jsons: JSONs`](../examples/jupyter.ipynb?plain=1#L208-L231)

```text
>>> trail.jupyter.jsons
JSONs (1)
    /tmp/trail-jupyter-ts19as0a/runtime/jpserver-310177.json: http://127.0.0.1:43913/ /tmp/trail-jupyter-ts19as0a/project
```

- [`JSONs.refresh()`](../../src/trail/jupyter/server.py#L171) is called by `Servers.refresh()`. It globs `jpserver-*.json`, rereads a file only when its modification time or size changed, and drops entries for removed files.

> [!NOTE]
> 🚧 Invalid runtime files and Unix-socket servers are skipped silently ([todo](../../src/trail/jupyter/server.py#L192-L204)).

---

## Sessions

A session is a run that lasts from `start()` to `close()` or `stop()`. This PR adds a Jupyter session beside the filesystem one and moves their shared lifecycle into a base class.

### [Session(Node)](../../src/trail/session.py#L12)

`Session` is the base of `WatchdogSession` and `JupyterSession`. It supplies `async with`: [`__aenter__`](../../src/trail/session.py#L52) starts a run and [`__aexit__`](../../src/trail/session.py#L57) stops it.

- `bool(session)` says whether a run has started in this process and has not closed. A forked child does not inherit the run.
- `is_active` says whether the run's tasks are alive.
- Both subclasses acquire [`trail.lock`](../../src/trail/trail.py#L103) when they start. Two sessions in one process share it; another process cannot record into the same project until both release it.

[`WatchdogSession`](../../src/trail/watchdog.py#L633), with `Handler`, `Access`, `Accesses`, `Watches`, and `Arrival`, moves from `trail.session` to `trail.watchdog`. `trail.session` keeps only the base class.

### [JupyterSession(Session)](../../src/trail/jupyter/session.py#L15)

`JupyterSession` is the run that discovers servers and listens to their feeds. It does nothing until started.

[`trail.jupyter.session: JupyterSession`](../examples/jupyter.ipynb?plain=1#L282-L346)

```text
>>> session = trail.jupyter.session
>>> bool(session)
False
>>> session.is_active
False
>>> session.start()
True
>>> bool(session)
True
>>> session.is_active
True
>>> trail.lock.holders
{<trail.jupyter.session.JupyterSession at 0x7f781373e7e0>,
 <trail.watchdog.WatchdogSession at 0x7f7812ac6480>}
```

In the notebook, the watchdog session started on the kernel's loop when the project opened, so [both sessions hold the lock](../examples/jupyter.ipynb?plain=1#L347-L368).

- The session lazily creates [`servers`](../../src/trail/jupyter/session.py#L26).
- [`JupyterSession.start()`](../../src/trail/jupyter/session.py#L41) needs a running asyncio loop and Trail's lock. It stores a [`task`](../../src/trail/jupyter/session.py#L23) running [`run()`](../../src/trail/jupyter/session.py#L61), which calls `Servers.refresh()` every [`interval`](../../src/trail/jupyter/session.py#L21) seconds, 2 by default.
- [`JupyterSession.close()`](../../src/trail/jupyter/session.py#L71) cancels the task, marks each server `stopped`, and releases the session's hold on the lock without waiting.
- [`JupyterSession.stop()`](../../src/trail/jupyter/session.py#L93) closes the session and waits for the discovery task and each server's subscription task.

The notebook [stops the session](../examples/jupyter.ipynb?plain=1#L798-L818) at the end:

```text
>>> await session.stop()
>>> bool(session)
False
>>> server.state
'stopped'
```

---

## Servers and subscriptions

- `Servers` holds the servers of one session and decides which to subscribe to.
- `Server` holds one subscription, its state, its message counts, and its latest messages.

### [Servers(Mapping[str, Server])](../../src/trail/jupyter/server.py#L451)

`Servers` maps normalized server URLs to `Server` instances. Lookup normalizes the key, so `servers['http://127.0.0.1:43913']` also works.

[`trail.jupyter.session.servers: Servers`](../examples/jupyter.ipynb?plain=1#L369-L395)

```text
>>> trail.jupyter.session.servers
Servers (1)
    0. Server
        number: 1
        state: subscribed
        url: http://127.0.0.1:43913/
        root: PosixPath('/tmp/trail-jupyter-ts19as0a/project')
        counts: Counts(received=0, recorded=0, skipped=Counter(), other=Counter())
```

[`Servers.refresh()`](../../src/trail/jupyter/server.py#L478) reconciles the servers with the runtime files and `Jupyter.manual`:

- A URL that disappears is marked `stopped`.
- If several runtime files share a URL, the running server with the newest file wins, so a stale file cannot hide a live server.
- Changed details, such as a restarted server with a new token, replace the `Server` with a new one and a new number. The old one is marked `stopped`.
- A server is subscribed only if it is running, is not in `Jupyter.disconnected`, has a token when password-protected, and overlaps the project or was added with `connect()`.

### [Server](../../src/trail/jupyter/server.py#L247)

`Server` is one Jupyter server and the state of its feed subscription.

[`trail.jupyter.session.servers[url]: Server`](../examples/jupyter.ipynb?plain=1#L324-L346)

| Field | Meaning |
| --- | --- |
| `servers` | The `Servers` that holds it |
| `number` | Order in which the session found it, from 1. A short label in notices. A restarted server on the same URL gets a new number |
| `json` | The `JSON` it was found with |
| `state` | Connection state, one of [`State`](../../src/trail/jupyter/server.py#L29) below |
| `last_error` | Reason for the latest state, or empty |
| `counts` | [`Counts`](../../src/trail/jupyter/server.py#L233) of messages received, recorded, skipped by `SkipReason`, and `other` by schema for schemas Trail does not handle |
| [`messages`](../../src/trail/jupyter/server.py#L274) | `Messages`: the latest messages from the feed, and the deliveries already recorded |
| `subjects` | Asset of each JupyterGIS client's map view, by feed subject |
| `task` | Task running `subscribe()` |
| `backoff`, `ceiling` | First and longest reconnect wait, 0.5 s and 30 s |

#### Connection states

| State | Meaning |
| --- | --- |
| `available` | Found but not subscribed, often because it does not overlap the project |
| `connecting` | Opening the feed connection |
| `subscribed` | Connected and receiving messages |
| `retrying` | Connection failed or closed; waiting to reconnect |
| `refused` | HTTP 401/403, a redirect, or TLS verification failure |
| `unsupported` | HTTP 404: the server has no event feed |
| `error` | An unexpected error ended the subscription |
| `disconnected` | Closed by `disconnect()` |
| `stopped` | Runtime file or process gone, or the session ended |

A server moves between these states as follows. The dashed states end the subscription task: `refused`, `unsupported` and `error`; the server stays in that state until it is disconnected, its runtime file goes away, or changed connection details make `Servers.refresh()` replace it with a new `Server`.

```mermaid
flowchart TD
    available([available])
    connecting([connecting])
    subscribed([subscribed])
    retrying([retrying])
    refused([refused])
    unsupported([unsupported])
    error([error])
    any(["any state"])
    disconnected([disconnected])
    stopped([stopped])
    available -- "eligible, session active" --> connecting
    connecting -- "websocket open" --> subscribed
    subscribed -- "connection closed" --> retrying
    retrying -- "after backoff" --> connecting
    connecting -- "connection failed" --> retrying
    connecting -- "401/403, redirect, TLS" ---> refused
    connecting -- "404" ---> unsupported
    connecting -- "unexpected error" ---> error
    any -- "disconnect()" --> disconnected
    any -- "process gone, session ends" --> stopped
    stopped -- "session restarts" --> connecting
    classDef dead stroke-dasharray: 5 4
    class refused,unsupported,error dead
```

#### Feed subscription

[`Server.subscribe()`](../../src/trail/jupyter/server.py#L364) is the task started by `Servers.refresh()`:

1. JupyterGIS posts each event to `POST /api/events`.
2. Jupyter Server validates it against the schema JupyterGIS registered and broadcasts it on `/api/events/subscribe`.
3. `subscribe()` connects to that websocket with Tornado's `websocket_connect`, sending the token in an `Authorization` header, never in the URL.
4. `Message.from_text()` parses each message, and `message.record()` records it. An unexpected error is counted as `record error` and does not end the feed.
5. When the connection drops, it waits and reconnects, doubling the wait up to `ceiling`.

The server remembers which asset each subject's map resolved to, so later messages from that view follow the same asset after a rename:

[`trail.jupyter.session.servers[url].subjects: dict[str, Asset]`](../examples/jupyter.ipynb?plain=1#L623-L647)

```text
>>> server.subjects
{'client-1': Asset
     id: 6b4cf4d161f847fc950ad230589515df
     path: /tmp/trail-jupyter-ts19as0a/project/map.jGIS
     st_size: 2 B
     st_mtime: 2026-12-03 19:23:06}
```

- [`Server.locate()`](../../src/trail/jupyter/server.py#L316) resolves a feed path below the server root. Absolute paths, `..`, backslashes, drive letters, and null bytes return `None`.
- [`Server.close()`](../../src/trail/jupyter/server.py#L347) closes the socket, cancels the task, and sets the state.

---

## Messages and events

- `Message` is one feed message. It parses itself from the feed text, records its event, and keeps what became of it.
- `Messages` keeps the latest messages of one server.
- `JupyterEvent` is the recorded event.

### [Message](../../src/trail/jupyter/message.py#L48)

`Message` is one message from a server's feed and what became of it. `Server.subscribe()` creates it with `Message.from_text()` and records it with `message.record()`. The server then keeps it in `server.messages`. The payload is excluded from the repr.

Jupyter Server sends each event to subscribers as one line of JSON text. It is the `data` JupyterGIS posted, with `schema_id` added at the top level. Jupyter Server adds no envelope or timestamp, so `Message.timestamp` is Trail's arrival time. This is the [raw feed text](../examples/jupyter.ipynb?plain=1#L453-L476) for the notebook's first event, read from a second subscription opened with `server.endpoint` and `server.headers()`:

```text
{"schema_id": "https://schema.jupytergis.org/events/document/v1", "subject": "client-1", "verb": "opened", "object": {"document_path": "map.jGIS"}}
```

[Indented](../examples/jupyter.ipynb?plain=1#L477-L501) for reading:

```json
{
  "schema_id": "https://schema.jupytergis.org/events/document/v1",
  "subject": "client-1",
  "verb": "opened",
  "object": {
    "document_path": "map.jGIS"
  }
}
```

[`Message.from_text(server, text)`](../../src/trail/jupyter/message.py#L73) parses one message:

1. Count it as received on the server. The new count is the message's arrival `number`.
2. Parse the JSON and pop `schema_id`. Invalid text is counted as `invalid message`, and a schema outside `https://schema.jupytergis.org/events/` is counted under `counts.other`. Both return `None`.
3. Otherwise return a `Message` stamped with its arrival time.

[`Message.record()`](../../src/trail/jupyter/message.py#L136) records it:

1. Run `_record()`. A malformed payload is skipped as `invalid payload`.
2. Count a skip on the server under its `skip_reason`.
3. Keep the message in `server.messages` and pass it to `on_message`, unless it was skipped as `unsaved`, `outside root`, or `outside project`.

[`Message._record()`](../../src/trail/jupyter/message.py#L158) does the work:

- It validates `verb`, `object`, `object.document_path`, and `subject`. Then it resolves the tracked asset of the message's `.jGIS` file and writes the file's absolute path to `src_path`:
  - An earlier message from the same subject supplies the asset through `server.subjects`, even if the file was renamed.
  - A path that no longer exists is followed through logged moves by [`Events.moved_from()`](../../src/trail/event.py#L898), newest first.
  - A new map file in a project folder is tracked before its event is recorded.
- A message with a `stream` and `seq` is a delivery. A repeat of the same stream and sequence number from the same server is skipped as `duplicate delivery`, so only the first is recorded. Each server remembers its last 10,000 deliveries.
- The event class comes from [`JupyterEvent.registry`](../../src/trail/jupyter/event.py#L33) by schema. An unregistered schema records the base `JupyterEvent`.
- `Event.apply()` appends the event to `trail.events`. The message keeps the event in `event`, and `counts.recorded` increases.

#### Message checks

The checks run in this order: a message that passes a check continues down, and one that fails leaves to the right. Dashed outcomes are counted on the server but not kept in `server.messages`. The others are kept with their `skip_reason`.

```mermaid
flowchart TD
    text["feed text"]
    text --> parse["JSON object with schema_id?"]
    parse -- yes --> prefix["JupyterGIS schema?"]
    parse -- no --> invalid["invalid message"]
    prefix -- yes --> payload["verb, object and document_path valid?"]
    prefix -- no --> other["counts.other"]
    payload -- yes --> saved["map saved to a file?"]
    payload -- no --> badpayload["invalid payload"]
    saved -- yes --> root["inside the server root?"]
    saved -- no --> unsaved["unsaved"]
    root -- yes --> resolve["resolve the asset: server.subjects,<br/>logged moves, tracked path"]
    root -- no --> outroot["outside root"]
    resolve --> off["not offtrailed, ignored<br/>or Trail metadata?"]
    off -- yes --> project["tracked, or in a project folder?"]
    off -- no --> offtrailed["offtrailed"]
    project -- yes --> exists["file exists?"]
    project -- no --> outproject["outside project"]
    exists -- yes --> track["track the map if new"]
    exists -- no --> missing["file missing"]
    track --> dup["delivery not recorded yet?"]
    dup -- yes --> record(["JupyterEvent.apply(): recorded"])
    dup -- no --> duplicate["duplicate delivery"]
    invalid ~~~ other
    other ~~~ badpayload
    badpayload ~~~ unsaved
    unsaved ~~~ outroot
    outroot ~~~ offtrailed
    offtrailed ~~~ outproject
    outproject ~~~ missing
    missing ~~~ duplicate
    classDef dropped stroke-dasharray: 5 4
    class invalid,other,unsaved,outroot,outproject dropped
```

If the file cannot be used, the message's `skip_reason` is set to a [`SkipReason`](../../src/trail/jupyter/message.py#L24):

| `SkipReason` | When |
| --- | --- |
| `invalid message` | Text is not a JSON object with a schema ID |
| `invalid payload` | A field is missing or has the wrong type |
| `unsaved` | The map has no file |
| `outside root` | The path escapes the server root |
| `outside project` | The file is not in a folder the project tracks |
| `offtrailed` | The file is offtrailed, ignored, Trail metadata, or no longer tracked |
| `file missing` | The file does not exist |
| `duplicate delivery` | A delivery that was already recorded |
| `record error` | Parsing or recording raised an unexpected error |

The notebook's [unsaved map](../examples/jupyter.ipynb?plain=1#L686-L708) is counted on the server but not kept:

```text
>>> server.counts
Counts(received=3, recorded=1, skipped=Counter({<SkipReason.FILE_MISSING: 'file missing'>: 1, <SkipReason.UNSAVED: 'unsaved'>: 1}), other=Counter())
```

The notebook's [missing map](../examples/jupyter.ipynb?plain=1#L656-L685) is kept with its `skip_reason`:

[`trail.jupyter.session.servers[url].messages[id]: Message`](../examples/jupyter.ipynb?plain=1#L656-L685)

```text
>>> server.messages.select[-1]
Message (1)
    0. Message
        number: 2
        timestamp: 03:23:08.284
        server: http://127.0.0.1:43913/
        schema: https://schema.jupytergis.org/events/document/v1
        src_path: /tmp/trail-jupyter-ts19as0a/project/missing.jGIS
        skip_reason: file missing
```

| Field | Meaning |
| --- | --- |
| `number` | Arrival number on the server. It advances before filtering, so kept messages can have gaps |
| `timestamp` | Arrival time, used to order messages that arrive asynchronously |
| `server` | `Server` that sent it. The repr shows its URL |
| `schema` | Schema ID of the payload |
| `data` | Payload without its schema ID |
| `id` | UUID generated by Trail, the key in `Messages` |
| `src_path` | Absolute path of the map file |
| `skip_reason` | `SkipReason` it was skipped for, or empty |
| `asset` | Tracked asset of the map file, or `None`. Not in the repr |
| `event` | Event it became, or `None`. The repr shows its ID |

### [Messages(Collection[str, Message])](../../src/trail/jupyter/message.py#L283)

`Messages` keeps the latest messages of one server for debugging, reached as `server.messages`. It is in memory only.

[`trail.jupyter.session.servers[url].messages: Messages`](../examples/jupyter.ipynb?plain=1#L541-L568)

```text
>>> server.messages
Messages (1)
    0. Message
        number: 1
        timestamp: 03:23:08.209
        server: http://127.0.0.1:43913/
        schema: https://schema.jupytergis.org/events/document/v1
        src_path: /tmp/trail-jupyter-ts19as0a/project/map.jGIS
        event: 433bb8045c4d4bf187f92aebd14f7546
```

- It holds at most [`limit`](../../src/trail/jupyter/message.py#L289) messages, 1000 by default, dropping the oldest. Arrival numbers are unchanged when older messages drop.
- [`deliveries`](../../src/trail/jupyter/message.py#L297) holds the stream and sequence number of each recorded delivery, oldest first, up to [`delivery_limit`](../../src/trail/jupyter/message.py#L291), 10,000 by default. The notebook's messages have no stream, so [it is empty](../examples/jupyter.ipynb?plain=1#L523-L540):

  ```text
  >>> server.messages.deliveries
  OrderedDict()
  ```

- It supports the collection selections, such as `server.messages.select('skip_reason=offtrailed')` and `server.messages.select[-1]`.

### [JupyterEvent(Event)](../../src/trail/jupyter/event.py#L29)

`JupyterEvent` is an event reported by a Jupyter server's feed. Its `entry` is the map's asset.

[`trail.events[id]: JupyterEvent`](../examples/jupyter.ipynb?plain=1#L569-L622)

```text
>>> trail.events.select('cls=JupyterEvent')
Events (1)
    0. JupyterEvent
        id: 433bb8045c4d4bf187f92aebd14f7546
        timestamp: 03:23:08.209
        server: http://127.0.0.1:43913/
        src_path: /tmp/trail-jupyter-ts19as0a/project/map.jGIS
        schema: https://schema.jupytergis.org/events/document/v1
        verb: opened
```

- `schema` and `data` hold the schema ID and a copy of the payload. Dictionary keys in the payload are interned.
- [`JupyterEvent.verb`](../../src/trail/jupyter/event.py#L81) reads the payload's verb and is selectable, as in `events cls=JupyterEvent verb=opened`.
- Subclasses register by schema in [`JupyterEvent.registry`](../../src/trail/jupyter/event.py#L33). [`__init_subclass__`](../../src/trail/jupyter/event.py#L46) rejects a second class for the same schema.
- `src_path` holds the resolved filesystem path; `data` keeps the path JupyterGIS emitted. Nested payload fields are selectable with dotted names, so `data.object.document_path=map.jGIS` and `entry.path=map.jGIS` select the same event.
- The event [replays from the log](../examples/jupyter.ipynb?plain=1#L849-L878) with its asset and unknown schemas intact.

> [!NOTE]
> 🧩 This PR registers no `JupyterEvent` subclasses, so every message is recorded as the base `JupyterEvent`. Later PRs add the JupyterGIS event classes.

---

## Changes to existing classes

- [`Event.apply()`](../../src/trail/event.py#L95) now appends the event and returns its entry by default instead of raising `NotImplementedError`. `JupyterEvent` uses this default.
- [`Event.from_record()`](../../src/trail/event.py#L126) dispatches to the named class's own `from_record`, so subclasses can restore their fields.
- [`Events.moved_from(path)`](../../src/trail/event.py#L898) returns the tracked asset most recently moved away from a path, or `None`. `Message._record()` uses it to follow a stale map path.
- [`Trail.jupyter`](../../src/trail/trail.py#L97) creates the `Jupyter` instance on first access.
- [`Run`](../../src/trail/cli/console.py#L316) runs `trail.watchdog.session` and `trail.jupyter.session` together and prints Jupyter notices as warnings.
- [`Renderer.header()`](../../src/trail/cli/render.py#L184) adds `jupyter subscribed/expected` while the session is active. [`Renderer.verb()`](../../src/trail/cli/render.py#L260) uses a `JupyterEvent`'s verb as its heading.

---

## Tests

The [test fixtures](../../tests/jupyter/conftest.py) build a project tracking `*.jgis` with one `map.jGIS`, and a `Server` rooted at the project. An autouse fixture in [`tests/conftest.py`](../../tests/conftest.py) points `JUPYTER_RUNTIME_DIR` at a temporary folder, so tests never see real servers. Each linked phrase below opens its test.

### Discovery and servers

[`tests/jupyter/test_servers.py`](../../tests/jupyter/test_servers.py) covers runtime files, server replacement, and URL handling:

- A [changed runtime file](../../tests/jupyter/test_servers.py#L37) is reread when its token changes with the same modification time, or its modification time changes with the same token length. A partial file containing only `{` is skipped, and a removed file drops its entry.
- A server with [`sock` set](../../tests/jupyter/test_servers.py#L73) to `/tmp/jupyter.sock` is skipped and is discovered once `sock` is `''`, the value Jupyter writes. The password flag is read. This test fails if Unix-socket support is added.
- A server with a [dead PID](../../tests/jupyter/test_servers.py#L98) of 999999999 is `stopped`, and `is_stopped` after its file is deleted.
- A server [restarted on the same URL](../../tests/jupyter/test_servers.py#L114) with a new token becomes a new `Server`. The old one is `stopped`, and the new token is in the `Authorization` header but not in the repr or endpoint.
- A [stale runtime file](../../tests/jupyter/test_servers.py#L133) with another token and a dead PID does not hide the live server on the same URL.
- [`overlaps` and `is_inside`](../../tests/jupyter/test_servers.py#L148) accept the project, its parent, and nested folders as appropriate. `is_inside` implies `overlaps`.
- [`Secret` and `normalize_url`](../../tests/jupyter/test_servers.py#L162): the token is hidden and cannot be pickled, and URLs with a token query, credentials, `ftp://`, or a fragment are rejected.
- The [session starts only when asked](../../tests/jupyter/test_servers.py#L176). Deleting it makes a fresh run, and the lock is released afterward.

### Sessions and the lock

[`tests/jupyter/test_lock.py`](../../tests/jupyter/test_lock.py):

- The [watchdog and Jupyter sessions share the lock](../../tests/jupyter/test_lock.py#L13). A second `Trail` on the same project cannot start either session, and the lock is released only after both stop.
- [Another process](../../tests/jupyter/test_lock.py#L33) cannot acquire the lock while this process holds it, and can after release.

### Subscription

The [subscription test](../../tests/jupyter/test_subscription.py#L18) runs a Tornado `HTTPServer` with a fake `/base/api/events/subscribe` feed that checks the token and sends one map message on each connection. It runs twice:

- When the token is accepted, the first message is recorded. Closing the socket triggers a reconnect, which records a second. An invalid message counts as `invalid message` and the next valid one is recorded. `disconnect()` leaves the server `disconnected`. Reopening the project replays three events, and the token is in neither the request URLs nor the log.
- When the feed returns 403, the server stays `refused` without retrying.

### Messages

[`tests/jupyter/test_message.py`](../../tests/jupyter/test_message.py) covers path resolution and skipping. Its tests send feed text through a `receive()` helper in the fixtures, which calls `Message.from_text()` and then `message.record()`, as `Server.subscribe()` does:

- Only [repeated stream deliveries](../../tests/jupyter/test_message.py#L15) are duplicates: of five `opened map.jGIS` messages, four are recorded. Another view's stream and messages without a stream are recorded.
- Each variant of a [path that escapes the server root](../../tests/jupyter/test_message.py#L34) is skipped as `outside root` and not kept in `server.messages`.
- A real `other.jGIS` under a [home-directory server root](../../tests/jupyter/test_message.py#L45) is skipped as `outside project` and not kept once the project is narrowed to a subfolder.
- [Missing and offtrailed maps](../../tests/jupyter/test_message.py#L63) are skipped: a missing map as `file missing`, and an offtrailed map and a `.hidden.jGIS` excluded by `.offtrail` as `offtrailed`.
- A [new map file](../../tests/jupyter/test_message.py#L79) gets its `AddAssetEvent` before its Jupyter event.
- A subject keeps its asset when its [map is renamed](../../tests/jupyter/test_message.py#L92), and does not switch to a new file created at the old path.
- A stale path in a [renamed folder](../../tests/jupyter/test_message.py#L114) resolves through the moves Trail already logged.
- After `map.jGIS` moves to `first.jGIS` and then `second.jGIS`, the old path follows the [latest logged move](../../tests/jupyter/test_message.py#L133) to `second.jGIS`. A path with no logged move is `file missing`.
- A [symlink in the server root](../../tests/jupyter/test_message.py#L152) resolves to its target in the project.
- [Malformed messages](../../tests/jupyter/test_message.py#L166) do not end the feed: invalid text, a non-object, a missing or null schema ID, another schema (counted under `other`), and an `object` that is a list (`invalid payload`) are skipped, and the next valid message is recorded.
- With a lower [`Messages.limit`](../../tests/jupyter/test_message.py#L188), the oldest messages drop and arrival numbers stay.

### Events

[`tests/jupyter/test_events.py`](../../tests/jupyter/test_events.py) covers recording and replay:

- An event for an [unknown schema](../../tests/jupyter/test_events.py#L18) about untracked `untracked.txt` replays as a base `JupyterEvent` with no asset.
- The [payload is copied](../../tests/jupyter/test_events.py#L37): changing the original afterward does not affect the event. The event is selectable by nested payload values such as `data.object.new.parameters.opacity<0.5`.
- After the [log is cleared](../../tests/jupyter/test_events.py#L60), a recorded event keeps its asset ID, and `event.entry` is `trail.assets[event.entry.id]` after reopening.
- [Registered names cannot be replaced](../../tests/jupyter/test_events.py#L73): an event class from another module with an existing name in `Event.classes`, or a second class for the same schema in `JupyterEvent.registry`, raises `TypeError`.
- The same event is selected by the [emitted and the resolved path](../../tests/jupyter/test_events.py#L100): `data.object.document_path=map.jGIS` and `entry.path=map.jGIS`.

### Ruff configuration

`pyproject.toml` sets `allow-dict-calls-with-keyword-arguments = true` under `[tool.ruff.lint.flake8-comprehensions]`. Ruff rule `C408` no longer flags `dict(key=value)` calls, such as the `fields` dict in [`Message._record()`](../../src/trail/jupyter/message.py#L262). It still flags `dict()` and `dict([...])`.

---

## Linux only for now

We are focusing exclusively on Linux while Trail is a prototype, because macOS and Windows compatibility will be a challenge. The test suite has known path-handling and file-watcher failures on both. [`.github/workflows/test.yml`](../../.github/workflows/test.yml#L13-L14) now runs the tests on `ubuntu-latest` only. macOS and Windows will come back with their own compatibility PRs.
