"""The work behind the screens: setup, scans, plans, loads and monitoring."""

from __future__ import annotations

import copy
import hashlib
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from zoneinfo import available_timezones

from ..ai import assistant
from ..detect import globs
from ..detect.model import ScanResult
from ..detect.scanner import PARTITION, Scanner, TooManyFiles, folders_with_files, hidden, table_files
from ..detect.text import parse_sample
from ..detect.xmlsample import xml_head, xml_sample
from ..plan import plan as plan_ops
from ..plan.filestate import compare, run_details, run_files
from ..plan.naming import IDENTIFIER
from ..plan.onboarding import onboarding_json, onboarding_rows
from ..platform.state import StateStore, classic_runtime_ok
from ..storage import Storage, TooManyEntries

LOG = logging.getLogger("ingest_studio")
JOB_TIMEOUT_SECONDS = 3600
POLL_SECONDS = 5
MAX_RUNNING_SCANS = 2
MAX_KEPT_SCANS = 20
SCAN_TTL_SECONDS = 2 * 3600
DRAFT_TTL_SECONDS = 8 * 3600
MAX_DRAFTS = 50
FOLDER_CHECK_SECONDS = 300
MONITOR_CACHE_SECONDS = 60
READ_CHECK_SECONDS = 60
MAX_SUBFOLDER_LISTINGS = 2000
FINAL_STATES = ("COMPLETED", "FAILED", "CANCELED")
STATUS_RETRIES = 5
MAX_PENDING = 50
BADGE_KINDS = ("run", "block", "check", "skip", "ready")
_RESOURCE_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_EMAIL = re.compile(r"^[^\s@<>\"']{1,128}@[^\s@<>\"']{1,255}$")

_WAREHOUSE = re.compile(r"^[a-f0-9]{16}$")
_ENDPOINT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,62}$")
_NODE_TYPE = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f\\]")

NO_ACCESS_CHECK = (
    "User authorization is not on for this app, so the app cannot check your access to the volume. "
    "Ask the app admin to run the deploy script again."
)


class UserError(ValueError):
    """An error that the screen shows to the user as it is."""


class Forbidden(UserError):
    """The user is not allowed to do this."""


class Busy(UserError):
    """The request must wait: something of this ingestion is running. The screen shows it as "wait", not as an error."""


class JobBusy(Busy):
    """An earlier onboarding run of this ingestion has not ended."""


TOO_LARGE_TEXT = "This folder is too large for one scan. Choose a smaller folder."
MAX_PICKER_ENTRIES = 500
MAX_SELECTION = 200


def _check_selection(selection: list) -> list[str]:
    """Check the ticked items from the folder picker: paths below the landing folder."""
    if not isinstance(selection, list) or len(selection) > MAX_SELECTION:
        raise UserError(f"Select at most {MAX_SELECTION} folders and files.")
    clean = []
    for item in selection:
        if not isinstance(item, str) or not item or len(item) > 1024 or item.startswith("/"):
            raise UserError("A selected item is not valid.")
        parts = item.rstrip("/").split("/")
        bad = "\\" in item or "\x00" in item or "//" in item
        if bad or any(p in ("", ".", "..") or hidden(p) for p in parts):
            raise UserError("A selected item is not valid.")
        clean.append(item)
    return sorted(set(clean))


def safe_volume_path(path: str) -> str:
    """Check a path from the browser or from a state file. Return it with one slash at the end."""
    if not isinstance(path, str) or not path.startswith("/Volumes/") or len(path) > 1024:
        raise UserError("The folder must be in a Unity Catalog volume (/Volumes/...).")
    if _CONTROL.search(path) or "//" in path.rstrip("/"):
        raise UserError("The folder path has characters that are not allowed.")
    if any(ch in path for ch in "*?[]{}"):
        # Auto Loader reads these characters in a source path as a pattern.
        raise UserError("The folder path must not have the characters * ? [ ] { }.")
    parts = path.strip("/").split("/")
    if any(p in (".", "..") for p in parts):
        raise UserError("The folder path must not have '.' or '..'.")
    if len(parts) < 4:
        raise UserError("Select a folder inside a volume.")
    for part in parts[1:4]:
        if not IDENTIFIER.match(part):
            raise UserError("The catalog, schema and volume names must use letters, numbers and _.")
    return "/" + "/".join(parts) + "/"


@dataclass
class ScanJob:
    name: str
    folder: str
    user: str
    state: str = "running"
    listed: int = 0
    error: str = ""
    result: ScanResult | None = None
    scanner: Scanner | None = None
    created: float = field(default_factory=time.time)
    selection: list[str] = field(default_factory=list)
    editing: bool = False


@dataclass
class LoadTask:
    name: str
    steps: list[dict] = field(default_factory=list)
    state: str = "running"
    error: str = ""
    busy: bool = False  # the error is a "wait" message, not a problem
    update_id: str = ""
    selection: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.time)

    def step(self, code: str, text: str) -> dict:
        item = {"code": code, "text": text, "state": "running"}
        self.steps.append(item)
        return item


class Studio:
    """The application logic. The web layer calls only this class."""

    def __init__(
        self,
        workspace,
        store: StateStore,
        storage: Storage,
        catalog: str,
        default_warehouse: str = "",
        admins: set[str] | None = None,
    ) -> None:
        self.ws = workspace
        self.store = store
        self.storage = storage
        self.catalog = catalog
        self.default_warehouse = default_warehouse
        self.admins = {a.strip().lower() for a in (admins or set()) if a.strip()}
        self.scans: dict[str, ScanJob] = {}
        self.drafts: dict[str, dict] = {}
        self.tasks: dict[str, LoadTask] = {}
        self._touched: dict[str, float] = {}
        self._claims: dict[str, dict] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._folder_cache: dict[str, tuple[float, list[str]]] = {}
        self._monitor_cache: dict[str, tuple[float, dict]] = {}
        self._read_cache: dict[tuple[str, str], float] = {}
        self.monitor_cache_seconds = MONITOR_CACHE_SECONDS

    def _lock(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    # Access ------------------------------------------------------------------

    def is_admin(self, user: str) -> bool:
        return bool(user) and user.strip().lower() in self.admins

    def require_admin(self, user: str) -> None:
        if not self.is_admin(user):
            raise Forbidden("Only an app admin can do this.")

    def _owner(self, name: str) -> str:
        draft = self.drafts.get(name)
        if draft and draft.get("created_by"):
            return draft["created_by"]
        if name in self.store.ingestion_names():
            try:
                plan = self.store.read(name, "plan.json")
            except ValueError as error:
                raise UserError(f"The stored plan of {name} cannot be read. Ask the app admin.") from error
            if isinstance(plan, dict) and plan.get("created_by"):
                return str(plan["created_by"])
            # A first load that did not end: the resources file names the user.
            return str(self._resources(name).get("created_by", ""))
        return ""

    def _require_owner(self, user: str, name: str) -> None:
        if self.is_admin(user):
            return
        owner = self._owner(name)
        if not user or not owner or owner.lower() != user.lower():
            raise Forbidden("Only the owner of this ingestion or an app admin can do this.")

    def _check_folder(self, path: str) -> str:
        folder = safe_volume_path(path)
        for schema in ("app", "specs"):
            if folder.lower().startswith(f"/volumes/{self.catalog}/{schema}/".lower()):
                raise UserError("This volume holds Ingest Studio state. Select a landing volume.")
        return folder

    def _require_read(self, token: str, folder: str) -> None:
        """Check READ VOLUME of the signed-in user with the user's own token. Admins are checked too."""
        if not token:
            raise Forbidden(NO_ACCESS_CHECK)
        key = (hashlib.sha256(token.encode()).hexdigest(), folder)
        now = time.time()
        if self._read_cache.get(key, 0) > now:
            return
        if not self.ws.user_can_read(token, folder):
            raise Forbidden("You cannot read this folder. Ask for READ VOLUME on the volume.")
        with self._guard:
            if len(self._read_cache) > 1000:
                self._read_cache = {k: v for k, v in self._read_cache.items() if v > now}
            self._read_cache[key] = now + READ_CHECK_SECONDS

    def _stored_plan(self, name: str) -> dict | None:
        try:
            plan = self.store.read(name, "plan.json") if name in self.store.ingestion_names() else None
        except ValueError as error:
            raise UserError(f"The stored plan of {name} cannot be read. Ask the app admin.") from error
        if plan is None:
            return None
        try:
            plan_ops.validate_stored(plan, self._check_folder)
        except (plan_ops.PlanError, UserError) as error:
            raise UserError(f"The stored plan of {name} is not valid: {error}") from error
        return plan

    def _resources(self, name: str) -> dict:
        """The resources file of an ingestion, checked. A changed file must not point the app at other objects."""
        try:
            value = self.store.read(name, "resources.json", {}) or {}
        except ValueError:
            value = None
        if not isinstance(value, dict) or not set(value) <= {"created_by", "job_id", "pipeline_id", "schedule_job_id"}:
            raise UserError(f"The resources file of {name} is not valid.")
        for key in ("job_id", "schedule_job_id"):
            item = value.get(key)
            if item is not None and (not isinstance(item, int) or isinstance(item, bool) or item <= 0):
                raise UserError(f"The resources file of {name} is not valid.")
        pipeline = value.get("pipeline_id")
        if pipeline is not None and (not isinstance(pipeline, str) or not _RESOURCE_ID.match(pipeline)):
            raise UserError(f"The resources file of {name} is not valid.")
        owner = value.get("created_by")
        if owner is not None and (not isinstance(owner, str) or not _EMAIL.match(owner)):
            raise UserError(f"The resources file of {name} is not valid.")
        return value

    def _plan_names(self) -> list[str]:
        """Ingestions with a plan: their first load ended."""
        names = []
        for name in self.store.ingestion_names():
            try:
                if self.store.read(name, "plan.json") is not None:
                    names.append(name)
            except ValueError:
                names.append(name)  # the plan exists, but it cannot be read
        return names

    # Setup -------------------------------------------------------------------

    def settings(self, user: str = "") -> dict:
        settings = self.store.settings()
        if not settings["warehouse"].get("warehouse_id") and self.default_warehouse:
            settings["warehouse"]["warehouse_id"] = self.default_warehouse
        done = sum(1 for key in ("storage", "compute", "warehouse") if settings[key].get("done"))
        return {
            "settings": settings,
            "required_done": done,
            "ready": done == 3,
            "catalog": self.catalog,
            "admin": self.is_admin(user),
            "host": self._host(),
        }

    def save_step(self, user: str, step: str, values: dict, test_only: bool = False) -> dict:
        self.require_admin(user)
        settings = self.store.settings()
        problems: list[str] = []
        notes: list[str] = []
        if step == "storage":
            schema = str(values.get("bronze_schema", "")).strip()
            if not IDENTIFIER.match(schema):
                problems.append("The bronze schema name must use letters, numbers and _.")
            elif schema.lower() in plan_ops.RESERVED_SCHEMAS:
                problems.append(f"The schema {schema} is for Ingest Studio itself. Select another schema.")
            elif not self.ws.schema_exists(schema):
                # A typed name of a new schema: Save makes it in the app catalog. Test does not change anything.
                if test_only:
                    notes.append(f"The schema {self.catalog}.{schema} does not exist yet. Save and continue makes it.")
                    problems += self.ws.check_storage("app")  # the app schema, the specs schema and the state
                else:
                    try:
                        self.ws.create_schema(schema)
                    except Exception as error:  # noqa: BLE001 - show the reason to the user
                        LOG.warning("Could not make the schema %s: %s", schema, error)
                        problems.append(
                            f"The app cannot make the schema {self.catalog}.{schema}. Run the deploy script again "
                            "(it gives the app CREATE SCHEMA on its catalog), or make the schema yourself."
                        )
                    else:
                        problems += self.ws.check_storage(schema)
            else:
                problems += self.ws.check_storage(schema)
                if not problems:
                    note = self.ws.table_rights_note(schema)
                    if note:
                        notes.append(note)
            new = {"bronze_schema": schema}
        elif step == "compute":
            kind = values.get("type")
            new = {"type": kind}
            if kind == "serverless":
                version = str(values.get("environment_version", ""))
                if version not in {"2", "3", "4", "5", "6"}:
                    problems.append("Select a serverless environment version from 2 to 6.")
                new["environment_version"] = version
            elif kind == "classic":
                spark_version = str(values.get("spark_version", "")).strip()
                node = str(values.get("node_type_id", "")).strip()
                try:
                    workers = int(values.get("num_workers", 1))
                except (TypeError, ValueError):
                    workers = -1
                if not classic_runtime_ok(spark_version):
                    problems.append("Type a Databricks Runtime version 15.4 or later, for example 16.4.x-scala2.12.")
                if not _NODE_TYPE.match(node):
                    problems.append("Type a node type, for example i3.xlarge.")
                if not 0 <= workers <= 100:
                    problems.append("The number of workers must be 0 to 100.")
                new.update({"spark_version": spark_version, "node_type_id": node, "num_workers": workers})
            else:
                problems.append("Select Serverless or Classic.")
        elif step == "warehouse":
            warehouse_id = str(values.get("warehouse_id", "")).strip()
            zone = str(values.get("time_zone", "")).strip()
            if not _WAREHOUSE.match(warehouse_id):
                problems.append("Select a SQL warehouse.")
            if zone not in available_timezones():
                problems.append("Select a valid time zone, for example Asia/Singapore.")
            if not problems:
                try:
                    self.ws.check_warehouse(warehouse_id)
                except Exception as error:  # noqa: BLE001 - show the reason to the admin
                    problems.append(f"The app cannot use this warehouse: {error}")
            new = {"warehouse_id": warehouse_id, "time_zone": zone}
        elif step == "ai":
            enabled = bool(values.get("enabled"))
            endpoint = str(values.get("endpoint", "")).strip()
            new = {"enabled": enabled, "endpoint": endpoint}
            if enabled:
                if not _ENDPOINT.match(endpoint):
                    problems.append("Type the name of a serving endpoint.")
                else:
                    try:
                        assistant.parse_json(self.ws.chat(endpoint, assistant.SYSTEM, 'Answer {"ok": true}'))
                    except Exception as error:  # noqa: BLE001 - show the reason to the admin
                        problems.append(f"The AI endpoint did not give a usable answer: {error}")
        else:
            raise UserError("Unknown setup step.")
        if not test_only:
            settings[step].update(new)
            settings[step]["done"] = not problems
            self.store.save_settings(settings)
        return {"passed": not problems, "problems": problems, "notes": notes}

    def _url(self, make, *parts) -> str:
        """A link to a workspace page, or "" when the workspace URL is not known."""
        if not self._host():
            return ""
        try:
            return make(*parts)
        except Exception:  # noqa: BLE001 - links are only a help
            return ""

    def _permit(self, kind: str, resource_id, plan: dict, user: str) -> None:
        """CAN VIEW on the job or pipeline for the owner of the ingestion and the app admins (best effort)."""
        viewers = {str(plan.get("created_by") or user)} | set(self.admins)
        try:
            self.ws.permit(kind, resource_id, viewers)
        except Exception:  # noqa: BLE001 - the load goes on without it
            LOG.warning("Could not give CAN VIEW on %s %s", kind, resource_id)

    def _host(self) -> str:
        """The workspace URL, for links to workspace pages. Empty when it is not known."""
        try:
            host = self.ws.host()
        except Exception:  # noqa: BLE001 - links are only a help
            return ""
        return host if isinstance(host, str) and host.startswith("https://") else ""

    def _require_ready(self) -> dict:
        info = self.settings()
        if not info["ready"]:
            raise UserError("Complete the required Setup steps first.")
        return info["settings"]

    def _ai(self) -> assistant.Chat:
        settings = self.store.settings()["ai"]
        if not settings.get("enabled") or not settings.get("done"):
            raise UserError("AI assistance is off. Turn it on in Setup step 4.")
        endpoint = settings["endpoint"]
        return lambda system, user: self.ws.chat(endpoint, system, user)

    # Browse ------------------------------------------------------------------

    def browse_catalogs(self) -> list[str]:
        return self.ws.list_catalogs()

    def browse_schemas(self, catalog: str) -> list[str]:
        if not IDENTIFIER.match(catalog or ""):
            raise UserError("Not a valid catalog name.")
        schemas = self.ws.list_schemas(catalog)
        if catalog.lower() == self.catalog.lower():
            schemas = [s for s in schemas if s.lower() not in ("app", "specs")]
        return schemas

    def browse_volumes(self, token: str, catalog: str, schema: str) -> list[str]:
        """The volumes of a schema that the signed-in user can read."""
        if not IDENTIFIER.match(catalog or "") or not IDENTIFIER.match(schema or ""):
            raise UserError("Not a valid catalog or schema name.")
        if catalog.lower() == self.catalog.lower() and schema.lower() in ("app", "specs"):
            return []
        if not token:
            raise Forbidden(NO_ACCESS_CHECK)
        readable = []
        for volume in self.ws.list_volumes(catalog, schema)[:200]:
            try:
                self._require_read(token, f"/Volumes/{catalog}/{schema}/{volume}/")
                readable.append(volume)
            except Forbidden:
                continue
        return readable

    def _browse_list(self, folder: str) -> list:
        """The items of a folder for browsing. A missing folder, a file or a very large folder is a message."""
        try:
            return self.storage.list_dir(folder.rstrip("/"))
        except (FileNotFoundError, NotADirectoryError) as error:
            raise UserError("The folder does not exist. It can be moved or removed. Select it again.") from error
        except TooManyEntries as error:
            raise UserError("The folder has too many items to show. Select a folder below it.") from error
        except PermissionError as error:
            raise UserError(
                "The app cannot read this volume. Ask the app admin to add it to LANDING_VOLUMES and deploy again."
            ) from error

    def folders(self, user: str, token: str, path: str) -> list[str]:
        folder = self._check_folder(path)
        self._require_read(token, folder)
        entries = self._browse_list(folder)
        return [e.name for e in entries if e.is_dir and not hidden(e.name)][:2000]

    def entries(self, user: str, token: str, path: str) -> dict:
        """The folders and files of one folder, for the column picker. Hidden names are left out."""
        folder = self._check_folder(path)
        self._require_read(token, folder)
        items = [e for e in self._browse_list(folder) if not hidden(e.name)]
        dirs = sorted(e.name for e in items if e.is_dir)
        files = sorted(((e.name, e.size) for e in items if not e.is_dir), key=lambda x: x[0])
        return {
            "folders": dirs[:MAX_PICKER_ENTRIES],
            "files": [{"name": n, "size": int(size or 0)} for n, size in files[:MAX_PICKER_ENTRIES]],
            "more": len(dirs) > MAX_PICKER_ENTRIES or len(files) > MAX_PICKER_ENTRIES,
        }

    # Scan --------------------------------------------------------------------

    def _purge(self) -> None:
        """Forget old scans and old drafts, so the memory of the app stays small."""
        now = time.time()
        for name, job in list(self.scans.items()):
            if job.state != "running" and now - job.created > SCAN_TTL_SECONDS:
                self.scans.pop(name, None)
        finished = sorted((j for j in self.scans.values() if j.state != "running"), key=lambda j: j.created)
        for job in finished[: max(0, len(self.scans) - MAX_KEPT_SCANS)]:
            self.scans.pop(job.name, None)
        for name in list(self.drafts):
            if now - self._touched.get(name, 0) > DRAFT_TTL_SECONDS and name not in self._claims:
                self.drafts.pop(name, None)
                self._touched.pop(name, None)
        if len(self.drafts) > MAX_DRAFTS:
            oldest = sorted(self.drafts, key=lambda n: self._touched.get(n, 0))
            for name in oldest[: len(self.drafts) - MAX_DRAFTS]:
                if name not in self._claims:
                    self.drafts.pop(name, None)
                    self._touched.pop(name, None)

    def start_scan(
        self, user: str, token: str, name: str, folder: str, editing: bool = False, selection: list[str] | None = None
    ) -> dict:
        settings = self._require_ready()
        folder = self._check_folder(folder)
        selection = _check_selection(selection or [])
        if editing and selection:
            raise UserError("A new scan of an ingestion reads its whole folder.")
        if editing:
            if name not in self._plan_names():
                raise UserError(f"There is no ingestion {name}.")
            self._require_owner(user, name)
            stored = self._stored_plan(name)
            if stored and stored["folder"] != folder:
                raise UserError("An ingestion keeps its landing folder. Make a new ingestion for another folder.")
        else:
            try:
                plan_ops.validate_ingestion_name(name, self._plan_names())
            except plan_ops.PlanError as error:
                raise UserError(str(error)) from error
            leftover = self._owner(name)
            if leftover and leftover.lower() != user.lower() and not self.is_admin(user):
                raise UserError(f"Another user is preparing an ingestion with the name {name}. Use another name.")
            # A first load whose result is not known can have loaded tables from its folder. They stay.
            earlier = self._previous(name)
            if earlier and earlier.get("folder") != folder:
                raise UserError(
                    f"The first load of {name} used the folder {earlier.get('folder')}. "
                    "Its tables can hold data. Select that folder, or use another name."
                )
        self._require_read(token, folder)
        for other_plan in self._other_plans(name):
            if plan_ops.folders_overlap(str(other_plan.get("folder", "")), folder):
                raise UserError(f"This folder is used by the ingestion {other_plan['name']}.")
        with self._guard:
            self._purge()
            running = [j for j in self.scans.values() if j.state == "running"]
            if len(running) >= MAX_RUNNING_SCANS:
                raise Busy("Two scans are running. Try again in a few minutes.")
            if any(j.user.lower() == user.lower() for j in running):
                raise Busy("Your other scan is running. Wait until it ends.")
            if any(j.name == name for j in running):
                raise Busy(f"A scan for {name} is running.")
            draft = self.drafts.get(name)
            if not editing and draft and str(draft.get("created_by", "")).lower() != user.lower():
                raise UserError(f"Another user is preparing an ingestion with the name {name}. Use another name.")
            job = ScanJob(name=name, folder=folder, user=user, selection=selection, editing=editing)
            self.scans[name] = job

        def work() -> None:
            try:

                def progress(count: int) -> None:
                    job.listed = count

                scanner = Scanner(self.storage, folder, progress=progress)
                result = scanner.run()
                job.result, job.scanner = result, scanner
                if result.too_large:
                    job.scanner = None
                    job.error = result.stop_message or TOO_LARGE_TEXT
                    job.state = "failed"  # last, so a reader that sees "failed" also sees the reason
                    return
                previous = self._previous(name)
                bronze = previous["bronze_schema"] if previous else settings["storage"]["bronze_schema"]
                draft = plan_ops.new_plan(name, result, bronze, previous)
                plan_ops.apply_selection(draft, job.selection)
                draft["created_by"] = (previous or {}).get("created_by") or user
                draft["known_folders"] = sorted(set(result.folders) | {i.rel_folder for i in result.inventory})
                self._mark_reloads(draft)
                with self._guard:
                    if name in self._claims:
                        raise UserError("A load of this ingestion started during the scan. Scan again when it ends.")
                    self.drafts[name] = draft
                    self._touched[name] = time.time()
                job.state = "done"
            except Exception as error:
                reference = uuid.uuid4().hex[:8]
                LOG.exception("Scan of %s failed, reference %s", name, reference)
                job.error = str(error) if isinstance(error, UserError) else f"The scan stopped. Reference {reference}."
                job.state = "failed"  # last, so a reader that sees "failed" also sees the reason

        threading.Thread(target=work, daemon=True).start()
        return {"name": name, "folder": folder}

    def scan_status(self, user: str, token: str, name: str) -> dict:
        job = self.scans.get(name)
        if not job:
            raise UserError("There is no scan for this ingestion. Start the scan again.")
        if job.user.lower() != user.lower() and not self.is_admin(user):
            raise Forbidden("Only the user who started this scan can see it.")
        data = {
            "name": name,
            "folder": job.folder,
            "state": job.state,
            "listed": job.listed,
            "error": job.error,
            "editing": job.editing,
        }
        if job.user.lower() == user.lower():
            data["selection"] = list(job.selection)  # "Scan again" sends the same ticked items
        if job.state == "done" and job.result:
            # The result has sample rows, so the user must be able to read the folder.
            self._require_read(token, job.folder)
            data["result"] = job.result.to_dict(with_samples=True)
        return data

    # Draft plan ------------------------------------------------------------------

    def draft(self, user: str, name: str) -> dict:
        self._require_owner(user, name)
        draft = self.drafts.get(name)
        if draft is None:
            stored = self._previous(name)
            if not stored:
                raise UserError("There is no plan for this ingestion. Start the scan again.")
            draft = copy.deepcopy(stored)
            self._mark_reloads(draft)
            with self._guard:
                draft = self.drafts.setdefault(name, draft)
        self._touched[name] = time.time()
        return draft

    def _pending_plans(self, name: str) -> list[dict]:
        """The plans of onboarding jobs whose result is not known, oldest first.

        Each of them can be the current specs, so the app keeps all of them until a load ends
        with success.
        """
        try:
            value = self.store.read(name, "plan.pending.json", []) or []
        except ValueError as error:
            raise UserError(f"The pending plans of {name} are not valid.") from error
        if isinstance(value, dict):
            value = [value] if value.get("tables") else []
        if not isinstance(value, list) or len(value) > MAX_PENDING:
            raise UserError(f"The pending plans of {name} are not valid.")
        for plan in value:
            try:
                if not isinstance(plan, dict):
                    raise plan_ops.PlanError("not a plan")
                plan_ops.validate_stored(plan, self._check_folder)
            except (plan_ops.PlanError, UserError) as error:
                raise UserError(f"The pending plan of {name} is not valid: {error}") from error
        return value

    def _pending_plan(self, name: str) -> dict | None:
        """All pending plans as one plan, or None.

        Each table has its newest form. A table that is included in any pending plan is included,
        because it can be in the specs.
        """
        plans = self._pending_plans(name)
        if not plans:
            return None
        merged = copy.deepcopy(plans[-1])
        tables: dict[str, dict] = {}
        included: set[str] = set()
        for plan in plans:
            for table in plan["tables"]:
                tables[table["dataset_id"]] = copy.deepcopy(table)
                if table.get("include"):
                    included.add(table["dataset_id"])
        for dataset_id in included:
            tables[dataset_id]["include"] = True
        merged["tables"] = list(tables.values())
        merged["next_flow_id"] = max(p.get("next_flow_id", 0) for p in plans)
        return merged

    def _previous(self, name: str) -> dict | None:
        """The plan that a new draft starts from.

        When the result of the last onboarding job is not known, the specs can have the stored
        plan or the pending plan. The draft then takes the tables of the pending plan (names,
        options, flow ids), and all its included tables count as loaded.
        """
        stored = self._stored_plan(name)
        pending = self._pending_plan(name)
        if not pending:
            return stored
        merged = copy.deepcopy(stored or pending)
        tables = {t["dataset_id"]: t for t in merged["tables"]}
        for table in pending["tables"]:
            item = copy.deepcopy(table)
            if item.get("include"):
                item["loaded"] = True
            tables[item["dataset_id"]] = item
        merged["tables"] = list(tables.values())
        merged["next_flow_id"] = max(merged.get("next_flow_id", 0), pending.get("next_flow_id", 0))
        return merged

    def _mark_reloads(self, draft: dict) -> None:
        """Mark the loaded tables whose reader options changed. The load reloads them in full.

        The app compares with the stored plan, and also with the pending plan when the result
        of the last onboarding job is not known, because the specs can have either one.
        """
        plans: list[dict] = []
        try:
            plans.append(self._stored_plan(draft["name"]) or {})
            plans.extend(self._pending_plans(draft["name"]))
        except UserError:
            plans.append({})

        def parse_options(table: dict) -> dict:
            # The file name filter only selects files. Auto Loader remembers the loaded files,
            # so a new filter does not need a reload. All other options change how rows are read.
            options = plan_ops.reader_options(table)
            options.pop("pathGlobFilter", None)
            return options

        befores = [{t["dataset_id"]: parse_options(t) for t in plan.get("tables", [])} for plan in plans]
        for table in draft["tables"]:
            changed = False
            if table.get("loaded"):
                now = parse_options(table)
                changed = any(
                    table["dataset_id"] in before and before[table["dataset_id"]] != now for before in befores
                )
            table["reload"] = changed
            if not changed and "reload" in table.get("confirmed", []):
                table["confirmed"] = [c for c in table["confirmed"] if c != "reload"]

    def draft_view(self, user: str, token: str, name: str) -> dict:
        draft = self.draft(user, name)
        # The view has sample rows, so the user must be able to read the folder.
        self._require_read(token, draft["folder"])
        tables = []
        samples = self._samples(name)
        for table in draft["tables"]:
            tables.append(
                {
                    **table,
                    "state": plan_ops.table_state(table),
                    "open_reasons": plan_ops.open_reasons(table),
                    "all_reasons": plan_ops.all_reasons(table),
                    "options": plan_ops.reader_options(table),
                    "sample_rows": samples.get(table["dataset_id"], []),
                }
            )
        included = [t for t in tables if t["include"]]
        return {
            "name": name,
            "folder": draft["folder"],
            "catalog": self.catalog,
            "bronze_schema": draft["bronze_schema"],
            "schedule": draft["schedule"],
            "tables": tables,
            "included": len(included),
            "ready": all(t["state"] == "ready" for t in included) and bool(included),
            "ai": bool(self.store.settings()["ai"].get("enabled")),
        }

    def _samples(self, name: str) -> dict[str, list]:
        job = self.scans.get(name)
        if not job or not job.result:
            return {}
        return {d.id: d.sample_rows for d in job.result.datasets}

    def change_table(self, user: str, token: str, name: str, dataset_id: str, changes: dict) -> dict:
        draft = self.draft(user, name)
        trial = copy.deepcopy(draft)
        try:
            for key, value in changes.items():
                if key == "table":
                    plan_ops.set_table_name(trial, dataset_id, str(value))
                elif key == "description":
                    plan_ops.set_description(trial, dataset_id, str(value))
                elif key == "include":
                    table = plan_ops.find_table(trial, dataset_id)
                    # A loaded table that never committed a file or a row holds no data, so it can leave.
                    # Review and the load check this again.
                    empty = not value and table.get("loaded") and not self._has_data(trial, table)
                    plan_ops.set_include(trial, dataset_id, bool(value), without_data=bool(empty))
                elif key == "infer_types":
                    plan_ops.set_infer_types(trial, dataset_id, bool(value))
                elif key == "bad_rows":
                    plan_ops.set_bad_rows(trial, dataset_id, str(value))
                elif key == "clustering" and isinstance(value, dict):
                    plan_ops.set_clustering(trial, dataset_id, str(value.get("mode")), list(value.get("columns") or []))
                elif key == "option" and isinstance(value, dict):
                    plan_ops.set_option(trial, dataset_id, str(value.get("key")), str(value.get("value")))
                elif key == "confirm" and isinstance(value, dict):
                    self._mark_reloads(trial)
                    plan_ops.confirm(trial, dataset_id, str(value.get("code")), bool(value.get("confirmed", True)))
                else:
                    raise UserError(f"Unknown change {key}.")
        except plan_ops.PlanError as error:
            raise UserError(str(error)) from error
        self._mark_reloads(trial)
        self._save_draft(name, trial)
        return self.draft_view(user, token, name)

    def _has_data(self, plan: dict, table: dict) -> bool:
        """True when the table has committed files or rows, or when the app cannot tell."""
        try:
            state = self.ws.file_state(self._warehouse(), plan["bronze_schema"], [table["table"]])
            if any(row.committed is not None for row in state.get(table["table"], [])):
                return True
            # The lookup uses this table only, so a table that is missing from the plan is counted too.
            flows = self._flows_by_table(plan["name"], {**plan, "tables": [table]})
        except Exception:  # noqa: BLE001 - when the app cannot tell, the table keeps its data
            LOG.warning("Could not check the data of %s", table["table"])
            return True
        return any(by_table.get(table["table"], {}).get("rows", 0) > 0 for by_table in flows.values())

    def _save_draft(self, name: str, draft: dict) -> None:
        with self._guard:
            if name in self._claims:
                raise Busy("A load of this ingestion is starting. Wait until it ends.")
            self.drafts[name] = draft
            self._touched[name] = time.time()

    def sample(self, user: str, token: str, name: str, dataset_id: str) -> dict:
        draft = self.draft(user, name)
        self._require_read(token, draft["folder"])
        table = plan_ops.find_table(draft, dataset_id)
        job = self.scans.get(name)
        dataset = next((d for d in job.result.datasets if d.id == dataset_id), None) if job and job.result else None
        if dataset is None:
            return {"columns": table["columns"], "rows": [], "note": "Scan again to see sample rows."}
        raw = job.scanner.raw_sample(dataset.sample_file or "") if job.scanner else None
        if raw is not None and table["format"] == "xml":
            options = plan_ops.reader_options(table)
            columns, rows, note = xml_sample(raw, options.get("encoding", "UTF-8"), options.get("rowTag", ""))
            return {"columns": columns, "rows": rows, "note": note, "head": xml_head(raw)}
        if raw is None or table["format"] not in ("csv", "text"):
            return {"columns": dataset.columns, "rows": dataset.sample_rows, "note": ""}
        options = plan_ops.reader_options(table)
        encoding = options.get("encoding", "UTF-8")
        delimiter = options.get("sep") if table["format"] == "csv" else None
        columns, rows = parse_sample(raw, encoding, delimiter, options.get("header") == "true")
        return {"columns": columns, "rows": rows, "note": ""}

    def set_schedule(self, user: str, name: str, mode: str, at: str) -> dict:
        trial = copy.deepcopy(self.draft(user, name))
        try:
            plan_ops.set_schedule(trial, mode, at)
        except plan_ops.PlanError as error:
            raise UserError(str(error)) from error
        self._save_draft(name, trial)
        return self.review(user, name)

    # AI on the draft -------------------------------------------------------------

    def ai_suggest(self, user: str, name: str) -> dict:
        return self._ai_changes(user, name, assistant.suggest_prompt(self.draft(user, name)))

    def ai_request(self, user: str, name: str, request: str) -> dict:
        if not request or not request.strip():
            raise UserError("Type a request.")
        return self._ai_changes(user, name, assistant.change_prompt(self.draft(user, name), request))

    def _ai_changes(self, user: str, name: str, prompt: str) -> dict:
        chat = self._ai()
        try:
            return assistant.check_changes(self.draft(user, name), assistant.run(chat, prompt))
        except assistant.AiError as error:
            raise UserError(str(error)) from error

    def ai_apply(self, user: str, token: str, name: str, changes: list[dict]) -> dict:
        trial = copy.deepcopy(self.draft(user, name))
        try:
            assistant.apply_changes(trial, changes)
        except plan_ops.PlanError as error:
            raise UserError(str(error)) from error
        self._mark_reloads(trial)
        self._save_draft(name, trial)
        return self.draft_view(user, token, name)

    # Review and load -------------------------------------------------------------

    def _subfolders(self, table: dict) -> list[str]:
        """Sub-folders of a table folder that are not partition folders. Auto Loader reads them too."""
        base = table["folder"].rstrip("/")
        found: list[str] = []
        stack = [base]
        listings = 0
        while stack and listings < MAX_SUBFOLDER_LISTINGS:
            path = stack.pop()
            listings += 1
            try:
                listing = self.storage.list_dir(path)
            except FileNotFoundError:
                continue
            for entry in listing:
                if not entry.is_dir or hidden(entry.name):
                    continue
                if PARTITION.match(entry.name):
                    stack.append(entry.path)
                else:
                    found.append(entry.path[len(base) :].strip("/") + "/")
        return sorted(found)

    def _folder_checks(self, tables: list[dict]) -> tuple[list[str], list[str]]:
        """Sub-folders that Auto Loader would also read, and files that two tables would read.

        The sheets of one workbook are the only tables that may read the same files.
        """
        nested: list[str] = []
        shared: list[str] = []
        by_folder: dict[str, list[dict]] = {}
        for table in tables:
            by_folder.setdefault(table["folder"], []).append(table)
            try:
                folders = self._subfolders(table)
            except Exception:  # noqa: BLE001 - a folder that cannot be listed fails the check
                folders = ["(cannot list)"]
            if folders:
                nested.append(f"{table['table']}: {', '.join(folders[:3])}")
        for folder, group in by_folder.items():
            if len(group) < 2:
                continue
            try:
                entries = table_files(self.storage, folder, None)[0]
            except Exception:  # noqa: BLE001 - a folder that cannot be listed fails the check
                shared.append(f"{folder} (cannot list)")
                continue
            for entry in entries:
                readers = [t for t in group if t.get("glob") and globs.match(entry.name, t["glob"])]
                workbook = len(readers) > 1 and all(t["format"] == "excel" and t.get("sheet") for t in readers)
                workbook = workbook and len({t["glob"] for t in readers}) == 1
                if len(readers) > 1 and not workbook:
                    shared.append(f"{entry.name}: {', '.join(t['table'] for t in readers)}")
                    if len(shared) >= 10:
                        return nested, shared
        return nested, shared

    def _other_plans(self, name: str) -> list[dict]:
        """The plans of the other ingestions, also the pending plan of a first load with an unknown result."""
        plans = []
        for other in self.store.ingestion_names():
            if other == name:
                continue
            # A file that cannot be read or checked stops the check, so that ingestion stays safe.
            stored = self._stored_plan(other)
            if stored:
                plans.append(stored)
            pending = self._pending_plan(other)
            if pending:
                plans.append(pending)
        return plans

    def _leaving_with_data(self, name: str, plan: dict) -> list[str] | None:
        """Tables that leave the specs with this load but hold data. None when the app cannot tell."""
        in_specs: set[str] = set()
        for read in (self._stored_plan, self._pending_plan):
            try:
                in_specs |= {t["dataset_id"] for t in (read(name) or {}).get("tables", []) if t.get("include")}
            except UserError:
                return None
        included = {t["dataset_id"] for t in plan["tables"] if t.get("include")}
        # A table of the specs that is left out, or that is missing from this plan, leaves the specs.
        by_id: dict[str, dict] = {}
        for read in (self._stored_plan, self._pending_plan):
            for table in (read(name) or {}).get("tables", []):
                by_id.setdefault(table["dataset_id"], table)
        for table in plan["tables"]:
            by_id[table["dataset_id"]] = table
        leaving = [by_id[i] for i in sorted(in_specs - included)]
        if not leaving:
            return []
        resources = self._resources(name)
        try:
            if resources.get("pipeline_id"):
                updates = self.ws.list_updates(resources["pipeline_id"])
                if any(u["state"] not in FINAL_STATES for u in updates):
                    return None
            # A scheduled run that passed its check task can still start the pipeline with the old specs.
            if resources.get("schedule_job_id") and self.ws.active_runs(resources["schedule_job_id"]):
                return None
        except Exception:  # noqa: BLE001 - the check fails when the app cannot tell
            return None
        return [t["table"] for t in leaving if self._has_data(plan, t)]

    def _claimed_by_others(self, name: str) -> list[dict]:
        return [c for n, c in self._claims.items() if n != name]

    def review(self, user: str, name: str) -> dict:
        return self._review_plan(name, self.draft(user, name))

    def _review_plan(self, name: str, draft: dict) -> dict:
        others = self._other_plans(name) + self._claimed_by_others(name)
        readable = True
        try:
            self.storage.list_dir(draft["folder"].rstrip("/"))
        except Exception:  # noqa: BLE001 - the check shows Failed
            readable = False
        checks = plan_ops.checks(draft, others, readable)
        try:
            plan_ops.validate_stored(draft, self._check_folder)
            stored_ok, problem = True, ""
        except (plan_ops.PlanError, UserError) as error:
            stored_ok, problem = False, str(error)
        checks.append({"code": "plan", "text": "The plan can be saved", "passed": stored_ok, "detail": problem})
        if draft["bronze_schema"].lower() in plan_ops.RESERVED_SCHEMAS:
            checks.append(
                {"code": "schema", "text": "The bronze schema is allowed", "passed": False, "detail": "reserved"}
            )
        nested: list[str] = []
        shared: list[str] = []
        if readable:
            nested, shared = self._folder_checks([t for t in draft["tables"] if t.get("include")])
        checks.append(
            {
                "code": "subfolders",
                "text": "Table folders have no other sub-folders",
                "passed": not nested,
                "detail": "; ".join(nested[:10]),
            }
        )
        checks.append(
            {
                "code": "shared_files",
                "text": "No file goes to two tables",
                "passed": not shared,
                "detail": "; ".join(shared[:10]),
            }
        )
        leaving = self._leaving_with_data(name, draft)
        checks.append(
            {
                "code": "leaving",
                "text": "Tables that leave the ingestion hold no data",
                "passed": leaving == [],
                "detail": "the app cannot check it now, or a run is going" if leaving is None else ", ".join(leaving),
            }
        )
        reloads = [t for t in draft["tables"] if t.get("include") and (t.get("reload") or t.get("reload_pending"))]
        if reloads:
            missing = self._missing_loaded(draft, reloads)
            lost = {t: n for t, n in (missing or {}).items() if n}
            checks.append(
                {
                    "code": "reload_files",
                    "text": "Tables that reload still have all their loaded files",
                    "passed": missing is not None and not lost,
                    "detail": "the app cannot read the file state"
                    if missing is None
                    else ", ".join(f"{t}: {n} files are gone" for t, n in sorted(lost.items())),
                }
            )
        preview = copy.deepcopy(draft)
        included = [t for t in preview["tables"] if t.get("include")]
        folders = {t["folder"] for t in included}
        target = f"{self.catalog}.{draft['bronze_schema']}"
        return {
            "name": name,
            "sentence": f"Load {len(included)} tables from {len(folders)} folders into {target}",
            "checks": checks,
            "passed": all(c["passed"] for c in checks),
            "schedule": draft["schedule"],
            "reload": sorted(t["table"] for t in included if t.get("reload")),
            "onboarding": onboarding_json(preview, self.catalog),
        }

    def _loading(self, name: str) -> bool:
        task = self.tasks.get(name)
        return bool(task and task.state == "running") or name in self._claims

    def _qualified(self, schema: str, table: str) -> str:
        return f"{self.catalog}.{schema}.{table}"

    def load(self, user: str, token: str, name: str, reload_tables: list[str] | None = None) -> dict:
        settings = self._require_ready()
        draft = self.draft(user, name)
        self._require_read(token, draft["folder"])
        with self._guard:
            # Claim first. From now on the draft cannot change, and other loads see this claim.
            if self._loading(name):
                raise Busy("A load of this ingestion is running.")
            plan = copy.deepcopy(self.drafts.get(name) or draft)
            # The stored plan knows which reloads are still pending. An older draft can be out of date.
            try:
                stored = self.store.read(name, "plan.json") if name in self.store.ingestion_names() else None
            except ValueError as error:
                raise UserError(f"The stored plan of {name} cannot be read. Ask the app admin.") from error
            pending_now = {t["dataset_id"]: bool(t.get("reload_pending")) for t in (stored or {}).get("tables", [])}
            for table in plan["tables"]:
                if table["dataset_id"] in pending_now:
                    table["reload_pending"] = pending_now[table["dataset_id"]]
            self._claims[name] = {
                "name": name,
                "folder": plan["folder"],
                "bronze_schema": plan["bronze_schema"],
                "tables": [{"table": t["table"], "include": True} for t in plan["tables"] if t.get("include")],
            }
        try:
            # The review checks the same copy of the plan that the load writes.
            review = self._review_plan(name, plan)
            if not review["passed"]:
                raise UserError("Some checks did not pass. Open Review to see them.")
        except BaseException:
            with self._guard:
                self._claims.pop(name, None)
            raise
        with self._guard:
            task = LoadTask(name=name)
            self.tasks[name] = task
        plan["updated_at"] = plan_ops.now_iso()
        plan["updated_by"] = user
        selection = sorted(
            set(reload_tables or [])
            | {t["table"] for t in plan["tables"] if t.get("include") and (t.get("reload") or t.get("reload_pending"))}
        )
        threading.Thread(target=self._load_work, args=(task, plan, settings, selection, user), daemon=True).start()
        return {"name": name}

    def _wait_for_job(self, run_id: int) -> None:
        deadline = time.time() + JOB_TIMEOUT_SECONDS
        failures = 0
        try:
            while True:
                try:
                    state, message = self.ws.job_run_state(run_id)
                    failures = 0
                except Exception:
                    # A short error of the Jobs API must not stop a job that runs well.
                    failures += 1
                    if failures >= STATUS_RETRIES:
                        raise
                    time.sleep(POLL_SECONDS)
                    continue
                if state == "SUCCESS":
                    return
                if state == "FAILED":
                    # The run can fail after it wrote the specs, so the specs are not known.
                    raise UserError(f"The onboarding job failed: {message[:1500]}")
                if state == "UNKNOWN":
                    raise UserError(f"The result of the onboarding job is not known. {message[:500]}")
                if time.time() > deadline:
                    raise UserError("The onboarding job did not finish in one hour. The app stopped it.")
                time.sleep(POLL_SECONDS)
        except UserError as error:
            if "did not finish" in str(error):
                self._cancel(run_id)
            raise
        except BaseException:
            self._cancel(run_id)
            raise

    def _cancel(self, run_id: int) -> None:
        try:
            self.ws.cancel_run(run_id)
        except Exception:
            LOG.exception("Could not stop the onboarding run %s", run_id)

    def _load_work(self, task: LoadTask, plan: dict, settings: dict, selection: list[str], user: str) -> None:
        name = plan["name"]
        with self._lock(f"{name}:load"):
            step = None
            job_started = False
            earlier: list[dict] | None = None
            try:
                step = task.step("file", "Onboarding file written")
                plan.setdefault("time_zone", settings["warehouse"]["time_zone"])
                rows = onboarding_rows(plan, self.catalog)  # gives the flow ids to new tables
                # The plan must pass the same checks as a stored plan, before the app writes anything.
                try:
                    plan_ops.validate_stored(plan, self._check_folder)
                except plan_ops.PlanError as error:
                    raise UserError(f"The plan cannot be saved: {error}") from error
                text = onboarding_json(plan, self.catalog)
                if len(rows) != sum(1 for t in plan["tables"] if t.get("include")):
                    raise UserError("The onboarding file does not match the plan.")
                resources = self._resources(name)
                if resources.get("job_id") and self.ws.active_runs(resources["job_id"]):
                    raise JobBusy("An earlier onboarding run of this ingestion has not ended. Wait, then load again.")
                # If the job result is not known later, the next load treats these tables as loaded.
                # Earlier pending plans stay, because the specs can still be one of them.
                earlier = self._pending_plans(name)
                if len(earlier) >= MAX_PENDING:
                    earlier = None  # the list stays as it is
                    raise JobBusy(
                        "Too many loads of this ingestion have an unknown result. The app admin must compare the "
                        "DataflowSpec table with the plans in plan.pending.json, and then remove the old plans."
                    )
                self.store.write(name, "plan.pending.json", [*earlier, plan])
                self.store.write(name, "onboarding.pending.json", text)
                resources = self._resources(name)
                resources.setdefault("created_by", plan.get("created_by") or user)
                self.store.write(name, "resources.json", resources)
                step["state"] = "done"

                step = task.step("specs", "Specs loaded")
                path = f"{self.ws.state_root()}/ingestions/{name}/onboarding.pending.json"
                job_id = self.ws.ensure_onboarding_job(name, path, settings["compute"], resources.get("job_id"))
                resources["job_id"] = job_id
                self.store.write(name, "resources.json", resources)
                self._permit("job", job_id, plan, user)
                # Check again just before the specs change: data can arrive while the load starts.
                leaving = self._leaving_with_data(name, plan)
                if leaving is None or leaving:
                    raise UserError(
                        "A table that leaves the ingestion holds data now, or the app cannot check it: "
                        + (", ".join(leaving) if leaving else "a run is going")
                        + ". Open Review."
                    )
                # From here the run can exist, also when run_job raises, so the result is not known.
                job_started = True
                run_id = self.ws.run_job(job_id)
                step["url"] = self._url(self.ws.job_url, job_id, run_id)
                self._wait_for_job(run_id)
                # The specs now match the plan, so the plan becomes the current one.
                plan["specs_at"] = int(time.time() * 1000)
                for table in plan["tables"]:
                    # Included tables are now in the specs. A table that left is not in the specs any more.
                    table["loaded"] = bool(table.get("include"))
                    # The reload stays pending until a run that refreshes the table completes.
                    table["reload_pending"] = table["table"] in selection and bool(table.get("include"))
                    table["reload"] = False
                    table["confirmed"] = [c for c in table.get("confirmed", []) if c != "reload"]
                self.store.write(name, "plan.json", plan)
                self.store.write(name, "onboarding.json", text)
                self.store.write(name, "plan.pending.json", [])
                step["state"] = "done"

                step = task.step("pipeline", "Pipeline updated" if resources.get("pipeline_id") else "Pipeline created")
                # An ingestion keeps the time zone of its first load, so its rows are read the same way.
                pipeline_settings = copy.deepcopy(settings)
                pipeline_settings["warehouse"]["time_zone"] = plan["time_zone"]
                pipeline_id = self.ws.ensure_pipeline(
                    name, plan["bronze_schema"], pipeline_settings, resources.get("pipeline_id")
                )
                resources["pipeline_id"] = pipeline_id
                self.store.write(name, "resources.json", resources)
                step["url"] = self._url(self.ws.pipeline_url, pipeline_id)
                self._permit("pipeline", pipeline_id, plan, user)
                resources["schedule_job_id"] = self.ws.ensure_schedule(
                    name,
                    pipeline_id,
                    plan["schedule"],
                    plan["time_zone"],
                    resources.get("schedule_job_id"),
                    settings["compute"],
                )
                self.store.write(name, "resources.json", resources)
                step["state"] = "done"

                step = task.step("run", "Run started")
                tables = [self._qualified(plan["bronze_schema"], t) for t in selection] or None
                task.selection = list(selection)
                if tables:
                    self._snapshot(name)
                task.update_id = self.ws.start_update(pipeline_id, tables=tables)
                step["url"] = self._url(self.ws.update_url, pipeline_id, task.update_id)
                step["state"] = "done"
                with self._guard:
                    self.drafts.pop(name, None)
                self._monitor_cache.pop(name, None)
                # Last: a reader that sees "done" also sees all the state above.
                task.state = "done"
            except Exception as error:  # noqa: BLE001 - the task shows the reason
                if step is not None:
                    step["state"] = "failed"
                task.error = _safe_message(error, f"Load of {name}")
                task.busy = isinstance(error, Busy)
                if earlier is not None and not job_started and not isinstance(error, JobBusy):
                    # The result of this job is known: the specs did not change. The earlier pending
                    # plans stay, because the specs can still be one of them.
                    try:
                        self.store.write(name, "plan.pending.json", earlier)
                    except Exception:
                        LOG.exception("Could not write the pending plans of %s", name)
                elif job_started:
                    # The result is not known: a draft from before would not show the tables of this load.
                    with self._guard:
                        self.drafts.pop(name, None)
                # Last: a reader that sees "failed" also sees the pending plans as they stay.
                task.state = "failed"
            finally:
                with self._guard:
                    self._claims.pop(name, None)

    def run_status(self, user: str, name: str) -> dict:
        self._require_owner(user, name)
        task = self.tasks.get(name)
        plan = self._stored_plan(name) or self.drafts.get(name) or self._pending_plan(name)
        if not plan:
            raise UserError("There is no ingestion with this name.")
        resources = self._resources(name)
        tables = [t for t in plan["tables"] if t.get("include")]
        lines = [{"table": t["table"], "state": "Waiting", "rows": 0} for t in tables]
        update_state = ""
        if task and task.update_id and resources.get("pipeline_id"):
            listed = sorted(self.ws.list_updates(resources["pipeline_id"]), key=lambda u: u["creation_time"])
            stored = self._stored_plan(name)
            if stored and any(t.get("reload_pending") for t in stored["tables"]):
                self._clear_reloads(name, stored, listed)
            updates = {u["update_id"]: u for u in listed}
            update_state = updates.get(task.update_id, {}).get("state", "")
            flows = self._flows_by_table(name, plan).get(task.update_id, {})
            selection = set(task.selection)
            for line in lines:
                flow = flows.get(line["table"], {})
                line["rows"] = flow.get("rows", 0)
                final = flow.get("status", "")
                if selection and line["table"] not in selection:
                    line["state"] = "Not in this run"
                elif final == "COMPLETED":
                    line["state"] = "Loaded"
                elif final == "FAILED":
                    line["state"] = "Failed"
                elif final == "STOPPED" or update_state == "CANCELED":
                    line["state"] = "Stopped"
                elif update_state == "COMPLETED":
                    line["state"] = "Done"
                elif update_state == "FAILED":
                    line["state"] = "Failed"
                elif flow:
                    line["state"] = "Loading"
        return {
            "name": name,
            "task": None
            if not task
            else {"state": task.state, "error": task.error, "busy": task.busy, "steps": task.steps},
            "update_state": update_state,
            "pipeline": f"ingest_studio_{name}",
            "pipeline_url": self._url(self.ws.pipeline_url, resources["pipeline_id"])
            if resources.get("pipeline_id")
            else "",
            "has_pipeline": bool(resources.get("pipeline_id")),
            "tables": lines,
            "started": task.started if task else None,
        }

    # Monitor -------------------------------------------------------------------

    def _warehouse(self) -> str:
        return self.store.settings()["warehouse"].get("warehouse_id") or self.default_warehouse

    def _flows_by_table(self, name: str, plan: dict) -> dict[str, dict[str, dict]]:
        """Event log flows mapped to table names: {update_id: {table: {rows, started, status}}}.

        A flow matches a table only when its full name is the table of this ingestion.
        """
        flows = self.ws.flow_rows(self._warehouse(), name)
        names = {t["table"] for t in plan["tables"]}
        result: dict[str, dict[str, dict]] = {}
        for update_id, by_flow in flows.items():
            for flow, info in by_flow.items():
                table = _table_part(flow, self.catalog, plan["bronze_schema"])
                if table in names:
                    result.setdefault(update_id, {})[table] = info
        return result

    def _new_folders(self, name: str, plan: dict) -> list[str]:
        cached = self._folder_cache.get(name)
        if cached and time.time() - cached[0] < FOLDER_CHECK_SECONDS:
            return cached[1]
        known = set(plan.get("known_folders", []))
        try:
            found = [f for f in folders_with_files(self.storage, plan["folder"]) if f not in known]
        except Exception:  # noqa: BLE001 - the folder check is a hint only
            found = []
        self._folder_cache[name] = (time.time(), found)
        return found

    def monitor_list(self) -> list[dict]:
        items = []
        for plan in self.store.plans():
            name = plan.get("name", "")
            try:
                plan_ops.validate_stored(plan, self._check_folder)
            except (plan_ops.PlanError, UserError):
                continue
            try:
                cached = self.store.read(name, "runs.json", {}) or {}
            except ValueError:
                cached = {}
            if any(t.get("reload_pending") for t in plan["tables"]):
                try:
                    pipeline_id = self._resources(name).get("pipeline_id")
                    if pipeline_id:
                        listed = sorted(self.ws.list_updates(pipeline_id), key=lambda u: u["creation_time"])
                        self._clear_reloads(name, plan, listed)
                except Exception:  # noqa: BLE001 - Monitor of the ingestion shows the problem
                    LOG.warning("Could not check the pending reloads of %s", name)
            badge, kind = cached.get("badge"), cached.get("badge_kind")
            if not isinstance(badge, str) or len(badge) > 60 or kind not in BADGE_KINDS:
                badge, kind = "Not checked yet", "skip"
            items.append({"name": name, "folder": plan["folder"], "badge": badge, "badge_kind": kind})
        return sorted(items, key=lambda i: i["name"])

    def monitor(self, name: str, fresh: bool = False) -> dict:
        plan = self._stored_plan(name)
        if not plan:
            raise UserError("There is no ingestion with this name.")
        cached = self._monitor_cache.get(name)
        if cached and not fresh and time.time() - cached[0] < self.monitor_cache_seconds:
            return cached[1]
        lock = self._lock(f"{name}:monitor")
        if not lock.acquire(blocking=False):
            if cached:
                return cached[1]
            raise Busy("Monitor is busy with this ingestion. Try again in a moment.")
        try:
            result = self._monitor(name, plan)
            self._monitor_cache[name] = (time.time(), result)
            return result
        finally:
            lock.release()

    def _snapshot(self, name: str) -> None:
        """Keep the file counts of the finished runs before a new update starts.

        A full refresh replaces the file state of its tables, so the counts of earlier runs
        must be kept first. A failure here does not stop the run.
        """
        try:
            self.monitor(name, fresh=True)
        except Exception:
            LOG.exception("Could not keep the run counts of %s", name)

    def _missing_loaded(self, plan: dict, tables: list[dict]) -> dict[str, int] | None:
        """For each table: loaded files that are no longer in the folder. None when the app cannot know."""
        try:
            state = self.ws.file_state(self._warehouse(), plan["bronze_schema"], [t["table"] for t in tables])
            files = {t["table"]: table_files(self.storage, t["folder"], t.get("glob"))[0] for t in tables}
        except Exception:
            LOG.exception("Could not check the loaded files of %s", plan["name"])
            return None
        result = compare(files, state)
        if result["unknown_tables"]:
            return None
        return {t: v["missing"] for t, v in result["tables"].items()}

    def _clear_reloads(self, name: str, plan: dict, updates: list[dict]) -> dict:
        """Clear the pending reload of a table when a run that refreshes it has completed."""
        pending = [t for t in plan["tables"] if t.get("reload_pending")]
        if not pending:
            return plan
        since = plan.get("specs_at") or plan_ops.iso_millis(plan.get("updated_at"))
        done = set()
        for update in updates:
            if update["state"] != "COMPLETED" or update["creation_time"] < since:
                continue
            names = {_table_part(x, self.catalog, plan["bronze_schema"]) for x in update["full_refresh_selection"]}
            done |= {t["table"] for t in pending if update["full_refresh"] or t["table"] in names}
        if not done:
            return plan
        lock = self._lock(f"{name}:load")
        if not lock.acquire(blocking=False):
            return plan
        try:
            current = self._stored_plan(name) or plan
            if current is not plan:
                # The plan can have changed since it was read. Use its own time and its own flags.
                return self._clear_reloads_in(name, current, updates)
            return self._clear_reloads_in(name, plan, updates)
        finally:
            lock.release()

    def _clear_reloads_in(self, name: str, plan: dict, updates: list[dict]) -> dict:
        """Clear the flags of the tables that a completed refresh after the specs time reloaded. Write the plan."""
        since = plan.get("specs_at") or plan_ops.iso_millis(plan.get("updated_at"))
        done = set()
        pending = [t for t in plan["tables"] if t.get("reload_pending")]
        for update in updates:
            if update["state"] != "COMPLETED" or update["creation_time"] < since:
                continue
            names = {_table_part(x, self.catalog, plan["bronze_schema"]) for x in update["full_refresh_selection"]}
            done |= {t["table"] for t in pending if update["full_refresh"] or t["table"] in names}
        if done:
            for table in plan["tables"]:
                if table["table"] in done:
                    table["reload_pending"] = False
            self.store.write(name, "plan.json", plan)
        return plan

    def _unread(self, plan: dict) -> list[str]:
        """Files in the table folders that no table reads and that the last scan did not list."""
        known = set(plan.get("known_unread", []))
        found: list[str] = []
        folders = {t["folder"] for t in plan["tables"]}
        for folder in sorted(folders):
            readers = [t for t in plan["tables"] if t["folder"] == folder and t.get("glob")]
            try:
                entries = table_files(self.storage, folder, None)[0]
            except Exception:  # noqa: BLE001 - this is a hint only
                LOG.warning("Could not list %s for files that no table reads", folder)
                continue
            for entry in entries:
                rel = entry.path[len(plan["folder"].rstrip("/")) :].lstrip("/")
                if rel in known or any(globs.match(entry.name, t["glob"]) for t in readers):
                    continue
                found.append(rel)
                if len(found) >= 1000:
                    return found
        return found

    def _monitor(self, name: str, plan: dict) -> dict:
        resources = self._resources(name)
        try:
            cached = self.store.read(name, "runs.json", {}) or {}
        except ValueError:
            cached = {}
        recorded: dict = cached.get("files", {}) if isinstance(cached.get("files"), dict) else {}
        recorded = {k: v for k, v in recorded.items() if _valid_counts(v)}
        pipeline_id = resources.get("pipeline_id")
        problems: list[str] = []
        included = [t for t in plan["tables"] if t.get("include")]
        table_names = [t["table"] for t in included]
        # The file state is read before the runs are listed. So a run that starts in between has
        # no commits in this state, and the commits of a listed run are complete.
        # Runs that ended before the file state is read have all their commits in it. Only these runs
        # get kept counts.
        ended_before = (
            {u["update_id"] for u in self.ws.list_updates(pipeline_id) if u["state"] in FINAL_STATES}
            if pipeline_id
            else set()
        )
        state = None
        if pipeline_id:
            try:
                state = self.ws.file_state(self._warehouse(), plan["bronze_schema"], table_names)
            except Exception as error:  # noqa: BLE001 - Monitor shows the other facts
                problems.append(
                    _safe_message(error, f"File state of {name}", "The app cannot read the file state of the tables")
                )
        updates = [u for u in self.ws.list_updates(pipeline_id) if not u["validate_only"]] if pipeline_id else []
        updates.sort(key=lambda u: (u["creation_time"], u["update_id"]))
        if not updates:
            state = None
        plan = self._clear_reloads(name, plan, updates)
        included = [t for t in plan["tables"] if t.get("include")]
        flows_by_update: dict = {}
        if updates:
            try:
                flows_by_update = self._flows_by_table(name, plan)
            except Exception as error:  # noqa: BLE001 - Monitor shows the other facts
                problems.append(_safe_message(error, f"Event log of {name}", "The app cannot read the event log"))
        files: dict[str, list] = {}
        subfolders: list[dict] = []
        for table in included:
            try:
                self.storage.list_dir(table["folder"].rstrip("/"))
            except FileNotFoundError:
                problems.append(f"The folder of {table['table']} is missing: {table['folder']}")
            except Exception:  # noqa: BLE001 - the listing below shows the problem
                LOG.warning("Could not check the folder %s", table["folder"])
            try:
                entries, extra = table_files(self.storage, table["folder"], table.get("glob"))
            except TooManyFiles:
                entries, extra = [], []
                problems.append(f"The folder of {table['table']} has too many files to check here.")
            except Exception as error:  # noqa: BLE001 - Monitor shows the other facts
                entries, extra = [], []
                problems.append(_safe_message(error, f"Listing of {table['folder']}", "The app cannot list a folder"))
            files[table["table"]] = entries
            if extra:
                subfolders.append({"table": table["table"], "folders": extra[:20]})

        comparison = compare(files, state) if state is not None else None
        unknown = set(comparison["unknown_tables"]) if comparison else set(table_names)
        if comparison and unknown:
            problems.append(
                "The file state of these tables does not match the folder, so their files are not known: "
                + ", ".join(sorted(unknown))
            )
        per_run = run_files(state, updates) if state is not None else {}

        refreshed_later: dict[str, set[str]] = {}
        later: set[str] = set()
        for update in reversed(updates):
            refreshed_later[update["update_id"]] = set(later)
            if update["full_refresh"]:
                later |= set(table_names)
            later |= {_table_part(x, self.catalog, plan["bronze_schema"]) for x in update["full_refresh_selection"]}

        runs = []
        for number, update in enumerate(updates, start=1):
            update_id = update["update_id"]
            flows = flows_by_update.get(update_id, {})
            selection = sorted(
                {
                    n
                    for n in (
                        _table_part(x, self.catalog, plan["bronze_schema"]) for x in update["full_refresh_selection"]
                    )
                    if n in table_names
                }
            )
            reloaded = table_names if update["full_refresh"] else selection
            info = recorded.get(update_id)
            if info is None and update_id in per_run and comparison is not None:
                info = copy.deepcopy(per_run[update_id])
                # A later full refresh replaced the state of these tables, so their counts are not known.
                lost = (refreshed_later[update_id] | unknown) & set(table_names)
                info["unknown"] = sorted(lost)
                if update_id in ended_before and not lost:
                    recorded[update_id] = info
            file_counts = (info or {}).get("tables", {})
            not_known = set((info or {}).get("unknown", [])) if info else set(table_names)
            names = set(flows) | set(file_counts)
            if selection:
                names &= set(selection)
            tables = {
                t: {"rows": flows.get(t, {}).get("rows", 0), "files": None if t in not_known else file_counts.get(t, 0)}
                for t in sorted(names)
            }
            runs.append(
                {
                    "number": number,
                    "update_id": update_id,
                    "url": self._url(self.ws.update_url, pipeline_id, update_id) if pipeline_id else "",
                    "started": update["creation_time"],
                    "state": _run_state(update["state"], sum(v["rows"] for v in tables.values())),
                    "tables": tables,
                    "reloaded": reloaded,
                    "unique_files": None if (not info or not_known & names) else info.get("unique"),
                }
            )
        detailed = run_details(runs)
        for run in detailed:
            run["totals"]["files"] = run.get("unique_files")

        totals: dict[str, int] = {}
        for run in detailed:
            for line in run["lines"]:
                if line["type"] == "Reloaded":
                    totals[line["table"]] = line["rows"]
                else:
                    totals[line["table"]] = totals.get(line["table"], 0) + line["rows"]
        new_folders = self._new_folders(name, plan)
        unread = self._unread(plan)
        pending = sorted(t["table"] for t in included if t.get("reload_pending"))
        latest = detailed[-1] if detailed else None
        changed = comparison["changed"] if comparison else []
        new = comparison["new"] if comparison else []
        if self._loading(name) or (latest and latest["state"] == "Running"):
            badge, kind = "Running", "run"
        elif subfolders:
            badge, kind = "Sub-folder found", "block"
        elif pending:
            badge, kind = "Reload waiting", "block"
        elif latest and latest["state"] == "Failed":
            badge, kind = "Last run failed", "block"
        elif changed:
            badge, kind = f"{len(changed)} changed files", "check"
        elif new:
            badge, kind = "New files to load", "check"
        elif unread:
            badge, kind = "Files no table reads", "check"
        elif latest and (comparison is None or unknown):
            badge, kind = "Files not checked", "skip"
        elif latest:
            badge, kind = "Up to date", "ready"
        else:
            badge, kind = "No runs yet", "skip"

        self.store.write(name, "runs.json", {"files": recorded, "badge": badge, "badge_kind": kind})
        schedule = plan.get("schedule", {})
        by_table = (comparison or {}).get("tables", {})

        def table_value(table: str, key: str):
            value = by_table.get(table, {})
            if not comparison or not value.get("known"):
                return None
            return len(value["changed"]) if key == "changed" else value.get(key)

        return {
            "name": name,
            "folder": plan["folder"],
            "owner": plan.get("created_by", ""),
            "pipeline": f"ingest_studio_{name}",
            "pipeline_url": self._url(self.ws.pipeline_url, pipeline_id) if pipeline_id else "",
            "schedule": f"runs every day at {schedule.get('time')}"
            if schedule.get("mode") == "daily"
            else "no schedule",
            "badge": badge,
            "badge_kind": kind,
            "files_known": comparison is not None and not unknown,
            "files_loaded": comparison["loaded_files"] if comparison else None,
            "rows_in_bronze": sum(totals.values()),
            "new_files": len(new) if comparison else None,
            "changed_files": changed,
            "new_folders": new_folders,
            "unread_files": unread[:20],
            "unread_count": len(unread),
            "subfolders": subfolders,
            "reload_pending": pending,
            "problems": problems,
            "runs": list(reversed(detailed)),
            "tables": [
                {
                    "dataset_id": t["dataset_id"],
                    "table": t["table"],
                    "full_name": self._qualified(plan["bronze_schema"], t["table"]),
                    "files": table_value(t["table"], "loaded"),
                    "new": table_value(t["table"], "new"),
                    "changed": table_value(t["table"], "changed"),
                    "rows": totals.get(t["table"], 0),
                    "reload_pending": bool(t.get("reload_pending")),
                }
                for t in included
            ],
        }

    def run_now(
        self,
        user: str,
        token: str,
        name: str,
        full_refresh: bool = False,
        dataset_id: str | None = None,
        confirm_missing: bool = False,
    ) -> dict:
        self._require_owner(user, name)
        plan = self._stored_plan(name)
        resources = self._resources(name)
        if not plan or not resources.get("pipeline_id"):
            raise UserError("Load this ingestion to bronze first.")
        self._require_read(token, plan["folder"])
        if self._pending_plan(name):
            raise UserError(
                "The result of the last onboarding job is not known. Open the ingestion and Load to bronze again first."
            )
        self.ws.check_pipeline(resources["pipeline_id"], name)
        tables = None
        included = [t for t in plan["tables"] if t.get("include")]
        if dataset_id:
            table = plan_ops.find_table(plan, dataset_id)
            if not table.get("include"):
                raise UserError("This table is not part of the ingestion.")
            included = [table]
            tables = [self._qualified(plan["bronze_schema"], table["table"])]
        pending = sorted(t["table"] for t in plan["tables"] if t.get("include") and t.get("reload_pending"))
        if pending and not full_refresh and not tables:
            raise UserError(
                f"These tables wait for a full reload: {', '.join(pending)}. Use Reload table for each of them first."
            )
        for table in included:
            folders = self._subfolders(table)
            if folders:
                raise UserError(
                    f"The folder of {table['table']} has sub-folders ({', '.join(folders[:3])}). "
                    "Auto Loader also reads them. Move them out of the landing folder first."
                )
        if (full_refresh or tables) and not confirm_missing:
            missing = self._missing_loaded(plan, included)
            lost = {t: n for t, n in (missing or {}).items() if n}
            if missing is None or lost:
                detail = (
                    "The app cannot check that all loaded files are still in the landing folder."
                    if missing is None
                    else "Some loaded files are no longer in the landing folder: "
                    + ", ".join(f"{t} ({n} files)" for t, n in sorted(lost.items()))
                    + "."
                )
                return {
                    "needs_confirm": True,
                    "message": detail + " A reload empties the table, so the rows of missing files are lost.",
                }
        if tables or full_refresh:
            self._snapshot(name)
        with self._lock(f"{name}:run"):
            with self._guard:
                if self._loading(name):
                    raise Busy("A load of this ingestion is running. Wait until it ends.")
                # A run blocks a load start in the same way as a load blocks a run.
                self._claims[name] = {"name": name, "folder": plan["folder"], "bronze_schema": "", "tables": []}
            try:
                update_id = self.ws.start_update(
                    resources["pipeline_id"], full_refresh=full_refresh and not tables, tables=tables
                )
            finally:
                with self._guard:
                    self._claims.pop(name, None)
        self._monitor_cache.pop(name, None)
        return {"update_id": update_id}

    def stop(self, user: str, name: str) -> dict:
        self._require_owner(user, name)
        resources = self._resources(name)
        if resources.get("pipeline_id"):
            self.ws.check_pipeline(resources["pipeline_id"], name)
            self.ws.stop_pipeline(resources["pipeline_id"])
        self._monitor_cache.pop(name, None)
        return {"stopped": True}

    def explain(self, user: str, token: str, name: str, update_id: str) -> dict:
        self._require_owner(user, name)
        plan = self._stored_plan(name)
        resources = self._resources(name)
        if not plan or not resources.get("pipeline_id"):
            raise UserError("There is no pipeline for this ingestion.")
        # Error lines can hold values from the files.
        self._require_read(token, plan["folder"])
        self.ws.check_pipeline(resources["pipeline_id"], name)
        errors = self.ws.error_lines(resources["pipeline_id"], update_id)
        result = {"errors": errors, "ai": None}
        ai = self.store.settings()["ai"]
        if ai.get("enabled") and ai.get("done") and errors:
            tables = [t for t in plan["tables"] if t.get("include")]
            try:
                answer = assistant.run(self._ai(), assistant.explain_prompt(errors, tables))
                result["ai"] = assistant.check_fix(answer, tables)
            except assistant.AiError as error:
                result["ai"] = {"explanation": str(error), "fix": None, "dropped": []}
        return result

    def apply_fix(self, user: str, token: str, name: str, fix: dict) -> dict:
        self._require_owner(user, name)
        stored = self._stored_plan(name)
        if not stored:
            raise UserError("There is no ingestion with this name.")
        if self._pending_plan(name):
            raise UserError(
                "The result of the last onboarding job is not known. Open the ingestion and Load to bronze again first."
            )
        self._require_read(token, stored["folder"])
        draft = copy.deepcopy(stored)
        dataset_id = str(fix.get("dataset_id", ""))
        options = fix.get("options") or {}
        if not isinstance(options, dict):
            raise UserError("The fix is not valid.")
        try:
            table = plan_ops.find_table(draft, dataset_id)
            for key, value in options.items():
                if key not in assistant.FIX_OPTIONS:
                    raise plan_ops.PlanError(f"The option {key} is not allowed.")
                plan_ops.set_option(draft, dataset_id, key, str(value))
        except plan_ops.PlanError as error:
            raise UserError(str(error)) from error
        self._mark_reloads(draft)
        # The user asked for this fix and its reload, so the reload item is confirmed.
        if table.get("reload") and "reload" not in table["confirmed"]:
            table["confirmed"] = [*table["confirmed"], "reload"]
        self._save_draft(name, draft)
        return self.load(user, token, name, reload_tables=[table["table"]])

    # Specs ---------------------------------------------------------------------

    def specs(self) -> list[dict]:
        items = []
        for plan in self.store.plans():
            name = plan.get("name", "")
            try:
                plan_ops.validate_stored(plan, self._check_folder)
            except (plan_ops.PlanError, UserError):
                continue
            resources = self._resources(name)
            items.append(
                {
                    "name": name,
                    "folder": plan["folder"],
                    "owner": plan.get("created_by", ""),
                    "tables": sum(1 for t in plan["tables"] if t.get("include")),
                    "spec_table": f"{self.catalog}.specs.{name}_bronze",
                    "onboarding_path": f"{self.ws.state_root()}/ingestions/{name}/onboarding.json",
                    "onboarding": self.store.read(name, "onboarding.json", ""),
                    "job_id": resources.get("job_id"),
                    "job_url": self._url(self.ws.job_url, resources["job_id"]) if resources.get("job_id") else "",
                    "pipeline_id": resources.get("pipeline_id"),
                    "pipeline_url": self._url(self.ws.pipeline_url, resources["pipeline_id"])
                    if resources.get("pipeline_id")
                    else "",
                    "updated_at": plan.get("updated_at"),
                }
            )
        return sorted(items, key=lambda i: i["name"])


def _valid_counts(value) -> bool:
    """A kept run count from runs.json: {"tables": {table: int}, "unique": int, "unknown": [table]}."""
    if not isinstance(value, dict) or not isinstance(value.get("tables"), dict):
        return False
    counts_ok = all(isinstance(k, str) and isinstance(v, int) and v >= 0 for k, v in value["tables"].items())
    unique = value.get("unique")
    return counts_ok and isinstance(unique, int) and unique >= 0 and isinstance(value.get("unknown", []), list)


def _table_part(name: str, catalog: str, schema: str) -> str:
    """The table name of a flow or a table selection: the last part, when the catalog and schema match."""
    parts = [p.strip("`") for p in str(name).replace("`.`", ".").split(".")]
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 3 and parts[0].lower() == catalog.lower() and parts[1].lower() == schema.lower():
        return parts[2]
    return ""


def _safe_message(error: Exception, what: str, prefix: str = "The load stopped") -> str:
    """A message for the screen. Messages of the app are shown; other errors get a log reference."""
    if isinstance(error, UserError):
        return str(error)[:2000]
    reference = uuid.uuid4().hex[:8]
    LOG.error("%s failed, reference %s: %s", what, reference, error, exc_info=error)
    return f"{prefix}. Give this reference to the app admin: {reference}."


def _run_state(state: str, rows: int) -> str:
    if state == "COMPLETED":
        return "Loaded" if rows else "Nothing new"
    if state == "FAILED":
        return "Failed"
    if state == "CANCELED":
        return "Stopped"
    return "Running"
