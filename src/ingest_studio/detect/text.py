"""Rules for text files: encoding, structure, delimiter, header and columns."""

from __future__ import annotations

import codecs
import csv
import io
import json
import re
from collections import Counter
from dataclasses import dataclass, field

from charset_normalizer import from_bytes

DELIMITERS = {",": "comma", "|": "pipe", "\t": "tab", ";": "semicolon"}
MIN_CONSISTENCY = 0.9
MAX_LINES = 400

# Python codec name -> Java charset name that Spark accepts.
_JAVA_CHARSETS = {
    "cp1252": "windows-1252",
    "windows-1252": "windows-1252",
    "latin_1": "ISO-8859-1",
    "iso8859_1": "ISO-8859-1",
    "iso8859_15": "ISO-8859-15",
    "cp1250": "windows-1250",
    "cp1251": "windows-1251",
    "cp874": "x-windows-874",
    "gb2312": "GB18030",
    "gbk": "GB18030",
    "gb18030": "GB18030",
    "big5": "Big5",
    "big5hkscs": "Big5-HKSCS",
    "shift_jis": "Shift_JIS",
    "cp932": "windows-31j",
    "euc_kr": "EUC-KR",
    "cp949": "x-windows-949",
    "euc_jp": "EUC-JP",
    "ascii": "UTF-8",
    "utf_8": "UTF-8",
}

# Encodings that the user can select, as Spark (Java) names, with the Python codec for the sample.
ALLOWED_ENCODINGS = {
    "UTF-8": "utf-8",
    "UTF-16": "utf-16",
    "UTF-16LE": "utf-16-le",
    "UTF-16BE": "utf-16-be",
    "ISO-8859-1": "latin_1",
    "ISO-8859-15": "iso8859_15",
    "windows-1250": "cp1250",
    "windows-1251": "cp1251",
    "windows-1252": "cp1252",
    "x-windows-874": "cp874",
    "GB18030": "gb18030",
    "Big5": "big5",
    "Big5-HKSCS": "big5hkscs",
    "Shift_JIS": "shift_jis",
    "windows-31j": "cp932",
    "EUC-KR": "euc_kr",
    "x-windows-949": "cp949",
    "EUC-JP": "euc_jp",
}

_NUMBER = re.compile(r"^[+-]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?$|^[+-]?\.\d+$")
_DATE = re.compile(r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}([ T].*)?$")
_SLASH_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_LEADING_ZERO = re.compile(r"^0\d+$")
_DIGITS = re.compile(r"^\d+$")
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_ .\-/()#%]*$")
_BAD_COLUMN_CHARS = re.compile(r"[ ,;{}()\n\t=]")
_TAG_NAME = re.compile(r"(/?)([A-Za-z_][\w.\-:]{0,99})(?![\w.\-:])")
MAX_TAG = 4096


@dataclass
class Encoding:
    name: str  # Spark (Java) charset name
    python: str  # Python codec name
    bom: bool = False
    certain: bool = True
    supported: bool = True  # False when the app found no encoding that Spark and the app both know


@dataclass
class TextShape:
    """What the app found in the text sample of one file."""

    structure: str  # json_lines, json, xml, delimited, fixed_width, unknown
    delimiter: str | None = None
    header: bool = False
    header_certain: bool = True
    multiline: bool = False
    columns: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    field_count: int = 0
    row_tag: str | None = None
    line_length: int = 0
    # All field names, also nested ones (JSON). Delta needs column mapping when one has a special character.
    all_names: list[str] = field(default_factory=list)


def detect_encoding(data: bytes) -> Encoding:
    """Find the encoding of the sample."""
    if data.startswith(codecs.BOM_UTF8):
        return Encoding("UTF-8", "utf-8-sig", bom=True, certain=False)
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        return Encoding("UTF-16", "utf-16", bom=True, certain=False)
    try:
        codecs.getincrementaldecoder("utf-8")().decode(data, final=False)
        return Encoding("UTF-8", "utf-8")
    except UnicodeDecodeError:
        pass
    if _western(data):
        return Encoding("windows-1252", "cp1252", certain=False)
    best = from_bytes(data[:65536]).best()
    python_name = best.encoding if best else "cp1252"
    java = _JAVA_CHARSETS.get(python_name)
    if java is None or java not in ALLOWED_ENCODINGS:
        return Encoding("windows-1252", "cp1252", certain=False, supported=False)
    return Encoding(java, python_name, certain=False)


def _western(data: bytes) -> bool:
    """True when the bytes decode as windows-1252 to Western European letters and signs only."""
    try:
        decoded = data[:65536].decode("cp1252")
    except UnicodeDecodeError:
        return False
    extra = {ch for ch in decoded if ord(ch) > 127}
    return bool(extra) and all(0xC0 <= ord(ch) <= 0xFF or ch in "£€°±·–—‘’“”…" for ch in extra)


def decode(data: bytes, encoding: Encoding) -> str:
    """Decode the sample. Bytes at the end of a cut sample are dropped."""
    decoder = codecs.getincrementaldecoder(encoding.python)(errors="replace")
    return decoder.decode(data, final=False)


def complete_lines(text: str, complete: bool) -> list[str]:
    """Return the lines of the sample. Drop the last line if the sample was cut."""
    lines = text.splitlines()
    if not complete and lines and not text.endswith(("\n", "\r")):
        lines = lines[:-1]
    while lines and not lines[-1].strip():
        lines.pop()
    return lines[:MAX_LINES]


def is_number(value: str) -> bool:
    return bool(_NUMBER.match(value.strip()))


def is_date(value: str) -> bool:
    return bool(_DATE.match(value.strip()))


def _json_lines(lines: list[str]) -> bool:
    non_empty = [line for line in lines if line.strip()]
    if not non_empty:
        return False
    for line in non_empty[:200]:
        try:
            if not isinstance(json.loads(line), dict):
                return False
        except (ValueError, RecursionError):
            return False
    return True


def _tags(text: str):
    """Yield (closing, name, self_closing) for each XML tag. Linear: each '<' looks at most MAX_TAG characters."""
    pos = 0
    while True:
        start = text.find("<", pos)
        if start < 0:
            return
        end = text.find(">", start + 1, start + 1 + MAX_TAG)
        if end < 0:
            return
        body = text[start + 1 : end]
        pos = end + 1
        if body[:1] in ("?", "!"):
            continue
        match = _TAG_NAME.match(body)
        if match:
            yield bool(match.group(1)), match.group(2), body.endswith("/")


def _row_tag(text: str) -> str | None:
    depth = 0
    counts: Counter[str] = Counter()
    order: list[str] = []
    for closing, name, self_closing in _tags(text):
        if closing:
            depth -= 1
            continue
        depth += 1
        if depth == 2:
            if name not in counts:
                order.append(name)
            counts[name] += 1
        if self_closing:
            depth -= 1
    if not counts:
        return None
    top = max(counts.values())
    return next(name for name in order if counts[name] == top)


def _json_table(objects: list[dict]) -> tuple[list[str], list[list[str]]]:
    columns: list[str] = []
    for item in objects[:200]:
        for key in item:
            if key not in columns:
                columns.append(key)
    rows = [[_cell(item.get(c)) for c in columns] for item in objects[:5]]
    return columns, rows


def json_names(objects: list, limit: int = 5000) -> list[str]:
    """All keys of the sample objects, also the keys of nested objects."""
    names: list[str] = []
    seen: set[str] = set()
    stack = [(o, 0) for o in objects[:200]]
    while stack and len(names) < limit:
        value, depth = stack.pop()
        if depth > 20:
            continue
        if isinstance(value, dict):
            for key, child in value.items():
                if key not in seen:
                    seen.add(key)
                    names.append(key)
                stack.append((child, depth + 1))
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value[:50])
    return names


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


_XML_ATTRIBUTE = re.compile(r"""([A-Za-z_][\w.:-]*)\s*=\s*(?:"[^"]*"|'[^']*')""")


def _xml_attributes(text: str, row_tag: str) -> list[str]:
    """The attributes of the first row element as Spark names them: _<name>. Namespace declarations are left out."""
    match = re.search("<" + re.escape(row_tag) + r"(\s[^<>]{0," + str(MAX_TAG) + r"})?/?>", text)
    names: list[str] = []
    for name in _XML_ATTRIBUTE.findall(match.group(1) or "") if match else []:
        if name == "xmlns" or name.startswith("xmlns:"):
            continue
        column = "_" + name.rsplit(":", 1)[-1]
        if column not in names:
            names.append(column)
    return names


def _xml_columns(text: str, row_tag: str | None) -> list[str]:
    """The attributes (as _<name>) and the child element names of the first row element."""
    if not row_tag:
        return []
    columns: list[str] = _xml_attributes(text, row_tag)
    inside = 0
    for closing, name, self_closing in _tags(text):
        if not inside:
            if name == row_tag and not closing and not self_closing:
                inside = 1
            continue
        if closing:
            inside -= 1
            if inside == 0:
                break
            continue
        if inside == 1 and name not in columns:
            columns.append(name)
        if not self_closing:
            inside += 1
    return columns


def _records(text: str, delimiter: str) -> list[list[str]]:
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    records = []
    try:
        for record in reader:
            if record:
                records.append(record)
            if len(records) >= MAX_LINES:
                break
    except csv.Error:
        return []
    return records


def _best_delimiter(text: str) -> tuple[str | None, list[list[str]], int]:
    best: tuple[float, int, str | None, list[list[str]]] = (0.0, 0, None, [])
    for delimiter in DELIMITERS:
        records = _records(text, delimiter)
        if len(records) < 2:
            continue
        # The last record can be a trailer line, so it does not count.
        body = records[:-1] if len(records) >= 3 else records
        counts = Counter(len(r) for r in body)
        mode, hits = counts.most_common(1)[0]
        if mode < 2:
            continue
        consistency = hits / len(body)
        if consistency >= MIN_CONSISTENCY and (consistency, mode) > best[:2]:
            best = (consistency, mode, delimiter, records)
    return best[2], best[3], best[1]


def header_guess(records: list[list[str]], width: int) -> tuple[bool, bool]:
    """Return (header, certain) for the first record.

    A first line without numbers or dates, above lines with numbers or dates, is a header.
    """
    first = [value.strip() for value in records[0]]
    body = [r for r in records[1:] if len(r) == width]
    typed_first = sum(1 for v in first if is_number(v) or is_date(v))
    typed_body = any(is_number(v) or is_date(v) for row in body for v in row)
    unique = len(set(first)) == len(first) and all(first)
    if typed_first == 0:
        return True, typed_body and unique
    if typed_first == len(first):
        return False, True
    return typed_first * 2 < len(first), False


def analyse(text: str, complete: bool) -> TextShape:
    """Find the structure of a decoded text sample."""
    stripped = text.lstrip("﻿ \t\r\n")
    lines = complete_lines(stripped, complete)
    if not lines:
        return TextShape("unknown")
    if _json_lines(lines):
        objects = [json.loads(line) for line in lines[:200] if line.strip()]
        columns, rows = _json_table(objects)
        return TextShape("json_lines", columns=columns, rows=rows, all_names=json_names(objects))
    if stripped.startswith(("[", "{")):
        columns, rows = [], []
        if complete:
            try:
                document = json.loads(stripped)
            except (ValueError, RecursionError):
                document = None
            objects = document if isinstance(document, list) else [document] if isinstance(document, dict) else []
            columns, rows = _json_table([o for o in objects if isinstance(o, dict)])
            names = json_names([o for o in objects if isinstance(o, dict)])
        else:
            names = []
        return TextShape("json", multiline=True, columns=columns, rows=rows, all_names=names)
    if stripped.startswith("<"):
        row_tag = _row_tag(stripped)
        return TextShape("xml", row_tag=row_tag, columns=_xml_columns(stripped, row_tag))
    body = "\n".join(lines) + "\n"
    delimiter, records, width = _best_delimiter(body)
    if delimiter:
        header, certain = header_guess(records, width)
        multiline = any("\n" in v or "\r" in v for r in records for v in r)
        if header:
            # Spark keeps the header text as it is, also spaces at the start or the end.
            columns = list(records[0])
            rows = records[1:]
        else:
            columns = [f"_c{i}" for i in range(width)]
            rows = records
        return TextShape(
            "delimited",
            delimiter=delimiter,
            header=header,
            header_certain=certain,
            multiline=multiline,
            columns=columns,
            rows=[r for r in rows if len(r) == width][:200],
            field_count=width,
        )
    lengths = Counter(len(line) for line in lines)
    length, hits = lengths.most_common(1)[0]
    if len(lines) >= 3 and hits / len(lines) >= MIN_CONSISTENCY and length > 0:
        return TextShape("fixed_width", line_length=length, rows=[[line] for line in lines[:5]], columns=["value"])
    return TextShape("unknown")


def last_line_fields(tail_text: str, delimiter: str) -> int | None:
    """Return the field count of the last complete line of a file tail."""
    lines = [line for line in tail_text.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    records = _records(lines[-1] + "\n", delimiter)
    return len(records[0]) if records else None


def leading_zero_columns(columns: list[str], rows: list[list[str]]) -> list[str]:
    """Columns where all values are digits and at least one starts with 0."""
    found = []
    for index, name in enumerate(columns):
        values = [r[index].strip() for r in rows if index < len(r) and r[index].strip()]
        if values and all(_DIGITS.match(v) for v in values) and any(_LEADING_ZERO.match(v) for v in values):
            found.append(name)
    return found


def slash_date_columns(columns: list[str], rows: list[list[str]]) -> tuple[list[str], str | None]:
    """Columns with dd/MM/yyyy or MM/dd/yyyy dates, and the format to use."""
    found = []
    day_first = month_first = False
    for index, name in enumerate(columns):
        values = [r[index].strip() for r in rows if index < len(r) and r[index].strip()]
        matches = [_SLASH_DATE.match(v) for v in values]
        if not values or not all(matches):
            continue
        found.append(name)
        for match in matches:
            first, second = int(match.group(1)), int(match.group(2))
            day_first |= first > 12
            month_first |= second > 12
    if not found:
        return [], None
    return found, ("MM/dd/yyyy" if month_first and not day_first else "dd/MM/yyyy")


def bad_column_names(columns: list[str]) -> bool:
    return any(_BAD_COLUMN_CHARS.search(c) for c in columns)


def parse_sample(
    data: bytes, encoding: str, delimiter: str | None, header: bool, max_rows: int = 5
) -> tuple[list[str], list[list[str]]]:
    """Read the sample again with the options from the Map screen. ``encoding`` is a Spark name."""
    python_encoding = ALLOWED_ENCODINGS.get(encoding, "utf-8")
    decoder = codecs.getincrementaldecoder(python_encoding)(errors="replace")
    text = decoder.decode(data, final=False).lstrip("﻿")
    lines = complete_lines(text, complete=False)
    if not delimiter:
        return ["value"], [[line] for line in lines[:max_rows]]
    records = _records("\n".join(lines) + "\n", delimiter)
    if not records:
        return [], []
    if header:
        return list(records[0]), records[1 : max_rows + 1]
    width = max(len(r) for r in records)
    return [f"_c{i}" for i in range(width)], records[:max_rows]
