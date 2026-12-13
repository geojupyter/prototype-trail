/home/arstneio/PyCharmProjects/trail-stack/src/trail/jupyter/jupyter.py

class Jupyter:
- namespace class for integrating jupyter related functions
- accessed via `Trail.jupyter`
- session: cached JupyterSession
- connect():
  - See JSONs.refresh() automatic discovery of Jupyter servers
  - Explicitly adds a server to `Jupyter.session.servers`
  - url: Jupyter's HTTP base URL, e.g. `http://localhost:8888` or `http://localhost:8888/jupyter` you get when initing a Jupyter server
  - token: Jupyter's authentication token, if needed
  - root: Server's document root path
    - In automatic discovery, Trail reads `root_dir` from e server's .json file
    - Essentially the `cwd` of the Jupyter server running.
    - Tells Trail the reference point of the messages the Jupyter server is emitting

- def disconnect(url):
  - Closes the subscription to a Jupyter Server
  - Excludes the server from automatic reconnection by adding its URL to `Jupyter.session.disconnected`

- disconnected:
  - Tracks Jupyter servers that were explicitly excluded from automatic reconnection
  - Stored in Jupyter, not Jupyter.session; persists across sessions

class JupyterSession(Session):
- ai: include repr
- fields:
  - interval: seconds between automatic refreshes of the servers
  - task: async task running `JupyterSession.run()` to refresh the servers
- accessed as `Trail.jupyter.session`
- behaves much like WatchdogSession; activated and serves as a container for Jupyter functionality for a duration
- Lazily caches three objects:
  - consumer
  - messages
  - servers
- def start(self):
  - Starts an asynchronous loop for `JupyterSession.run()` which calls `Servers.refresh()`
  - Calls `Trail.lock.acquire(self)`, with JupyterSession as a lock holder: the lock prevents multiple Trail sessions from writing to the same Trail project at the same time
- async def stop(self):
  - Stops the session, waiting for each of the server's tasks to complete.
  - Calls self.close(), which waits for any JupyterSession.task to complete, and then stops holding the lock.

class Servers(MApping[str, Server]):
  - ai: include a repr block
  - maps server URLs to Server instances
  - repr example in PR
  - refresh():

class Server:
- A connection to a Jupyter Server
- exposed through `Trail.jupyter.session.servers[url]`
- fields:
  - servers: the Servers instance the Server belongs to
  - number: incremental number of server as initialized
    - used as a short label for info
    - we could have same url, new subscription: needs new number
  - json: connection details from Jupyter Server API
    - ai: give repr example
  - state: current state of the server, see `State`
  - last_error: last error message, or ''
  - counts: counts metadata regarding the messages
    - messages received, recorded, skipped, and unhandled / other
  - task: asyncio task running subscribe()
  - backoff: minimum server reconnect wait
  - ceiling: maximum server reconnect wait
  - subjects: maps browser-side JupyterGIS client to its associated .jGIS Asset

- subscribe():
  - Started by `Servers.refresh()`
  - Runs as a background task started by `Servers.refresh()`
  - uses tornado.websocket_connect to subscribe to the server's websocket:
    - JupyterGIS sends events to `POST /api/events` e.g. when map is opened
    - Jupyter Server validates the event aganist a schema from JupyterGIS extension and broadcasts it across `/api/events/subscribe`
    - Trail.subscribe creates an asyncio task to connect to the websock and receive messages, which are then routed to consumer via `session.consumer.receive()`

Consumer:
- `Trail.jupyter.session.consumer`
- interprets incoming messages from JupyterGIS eventfeed into Trail events
- init():
  - number: incremental number of messages consumed
- text_to_message():
  - accepts a server and text, and match it with a schema
  - creates a Message dataclass
  - sends the message to `_record_message()`
    - handles exceptions
  - logs the message to `session.messages`;
- _record_message():
    - handles messages based on the JUpyterGIS schemas in `JupyterEvent.registry`
    - validates verb, object, document_path, and subject
    - if there's no match, just create base JupyterEvent as fallback
    - resolves duplicate messages by identifying messages with stream identifier, message sequence number, and server URL; only apply the first one
    - calls `Event.apply`, appending it to `Trail.events`
    - caches delivery, increments recorded messages counter.

- _message_to_asset():
  - Takes the sender and the Message, and returns the tracked `Asset` of the message's `.jGIS` file, or None
  - Resolves the `Asset` by accessing `server.subjects`, where "subjects" are the JupyterGIS clients that opened a map for a given server.
  - Writes the file's absolute path to `message.src_path`
  - If the file cannot be used, skips the message with `Message.skip()` and a `Reason`:
    - OFFTRAILED: Asset was explicitly offtrailed by Trail
    - OUTSIDE_PROJECT: Asset is not tracked by Trail
    - FILE_MISSING: Asset does not exist
    - ai: include the rest
  - `_record_message()` returns early if the message was skipped

class Message(dataclass):
- ai: give repr example
- number: Arrival number of the message based on counter
  - Counter advanes before message filtering, so can have gaps
  - Used for resolving order from messages which arrive asynchronously
- timestamp: datetime of message arrival
  - Similarly used for ordering messages
- Server:
  - URL of the Jupyter Server that sent the message
- schema:
  - schema of the JupyterGIS message
- data: the payload of the message in dict form
- id: message UUID generated by Trail for diagnostic
- src_path: absolute path of the map file
- reason: if the message was not processed, updated to contain reason for skipping
- skip(reason): sets `outcome` to SKIPPED and `reason`
- event: holds Trail event ID once the message is processed into a Trail event

class Messages(Collection[str, Message]):
- List of last 1000 Message objects, for debugging purposes
- `Trail.jupyter.session.messages`
- Keeps the last 1000 retained messages

class JSON(dataclass):
- dataclass holding connection details of a Jupyter server
- Jupyter stores connection metadata in a .json file, which Trail reads to connect to the server
- Jupyter Server writes jpserver-<pid>.json at the startup, and remvoes it at shutdown.
- `JSONs.refresh()` reads files in a background task and constructs `JSON` instances.
- fields:
  - url: base HTTP(S) URL of the Jupyter server connected, excluding tokens
  - root: document root of the Jupyter server: reference point for the messages the server emits
  - token: authentication token for the Jupyter server: stored as a `Secret` to hide it from logs/reprs and prevent pickling
  - path: Path to the runtime .json file that Trail read to obtain the connection details
    - e.g. ~/.local/share/jupyter/runtime/jpserver-12345.json
    - `jupyter --paths`  lists the directory in which files named `jpserver-*.json` are stored
  - pid: process ID of the Jupyter server
  - m_time: modification time of the runtime file, in seconds since the epoch
  - is_password_protected: whether password protection is configured (can stil connect via token)
- is_running:
  - True as soon as the server is configured manually, even before a successful connection
  - True if the discovered and the server process is alive
  - False if the PID is invalid or process is exited or a zombie
  - False if PID was reused by process started after the runtime file was written

JSONs:
- Accessed via `Trail.jupyter.jsons`
- Mapping of the server metadata file paths to their JSON dataclass instance
- refresh():
  - called by `Servers.refresh()`
  - Scans the jupyter root directory where `jpserver-*.json` files are stored
  - Parses the metadata from the files into JSON dataclass instances
  - Caches based on mtime and size to avoid redundant re-reading
  - skips WebSocket servers for now: unlikely to be used


class Session(Node):
  - There are similarities between WatchdogSession and JupyterSession;
  - Session serves as a base class which provides the base `async with` behavior.
  - `__aenter__` and `__aexit__`
  - both `WatchdogSession` and `JupyterSession` will acquire the Trail lock on `async with`, preventing multiple sessions from writing to the same Trail metadata files at the same time.


Tests

test_runtime_refresh_replaces_changed_details_and_skips_partial_files
- Tests the jpserver.json runtime metadata file;
- tests one valid file, and another broken file with only the { char
- for now, `JSONs` only picks up the vaid file; ignores the broken file; len == 1
- todo: We should probably log a warning about the broken file
- tests changing token length, same mtime: should invalidate json instance
  - Seems like a very unlikely situation? Why would token change without mtime?
  - figured doesn't hurt to keep
- tests changing mtime, same token length: should invalidate json instance
- finally, tests that removing the json file remvoes it from the jsons

test_runtime_discovery_skips_unix_sockets_and_reads_password_flag
- For now, we skip unix sockets, because they are unlikely and increase code complexity;
- This test will fail when we implement unix socket support
- achieve just by setting `sock` in the json file to `/tmp/jupyter.sock`
- discovered once 'sock' is set to empty string
- empty string, not None, because jupyter sets 'sock' = ''

test_stale_process_and_deleted_file_stop_a_server
- creates a server json file with pid 999999999
- checks that it appears in jupyter.session.servers, with state "stopped"

test_runtime_restart_on_same_url_replaces_credentials
- discovers a server, rewrites json with new token, and refreshes
- tests that a new JSON instance is craeted
- tests that first JSON is now "stopped"
- tests that second JSON has the token in its Authorization header

test_stale_runtime_file_cannot_hide_a_live_server
- Two tests with same path, but one has a stale PID and different token
- Tests tha only the one with the live PID is kept in the servers list

test_project_overlap_and_map_scope
- `overlaps` is true if the server's root can contain a file tracked by trail
- `is_inside` is true if the server's root is within a project itself
- `is_inside` implies `overlaps`
- simply tests that these work

test_secrets_and_base_urls
- JSON.token is stored as a `Secret` instance, which hides the actual value from reprs and logs, and prevents pickling
- normalize_url turns a Jupyter HTTP(S) URL into a consistent key (typically by assuring it has a trailing slash, and removing the token query parameter)
- normalize_url() raises ValueError with invalid URLSs:
  - token as a query string in the URL
  - `username:password@host` syntax
  - invalid scheme such as `ftp://`
  - URL fragments after a `#` character such as `http://x/#secret`

test_session_is_explicit_and_deletion_makes_a_fresh_run
- tests that `Trail.jupyter.session` is not active until `Trail.jupyter.session.start()`, and it's active afterwards
- Tests that deleting a jupyter session truly makes a fresh run
- tests that deleting the session allows the Trail lock to be released

test_watchdog_and_jupyter_share_the_lock
- Both WatchdogSession and JupyterSession acquire Trail lock on `async with`
- This doesn't mean they compete: it measn they both can prevent other Trail sessions from writing to the same project logs
- tests that watchdog and jupyter grab the lock, and then release it when the sessions are stopped

test_another_process_cannot_take_the_lock
- Tests that a subprocess that fails to acquire lock after main process has acquired it
- tests that the subprocess can acquire the lock after the main process releases it

test_websocket_auth_delivery_reconnect_and_shutdown
- Creates a WebSocketHandler with request() defined to save all requests
- Creates a fake Jupyter server with Tornado `HTTPServer`
- Implements an Application with `/base/api/events/subscribe`
- Each connection is accepted or refused:
- Accepted:
  - Trail records the first message
  - closes the socket
  - Records another message
    - counts.recorded ++
  - Sends an invalid message
    - counts.recorded ++
    - invalid message = 1
  - Records another message
  - Explicit disconnect of the Jupyter server URL
  - Test that server state is disconnected
- Refused:
  - simply returns 403
- Shut down the test server in the `finally` block
- reopen Trail and check that the events are still there
- Check that `test-token` was not logged in the messages

test_only_stream_retries_are_deduplicated
- Tests 5 messages, with only four recorded messages
- Each message says `browser view opened map.jGIS`
- Deduplicated when stream, URL ,and sequence number are the same across messages

test_paths_outside_server_root_are_rejected
- for each variant of a map.jGIS path, tests that the message is rejected if it's outside the server's root

test_home_root_does_not_attribute_another_project
- creates a real `other.jGIS` file in server root
- narrows trail's tracked directories to /project
- file exists and detected by Server, but ignroed in message due to "outside project"

test_missing_and_offtrailed_maps_are_skipped
- Similar to `does_not_attribute_another_project`, checks that the consumer skips a file, because it's either missing, or because it has been explicitly offtrailed

test_new_matching_map_is_registered_before_its_event
- writes a `new.jGIS` file
- creates a message including the path of the new.jGIS file
- tests that the second-to-last event was the `AddAssetEvent` from writing the file

test_subject_follows_a_renamed_asset_and_not_a_replacement
- Tracks a `map.jGIS` file, which is then renamed by the supposed JupyterGIS client;
- Trail must track the same Asset even though the file has been renamed

test_folder_rename_resolves_stale_paths_from_logged_moves
- Similar to `follows_a_renamed_asset`, but tests that a folder name is correctly resolved after the directories are moved
- Tests that Jupyter can record an event for a file rename, after Trail has already registered the rename internally with `_moved`

test_stale_path_follows_the_latest_logged_move
- a 'map.jGIS' file is moved to both 'first.jGIS' and 'second.jGIS' and then
- trail must track that map.jGIS moved to second.jGIS

test_symlink_inside_server_can_resolve_into_project
- Tests that a `link.jGIS` symlink can be traced back its `map.jGIS` target

test_unknown_and_bad_messages_do_not_end_the_feed
- tests that malformed messages are skipped but do not end the feed

test_messages_are_bounded_and_keep_arrival_numbers
- `Trail.jupyter.session.messages` keeps 1000 messages by default; this test changes the value and tests that the message count is correctly bounded

test_null_entry_and_unknown_schema_survive_replay
- unrecognized schemas are instantiated as base `JupyterEvent` and loged
- Tests that the unrecognized schema in untracked.txt in a Jupyter message still has no asset and is only base JupyterEvent when being reloaded from the Trail log

test_payload_is_copied_and_selectable
- Tests that the payload of a Jupyter message is reliably shallow copied by changing a value in the original dictionary
- Tests that the event can be queried based on its paylouad vales

test_jupyter_record_rebuilds_the_asset_after_log_clear
- clears the Trail event log
- Tests that the event's asset ID has persisted
- Tests that the `event.entry` is the same as `trail.assets[event.entry.id]`

test_registered_names_cannot_be_replaced
- Tests that a registered Event name in the lookup table cannot be replaced by a new Event with the same name: should raise exception
- Also tests `JupyterEvent.registry`, which is another lookup table keyed by schema URI: cannot be replaced

test_query_preserves_payload_paths_and_resolves_entry_paths
- JupyterEvents contain two representations of the same map path:
  - the `Asset` instance contains the resolved filesystem path
  - the `data` payload conatins the path emitted by JupyterGIS
- Tests that the two paths will both resolve to the same Event ID
