"""Workspace call settings: test cases P13 to P16 (spec/07-tests.md)."""

from __future__ import annotations

import base64
import hashlib
import importlib
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from databricks.sdk.service import jobs, sql

from ingest_studio.plan.plan import AUDIT_COLUMNS
from ingest_studio.platform import packages
from ingest_studio.platform.state import classic_runtime_ok
from ingest_studio.platform.workspace import (
    AUDIT_TRANSFORM,
    EVENT_ROWS_SQL,
    RUNNER_NOTEBOOK,
    Workspace,
    WorkspaceError,
)

FOLDER = "/Users/11111111-2222-3333-4444-555555555555/ingest-studio/wheels"
WHEEL = f"/Workspace{FOLDER}/databricks_labs_sdp_meta-0.1.0-py3-none-any.whl"
SETUPTOOLS = f"/Workspace{FOLDER}/setuptools-80.9.0-py3-none-any.whl"
FAKE_BYTES = {
    "setuptools-80.9.0-py3-none-any.whl": b"setuptools wheel",
    "databricks_labs_sdp_meta-0.1.0-py3-none-any.whl": b"sdp-meta wheel",
}


@pytest.fixture(autouse=True)
def job_wheels(tmp_path, monkeypatch):
    """The job wheels in the app code, with their checked hashes (fake bytes, so the test needs no PyPI)."""
    folder = tmp_path / "wheels"
    folder.mkdir()
    for name, data in FAKE_BYTES.items():
        (folder / name).write_bytes(data)
    monkeypatch.setattr(
        packages, "JOB_WHEELS", {name: hashlib.sha256(data).hexdigest() for name, data in FAKE_BYTES.items()}
    )
    monkeypatch.setattr(packages, "DEFAULT_WHEEL_DIR", folder)
    return folder


SETTINGS = {
    "compute": {"type": "serverless", "environment_version": "4"},
    "warehouse": {"warehouse_id": "a59984df2f4473d9", "time_zone": "Asia/Singapore"},
}


def workspace() -> Workspace:
    client = MagicMock()
    client.current_user.me.return_value.user_name = "11111111-2222-3333-4444-555555555555"
    client.config.host = "https://example.cloud.databricks.com/"
    client.jobs.create.return_value.job_id = 42
    client.pipelines.create.return_value.pipeline_id = "pipe-1"
    client.pipelines.get.return_value.name = "ingest_studio_hr_payroll"
    client.jobs.get.return_value.settings.name = "ingest_studio_onboard_hr_payroll"
    return Workspace(client, "ingest_studio")


def test_p13_onboarding_job_serverless():
    ws = workspace()
    job_id = ws.ensure_onboarding_job("hr_payroll", "/Volumes/c/app/state/x.json", SETTINGS["compute"], None)
    assert job_id == 42
    kwargs = ws.client.jobs.create.call_args.kwargs
    assert kwargs["name"] == "ingest_studio_onboard_hr_payroll"
    task = kwargs["tasks"][0]
    assert task.python_wheel_task.package_name == "databricks_labs_sdp_meta"
    assert task.python_wheel_task.entry_point == "run"
    assert task.python_wheel_task.named_parameters == {
        "onboard_layer": "bronze",
        "database": "ingest_studio.specs",
        "onboarding_file_path": "/Volumes/c/app/state/x.json",
        "bronze_dataflowspec_table": "hr_payroll_bronze",
        "import_author": "ingest_studio",
        "version": "v1",
        "overwrite": "True",
        "env": "prod",
        "uc_enabled": "True",
    }
    env = kwargs["environments"][0]
    assert env.spec.environment_version == "4"
    assert env.spec.dependencies == [SETUPTOOLS, WHEEL]
    assert task.environment_key == env.environment_key
    assert kwargs["max_concurrent_runs"] == 1
    jobs.JobSettings(**kwargs).as_dict()


def test_p13_existing_job_is_reset():
    ws = workspace()
    assert ws.ensure_onboarding_job("hr_payroll", "/x.json", SETTINGS["compute"], 7) == 7
    ws.client.jobs.reset.assert_called_once()
    ws.client.jobs.create.assert_not_called()


def test_p13_classic_needs_values():
    ws = workspace()
    with pytest.raises(WorkspaceError):
        ws.ensure_onboarding_job("hr_payroll", "/x.json", {"type": "classic"}, None)
    ws.ensure_onboarding_job(
        "hr_payroll",
        "/x.json",
        {"type": "classic", "spark_version": "16.4.x-scala2.12", "node_type_id": "i3.xlarge", "num_workers": 1},
        None,
    )
    task = ws.client.jobs.create.call_args.kwargs["tasks"][0]
    assert task.new_cluster.single_user_name == "11111111-2222-3333-4444-555555555555"
    # Databricks Runtime 15.4 or later has setuptools, so classic compute gets sdp-meta only.
    assert [lib.whl for lib in task.libraries] == [WHEEL]


def test_p13_bad_environment_version():
    with pytest.raises(WorkspaceError):
        workspace().ensure_onboarding_job(
            "hr_payroll", "/x.json", {"type": "serverless", "environment_version": "9"}, None
        )


def test_p14_pipeline_settings():
    ws = workspace()
    pipeline_id = ws.ensure_pipeline("hr_payroll", "bronze", SETTINGS, None)
    assert pipeline_id == "pipe-1"
    kwargs = ws.client.pipelines.create.call_args.kwargs
    assert kwargs["name"] == "ingest_studio_hr_payroll"
    assert kwargs["catalog"] == "ingest_studio"
    assert kwargs["schema"] == "bronze"
    assert kwargs["serverless"] is True
    assert kwargs["channel"] == "PREVIEW"
    assert kwargs["continuous"] is False
    assert kwargs["configuration"] == {
        "layer": "bronze",
        "bronze.group": "hr_payroll",
        "bronze.dataflowspecTable": "ingest_studio.specs.hr_payroll_bronze",
        "ingest_studio.pipeline_name": "ingest_studio_hr_payroll",
        "version": "v1",
        "spark.sql.session.timeZone": "Asia/Singapore",
    }
    assert kwargs["event_log"].as_dict() == {
        "catalog": "ingest_studio",
        "schema": "app",
        "name": "hr_payroll_event_log",
    }
    assert (
        kwargs["libraries"][0].notebook.path
        == "/Users/11111111-2222-3333-4444-555555555555/ingest-studio/sdp_meta_runner"
    )
    assert "clusters" not in kwargs
    imported = ws.client.workspace.import_.call_args
    assert imported.kwargs["overwrite"] is True


def test_p14_existing_pipeline_is_updated():
    ws = workspace()
    assert ws.ensure_pipeline("hr_payroll", "bronze", SETTINGS, "pipe-9") == "pipe-9"
    ws.client.pipelines.update.assert_called_once()
    assert ws.client.pipelines.update.call_args.kwargs["pipeline_id"] == "pipe-9"
    ws.client.pipelines.create.assert_not_called()


def test_runner_notebook():
    text = RUNNER_NOTEBOOK.format(package=WHEEL)
    assert f"%pip install --no-deps --no-index {WHEEL}" in text
    assert "DataflowPipeline.invoke_dlt_pipeline(" in text


def test_p16_runner_notebook_adds_the_audit_columns():
    text = RUNNER_NOTEBOOK.format(package=WHEEL)
    assert "bronze_custom_transform_func=add_audit_columns" in text
    assert text.index("def add_audit_columns") < text.index("invoke_dlt_pipeline(")
    for name in AUDIT_COLUMNS:
        assert f'.alias("{name}")' in text
    assert text.count(".alias(") == len(AUDIT_COLUMNS)
    # The transform is valid Python, and the notebook keeps it unchanged.
    compile(AUDIT_TRANSFORM, "runner_notebook", "exec")
    assert AUDIT_TRANSFORM in text


def test_event_rows_query_uses_parameters():
    ws = workspace()
    response = MagicMock()
    response.status.state = sql.StatementState.SUCCEEDED
    response.result.data_array = [["u1", "ingest_studio.bronze.employees", "40", "1767225600000", "COMPLETED"]]
    response.result.next_chunk_index = None
    ws.client.statement_execution.execute_statement.return_value = response
    assert ws.flow_rows("a59984df2f4473d9", "hr_payroll") == {
        "u1": {"ingest_studio.bronze.employees": {"rows": 40, "started": 1767225600000, "status": "COMPLETED"}}
    }
    kwargs = ws.client.statement_execution.execute_statement.call_args.kwargs
    assert kwargs["statement"] == EVENT_ROWS_SQL
    assert "IDENTIFIER(:event_log)" in EVENT_ROWS_SQL
    assert kwargs["parameters"][0].value == "ingest_studio.app.hr_payroll_event_log"


def test_names_are_checked():
    ws = workspace()
    with pytest.raises(WorkspaceError):
        ws.flow_rows("a59984df2f4473d9", "x; DROP TABLE y")
    with pytest.raises(WorkspaceError):
        Workspace(MagicMock(), "bad-catalog")


def test_schedule_job():
    ws = workspace()
    job_id = ws.ensure_schedule("hr_payroll", "pipe-1", {"mode": "daily", "time": "08:15"}, "Asia/Singapore", None)
    assert job_id == 42
    kwargs = ws.client.jobs.create.call_args.kwargs
    assert kwargs["schedule"].quartz_cron_expression == "0 15 8 * * ?"
    assert kwargs["schedule"].timezone_id == "Asia/Singapore"
    assert kwargs["tasks"][0].task_key == "check"
    assert kwargs["tasks"][0].notebook_task.base_parameters == {
        "ingestion": "hr_payroll",
        "state_root": "/Volumes/ingest_studio/app/state",
    }
    assert kwargs["tasks"][1].pipeline_task.pipeline_id == "pipe-1"
    assert kwargs["tasks"][1].depends_on[0].task_key == "check"
    assert ws.ensure_schedule("hr_payroll", "pipe-1", {"mode": "none"}, "UTC", None) is None


def test_p15_sql_reads_all_result_chunks():
    ws = workspace()
    response = MagicMock()
    response.status.state = sql.StatementState.SUCCEEDED
    response.statement_id = "s1"
    response.result.data_array = [["a"]]
    response.result.next_chunk_index = 1
    second = MagicMock(data_array=[["b"]], next_chunk_index=None)
    ws.client.statement_execution.execute_statement.return_value = response
    ws.client.statement_execution.get_statement_result_chunk_n.return_value = second
    assert ws.sql("a59984df2f4473d9", "SELECT 1", {}) == [["a"], ["b"]]


def test_file_state_reads_existing_tables_only():
    ws = workspace()
    calls = []

    def fake_sql(warehouse, statement, params):
        calls.append(statement)
        if statement.startswith("SHOW TABLES"):
            return [["bronze", "employees", "false"]]
        return [["employees", "dbfs:/Volumes/a/b/c/e1.csv", "10", "1000", "2000", "INGESTED"]]

    ws.sql = fake_sql
    state = ws.file_state("a59984df2f4473d9", "bronze", ["employees", "journal"])
    assert state["journal"] == []
    assert state["employees"][0].path == "dbfs:/Volumes/a/b/c/e1.csv"
    assert state["employees"][0].committed == 2000
    assert "cloud_files_state(TABLE(`ingest_studio`.`bronze`.`employees`))" in calls[1]
    assert "journal" not in calls[1]
    # commit_time is NULL before DBR 18.2, so the time falls back to discovery_time.
    assert "UNIX_MILLIS(COALESCE(commit_time, discovery_time))" in calls[1]
    with pytest.raises(WorkspaceError):
        ws.file_state("a59984df2f4473d9", "bronze", ["x`; DROP"])


def test_job_wheels_are_checked_and_put_in_the_app_folder():
    """Finding 2: the job wheels come from the app code, with a hash check, into the app's own workspace folder."""
    ws = workspace()
    ws.ensure_onboarding_job("hr_payroll", "/x.json", SETTINGS["compute"], None)
    env = ws.client.jobs.create.call_args.kwargs["environments"][0]
    assert env.spec.dependencies == [SETUPTOOLS, WHEEL]
    uploads = {c.args[0]: c.args[1].read() for c in ws.client.workspace.upload.call_args_list}
    assert uploads == {f"{FOLDER}/{name}": data for name, data in FAKE_BYTES.items()}
    assert all(c.kwargs["overwrite"] is True for c in ws.client.workspace.upload.call_args_list)
    assert not any("/Volumes/" in d or "pypi" in d.lower() for d in env.spec.dependencies)


@pytest.mark.parametrize("name", list(FAKE_BYTES))
@pytest.mark.parametrize("change", ["changed", "missing"])
def test_changed_or_missing_job_wheel_no_job(job_wheels, change, name):
    """The job must never run a changed wheel and never fall back to PyPI. Nothing is uploaded, not even part."""
    target = job_wheels / name
    if change == "changed":
        target.write_bytes(b"other code")
    else:
        target.unlink()
    ws = workspace()
    with pytest.raises(WorkspaceError, match="deploy script"):
        ws.ensure_onboarding_job("hr_payroll", "/x.json", SETTINGS["compute"], None)
    ws.client.jobs.create.assert_not_called()
    ws.client.workspace.upload.assert_not_called()
    if name == packages.SDP_META_WHEEL:
        # The pipeline needs only sdp-meta (no dependencies), so only a bad sdp-meta wheel stops it.
        with pytest.raises(WorkspaceError):
            ws.ensure_pipeline("hr_payroll", "bronze", SETTINGS, None)
        ws.client.pipelines.create.assert_not_called()
        ws.client.workspace.upload.assert_not_called()


def test_runner_notebook_installs_the_checked_wheel_without_dependencies():
    ws = workspace()
    ws.upload_runner_notebook()
    text = ws.client.workspace.import_.call_args.kwargs["content"]
    source = base64.b64decode(text).decode()
    assert f"%pip install --no-deps --no-index {WHEEL}" in source


def test_job_wheel_constants_match_the_deploy_script():
    """The deploy script and the app must name the same wheels and hashes."""
    real = importlib.reload(packages).JOB_WHEELS
    script = (Path(__file__).resolve().parents[2] / "scripts/deploy.sh").read_text()
    values = dict(re.findall(r'^([A-Z_0-9]+)="([^"$]*)"$', script, re.MULTILINE))
    from_script = {
        f"databricks_labs_sdp_meta-{values['SDP_META_VERSION']}-py3-none-any.whl": values["SDP_META_SHA256"],
        f"setuptools-{values['SETUPTOOLS_VERSION']}-py3-none-any.whl": values["SETUPTOOLS_SHA256"],
    }
    assert from_script == real
    assert 'SDP_META_WHEEL="databricks_labs_sdp_meta-${SDP_META_VERSION}-py3-none-any.whl"' in script
    assert 'SETUPTOOLS_WHEEL="setuptools-${SETUPTOOLS_VERSION}-py3-none-any.whl"' in script


def test_app_start_writes_the_runner_notebook_again(monkeypatch):
    """Existing pipelines then install the checked wheel from the app folder, also before their next load."""
    import databricks.sdk

    from ingest_studio.web import main

    client = MagicMock()
    client.current_user.me.return_value.user_name = "11111111-2222-3333-4444-555555555555"
    monkeypatch.setattr(databricks.sdk, "WorkspaceClient", lambda: client)
    started = []

    def fake_thread(target, args, daemon):
        started.append((target, args, daemon))
        return MagicMock()

    monkeypatch.setattr(main.threading, "Thread", fake_thread)
    main.build()
    # The write runs in the background, so a slow workspace cannot stop the app from opening its port.
    (target, args, daemon) = started[0]
    assert daemon is True and client.workspace.import_.call_count == 0
    assert target(*args) is True
    source = base64.b64decode(client.workspace.import_.call_args.kwargs["content"]).decode()
    assert f"%pip install --no-deps --no-index {WHEEL}" in source
    # A short error: it tries again. The app still starts when all attempts fail.
    client.workspace.import_.reset_mock()
    client.workspace.import_.side_effect = [RuntimeError("busy"), None]
    assert main._write_runner_notebook(args[0], attempts=3, wait=0) is True
    assert client.workspace.import_.call_count == 2
    client.workspace.import_.side_effect = RuntimeError("no access")
    assert main._write_runner_notebook(args[0], attempts=2, wait=0) is False


@pytest.mark.parametrize(
    ("version", "ok"),
    [
        ("16.4.x-scala2.12", True),
        ("15.4.x-scala2.12", True),
        ("15.4.x-cpu-ml-scala2.12", True),
        ("17.3.x-scala2.13", True),
        ("15.3.x-scala2.12", False),
        ("14.3.x-scala2.12", False),
        ("13.3.x-scala2.12", False),
        ("x; rm", False),
        ("", False),
    ],
)
def test_classic_runtime_must_be_15_4_or_later(version, ok):
    """Finding 3: older runtimes have databricks-sdk before 0.20, so the job would need PyPI."""
    assert classic_runtime_ok(version) is ok


def test_r4_ids_from_the_state_volume_must_belong_to_the_ingestion():
    ws = workspace()
    ws.client.pipelines.get.return_value.name = "ingest_studio_other"
    with pytest.raises(WorkspaceError):
        ws.ensure_pipeline("hr_payroll", "bronze", SETTINGS, "pipe-9")
    ws.client.pipelines.update.assert_not_called()
    ws.client.jobs.get.return_value.settings.name = "some_other_job"
    with pytest.raises(WorkspaceError):
        ws.ensure_onboarding_job("hr_payroll", "/x.json", SETTINGS["compute"], 7)
    ws.client.jobs.reset.assert_not_called()


def test_r4_no_wheel_no_job(tmp_path):
    ws = Workspace(MagicMock(), "ingest_studio", tmp_path / "empty")
    with pytest.raises(WorkspaceError):
        ws.ensure_onboarding_job("hr_payroll", "/x.json", SETTINGS["compute"], None)


def test_uploads_do_not_overlap():
    """The start of the app and a load can upload at the same time. The uploads run one after the other."""
    import threading
    import time as time_module

    ws = workspace()
    active, most = [0], [0]

    def slow_upload(*args, **kwargs):
        active[0] += 1
        most[0] = max(most[0], active[0])
        time_module.sleep(0.01)
        active[0] -= 1

    ws.client.workspace.upload.side_effect = slow_upload
    threads = [threading.Thread(target=ws.job_wheels) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most[0] == 1
    assert ws.client.workspace.upload.call_count == 8


def test_live1_file_state_without_discovery_time_uses_commit_time():
    """An older SQL engine has no discovery_time column: the app asks again with commit_time only."""
    ws = workspace()
    calls = []

    def fake_sql(warehouse, statement, params):
        calls.append(statement)
        if statement.startswith("SHOW TABLES"):
            return [["bronze", "employees", "false"]]
        if "discovery_time" in statement:
            raise WorkspaceError("SQL failed: [UNRESOLVED_COLUMN] discovery_time cannot be resolved")
        return [["employees", "/Volumes/a/b/c/e1.csv", "10", "1000", "2000", None]]

    ws.sql = fake_sql
    state = ws.file_state("a59984df2f4473d9", "bronze", ["employees"])
    assert state["employees"][0].committed == 2000 and state["employees"][0].state == ""
    assert "UNIX_MILLIS(commit_time)" in calls[-1]

    def broken(warehouse, statement, params):
        if statement.startswith("SHOW TABLES"):
            return [["bronze", "employees", "false"]]
        raise WorkspaceError("SQL failed: PERMISSION_DENIED")

    ws.sql = broken
    with pytest.raises(WorkspaceError):
        ws.file_state("a59984df2f4473d9", "bronze", ["employees"])


def test_schema_that_the_app_cannot_read_counts_as_existing():
    """Setup then runs the storage check, which gives a clear message, not a server error."""
    from databricks.sdk.errors import NotFound, PermissionDenied

    client = MagicMock()
    ws = Workspace(client, "ingest_studio")
    client.schemas.get.side_effect = PermissionDenied("no USE SCHEMA")
    assert ws.schema_exists("bronze") is True
    assert any("cannot use it" in p or "cannot be read" in p for p in ws.check_storage("bronze"))
    client.schemas.get.side_effect = NotFound("missing")
    assert ws.schema_exists("bronze") is False
