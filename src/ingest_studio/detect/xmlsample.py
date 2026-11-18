"""Sample rows of an XML table, read with the row element of the Map screen (spec/03-screens.md, Map).

The sample is the first part of one file, so it can stop in the middle of an element. The reader stops at
that point and keeps the rows before it. defusedxml refuses entities, so the sample cannot expand them.
"""

from __future__ import annotations

import io

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, iterparse

from .text import ALLOWED_ENCODINGS

MAX_ROWS = 5
MAX_COLUMNS = 200
MAX_VALUE = 500
HEAD_LINES = 6
HEAD_CHARS = 600
MAX_EVENTS = 200_000


def _local(tag: str) -> str:
    """The tag name without its namespace."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _text(element) -> str:
    return " ".join(" ".join(element.itertext()).split())[:MAX_VALUE]


def xml_sample(data: bytes, encoding: str, row_tag: str) -> tuple[list[str], list[list[str]], str]:
    """Columns, up to 5 rows and a note. Each row element gives one row: its attributes and child elements."""
    if not row_tag:
        return [], [], "Type the row element to see sample rows."
    if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data:
        return [], [], "The file has a document type. Ingest Studio does not read such files."
    if ALLOWED_ENCODINGS.get(encoding, "utf-8") not in ("utf-8", "utf-8-sig"):
        return [], [], "Sample rows show for UTF-8 files only."
    # The parser gives tags as {namespace}name, so a row element with a prefix (ns:row) matches on its name.
    want = row_tag.rsplit(":", 1)[-1]
    columns: list[str] = []
    rows: list[dict[str, str]] = []
    try:
        for count, (_event, element) in enumerate(iterparse(io.BytesIO(data), events=("end",))):
            if count > MAX_EVENTS:
                break
            if _local(element.tag) != want:
                continue
            row: dict[str, str] = {}
            for key, value in element.attrib.items():
                row["_" + _local(key)] = str(value)[:MAX_VALUE]
            for child in element:
                row[_local(child.tag)] = _text(child)
            for key in row:
                if key not in columns and len(columns) < MAX_COLUMNS:
                    columns.append(key)
            rows.append(row)
            element.clear()
            if len(rows) >= MAX_ROWS:
                break
    except (ParseError, DefusedXmlException, ValueError):
        pass  # the sample ends in the middle of the file; keep the rows before that point
    if not rows:
        return [], [], f"No element <{row_tag}> found in the first part of the file. Check the row element."
    return columns, [[row.get(c, "") for c in columns] for row in rows], ""


def xml_head(data: bytes) -> str:
    """The first lines of the file, so the user can see the tags."""
    text = data[: HEAD_CHARS * 2].decode("utf-8", errors="replace")
    lines = text.splitlines()[:HEAD_LINES]
    return "\n".join(line[:200] for line in lines)[:HEAD_CHARS]
