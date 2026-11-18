"""All calls to the Databricks workspace (spec/04-load.md and spec/06-deploy-security.md).

The app service principal makes every call. Other modules use the
``Workspace`` class only, so the tests can replace it with a fake.
"""

from __future__ import annotations

import base64
import io
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound, PermissionDenied
from databricks.sdk.service import compute, jobs, pipelines, serving, sql
from databricks.sdk.service.workspace import ImportFormat, Language

from ..plan.filestate import StateRow
from ..plan.naming import IDENTIFIER, valid_ingestion_name, valid_table_name
from ..storage import MAX_LISTING, FileEntry, TooManyEntries
from . import packages

LOG = logging.getLogger("ingest_studio")
SPECS_SCHEMA = "specs"
APP_SCHEMA = "app"
STATE_VOLUME = "state"
PIPELINE_CHANNEL = "PREVIEW"
ENV_KEY = "sdp_meta_env"
STATE_BATCH = 50
# The time of each file in the Auto Loader state. commit_time and ingestion_state are filled only on
# Databricks Runtime 18.2 and later, or with cleanSource (cloud_files_state documentation). Before that,
# they are NULL, so the time falls back to discovery_time: when the run found the file.
STATE_TIME = "COALESCE(commit_time, discovery_time)"
MAX_CHUNKS = 1000

# The bronze transform of the runner notebook. It adds the audit columns of plan.AUDIT_COLUMNS to each
# row. The notebook text goes through str.format, so the code has no curly brackets.
AUDIT_TRANSFORM = """from pyspark.sql import functions as F


def add_audit_columns(df, dataflow_spec):
    # Audit columns of each bronze row: the source file, the load time, the identity of the run and the pipeline.
    group = dataflow_spec.dataFlowGroup
    pipeline = spark.conf.get("ingest_studio.pipeline_name", "ingest_studio_" + group)
    options = dataflow_spec.readerConfigOptions or dict()
    return df.select(
        "*",
        F.col("_metadata.file_path").alias("_source_file_path"),
        F.col("_metadata.file_name").alias("_source_file_name"),
        F.lit(options.get("cloudFiles.format", "")).alias("_source_file_type"),
        F.col("_metadata.file_size").alias("_source_file_size"),
        F.col("_metadata.file_modification_time").alias("_source_file_modified_at"),
        F.current_timestamp().alias("_ingested_at"),
        F.expr("current_user()").alias("_ingested_by"),
        F.lit(group).alias("_ingestion_name"),
        F.lit(pipeline).alias("_pipeline_name"),
    )
"""

RUNNER_NOTEBOOK = (
    """# Databricks notebook source
# MAGIC %pip install --no-deps --no-index {package}

# COMMAND ----------
"""
    + AUDIT_TRANSFORM
    + """
# COMMAND ----------
from databricks.labs.sdp_meta.dataflow_pipeline import DataflowPipeline

DataflowPipeline.invoke_dlt_pipeline(
    spark, spark.conf.get("layer", "bronze"), bronze_custom_transform_func=add_audit_columns
)
"""
)

CHECK_NOTEBOOK = """# Databricks notebook source
# Ingest Studio check before a scheduled run.
# The run stops when a table folder has a sub-folder that Auto Loader would also read,
# or when a table waits for a full reload. Open Ingest Studio Monitor to see the reason.
import json
import re

name = dbutils.widgets.get("ingestion")
state_root = dbutils.widgets.get("state_root")
with open(f"{state_root}/ingestions/{name}/plan.json", encoding="utf-8") as handle:
    plan = json.load(handle)
partition = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=[^/]*$")
problems = []
try:
    with open(f"{state_root}/ingestions/{name}/plan.pending.json", encoding="utf-8") as handle:
        pending = json.load(handle) or []
    if (isinstance(pending, list) and pending) or (isinstance(pending, dict) and pending.get("tables")):
        problems.append("the result of an onboarding job is not known")
except FileNotFoundError:
    pass


def list_folder(path):
    try:
        return dbutils.fs.ls(path)
    except Exception as error:  # a missing folder has no files and no sub-folders
        if "FileNotFound" in str(error) or "does not exist" in str(error) or "NOT_FOUND" in str(error):
            return []
        raise


for table in plan["tables"]:
    if not table.get("include"):
        continue
    if table.get("reload_pending"):
        problems.append(f"{table['table']} waits for a full reload")
    stack, listed = [table["folder"].rstrip("/")], 0
    while stack and listed < 2000:
        path = stack.pop()
        listed += 1
        for item in list_folder(path):
            item_name = item.name.rstrip("/")
            if not item.isDir() or item_name.startswith((".", "_")):
                continue
            if partition.match(item_name):
                stack.append(path + "/" + item_name)
            else:
                problems.append(f"{table['table']} has the sub-folder {item_name}")
if problems:
    raise RuntimeError("Ingest Studio stopped the scheduled run: " + "; ".join(problems[:20]))
"""

EVENT_ROWS_SQL = """
SELECT origin.update_id AS update_id,
       origin.flow_name AS flow_name,
       SUM(COALESCE(TRY_CAST(details:flow_progress.metrics.num_output_rows AS BIGINT), 0)) AS output_rows,
       UNIX_MILLIS(MIN(CASE WHEN details:flow_progress.status IN ('STARTING', 'RUNNING')
                            THEN timestamp END)) AS started,
       MAX_BY(CAST(details:flow_progress.status AS STRING), timestamp) AS final_status
FROM IDENTIFIER(:event_log)
WHERE event_type = 'flow_progress'
  AND origin.flow_name IS NOT NULL
  AND origin.flow_name != 'pipelines.flowTimeMetrics.missingFlowName'
GROUP BY origin.update_id, origin.flow_name
"""


class WorkspaceError(RuntimeError):
    """A workspace call failed. The message is safe to show to the user."""


def _check_name(name: str) -> str:
    if not valid_ingestion_name(name):
        raise WorkspaceError(f"Not a valid ingestion name: {name}")
    return name


def _check_identifier(value: str, what: str) -> str:
    if not IDENTIFIER.match(value or ""):
        raise WorkspaceError(f"Not a valid {what}: {value}")
    return value


class VolumeStorage:
    """Detection storage on Unity Catalog volumes (Databricks Files API)."""

    def __init__(self, client: WorkspaceClient) -> None:
        self._client = client

    def list_dir(self, path: str) -> list[FileEntry]:
        try:
            return self._list_dir(path)
        except NotFound as error:
            raise FileNotFoundError(path) from error
        except PermissionDenied as error:
            raise PermissionError(path) from error

    def _list_dir(self, path: str) -> list[FileEntry]:
        entries = []
        for item in self._client.files.list_directory_contents(path.rstrip("/")):
            if len(entries) >= MAX_LISTING:
                raise TooManyEntries(path)
            entries.append(
                FileEntry(
                    path=(item.path or "").rstrip("/"),
                    name=item.name or "",
                    size=item.file_size or 0,
                    modified=item.last_modified or 0,
                    is_dir=bool(item.is_directory),
                )
            )
        return sorted(entries, key=lambda e: e.name)

    def read_range(self, path: str, start: int, length: int) -> bytes:
        if length <= 0:
            return b""
        response = self._client.api_client.do(
            "GET",
            "/api/2.0/fs/files" + _escape(path),
            headers={"Accept": "application/octet-stream", "Range": f"bytes={start}-{start + length - 1}"},
            raw=True,
        )
        contents = response["contents"] if isinstance(response, dict) else response
        try:
            return contents.read(length)
        finally:
            close = getattr(contents, "close", None)
            if close:
                close()


def _escape(path: str) -> str:
    from urllib.parse import quote

    return quote(path, safe="/")


class VolumeBackend:
    """State storage in the state volume."""

    def __init__(self, client: WorkspaceClient, root: str) -> None:
        self._client = client
        self.root = root.rstrip("/")

    def _path(self, path: str) -> str:
        return f"{self.root}/{path.lstrip('/')}"

    def read(self, path: str) -> bytes | None:
        try:
            return self._client.files.download(self._path(path)).contents.read()
        except NotFound:
            return None

    def write(self, path: str, data: bytes) -> None:
        full = self._path(path)
        self._client.files.create_directory(full.rsplit("/", 1)[0])
        self._client.files.upload(full, io.BytesIO(data), overwrite=True)

    def list_dirs(self, path: str) -> list[str]:
        try:
            items = self._client.files.list_directory_contents(self._path(path))
            return sorted(i.name for i in items if i.is_directory and i.name)
        except NotFound:
            return []


def _state_statement(catalog: str, schema: str, tables: list[str], time_column: str) -> str:
    """One UNION ALL statement for the Auto Loader state of some tables.

    The catalog, schema and table names are checked identifiers (a to z, 0 to 9 and _),
    and the time column is one of two constants, so they cannot change the statement.
    """
    columns = f"path, size, UNIX_MILLIS(create_time), UNIX_MILLIS({time_column}), CAST(ingestion_state AS STRING)"
    return " UNION ALL ".join(
        f"SELECT '{t}' AS t, {columns} FROM cloud_files_state(TABLE(`{catalog}`.`{schema}`.`{t}`))"  # noqa: S608  # nosec B608
        for t in tables
    )


@dataclass
class Workspace:
    """Workspace operations for Ingest Studio."""

    client: WorkspaceClient
    catalog: str
    wheel_dir: Path | None = None
    # The start of the app and a load can write the same wheel or notebook at the same time.
    _upload_lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    def __post_init__(self) -> None:
        _check_identifier(self.catalog, "catalog name")
        if self.wheel_dir is None:
            self.wheel_dir = packages.DEFAULT_WHEEL_DIR

    def wheel_folder(self) -> str:
        """The workspace folder of the job packages. Only the app and workspace admins can change it."""
        return f"/Users/{self.principal()}/ingest-studio/wheels"

    def job_wheels(self, names: tuple[str, ...] | None = None) -> list[str]:
        """Check the job wheels (default: all) and put them in the workspace folder of the app. Never PyPI.

        The app checks the hash of each requested wheel in its own code before each use. Only when all pass,
        it puts the checked bytes in its own workspace folder. Serverless jobs install setuptools and sdp-meta.
        Classic jobs and the pipeline install sdp-meta only. sdp-meta also needs databricks-sdk and PyYAML.
        All serverless environments and Databricks Runtime 15.4 or later have them.
        """
        names = tuple(packages.JOB_WHEELS) if names is None else names
        try:
            checked = {name: packages.read_checked(self.wheel_dir, name) for name in names}
        except packages.PackageError as error:
            raise WorkspaceError(str(error)) from error
        folder = self.wheel_folder()
        with self._upload_lock:
            self.client.workspace.mkdirs(folder)
            for name, data in checked.items():
                self.client.workspace.upload(
                    f"{folder}/{name}", io.BytesIO(data), format=ImportFormat.AUTO, overwrite=True
                )
        return [f"/Workspace{folder}/{name}" for name in names]

    def sdp_meta(self) -> str:
        """The checked sdp-meta wheel in the workspace folder of the app."""
        return self.job_wheels((packages.SDP_META_WHEEL,))[0]

    def check_pipeline(self, pipeline_id: str, name: str) -> None:
        """Make sure that a pipeline id from the state volume is the pipeline of this ingestion."""
        pipeline = self.client.pipelines.get(pipeline_id=pipeline_id)
        if (pipeline.name or "") != f"ingest_studio_{_check_name(name)}":
            raise WorkspaceError(f"The pipeline {pipeline_id} is not the pipeline of {name}.")

    def _check_job(self, job_id: int, job_name: str) -> None:
        job = self.client.jobs.get(job_id=job_id)
        if not job.settings or job.settings.name != job_name:
            raise WorkspaceError(f"The job {job_id} is not the job {job_name}.")

    # Identity and objects --------------------------------------------------

    def principal(self) -> str:
        me = self.client.current_user.me()
        return me.user_name or ""

    def host(self) -> str:
        return (self.client.config.host or "").rstrip("/")

    def state_root(self) -> str:
        return f"/Volumes/{self.catalog}/{APP_SCHEMA}/{STATE_VOLUME}"

    def storage(self) -> VolumeStorage:
        return VolumeStorage(self.client)

    def state_backend(self) -> VolumeBackend:
        return VolumeBackend(self.client, self.state_root())

    def list_catalogs(self) -> list[str]:
        return sorted(c.name for c in self.client.catalogs.list() if c.name)

    def list_schemas(self, catalog: str) -> list[str]:
        _check_identifier(catalog, "catalog name")
        return sorted(s.name for s in self.client.schemas.list(catalog_name=catalog) if s.name)

    def list_volumes(self, catalog: str, schema: str) -> list[str]:
        _check_identifier(catalog, "catalog name")
        _check_identifier(schema, "schema name")
        return sorted(v.name for v in self.client.volumes.list(catalog_name=catalog, schema_name=schema) if v.name)

    def list_warehouses(self) -> list[dict]:
        return [{"id": w.id, "name": w.name} for w in self.client.warehouses.list() if w.id]

    # Setup tests -------------------------------------------------------------

    def schema_exists(self, schema: str) -> bool:
        _check_identifier(schema, "schema name")
        try:
            self.client.schemas.get(f"{self.catalog}.{schema}")
            return True
        except NotFound:
            return False
        except Exception:  # noqa: BLE001 - the schema can exist: the storage check then tells the reason
            LOG.info("Could not read the schema %s.%s", self.catalog, schema)
            return True

    def create_schema(self, schema: str) -> None:
        """Make a schema in the app catalog. The app service principal then owns it."""
        _check_identifier(schema, "schema name")
        self.client.schemas.create(name=schema, catalog_name=self.catalog, comment="Ingest Studio bronze tables")

    def table_rights_note(self, schema: str) -> str | None:
        """A note when the app may not be able to make tables in a schema of the app catalog.

        The app owns a schema that it made. For another schema it needs USE SCHEMA and CREATE TABLE.
        A grant to a group of the app is not visible here, so this is a note, not a refusal.
        """
        _check_identifier(schema, "schema name")
        full = f"{self.catalog}.{schema}"
        try:
            principal = self.principal()
            if (self.client.schemas.get(full).owner or "") == principal:
                return None
            granted: set[str] = set()
            result = self.client.grants.get_effective("schema", full, principal=principal)
            for assignment in result.privilege_assignments or []:
                for item in assignment.privileges or []:
                    if item.privilege is not None:
                        granted.add(item.privilege.value)
        except Exception as error:  # noqa: BLE001 - the note is only a help
            LOG.info("Could not read the grants of %s: %s", full, error)
            return None
        if "ALL_PRIVILEGES" in granted or {"USE_SCHEMA", "CREATE_TABLE"} <= granted:
            return None
        return (
            f"The app may not be able to make tables in {full}: it needs USE SCHEMA and CREATE TABLE. "
            "Select a schema that the app made, or ask the catalog owner for these grants."
        )

    def check_storage(self, bronze_schema: str) -> list[str]:
        problems = []
        for schema in (APP_SCHEMA, SPECS_SCHEMA, bronze_schema):
            try:
                _check_identifier(schema, "schema name")
                self.client.schemas.get(f"{self.catalog}.{schema}")
            except (NotFound, WorkspaceError):
                problems.append(f"The schema {self.catalog}.{schema} is missing or the app cannot use it.")
            except Exception as error:  # noqa: BLE001 - show the reason to the user
                problems.append(f"The schema {self.catalog}.{schema} cannot be read: {error}")
        try:
            self.state_backend().list_dirs("")
        except Exception as error:  # noqa: BLE001 - show the reason to the user
            problems.append(f"The state volume {self.state_root()} cannot be read: {error}")
        return problems

    def check_warehouse(self, warehouse_id: str) -> None:
        self.sql(warehouse_id, "SELECT 1", {})

    def chat(self, endpoint: str, system: str, user: str, max_tokens: int = 1500) -> str:
        response = self.client.serving_endpoints.query(
            name=endpoint,
            messages=[
                serving.ChatMessage(role=serving.ChatMessageRole.SYSTEM, content=system),
                serving.ChatMessage(role=serving.ChatMessageRole.USER, content=user),
            ],
            max_tokens=max_tokens,
            temperature=0.0,
        )
        choices = response.choices or []
        if not choices or not choices[0].message:
            raise WorkspaceError("The AI endpoint gave no answer.")
        return choices[0].message.content or ""

    # SQL -------------------------------------------------------------------------

    def sql(self, warehouse_id: str, statement: str, params: dict[str, str]) -> list[list]:
        """Run one statement with named parameters.

        The statement text comes from this module only. Names in it are checked identifiers.
        """
        response = self.client.statement_execution.execute_statement(
            statement=statement,
            warehouse_id=warehouse_id,
            parameters=[sql.StatementParameterListItem(name=k, value=v, type="STRING") for k, v in params.items()],
            wait_timeout="30s",
        )
        statement_id = response.statement_id
        for _ in range(60):
            state = response.status.state if response.status else None
            if state == sql.StatementState.SUCCEEDED:
                rows = list((response.result.data_array if response.result else None) or [])
                chunk = response.result.next_chunk_index if response.result else None
                for _ in range(MAX_CHUNKS):
                    if not isinstance(chunk, int) or isinstance(chunk, bool):
                        return rows
                    part = self.client.statement_execution.get_statement_result_chunk_n(statement_id, chunk)
                    rows.extend(part.data_array or [])
                    chunk = part.next_chunk_index
                raise WorkspaceError("The SQL result is too large.")
            if state in (sql.StatementState.FAILED, sql.StatementState.CANCELED, sql.StatementState.CLOSED):
                message = response.status.error.message if response.status and response.status.error else state
                raise WorkspaceError(f"SQL failed: {message}")
            time.sleep(2)
            response = self.client.statement_execution.get_statement(statement_id)
        raise WorkspaceError("SQL did not finish in time.")

    def flow_rows(self, warehouse_id: str, name: str) -> dict[str, dict[str, dict]]:
        """For each update and flow: rows written, start time (ms) and final status."""
        table = f"{self.catalog}.{APP_SCHEMA}.{_check_name(name)}_event_log"
        try:
            rows = self.sql(warehouse_id, EVENT_ROWS_SQL, {"event_log": table})
        except WorkspaceError as error:
            if "TABLE_OR_VIEW_NOT_FOUND" in str(error):
                return {}
            raise
        result: dict[str, dict[str, dict]] = {}
        for update_id, flow_name, output_rows, started, final_status in rows:
            result.setdefault(update_id, {})[flow_name] = {
                "rows": int(output_rows or 0),
                "started": int(started) if started not in (None, "") else None,
                "status": final_status or "",
            }
        return result

    def existing_tables(self, warehouse_id: str, schema: str) -> set[str]:
        """The names of the tables in one schema of the app catalog, in lower case."""
        _check_identifier(schema, "schema name")
        statement = f"SHOW TABLES IN `{self.catalog}`.`{schema}`"  # checked identifiers
        rows = self.sql(warehouse_id, statement, {})
        return {str(row[1]).lower() for row in rows if len(row) > 1 and row[1]}

    def file_state(self, warehouse_id: str, schema: str, tables: list[str]) -> dict[str, list[StateRow]]:
        """The Auto Loader state of each table (``cloud_files_state``). Tables that do not exist yet have no state.

        The table names go into the statement as quoted identifiers. They are checked first,
        so they have only the characters a to z, 0 to 9 and _.
        """
        _check_identifier(schema, "schema name")
        for table in tables:
            if not valid_table_name(table):
                raise WorkspaceError(f"Not a valid table name: {table}")
        existing = self.existing_tables(warehouse_id, schema)
        names = [t for t in tables if t.lower() in existing]
        result: dict[str, list[StateRow]] = {t: [] for t in tables}
        # The names are checked identifiers (a to z, 0 to 9 and _), so they cannot change the statement.
        rows: list[list] = []
        for start in range(0, len(names), STATE_BATCH):
            batch = names[start : start + STATE_BATCH]
            try:
                rows.extend(self.sql(warehouse_id, _state_statement(self.catalog, schema, batch, STATE_TIME), {}))
            except WorkspaceError as error:
                # An older SQL engine has no discovery_time column. Then use commit_time only.
                if "discovery_time" not in str(error).lower():
                    raise
                rows.extend(self.sql(warehouse_id, _state_statement(self.catalog, schema, batch, "commit_time"), {}))
        for table, path, size, created, committed, state in rows:
            result.setdefault(table, []).append(
                StateRow(
                    path=str(path or ""),
                    size=int(size or 0),
                    created=int(created or 0),
                    committed=int(committed) if committed not in (None, "") else None,
                    state=str(state or ""),
                )
            )
        return result

    def user_can_read(self, token: str, path: str) -> bool:
        """List the folder with the signed-in user's own token. Unity Catalog checks the user's READ VOLUME."""
        user_client = WorkspaceClient(host=self.host(), token=token, auth_type="pat")
        try:
            next(iter(user_client.files.list_directory_contents(path.rstrip("/"))), None)
            return True
        except (NotFound, PermissionDenied):
            return False

    # Onboarding job ------------------------------------------------------------

    def _job_settings(self, name: str, onboarding_path: str, compute_settings: dict) -> jobs.JobSettings:
        named = {
            "onboard_layer": "bronze",
            "database": f"{self.catalog}.{SPECS_SCHEMA}",
            "onboarding_file_path": onboarding_path,
            "bronze_dataflowspec_table": f"{name}_bronze",
            "import_author": "ingest_studio",
            "version": "v1",
            "overwrite": "True",
            "env": "prod",
            "uc_enabled": "True",
        }
        wheel = jobs.PythonWheelTask(package_name="databricks_labs_sdp_meta", entry_point="run", named_parameters=named)
        serverless = compute_settings.get("type", "serverless") == "serverless"
        if serverless:
            version = str(compute_settings.get("environment_version", "4"))
            if version not in {"2", "3", "4", "5", "6"}:
                raise WorkspaceError(f"Not a valid serverless environment version: {version}")
            task = jobs.Task(task_key="onboard", python_wheel_task=wheel, environment_key=ENV_KEY, timeout_seconds=3600)
            environments = [
                jobs.JobEnvironment(
                    environment_key=ENV_KEY,
                    spec=compute.Environment(environment_version=version, dependencies=self.job_wheels()),
                )
            ]
        else:
            task = jobs.Task(
                task_key="onboard",
                python_wheel_task=wheel,
                new_cluster=self._cluster_spec(compute_settings),
                # Databricks Runtime 15.4 or later has setuptools, so classic compute gets sdp-meta only.
                libraries=[compute.Library(whl=self.sdp_meta())],
                timeout_seconds=3600,
            )
            environments = None
        return jobs.JobSettings(
            name=f"ingest_studio_onboard_{name}",
            tasks=[task],
            environments=environments,
            max_concurrent_runs=1,
            tags={"ingest_studio": name},
        )

    def _cluster_spec(self, settings: dict) -> compute.ClusterSpec:
        if not settings.get("spark_version") or not settings.get("node_type_id"):
            raise WorkspaceError("Classic compute needs a runtime version and a node type. Complete Setup step 2.")
        return compute.ClusterSpec(
            spark_version=settings["spark_version"],
            node_type_id=settings["node_type_id"],
            num_workers=int(settings.get("num_workers", 1)),
            data_security_mode=compute.DataSecurityMode.SINGLE_USER,
            single_user_name=self.principal(),
        )

    def ensure_onboarding_job(self, name: str, onboarding_path: str, compute_settings: dict, job_id: int | None) -> int:
        settings = self._job_settings(_check_name(name), onboarding_path, compute_settings)
        if job_id:
            try:
                self._check_job(job_id, settings.name)
                self.client.jobs.reset(job_id=job_id, new_settings=settings)
                return job_id
            except NotFound:
                pass
        created = self.client.jobs.create(
            **{k: getattr(settings, k) for k in ("name", "tasks", "environments", "max_concurrent_runs", "tags")}
        )
        return int(created.job_id)

    def run_job(self, job_id: int) -> int:
        return int(self.client.jobs.run_now(job_id=job_id).run_id)

    def active_runs(self, job_id: int) -> int:
        """The number of runs of a job that have not ended."""
        try:
            return sum(1 for _ in self.client.jobs.list_runs(job_id=job_id, active_only=True))
        except NotFound:
            return 0  # a job that does not exist has no runs

    def cancel_run(self, run_id: int) -> None:
        self.client.jobs.cancel_run(run_id=run_id)

    def job_run_state(self, run_id: int) -> tuple[str, str]:
        """Return (state, message). State is RUNNING, SUCCESS or FAILED."""
        run = self.client.jobs.get_run(run_id=run_id)
        life = run.state.life_cycle_state.value if run.state and run.state.life_cycle_state else "PENDING"
        if life in ("PENDING", "QUEUED", "RUNNING", "TERMINATING", "BLOCKED", "WAITING_FOR_RETRY"):
            return "RUNNING", ""
        result = run.state.result_state.value if run.state and run.state.result_state else ""
        message = (run.state.state_message or "") if run.state else ""
        if result == "SUCCESS":
            return "SUCCESS", ""
        if result in ("SKIPPED", "CANCELED", "UPSTREAM_CANCELED", "EXCLUDED"):
            # The run did not run the onboarding to its end. The specs can have changed or not.
            return "UNKNOWN", f"The onboarding run ended with the state {result}."
        for task in run.tasks or []:
            if task.run_id:
                try:
                    output = self.client.jobs.get_run_output(run_id=task.run_id)
                    message = output.error or message
                except Exception as error:  # noqa: BLE001 - the run message is enough when the output is missing
                    LOG.info("No output for task run %s: %s", task.run_id, error)
        return "FAILED", message or result or life

    # Pipeline ----------------------------------------------------------------

    def runner_notebook_path(self) -> str:
        return f"/Users/{self.principal()}/ingest-studio/sdp_meta_runner"

    def _upload_notebook(self, path: str, text: str) -> str:
        self.client.workspace.mkdirs(path.rsplit("/", 1)[0])
        content = base64.b64encode(text.encode()).decode()
        self.client.workspace.import_(
            path, content=content, format=ImportFormat.SOURCE, language=Language.PYTHON, overwrite=True
        )
        return path

    def upload_runner_notebook(self) -> str:
        with self._upload_lock:
            return self._upload_notebook(self.runner_notebook_path(), RUNNER_NOTEBOOK.format(package=self.sdp_meta()))

    def upload_check_notebook(self) -> str:
        path = f"/Users/{self.principal()}/ingest-studio/schedule_check"
        return self._upload_notebook(path, CHECK_NOTEBOOK)

    def _pipeline_spec(self, name: str, bronze_schema: str, settings: dict, notebook: str) -> dict:
        compute_settings = settings["compute"]
        serverless = compute_settings.get("type", "serverless") == "serverless"
        spec = {
            "name": f"ingest_studio_{name}",
            "catalog": self.catalog,
            "schema": _check_identifier(bronze_schema, "schema name"),
            "channel": PIPELINE_CHANNEL,
            "continuous": False,
            "development": False,
            "serverless": serverless,
            "configuration": {
                "layer": "bronze",
                "bronze.group": name,
                "bronze.dataflowspecTable": f"{self.catalog}.{SPECS_SCHEMA}.{name}_bronze",
                "ingest_studio.pipeline_name": f"ingest_studio_{name}",
                "version": "v1",
                "spark.sql.session.timeZone": settings["warehouse"].get("time_zone", "UTC"),
            },
            "libraries": [pipelines.PipelineLibrary(notebook=pipelines.NotebookLibrary(path=notebook))],
            "tags": {"ingest_studio": name},
            "event_log": pipelines.EventLogSpec(catalog=self.catalog, schema=APP_SCHEMA, name=f"{name}_event_log"),
        }
        if not serverless:
            spec["clusters"] = [
                pipelines.PipelineCluster(
                    label="default",
                    node_type_id=compute_settings.get("node_type_id") or None,
                    num_workers=int(compute_settings.get("num_workers", 1)),
                )
            ]
        return spec

    def ensure_pipeline(self, name: str, bronze_schema: str, settings: dict, pipeline_id: str | None) -> str:
        notebook = self.upload_runner_notebook()
        spec = self._pipeline_spec(_check_name(name), bronze_schema, settings, notebook)
        if pipeline_id:
            try:
                self.check_pipeline(pipeline_id, name)
                self.client.pipelines.update(pipeline_id=pipeline_id, **spec)
                return pipeline_id
            except NotFound:
                pass
        created = self.client.pipelines.create(**spec)
        return str(created.pipeline_id)

    def start_update(self, pipeline_id: str, full_refresh: bool = False, tables: list[str] | None = None) -> str:
        if tables:
            response = self.client.pipelines.start_update(pipeline_id=pipeline_id, full_refresh_selection=tables)
        else:
            response = self.client.pipelines.start_update(pipeline_id=pipeline_id, full_refresh=full_refresh)
        return str(response.update_id)

    def stop_pipeline(self, pipeline_id: str) -> None:
        self.client.pipelines.stop(pipeline_id=pipeline_id)

    def list_updates(self, pipeline_id: str) -> list[dict]:
        updates = []
        page_token = None
        for _ in range(20):
            response = self.client.pipelines.list_updates(
                pipeline_id=pipeline_id, max_results=100, page_token=page_token
            )
            for update in response.updates or []:
                updates.append(
                    {
                        "update_id": update.update_id,
                        "state": update.state.value if update.state else "",
                        "creation_time": int(update.creation_time or 0),
                        "full_refresh": bool(update.full_refresh),
                        "full_refresh_selection": list(update.full_refresh_selection or []),
                        "validate_only": bool(update.validate_only),
                    }
                )
            page_token = response.next_page_token
            if not page_token:
                break
        return updates

    def error_lines(self, pipeline_id: str, update_id: str) -> list[str]:
        lines = []
        for seen, event in enumerate(
            self.client.pipelines.list_pipeline_events(pipeline_id=pipeline_id, filter="level='ERROR'", max_results=100)
        ):
            if seen >= 1000 or len(lines) >= 20:
                break
            if not event.origin or event.origin.update_id != update_id:
                continue
            text = event.message or ""
            if event.error and event.error.exceptions:
                text += " " + " ".join((e.message or "") for e in event.error.exceptions[:2])
            lines.append(text.strip()[:2000])
        return lines

    def ensure_schedule(
        self,
        name: str,
        pipeline_id: str,
        schedule: dict,
        time_zone: str,
        job_id: int | None,
        compute_settings: dict | None = None,
    ) -> int | None:
        if schedule.get("mode") != "daily" and not job_id:
            return None
        hour, minute = schedule.get("time", "08:15").split(":")
        # The first task checks the table folders and stops the run when Auto Loader would read
        # a sub-folder or when a table waits for a full reload.
        check = jobs.Task(
            task_key="check",
            notebook_task=jobs.NotebookTask(
                notebook_path=self.upload_check_notebook(),
                base_parameters={"ingestion": _check_name(name), "state_root": self.state_root()},
            ),
        )
        if (compute_settings or {}).get("type", "serverless") == "classic":
            check.new_cluster = self._cluster_spec(compute_settings or {})
        refresh = jobs.Task(
            task_key="refresh",
            depends_on=[jobs.TaskDependency(task_key="check")],
            pipeline_task=jobs.PipelineTask(pipeline_id=pipeline_id),
        )
        settings = jobs.JobSettings(
            name=f"ingest_studio_schedule_{_check_name(name)}",
            tasks=[check, refresh],
            schedule=jobs.CronSchedule(
                quartz_cron_expression=f"0 {int(minute)} {int(hour)} * * ?",
                timezone_id=time_zone,
                pause_status=jobs.PauseStatus.UNPAUSED if schedule.get("mode") == "daily" else jobs.PauseStatus.PAUSED,
            ),
            max_concurrent_runs=1,
            tags={"ingest_studio": name},
        )
        if job_id:
            try:
                self._check_job(job_id, settings.name)
                self.client.jobs.reset(job_id=job_id, new_settings=settings)
                return job_id
            except NotFound:
                pass
        created = self.client.jobs.create(
            name=settings.name,
            tasks=settings.tasks,
            schedule=settings.schedule,
            max_concurrent_runs=1,
            tags=settings.tags,
        )
        return int(created.job_id)

    def pipeline_url(self, pipeline_id: str) -> str:
        return f"{self.host()}/pipelines/{pipeline_id}"

    def update_url(self, pipeline_id: str, update_id: str) -> str:
        return f"{self.host()}/pipelines/{pipeline_id}/updates/{update_id}"

    def job_url(self, job_id: int, run_id: int | None = None) -> str:
        return f"{self.host()}/jobs/{int(job_id)}" + (f"/runs/{int(run_id)}" if run_id else "")

    def permit(self, kind: str, resource_id, users: set[str]) -> None:
        """Give CAN VIEW on a job or a pipeline of the app to some users, so they can open its page.

        The app service principal owns the job and the pipeline. One user at a time, so a user name that the
        workspace does not know does not stop the others. Best effort: the load goes on without it.
        """
        for user in sorted(u for u in users if u and "@" in u):
            try:
                if kind == "job":
                    self.client.jobs.update_permissions(
                        str(int(resource_id)),
                        access_control_list=[
                            jobs.JobAccessControlRequest(
                                user_name=user, permission_level=jobs.JobPermissionLevel.CAN_VIEW
                            )
                        ],
                    )
                else:
                    self.client.pipelines.update_permissions(
                        str(resource_id),
                        access_control_list=[
                            pipelines.PipelineAccessControlRequest(
                                user_name=user, permission_level=pipelines.PipelinePermissionLevel.CAN_VIEW
                            )
                        ],
                    )
            except Exception as error:  # noqa: BLE001 - the link still works for workspace admins
                LOG.warning("Could not give %s CAN VIEW on %s %s: %s", user, kind, resource_id, error)
