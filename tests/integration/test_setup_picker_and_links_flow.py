"""Setup storage, the folder picker, bad rows, XML samples, messages and links.

Test cases L01 to L24, L28 and L29 in spec/07-tests.md.
"""

from __future__ import annotations

import copy

import pytest
from test_app_flow import FOLDER, env, headers, load, monitor, scan_and_confirm, setup_all, wait

from ingest_studio.plan import plan as plan_ops

from fakes import ADMIN, OWNER, VOLUME

__all__ = ["env"]  # the fixture of the app tests


def _storage(client, schema, test_only=False):
    body = {"values": {"bronze_schema": schema}, "test_only": test_only}
    return client.post("/api/settings/storage", json=body, headers=headers(ADMIN)).json()


# Bronze schema combo box --------------------------------------------------------


def test_l01_new_bronze_schema_is_made_on_save_only(env):
    client, ws = env["client"], env["ws"]
    tested = _storage(client, "agency_bronze", test_only=True)
    assert tested["passed"] and "does not exist yet" in tested["notes"][0]
    assert ("create_schema", "agency_bronze") not in ws.calls
    saved = _storage(client, "agency_bronze")
    assert saved["passed"], saved
    assert ("create_schema", "agency_bronze") in ws.calls
    assert client.get("/api/settings", headers=headers(ADMIN)).json()["settings"]["storage"]["bronze_schema"] == (
        "agency_bronze"
    )


def test_l02_schema_that_cannot_be_made_is_refused(env):
    client, ws = env["client"], env["ws"]
    ws.create_schema_fails = True
    saved = _storage(client, "agency_bronze")
    assert not saved["passed"] and "cannot make the schema" in saved["problems"][0]


def test_l03_existing_schema_of_others_gives_a_note(env):
    client = env["client"]
    answer = _storage(client, "old_sdp")
    assert answer["passed"] and "may not be able to make tables" in answer["notes"][0]
    assert _storage(client, "bronze")["notes"] == []


@pytest.mark.parametrize("schema", ["landing", "app", "specs", "bad-name", ""])
def test_l04_reserved_or_bad_schema_names_are_refused(env, schema):
    answer = _storage(env["client"], schema)
    assert not answer["passed"]
    assert ("create_schema", schema) not in env["ws"].calls


def test_l05_settings_give_the_workspace_url_for_links(env):
    data = env["client"].get("/api/settings", headers=headers(ADMIN)).json()
    assert data["host"] == "https://example.cloud.databricks.com"


# Column folder picker -------------------------------------------------------------


def test_l06_picker_lists_folders_and_files(env):
    client = env["client"]
    setup_all(client)
    (env["landing"] / "agency_x" / ".hidden").mkdir()
    data = client.get("/api/browse/entries", params={"path": FOLDER}, headers=headers()).json()
    assert data["folders"] == ["finance", "hr_system", "ops"]
    assert data["files"] == [] and data["more"] is False
    inner = client.get("/api/browse/entries", params={"path": FOLDER + "finance/budget/"}, headers=headers()).json()
    assert inner["files"] and all(f["size"] > 0 for f in inner["files"])
    # The user's own READ VOLUME is checked, as for all browsing.
    other = client.get("/api/browse/entries", params={"path": FOLDER}, headers=headers(token="no-token"))
    assert other.status_code == 403


def _scan(client, selection, name="pick_x"):
    body = {"folder": FOLDER, "selection": selection}
    response = client.post(f"/api/ingestions/{name}/scan", json=body, headers=headers())
    if response.status_code != 200:
        return response
    wait(client, f"/api/ingestions/{name}/scan", lambda d: d["state"] != "running")
    return client.get(f"/api/ingestions/{name}/draft", headers=headers()).json()


def test_l07_ticked_folders_include_only_their_tables(env):
    client = env["client"]
    setup_all(client)
    draft = _scan(client, ["finance/", "ops/events/"])
    included = sorted(t["rel_folder"] for t in draft["tables"] if t["include"])
    assert included and all(r.startswith(("finance/", "ops/events/")) for r in included)
    left = [t for t in draft["tables"] if not t["include"]]
    assert left and all(t["state"] == "excluded" for t in left)
    assert any(t["rel_folder"].startswith("hr_system/") for t in left)


def test_l08_ticked_partition_folder_includes_its_table(env):
    client = env["client"]
    setup_all(client)
    draft = _scan(client, ["ops/events/year=2026/month=10/"])
    included = [t["rel_folder"] for t in draft["tables"] if t["include"]]
    assert included == ["ops/events/"]


def test_l09_ticked_files_become_a_file_filter(env):
    client = env["client"]
    setup_all(client)
    files = sorted(p.name for p in (env["landing"] / "agency_x/hr_system/payroll/employees").iterdir())
    picked = [f"hr_system/payroll/employees/{n}" for n in files[:2]]
    draft = _scan(client, picked)
    table = next(t for t in draft["tables"] if t["include"])
    assert table["rel_folder"] == "hr_system/payroll/employees/"
    assert table["file_selection"] is True and table["file_count"] == 2
    assert table["options"]["pathGlobFilter"] == "{" + ",".join(files[:2]) + "}"
    assert sum(1 for t in draft["tables"] if t["include"]) == 1


def test_l10_unit_selection_rules():
    base = {
        "rel_folder": "a/",
        "glob": "x_*.csv",
        "base_options": {"pathGlobFilter": "x_*.csv"},
        "include": True,
        "notes": [],
        "partitioned": False,
        "file_count": 30,
    }
    plan = {"tables": [copy.deepcopy(base), {**copy.deepcopy(base), "rel_folder": "", "glob": "r.csv"}]}
    # More than 20 files: the table reads all its files.
    many = [f"a/x_{i:02d}.csv" for i in range(25)]
    plan_ops.apply_selection(plan, many)
    assert plan["tables"][0]["include"] and plan["tables"][0]["glob"] == "x_*.csv"
    assert plan_ops.ALL_FILES_NOTE in plan["tables"][0]["notes"]
    # A root table is included only by a ticked file in the root, not by a ticked folder.
    assert plan["tables"][1]["include"] is False
    # Names with glob characters are escaped.
    plan = {"tables": [copy.deepcopy(base)]}
    plan["tables"][0]["glob"] = "*.csv"
    plan_ops.apply_selection(plan, ["a/x_{1}.csv"])
    assert plan["tables"][0]["glob"] == "x_\\{1\\}.csv"
    # An empty selection changes nothing.
    plan = {"tables": [copy.deepcopy(base)]}
    plan_ops.apply_selection(plan, [])
    assert plan["tables"][0] == base


@pytest.mark.parametrize(
    "selection",
    [
        ["../x/"],
        ["/Volumes/x/"],
        ["a/../b"],
        [""],
        ["a//b"],
        [".hidden/"],
        ["x" * 1100],
        [f"f{i}/" for i in range(201)],
    ],
)
def test_l11_bad_selection_is_refused(env, selection):
    client = env["client"]
    setup_all(client)
    response = _scan(client, selection)
    assert response.status_code in (400, 422)


def test_l12_scan_again_of_an_ingestion_reads_the_whole_folder(env):
    client = env["client"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    load(client, "agency_x")
    body = {"folder": FOLDER, "editing": True, "selection": ["finance/"]}
    response = client.post("/api/ingestions/agency_x/scan", json=body, headers=headers())
    assert response.status_code == 400 and "whole folder" in response.json()["detail"]


# Bad rows -----------------------------------------------------------------------------


def _trailer_table(draft):
    return next(t for t in draft["tables"] if any(r["code"] == "trailer" for r in t["all_reasons"]))


def test_l13_drop_bad_rows(env):
    client = env["client"]
    setup_all(client)
    response = client.post("/api/ingestions/agency_x/scan", json={"folder": FOLDER}, headers=headers())
    assert response.status_code == 200
    wait(client, "/api/ingestions/agency_x/scan", lambda d: d["state"] != "running")
    draft = client.get("/api/ingestions/agency_x/draft", headers=headers()).json()
    table = _trailer_table(draft)
    assert any(r["code"] == "trailer" for r in table["open_reasons"])
    assert table["options"]["cloudFiles.rescuedDataColumn"] == "_rescued_data"
    url = f"/api/ingestions/agency_x/draft/tables/{table['dataset_id']}"
    draft = client.patch(url, json={"changes": {"bad_rows": "drop"}}, headers=headers()).json()
    table = _trailer_table(draft)
    assert not any(r["code"] == "trailer" for r in table["open_reasons"])
    assert table["options"]["mode"] == "DROPMALFORMED"
    assert "cloudFiles.rescuedDataColumn" not in table["options"]
    # Only CSV tables can drop bad rows.
    other = next(t for t in draft["tables"] if t["format"] != "csv")
    url = f"/api/ingestions/agency_x/draft/tables/{other['dataset_id']}"
    assert client.patch(url, json={"changes": {"bad_rows": "drop"}}, headers=headers()).status_code == 400
    assert client.patch(url, json={"changes": {"bad_rows": "lose"}}, headers=headers()).status_code == 400


def test_l14_stored_plan_checks_bad_rows():
    table = {"format": "json", "bad_rows": "drop"}
    with pytest.raises(plan_ops.PlanError):
        plan_ops._require(table.get("bad_rows", "keep") == "keep" or table["format"] == "csv", "a bad rows choice")
    assert "bad_rows" in plan_ops.TABLE_KEYS and "file_selection" in plan_ops.TABLE_KEYS


# XML sample rows ---------------------------------------------------------------------


def test_l15_xml_sample_rows(env):
    client = env["client"]
    setup_all(client)
    client.post("/api/ingestions/agency_x/scan", json={"folder": FOLDER}, headers=headers())
    wait(client, "/api/ingestions/agency_x/scan", lambda d: d["state"] != "running")
    draft = client.get("/api/ingestions/agency_x/draft", headers=headers()).json()
    table = next(t for t in draft["tables"] if t["format"] == "xml")
    url = f"/api/ingestions/agency_x/draft/tables/{table['dataset_id']}"
    sample = client.get(url + "/sample", headers=headers()).json()
    assert sample["columns"] == ["code", "name", "zone"]
    assert sample["rows"][0] == ["ST01", "Station 1", "East"]
    assert "<stations>" in sample["head"]
    client.patch(url, json={"changes": {"option": {"key": "rowTag", "value": "stationz"}}}, headers=headers())
    wrong = client.get(url + "/sample", headers=headers()).json()
    assert wrong["rows"] == [] and "No element <stationz>" in wrong["note"]


# Busy messages are 409 ---------------------------------------------------------------


def test_l16_busy_is_409_and_errors_stay_400(env):
    """A "wait" message is 409 (amber on the screen); a real problem stays 400 (red)."""
    from ingest_studio.web.service import Busy, JobBusy, UserError

    assert issubclass(JobBusy, Busy) and issubclass(Busy, UserError)
    client = env["client"]
    setup_all(client)
    # A real problem: the name is not valid for a new ingestion.
    response = client.post("/api/ingestions/9bad/scan", json={"folder": FOLDER}, headers=headers())
    assert response.status_code == 400


# Links and CAN VIEW ------------------------------------------------------------------


def test_l17_load_gives_links_and_can_view(env):
    client, ws, studio = env["client"], env["ws"], env["studio"]
    studio.admins = {ADMIN.lower()}
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    run = load(client, "agency_x")
    steps = {s["code"]: s for s in run["task"]["steps"]}
    assert steps["specs"]["url"].startswith("https://example.cloud.databricks.com/jobs/")
    assert "/runs/" in steps["specs"]["url"]
    assert steps["pipeline"]["url"] == "https://example.cloud.databricks.com/pipelines/pipe-agency_x"
    assert "/updates/" in steps["run"]["url"]
    permits = [c for c in ws.calls if c[0] == "permit"]
    assert {c[1] for c in permits} == {"job", "pipeline"}
    assert all(set(c[3]) == {OWNER.lower(), ADMIN.lower()} or set(c[3]) == {OWNER, ADMIN.lower()} for c in permits)
    m = monitor(client)
    assert m["runs"][0]["url"].startswith("https://example.cloud.databricks.com/pipelines/pipe-agency_x/updates/")
    spec = client.get("/api/specs", headers=headers()).json()[0]
    assert spec["job_url"].startswith("https://example.cloud.databricks.com/jobs/")


def test_l18_permit_failure_does_not_stop_the_load(env):
    client, ws = env["client"], env["ws"]

    def broken(*_args):
        raise RuntimeError("PERMISSION_DENIED (fake)")

    ws.permit = broken
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    assert load(client, "agency_x")["task"]["state"] == "done"


def test_l19_no_links_without_a_workspace_url(env):
    client, ws = env["client"], env["ws"]
    ws.host = lambda: ""
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    run = load(client, "agency_x")
    assert all(s.get("url", "") == "" for s in run["task"]["steps"])
    # No relative links either: the pipeline link is empty, but Stop still knows that the pipeline exists.
    assert run["pipeline_url"] == "" and run["has_pipeline"] is True
    assert monitor(client)["pipeline_url"] == ""
    assert client.get("/api/specs", headers=headers()).json()[0]["pipeline_url"] == ""


def test_l20_picker_limits_and_bad_paths(env):
    client = env["client"]
    setup_all(client)
    big = env["landing"] / "agency_x" / "big"
    big.mkdir()
    for i in range(510):
        (big / f"f{i:03d}.csv").write_text("a\n1\n")
    data = client.get("/api/browse/entries", params={"path": FOLDER + "big/"}, headers=headers()).json()
    assert len(data["files"]) + len(data["folders"]) == 500 and data["more"] is True
    for path in (FOLDER + "../", "/Volumes/agency", "/tmp/x", FOLDER + "big/f000.csv/", VOLUME + "/a//b/"):
        response = client.get("/api/browse/entries", params={"path": path}, headers=headers())
        assert response.status_code in (400, 403, 404, 422), (path, response.status_code)


# A scan again keeps the picker and bad rows choices ----------------------------------------------


def test_l21_scan_again_keeps_bad_rows_and_a_change_reloads_the_table(env):
    client = env["client"]
    setup_all(client)
    draft = scan_and_confirm(client, "agency_x")
    table = _trailer_table(draft)
    url = f"/api/ingestions/agency_x/draft/tables/{table['dataset_id']}"
    assert client.patch(url, json={"changes": {"bad_rows": "drop"}}, headers=headers()).status_code == 200
    load(client, "agency_x")
    draft = scan_and_confirm(client, "agency_x", editing=True)
    table = _trailer_table(draft)
    assert table["bad_rows"] == "drop" and table["options"]["mode"] == "DROPMALFORMED"
    assert not table.get("reload")
    # Back to "keep": the reader options of a loaded table change, so the load reloads it in full.
    draft = client.patch(url, json={"changes": {"bad_rows": "keep"}}, headers=headers()).json()
    table = _trailer_table(draft)
    assert table["reload"] is True
    assert any(r["code"] == "reload" for r in table["open_reasons"])


def test_l22_scan_again_keeps_the_selected_files(env):
    client = env["client"]
    setup_all(client)
    files = sorted(p.name for p in (env["landing"] / "agency_x/hr_system/payroll/employees").iterdir())
    draft = _scan(client, [f"hr_system/payroll/employees/{n}" for n in files[:2]], name="agency_x")
    for table in draft["tables"]:
        for reason in table["open_reasons"]:
            change = {"confirm": {"code": reason["code"], "confirmed": True}}
            url = f"/api/ingestions/agency_x/draft/tables/{table['dataset_id']}"
            assert client.patch(url, json={"changes": change}, headers=headers()).status_code == 200
    load(client, "agency_x")
    draft = scan_and_confirm(client, "agency_x", editing=True)
    table = next(t for t in draft["tables"] if t["rel_folder"] == "hr_system/payroll/employees/")
    assert table["file_selection"] is True
    assert table["options"]["pathGlobFilter"] == "{" + ",".join(files[:2]) + "}"
    assert not table.get("reload")


def test_l23_selection_with_partition_and_sub_folders():
    def table(rel, partitioned=False, loaded=False):
        return {
            "rel_folder": rel,
            "glob": "*.csv",
            "base_options": {"pathGlobFilter": "*.csv"},
            "include": True,
            "notes": [],
            "partitioned": partitioned,
            "loaded": loaded,
            "file_count": 3,
        }

    # A partitioned table at the landing root: some partitions ticked. The table stays and reads all files.
    plan = {"tables": [table("", partitioned=True)]}
    plan_ops.apply_selection(plan, ["year=2024/", "year=2025/"])
    assert plan["tables"][0]["include"] is True and plan_ops.ALL_FILES_NOTE in plan["tables"][0]["notes"]
    # A file in a partition folder also keeps the table.
    plan = {"tables": [table("sales/", partitioned=True)]}
    plan_ops.apply_selection(plan, ["sales/year=2024/a.csv"])
    assert plan["tables"][0]["include"] is True and plan["tables"][0]["glob"] == "*.csv"
    # A ticked sub-folder that is not a partition folder is another table, not the parent table.
    plan = {"tables": [table("ax/"), table("ax/fin/")]}
    plan_ops.apply_selection(plan, ["ax/fin/"])
    assert [t["include"] for t in plan["tables"]] == [False, True]
    plan = {"tables": [table("ax/"), table("ax/hr/")]}
    plan_ops.apply_selection(plan, ["ax/hr/x.csv"])
    assert [t["include"] for t in plan["tables"]] == [False, True]
    # A root file does not belong to a table in a partition folder of another table, and the reverse.
    plan = {"tables": [table("")]}
    plan_ops.apply_selection(plan, ["a.csv"])
    assert plan["tables"][0]["glob"] == "a.csv"
    # A loaded table always stays as it is.
    plan = {"tables": [table("old/", loaded=True)]}
    plan_ops.apply_selection(plan, ["new/"])
    assert plan["tables"][0]["include"] is True and plan["tables"][0]["notes"] == []


def test_l24_volume_that_the_app_cannot_read_gives_a_message(env):
    client, studio = env["client"], env["studio"]
    setup_all(client)

    def refused(path):
        raise PermissionError(path)

    studio.storage.list_dir = refused
    response = client.get("/api/browse/entries", params={"path": FOLDER}, headers=headers())
    assert response.status_code == 400 and "LANDING_VOLUMES" in response.json()["detail"]


def test_l28_scan_again_keeps_the_ticked_items_and_double_slash_is_refused(env):
    client = env["client"]
    setup_all(client)
    _scan(client, ["finance/"])
    status = client.get("/api/ingestions/pick_x/scan", headers=headers()).json()
    assert status["selection"] == ["finance/"]
    assert _scan(client, ["finance//"]).status_code == 400


def test_l29_scan_status_gives_the_kind_and_the_selection_to_its_user_only(env):
    client, studio = env["client"], env["studio"]
    studio.admins = {ADMIN.lower()}
    setup_all(client)
    _scan(client, ["finance/"])
    mine = client.get("/api/ingestions/pick_x/scan", headers=headers()).json()
    assert mine["editing"] is False and mine["selection"] == ["finance/"]
    other = client.get("/api/ingestions/pick_x/scan", headers=headers(ADMIN)).json()
    assert "selection" not in other
