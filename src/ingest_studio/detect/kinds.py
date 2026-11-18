"""Find the kind of a file from its first bytes and its name."""

from __future__ import annotations

import bz2
import zlib

PARQUET = "parquet"
AVRO = "avro"
ORC = "orc"
XLSX = "xlsx"
XLS = "xls"
ZIP = "zip"
ARCHIVE = "archive"
PDF = "pdf"
IMAGE = "image"
EMPTY = "empty"
TEXT = "text"
BINARY = "binary"
BAD_COMPRESSION = "bad_compression"

TABLE_KINDS = {PARQUET, AVRO, XLSX, XLS, TEXT}

GZIP_EXTENSIONS = (".gz",)
BZIP2_EXTENSIONS = (".bz2",)
ARCHIVE_EXTENSIONS = (".zip", ".tar", ".tgz", ".tar.gz", ".7z", ".rar")

_IMAGE_SIGNATURES = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"II*\x00",
    b"MM\x00*",
    b"BM",
)


def _is_image(head: bytes) -> bool:
    if head.startswith(_IMAGE_SIGNATURES):
        return True
    return head[:4] == b"RIFF" and head[8:12] == b"WEBP"


def _is_tar(head: bytes) -> bool:
    return len(head) > 262 and head[257:262] == b"ustar"


def _zip_is_excel(head: bytes) -> bool:
    # The local file headers of an xlsx file name the members early in the file.
    return b"xl/workbook.xml" in head or b"xl/_rels" in head or (b"[Content_Types].xml" in head and b"xl/" in head)


def decompress_head(head: bytes, compression: str) -> bytes:
    """Return the first decompressed bytes. Return b'' when nothing decodes."""
    try:
        if compression == "gzip":
            return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(head, 1024 * 1024)
        if compression == "bzip2":
            return bz2.BZ2Decompressor().decompress(head, 1024 * 1024)
    except (OSError, EOFError, zlib.error, ValueError):
        return b""
    return b""


def compression_of(name: str, head: bytes) -> str | None:
    """Return 'gzip' or 'bzip2' when the bytes show a compressed file."""
    if head.startswith(b"\x1f\x8b"):
        return "gzip"
    if head.startswith(b"BZh") and len(head) > 4 and head[4:10] == b"1AY&SY":
        return "bzip2"
    return None


def has_extension(name: str, extensions: tuple[str, ...]) -> bool:
    return name.lower().endswith(extensions)


def kind_of(name: str, head: bytes, size: int) -> tuple[str, str | None, bytes]:
    """Return (kind, compression, data bytes) for one file.

    For a compressed file the data bytes are the decompressed bytes.
    """
    if size == 0 or not head:
        return EMPTY, None, b""
    compression = compression_of(name, head)
    data = head
    if compression:
        good_name = has_extension(name, GZIP_EXTENSIONS if compression == "gzip" else BZIP2_EXTENSIONS)
        if has_extension(name, (".tgz", ".tar.gz", ".tar.bz2", ".tbz2")):
            return ARCHIVE, compression, b""
        if not good_name:
            return BAD_COMPRESSION, compression, b""
        data = decompress_head(head, compression)
        if not data:
            return BINARY, compression, b""
        if _is_tar(data):
            return ARCHIVE, compression, b""
    kind = _kind_of_plain(name, data)
    return kind, compression, data


def _kind_of_plain(name: str, data: bytes) -> str:
    lower = name.lower()
    if data.startswith(b"PAR1"):
        return PARQUET
    if data.startswith(b"Obj\x01"):
        return AVRO
    if data.startswith(b"ORC"):
        return ORC
    if data.startswith(b"PK\x03\x04") or data.startswith(b"PK\x05\x06"):
        if _zip_is_excel(data) or lower.endswith((".xlsx", ".xlsm")):
            return XLSX
        return ARCHIVE
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return XLS if lower.endswith(".xls") else BINARY
    if data.startswith(b"7z\xbc\xaf\x27\x1c") or data.startswith(b"Rar!\x1a\x07") or _is_tar(data):
        return ARCHIVE
    if data.startswith(b"%PDF"):
        return PDF
    if _is_image(data):
        return IMAGE
    if _looks_like_text(data):
        return TEXT
    return BINARY


def _looks_like_text(data: bytes) -> bool:
    sample = data[:8192]
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    if b"\x00" in sample:
        return False
    control = sum(1 for b in sample if b < 9 or 13 < b < 32)
    return control <= len(sample) * 0.01
