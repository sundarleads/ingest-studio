"""End-to-end flow through the HTTP API with a fake workspace (spec/07-tests.md)."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ingest_studio.platform.state import LocalBackend, StateStore
from ingest_studio.web.main import create_app
from ingest_studio.web.service import Studio

from fakes import ADMIN, OTHER, OWNER, VOLUME, FakeWorkspace, MappedStorage

FOLDER = f"{VOLUME}/agency_x/"


def headers(user: str = OWNER, token: str = "good-token") -> dict:
    return {"X-Forwarded-Email": user, "X-Forwarded-Access-Token": token, "X-Ingest-Studio": "1"}


@pytest.fixture
def env(tmp_path, agency):
    landing = tmp_path / "landing"
    shutil.copytree(agency, landing / "agency_x")
    old = time.time() - 3600
    for path in landing.rglob("*"):
        os.utime(path, (old, old))
    storage = MappedStorage(landing)
    store = StateStore(LocalBackend(str(tmp_path / "state")))
    ws = FakeWorkspace(storage, store)
    studio = Studio(ws, store, storage, "ingest_studio", "a59984df2f4473d9", admins={ADMIN})
    studio.monitor_cache_seconds = 0
    client = TestClient(create_app(studio))
    return {"client": client, "ws": ws, "store": store, "landing": landing, "studio": studio}


def wait(client, url, done, user=OWNER):
    data = None
    for _ in range(200):
        data = client.get(url, headers=headers(user)).json()
        if done(data):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Timed out: {url} {data}")


def setup_all(client):
    h = headers(ADMIN)
    assert client.post("/api/settings/storage", json={"values": {"bronze_schema": "bronze"}}, headers=h).json()[
        "passed"
    ]
    body = {"values": {"type": "serverless", "environment_version": "4"}}
    assert client.post("/api/settings/compute", json=body, headers=h).json()["passed"]
    body = {"values": {"warehouse_id": "a59984df2f4473d9", "time_zone": "Asia/Singapore"}}
    assert client.post("/api/settings/warehouse", json=body, headers=h).json()["passed"]
    assert client.get("/api/settings", headers=h).json()["ready"]


def scan_and_confirm(client, name, editing=False, user=OWNER):
    response = client.post(
        f"/api/ingestions/{name}/scan", json={"folder": FOLDER, "editing": editing}, headers=headers(user)
    )
    assert response.status_code == 200, response.text
    wait(client, f"/api/ingestions/{name}/scan", lambda d: d["state"] != "running", user)
    draft = client.get(f"/api/ingestions/{name}/draft", headers=headers(user)).json()
    for table in draft["tables"]:
        for reason in table["open_reasons"]:
            r = client.patch(
                f"/api/ingestions/{name}/draft/tables/{table['dataset_id']}",
                json={"changes": {"confirm": {"code": reason["code"], "confirmed": True}}},
                headers=headers(user),
            )
            assert r.status_code == 200, r.text
    return client.get(f"/api/ingestions/{name}/draft", headers=headers(user)).json()


def load(client, name, user=OWNER):
    review = client.get(f"/api/ingestions/{name}/review", headers=headers(user)).json()
    assert review["passed"], review["checks"]
    assert client.post(f"/api/ingestions/{name}/load", headers=headers(user)).status_code == 200
    return wait(client, f"/api/ingestions/{name}/run", lambda d: d["task"] and d["task"]["state"] != "running", user)


def monitor(client, name="agency_x"):
    return client.get(f"/api/monitor/{name}", headers=headers()).json()


def test_setup_is_required(env):
    r = env["client"].post("/api/ingestions/hr_payroll/scan", json={"folder": FOLDER}, headers=headers())
    assert r.status_code == 400
    assert "Setup" in r.json()["detail"]


def test_setup_is_for_admins_only(env):
    r = env["client"].post(
        "/api/settings/storage", json={"values": {"bronze_schema": "bronze"}}, headers=headers(OWNER)
    )
    assert r.status_code == 403


@pytest.mark.parametrize("schema", ["app", "specs", "landing"])
def test_reserved_bronze_schema(env, schema):
    answer = (
        env["client"]
        .post("/api/settings/storage", json={"values": {"bronze_schema": schema}}, headers=headers(ADMIN))
        .json()
    )
    assert not answer["passed"]


def test_full_flow_runs_and_details(env):
    client, landing = env["client"], env["landing"]
    setup_all(client)
    draft = scan_and_confirm(client, "agency_x")
    assert draft["ready"]
    legacy = next(t for t in draft["tables"] if t["table"] == "legacy_extract")
    client.patch(
        f"/api/ingestions/agency_x/draft/tables/{legacy['dataset_id']}",
        json={"changes": {"include": False}},
        headers=headers(),
    )
    run = load(client, "agency_x")
    assert run["task"]["state"] == "done", run["task"]
    assert [s["state"] for s in run["task"]["steps"]] == ["done"] * 4
    assert run["update_state"] == "COMPLETED"
    assert all(t["state"] == "Loaded" for t in run["tables"])

    onboarding = json.loads(env["store"].read("agency_x", "onboarding.json"))
    assert len(onboarding) == len(draft["tables"]) - 1
    assert {r["data_flow_group"] for r in onboarding} == {"agency_x"}
    assert len({r["data_flow_id"] for r in onboarding}) == len(onboarding)
    assert all(r["bronze_reader_options"].get("pathGlobFilter") for r in onboarding)

    m = monitor(client)
    assert len(m["runs"]) == 1
    run1 = m["runs"][0]
    assert run1["totals"]["new_tables"] == len(onboarding)
    assert all(line["type"] == "New table" for line in run1["lines"])
    employees = next(line for line in run1["lines"] if line["table"] == "employees")
    assert employees["files"] == 12
    assert employees["rows"] == 12 * 40
    # periods.xlsx feeds two tables (one for each sheet), so it counts one time.
    assert m["files_loaded"] == run1["totals"]["files"] == sum(line["files"] for line in run1["lines"]) - 1
    assert m["new_files"] == 0
    assert m["badge"] == "Up to date"

    # Day 2: new files for employees, plus a new folder with a new table.
    folder = landing / "agency_x/hr_system/payroll/employees"
    for day in (13, 14):
        (folder / f"employees_202610{day}.csv").write_text(
            "employee_id,full_name,department,hire_date,monthly_salary\n9001,A B,Finance,2020-01-01,5000\n"
        )
    allowances = landing / "agency_x/hr_system/payroll/allowances"
    allowances.mkdir()
    (allowances / "allowances_20261023.csv").write_text(
        "employee_id,allowance,amount\n1001,Transport,120.50\n1002,Meal,80.00\n"
    )
    old = time.time() - 60
    for path in [*folder.glob("employees_2026101[34].csv"), allowances / "allowances_20261023.csv"]:
        os.utime(path, (old, old))

    env["studio"]._folder_cache.clear()
    m = monitor(client)
    assert m["new_files"] == 2
    assert m["new_folders"] == ["hr_system/payroll/allowances/"]
    assert m["badge"] == "New files to load"

    scan_and_confirm(client, "agency_x", editing=True)
    run = load(client, "agency_x")
    assert run["task"]["state"] == "done", run["task"]
    m = monitor(client)
    run2 = m["runs"][0]
    assert run2["number"] == 2
    types = {line["table"]: line["type"] for line in run2["lines"] if line["rows"]}
    assert types == {"employees": "New rows", "allowances": "New table"}
    files = {line["table"]: line["files"] for line in run2["lines"]}
    assert files["employees"] == 2
    assert files["allowances"] == 1
    assert run2["totals"]["rows"] == 4
    assert run2["totals"]["files"] == 3
    onboarding2 = json.loads(env["store"].read("agency_x", "onboarding.json"))
    ids_before = {r["bronze_table"]: r["data_flow_id"] for r in onboarding}
    ids_after = {r["bronze_table"]: r["data_flow_id"] for r in onboarding2}
    assert all(ids_after[t] == i for t, i in ids_before.items())

    # A changed file is shown and is not loaded. Reload table clears it.
    changed = folder / "employees_20261001.csv"
    changed.write_text(changed.read_text() + "9999,Late Row,Finance,2021-01-01,1\n")
    m = monitor(client)
    assert m["changed_files"] == [f"{FOLDER}hr_system/payroll/employees/employees_20261001.csv"]
    time.sleep(0.01)
    table = next(t for t in m["tables"] if t["table"] == "employees")
    r = client.post("/api/ingestions/agency_x/run-now", json={"dataset_id": table["dataset_id"]}, headers=headers())
    assert r.status_code == 200, r.text
    m = monitor(client)
    assert m["changed_files"] == []
    run3 = m["runs"][0]
    assert {line["table"]: line["type"] for line in run3["lines"]} == {"employees": "Reloaded"}
    reloaded = next(t for t in m["tables"] if t["table"] == "employees")
    assert reloaded["rows"] == 12 * 40 + 1 + 2


def test_h1_reload_table_keeps_new_files_of_other_tables_waiting(env):
    client, landing = env["client"], env["landing"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    monitor(client)
    journal = landing / "agency_x/finance/gl/journal"
    new = journal / "journal_20261031.txt.gz"
    shutil.copy(journal / "journal_20261001.txt.gz", new)
    old = time.time() - 60
    os.utime(new, (old, old))
    m = monitor(client)
    assert m["new_files"] == 1
    employees = next(t for t in m["tables"] if t["table"] == "employees")
    client.post("/api/ingestions/agency_x/run-now", json={"dataset_id": employees["dataset_id"]}, headers=headers())
    m = monitor(client)
    assert m["new_files"] == 1, "The journal file was not read, so it must still wait."
    assert m["badge"] == "New files to load"
    client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers())
    m = monitor(client)
    assert m["new_files"] == 0
    journal_line = next(line for line in m["runs"][0]["lines"] if line["table"] == "journal")
    assert journal_line["files"] == 1 and journal_line["type"] == "New rows"


def test_h4_failed_update_records_completed_tables(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.fail_tables = {"journal"}
    load(client, "agency_x")
    m = monitor(client)
    assert m["runs"][0]["state"] == "Failed"
    assert m["badge"] == "Last run failed"
    lines = {line["table"]: line for line in m["runs"][0]["lines"]}
    assert lines["employees"]["files"] == 12
    assert lines["journal"]["files"] == 0
    assert m["new_files"] == 8, "The journal files were not read."
    ws.fail_tables = set()
    client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers())
    m = monitor(client)
    assert m["new_files"] == 0
    run2 = {line["table"]: line for line in m["runs"][0]["lines"]}
    assert run2["journal"]["files"] == 8
    assert run2["employees"]["files"] == 0


def test_monitor_without_event_log_uses_selection(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    ws.event_log = False
    load(client, "agency_x")
    m = monitor(client)
    assert m["files_loaded"] > 0


def test_h5_failed_onboarding_keeps_the_current_plan(env):
    client, ws, store = env["client"], env["ws"], env["store"]
    setup_all(client)
    draft = scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    before = store.read("agency_x", "plan.json")
    employees = next(t for t in draft["tables"] if t["table"] == "employees")
    scan_and_confirm(client, "agency_x", editing=True)
    client.patch(
        f"/api/ingestions/agency_x/draft/tables/{employees['dataset_id']}",
        json={"changes": {"description": "Employees of agency X"}},
        headers=headers(),
    )
    ws.job_fails = True
    run = load(client, "agency_x")
    assert run["task"]["state"] == "failed"
    assert "onboarding job failed" in run["task"]["error"]
    assert store.read("agency_x", "plan.json") == before


def test_access_rules(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    # No user token: the app cannot check access.
    r = client.post("/api/ingestions/agency_x/scan", json={"folder": FOLDER}, headers=headers(token=""))
    assert r.status_code == 403
    # A user without READ VOLUME.
    r = client.post("/api/ingestions/agency_x/scan", json={"folder": FOLDER}, headers=headers(token="other-token"))
    assert r.status_code == 403
    r = client.get("/api/browse/folders", params={"path": FOLDER}, headers=headers(token="other-token"))
    assert r.status_code == 403
    # The app state volume is never a landing folder.
    ws.readers["good-token"].add("/Volumes/ingest_studio/")
    r = client.post(
        "/api/ingestions/agency_x/scan",
        json={"folder": "/Volumes/ingest_studio/app/state/"},
        headers=headers(),
    )
    assert r.status_code == 400
    # Owner rules.
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    assert client.get("/api/ingestions/agency_x/draft", headers=headers(OTHER)).status_code == 403
    assert client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers(OTHER)).status_code == 403
    assert client.post("/api/ingestions/agency_x/stop", headers=headers(OTHER)).status_code == 403
    assert client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers(ADMIN)).status_code == 200
    assert client.get("/api/monitor/agency_x", headers=headers(OTHER)).status_code == 200


def test_same_draft_name_by_another_user(env):
    client = env["client"]
    setup_all(client)
    r = client.post("/api/ingestions/payroll/scan", json={"folder": FOLDER}, headers=headers())
    assert r.status_code == 200
    wait(client, "/api/ingestions/payroll/scan", lambda d: d["state"] != "running")
    r = client.post("/api/ingestions/payroll/scan", json={"folder": FOLDER}, headers=headers(OTHER))
    assert r.status_code == 400
    assert client.get("/api/ingestions/payroll/scan", headers=headers(OTHER)).status_code == 403


def test_csrf_guard(env):
    client = env["client"]
    h = headers(ADMIN)
    h.pop("X-Ingest-Studio")
    r = client.post("/api/settings/storage", json={"values": {"bronze_schema": "bronze"}}, headers=h)
    assert r.status_code == 403
    h = headers(ADMIN)
    h["Sec-Fetch-Site"] = "cross-site"
    r = client.post("/api/settings/storage", json={"values": {"bronze_schema": "bronze"}}, headers=h)
    assert r.status_code == 403
    h = headers(ADMIN)
    h["Content-Type"] = "text/plain"
    r = client.post("/api/settings/storage", content=b'{"values": {}}', headers=h)
    assert r.status_code == 415


def test_server_errors_are_generic(env):
    def boom(*_args, **_kwargs):
        raise RuntimeError("secret path /Volumes/agency_y/hidden")

    env["ws"].list_catalogs = boom
    client = TestClient(env["client"].app, raise_server_exceptions=False)
    r = client.get("/api/browse/catalogs", headers=headers())
    assert r.status_code == 500
    assert "agency_y" not in r.text and "reference" in r.text


def test_stored_plan_is_checked_again(env):
    client, store = env["client"], env["store"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    plan = store.read("agency_x", "plan.json")
    plan["tables"][0]["base_options"]["cloudFiles.includeExistingFiles"] = "false"
    store.write("agency_x", "plan.json", plan)
    r = client.get("/api/monitor/agency_x", headers=headers())
    assert r.status_code == 400
    plan["tables"][0]["base_options"].pop("cloudFiles.includeExistingFiles")
    plan["tables"][0]["folder"] = "/Volumes/other/secret/vol/x/"
    store.write("agency_x", "plan.json", plan)
    assert client.get("/api/monitor/agency_x", headers=headers()).status_code == 400


def test_monitor_is_not_blocked_by_a_long_load(env):
    client, ws, studio = env["client"], env["ws"], env["studio"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    scan_and_confirm(client, "agency_x", editing=True)
    gate = threading.Event()
    real = ws.job_run_state

    def slow(run_id):
        gate.wait(5)
        return real(run_id)

    ws.job_run_state = slow
    assert client.post("/api/ingestions/agency_x/load", headers=headers()).status_code == 200
    started = time.time()
    m = client.get("/api/monitor/agency_x", headers=headers()).json()
    assert time.time() - started < 3
    assert m["badge"] == "Running"
    assert client.post("/api/ingestions/agency_x/run-now", json={}, headers=headers()).status_code == 400
    gate.set()
    wait(client, "/api/ingestions/agency_x/run", lambda d: d["task"]["state"] != "running")
    assert studio.tasks["agency_x"].state == "done"


def test_failed_run_and_explain(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    assert client.post(
        "/api/settings/ai", json={"values": {"enabled": True, "endpoint": "chat-model"}}, headers=headers(ADMIN)
    ).json()["passed"]
    scan_and_confirm(client, "agency_x")
    ws.fail_tables = {"journal"}
    load(client, "agency_x")
    m = monitor(client)
    journal = next(t for t in m["tables"] if t["table"] == "journal")
    ws.chat_answer = json.dumps(
        {"explanation": "The delimiter is wrong.", "fix": {"table": "journal", "options": {"sep": ";", "path": "/x"}}}
    )
    explained = client.post(
        "/api/ingestions/agency_x/explain", json={"update_id": m["runs"][0]["update_id"]}, headers=headers()
    ).json()
    assert explained["errors"]
    assert explained["ai"]["fix"] == {"table": "journal", "dataset_id": journal["dataset_id"], "options": {"sep": ";"}}
    assert explained["ai"]["dropped"]
    # Values in the error line do not go to AI.
    assert "S1234567D" not in ws.chat_prompts[-1] and "Tan Ah Kow" not in ws.chat_prompts[-1]


def test_overlapping_folder_refused(env):
    client = env["client"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    r = client.post("/api/ingestions/payroll_only/scan", json={"folder": FOLDER + "hr_system/"}, headers=headers())
    assert r.status_code == 400
    assert "agency_x" in r.json()["detail"]


@pytest.mark.parametrize(
    "folder",
    [
        "/Volumes/agency/landing/files/../../x/",
        "/etc/passwd",
        "/Volumes/agency/landing/",
        "/Volumes/agency/landing/files/a\\b/",
        "/Volumes/agency/land ing/files/",
    ],
)
def test_p06_bad_paths_refused(env, folder):
    client = env["client"]
    setup_all(client)
    r = client.post("/api/ingestions/agency_x/scan", json={"folder": folder}, headers=headers())
    assert r.status_code == 400
    r = client.get("/api/browse/folders", params={"path": folder}, headers=headers())
    assert r.status_code == 400


def test_bad_names_refused(env):
    client = env["client"]
    assert client.get("/api/ingestions/Bad%20Name/draft", headers=headers()).status_code == 400
    assert client.get("/api/ingestions/x/draft", headers=headers()).status_code == 400
    r = client.patch("/api/ingestions/agency_x/draft/tables/..%2f..", json={"changes": {}}, headers=headers())
    assert r.status_code in (400, 404)


def test_security_headers(env):
    r = env["client"].get("/")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "form-action 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert env["client"].get("/docs").status_code == 404


def test_ai_flow(env):
    client, ws = env["client"], env["ws"]
    setup_all(client)
    assert client.post(
        "/api/settings/ai", json={"values": {"enabled": True, "endpoint": "chat-model"}}, headers=headers(ADMIN)
    ).json()["passed"]
    draft = scan_and_confirm(client, "agency_x")
    employees = next(t for t in draft["tables"] if t["table"] == "employees")
    journal = next(t for t in draft["tables"] if t["table"] == "journal")
    ws.chat_answer = json.dumps(
        {
            "changes": [
                {"op": "rename", "id": employees["dataset_id"], "value": "hr_employees"},
                {"op": "rename", "id": journal["dataset_id"], "value": "Bad Name"},
                {"op": "cluster", "id": journal["dataset_id"], "value": {"mode": "columns", "columns": ["nope"]}},
                {"op": "drop_table", "id": journal["dataset_id"], "value": True},
            ]
        }
    )
    proposal = client.post("/api/ingestions/agency_x/ai/request", json={"text": "prefix hr tables"}, headers=headers())
    proposal = proposal.json()
    assert [c["new"] for c in proposal["changes"]] == ["hr_employees"]
    assert len(proposal["dropped"]) == 3
    prompt = ws.chat_prompts[-1]
    assert "Mei Ling" not in prompt and "Raffles Place" not in prompt and "Café" not in prompt
    applied = client.post(
        "/api/ingestions/agency_x/ai/apply", json={"changes": proposal["changes"]}, headers=headers()
    ).json()
    assert any(t["table"] == "hr_employees" for t in applied["tables"])
    ws.chat_answer = "Sure! Here are some names."
    r = client.post("/api/ingestions/agency_x/ai/suggest", headers=headers())
    assert r.status_code == 400
    assert "not usable" in r.json()["detail"]


def test_sample_follows_options(env):
    client = env["client"]
    setup_all(client)
    draft = scan_and_confirm(client, "agency_x")
    accounts = next(t for t in draft["tables"] if t["table"] == "accounts")
    url = f"/api/ingestions/agency_x/draft/tables/{accounts['dataset_id']}/sample"
    sample = client.get(url, headers=headers()).json()
    assert sample["rows"][0][1] == "Café Operations"
    client.patch(
        f"/api/ingestions/agency_x/draft/tables/{accounts['dataset_id']}",
        json={"changes": {"option": {"key": "sep", "value": "|"}}},
        headers=headers(),
    )
    sample = client.get(url, headers=headers()).json()
    assert sample["columns"] == ["account_no,account_name,postal_code,open_date,branch"]
    r = client.patch(
        f"/api/ingestions/agency_x/draft/tables/{accounts['dataset_id']}",
        json={"changes": {"option": {"key": "encoding", "value": "rot13"}}},
        headers=headers(),
    )
    assert r.status_code == 400


def test_static_files_have_no_inner_html():
    js = (Path(__file__).resolve().parents[2] / "src/ingest_studio/web/static/app.js").read_text()
    assert "innerHTML" not in js
    assert "insertAdjacentHTML" not in js
    assert "eval(" not in js


@pytest.mark.parametrize(
    ("version", "passed"),
    [("16.4.x-scala2.12", True), ("15.4.x-cpu-ml-scala2.12", True), ("14.3.x-scala2.12", False)],
)
def test_setup_classic_runtime(env, version, passed):
    """Classic compute: 15.4 or later only, so the onboarding job finds databricks-sdk 0.20 or later on the compute."""
    body = {"values": {"type": "classic", "spark_version": version, "node_type_id": "i3.xlarge", "num_workers": 1}}
    result = env["client"].post("/api/settings/compute", json=body, headers=headers(ADMIN)).json()
    assert result["passed"] is passed
    if not passed:
        assert any("15.4 or later" in p for p in result["problems"])
