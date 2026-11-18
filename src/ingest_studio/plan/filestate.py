"""Which files each table has loaded, and the details of each run (spec/04-load.md section 5).

Auto Loader keeps the files that each table has loaded in the table checkpoint.
The SQL function ``cloud_files_state`` reads this state. The app compares the
state with the files in the landing folder:

- A file that is not in the state is new. The next run loads it.
- A file in the state with another size, or with a later change time, is
  changed. Auto Loader does not load a changed file again.

A full refresh starts a new checkpoint, so the state then shows only the files
of the reload and later runs.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from urllib.parse import unquote

from ..storage import FileEntry

# Auto Loader and the volume listing can give the change time with a small difference.
TIME_TOLERANCE_MS = 2000
DONE_STATES = ("", "INGESTED")
SKIPPED_STATES = ("SKIPPED_CORRUPTED", "SKIPPED_MISSING")


@dataclass(frozen=True)
class StateRow:
    """One file in the Auto Loader state of one table."""

    path: str
    size: int
    created: int  # milliseconds since the epoch
    committed: int | None  # milliseconds since the epoch, None when not committed
    state: str = ""


def normalise(path: str) -> str:
    """Give a state path in the form /Volumes/..., so it compares with the volume listing."""
    text = path or ""
    if text.startswith("dbfs:"):
        text = text[len("dbfs:") :]
    at = text.find("/Volumes/")
    return text[at:] if at >= 0 else text


def _in_volume(path: str) -> str:
    """The part of a /Volumes/<catalog>/<schema>/<volume>/... path below the volume, or "" for another form."""
    parts = path.split("/")
    if len(parts) > 5 and parts[1] == "Volumes":
        return "/".join(parts[5:])
    return ""


def _done(row: StateRow) -> bool:
    return row.committed is not None and row.state in DONE_STATES


def _cloud_root(files: dict[str, list[FileEntry]], state: dict[str, list[StateRow]]) -> str:
    """The cloud storage URL of the volume, as Auto Loader writes it in the state, or "" when not needed.

    Auto Loader can write the path of a volume file as a /Volumes path or as the cloud storage URL of
    the volume (for example s3://bucket/.../<volume id>/agency_x/a.csv). The app finds the URL of the
    volume one time: the prefix that most state rows have before the path of a listed file below the
    volume. Then a row matches a file only when the whole path is the same, so a file in the root
    does not match a file with the same name in a sub-folder.
    """
    belows = {b for entries in files.values() for b in (_in_volume(e.path) for e in entries) if b}
    depths = {b.count("/") + 1 for b in belows}
    counts: Counter[str] = Counter()
    for rows in state.values():
        for row in rows:
            path = unquote(normalise(row.path))
            if not _done(row) or path.startswith("/Volumes/"):
                continue
            parts = path.split("/")
            for depth in depths:
                if depth < len(parts) and "/".join(parts[-depth:]) in belows:
                    counts["/".join(parts[:-depth]) + "/"] += 1
    # On a tie, the shorter prefix wins: it matches the longer paths below the volume.
    return max(counts, key=lambda prefix: (counts[prefix], -len(prefix))) if counts else ""


def _below_root(rows: list[StateRow], root: str) -> dict[str, StateRow]:
    """The committed cloud URL rows of one table, by their path below the volume."""
    result: dict[str, StateRow] = {}
    if not root:
        return result
    done = [row for row in rows if _done(row)]
    # First the decoded form of all rows, then the plain form where it is free: a file name can have
    # a "%", and the result must not depend on the order of the rows.
    for decode in (True, False):
        for row in done:
            path = normalise(row.path)
            path = unquote(path) if decode else path
            if path.startswith(root):
                result.setdefault(path[len(root) :], row)
    return result


def _find(entry_path: str, loaded: dict[str, StateRow], by_below: dict[str, StateRow]) -> StateRow | None:
    """The state row of one listed file: by its /Volumes path, or by its path below the volume."""
    row = loaded.get(entry_path)
    if row is not None or not by_below:
        return row
    below = _in_volume(entry_path)
    return by_below.get(below) if below else None


def _loaded(rows: list[StateRow]) -> dict[str, StateRow]:
    """The committed files of one table, by path. Each file has the plain and the decoded path."""
    result: dict[str, StateRow] = {}
    for row in rows:
        if row.committed is None or row.state not in DONE_STATES:
            continue
        path = normalise(row.path)
        result[path] = row
        result.setdefault(unquote(path), row)
    return result


def compare(files: dict[str, list[FileEntry]], state: dict[str, list[StateRow]]) -> dict:
    """Compare the files of each table with its Auto Loader state.

    ``files`` and ``state`` use the table name as the key. Return the counts for
    each table and the new and changed paths (each path one time). A table whose
    state has files but none of them is in the folder has paths in another form:
    its values are not known (``known`` is False), and its files are not new.
    Each table also gives ``missing``: loaded files that are no longer in the folder.
    """
    tables: dict[str, dict] = {}
    new: set[str] = set()
    changed: set[str] = set()
    all_loaded: set[str] = set()
    root = _cloud_root(files, state)
    for table, entries in files.items():
        rows = state.get(table, [])
        loaded = _loaded(rows)
        loaded_paths = {normalise(r.path) for r in rows if r.committed is not None and r.state in DONE_STATES}
        by_below = _below_root(rows, root)
        skipped = sum(1 for r in rows if r.state in SKIPPED_STATES)
        table_new, table_changed, present = [], [], set()
        for entry in entries:
            row = _find(entry.path, loaded, by_below)
            if row is None:
                table_new.append(entry.path)
                continue
            present.add(normalise(row.path))
            if row.size != entry.size or entry.modified > row.created + TIME_TOLERANCE_MS:
                table_changed.append(entry.path)
        known = not (loaded_paths and not present)
        if not known:
            tables[table] = {
                "known": False,
                "loaded": None,
                "new": None,
                "changed": [],
                "skipped": skipped,
                "missing": None,
            }
            continue
        all_loaded |= loaded_paths
        tables[table] = {
            "known": True,
            "loaded": len(loaded_paths),
            "new": len(table_new),
            "changed": sorted(table_changed),
            "skipped": skipped,
            "missing": len(loaded_paths - present),
        }
        new.update(table_new)
        changed.update(table_changed)
    unknown = sorted(t for t, v in tables.items() if not v["known"])
    return {
        "tables": tables,
        "new": sorted(new),
        "changed": sorted(changed),
        "loaded_files": len(all_loaded),
        "unknown_tables": unknown,
        "paths_match": not unknown,
    }


def run_files(state: dict[str, list[StateRow]], updates: list[dict]) -> dict[str, dict]:
    """The files that each run committed, by the commit time.

    ``updates`` are sorted by start time. The runs of one pipeline do not overlap,
    so a run owns the commits from its start to the start of the next run.
    Return {update_id: {"tables": {table: files}, "unique": files}}.
    """
    starts = [(u["creation_time"], u["update_id"]) for u in updates]
    result: dict[str, dict] = {u["update_id"]: {"tables": {}, "paths": set()} for u in updates}
    for table, rows in state.items():
        for row in rows:
            if row.committed is None or row.state not in DONE_STATES:
                continue
            owner = None
            for start, update_id in starts:
                if start <= row.committed:
                    owner = update_id
                else:
                    break
            if owner is None:
                continue
            item = result[owner]
            item["tables"][table] = item["tables"].get(table, 0) + 1
            item["paths"].add(normalise(row.path))
    return {k: {"tables": v["tables"], "unique": len(v["paths"])} for k, v in result.items()}


def run_details(runs: list[dict]) -> list[dict]:
    """Add the type of each table to each run.

    Each run is a dict with ``number`` and ``tables``: a dict of table name to
    {"rows": int, "files": int or None}, and ``reloaded``: the tables of a full refresh.
    """
    seen: set[str] = set()
    result = []
    for run in sorted(runs, key=lambda r: r["number"]):
        lines = []
        reloaded = set(run.get("reloaded", []))
        for table, values in sorted(run.get("tables", {}).items()):
            rows = int(values.get("rows", 0))
            if table in reloaded:
                kind = "Reloaded"
            elif rows == 0:
                kind = "No new data"
            elif table in seen:
                kind = "New rows"
            else:
                kind = "New table"
            if rows > 0:
                seen.add(table)
            files = values.get("files")
            lines.append({"table": table, "type": kind, "files": None if files is None else int(files), "rows": rows})
        known_files = [line["files"] for line in lines if line["files"] is not None]
        totals = {
            "new_tables": sum(1 for line in lines if line["type"] == "New table"),
            "tables_with_new_rows": sum(1 for line in lines if line["type"] == "New rows"),
            "rows": sum(line["rows"] for line in lines),
            "files": sum(known_files) if len(known_files) == len(lines) else None,
        }
        result.append({**run, "lines": lines, "totals": totals})
    return result
