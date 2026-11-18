"""Rules for Parquet, Avro and Excel files."""

from __future__ import annotations

import json
import warnings
from dataclasses import dataclass, field
from html import unescape

from ..storage import RangeFile, Storage

MAX_SAMPLE_FILE = 16 * 1024 * 1024
MAX_EXCEL_FILE = 50 * 1024 * 1024
MAX_EXCEL_PART = 25 * 1024 * 1024
MAX_EXCEL_RATIO = 100
MAX_WORKBOOK_XML = 1024 * 1024
MAX_EXCEL_TOTAL = 200 * 1024 * 1024
MAX_EXCEL_ENTRIES = 10_000
MAX_NAMES = 5000


@dataclass
class Sheet:
    name: str
    columns: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    header: bool = True


class ExcelTooLarge(Exception):
    """The workbook is too large to read its columns. The sheet names are known."""

    def __init__(self, message: str, sheets: list[Sheet]) -> None:
        super().__init__(message)
        self.sheets = sheets


MAX_CELL = 1000


def _text(value) -> str:
    return "" if value is None else str(value)[:MAX_CELL]


def _arrow_names(fields, names: list[str], depth: int = 0) -> None:
    """Add the names of the fields and of all nested fields."""
    import pyarrow as pa

    for item in fields:
        if len(names) >= MAX_NAMES or depth > 20:
            return
        names.append(item.name)
        kind = item.type
        if pa.types.is_struct(kind):
            _arrow_names([kind.field(i) for i in range(kind.num_fields)], names, depth + 1)
        elif pa.types.is_list(kind) or pa.types.is_large_list(kind) or pa.types.is_fixed_size_list(kind):
            _arrow_names([kind.value_field], names, depth + 1)
        elif pa.types.is_map(kind):
            _arrow_names([kind.key_field, kind.item_field], names, depth + 1)


def parquet_names(storage: Storage, path: str, size: int) -> list[str]:
    """All field names of a Parquet file, also nested ones."""
    import pyarrow.parquet as pq

    names: list[str] = []
    _arrow_names(list(pq.ParquetFile(RangeFile(storage, path, size)).schema_arrow), names)
    return names


def parquet_columns(storage: Storage, path: str, size: int) -> tuple[list[str], list[list[str]]]:
    """Read the column names from the Parquet footer, and sample rows from a small file."""
    import pyarrow.parquet as pq

    handle = RangeFile(storage, path, size)
    parquet = pq.ParquetFile(handle)
    columns = list(parquet.schema_arrow.names)
    rows: list[list[str]] = []
    first_group = 0
    if parquet.metadata.num_row_groups:
        # The footer gives the sizes. The sample is read only when the uncompressed data of the
        # first row group is small, so a small file cannot fill the memory of the app.
        group = parquet.metadata.row_group(0)
        first_group = max(
            group.total_byte_size,
            sum(max(group.column(i).total_uncompressed_size, 0) for i in range(group.num_columns)),
        )
    if size <= MAX_SAMPLE_FILE and parquet.metadata.num_rows and 0 < first_group <= MAX_SAMPLE_FILE:
        batch = next(parquet.iter_batches(batch_size=5), None)
        if batch is not None:
            data = batch.to_pydict()
            rows = [[_text(data[c][i]) for c in columns] for i in range(batch.num_rows)]
    return columns, rows


def _read_long(data: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    result = 0
    while True:
        if pos >= len(data):
            raise ValueError("Avro header is cut")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7
        if shift > 63:
            raise ValueError("Avro number is too long")
    return (result >> 1) ^ -(result & 1), pos


MAX_AVRO_ENTRIES = 1000


def avro_schema(head: bytes) -> dict:
    """Read the schema from the Avro file header. Return {} when it cannot be read.

    Each length must be positive and inside the header, so the position always moves forward.
    """
    if not head.startswith(b"Obj\x01"):
        return {}
    pos = 4
    meta: dict[str, bytes] = {}
    entries = 0

    def length(at: int) -> tuple[int, int]:
        value, after = _read_long(head, at)
        if value < 0 or after + value > len(head):
            raise ValueError("Avro header length is not valid")
        return value, after

    try:
        while True:
            count, pos = _read_long(head, pos)
            if count == 0:
                break
            if count < 0:
                count = -count
                _, pos = _read_long(head, pos)
            entries += count
            if entries > MAX_AVRO_ENTRIES:
                raise ValueError("Too many Avro header entries")
            for _ in range(count):
                key_len, pos = length(pos)
                key = head[pos : pos + key_len].decode("utf-8")
                pos += key_len
                value_len, pos = length(pos)
                meta[key] = head[pos : pos + value_len]
                pos += value_len
        schema = json.loads(meta.get("avro.schema", b"{}"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}
    return schema if isinstance(schema, dict) else {}


def avro_columns(head: bytes) -> list[str]:
    """Read the top-level field names from the schema in the Avro file header."""
    fields = avro_schema(head).get("fields", [])
    return [str(f.get("name", "")) for f in fields if isinstance(f, dict)] if isinstance(fields, list) else []


def avro_names(head: bytes) -> list[str]:
    """All field names of an Avro schema, also nested ones."""
    names: list[str] = []
    stack: list[tuple[object, int]] = [(avro_schema(head), 0)]
    while stack and len(names) < MAX_NAMES:
        node, depth = stack.pop()
        if depth > 40:
            continue
        if isinstance(node, list):
            stack.extend((item, depth + 1) for item in node[:200])
        elif isinstance(node, dict):
            for item in node.get("fields", []) if isinstance(node.get("fields"), list) else []:
                if isinstance(item, dict):
                    names.append(str(item.get("name", "")))
                    stack.append((item.get("type"), depth + 1))
            for key in ("items", "values"):
                if key in node:
                    stack.append((node[key], depth + 1))
            if isinstance(node.get("type"), (dict, list)):
                stack.append((node["type"], depth + 1))
    return names


def _small_enough(archive, size: int) -> bool:
    """True when all members of the workbook are small and not too compressed."""
    entries = archive.infolist()
    if size > MAX_EXCEL_FILE or len(entries) > MAX_EXCEL_ENTRIES:
        return False
    if sum(i.file_size for i in entries) > MAX_EXCEL_TOTAL:
        return False
    for info in entries:
        if info.file_size > MAX_EXCEL_PART or info.file_size / max(info.compress_size, 1) > MAX_EXCEL_RATIO:
            return False
    # XML with a document type can define entities that expand without limit. Workbooks do not need it.
    for info in entries[:MAX_EXCEL_ENTRIES]:
        if info.filename.lower().endswith((".xml", ".rels", ".vml")):
            with archive.open(info) as part:
                head = part.read(4096).upper()
            if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
                return False
    return True


def _attribute(tag: str, name: str) -> str | None:
    at = tag.find(f' {name}="')
    if at < 0:
        return None
    start = at + len(name) + 3
    close = tag.find('"', start)
    return unescape(tag[start:close]) if close > start else None


def _small_xml(archive, member: str) -> str | None:
    try:
        info = archive.getinfo(member)
    except KeyError:
        return None
    if info.file_size > MAX_WORKBOOK_XML or info.file_size / max(info.compress_size, 1) > MAX_EXCEL_RATIO:
        return None
    return archive.read(info).decode("utf-8", errors="replace")


def _tags(xml: str, element: str, limit: int = 500) -> list[str]:
    """The start tags of one element, with a linear scan."""
    found, pos = [], 0
    while len(found) < limit:
        start = xml.find(f"<{element} ", pos)
        if start < 0:
            break
        end = xml.find(">", start, start + 4096)
        if end < 0:
            break
        found.append(xml[start:end])
        pos = end
    return found


def _sheet_names(archive) -> list[str]:
    """Read the names of the worksheets from xl/workbook.xml with a linear scan. Chart sheets have no rows."""
    xml = _small_xml(archive, "xl/workbook.xml")
    if xml is None:
        return []
    rels = _small_xml(archive, "xl/_rels/workbook.xml.rels") or ""
    charts: set[str | None] = {
        _attribute(tag, "Id")
        for tag in _tags(rels, "Relationship", 2000)
        if "chartsheet" in (_attribute(tag, "Target") or "").lower()
    }
    charts.discard(None)
    names = []
    for tag in _tags(xml, "sheet"):
        name = _attribute(tag, "name")
        if name is not None and _attribute(tag, "r:id") not in charts:
            names.append(name)
    return names


def excel_sheet_names(storage: Storage, path: str, size: int) -> list[str]:
    """Read only the sheet names of an xlsx file."""
    import zipfile

    with zipfile.ZipFile(RangeFile(storage, path, size)) as archive:
        return _sheet_names(archive)


def excel_sheets(storage: Storage, path: str, size: int) -> list[Sheet]:
    """Read the sheet names, the header row and sample rows of an xlsx file.

    Large or highly compressed workbooks are not opened with openpyxl. Then the
    app reads only the sheet names and raises ExcelTooLarge.
    """
    import zipfile

    from openpyxl import load_workbook

    handle = RangeFile(storage, path, size)
    with zipfile.ZipFile(handle) as archive:
        if not _small_enough(archive, size):
            raise ExcelTooLarge(
                "The workbook is too large to read its columns here. Check the first load.",
                [Sheet(n) for n in _sheet_names(archive)],
            )
    handle.seek(0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        workbook = load_workbook(handle, read_only=True, data_only=True)
    sheets = []
    try:
        for worksheet in workbook.worksheets:
            values = []
            for row in worksheet.iter_rows(max_row=6, max_col=200, values_only=True):
                values.append([_text(v) for v in row])
            values = [r for r in values if any(v.strip() for v in r)]
            if not values:
                continue
            # Read-only sheets fill short rows up to max_col, so cut the empty columns at the end.
            width = max(max((i + 1 for i, v in enumerate(r) if v.strip()), default=0) for r in values)
            values = [r[:width] for r in values]
            first = values[0] + [""] * (width - len(values[0]))
            sheets.append(Sheet(worksheet.title, first, values[1:6]))
    finally:
        workbook.close()
    return sheets
