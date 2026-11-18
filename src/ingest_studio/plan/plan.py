"""The plan of one ingestion: the tables, the user choices and the checks."""

from __future__ import annotations

import copy
import re
from datetime import UTC, datetime
from zoneinfo import available_timezones

from ..detect import globs
from ..detect.model import ScanResult
from ..detect.scanner import PARTITION
from ..detect.text import ALLOWED_ENCODINGS, DELIMITERS
from .naming import IDENTIFIER, valid_ingestion_name, valid_table_name

FIRST_FLOW_ID = 100
CLUSTER_MODES = ("none", "auto", "columns")
# The audit columns that the pipeline adds to each bronze row (spec/04-load.md, section 4).
AUDIT_COLUMNS = (
    "_source_file_path",
    "_source_file_name",
    "_source_file_type",
    "_source_file_size",
    "_source_file_modified_at",
    "_ingested_at",
    "_ingested_by",
    "_ingestion_name",
    "_pipeline_name",
)
MAX_CLUSTER_COLUMNS = 4
TEXT_FORMATS = ("csv", "json", "xml", "text", "excel")

_TAG = re.compile(r"^[A-Za-z_][\w.\-:]{0,99}$")
_DATE_FORMAT = re.compile(r"^[yMdHhmsSaXxZz/\-.: T']{4,40}$")
_DATASET_ID = re.compile(r"^[a-f0-9]{12}$")
_EMAIL = re.compile(r"^[^\s@<>\"']{1,128}@[^\s@<>\"']{1,255}$")
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ADDRESS = re.compile(r"^(?:[A-Za-z0-9_]{1,100}|'(?:[^'\x00-\x1f]|''){1,100}'!A1:XFD1048576)$")
UTF16 = ("UTF-16", "UTF-16LE", "UTF-16BE")
FORMATS = ("csv", "json", "xml", "text", "excel", "parquet", "avro")
COMPRESSIONS = (None, "gzip", "bzip2")
ALLOWED_TABLE_PROPERTIES = {"delta.columnMapping.mode": ("name",)}
MAX_TABLES = 5000
MAX_COLUMNS = 5000

# Options that the user (or an AI fix) may change, with their check.
OVERRIDE_RULES = {
    "sep": lambda v: v in DELIMITERS,
    "header": lambda v: v in ("true", "false"),
    "encoding": lambda v: v in ALLOWED_ENCODINGS,
    "multiLine": lambda v: v in ("true", "false"),
    "rowTag": lambda v: bool(_TAG.match(v)),
    "dateFormat": lambda v: bool(_DATE_FORMAT.match(v)),
    "timestampFormat": lambda v: bool(_DATE_FORMAT.match(v)),
}


class PlanError(ValueError):
    """A change to the plan is not valid."""


def option_problem(table: dict, key: str, value: str) -> str | None:
    """Return why an option change is not allowed for this table, or None when it is allowed."""
    rule = OVERRIDE_RULES.get(key)
    if rule is None:
        return f"The option '{key}' cannot be changed here."
    if not rule(value):
        return f"'{value}' is not a valid value for {key}."
    fmt = table.get("format")
    if key == "encoding" and fmt in ("text", "parquet", "avro", "excel") and value != "UTF-8":
        return f"The {fmt} format does not use the encoding option."
    if key == "encoding" and value in UTF16:
        if fmt == "xml":
            return "XML files in UTF-16 cannot load. Convert the files to UTF-8."
        multiline = {**table.get("base_options", {}), **table.get("overrides", {})}.get("multiLine")
        if fmt == "json" and multiline != "true":
            return "JSON Lines files in UTF-16 cannot load. Convert the files to UTF-8."
    return None


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def iso_millis(value) -> int:
    """Milliseconds since the epoch of an ISO time from now_iso(). 0 when the value is not a time."""
    try:
        return int(datetime.fromisoformat(str(value)).timestamp() * 1000)
    except ValueError:
        return 0


def _table_from_dataset(dataset: dict) -> dict:
    return {
        "dataset_id": dataset["id"],
        "folder": dataset["folder"],
        "rel_folder": dataset["rel_folder"],
        "glob": dataset.get("glob"),
        "sheet": dataset.get("sheet"),
        "format": dataset["format"],
        "compression": dataset.get("compression"),
        "chips": dataset.get("chips", []),
        "base_options": dataset.get("options", {}),
        "columns": dataset.get("columns", []),
        "reasons": dataset.get("reasons", []),
        "notes": dataset.get("notes", []),
        "table_properties": dataset.get("table_properties", {}),
        "leading_zero_columns": dataset.get("leading_zero_columns", []),
        "date_columns": dataset.get("date_columns", []),
        "date_format": dataset.get("date_format"),
        "file_count": dataset.get("file_count", 0),
        "total_size": dataset.get("total_size", 0),
        "partitioned": dataset.get("partitioned", False),
        "encoding": dataset.get("encoding", "UTF-8"),
        "header_certain": dataset.get("header_certain", True),
        "table": dataset["table"],
        "description": "",
        "include": True,
        "infer_types": False,
        "clustering": {"mode": "none", "columns": []},
        "overrides": {},
        "confirmed": [],
        "data_flow_id": None,
        "loaded": False,
    }


def new_plan(name: str, scan: ScanResult, bronze_schema: str, previous: dict | None = None) -> dict:
    """Make a plan from a scan. Keep the choices and flow ids of a previous plan.

    A loaded table always stays in the plan, also when the scan does not find its files.
    The app never removes a loaded table, because the pipeline would drop it.
    """
    datasets = scan.to_dict(with_samples=False)["datasets"]
    tables = [_table_from_dataset(d) for d in datasets]
    plan = {
        "name": name,
        "folder": scan.root,
        "bronze_schema": bronze_schema,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "next_flow_id": FIRST_FLOW_ID,
        "schedule": {"mode": "none", "time": "08:15"},
        "tables": tables,
        "known_unread": sorted(scan.unread)[:50_000],
    }
    if previous:
        plan["created_at"] = previous.get("created_at", plan["created_at"])
        plan["next_flow_id"] = previous.get("next_flow_id", FIRST_FLOW_ID)
        plan["schedule"] = previous.get("schedule", plan["schedule"])
        for key in ("time_zone", "specs_at"):
            if key in previous:
                plan[key] = previous[key]
        old = {t["dataset_id"]: t for t in previous.get("tables", [])}
        for table in tables:
            before = old.get(table["dataset_id"])
            if before:
                for key in ("table", "description", "include", "infer_types", "clustering", "overrides", "confirmed"):
                    table[key] = copy.deepcopy(before.get(key, table[key]))
                table["bad_rows"] = before.get("bad_rows", "keep")
                _keep_file_selection(table, before)
                table["data_flow_id"] = before.get("data_flow_id")
                table["loaded"] = bool(before.get("loaded"))
                table["reload_pending"] = bool(before.get("reload_pending"))
                if table["loaded"]:
                    table["include"] = True
                _keep_valid_clustering(table)
        found = {t["dataset_id"] for t in tables}
        for before in previous.get("tables", []):
            if before.get("loaded") and before["dataset_id"] not in found:
                kept = copy.deepcopy(before)
                kept["include"] = True
                kept["reasons"] = [r for r in kept.get("reasons", []) if r.get("code") != "missing"] + [
                    {"code": "missing", "text": MISSING_TEXT}
                ]
                kept["confirmed"] = [c for c in kept.get("confirmed", []) if c != "missing"]
                tables.append(kept)
    return plan


def _keep_valid_clustering(table: dict) -> None:
    """Clustering columns must be columns of the table. A new scan can rename a column."""
    clustering = table.get("clustering") or {}
    columns = [c for c in clustering.get("columns", []) if c in table.get("columns", [])]
    if clustering.get("mode") == "columns" and not columns:
        table["clustering"] = {"mode": "none", "columns": []}
        table.setdefault("notes", []).append("A clustering column is not in the files any more. Clustering is off.")
    elif clustering.get("mode") == "columns":
        table["clustering"] = {"mode": "columns", "columns": columns}


MISSING_TEXT = (
    "The scan did not find the files of this loaded table. The table stays and keeps its data. "
    "New files with the same names load when they arrive."
)
RELOAD_TEXT = (
    "The reader options of this loaded table changed. The load reloads the table in full: "
    "Auto Loader reads all its files again."
)


def find_table(plan: dict, dataset_id: str) -> dict:
    for table in plan["tables"]:
        if table["dataset_id"] == dataset_id:
            return table
    raise PlanError(f"Table {dataset_id} is not in the plan.")


def _keep_file_selection(table: dict, before: dict) -> None:
    """A new scan keeps the list of files that the user selected for a table (the file name filter)."""
    glob = before.get("glob")
    if not before.get("file_selection") or not glob or before.get("glob") == table.get("glob"):
        return
    table["glob"] = glob
    table["base_options"]["pathGlobFilter"] = glob
    table["file_selection"] = True


def _partitions_only(rest: str) -> bool:
    """True when a path below a table folder has only partition folders (for example "year=2026/")."""
    return all(PARTITION.match(part) for part in rest.split("/") if part)


def apply_selection(plan: dict, selection: list[str]) -> None:
    """Include only the tables of the folders and files that the user ticked in the folder picker.

    ``selection`` has paths below the landing folder: a folder ends with "/", a file does not.
    A table is included when a ticked folder is its folder or a folder above it, or when a ticked
    folder is a partition folder of the table. A ticked folder below a table folder that is not a
    partition folder does not include the table: it is another table. A table with only ticked files
    in its own folder gets a file name filter for these files (up to 20 names); with more files,
    with files in partition folders or with ticked partition folders, it reads all its files and
    gets a note. A loaded table always stays as it is. The other tables stay in the plan, not
    included, so the user can still include them in Map.
    """
    if not selection:
        return
    folders = [s for s in selection if s.endswith("/")]
    files = [s for s in selection if not s.endswith("/")]
    for table in plan["tables"]:
        if table.get("loaded"):
            continue
        rel = table["rel_folder"]
        if any(rel.startswith(f) for f in folders):
            continue
        partitions = [f for f in folders if f.startswith(rel) and _partitions_only(f[len(rel) :])]
        glob = table.get("glob")
        mine = [
            f
            for f in files
            if f.startswith(rel)
            and _partitions_only(f[len(rel) :].rpartition("/")[0])
            and (not glob or globs.match(f.rsplit("/", 1)[-1], glob))
        ]
        if not mine and not partitions:
            table["include"] = False
            continue
        direct = [f[len(rel) :] for f in mine if "/" not in f[len(rel) :]]
        if partitions or len(direct) != len(mine) or len(direct) > globs.MAX_ALTERNATIVES or table.get("partitioned"):
            table["notes"] = [*table.get("notes", []), ALL_FILES_NOTE][:50]
            continue
        names = sorted(set(direct))
        pattern = globs.escape(names[0]) if len(names) == 1 else "{" + ",".join(globs.escape(n) for n in names) + "}"
        try:
            globs.check(pattern)
        except ValueError:
            table["notes"] = [*table.get("notes", []), ALL_FILES_NOTE][:50]
            continue
        table["glob"] = pattern
        table["base_options"]["pathGlobFilter"] = pattern
        table["file_selection"] = True
        table["file_count"] = len(names)
        note = f"Only the files that you selected load: {', '.join(names)}."
        table["notes"] = [*table.get("notes", []), note[:500]][:50]


def infer_reasons(table: dict) -> list[dict]:
    """Extra items to confirm when the user selects Infer column types."""
    if not table.get("infer_types") or table["format"] not in ("csv", "excel"):
        return []
    reasons = []
    if table.get("leading_zero_columns"):
        cols = ", ".join(table["leading_zero_columns"])
        reasons.append({"code": "leading_zeros", "text": f"Leading zeros found in: {cols}. These columns stay text."})
    if table.get("date_columns"):
        cols = ", ".join(table["date_columns"])
        fmt = table.get("date_format") or "dd/MM/yyyy"
        reasons.append({"code": "dates", "text": f"Dates in the form {fmt} found in: {cols}."})
    return reasons


def all_reasons(table: dict) -> list[dict]:
    reasons = list(table.get("reasons", [])) + infer_reasons(table)
    if table.get("reload"):
        reasons.append({"code": "reload", "text": RELOAD_TEXT})
    return reasons


def open_reasons(table: dict) -> list[dict]:
    confirmed = set(table.get("confirmed", []))
    if table.get("bad_rows") == "drop":
        # The user chose to drop bad rows, so the last line with another field count needs no confirmation.
        confirmed.add("trailer")
    return [r for r in all_reasons(table) if r["code"] not in confirmed]


def table_state(table: dict) -> str:
    if not table.get("include", True):
        return "excluded"
    return "check" if open_reasons(table) else "ready"


def reader_options(table: dict) -> dict[str, str]:
    """The Auto Loader options for one table, in a fixed order."""
    fmt = "text" if table["format"] == "text" else table["format"]
    options: dict[str, str] = {"cloudFiles.format": fmt}
    base = dict(table.get("base_options", {}))
    base.update(table.get("overrides", {}))
    encoding = base.get("encoding", "UTF-8")
    if table["format"] == "csv" and encoding in UTF16:
        # Spark splits lines in bytes. UTF-16 text needs the multi-line reader.
        base["multiLine"] = "true"
    if table["format"] == "json" and encoding != "UTF-8" and base.get("multiLine") != "true":
        base.setdefault("lineSep", "\n")
    for key in sorted(base):
        options[key] = base[key]
    if table["format"] == "csv" and table.get("bad_rows") == "drop":
        # Drop rows with another field count. Spark drops malformed rows only in this mode, and the
        # rescued data column would keep them, so the table has no _rescued_data column.
        options["mode"] = "DROPMALFORMED"
    elif table["format"] != "text":
        options["cloudFiles.rescuedDataColumn"] = "_rescued_data"
    if table.get("infer_types") and table["format"] in TEXT_FORMATS and table["format"] != "text":
        options["cloudFiles.inferColumnTypes"] = "true"
        columns = [c for c in table.get("leading_zero_columns", []) if "`" not in c]
        if columns:
            options["cloudFiles.schemaHints"] = ", ".join(f"`{c}` STRING" for c in columns)
        if table.get("date_columns") and "dateFormat" not in options:
            options["dateFormat"] = table.get("date_format") or "dd/MM/yyyy"
    return options


# Changes ---------------------------------------------------------------------


def set_table_name(plan: dict, dataset_id: str, name: str) -> None:
    if not valid_table_name(name):
        raise PlanError(f"'{name}' is not a valid table name. Use a to z, 0 to 9 and _. Start with a letter or _.")
    table = find_table(plan, dataset_id)
    if table.get("loaded") and table["table"] != name:
        raise PlanError("This table is loaded. A loaded table keeps its name.")
    table["table"] = name


def set_description(plan: dict, dataset_id: str, text: str) -> None:
    clean = " ".join(text.split())
    if len(clean) > 500:
        raise PlanError("The description is longer than 500 characters.")
    find_table(plan, dataset_id)["description"] = clean


def set_include(plan: dict, dataset_id: str, include: bool, without_data: bool = False) -> None:
    """Include or leave out a table. A loaded table can leave only when it holds no data (``without_data``).

    The load checks this again, because data can arrive later.
    """
    table = find_table(plan, dataset_id)
    if table.get("loaded") and not include and not without_data:
        raise PlanError("This table is loaded. A loaded table stays in the ingestion.")
    table["include"] = bool(include)


def set_infer_types(plan: dict, dataset_id: str, infer: bool) -> None:
    find_table(plan, dataset_id)["infer_types"] = bool(infer)


def set_clustering(plan: dict, dataset_id: str, mode: str, columns: list[str] | None = None) -> None:
    table = find_table(plan, dataset_id)
    if mode not in CLUSTER_MODES:
        raise PlanError(f"Clustering must be one of {', '.join(CLUSTER_MODES)}.")
    columns = list(columns or [])
    if mode == "columns":
        if not 1 <= len(columns) <= MAX_CLUSTER_COLUMNS:
            raise PlanError(f"Select 1 to {MAX_CLUSTER_COLUMNS} clustering columns.")
        missing = [c for c in columns if c not in table["columns"]]
        if missing:
            raise PlanError(f"These columns are not in the table: {', '.join(missing)}.")
    else:
        columns = []
    table["clustering"] = {"mode": mode, "columns": columns}


def set_option(plan: dict, dataset_id: str, key: str, value: str) -> None:
    table = find_table(plan, dataset_id)
    value = str(value)
    problem = option_problem(table, key, value)
    if problem:
        raise PlanError(problem)
    table["overrides"][key] = value


def confirm(plan: dict, dataset_id: str, code: str, confirmed: bool = True) -> None:
    table = find_table(plan, dataset_id)
    codes = {r["code"] for r in all_reasons(table)}
    if code not in codes:
        raise PlanError(f"There is no item '{code}' to confirm.")
    current = set(table.get("confirmed", []))
    if confirmed:
        current.add(code)
    else:
        current.discard(code)
    table["confirmed"] = sorted(current)


def set_bad_rows(plan: dict, dataset_id: str, mode: str) -> None:
    """Keep rows with another field count in bronze (default), or drop them. CSV only."""
    table = find_table(plan, dataset_id)
    if mode not in BAD_ROW_MODES:
        raise PlanError("Bad rows must be keep or drop.")
    if mode == "drop" and table["format"] != "csv":
        raise PlanError("Only CSV tables can drop bad rows.")
    table["bad_rows"] = mode


def set_schedule(plan: dict, mode: str, at: str = "08:15") -> None:
    if mode not in ("none", "daily"):
        raise PlanError("The schedule must be none or daily.")
    if not _TIME.match(at):
        raise PlanError("The time must be in the form HH:MM.")
    plan["schedule"] = {"mode": mode, "time": at}


def assign_flow_ids(plan: dict) -> None:
    """Give each included table a flow id. A table keeps its id for ever."""
    for table in sorted(plan["tables"], key=lambda t: (t["rel_folder"], t.get("glob") or "", t.get("sheet") or "")):
        if table.get("include") and not table.get("data_flow_id"):
            table["data_flow_id"] = str(plan["next_flow_id"])
            plan["next_flow_id"] += 1


# Checks ----------------------------------------------------------------------


def _norm(folder: str) -> str:
    return folder.rstrip("/") + "/"


def folders_overlap(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    return a.startswith(b) or b.startswith(a)


RESERVED_SCHEMAS = ("app", "specs", "landing", "information_schema")
SAFE_BASE_OPTIONS = {
    "sep": lambda v: v in DELIMITERS,
    "header": lambda v: v in ("true", "false"),
    "encoding": lambda v: v in ALLOWED_ENCODINGS,
    "multiLine": lambda v: v in ("true", "false"),
    "rowTag": lambda v: bool(_TAG.match(v)),
    "headerRows": lambda v: v == "1",
    "dataAddress": lambda v: bool(_ADDRESS.match(v)),
    "cloudFiles.schemaEvolutionMode": lambda v: v == "none",
    "lineSep": lambda v: v in ("\n", "\r\n"),
    "escape": lambda v: v == '"',
    "pathGlobFilter": lambda v: True,  # checked against the table glob
}
PLAN_KEYS = {
    "name",
    "folder",
    "bronze_schema",
    "created_at",
    "updated_at",
    "created_by",
    "updated_by",
    "next_flow_id",
    "schedule",
    "tables",
    "known_folders",
    "known_unread",
    "time_zone",
    "specs_at",
}
TABLE_KEYS = {
    "dataset_id",
    "folder",
    "rel_folder",
    "glob",
    "sheet",
    "format",
    "compression",
    "chips",
    "base_options",
    "columns",
    "reasons",
    "notes",
    "table_properties",
    "leading_zero_columns",
    "date_columns",
    "date_format",
    "file_count",
    "total_size",
    "partitioned",
    "encoding",
    "header_certain",
    "table",
    "description",
    "include",
    "infer_types",
    "clustering",
    "overrides",
    "confirmed",
    "data_flow_id",
    "loaded",
    "reload",
    "reload_pending",
    "bad_rows",
    "file_selection",
}
BAD_ROW_MODES = ("keep", "drop")
ALL_FILES_NOTE = "You selected some files or partition folders. The table reads all its files."


def _text_list(value, limit: int, length: int = 1024) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= limit
        and all(isinstance(v, str) and len(v) <= length and "\x00" not in v for v in value)
    )


def _short_text(value, length: int) -> bool:
    return isinstance(value, str) and len(value) <= length and not _CONTROL.search(value)


def _require(condition: bool, what: str) -> None:
    if not condition:
        raise PlanError(f"The stored plan has {what} that is not valid.")


def validate_stored(plan: dict, safe_path) -> None:
    """Check a plan read from the state volume, field by field.

    A changed state file must not widen what the app reads or what the onboarding
    file contains. Unknown fields are not allowed.
    """
    _require(isinstance(plan, dict) and set(plan) <= PLAN_KEYS, "a field")
    _require(valid_ingestion_name(str(plan.get("name", ""))), "a name")
    folder = safe_path(str(plan.get("folder", "")))
    _require(folder == plan.get("folder"), "a landing folder")
    schema = plan.get("bronze_schema", "")
    _require(isinstance(schema, str) and bool(IDENTIFIER.match(schema)), "a bronze schema")
    if schema.lower() in RESERVED_SCHEMAS:
        raise PlanError("The stored plan has a bronze schema that is not allowed.")
    for key in ("created_by", "updated_by"):
        value = plan.get(key)
        _require(value is None or (isinstance(value, str) and bool(_EMAIL.match(value))), "a user")
    for key in ("created_at", "updated_at"):
        _require(plan.get(key) is None or _short_text(plan.get(key), 40), "a time")
    next_id = plan.get("next_flow_id", FIRST_FLOW_ID)
    _require(isinstance(next_id, int) and not isinstance(next_id, bool) and 0 < next_id < 10**9, "a flow id")
    schedule = plan.get("schedule", {"mode": "none", "time": "08:15"})
    _require(
        isinstance(schedule, dict)
        and set(schedule) <= {"mode", "time"}
        and schedule.get("mode") in ("none", "daily")
        and bool(_TIME.match(str(schedule.get("time", "")))),
        "a schedule",
    )
    zone = plan.get("time_zone")
    _require(zone is None or (isinstance(zone, str) and zone in available_timezones()), "a time zone")
    specs_at = plan.get("specs_at", 0)
    _require(isinstance(specs_at, int) and not isinstance(specs_at, bool) and specs_at >= 0, "a time")
    unread = plan.get("known_unread", [])
    _require(_text_list(unread, 50_000), "a file list")
    _require(all(".." not in k.split("/") and not _CONTROL.search(k) for k in unread), "a file list")
    known = plan.get("known_folders", [])
    _require(_text_list(known, 250_000), "a folder list")
    _require(all(".." not in k.split("/") and not _CONTROL.search(k) for k in known), "a folder list")
    tables = plan.get("tables")
    _require(isinstance(tables, list) and len(tables) <= MAX_TABLES, "a table list")
    ids, flow_ids, names = set(), set(), []
    for table in tables:
        _validate_table(table, folder, safe_path)
        _require(table["dataset_id"] not in ids, "a table id")
        ids.add(table["dataset_id"])
        if table.get("data_flow_id") is not None:
            _require(table["data_flow_id"] not in flow_ids, "a flow id")
            flow_ids.add(table["data_flow_id"])
        if table.get("include"):
            names.append(table["table"])
    _require(len(names) == len(set(names)), "a table name")


def _validate_table(table: dict, folder: str, safe_path) -> None:
    _require(isinstance(table, dict) and set(table) <= TABLE_KEYS, "a table field")
    _require(bool(_DATASET_ID.match(str(table.get("dataset_id", "")))), "a table id")
    table_folder = safe_path(str(table.get("folder", "")))
    _require(table_folder == table.get("folder") and table_folder.startswith(folder), "a table folder")
    _require(table.get("rel_folder") == table_folder[len(folder) :], "a table folder")
    _require(valid_table_name(str(table.get("table", ""))), "a table name")
    fmt = table.get("format")
    _require(fmt in FORMATS, "a format")
    _require(table.get("compression") in COMPRESSIONS, "a compression")
    glob = table.get("glob")
    try:
        globs.check(glob)
    except ValueError as error:
        raise PlanError(f"The stored plan has a file name filter that is not valid: {error}") from error
    sheet = table.get("sheet")
    _require(sheet is None or _short_text(sheet, 100), "a sheet name")
    base = table.get("base_options", {})
    _require(isinstance(base, dict), "an option")
    for key, value in base.items():
        rule = SAFE_BASE_OPTIONS.get(key)
        if rule is None or not isinstance(value, str) or not rule(value):
            raise PlanError(f"The stored plan has an option that is not allowed: {key}.")
    _require(base.get("pathGlobFilter") == glob, "a file name filter")
    overrides = table.get("overrides", {})
    _require(isinstance(overrides, dict), "an option")
    for key, value in overrides.items():
        if not isinstance(value, str) or option_problem(table, key, value):
            raise PlanError(f"The stored plan has an option that is not allowed: {key}.")
    columns = table.get("columns", [])
    _require(_text_list(columns, MAX_COLUMNS), "a column list")
    for key in ("leading_zero_columns", "date_columns"):
        values = table.get(key, [])
        _require(_text_list(values, MAX_COLUMNS) and set(values) <= set(columns), "a column list")
    date_format = table.get("date_format")
    _require(date_format is None or (isinstance(date_format, str) and bool(_DATE_FORMAT.match(date_format))), "a date")
    properties = table.get("table_properties", {})
    _require(isinstance(properties, dict), "a table property")
    for key, value in properties.items():
        _require(value in ALLOWED_TABLE_PROPERTIES.get(key, ()), "a table property")
    clustering = table.get("clustering", {"mode": "none", "columns": []})
    _require(isinstance(clustering, dict) and clustering.get("mode") in CLUSTER_MODES, "a clustering")
    cluster_columns = clustering.get("columns", [])
    _require(_text_list(cluster_columns, MAX_CLUSTER_COLUMNS) and set(cluster_columns) <= set(columns), "a clustering")
    _require(_short_text(table.get("description", ""), 500), "a description")
    _require(table.get("encoding", "UTF-8") in ALLOWED_ENCODINGS, "an encoding")
    for key in (
        "include",
        "infer_types",
        "partitioned",
        "header_certain",
        "loaded",
        "reload",
        "reload_pending",
        "file_selection",
    ):
        _require(isinstance(table.get(key, False), bool), "a flag")
    _require(table.get("bad_rows", "keep") in BAD_ROW_MODES, "a bad rows choice")
    _require(table.get("bad_rows", "keep") == "keep" or fmt == "csv", "a bad rows choice")
    _require(_text_list(table.get("confirmed", []), 100, 40), "a confirmation")
    _require(_text_list(table.get("chips", []), 50, 200), "a label")
    _require(_text_list(table.get("notes", []), 50, 500), "a note")
    reasons = table.get("reasons", [])
    _require(
        isinstance(reasons, list)
        and len(reasons) <= 50
        and all(
            isinstance(r, dict)
            and set(r) == {"code", "text"}
            and _short_text(r["code"], 40)
            and _short_text(r["text"], 500)
            for r in reasons
        ),
        "a check item",
    )
    flow_id = table.get("data_flow_id")
    _require(flow_id is None or (isinstance(flow_id, str) and flow_id.isdigit() and len(flow_id) <= 9), "a flow id")
    for key in ("file_count", "total_size"):
        value = table.get(key, 0)
        _require(isinstance(value, int) and not isinstance(value, bool) and value >= 0, "a count")


def checks(plan: dict, others: list[dict], readable: bool = True) -> list[dict]:
    """The checks of the Review screen."""
    included = [t for t in plan["tables"] if t.get("include")]
    names = [t["table"] for t in included]
    bad = [n for n in names if not valid_table_name(n)]
    dupes = sorted({n for n in names if names.count(n) > 1})
    other_tables = {
        (o.get("bronze_schema"), t["table"]): o["name"] for o in others for t in o.get("tables", []) if t.get("include")
    }
    taken = sorted(n for n in names if (plan["bronze_schema"], n) in other_tables)
    overlap = sorted(o["name"] for o in others if folders_overlap(o["folder"], plan["folder"]))
    open_items = sum(len(open_reasons(t)) for t in included)
    # _metadata: a file column with this name hides the file metadata column that the audit columns read.
    audit = {name.lower() for name in (*AUDIT_COLUMNS, "_metadata")}
    clashes = sorted(
        f"{t['table']}.{c}" for t in included for c in t.get("columns", []) if isinstance(c, str) and c.lower() in audit
    )
    result = [
        _check("names", "Table names are valid and unique", not bad and not dupes, ", ".join(bad + dupes)),
        _check(
            "tables",
            "No other ingestion writes to these tables",
            not taken,
            ", ".join(f"{n} ({other_tables[(plan['bronze_schema'], n)]})" for n in taken),
        ),
        _check("folder", "No other ingestion uses this folder", not overlap, ", ".join(overlap)),
        _check("read", "The app can read the landing folder", readable, ""),
        _check("confirmed", "All items to check are confirmed", open_items == 0, f"{open_items} open"),
        _check("tables_count", "At least one table is included", bool(included), ""),
        _check("audit_names", "No column has the name of an audit column", not clashes, _first(clashes, 20)),
    ]
    return result


def _first(items: list[str], limit: int) -> str:
    text = ", ".join(items[:limit])
    return text + (f" and {len(items) - limit} more" if len(items) > limit else "")


def _check(code: str, text: str, passed: bool, detail: str) -> dict:
    return {"code": code, "text": text, "passed": bool(passed), "detail": "" if passed else detail}


def validate_ingestion_name(name: str, existing: list[str]) -> None:
    if not valid_ingestion_name(name):
        raise PlanError("The name must have 3 to 40 characters: a to z, 0 to 9 and _. It must start with a letter.")
    if name in existing:
        raise PlanError(f"An ingestion with the name {name} exists.")
