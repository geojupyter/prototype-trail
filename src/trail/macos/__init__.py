# ai: review docstring
"""
What Trail needs of macOS that watchdog does not provide.

FSEvents says that something happened to a path, and repeats old news with it. watchdog's own
observer takes it at its word. It can report a deleted file as created first, and a renamed one as
deleted and created. These modules compare each path with what it held before.

- `states` keeps what each path held when it was last looked at, and how Trail spells the path.
- `translate` turns what FSEvents gives into watchdog's events. It holds the rules, and makes no
  macOS call.
- `observer` is the watchdog observer built from these. It can only be imported on macOS.
  `trail.observer` picks it there.
"""
