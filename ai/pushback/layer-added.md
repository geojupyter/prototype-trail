# Layer Added review pushback

## `src/trail/jupyter/event.py:18`

```python
# no: we need a docstring!
```

Added a docstring to `intern` describing how it copies nested dictionaries and
lists and interns dictionary keys.

## `src/trail/jupyter/event.py:45`

```python
# no: having both schema_id and schema overcomplicates things, we can just have schema;
#   why do we even need to assign schema_id when we init the event based on the schema?
#    in every subclass, schema = schema_id, so it's redundant. Instead of having a classvar,
#   you can just set the schema for subclasses, and for base JupyterEvent, schema is set during inti
```

Made `schema` the single attribute on event objects. `LayerV1Event` supplies
its fixed schema, and the generic `JupyterEvent` receives the schema from the
message. The feed and saved logs still use the `schema_id` key.

## `src/trail/jupyter/event.py:58`

```python
# no: we need one-line comment docs for the fields here
```

Added one-line comments documenting the event fields and class attributes.
The path and asset comments describe any file the event concerns. The full
stack uses these fields for notebooks and other files as well as maps.

## `src/trail/jupyter/event.py:156`

```python
# no: you are missing docstrings! Go and add docstrings!
```

Added docstrings for layer IDs, event registration, record conversion, and
other methods whose behavior is useful to document in this feature.
