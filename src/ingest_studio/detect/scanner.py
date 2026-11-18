"""Scan a landing folder and make the list of datasets (spec/02-detection.md).

The scan is deterministic: the same files always give the same result.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from ..plan.naming import clean_name, extension_of, family_split, unique_names
from ..storage import FileEntry, Storage, TooManyEntries
from . import globs, kinds, text
from .columnar import (
    ExcelTooLarge,
    avro_columns,
    avro_names,
    excel_sheet_names,
    excel_sheets,
    parquet_columns,
    parquet_names,
)
from .model import Dataset, InventoryItem, Reason, ScanResult

HEAD_BYTES = 256 * 1024
BZIP2_HEAD_BYTES = 2 * 1024 * 1024
TAIL_BYTES = 64 * 1024
MAX_FILES = 200_000
MAX_DEPTH = 12
MAX_DATASETS = 5000
MAX_SECONDS = 1800
MAX_RAW_BYTES = 64 * 1024 * 1024
MAX_COLUMNS = 5000
MAX_COLUMN_NAME = 1024
MAX_CELL = 1000
MAX_FOLDERS = 200_000
MAX_UNREAD = 50_000
MAX_SAMPLE_BYTES = 32 * 1024 * 1024
TOO_LARGE = "This folder is too large for one scan. Choose a smaller folder."
TOO_SLOW = "The scan did not finish in 30 minutes. Choose a smaller folder."
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_VALID_SHEET = re.compile(r"^[^\x00-\x1f\x7f]{1,100}$")
_CELL_LIKE = re.compile(r"^(?:[A-Za-z]{1,3}[0-9]{1,7}|[Rr][0-9]*[Cc][0-9]*)$")
WHOLE_SHEET = "A1:XFD1048576"
_SIMPLE_SHEET = re.compile(r"^[A-Za-z0-9_]{1,100}$")
PARTITION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=[^/]*$")


class TooManyFiles(Exception):
    """The folder has more files, levels or datasets than one scan allows, or the scan takes too long."""

    def __init__(self, message: str = TOO_LARGE) -> None:
        super().__init__(message)


@dataclass
class _Probe:
    """What the app found in one sampled file."""

    entry: FileEntry
    kind: str
    compression: str | None
    data: bytes


_INVENTORY = {
    kinds.ORC: ("ORC", "ORC is not supported in this version", "block"),
    kinds.ARCHIVE: ("archive", "Archives are not unpacked", "skip"),
    kinds.PDF: ("PDF", "Not a table", "skip"),
    kinds.IMAGE: ("image", "Not a table", "skip"),
    kinds.BINARY: ("binary", "Unknown file type", "skip"),
    kinds.EMPTY: ("empty", "Empty files", "skip"),
    kinds.BAD_COMPRESSION: (
        "compressed",
        "Compressed file without a .gz or .bz2 name. Spark cannot read it. Rename the file.",
        "block",
    ),
    "unknown_text": ("text", "The structure is not known", "skip"),
    "delta": (
        "_delta_log",
        "Delta table folder. Register it as a table. sdp-meta reads Delta tables by name.",
        "block",
    ),
    "nested": (
        "files and folders",
        "This folder has data files and sub-folders. Auto Loader also reads the sub-folders. "
        "Move these files into their own folder.",
        "block",
    ),
    "no_filter": (
        "file names",
        "The file names of this table also match other files in the folder. Put the files in their own folder.",
        "block",
    ),
    "mixed": (
        "mixed files",
        "The sampled files of this table are not all of the same kind or compression. Check the files.",
        "block",
    ),
    "utf16_json_lines": (
        "UTF-16 JSON Lines",
        "UTF-16 JSON Lines file. Spark cannot read it line by line. Convert the file to UTF-8.",
        "block",
    ),
    "same_id": (
        "file names",
        "Two tables of this folder have the same family and extension. Put the files in their own folders.",
        "block",
    ),
    "glob_folder": (
        "folder name",
        "The folder name has * ? [ ] { }. Auto Loader reads these as a pattern. Rename the folder.",
        "block",
    ),
    "wide": (
        "columns",
        "The table has more than 5,000 columns or a column name longer than 1,024 characters. "
        "The app does not load it.",
        "block",
    ),
    "fixed_width_encoding": (
        "fixed width",
        "Fixed width file that is not UTF-8. The text format reads UTF-8 only. Convert the file to UTF-8.",
        "block",
    ),
}


def hidden(name: str) -> bool:
    """Spark and Auto Loader do not read names that start with '_' or '.', except partition folders."""
    return name.startswith((".", "_")) and "=" not in name


def _rel(root: str, path: str) -> str:
    rel = path[len(root.rstrip("/")) :].strip("/")
    return rel + "/" if rel else ""


def base_extension(name: str) -> str:
    """The extension without the compression, in lower case. For example .csv for a.CSV.gz."""
    extension = extension_of(name)
    for suffix in (".gz", ".bz2"):
        if extension.endswith(suffix) and extension != suffix:
            return extension[: -len(suffix)]
    return extension


def dataset_key(folder: str, family: str, fmt: str, sheet: str | None, extension: str) -> str:
    """The stable id of a dataset. It does not depend on the file name filter or on compression."""
    key = f"{folder}|{family}|{fmt}|{sheet or ''}|{extension}".encode()
    return hashlib.sha256(key).hexdigest()[:12]


class Scanner:
    """Scan one landing folder."""

    def __init__(
        self,
        storage: Storage,
        root: str,
        max_files: int = MAX_FILES,
        max_depth: int = MAX_DEPTH,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        self.storage = storage
        self.root = root.rstrip("/")
        self.max_files = max_files
        self.max_depth = max_depth
        self.progress = progress or (lambda _count: None)
        self.result = ScanResult(root=self.root + "/")
        self._listed = 0
        self._raw: dict[str, bytes] = {}
        self._raw_bytes = 0
        self._sample_bytes = 0
        self._deadline = time.monotonic() + MAX_SECONDS

    # Listing --------------------------------------------------------------

    def _list(self, path: str) -> list[FileEntry]:
        try:
            entries = self.storage.list_dir(path)
        except TooManyEntries as error:
            raise TooManyFiles() from error
        self._listed += sum(1 for e in entries if not e.is_dir)
        if self._listed > self.max_files:
            raise TooManyFiles()
        if time.monotonic() > self._deadline:
            raise TooManyFiles(TOO_SLOW)
        self.progress(self._listed)
        return entries

    def _partition_files(self, folder: str, depth: int, extra: list[str]) -> list[FileEntry]:
        """The files of a partition folder. Other sub-folders go to ``extra``, because Auto Loader reads them too."""
        if depth > self.max_depth:
            raise TooManyFiles()
        files: list[FileEntry] = []
        for entry in self._list(folder):
            if entry.is_dir and PARTITION.match(entry.name):
                files.extend(self._partition_files(entry.path, depth + 1, extra))
            elif entry.is_dir and not hidden(entry.name):
                extra.append(entry.path)
            elif not entry.is_dir and not hidden(entry.name):
                files.append(entry)
        return files

    def _walk(self, folder: str, depth: int) -> None:
        if depth > self.max_depth:
            raise TooManyFiles()
        entries = self._list(folder)
        if any(e.is_dir and e.name == "_delta_log" for e in entries):
            self._inventory(folder, "delta", [], example="_delta_log")
            return
        if any(ch in _rel(self.root, folder) for ch in "*?[]{}"):
            # Auto Loader reads these characters in a source path as a pattern, so the files do not load.
            files = [e for e in entries if not e.is_dir and not hidden(e.name)]
            if files:
                self._inventory(folder, "glob_folder", files)
            for entry in entries:
                if entry.is_dir and not hidden(entry.name):
                    self._walk(entry.path, depth + 1)
            return
        self.result.folders.append(_rel(self.root, folder))
        if len(self.result.folders) > MAX_FOLDERS:
            raise TooManyFiles()
        files = [e for e in entries if not e.is_dir and not hidden(e.name)]
        partitioned = False
        children = []
        extra: list[str] = []
        for entry in entries:
            if not entry.is_dir or hidden(entry.name):
                continue
            if PARTITION.match(entry.name):
                partitioned = True
                files.extend(self._partition_files(entry.path, depth + 1, extra))
            else:
                children.append(entry)
        if files:
            self._folder(folder, files, partitioned, nested=bool(children) or bool(extra))
        for child in children:
            self._walk(child.path, depth + 1)

    # Probing -------------------------------------------------------------

    def _probe(self, entry: FileEntry) -> _Probe:
        if time.monotonic() > self._deadline:
            raise TooManyFiles(TOO_SLOW)
        if entry.size == 0:
            return _Probe(entry, kinds.EMPTY, None, b"")
        head = self.storage.read_range(entry.path, 0, HEAD_BYTES)
        if kinds.compression_of(entry.name, head) == "bzip2" and entry.size > HEAD_BYTES:
            head = self.storage.read_range(entry.path, 0, BZIP2_HEAD_BYTES)
        kind, compression, data = kinds.kind_of(entry.name, head, entry.size)
        return _Probe(entry, kind, compression, data)

    @staticmethod
    def _samples(files: list[FileEntry]) -> list[FileEntry]:
        non_empty = [f for f in files if f.size > 0]
        if not non_empty:
            return files[:1]
        ordered = sorted(non_empty, key=lambda f: f.path)
        picks = [ordered[0], ordered[-1], max(ordered, key=lambda f: (f.size, f.path))]
        unique: list[FileEntry] = []
        for pick in picks:
            if pick not in unique:
                unique.append(pick)
        return unique

    # Folder rules ----------------------------------------------------------

    def _folder(self, folder: str, files: list[FileEntry], partitioned: bool, nested: bool) -> None:
        groups: dict[tuple[str, str], list[FileEntry]] = {}
        for entry in sorted(files, key=lambda f: f.path):
            # A partitioned folder is one table: Spark reads all its files.
            family = "" if partitioned else family_split(entry.name)[1]
            groups.setdefault((family, extension_of(entry.name)), []).append(entry)

        found: list[Dataset] = []
        other: dict[str, list[FileEntry]] = {}
        for (family, _ext), members in groups.items():
            probes = [self._probe(f) for f in self._samples(members)]
            usable = [p for p in probes if p.kind != kinds.EMPTY] or probes
            kind = usable[0].kind
            if len({(p.kind, p.compression) for p in usable}) > 1:
                other.setdefault("mixed", []).extend(members)
            elif kind in kinds.TABLE_KINDS and nested:
                other.setdefault("nested", []).extend(members)
            elif kind in kinds.TABLE_KINDS:
                # Make the datasets of this group now, so the sampled bytes are released at once.
                info = {"kind": kind, "compression": usable[0].compression}
                for dataset in self._datasets(folder, family, info, members, usable, partitioned, other):
                    self._limit_samples(dataset)
                    found.append(dataset)
            else:
                other.setdefault(kind, []).extend(members)
            del probes, usable

        datasets: list[Dataset] = found
        self._merge_families(datasets)
        for dataset in list(datasets):
            # Very wide tables are not loaded. The stored plan allows at most these sizes.
            if len(dataset.columns) > MAX_COLUMNS or any(len(c) > MAX_COLUMN_NAME for c in dataset.columns):
                other.setdefault("wide", []).extend(dataset._members)  # type: ignore[attr-defined]
                datasets.remove(dataset)
        names = [f.name for f in files]
        accepted = [d for d in datasets if self._set_glob(d, names)]
        for dataset in datasets:
            if dataset not in accepted:
                other.setdefault("no_filter", []).extend(dataset._members)  # type: ignore[attr-defined]
        ids = [d.id for d in accepted]
        for dataset in accepted:
            if ids.count(dataset.id) > 1:
                other.setdefault("same_id", []).extend(dataset._members)  # type: ignore[attr-defined]
            else:
                self.result.datasets.append(dataset)
        if len(self.result.datasets) > MAX_DATASETS:
            raise TooManyFiles()
        for kind, members in sorted(other.items()):
            unique = {m.path: m for m in members}
            self._inventory(folder, kind, sorted(unique.values(), key=lambda m: m.path))

    def _limit_samples(self, dataset: Dataset) -> None:
        """Keep at most 5 short sample rows for each dataset, and at most MAX_SAMPLE_BYTES for the scan."""
        if hasattr(dataset, "_all_rows"):
            del dataset._all_rows  # type: ignore[attr-defined]
        rows = [[str(v)[:MAX_CELL] for v in row[:MAX_COLUMNS]] for row in dataset.sample_rows[:5]]
        size = sum(len(v) for row in rows for v in row) + sum(len(c) for c in dataset.columns)
        if self._sample_bytes + size > MAX_SAMPLE_BYTES:
            rows = []
            dataset.notes.append("Sample rows are not kept, because the scan has too many sample values.")
        self._sample_bytes += sum(len(v) for row in rows for v in row) + sum(len(c) for c in dataset.columns)
        dataset.sample_rows = rows

    def _inventory(self, folder: str, kind: str, members: list[FileEntry], example: str = "") -> None:
        chip, message, severity = _INVENTORY[kind]
        room = MAX_UNREAD - len(self.result.unread)
        self.result.unread.extend(
            m.path[len(self.root) :].lstrip("/") for m in members[: max(room, 0)] if not _CONTROL.search(m.path)
        )
        self.result.inventory.append(
            InventoryItem(
                folder=folder.rstrip("/") + "/",
                rel_folder=_rel(self.root, folder),
                kind=kind,
                chip=chip,
                message=message,
                severity=severity,
                file_count=len(members),
                total_size=sum(m.size for m in members),
                example=example or (members[0].name if members else ""),
            )
        )

    def _new_dataset(self, folder: str, family: str, fmt: str, members: list[FileEntry], partitioned: bool) -> Dataset:
        dataset = Dataset(
            id="",
            folder=folder.rstrip("/") + "/",
            rel_folder=_rel(self.root, folder),
            format=fmt,
            family=family,
            file_count=len(members),
            total_size=sum(m.size for m in members),
            partitioned=partitioned,
            sample_file=members[0].path if members else None,
        )
        dataset._members = list(members)  # type: ignore[attr-defined]
        dataset._extension = base_extension(members[0].name) if members else ""  # type: ignore[attr-defined]
        return dataset

    def _datasets(self, folder, family, info, members, probes, partitioned, other) -> list[Dataset]:
        kind = info["kind"]
        first = probes[0]
        if kind == kinds.PARQUET:
            dataset = self._new_dataset(folder, family, "parquet", members, partitioned)
            dataset.chips = ["Parquet"]
            try:
                dataset.columns, dataset.sample_rows = parquet_columns(self.storage, first.entry.path, first.entry.size)
                dataset._all_names = parquet_names(self.storage, first.entry.path, first.entry.size)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 - a damaged footer must not stop the scan
                dataset.reasons.append(Reason("footer", "The Parquet footer cannot be read. Check the files."))
                dataset._all_names = None  # type: ignore[attr-defined]
            self._column_rules(dataset)
            return [dataset]
        if kind == kinds.AVRO:
            dataset = self._new_dataset(folder, family, "avro", members, partitioned)
            dataset.chips = ["Avro"]
            dataset.columns = avro_columns(first.data)
            dataset._all_names = avro_names(first.data) or None  # type: ignore[attr-defined]
            dataset.notes.append("Sample rows are not shown for Avro.")
            self._column_rules(dataset)
            return [dataset]
        if kind == kinds.XLS:
            dataset = self._new_dataset(folder, family, "excel", members, partitioned)
            dataset.chips = ["Excel", "xls"]
            dataset.options = {"headerRows": "1", "cloudFiles.schemaEvolutionMode": "none"}
            dataset.reasons.append(Reason("xls_sheets", "Sheet names are not read. The first sheet loads."))
            return [dataset]
        if kind == kinds.XLSX:
            return self._excel(folder, family, members, probes, partitioned)
        return self._text(folder, family, info, members, probes, partitioned, other)

    def _excel(self, folder, family, members, probes, partitioned) -> list[Dataset]:
        reason = None
        try:
            sheets = excel_sheets(self.storage, probes[0].entry.path, probes[0].entry.size)
        except ExcelTooLarge as error:
            sheets, reason = error.sheets, str(error)
        except Exception:  # noqa: BLE001 - a damaged workbook must not stop the scan
            sheets = []
        if not sheets:
            dataset = self._new_dataset(folder, family, "excel", members, partitioned)
            dataset.chips = ["Excel"]
            dataset.options = {"headerRows": "1", "cloudFiles.schemaEvolutionMode": "none"}
            dataset.reasons.append(Reason("xlsx_sheets", "The sheets cannot be read. The first sheet loads."))
            return [dataset]
        bad_names = [sh for sh in sheets if not _VALID_SHEET.match(sh.name)]
        sheets = [sh for sh in sheets if sh not in bad_names]
        if not sheets:
            dataset = self._new_dataset(folder, family, "excel", members, partitioned)
            dataset.chips = ["Excel"]
            dataset.options = {"headerRows": "1", "cloudFiles.schemaEvolutionMode": "none"}
            dataset.reasons.append(Reason("xlsx_sheets", "The sheets cannot be read. The first sheet loads."))
            return [dataset]
        # The other sampled workbooks must have the same sheets. Spark stops when a sheet is missing.
        other_names: list[set[str]] = []
        for probe in probes[1:]:
            try:
                other_names.append(set(excel_sheet_names(self.storage, probe.entry.path, probe.entry.size)))
            except Exception:  # noqa: BLE001 - a damaged workbook must not stop the scan
                other_names.append(set())
        result = []
        for sheet in sheets:
            dataset = self._new_dataset(folder, family, "excel", members, partitioned)
            dataset.sheet = sheet.name
            dataset.chips = ["Excel", f"sheet {sheet.name}"]
            if _SIMPLE_SHEET.match(sheet.name) and not _CELL_LIKE.match(sheet.name):
                address = sheet.name
            else:
                # A start cell alone is not a valid address, and a name such as Q1 is also a cell.
                # So the address is the whole sheet as a range.
                address = "'" + sheet.name.replace("'", "''") + "'!" + WHOLE_SHEET
                dataset.reasons.append(
                    Reason(
                        "sheet_name",
                        "The sheet name has spaces or special characters, or looks like a cell. Check the first load.",
                    )
                )
            if any(sheet.name not in names for names in other_names):
                dataset.reasons.append(
                    Reason("sheets_differ", "Some workbooks do not have this sheet. The load can stop on them.")
                )
            dataset.options = {"headerRows": "1", "dataAddress": address, "cloudFiles.schemaEvolutionMode": "none"}
            dataset.columns = sheet.columns
            dataset.sample_rows = sheet.rows
            if bad_names:
                dataset.reasons.append(
                    Reason("sheet_names", "Some sheet names are not valid. The app does not load those sheets.")
                )
            if reason:
                dataset.reasons.append(Reason("excel_large", reason))
                dataset._all_names = None  # type: ignore[attr-defined]
            elif sheet.columns:
                width = len(sheet.columns)
                header, certain = text.header_guess([sheet.columns, *sheet.rows], width)
                dataset.header_certain = header and certain
                if not dataset.header_certain:
                    dataset.reasons.append(
                        Reason(
                            "header",
                            "Spark uses the first row as column names. Confirm that the first row is a header.",
                        )
                    )
            self._column_rules(dataset)
            result.append(dataset)
        return result

    def _text(self, folder, family, info, members, probes, partitioned, other) -> list[Dataset]:
        first = probes[0]
        encoding = text.detect_encoding(first.data)
        complete = first.compression is None and first.entry.size <= HEAD_BYTES
        shape = text.analyse(text.decode(first.data, encoding), complete)
        if shape.structure == "unknown":
            other.setdefault("unknown_text", []).extend(members)
            return []
        if shape.structure == "fixed_width" and encoding.name != "UTF-8":
            other.setdefault("fixed_width_encoding", []).extend(members)
            return []
        if shape.structure == "json_lines" and encoding.name.startswith("UTF-16"):
            other.setdefault("utf16_json_lines", []).extend(members)
            return []
        compression = info["compression"]
        fmt = {"json_lines": "json", "json": "json", "xml": "xml", "delimited": "csv", "fixed_width": "text"}[
            shape.structure
        ]
        dataset = self._new_dataset(folder, family, fmt, members, partitioned)
        dataset.compression = compression
        dataset.encoding = encoding.name
        dataset.sample_file = first.entry.path
        if self._raw_bytes + len(first.data) <= MAX_RAW_BYTES:
            self._raw[first.entry.path] = first.data
            self._raw_bytes += len(first.data)
        dataset._python_encoding = encoding.python  # type: ignore[attr-defined]
        dataset.header_certain = shape.header_certain if shape.structure == "delimited" else True
        chips: list[str] = []
        options: dict[str, str] = {}
        if encoding.name != "UTF-8":
            options["encoding"] = encoding.name
        if encoding.name == "UTF-16":
            dataset.reasons.append(Reason("utf16", "UTF-16 file. Check the sample rows."))
            if fmt == "csv":
                options["multiLine"] = "true"
        elif encoding.bom:
            dataset.reasons.append(
                Reason(
                    "bom", "UTF-8 file with a byte order mark. The first column name can start with a hidden character."
                )
            )
        elif not encoding.supported:
            dataset.reasons.append(
                Reason(
                    "encoding",
                    "The encoding is not UTF-8 and the app cannot find it. The app uses windows-1252. "
                    "Check the sample rows, and select the correct encoding.",
                )
            )
        elif not encoding.certain:
            dataset.reasons.append(
                Reason("encoding", f"The encoding is not UTF-8. The app found {encoding.name}. Check the sample rows.")
            )

        if shape.structure in ("json_lines", "json", "xml"):
            dataset.columns = shape.columns
            dataset.sample_rows = shape.rows[:5]
            dataset._all_names = shape.all_names or (None if shape.structure == "json" else [])  # type: ignore[attr-defined]
        if shape.structure == "json_lines":
            chips = ["JSON Lines"]
        elif shape.structure == "json":
            chips = ["JSON"]
            options["multiLine"] = "true"
        elif shape.structure == "xml":
            chips = ["XML"]
            if shape.row_tag:
                options["rowTag"] = shape.row_tag
                chips.append(f"row {shape.row_tag}")
            dataset.reasons.append(Reason("row_tag", "Confirm the row element."))
        elif shape.structure == "fixed_width":
            chips = ["fixed width"]
            dataset.columns = ["value"]
            dataset.sample_rows = shape.rows
            dataset.reasons.append(Reason("fixed_width", "Fixed width file. It loads as one text column."))
        else:
            chips = ["CSV", text.DELIMITERS[shape.delimiter or ","], "header" if shape.header else "no header"]
            options["sep"] = shape.delimiter or ","
            options["header"] = "true" if shape.header else "false"
            # Spark uses a backslash as the escape by default. Files from most tools double the quote.
            options["escape"] = '"'
            if '\\"' in text.decode(first.data, encoding):
                dataset.reasons.append(
                    Reason(
                        "escape",
                        'The files have \\" in the text. The app reads "" as a quote in a quoted field. '
                        "Check the sample rows.",
                    )
                )
            if shape.multiline:
                options["multiLine"] = "true"
            dataset.columns = shape.columns
            dataset.sample_rows = shape.rows[:5]
            dataset._all_rows = shape.rows  # type: ignore[attr-defined]
            if not shape.header_certain:
                if shape.header:
                    dataset.reasons.append(Reason("header", "Confirm that the first line is a header."))
                else:
                    dataset.reasons.append(
                        Reason("no_header", "No header found. The columns load as _c0, _c1 and so on.")
                    )
            elif not shape.header:
                dataset.notes.append("No header row. The columns load as _c0, _c1 and so on.")
            self._trailer(dataset, members, shape)
            self._header_drift(dataset, probes[1:], encoding, shape)
        self._column_rules(dataset)
        if encoding.name != "UTF-8":
            chips.append(encoding.name)
        elif fmt == "csv":
            chips.append("UTF-8")
        if compression:
            chips.append(compression)
        if partitioned:
            chips.append("partitions")
        dataset.chips = chips
        dataset.options = options
        if compression and members and max(m.size for m in members) > 1024**3:
            dataset.notes.append("A compressed file is larger than 1 GB. Spark reads it with one task.")
        return [dataset]

    def _trailer(self, dataset: Dataset, members: list[FileEntry], shape: text.TextShape) -> None:
        last = max(members, key=lambda m: m.path)
        if dataset.compression or last.size == 0 or not shape.delimiter:
            return
        start = max(0, last.size - TAIL_BYTES)
        tail = self.storage.read_range(last.path, start, TAIL_BYTES)
        python_encoding = getattr(dataset, "_python_encoding", "utf-8")
        tail_text = text.decode(tail, text.Encoding(dataset.encoding, python_encoding))
        fields = text.last_line_fields(tail_text, shape.delimiter)
        if fields is not None and fields != shape.field_count:
            dataset.reasons.append(
                Reason(
                    "trailer",
                    "The last line has another number of fields (for example a trailer row). It loads as a bad row. "
                    "To leave it out, set Bad rows to Drop.",
                )
            )

    def _header_drift(
        self, dataset: Dataset, probes: list[_Probe], encoding: text.Encoding, shape: text.TextShape
    ) -> None:
        if not shape.header:
            return
        for probe in probes:
            if probe.kind != kinds.TEXT:
                continue
            other = text.analyse(text.decode(probe.data, encoding), probe.entry.size <= HEAD_BYTES)
            if other.structure == "delimited" and other.header and other.columns != shape.columns:
                dataset.reasons.append(
                    Reason("columns", "The files have different columns. New columns are added to the table.")
                )
                return

    @staticmethod
    def _column_rules(dataset: Dataset) -> None:
        """Column mapping for names that Delta does not allow, and the checks for typed columns.

        The names are the names as Spark sees them, also nested names. When the app cannot read
        all names, it turns column mapping on, because column mapping does no harm.
        """
        names = getattr(dataset, "_all_names", dataset.columns)
        if dataset.format == "text":
            names = []
        if names is None:
            dataset.table_properties["delta.columnMapping.mode"] = "name"
            dataset.notes.append("Column mapping is on, because the app cannot read all column names here.")
        elif text.bad_column_names(list(names) + dataset.columns):
            dataset.table_properties["delta.columnMapping.mode"] = "name"
            dataset.notes.append("Column mapping is on, because some column names have spaces or special characters.")
        if dataset.format in ("csv", "excel"):
            rows = getattr(dataset, "_all_rows", dataset.sample_rows)
            dataset.leading_zero_columns = text.leading_zero_columns(dataset.columns, rows)
            dataset.date_columns, dataset.date_format = text.slash_date_columns(dataset.columns, rows)

    # Grouping helpers ------------------------------------------------------

    @staticmethod
    def _signature(dataset: Dataset) -> tuple:
        return (
            dataset.folder,
            dataset.family,
            getattr(dataset, "_extension", ""),
            dataset.format,
            dataset.sheet,
            tuple(sorted((k, v) for k, v in dataset.options.items())),
            tuple(dataset.columns),
        )

    def _merge_families(self, datasets: list[Dataset]) -> None:
        """Join datasets of one family that differ only by compression."""
        merged: dict[tuple, Dataset] = {}
        for dataset in list(datasets):
            key = self._signature(dataset)
            if key in merged:
                keep = merged[key]
                keep.file_count += dataset.file_count
                keep.total_size += dataset.total_size
                keep._members = keep._members + dataset._members  # type: ignore[attr-defined]
                if dataset.compression and dataset.compression not in keep.chips:
                    keep.chips.append(dataset.compression)
                datasets.remove(dataset)
            else:
                merged[key] = dataset

    def _set_glob(self, dataset: Dataset, all_names: list[str]) -> bool:
        """Every dataset gets a file name filter that matches its own files and no other file."""
        members: list[FileEntry] = dataset._members  # type: ignore[attr-defined]
        own = sorted({m.name for m in members})
        family_lengths = {len(family_split(n)[0]) for n in own} if dataset.family else {0}
        if len(family_lengths) != 1:
            return False
        exts = [extension_of(n, keep_case=True) for n in own]
        others = [n for n in all_names if n not in set(own)]
        glob = globs.build(own, family_lengths.pop(), exts, others)
        if glob is None:
            return False
        dataset.glob = glob
        dataset.options["pathGlobFilter"] = glob
        dataset.id = dataset_key(
            dataset.folder, dataset.family.lower(), dataset.format, dataset.sheet, getattr(dataset, "_extension", "")
        )
        return True

    # Main ------------------------------------------------------------------

    def run(self) -> ScanResult:
        started = time.monotonic()
        try:
            self._walk(self.root, 0)
        except TooManyFiles as error:
            self.result = ScanResult(root=self.root + "/", too_large=True, stop_message=str(error))
            self._raw.clear()
        self.result.file_count = self._listed
        self.result.total_size = sum(d.total_size for d in self.result.datasets) + sum(
            i.total_size for i in self.result.inventory
        )
        self._name_tables()
        self.result.datasets.sort(key=lambda d: (d.rel_folder, d.family, d.sheet or ""))
        self.result.inventory.sort(key=lambda i: (i.rel_folder, i.kind))
        self.result.seconds = time.monotonic() - started
        return self.result

    def _name_tables(self) -> None:
        """A folder with one file family gives the folder name. A folder with more families gives family names."""
        datasets = sorted(self.result.datasets, key=lambda d: (d.rel_folder, d.family, d.sheet or ""))
        families: dict[str, set[str]] = {}
        for dataset in datasets:
            families.setdefault(dataset.folder, set()).add(dataset.family)
        candidates = []
        root_name = self.root.rsplit("/", 1)[-1]
        for dataset in datasets:
            parts = [p for p in dataset.rel_folder.strip("/").split("/") if p]
            folder_name = parts[-1] if parts else root_name
            by_family = bool(dataset.family) and len(families[dataset.folder]) > 1
            base = dataset.family if by_family else folder_name
            if dataset.sheet and clean_name(dataset.sheet) != clean_name(base):
                base = f"{base}_{dataset.sheet}"
            parents = list(reversed(parts if by_family else parts[:-1]))
            candidates.append((base, parents))
        for dataset, name in zip(datasets, unique_names(candidates), strict=True):
            dataset.table = name

    def raw_sample(self, path: str) -> bytes | None:
        return self._raw.get(path)


def table_files(
    storage: Storage, folder: str, glob: str | None, max_depth: int = MAX_DEPTH, max_files: int = MAX_FILES
) -> tuple[list[FileEntry], list[str]]:
    """List the files that one table reads, as Auto Loader reads them.

    Auto Loader reads the folder and all its sub-folders, and uses the file name
    filter on the file names. Return the files and the sub-folders that are not
    partition folders (relative to ``folder``). Such sub-folders are a risk:
    Auto Loader also loads the files in them.
    """
    base = folder.rstrip("/")
    files: list[FileEntry] = []
    extra: list[str] = []
    stack = [(base, 0)]
    seen = 0  # files and folders, so a folder with many other files also stops the listing
    while stack:
        path, depth = stack.pop()
        if depth > max_depth or len(files) > max_files:
            raise TooManyFiles()
        try:
            listing = storage.list_dir(path)
        except FileNotFoundError:
            # A folder that is gone has no files and no sub-folders.
            continue
        except TooManyEntries as error:
            raise TooManyFiles() from error
        seen += len(listing)
        if seen > max_files:
            raise TooManyFiles()
        for entry in listing:
            if hidden(entry.name):
                continue
            if entry.is_dir:
                if not PARTITION.match(entry.name):
                    extra.append(_rel(base, entry.path))
                stack.append((entry.path, depth + 1))
            elif not glob or globs.match(entry.name, glob):
                files.append(entry)
    return sorted(files, key=lambda f: f.path), sorted(extra)


def dataset_files(storage: Storage, folder: str, glob: str | None, max_depth: int = MAX_DEPTH) -> list[FileEntry]:
    """The files that one table reads (refer to ``table_files``)."""
    return table_files(storage, folder, glob, max_depth)[0]


def folders_with_files(storage: Storage, root: str, limit: int = 5000) -> list[str]:
    """Folders below ``root`` that hold files, relative and with a slash at the end.

    Partition folders count as their parent folder.
    """
    found: list[str] = []
    base = root.rstrip("/")
    stack = [base]
    seen = 0
    while stack and seen < limit:
        path = stack.pop()
        seen += 1
        entries = storage.list_dir(path)
        if any(e.is_dir and e.name == "_delta_log" for e in entries):
            found.append(_rel(base, path))
            continue
        has_files = any(not e.is_dir and not hidden(e.name) for e in entries) or any(
            e.is_dir and PARTITION.match(e.name) for e in entries
        )
        if has_files:
            found.append(_rel(base, path))
        stack.extend(
            e.path
            for e in sorted(entries, key=lambda x: x.name, reverse=True)
            if e.is_dir and not PARTITION.match(e.name) and not hidden(e.name)
        )
    return sorted(found)


def scan(storage: Storage, root: str, **kwargs) -> tuple[ScanResult, Scanner]:
    """Scan ``root`` and return the result and the scanner (it keeps the raw samples)."""
    scanner = Scanner(storage, root, **kwargs)
    return scanner.run(), scanner
