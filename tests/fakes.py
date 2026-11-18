"""A fake workspace for tests.

It acts like Auto Loader in a pipeline: each table (flow) keeps its own
checkpoint and reads only files it has not read. An update with a table
selection runs only the selected tables.
"""

from __future__ import annotations

import bz2
import gzip
import itertools
import json
import time
import uuid
from pathlib import Path

from ingest_studio.detect.scanner import dataset_files
from ingest_studio.plan.filestate import StateRow
from ingest_studio.storage import FileEntry, LocalStorage

VOLUME = "/Volumes/agency/landing/files"
ADMIN = "admin@example.com"
OWNER = "owner@example.com"
OTHER = "other@example.com"


class MappedStorage(LocalStorage):
    """Local storage that shows a local folder as /Volumes/agency/landing/files."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _local(self, path: str) -> str:
        if not path.startswith(VOLUME):
            raise FileNotFoundError(path)
        return str(self.root / path[len(VOLUME) :].lstrip("/"))

    def list_dir(self, path: str) -> list[FileEntry]:
        entries = super().list_dir(self._local(path))
        return [
            FileEntry(
                path=path.rstrip("/") + "/" + e.name, name=e.name, size=e.size, modified=e.modified, is_dir=e.is_dir
            )
            for e in entries
        ]

    def read_range(self, path: str, start: int, length: int) -> bytes:
        return super().read_range(self._local(path), start, length)


def _rows(storage: MappedStorage, entry: FileEntry, fmt: str) -> int:
    if fmt not in ("csv", "text", "json"):
        return 10
    data = storage.read_range(entry.path, 0, 10**8)
    if entry.name.endswith(".gz"):
        data = gzip.decompress(data)
    elif entry.name.endswith(".bz2"):
        data = bz2.decompress(data)
    if fmt == "json":
        return sum(1 for line in data.splitlines() if line.strip().startswith(b"{"))
    lines = [line for line in data.splitlines() if line.strip()]
    return max(0, len(lines) - (1 if fmt == "csv" else 0))


class FakeWorkspace:
    def __init__(self, storage: MappedStorage, store) -> None:
        self.storage_ = storage
        self.store = store
        self.catalog = "ingest_studio"
        self.updates: dict[str, list[dict]] = {}
        self.read_files: dict[str, set[str]] = {}
        self.flows: dict[str, dict[str, dict[str, dict]]] = {}
        self.jobs = itertools.count(1000)
        self.calls: list[tuple] = []
        self.chat_answer = '{"ok": true}'
        self.chat_prompts: list[str] = []
        self.fail_tables: set[str] = set()
        self.job_fails = False
        self.readers: dict[str, set[str]] = {"good-token": {VOLUME}}
        self.event_log = True
        self.state_fails = False
        self.start_fails = False
        self.active = 0
        self._last = 0
        self.cancelled: list[int] = []
        self.job_state = None
        # Auto Loader state of each table: {table: {path: StateRow}}
        self.state: dict[str, dict[str, StateRow]] = {}
        self.schemas: set[str] = {"app", "bronze", "specs", "landing", "old_sdp"}
        self.own_schemas: set[str] = {"bronze"}
        self.create_schema_fails = False

    # Access
    def user_can_read(self, token, path):
        return any(path.startswith(prefix) for prefix in self.readers.get(token, set()))

    # Setup
    def check_storage(self, schema):
        return []

    def host(self):
        return "https://example.cloud.databricks.com"

    def schema_exists(self, schema):
        return schema in self.schemas

    def create_schema(self, schema):
        if self.create_schema_fails:
            raise PermissionError("PERMISSION_DENIED: no CREATE SCHEMA (fake)")
        self.schemas.add(schema)
        self.calls.append(("create_schema", schema))

    def table_rights_note(self, schema):
        return None if schema in self.own_schemas else f"The app may not be able to make tables in {schema} (fake)."

    def permit(self, kind, resource_id, users):
        self.calls.append(("permit", kind, resource_id, tuple(sorted(users))))

    def check_warehouse(self, warehouse_id):
        return None

    def chat(self, endpoint, system, user, max_tokens=1500):
        self.chat_prompts.append(user)
        return self.chat_answer

    def list_catalogs(self):
        return ["agency"]

    def list_schemas(self, catalog):
        return ["landing"] if catalog == "agency" else ["app", "bronze", "specs"]

    def list_volumes(self, catalog, schema):
        return ["files"]

    def list_warehouses(self):
        return [{"id": "a59984df2f4473d9", "name": "Starter"}]

    def state_root(self):
        return "/Volumes/ingest_studio/app/state"

    # Jobs and pipelines
    def ensure_onboarding_job(self, name, path, compute_settings, job_id):
        self.calls.append(("job", name, path, compute_settings.get("type")))
        return job_id or next(self.jobs)

    def run_job(self, job_id):
        return job_id * 10

    def job_run_state(self, run_id):
        if self.job_state:
            return self.job_state
        return ("FAILED", "Onboarding failed in the fake") if self.job_fails else ("SUCCESS", "")

    def check_pipeline(self, pipeline_id, name):
        if pipeline_id != f"pipe-{name}":
            raise RuntimeError("Not the pipeline of this ingestion (fake)")

    def active_runs(self, job_id):
        return self.active

    def cancel_run(self, run_id):
        self.cancelled.append(run_id)

    def ensure_pipeline(self, name, bronze_schema, settings, pipeline_id):
        self.calls.append(("pipeline", name, bronze_schema))
        return pipeline_id or f"pipe-{name}"

    def ensure_schedule(self, name, pipeline_id, schedule, time_zone, job_id, compute_settings=None):
        return job_id if schedule.get("mode") != "daily" else (job_id or next(self.jobs))

    def start_update(self, pipeline_id, full_refresh=False, tables=None):
        if self.start_fails:
            raise RuntimeError("An update is already running (fake)")
        name = pipeline_id.removeprefix("pipe-")
        plan = json.loads(self.store.backend.read(f"ingestions/{name}/plan.json"))
        now = max(int(time.time() * 1000), self._last + 1)
        self._last = now
        update_id = str(uuid.uuid4())
        selection = list(tables or [])
        assert all(t.count(".") == 2 for t in selection), "The app must give full table names."
        short = [t.split(".")[-1] for t in selection]
        flows: dict[str, dict] = {}
        for table in plan["tables"]:
            if not table.get("include"):
                continue
            if short and table["table"] not in short:
                continue
            state = self.state.setdefault(table["table"], {})
            files = dataset_files(self.storage_, table["folder"], table.get("glob"))
            if full_refresh or table["table"] in short:
                state.clear()
            flow = f"`{self.catalog}`.`{plan['bronze_schema']}`.`{table['table']}`"
            if table["table"] in self.fail_tables:
                flows[flow] = {"rows": 0, "started": now, "status": "FAILED"}
                continue
            new = [f for f in files if "dbfs:" + f.path not in state and f.modified <= now]
            rows = sum(_rows(self.storage_, f, table["format"]) for f in new)
            flows[flow] = {"rows": rows, "started": now, "status": "COMPLETED"}
            for f in new:
                state["dbfs:" + f.path] = StateRow("dbfs:" + f.path, f.size, f.modified, now + 1, "INGESTED")
        state = "FAILED" if any(f["status"] == "FAILED" for f in flows.values()) else "COMPLETED"
        self.updates.setdefault(pipeline_id, []).append(
            {
                "update_id": update_id,
                "state": state,
                "creation_time": now,
                "full_refresh": bool(full_refresh and not selection),
                "full_refresh_selection": selection,
                "validate_only": False,
            }
        )
        self.flows.setdefault(name, {})[update_id] = flows
        return update_id

    def file_state(self, warehouse_id, schema, tables):
        if self.state_fails:
            raise RuntimeError("cloud_files_state failed in the fake")
        return {t: list(self.state.get(t, {}).values()) for t in tables}

    def stop_pipeline(self, pipeline_id):
        self.calls.append(("stop", pipeline_id))

    def list_updates(self, pipeline_id):
        return list(reversed(self.updates.get(pipeline_id, [])))

    def flow_rows(self, warehouse_id, name):
        if not self.event_log:
            return {}
        return json.loads(json.dumps(self.flows.get(name, {})))

    def error_lines(self, pipeline_id, update_id):
        return ["org.apache.spark.SparkException: Malformed records are detected. Record: 'S1234567D,Tan Ah Kow'"]

    def pipeline_url(self, pipeline_id):
        return f"https://example.cloud.databricks.com/pipelines/{pipeline_id}"

    def update_url(self, pipeline_id, update_id):
        return f"https://example.cloud.databricks.com/pipelines/{pipeline_id}/updates/{update_id}"

    def job_url(self, job_id, run_id=None):
        return f"https://example.cloud.databricks.com/jobs/{job_id}" + (f"/runs/{run_id}" if run_id else "")
