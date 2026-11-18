"""Plan and load test cases P01 to P12 (spec/07-tests.md)."""

from __future__ import annotations

import json

import pytest

from ingest_studio.plan import plan as p
from ingest_studio.plan.filestate import StateRow, compare, normalise, run_details, run_files
from ingest_studio.plan.onboarding import onboarding_json, onboarding_rows
from ingest_studio.storage import FileEntry

from conftest import put, run_scan


@pytest.fixture
def three(tmp_path):
    put(tmp_path / "a/a.csv", "id,name,amount\n1,x,1.5\n")
    put(tmp_path / "b/b.csv", "id,name,amount\n1,x,1.5\n")
    put(tmp_path / "c/c.json", '{"id": 1}\n')
    return run_scan(tmp_path)


def test_p01_onboarding_file(three):
    plan = p.new_plan("lab01", three, "bronze")
    text = onboarding_json(plan, "ingest_studio")
    rows = json.loads(text)
    assert len(rows) == 3
    first = rows[0]
    assert list(first)[:8] == [
        "data_flow_id",
        "data_flow_group",
        "source_system",
        "source_format",
        "source_details",
        "bronze_catalog_prod",
        "bronze_database_prod",
        "bronze_table",
    ]
    assert first["data_flow_group"] == "lab01"
    assert first["source_format"] == "cloudFiles"
    assert first["source_details"]["source_path_prod"].endswith("/a/")
    assert first["bronze_reader_options"]["cloudFiles.format"] == "csv"
    assert first["bronze_reader_options"]["cloudFiles.rescuedDataColumn"] == "_rescued_data"
    assert "cloudFiles.inferColumnTypes" not in first["bronze_reader_options"]
    assert onboarding_json(plan, "ingest_studio") == text


def test_p02_flow_id_kept(three):
    plan = p.new_plan("lab01", three, "bronze")
    onboarding_rows(plan, "c")
    ids = {t["table"]: t["data_flow_id"] for t in plan["tables"]}
    first_id = plan["tables"][0]["dataset_id"]
    p.set_include(plan, first_id, False)
    again = p.new_plan("lab01", three, "bronze", previous=plan)
    p.set_include(again, first_id, True)
    onboarding_rows(again, "c")
    assert {t["table"]: t["data_flow_id"] for t in again["tables"]} == ids


def test_p03_cluster_auto(three):
    plan = p.new_plan("lab01", three, "bronze")
    table = plan["tables"][0]
    p.set_clustering(plan, table["dataset_id"], "auto")
    rows = {r["bronze_table"]: r for r in onboarding_rows(plan, "c")}
    assert rows[table["table"]]["bronze_cluster_by_auto"] is True
    assert all("bronze_cluster_by_auto" not in r for name, r in rows.items() if name != table["table"])
    p.set_clustering(plan, table["dataset_id"], "columns", ["id"])
    rows = {r["bronze_table"]: r for r in onboarding_rows(plan, "c")}
    assert rows[table["table"]]["bronze_cluster_by"] == ["id"]
    with pytest.raises(p.PlanError):
        p.set_clustering(plan, plan["tables"][0]["dataset_id"], "columns", ["nope"])


def test_p04_overlapping_folders(three):
    plan = p.new_plan("one", three, "bronze")
    other = {"name": "two", "folder": three.root + "a/", "bronze_schema": "bronze", "tables": []}
    result = {c["code"]: c for c in p.checks(plan, [other])}
    assert not result["folder"]["passed"]
    assert result["folder"]["detail"] == "two"
    assert p.folders_overlap("/Volumes/c/s/v/x/", "/Volumes/c/s/v/x/y")
    assert not p.folders_overlap("/Volumes/c/s/v/x", "/Volumes/c/s/v/xy")


def test_p05_ingestion_name_rule():
    with pytest.raises(p.PlanError):
        p.validate_ingestion_name("Payroll 2024", [])
    with pytest.raises(p.PlanError):
        p.validate_ingestion_name("hr_payroll", ["hr_payroll"])
    p.validate_ingestion_name("hr_payroll", [])


def _files(paths: dict[str, tuple[int, int]]) -> list:
    return [FileEntry(path, path.rsplit("/", 1)[-1], size, mod, False) for path, (size, mod) in paths.items()]


def _state(paths: dict[str, tuple[int, int]], committed: int) -> list:
    return [StateRow("dbfs:" + path, size, mod, committed, "INGESTED") for path, (size, mod) in paths.items()]


def test_p07_new_files_from_auto_loader_state():
    day1 = {f"/Volumes/c/s/v/f{i}.csv": (10, 1000) for i in range(10)}
    day2 = {**day1, **{f"/Volumes/c/s/v/g{i}.csv": (10, 3000) for i in range(20)}}
    result = compare({"t1": _files(day2)}, {"t1": _state(day1, 2000)})
    assert result["new"] == sorted(f"/Volumes/c/s/v/g{i}.csv" for i in range(20))
    assert result["tables"]["t1"]["loaded"] == 10
    assert result["changed"] == []
    assert result["paths_match"]


def test_p08_changed_file_same_name():
    files = {"/Volumes/c/s/v/a.csv": (10, 1000), "/Volumes/c/s/v/b.csv": (10, 1000)}
    state = _state(files, 2000)
    files["/Volumes/c/s/v/a.csv"] = (12, 2500)  # new content, same name
    files["/Volumes/c/s/v/b.csv"] = (10, 9000)  # same size, written again later
    result = compare({"t1": _files(files)}, {"t1": state})
    assert result["changed"] == ["/Volumes/c/s/v/a.csv", "/Volumes/c/s/v/b.csv"]
    assert result["new"] == []


def test_p09_reload_starts_a_new_state():
    files = {"/Volumes/c/s/v/a.csv": (12, 2500)}
    # After a full refresh the checkpoint has only the files of the reload.
    result = compare({"t1": _files(files)}, {"t1": _state(files, 5000)})
    assert result["changed"] == [] and result["new"] == []


def test_p10_state_paths_and_uncommitted_files():
    assert normalise("dbfs:/Volumes/c/s/v/a.csv") == "/Volumes/c/s/v/a.csv"
    assert normalise("s3://bucket/x/Volumes/c/s/v/a.csv") == "/Volumes/c/s/v/a.csv"
    files = {"/Volumes/c/s/v/a b.csv": (1, 1)}
    encoded = [StateRow("dbfs:/Volumes/c/s/v/a%20b.csv", 1, 1, 10, "INGESTED")]
    assert compare({"t": _files(files)}, {"t": encoded})["new"] == []
    waiting = [StateRow("dbfs:/Volumes/c/s/v/a b.csv", 1, 1, None, "PROCESSING")]
    assert compare({"t": _files(files)}, {"t": waiting})["new"] == ["/Volumes/c/s/v/a b.csv"]
    # The state has files but no file matches: the app does not claim that all files are new.
    other = [StateRow("abfss://x@y/z/a.csv", 1, 1, 10, "INGESTED")]
    assert not compare({"t": _files(files)}, {"t": other})["paths_match"]


def test_live1_state_without_commit_time_counts_as_loaded():
    """Found on Databricks: before DBR 18.2, cloud_files_state has NULL commit_time and ingestion_state.

    The app then uses discovery_time as the time (in SQL), and a NULL state counts as loaded.
    """
    files = {"/Volumes/c/s/v/agency_x/finance/budget/b1.json": (795, 1000)}
    state = [StateRow("dbfs:/Volumes/c/s/v/agency_x/finance/budget/b1.json", 795, 1000, 2000, "")]
    result = compare({"budget": _files(files)}, {"budget": state})
    assert result["tables"]["budget"]["loaded"] == 1
    assert result["new"] == [] and result["paths_match"]


def test_live2_cloud_url_paths_match_by_the_part_below_the_volume():
    files = {"/Volumes/c/s/v/agency_x/finance/budget/b1.json": (795, 1000), "/Volumes/c/s/v/agency_x/x/b2.json": (5, 1)}
    state = [StateRow("s3://bucket/metastore/volumes/1a2b/agency_x/finance/budget/b1.json", 795, 1000, 2000, "")]
    result = compare({"budget": _files(files)}, {"budget": state})
    assert result["paths_match"]
    assert result["tables"]["budget"]["loaded"] == 1
    assert result["new"] == ["/Volumes/c/s/v/agency_x/x/b2.json"]
    # Only a match on the whole part below the volume counts, not on the file name alone.
    other = [StateRow("s3://bucket/volumes/1a2b/other/b1.json", 795, 1000, 2000, "")]
    assert not compare({"budget": _files(files)}, {"budget": other})["paths_match"]


def test_p11_files_of_each_run():
    updates = [
        {"update_id": "u1", "creation_time": 1000},
        {"update_id": "u2", "creation_time": 5000},
    ]
    state = {
        "a": [StateRow("/Volumes/c/s/v/a1.csv", 1, 1, 1500), StateRow("/Volumes/c/s/v/a2.csv", 1, 1, 5200)],
        "b": [StateRow("/Volumes/c/s/v/b1.csv", 1, 1, 5300), StateRow("/Volumes/c/s/v/b2.csv", 1, 1, None)],
    }
    result = run_files(state, updates)
    assert result["u1"] == {"tables": {"a": 1}, "unique": 1}
    assert result["u2"] == {"tables": {"a": 1, "b": 1}, "unique": 2}


def test_p12_run_details():
    runs = [
        {
            "number": 1,
            "tables": {"a": {"rows": 10, "files": 2}, "b": {"rows": 5, "files": 1}, "c": {"rows": 1, "files": 1}},
        },
        {
            "number": 2,
            "tables": {
                "a": {"rows": 3, "files": 1},
                "b": {"rows": 2, "files": 1},
                "c": {"rows": 1, "files": 1},
                "d": {"rows": 7, "files": 2},
                "e": {"rows": 4, "files": 1},
            },
        },
        {"number": 3, "tables": {"a": {"rows": 30, "files": 4}}, "reloaded": ["a"]},
    ]
    details = {r["number"]: r for r in run_details(runs)}
    assert all(line["type"] == "New table" for line in details[1]["lines"])
    kinds = {line["table"]: line["type"] for line in details[2]["lines"]}
    assert kinds == {"a": "New rows", "b": "New rows", "c": "New rows", "d": "New table", "e": "New table"}
    assert details[2]["totals"] == {"new_tables": 2, "tables_with_new_rows": 3, "rows": 17, "files": 6}
    assert details[3]["lines"][0]["type"] == "Reloaded"


def test_infer_types_options(tmp_path):
    put(tmp_path / "a/a.csv", "account_no,open_date,amount\n00123,25/12/2021,1.5\n00456,03/01/2019,2.5\n")
    plan = p.new_plan("acc", run_scan(tmp_path), "bronze")
    table = plan["tables"][0]
    assert p.table_state(table) == "ready"
    p.set_infer_types(plan, table["dataset_id"], True)
    assert {r["code"] for r in p.open_reasons(table)} == {"leading_zeros", "dates"}
    options = p.reader_options(table)
    assert options["cloudFiles.inferColumnTypes"] == "true"
    assert options["cloudFiles.schemaHints"] == "`account_no` STRING"
    assert options["dateFormat"] == "dd/MM/yyyy"
    p.confirm(plan, table["dataset_id"], "leading_zeros")
    p.confirm(plan, table["dataset_id"], "dates")
    assert p.table_state(table) == "ready"


def test_option_rules(three):
    plan = p.new_plan("lab01", three, "bronze")
    dataset_id = plan["tables"][0]["dataset_id"]
    p.set_option(plan, dataset_id, "sep", "|")
    assert p.reader_options(plan["tables"][0])["sep"] == "|"
    for key, value in [("path", "/x"), ("sep", "::"), ("encoding", "x; DROP"), ("header", "maybe")]:
        with pytest.raises(p.PlanError):
            p.set_option(plan, dataset_id, key, value)
    with pytest.raises(p.PlanError):
        p.set_table_name(plan, dataset_id, "Bad Name")


def test_checks_block_open_items(tmp_path):
    put(tmp_path / "acc/acc.csv", "code,name,amount\n1,Café,10\n", encoding="cp1252")
    plan = p.new_plan("acc", run_scan(tmp_path), "bronze")
    checks = {c["code"]: c["passed"] for c in p.checks(plan, [])}
    assert checks["confirmed"] is False
    p.confirm(plan, plan["tables"][0]["dataset_id"], "encoding")
    assert all(c["passed"] for c in p.checks(plan, []))


def test_r94_review_fails_when_a_column_has_an_audit_column_name(tmp_path):
    put(tmp_path / "acc/acc.csv", "code,_Ingested_At,_source_file_path\n1,x,y\n")
    plan = p.new_plan("acc", run_scan(tmp_path), "bronze")
    for table in plan["tables"]:
        for reason in p.open_reasons(table):
            p.confirm(plan, table["dataset_id"], reason["code"])
    result = {c["code"]: c for c in p.checks(plan, [])}
    assert result["audit_names"]["passed"] is False
    assert result["audit_names"]["detail"] == "acc._Ingested_At, acc._source_file_path"
    plan["tables"][0]["include"] = False
    assert {c["code"]: c["passed"] for c in p.checks(plan, [])}["audit_names"] is True
    plan["tables"][0]["include"] = True
    plan["tables"][0]["columns"] = ["id", "_METADATA"]
    assert {c["code"]: c for c in p.checks(plan, [])}["audit_names"]["detail"] == "acc._METADATA"
    plan["tables"][0]["columns"] = ["_metadata"]
    many = [f"t{i}" for i in range(24)]
    for name in many:
        extra = dict(plan["tables"][0], table=name, dataset_id=name, columns=["_pipeline_name"])
        plan["tables"].append(extra)
    detail = {c["code"]: c for c in p.checks(plan, [])}["audit_names"]["detail"]
    assert detail.endswith(" and 5 more")
    assert detail.count(", ") == 19


def test_live3_cloud_url_root_file_does_not_match_a_sub_folder_file_and_is_fast():
    import time as clock

    root = "s3://bucket/volumes/1a2b/"
    files = {"/Volumes/c/s/v/a.csv": (5, 1), "/Volumes/c/s/v/year=2024/b.csv": (5, 1)}
    state = [StateRow(root + "year=2024/a.csv", 5, 1, 2, ""), StateRow(root + "year=2024/b.csv", 5, 1, 2, "")]
    result = compare({"t": _files(files)}, {"t": state})
    assert result["new"] == ["/Volumes/c/s/v/a.csv"]
    # 20,000 files and 20,000 cloud URL rows: one pass, not one pass for each file.
    many = {f"/Volumes/c/s/v/d/f{i}.csv": (5, 1) for i in range(20_000)}
    rows = [StateRow(f"{root}d/f{i}.csv", 5, 1, 2, "") for i in range(20_000)]
    start = clock.perf_counter()
    result = compare({"t": _files(many)}, {"t": rows})
    assert result["tables"]["t"]["loaded"] == 20_000 and result["new"] == []
    assert clock.perf_counter() - start < 5


def test_live4_cloud_url_with_a_percent_in_the_file_name():
    root = "s3://bucket/volumes/1a2b/"
    files = {"/Volumes/c/s/v/d/a%20b.csv": (5, 1), "/Volumes/c/s/v/d/c.csv": (5, 1)}
    state = [StateRow(root + "d/a%20b.csv", 5, 1, 2, ""), StateRow(root + "d/c.csv", 5, 1, 2, "")]
    result = compare({"t": _files(files)}, {"t": state})
    assert result["new"] == [] and result["tables"]["t"]["missing"] == 0


def test_live5_cloud_url_match_does_not_depend_on_the_row_order():
    root = "s3://bucket/volumes/1a2b/"
    files = {"/Volumes/c/s/v/d/a b.csv": (5, 1), "/Volumes/c/s/v/d/a%20b.csv": (7, 1)}
    rows = [StateRow(root + "d/a%20b.csv", 5, 1, 2, ""), StateRow(root + "d/a%2520b.csv", 7, 1, 2, "")]
    one = compare({"t": _files(files)}, {"t": rows})
    two = compare({"t": _files(files)}, {"t": list(reversed(rows))})
    assert one["tables"] == two["tables"] and one["changed"] == two["changed"] == []
