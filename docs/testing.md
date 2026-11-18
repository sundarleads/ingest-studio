# Ingest Studio testing

The test cases are in [spec/07-tests.md](../spec/07-tests.md). This document tells how to run the tests.

## Test folders

| Folder | Content |
|---|---|
| `tests/unit/` | Detection, plan, workspace calls, the XML sample reader, and the data safety and security rules |
| `tests/integration/` | The full flow through the HTTP API with a fake workspace, and the audit columns on a local Spark stream |
| `tests/deploy/` | The deploy script with a fake Databricks CLI, and the package checks |
| `tests/ui/` | The picker rules and a screen walk with Playwright |
| `test-data/` | `generate.py` makes a sample agency landing folder. `generate_increment.py` makes a second set of files with new tables and changes. |

The test files and the test cases:

| Test file | Test cases |
|---|---|
| `tests/unit/test_detection.py` | D01 to D24 |
| `tests/unit/test_plan.py` | P01 to P12, L26, L29 |
| `tests/unit/test_workspace.py` | P13 to P16 |
| `tests/integration/test_audit_columns_spark.py` | P17 (needs pyspark and Java, else pytest skips it) |
| `tests/unit/test_detection_safety.py` | R cases for detection and the security limits of the scan |
| `tests/unit/test_detection_limits_and_plan_checks.py` | R cases for file families, scan limits, loaded tables and stored plans |
| `tests/integration/test_load_safety_flow.py` | R cases for access checks, loads, reloads and pending plans, and L27 |
| `tests/integration/test_setup_picker_and_links_flow.py` | L01 to L24, L28, L29 |
| `tests/unit/test_xmlsample.py` | L15 |
| `tests/integration/test_increment_flow.py` | The increment with the fake workspace |
| `tests/integration/test_app_flow.py` | The end-to-end flow |
| `tests/deploy/` | R cases for the deploy script and the package checks (for example R42, R43 and R80 to R93) |
| `tests/ui/picker.test.js` | L25 |

## Run the checks

Run these commands from the project folder:

```
pytest
ruff check src tests test-data
ruff format --check src tests test-data
bandit -c pyproject.toml -r src
shellcheck scripts/*.sh
node tests/ui/picker.test.js
```

For the screen walk:

1. Run `python tests/ui/serve_fake.py <landing folder> <state folder> 8765`. The landing folder must hold `agency_x`.
2. Run `node tests/ui/screens.js http://127.0.0.1:8765 <output folder> <chromium path>`.
3. Make sure that the output is "Screens OK".

The tests write their results to `tests/results/`. Git does not keep this folder.

## The increment

`test-data/generate_increment.py` makes a second set of files for the folder `agency_x`. Load the first set before you copy the increment. Copy it with `--overwrite`, because one change replaces a loaded file with the same name.

| Kind | File | Expected result |
|---|---|---|
| New table | `finance/vendors/vendors_20261023.csv` | CSV with `;` and a UTF-8 byte order mark, 2 bad rows. Set Bad rows to Drop. |
| New table | `finance/payments/payments_20261023.csv` | CSV with quoted commas, `""` and line breaks: `multiLine` = `true` |
| New table | `ops/work_orders/work_orders_20261023.xml` | XML with attributes: row element `order`, columns `_id` and `_priority` |
| New table | `ops/meter_readings/reading_date=<date>/part-00000.snappy.parquet` | Parquet in partition folders |
| New table | `ops/inspections/inspections_20261023.jsonl.bz2` | JSON Lines compressed with bzip2 |
| Change | `finance/gl/journal/journal_20261009.txt.gz` | A new daily file. **Run now** loads it. |
| Change | `ops/events/year=2026/month=11/events_11_0.json` | A new partition folder. **Run now** loads it. It is not an alert. |
| Change | `finance/claims/claims_202610.csv` | A new month with one more column, `approved_by` |
| Change | `finance/budget/budget_2026.json` | The same name with new content: Monitor shows 1 changed file |
| Change | `ops/feedback/FEEDBACK_20261023.tsv` | Another form of name: Monitor shows it in "Files that no table reads". A new scan adds it to the feedback table. |

Before the next run, Monitor shows 3 new files, 1 changed file, 5 new folders and 1 file that no table reads. After **Scan again** and **Load to bronze**, the run shows the 5 new tables as "New table".

## Test on Databricks

The steps of the test on a Databricks workspace are in [spec/07-tests.md](../spec/07-tests.md), section 6.
