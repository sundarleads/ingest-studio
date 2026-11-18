"""File access for detection.

Detection reads files through the ``Storage`` protocol. The app uses
``VolumeStorage`` (Databricks Files API). The tests and the test data
generator use ``LocalStorage``.
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from typing import Protocol

MAX_LISTING = 250_000


class TooManyEntries(RuntimeError):
    """A folder has more entries than the app reads in one listing."""


@dataclass(frozen=True)
class FileEntry:
    """One file or folder in a listing."""

    path: str
    name: str
    size: int
    modified: int  # milliseconds since the epoch
    is_dir: bool


class Storage(Protocol):
    """The file operations that detection needs."""

    def list_dir(self, path: str) -> list[FileEntry]:
        """Return the files and folders directly in ``path``."""

    def read_range(self, path: str, start: int, length: int) -> bytes:
        """Return up to ``length`` bytes from ``start``."""


def join(folder: str, name: str) -> str:
    """Join a folder and a name with one slash."""
    return folder.rstrip("/") + "/" + name


class LocalStorage:
    """Storage on the local file system."""

    def list_dir(self, path: str) -> list[FileEntry]:
        entries = []
        with os.scandir(path) as items:
            for item in items:
                if len(entries) >= MAX_LISTING:
                    raise TooManyEntries(path)
                stat = item.stat()
                entries.append(
                    FileEntry(
                        path=join(path, item.name),
                        name=item.name,
                        size=0 if item.is_dir() else stat.st_size,
                        modified=int(stat.st_mtime * 1000),
                        is_dir=item.is_dir(),
                    )
                )
        return sorted(entries, key=lambda e: e.name)

    def read_range(self, path: str, start: int, length: int) -> bytes:
        with open(path, "rb") as handle:
            handle.seek(start)
            return handle.read(length)


class RangeFile(io.RawIOBase):
    """A read-only, seekable file that reads byte ranges on demand.

    pyarrow and zipfile need a seekable file. This class lets them read
    only the parts they need (for example the Parquet footer), not the
    full file.
    """

    BLOCK = 256 * 1024
    MAX_CACHE = 64 * 1024 * 1024

    def __init__(self, storage: Storage, path: str, size: int) -> None:
        super().__init__()
        self._storage = storage
        self._path = path
        self._size = size
        self._pos = 0
        self._cache: dict[int, bytes] = {}

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            self._pos = offset
        elif whence == io.SEEK_CUR:
            self._pos += offset
        else:
            self._pos = self._size + offset
        self._pos = max(0, min(self._pos, self._size))
        return self._pos

    def _block(self, index: int) -> bytes:
        if index not in self._cache:
            if (len(self._cache) + 1) * self.BLOCK > self.MAX_CACHE:
                raise OSError("The file needs more reads than the limit allows.")
            self._cache[index] = self._storage.read_range(self._path, index * self.BLOCK, self.BLOCK)
        return self._cache[index]

    def readinto(self, buffer) -> int:  # type: ignore[override]
        wanted = min(len(buffer), self._size - self._pos)
        if wanted <= 0:
            return 0
        out = bytearray()
        while len(out) < wanted:
            index, offset = divmod(self._pos + len(out), self.BLOCK)
            block = self._block(index)
            if offset >= len(block):
                break
            out += block[offset : offset + wanted - len(out)]
        buffer[: len(out)] = out
        self._pos += len(out)
        return len(out)
