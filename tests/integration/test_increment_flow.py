"""The increment (test-data/generate_increment.py) with the fake workspace.

The first set of files loads first. Then the increment goes into the same folder, as in the test on Databricks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

from test_app_flow import FOLDER, env, headers, load, monitor, scan_and_confirm, setup_all

from conftest import ROOT

__all__ = ["env"]


def _increment(tmp_path, landing):
    out = tmp_path / "increment"
    script = ROOT / "test-data" / "generate_increment.py"
    subprocess.run([sys.executable, str(script), str(out)], check=True, capture_output=True)  # noqa: S603
    old = time.time() - 60
    for path in (out / "agency_x").rglob("*"):
        if path.is_file():
            target = landing / "agency_x" / path.relative_to(out / "agency_x")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            os.utime(target, (old, old))


def test_increment_monitor_then_scan_again(env, tmp_path):
    client, studio = env["client"], env["studio"]
    setup_all(client)
    scan_and_confirm(client, "agency_x")
    assert load(client, "agency_x")["task"]["state"] == "done"
    _increment(tmp_path, env["landing"])
    studio._folder_cache.clear()

    # Monitor before the next run: the 5 changes and the 5 new folders.
    m = monitor(client)
    names = {path.rsplit("/", 1)[-1] for path in m["changed_files"]}
    assert names == {"budget_2026.json"}
    assert m["new_files"] == 3  # journal day 9, events month 11, claims October
    assert sorted(m["new_folders"]) == [
        "finance/payments/",
        "finance/vendors/",
        "ops/inspections/",
        "ops/meter_readings/",
        "ops/work_orders/",
    ]
    assert any(path.endswith("FEEDBACK_20261023.tsv") for path in m["unread_files"])
    assert not m["subfolders"]  # month=11 is a partition folder, not an alert

    # Scan again: 5 new tables, with the options that the increment tests.
    draft = scan_and_confirm(client, "agency_x", editing=True)
    tables = {t["rel_folder"]: t for t in draft["tables"]}
    vendors = tables["finance/vendors/"]
    assert vendors["format"] == "csv" and vendors["options"]["sep"] == ";"
    assert any(r["code"] == "trailer" for r in vendors["all_reasons"])
    payments = tables["finance/payments/"]
    assert payments["options"]["multiLine"] == "true" and payments["options"]["escape"] == '"'
    orders = tables["ops/work_orders/"]
    assert orders["format"] == "xml" and orders["options"]["rowTag"] == "order"
    assert {"_id", "_priority"} <= set(orders["columns"])
    meters = tables["ops/meter_readings/"]
    assert meters["format"] == "parquet" and meters["partitioned"]
    inspections = tables["ops/inspections/"]
    assert inspections["format"] == "json"
    # The feedback file in capitals goes to the feedback table after the new scan.
    feedback = tables["ops/feedback/"]
    assert feedback["file_count"] == 2

    # Drop the bad rows of the vendors file, then load the new tables and the new files.
    url = f"/api/ingestions/agency_x/draft/tables/{vendors['dataset_id']}"
    draft = client.patch(url, json={"changes": {"bad_rows": "drop"}}, headers=headers()).json()
    vendors = next(t for t in draft["tables"] if t["rel_folder"] == "finance/vendors/")
    assert vendors["options"]["mode"] == "DROPMALFORMED"
    run = load(client, "agency_x")
    assert run["task"]["state"] == "done", run["task"]
    m = monitor(client)
    new_tables = {line["table"] for line in m["runs"][0]["lines"] if line["type"] == "New table"}
    assert new_tables == {"vendors", "payments", "work_orders", "meter_readings", "inspections"}
    assert [path.rsplit("/", 1)[-1] for path in m["changed_files"]] == ["budget_2026.json"]
    assert FOLDER.endswith("agency_x/")
