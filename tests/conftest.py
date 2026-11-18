"""Shared test helpers."""

from __future__ import annotations

import gzip
import io
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from ingest_studio.detect.scanner import scan
from ingest_studio.storage import LocalStorage

ROOT = Path(__file__).resolve().parents[1]


def put(path: Path, data: bytes | str, encoding: str = "utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode(encoding))
    return path


def gz(text: str) -> bytes:
    return gzip.compress(text.encode(), mtime=0)


def zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.txt", "x")
    return buffer.getvalue()


def run_scan(root: Path):
    result, _ = scan(LocalStorage(), str(root))
    return result


def only(result):
    assert len(result.datasets) == 1, [d.table for d in result.datasets]
    return result.datasets[0]


@pytest.fixture(scope="session")
def agency(tmp_path_factory) -> Path:
    """The sample landing folder from test-data/generate.py."""
    out = tmp_path_factory.mktemp("landing")
    subprocess.run([sys.executable, str(ROOT / "test-data" / "generate.py"), str(out)], check=True)  # noqa: S603
    return out / "agency_x"
