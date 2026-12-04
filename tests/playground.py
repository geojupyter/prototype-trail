from __future__ import annotations

import shutil
import tempfile
from functools import cached_property
from pathlib import Path
from typing import Self


class Dir:
    """A folder in a playground. Its members are paths until something creates them."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @cached_property
    def zarr(self) -> ZarrV3:
        out = ZarrV3(self, 'zarr')
        return out

    @cached_property
    def gdb(self) -> GDB:
        out = GDB(self, 'gdb')
        return out

    @cached_property
    def safe(self) -> SAFE:
        out = SAFE(self, 'safe')
        return out

    def subdir(self, name: str) -> Dir:
        out = Dir(self.path / name)
        return out

    def create(self) -> Self:
        self.path.mkdir(parents=True, exist_ok=True)
        return self


class Playground(Dir):
    """A temporary folder for one test. Leaving the `with` block removes it."""

    def __init__(self) -> None:
        path = (
            Path(tempfile.mkdtemp(prefix='playground-'))
            .resolve()
        )
        super().__init__(path)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exception: object) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


class Store:
    """
    A directory dataset: a folder written as one dataset. `files` are the paths inside it,
    relative to it, that `create` writes.
    """

    suffix = ''
    files: tuple[str, ...] = ()

    def __init__(
            self,
            parent: Dir,
            stem: str,
    ) -> None:
        self.path = parent.path / f'{stem}{self.suffix}'

    def create(self) -> Self:
        """Write every file of the store unless the store is already there."""
        if self.path.exists():
            return self
        out = self.write()
        return out

    def read(self, *names: str) -> Self:
        """Read files inside the store, all of them by default. Creates a missing store first."""
        self.create()
        for name in names or self.files:
            (self.path / name).read_bytes()
        return self

    def write(self, *names: str) -> Self:
        """Write files inside the store, all of them by default."""
        for name in names or self.files:
            path = self.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f'{name}\n'.encode())
        return self

    def rewrite(self) -> Self:
        """Remove the store and write it again, as `to_zarr(mode='w')` does."""
        self.remove()
        out = self.write()
        return out

    def remove(self) -> Self:
        shutil.rmtree(self.path, ignore_errors=True)
        return self


class ZarrV3(Store):
    """A Zarr v3 store with one array of one chunk."""

    suffix = '.zarr'
    files = ('zarr.json', 'arr/zarr.json', 'arr/c/0/0')


class GDB(Store):
    """A file geodatabase with its system tables and one layer."""

    suffix = '.gdb'
    files = (
        'gdb',
        'timestamps',
        'a00000001.gdbtable',
        'a00000001.gdbtablx',
        'a00000009.gdbtable',
        'a00000009.gdbtablx',
    )


class SAFE(Store):
    """A Sentinel-2 product with its manifest and two bands of one granule."""

    suffix = '.SAFE'
    files = (
        'manifest.safe',
        'MTD_MSIL2A.xml',
        'GRANULE/L2A_T33UUP/IMG_DATA/R10m/T33UUP_B04_10m.jp2',
        'GRANULE/L2A_T33UUP/IMG_DATA/R10m/T33UUP_B08_10m.jp2',
    )
