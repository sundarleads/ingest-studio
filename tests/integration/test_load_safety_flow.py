"""Flow tests for access checks, loads, reloads and pending plans (spec/07-tests.md, R cases)."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time

from test_app_flow import FOLDER, env, headers, load, monitor, scan_and_confirm, setup_all, wait

from fakes import ADMIN, OTHER, OWNER

__all__ = ["env"]


def _employees(m: dict) -> dict:
    return next(t for t in m["tables"] if t["table"] == "employees")


def test_user_token_is_checked_again_for_load_run_and_samples(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    draft = scan_and_confirm(client, "agency_x")
    table = draft["tables"][0]
    # The owner loses READ VOLUME after the scan.
    ws.readers["good-token"] = set()
    env["studio"]._read_cache.clear()
    assert client.get("/api/ingestions/agency_x/draft", headers=headers()).status_code == 403
    assert client.get("/api/ingestions/agency_x/scan", headers=headers()).status_code == 403
    sample = f"/api/ingestions/agency_x/draft/tables/{table['dataset_id']}/sample"
    assert client.get(sample, headers=headers()).status_code == 403
    assert client.post("/api/ingestions/agency_x/load", headers=headers()).status_code == 403
    # Admins are checked too.
    assert client.post("/api/ingestions/agency_x/load", headers=headers(ADMIN)).status_code == 403


def test_run_now_and_explain_need_read(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    m = monitor(client)
    ws.readers["good-token"] = set()
    env["studio"]._read_cache.clear()
    assert client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers()).status_code == 403
    body = {"update_id": m["runs"][0]["update_id"]}
    assert client.post("/api/ingestions/agency_x/explain", json=body, headers=headers()).status_code == 403
    # Explain is a POST now. A GET does not run it.
    assert client.get("/api/ingestions/agency_x/explain", headers=headers()).status_code == 405


def test_run_status_is_for_the_owner(env):
    client = env["client"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    assert client.get("/api/ingestions/agency_x/run", headers=headers(OTHER)).status_code == 403
    assert client.get("/api/ingestions/agency_x/run", headers=headers(ADMIN)).status_code == 200


def test_browse_shows_readable_volumes_and_hides_app_schemas(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    assert client.get("/api/browse/volumes?catalog=agency&schema=landing", headers=headers()).json() == ["files"]
    assert client.get("/api/browse/volumes?catalog=agency&schema=landing", headers=headers(token="x")).json() == []
    ws.list_schemas = lambda catalog: ["app", "bronze", "specs"]
    assert client.get("/api/browse/schemas?catalog=ingest_studio", headers=headers()).json() == ["bronze"]
    assert client.get("/api/warehouses", headers=headers(OWNER)).status_code == 403
    assert client.get("/api/schemas", headers=headers(OWNER)).status_code == 403
    assert client.get("/api/warehouses", headers=headers(ADMIN)).status_code == 200


def test_state_volume_check_ignores_case(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    ws.readers["good-token"].add("/Volumes/")
    r = client.post(
        "/api/ingestions/agency_x/scan", json={"folder": "/Volumes/INGEST_STUDIO/App/state/"}, headers=headers()
    )
    assert r.status_code == 400


def test_one_running_scan_for_each_user(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    gate = threading.Event()
    real = ws.storage_.list_dir

    def slow(path):
        gate.wait(5)
        return real(path)

    env["studio"].storage.list_dir = slow
    assert client.post("/api/ingestions/first_scan/scan", json={"folder": FOLDER}, headers=headers()).status_code == 200
    r = client.post("/api/ingestions/second_scan/scan", json={"folder": FOLDER}, headers=headers())
    # 409: a "wait" message, which the screen shows in amber, not as an error.
    assert r.status_code == 409 and "other scan" in r.json()["detail"]
    gate.set()
    wait(client, "/api/ingestions/first_scan/scan", lambda d: d["state"] != "running")


def test_sub_folder_in_a_loaded_table_blocks_runs(env):
    client, landing = env["client"], env["landing"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    archive = landing / "agency_x/hr_system/payroll/employees/archive"
    archive.mkdir()
    shutil.copy(archive.parent / "employees_20261001.csv", archive / "employees_20261001.csv")
    m = monitor(client)
    assert m["badge"] == "Sub-folder found"
    assert m["subfolders"] == [{"table": "employees", "folders": ["archive/"]}]
    r = client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers())
    assert r.status_code == 400 and "sub-folders" in r.json()["detail"]
    # A rescan blocks the folder, but the loaded table stays with its data.
    draft = scan_and_confirm(client, "agency_x", editing=True)
    kept = next(t for t in draft["tables"] if t["table"] == "employees")
    assert kept["include"] and kept["loaded"]
    review = client.get("/api/ingestions/agency_x/review", headers=headers()).json()
    assert not review["passed"]
    assert not next(c for c in review["checks"] if c["code"] == "subfolders")["passed"]


def test_file_state_error_is_shown_not_guessed(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    ws.state_fails = True
    m = monitor(client)
    assert not m["files_known"]
    assert m["new_files"] is None and m["changed_files"] == []
    assert m["badge"] == "Files not checked"
    assert any("file state" in problem for problem in m["problems"])
    assert "fake" not in json.dumps(m["problems"])


def test_onboarding_job_is_stopped_after_the_time_limit(env, monkeypatch):
    from ingest_studio.web import service

    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.job_state = ("RUNNING", "")
    monkeypatch.setattr(service, "JOB_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(service, "POLL_SECONDS", 0)
    run = load(client, "agency_x")
    assert run["task"]["state"] == "failed"
    assert "one hour" in run["task"]["error"]
    assert ws.cancelled == [10000]
    assert env["store"].read("agency_x", "plan.json") is None


def test_second_load_click_is_refused(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    gate = threading.Event()
    real = ws.job_run_state

    def slow(run_id):
        gate.wait(5)
        return real(run_id)

    ws.job_run_state = slow
    assert client.post("/api/ingestions/agency_x/load", headers=headers()).status_code == 200
    second = client.post("/api/ingestions/agency_x/load", headers=headers())
    assert second.status_code == 409 and "running" in second.json()["detail"]
    gate.set()
    wait(client, "/api/ingestions/agency_x/run", lambda d: d["task"]["state"] != "running")


def test_failed_first_load_name_stays_with_its_user(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.job_fails = True
    assert load(client, "agency_x")["task"]["state"] == "failed"
    env["studio"].drafts.clear()  # the app restarted
    r = client.post("/api/ingestions/agency_x/scan", json={"folder": FOLDER}, headers=headers(OTHER))
    assert r.status_code == 400
    r = client.post("/api/ingestions/agency_x/scan", json={"folder": FOLDER}, headers=headers())
    assert r.status_code == 200, r.text
    wait(client, "/api/ingestions/agency_x/scan", lambda d: d["state"] != "running")


def test_changed_options_of_a_loaded_table_reload_it(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    draft = scan_and_confirm(client, "agency_x", editing=True)
    journal = next(t for t in draft["tables"] if t["table"] == "journal")
    url = f"/api/ingestions/agency_x/draft/tables/{journal['dataset_id']}"
    view = client.patch(
        url, json={"changes": {"option": {"key": "header", "value": "false"}}}, headers=headers()
    ).json()
    journal = next(t for t in view["tables"] if t["table"] == "journal")
    assert "reload" in {r["code"] for r in journal["open_reasons"]}
    assert not client.get("/api/ingestions/agency_x/review", headers=headers()).json()["passed"]
    client.patch(url, json={"changes": {"confirm": {"code": "reload"}}}, headers=headers())
    review = client.get("/api/ingestions/agency_x/review", headers=headers()).json()
    assert review["passed"] and review["reload"] == ["journal"]
    run = load(client, "agency_x")
    assert run["task"]["state"] == "done", run["task"]
    selection = ws.updates["pipe-agency_x"][-1]["full_refresh_selection"]
    assert selection == ["ingest_studio.bronze.journal"]
    lines = {line["table"]: line["state"] for line in run["tables"]}
    assert lines["journal"] == "Loaded"
    assert lines["employees"] == "Not in this run"
    stored = env["store"].read("agency_x", "plan.json")
    assert all(not t.get("reload") for t in stored["tables"])
    assert monitor(client)["runs"][0]["lines"][0]["type"] == "Reloaded"


def test_loaded_table_cannot_be_renamed_or_excluded(env):
    client = env["client"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    draft = client.get("/api/ingestions/agency_x/draft", headers=headers()).json()
    table = draft["tables"][0]
    url = f"/api/ingestions/agency_x/draft/tables/{table['dataset_id']}"
    assert client.patch(url, json={"changes": {"table": "new_name"}}, headers=headers()).status_code == 400
    assert client.patch(url, json={"changes": {"include": False}}, headers=headers()).status_code == 400


def test_monitor_uses_a_short_cache(env):
    client, studio, landing = env["client"], env["studio"], env["landing"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    studio.monitor_cache_seconds = 60
    first = monitor(client)
    new = landing / "agency_x/hr_system/payroll/employees/employees_20261031.csv"
    new.write_text("employee_id,full_name,department,hire_date,monthly_salary\n1,A,B,2020-01-01,1\n")
    old = time.time() - 60
    os.utime(new, (old, old))
    assert monitor(client) == first
    client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers())
    assert monitor(client)["runs"][0]["number"] == 2


def test_new_files_and_changed_files_come_from_the_auto_loader_state(env):
    client, ws, landing = env["client"], env["ws"], env["landing"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    m = monitor(client)
    assert m["files_known"] and m["new_files"] == 0
    assert _employees(m)["files"] == 12
    folder = landing / "agency_x/hr_system/payroll/employees"
    changed = folder / "employees_20261002.csv"
    changed.write_text(changed.read_text() + "9999,Late Row,Finance,2021-01-01,1\n")
    m = monitor(client)
    assert m["changed_files"] == [f"{FOLDER}hr_system/payroll/employees/employees_20261002.csv"]
    assert _employees(m)["changed"] == 1
    assert m["badge"] == "1 changed files"
    # The state, not the app, decides what is loaded: a lost state shows all files as new.
    ws.state["employees"] = {}
    m = monitor(client)
    assert _employees(m)["new"] == 12


def test_files_read_by_two_tables_fail_the_review(env):
    client, store = env["client"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    # A changed state file gives a second loaded table the same folder and a filter that overlaps.
    plan = store.read("agency_x", "plan.json")
    employees = next(t for t in plan["tables"] if t["table"] == "employees")
    copy = {
        **json.loads(json.dumps(employees)),
        "dataset_id": "0" * 12,
        "table": "employees_copy",
        "data_flow_id": "999",
    }
    copy["glob"] = copy["base_options"]["pathGlobFilter"] = "employees_2026100[0-9]*.csv"
    plan["tables"].append(copy)
    store.write("agency_x", "plan.json", plan)
    env["studio"].drafts.clear()
    review = client.get("/api/ingestions/agency_x/review", headers=headers()).json()
    assert "checks" in review, review
    check = next(c for c in review["checks"] if c["code"] == "shared_files")
    assert not check["passed"] and "employees_20261001.csv" in check["detail"]


def test_a_new_filter_alone_does_not_reload_a_loaded_table(env):
    client, landing = env["client"], env["landing"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    # A file without a number widens the filter of employees. Auto Loader remembers the loaded files.
    folder = landing / "agency_x/hr_system/payroll/employees"
    (folder / "employees.csv").write_text((folder / "employees_20261001.csv").read_text())
    draft = scan_and_confirm(client, "agency_x", editing=True)
    employees = next(t for t in draft["tables"] if t["table"] == "employees")
    assert employees["glob"] != "employees_[0-9]*.csv"
    assert not employees["reload"]


# Reloads, file state and app state files ---------------------------------------------------------------------------


def _change_journal_header(client):
    draft = scan_and_confirm(client, "agency_x", editing=True)
    journal = next(t for t in draft["tables"] if t["table"] == "journal")
    url = f"/api/ingestions/agency_x/draft/tables/{journal['dataset_id']}"
    client.patch(url, json={"changes": {"option": {"key": "header", "value": "false"}}}, headers=headers())
    client.patch(url, json={"changes": {"confirm": {"code": "reload"}}}, headers=headers())
    return journal


def test_c1_reload_stays_pending_when_the_run_does_not_start(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    journal = _change_journal_header(client)
    ws.start_fails = True
    run = load(client, "agency_x")
    assert run["task"]["state"] == "failed"
    stored = store.read("agency_x", "plan.json")
    assert next(t for t in stored["tables"] if t["table"] == "journal")["reload_pending"]
    ws.start_fails = False
    m = monitor(client)
    assert m["badge"] == "Reload waiting" and m["reload_pending"] == ["journal"]
    r = client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers())
    assert r.status_code == 400 and "full reload" in r.json()["detail"]
    r = client.post("/api/ingestions/agency_x/run-now", json={"dataset_id": journal["dataset_id"]}, headers=headers())
    assert r.status_code == 200 and "update_id" in r.json(), r.text
    m = monitor(client)
    assert m["reload_pending"] == []
    assert not next(t for t in store.read("agency_x", "plan.json")["tables"] if t["table"] == "journal")[
        "reload_pending"
    ]
    assert client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers()).status_code == 200


def test_h3_reload_asks_first_when_loaded_files_are_gone(env):
    client, landing = env["client"], env["landing"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    employees = _employees(monitor(client))
    (landing / "agency_x/hr_system/payroll/employees/employees_20261001.csv").unlink()
    body = {"dataset_id": employees["dataset_id"]}
    answer = client.post("/api/ingestions/agency_x/run-now", json=body, headers=headers()).json()
    assert answer["needs_confirm"] and "employees (1 files)" in answer["message"]
    answer = client.post(
        "/api/ingestions/agency_x/run-now", json={**body, "confirm_missing": True}, headers=headers()
    ).json()
    assert "update_id" in answer


def test_m1_run_counts_are_kept_before_a_reload(env):
    client = env["client"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    m = monitor(client)
    employees = _employees(m)
    body = {"dataset_id": employees["dataset_id"], "confirm_missing": True}
    client.post("/api/ingestions/agency_x/run-now", json=body, headers=headers())
    m = monitor(client)
    run1 = next(r for r in m["runs"] if r["number"] == 1)
    assert next(line for line in run1["lines"] if line["table"] == "employees")["files"] == 12


def test_h1_files_that_no_table_reads_are_shown(env):
    client, landing = env["client"], env["landing"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    folder = landing / "agency_x/hr_system/payroll/employees"
    (folder / "EMPLOYEES_20261031.csv").write_text((folder / "employees_20261001.csv").read_text())
    m = monitor(client)
    assert m["unread_count"] == 1
    assert m["unread_files"] == ["hr_system/payroll/employees/EMPLOYEES_20261031.csv"]
    assert m["badge"] == "Files no table reads"


def test_l2_changed_resources_file_is_refused(env):
    client, store = env["client"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    resources = store.read("agency_x", "resources.json")
    store.write("agency_x", "resources.json", {**resources, "pipeline_id": "x/../y"})
    assert client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers()).status_code == 400
    store.write("agency_x", "runs.json", {"badge": "x", "badge_kind": "evil class"})
    item = next(i for i in client.get("/api/monitor", headers=headers()).json() if i["name"] == "agency_x")
    assert item["badge_kind"] == "skip"


def test_l4_large_requests_are_refused(env):
    client = env["client"]
    body = {"text": "x" * 300_000}
    r = client.post("/api/ingestions/agency_x/ai/request", json=body, headers=headers())
    assert r.status_code == 413


def test_m5_unknown_job_result_keeps_tables_loaded(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.job_state = ("RUNNING", "")
    from ingest_studio.web import service

    service.JOB_TIMEOUT_SECONDS, old = 0, service.JOB_TIMEOUT_SECONDS
    try:
        assert load(client, "agency_x")["task"]["state"] == "failed"
    finally:
        service.JOB_TIMEOUT_SECONDS = old
    assert store.read("agency_x", "plan.pending.json")[-1]["tables"]
    ws.job_state = None
    env["studio"].drafts.clear()
    draft = scan_and_confirm(client, "agency_x")
    assert all(t["loaded"] for t in draft["tables"] if t["include"])


# Pending plans and time zones ---------------------------------------------------------------------------


def test_r4_failed_job_keeps_its_plan_pending(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.job_fails = True
    assert load(client, "agency_x")["task"]["state"] == "failed"
    # The run can fail after it wrote the specs, so its plan stays pending.
    assert len(store.read("agency_x", "plan.pending.json")) == 1
    draft = scan_and_confirm(client, "agency_x")
    table = draft["tables"][0]
    assert table["loaded"]
    # A table without data can still leave.
    url = f"/api/ingestions/agency_x/draft/tables/{table['dataset_id']}"
    assert client.patch(url, json={"changes": {"include": False}}, headers=headers()).status_code == 200


def test_r7_error_before_the_run_leaves_nothing_pending(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")

    def broken(*_args, **_kwargs):
        raise RuntimeError("Jobs API is down (fake)")

    ws.ensure_onboarding_job = broken
    assert load(client, "agency_x")["task"]["state"] == "failed"
    assert store.read("agency_x", "plan.pending.json") == []


def test_r7_error_from_run_job_counts_as_unknown(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")

    def lost(_job_id):
        raise RuntimeError("The response was lost (fake)")

    ws.run_job = lost
    assert load(client, "agency_x")["task"]["state"] == "failed"
    assert len(store.read("agency_x", "plan.pending.json")) == 1


def test_r4_unknown_job_result_keeps_names_and_blocks_runs(env, monkeypatch):
    from ingest_studio.web import service

    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    draft = scan_and_confirm(client, "agency_x", editing=True)
    journal = next(t for t in draft["tables"] if t["table"] == "journal")
    url = f"/api/ingestions/agency_x/draft/tables/{journal['dataset_id']}"
    client.patch(url, json={"changes": {"description": "Changed in the unknown load"}}, headers=headers())
    ws.job_state = ("RUNNING", "")
    monkeypatch.setattr(service, "JOB_TIMEOUT_SECONDS", 0)
    assert load(client, "agency_x")["task"]["state"] == "failed"
    ws.job_state = None
    assert store.read("agency_x", "plan.pending.json")[-1]["tables"]
    r = client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers())
    assert r.status_code == 400 and "not known" in r.json()["detail"]
    env["studio"].drafts.clear()
    again = client.get("/api/ingestions/agency_x/draft", headers=headers()).json()
    kept = next(t for t in again["tables"] if t["dataset_id"] == journal["dataset_id"])
    assert kept["description"] == "Changed in the unknown load"


def test_r4_missing_table_folder_does_not_break_the_ingestion(env):
    client, landing = env["client"], env["landing"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    shutil.rmtree(landing / "agency_x/finance/gl/journal")
    m = monitor(client)
    assert any("journal is missing" in p for p in m["problems"])
    r = client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers())
    assert r.status_code == 200, r.text


def test_r4_ingestion_keeps_its_time_zone(env):
    client, store = env["client"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    assert store.read("agency_x", "plan.json")["time_zone"] == "Asia/Singapore"
    body = {"values": {"warehouse_id": "a59984df2f4473d9", "time_zone": "Europe/London"}}
    client.post("/api/settings/warehouse", json=body, headers=headers(ADMIN))
    scan_and_confirm(client, "agency_x", editing=True)
    load(client, "agency_x")
    assert store.read("agency_x", "plan.json")["time_zone"] == "Asia/Singapore"


def test_r4_table_without_data_can_leave(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.fail_tables = {"journal"}
    load(client, "agency_x")
    ws.state.pop("journal", None)
    ws.flows["agency_x"] = {
        u: {f: v for f, v in flows.items() if "journal" not in f} for u, flows in ws.flows["agency_x"].items()
    }
    draft = scan_and_confirm(client, "agency_x", editing=True)
    journal = next(t for t in draft["tables"] if t["table"] == "journal")
    employees = next(t for t in draft["tables"] if t["table"] == "employees")
    base = "/api/ingestions/agency_x/draft/tables/"
    assert (
        client.patch(base + journal["dataset_id"], json={"changes": {"include": False}}, headers=headers()).status_code
        == 200
    )
    r = client.patch(base + employees["dataset_id"], json={"changes": {"include": False}}, headers=headers())
    assert r.status_code == 400


# Tables that leave the ingestion ---------------------------------------------------------------------------


def test_r5_table_that_gets_data_after_it_left_blocks_the_load(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.fail_tables = {"journal"}
    load(client, "agency_x")
    ws.state.pop("journal", None)
    ws.flows["agency_x"] = {
        u: {f: v for f, v in flows.items() if "journal" not in f} for u, flows in ws.flows["agency_x"].items()
    }
    draft = scan_and_confirm(client, "agency_x", editing=True)
    journal = next(t for t in draft["tables"] if t["table"] == "journal")
    url = f"/api/ingestions/agency_x/draft/tables/{journal['dataset_id']}"
    assert client.patch(url, json={"changes": {"include": False}}, headers=headers()).status_code == 200
    # Data arrives after the user left the table out.
    ws.fail_tables = set()
    assert client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers()).status_code == 200
    review = client.get("/api/ingestions/agency_x/review", headers=headers()).json()
    check = next(c for c in review["checks"] if c["code"] == "leaving")
    assert not check["passed"] and "journal" in check["detail"]
    assert client.post("/api/ingestions/agency_x/load", headers=headers()).status_code == 400


def test_r5_busy_or_skipped_onboarding_keeps_the_pending_plan(env, monkeypatch):

    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    scan_and_confirm(client, "agency_x", editing=True)
    ws.job_state = ("UNKNOWN", "The onboarding run ended with the state SKIPPED.")
    assert load(client, "agency_x")["task"]["state"] == "failed"
    assert store.read("agency_x", "plan.pending.json")[-1]["tables"]
    ws.job_state = None
    ws.active = 1
    scan_and_confirm(client, "agency_x", editing=True)
    run = load(client, "agency_x")
    assert run["task"]["state"] == "failed" and "has not ended" in run["task"]["error"]
    assert run["task"]["busy"] is True  # a "wait" message: amber on the Run screen
    assert store.read("agency_x", "plan.pending.json")[-1]["tables"]


def test_r5_first_load_with_unknown_result_keeps_its_folder(env, monkeypatch):
    from ingest_studio.web import service

    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.job_state = ("RUNNING", "")
    monkeypatch.setattr(service, "JOB_TIMEOUT_SECONDS", 0)
    assert load(client, "agency_x")["task"]["state"] == "failed"
    r = client.post("/api/ingestions/other_one/scan", json={"folder": FOLDER + "hr_system/"}, headers=headers(ADMIN))
    assert r.status_code == 400 and "agency_x" in r.json()["detail"]


def test_r5_fix_is_refused_while_the_job_result_is_not_known(env, monkeypatch):
    from ingest_studio.web import service

    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    m = monitor(client)
    journal = next(t for t in m["tables"] if t["table"] == "journal")
    scan_and_confirm(client, "agency_x", editing=True)
    ws.job_state = ("RUNNING", "")
    monkeypatch.setattr(service, "JOB_TIMEOUT_SECONDS", 0)
    assert load(client, "agency_x")["task"]["state"] == "failed"
    ws.job_state = None
    env["studio"].drafts.clear()
    fix = {"fix": {"dataset_id": journal["dataset_id"], "options": {"sep": ";"}}}
    r = client.post("/api/ingestions/agency_x/fix", json=fix, headers=headers())
    assert r.status_code == 400 and "not known" in r.json()["detail"]


def test_r5_a_table_missing_from_the_plan_counts_as_leaving(env):
    client, store = env["client"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    studio = env["studio"]
    plan = store.read("agency_x", "plan.json")
    plan["tables"] = [t for t in plan["tables"] if t["table"] != "employees"]
    assert studio._leaving_with_data("agency_x", plan) == ["employees"]


def test_r6_a_failed_load_keeps_the_earlier_pending_plan(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    draft = scan_and_confirm(client, "agency_x")
    journal = next(t for t in draft["tables"] if t["table"] == "journal")
    url = f"/api/ingestions/agency_x/draft/tables/{journal['dataset_id']}"
    client.patch(url, json={"changes": {"include": False}}, headers=headers())
    load(client, "agency_x")
    # Load 2 adds journal. Its result is not known: the specs can have journal now.
    scan_and_confirm(client, "agency_x", editing=True)
    client.patch(url, json={"changes": {"include": True}}, headers=headers())
    ws.job_state = ("UNKNOWN", "The onboarding run ended with the state SKIPPED.")
    assert load(client, "agency_x")["task"]["state"] == "failed"
    # Load 3 fails in a known way.
    ws.job_state = None
    ws.job_fails = True
    scan_and_confirm(client, "agency_x", editing=True)
    assert load(client, "agency_x")["task"]["state"] == "failed"
    pending = store.read("agency_x", "plan.pending.json")
    assert len(pending) == 2
    assert any(t["dataset_id"] == journal["dataset_id"] and t["include"] for t in pending[0]["tables"])
    assert client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers()).status_code == 400
    ws.job_fails = False
    env["studio"].drafts.clear()
    again = client.get("/api/ingestions/agency_x/draft", headers=headers()).json()
    kept = next(t for t in again["tables"] if t["dataset_id"] == journal["dataset_id"])
    assert kept["loaded"] and kept["include"]
    assert client.patch(url, json={"changes": {"table": "journal_new"}}, headers=headers()).status_code == 400


def test_r7_pending_list_stays_short_and_broken_file_is_refused(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.job_fails = True
    assert load(client, "agency_x")["task"]["state"] == "failed"
    one = store.read("agency_x", "plan.pending.json")[0]
    store.write("agency_x", "plan.pending.json", [one] * 50)
    scan_and_confirm(client, "agency_x")
    run = load(client, "agency_x")
    assert run["task"]["state"] == "failed" and "Too many" in run["task"]["error"]
    assert len(store.read("agency_x", "plan.pending.json")) == 50
    store.backend.write("ingestions/agency_x/plan.pending.json", b"{not json")
    env["studio"].drafts.clear()
    r = client.get("/api/ingestions/agency_x/draft", headers=headers())
    assert r.status_code in (400, 403)


def test_r8_running_schedule_blocks_a_table_from_leaving(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.fail_tables = {"journal"}
    load(client, "agency_x")
    ws.state.pop("journal", None)
    ws.flows["agency_x"] = {
        u: {f: v for f, v in flows.items() if "journal" not in f} for u, flows in ws.flows["agency_x"].items()
    }
    resources = env["store"].read("agency_x", "resources.json")
    env["store"].write("agency_x", "resources.json", {**resources, "schedule_job_id": 77})
    draft = scan_and_confirm(client, "agency_x", editing=True)
    journal = next(t for t in draft["tables"] if t["table"] == "journal")
    url = f"/api/ingestions/agency_x/draft/tables/{journal['dataset_id']}"
    client.patch(url, json={"changes": {"include": False}}, headers=headers())
    ws.active = 1
    review = client.get("/api/ingestions/agency_x/review", headers=headers()).json()
    assert not next(c for c in review["checks"] if c["code"] == "leaving")["passed"]
    ws.active = 0
    review = client.get("/api/ingestions/agency_x/review", headers=headers()).json()
    assert next(c for c in review["checks"] if c["code"] == "leaving")["passed"]


def test_r8_broken_plan_of_another_ingestion_stops_the_folder_check(env):
    client, store = env["client"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    store.backend.write("ingestions/agency_x/plan.json", b"{broken")
    r = client.post("/api/ingestions/other_one/scan", json={"folder": FOLDER}, headers=headers())
    assert r.status_code == 400 and "cannot be read" in r.json()["detail"]
    assert client.get("/api/monitor", headers=headers()).status_code == 200


def test_r9_rows_count_for_a_table_missing_from_the_plan(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    ws.state.pop("employees", None)  # the file state expired, but the event log has rows
    plan = store.read("agency_x", "plan.json")
    plan["tables"] = [t for t in plan["tables"] if t["table"] != "employees"]
    assert env["studio"]._leaving_with_data("agency_x", plan) == ["employees"]


def test_r9_empty_plan_of_another_ingestion_stops_the_folder_check(env):
    client, store = env["client"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    store.write("agency_x", "plan.json", {})
    r = client.post("/api/ingestions/other_one/scan", json={"folder": FOLDER}, headers=headers())
    assert r.status_code == 400


def test_l27_new_scan_of_a_pending_first_load_keeps_its_folder(env, monkeypatch):
    from ingest_studio.web import service

    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.job_state = ("RUNNING", "")
    monkeypatch.setattr(service, "JOB_TIMEOUT_SECONDS", 0)
    assert load(client, "agency_x")["task"]["state"] == "failed"
    ws.job_state = None
    r = client.post("/api/ingestions/agency_x/scan", json={"folder": FOLDER + "finance/"}, headers=headers())
    assert r.status_code == 400 and "first load of agency_x" in r.json()["detail"]
    # The same folder is still fine.
    assert client.post("/api/ingestions/agency_x/scan", json={"folder": FOLDER}, headers=headers()).status_code == 200
