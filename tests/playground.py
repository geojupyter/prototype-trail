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
    def zarr_store(self) -> ZarrV3:
        """The Zarr store `zarr.zarr` in this folder. It may not exist yet."""
        out = ZarrV3(self, 'zarr')
        return out

    @cached_property
    def file_geodatabase(self) -> GDB:
        """The file geodatabase `gdb.gdb` in this folder. It may not exist yet."""
        out = GDB(self, 'gdb')
        return out

    @cached_property
    def safe_product(self) -> SAFE:
        """The Sentinel-2 product `safe.SAFE` in this folder. It may not exist yet."""
        out = SAFE(self, 'safe')
        return out

    def subdir(self, name: str) -> Dir:
        """The folder `name` inside this one. It is not created."""
        out = Dir(self.path / name)
        return out

    def make_folder(self) -> Self:
        """Make this folder and its parents."""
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
    """A directory dataset. `create` writes `files`, relative paths inside it."""

    suffix = ''
    files: tuple[str, ...] = ()

    def __init__(
            self,
            parent: Dir,
            stem: str,
    ) -> None:
        self.path = parent.path / f'{stem}{self.suffix}'

    def write_all_files_if_missing(self) -> Self:
        """Write every file of the store unless the store is already there."""
        if self.path.exists():
            return self
        out = self.write_files()
        return out

    def read_files(self, *names: str) -> Self:
        """Read files inside the store, all of them by default. Creates a missing store first."""
        self.write_all_files_if_missing()
        for name in names or self.files:
            (self.path / name).read_bytes()
        return self

    def write_files(self, *names: str) -> Self:
        """Write files inside the store, all of them by default."""
        for name in names or self.files:
            path = self.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f'{name}\n'.encode())
        return self

    def delete_then_write_all_files(self) -> Self:
        """Remove the store and write it again, as `to_zarr(mode='w')` does."""
        self.delete_from_disk()
        out = self.write_files()
        return out

    def delete_from_disk(self) -> Self:
        """Delete the store's folder and everything in it."""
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
