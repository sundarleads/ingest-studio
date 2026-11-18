# 07 Tests

The build must pass all tests in this document before hand-over. The test results go into `tests/results/`.

## 1 Commands

| Check | Command | Pass rule |
|---|---|---|
| Unit and API tests | `pytest` | All tests pass |
| Lint | `ruff check src tests test-data` | No findings |
| Format | `ruff format --check src tests test-data` | No changes |
| Security | `bandit -r src -c pyproject.toml` | No findings |
| Picker rules | `node tests/ui/picker.test.js` | "Picker OK" |
| Screens | `tests/ui/serve_fake.py` and `node tests/ui/screens.js` | "Screens OK", no script error, no content security policy error |
| Shell | `shellcheck scripts/*.sh` | No findings |

## 2 Detection test cases

| ID | Input | Expected result |
|---|---|---|
| D01 | Folder of CSV files, comma, header, UTF-8 | One dataset, `csv`, `header` = `true`, state Ready |
| D02 | Folder of gzip files `*.txt.gz`, pipe delimiter | One dataset, `csv`, `sep` = `|`, state Ready |
| D03 | CSV in cp1252 with a `é` | State Check, `encoding` = `cp1252` (or the windows-1252 alias) |
| D04 | CSV in UTF-16 with a byte order mark | State Check, `encoding` = `UTF-16`, `multiLine` = `true` |
| D05 | Spark output folder with `part-*` Parquet files and `_SUCCESS` | One dataset, `parquet`, marker file ignored |
| D06 | JSON Lines in `year=2024/month=01` partition folders | One dataset for the parent folder, `json` |
| D07 | One JSON document with a list of objects | `json`, `multiLine` = `true` |
| D08 | XML file with repeated `<record>` elements | `xml`, `rowTag` = `record`, state Check |
| D09 | Excel file with sheets `Periods` and `Rates` | Two datasets, `dataAddress` = sheet name |
| D10 | Fixed width file | State Check, format `text` after confirm |
| D11 | Zip, tar, 7z and rar files | Not processed, "Archives are not unpacked" |
| D12 | PDF and PNG files | Not processed, "Not a table" |
| D13 | Folder with `_delta_log` | Not processed, Delta table folder |
| D14 | ORC file | Not processed, not supported |
| D15 | Gzip file named `data.csv` (no `.gz`) | Not processed, rename message |
| D16 | Folder with `employees_20261022.csv`, `employees_20261023.csv` and `periods.xlsx` | Datasets `employees` (filter `employees_` with 8 times `[0-9]`, then `.csv`) and `periods` (the filter starts with `periods{,[ \-._]` and matches `periods_20261023.xlsx`) |
| D17 | CSV where the last line has fewer fields | State Check, trailer reason |
| D18 | CSV header with spaces | Table property `delta.columnMapping.mode` = `name` |
| D19 | Infer types on, column with `00123` | Schema hint `STRING` for the column, state Check |
| D20 | Infer types on, dates `25/12/2021` | `dateFormat` = `dd/MM/yyyy`, state Check |
| D21 | Two datasets with the same folder name in different parents | Parent name added to make names unique |
| D22 | Folder name `2024 Sales` | Table name `t_2024_sales` |
| D23 | Avro file | `avro`, column names from the header |
| D24 | Same input scanned two times | Same result |

## 3 Plan and load test cases

| ID | Case | Expected result |
|---|---|---|
| P01 | Onboarding file from a plan with 3 datasets | Valid JSON list, fields as in [04 Load to bronze](04-load.md), fixed key order |
| P02 | Table removed from the plan and added again | Same `data_flow_id` as before |
| P03 | Clustering Automatic | `bronze_cluster_by_auto` = `true` |
| P04 | Two ingestions with overlapping folders | Second ingestion is refused |
| P05 | Ingestion name `Payroll 2024` | Refused by the name rule |
| P06 | Path with `..` from the browser | Refused |
| P07 | File state with 10 files, folder with 20 more files | 20 new files, 10 loaded |
| P08 | A loaded file gets a new size, or a later change time | Changed files = 2, New files to load = 0 |
| P09 | File state after a full refresh of the table | Changed files = 0 |
| P10 | File state paths `dbfs:/Volumes/...`, `%20`, a file not committed, paths of another form | Paths match; the file not committed is new; other paths give "not known" |
| P11 | Commits at different times, two runs | Each run gets the files that it committed |
| P12 | Run details: run 1 loads tables A, B, C. Run 2 adds rows to A, B, C and loads D, E for the first time | Run 2 shows A, B, C as "New rows" and D, E as "New table", with new files and rows for each table |
| P13 | Onboarding job settings | Wheel task, environment version from Setup, named parameters as in [04 Load to bronze](04-load.md), the checked setuptools and sdp-meta wheels from the workspace folder of the app |
| P14 | Pipeline settings | Configuration values as in [04 Load to bronze](04-load.md) |
| P15 | SQL result in more than one chunk | All rows are read |
| P16 | Runner notebook | It defines `add_audit_columns` before the sdp-meta call and passes it as `bronze_custom_transform_func`. It has the 9 audit columns of [04 Load to bronze](04-load.md), section 4a, and no other column. |
| P17 | The bronze transform on a local Spark stream of CSV, gzip CSV, JSON, Parquet and text files; with and without the pipeline name setting | Each row has the file columns, then the 9 audit columns in order, with the right values. Without the setting, `_pipeline_name` is `ingest_studio_<name>`. Result: `tests/results/audit_spark.txt`. |

## 4 Rule test cases (R cases)

These cases test the data safety and security rules of [02 Detection](02-detection.md), [04 Load to bronze](04-load.md) and [06 Deploy and security](06-deploy-security.md).

| ID | Case | Expected result |
|---|---|---|
| R01 | Folder with data files and a sub-folder | The data files of the folder are not processed |
| R02 | File names `Employees_2026xxxx.CSV` | The filter keeps the case and matches new files |
| R03 | Families `orders_*` and `orders_items_*` in one folder | The filter of `orders` does not match `orders_items_*` |
| R04 | File name with `[`, `{` or `,` | The filter escapes them |
| R05 | A PDF arrives in a table folder after the first scan | The table id and name stay the same and the PDF does not match the filter |
| R06 | Header `id,amount,amount` or a trailing delimiter | `header` = `true` |
| R07 | `data.csv.gzip` | Not processed |
| R08 | Reload table A while table B has a new file | B still shows the new file as waiting |
| R09 | A run fails in one table | The other tables are recorded. The failed table is not |
| R10 | The onboarding job fails | The current plan does not change |
| R11 | Monitor during a long load | Monitor answers in less than 3 seconds |
| R12 | User without READ VOLUME, user without a token, the state volume, a user who is not the owner | Refused |
| R13 | Request without the custom header, from another site, or not JSON | Refused |
| R14 | Changed plan file in the state volume | Refused |
| R15 | XML text without `>`, a file name with 20 `{a,b}` groups, a large Excel part | The scan ends in a few seconds |
| R16 | Uncertain header, error line with values | No values go to AI |
| R17 | Encoding `rot13` | Refused |
| R18 | File families: `table1.csv` and `table2.csv`, `employees20261022.csv`, `orders_1_2.csv` | Two tables; family `employees`; family `orders_1` |
| R19 | `sales.csv`, then a later `sales_returns.csv` | The filter of `sales` does not match `sales_returns.csv` |
| R20 | `orders_1.csv` and `orders_1.txt` in one folder | Two datasets with different ids |
| R21 | New `.csv.gz` file in a table of `.csv` files | The table id does not change |
| R22 | Sub-folder `archive/` in a table folder, a folder inside a partition folder | Auto Loader reads it, so the scan blocks the folder, Monitor shows an alert, Review fails and **Run now** is refused |
| R23 | Loaded table not found by a new scan | The table stays, with a Check reason |
| R24 | Rename or leave out a loaded table | Refused |
| R25 | Reader option change on a loaded table | Check reason "reload"; after confirm, the load reloads only that table with its full name |
| R26 | Sampled files of one table: one plain, one gzip with the same extension | Not processed |
| R27 | Column names with a space at the start, nested JSON keys, nested Parquet fields with a space | Column mapping is on |
| R28 | Two workbooks with different sheets | Check reason on the sheet that is missing in one workbook |
| R29 | Excel first row with numbers only | Check reason "header"; AI gets `_c0`, `_c1` |
| R30 | Excel zip with a large member outside `xl/` | Not opened |
| R31 | UTF-16 JSON Lines; JSON Lines in windows-1252; UTF-16 JSON document | Not processed; `lineSep`; `multiLine` |
| R32 | Stored plan with an unknown field, a bad filter, a bad option value, a table property, a bad user, a bad schedule, the schema `APP` | Refused |
| R33 | Error lines with values in brackets, after `input:`, after `ROW =>`, in curly quotes, in long quotes | No values go to AI; the error class stays |
| R34 | Settings file with a bad warehouse id or a reserved schema | The value is not used and the step is not done |
| R35 | The user loses READ VOLUME after the scan | Draft, scan result, samples, load, run now and explain are refused, also for app admins |
| R36 | Run screen of another user, list of warehouses for a user who is not admin, explain with GET | Refused |
| R37 | Volume list for a user | Only volumes that the user can read; no `app` or `specs` schema |
| R38 | Onboarding job runs longer than the limit | The app cancels the job run; the plan does not change |
| R39 | Second click on **Load to bronze**; second scan of one user | Refused |
| R40 | First load fails and the app restarts | Another user cannot take the name; the same user can scan again |
| R41 | The file state cannot be read | Monitor shows the problem and "Not known", with a reference, and does not guess |
| R42 | Deploy with a wheel that has another hash | The deploy stops before the grants and the upload |
| R43 | `BRONZE_READERS` is set | The group gets SELECT on the bronze schema only |
| R44 | Two included tables in one folder whose filters match the same file | Review fails "No file goes to two tables" |
| R45 | A new file widens the filter of a loaded table | No reload |
| R46 | Filters of `orders_20261022.csv`, `sales.csv`, `orders_9.csv` | Exact digit forms; `orders_2026_returns.csv` and `sales_1_returns.csv` do not match; `orders_10.csv` matches |
| R47 | The reload run does not start after the onboarding job | The plan keeps "reload pending"; Run now is refused; Reload table clears it |
| R48 | Reload table when a loaded file is gone from the folder | The app asks to confirm first |
| R49 | Reload table without Monitor in between | Run 1 keeps its file counts |
| R50 | A file with a new form of name in a table folder | Monitor shows "Files that no table reads" |
| R51 | Changed `resources.json` or `runs.json` | Refused, or the default badge |
| R52 | Request body larger than 256 KiB | Refused (413) |
| R53 | The onboarding job result is not known | The next scan marks the tables of that plan as loaded |
| R54 | Avro header with a length that is not valid; JSON nested 50,000 levels; 5,001 columns | The scan ends at once; the table with 5,001 columns is not processed |
| R55 | CSV with `""` and with `\"` | `escape` = `"`; Check reason for `\"` |
| R56 | Sheet names `Data`, `Q1`, `FY24`, `My Sheet` | `Data`; the others as `'Name'!A1:XFD1048576` |
| R57 | The schedule job | A check task runs first; it stops on sub-folders and pending reloads |
| R58 | Error lines with names and ids in the text | AI gets only error classes and exception names |
| R59 | Onboarding job fails | Its plan stays in `plan.pending.json`; a table without data can still leave the plan |
| R60 | Onboarding job result not known | Run now refused; the next draft keeps the names and options of the pending plan |
| R61 | A table folder is deleted | Monitor names it; Run now works |
| R62 | Setup time zone changes after a load | The ingestion keeps its time zone |
| R63 | A loaded table with no committed file and no rows | It can leave the plan; a table with data cannot |
| R64 | xlsx part with `<!DOCTYPE` or `<!ENTITY`; chart sheet | Not opened; chart sheet not listed |
| R65 | Many sample values, many folder entries, many glob groups | Samples dropped; scan stops; filter refused |
| R66 | Error class in brackets in the middle of a message; folder `x[ab]` | Not given to AI; not processed |
| R67 | Job or pipeline id of another object in `resources.json`; no wheel path | Refused |
| R68 | A table leaves while empty, then gets data before the load | Review fails "Tables that leave the ingestion hold no data"; the load is refused |
| R69 | Onboarding run skipped; an earlier run still active | The pending plan stays |
| R70 | First load with an unknown result | Its folder stays reserved for other ingestions |
| R71 | Apply fix while the job result is not known | Refused |
| R72 | A table of the specs is missing from the plan | It counts as a table that leaves |
| R73 | Load 2 has an unknown result, then load 3 fails | The plan of load 2 stays pending; its tables stay loaded; Run now is refused |
| R74 | Error before the run is asked for; error from the run request | Plan removed from the list; plan kept |
| R75 | 50 pending plans; a pending file that is not JSON | New load refused, list kept; refused |
| R76 | A scheduled run is going while a table leaves | Review fails "leaving" |
| R77 | `plan.json` of another ingestion is not JSON | Folder check refused; Monitor list still works |
| R78 | Table missing from the plan, with event log rows but no file state | It counts as a table that leaves with data |
| R79 | `plan.json` of another ingestion is `{}` | Folder check refused |
| R80 | Deploy with `PACKAGES_DIR` and no PyPI | App `requirements.txt` starts with `--no-index` and names only volume wheel paths, one on each line, with no `--hash` option. It installs in a clean Python 3.11 with no index. The packages volume is an app resource with `READ VOLUME`. |
| R81 | An app wheel, the setuptools wheel or the sdp-meta wheel is changed or missing | Deploy stops before any grant, any upload and any app update |
| R82 | `src/requirements.txt` has a line without a pinned version and hashes; the app packages have an extra wheel, another version or a changed file | Deploy stops before any upload |
| R83 | A job wheel in the app code is missing or changed | The app makes no job (and no pipeline when it is the sdp-meta wheel), and uploads nothing |
| R84 | The app has settings from others (a resource, the compute size, a scope) | The deploy keeps them, with one app update only |
| R85 | Classic runtime before 15.4 | Setup refuses it |
| R86 | Old app wheels in the packages volume | The deploy removes them, only after a deploy that worked. A failed deploy removes nothing and leaves no build folder. Files outside the folder `app` stay. |
| R87 | The project is a git checkout that ignores `.build/` | The build folder is outside the project, so the upload has all files |
| R88 | The app starts | In the background, it writes the runner notebook again with the checked sdp-meta wheel from its workspace folder, and tries again after an error |
| R89 | The app settings cannot be read | The deploy stops with a message, before the app update |
| R90 | Old app code in the deploy folder | The deploy removes it only when it exists, in a folder that only the script uses. A failed delete stops the deploy. |
| R91 | The start of the app and a load upload the job wheels at the same time | The uploads run one after the other |
| R92 | Second deploy | No download when the cache has all packages with correct hashes. No upload of a wheel that the volume has with the same name and size. A changed file in the cache is not used. `FORCE_UPLOAD=1` uploads all again. |
| R93 | The volume has some app wheels, or its listing is not valid JSON | Only the missing wheels go up; with a bad listing, all go up. A failed app deploy tells the user about `FORCE_UPLOAD=1`. |
| R94 | A file has the columns `_Ingested_At` and `_source_file_path`; a file has the column `_metadata`; 25 clashing columns | Review fails "No column has the name of an audit column" and names the columns. With 25, it names 20 and adds "and 5 more". It passes when the table is not included. |

## 4a Setup, picker and link test cases (L cases)

These cases test Setup, the folder picker, bad rows, XML samples, messages and links. The tests are in `tests/integration/test_setup_picker_and_links_flow.py`, `tests/unit/test_xmlsample.py`, `tests/unit/test_plan.py`, `tests/integration/test_load_safety_flow.py` and `tests/ui/picker.test.js`.

| ID | Case | Expected result |
|---|---|---|
| L01 | Setup Storage: a new bronze schema name | **Test** gives a note and makes nothing. **Save and continue** makes the schema. |
| L02 | The app cannot make the schema | Save fails with the reason and the fix (run the deploy script again) |
| L03 | An existing schema that another principal owns | Saved, with a note that the app may not be able to make tables |
| L04 | `landing`, `app`, `specs`, a bad name, an empty name | Refused. No schema is made. |
| L05 | Settings | Give the workspace URL for the links |
| L06 | Folder picker listing | Folders and files with sizes. Hidden names are left out. A user without READ VOLUME gets 403. |
| L07 | Ticked folders | Only their tables are included. The other tables stay, not included. |
| L08 | A ticked partition folder | Its table is included |
| L09 | Ticked files of one table | The table gets a file name filter with these names |
| L10 | More than 20 files, root tables, glob characters, empty selection | All files with a note; root tables need a ticked root file; names are escaped; no change |
| L11 | Bad selection (`..`, `//`, absolute, hidden, too long, more than 200) | Refused |
| L12 | A selection when the user scans an ingestion again | Refused: a new scan reads the whole folder |
| L13 | Bad rows Drop | `mode` = `DROPMALFORMED`, no rescued data column, the trailer reason is confirmed. Refused for formats other than CSV and for other values. |
| L14 | A stored plan with Drop on a format other than CSV | The plan check refuses it |
| L15 | XML sample | Rows with the row element, and the first lines of the file. A wrong row element gives a note. Document types and entities are refused. |
| L16 | Wait messages | HTTP 409 (amber). Errors that the user can fix stay HTTP 400 (red). |
| L17 | Load | Links to the job run, the pipeline and the pipeline update. CAN VIEW for the owner and the app admins. Monitor and Specs give links. |
| L18 | CAN VIEW fails | The load continues |
| L19 | The app does not know the workspace URL | No links |
| L20 | Picker limits and bad paths | Up to 500 items with "more". A path outside the volume, a file, `..` or `//` gives a message, not a server error. |
| L21 | Scan again after a load with Drop | Drop stays. Back to Keep reloads the table in full. |
| L22 | Scan again after a load with selected files | The file name filter stays. No reload. |
| L23 | Ticked partition folders, a partition folder at the landing root, a ticked sub-folder that is another table, a loaded table | The partitioned table stays and reads all files, with a note. The table above a ticked sub-folder is not included. A loaded table does not change. |
| L24 | A volume that the app cannot read | A message that names `LANDING_VOLUMES`, not a server error |
| L25 | Picker rules (`tests/ui/picker.test.js`) | A file is never a parent; a click on a dash ticks all; the common folder; no untick in a folder cut at 500 items |
| L26 | Cloud URL paths in the file state | A root file does not match a file with the same name in a sub-folder. 20,000 files compare in one pass. |
| L27 | A first load with an unknown result, then a new scan of the same name with another folder | Refused with the folder of the first load |
| L28 | **Scan again** on Discover of a new ingestion; a selected item with `//` | The scan status gives the ticked items, so the scan uses them again. The `//` item is refused. |
| L29 | Scan status | Gives the kind of scan (new or again), so **Scan again** and **Back to Source** work after a reload. Only the user of the scan gets the ticked items. Cloud URL matches do not depend on the order of the state rows. |

Screen checks (`tests/ui/screens.js`): the user panel changes the colours, and the collapsed menu stays narrow after a click on the pin. The picker gives "Scan 1 folder", then "Scan 2 folders" after an untick, and a dash on the partly ticked folder. The Bad rows field shows for CSV, and the XML lane shows sample rows and the first lines. The time field of Review shows only for "Every day", and the Run screen has the link to the job run.

## 5 AI test cases

| ID | Case | Expected result |
|---|---|---|
| A01 | AI answer is not JSON | "The AI answer is not usable" and no change |
| A02 | AI proposes an invalid table name | Change dropped with the reason |
| A03 | AI proposes a cluster column that does not exist | Change dropped with the reason |
| A04 | AI fix with the option `path` | Change dropped (not in the allowed list) |
| A05 | Prompt to AI | The prompt has no sample row values |

## 6 Test on Databricks

The person who deploys does this test on a Databricks workspace with serverless compute (DBR 17.1 or later). Use the workspace of the CLI profile in `config/deploy.conf`. The sample files are invented data.

1. Run `python test-data/generate.py` and copy the output to `/Volumes/<CATALOG>/landing/files/agency_x/`.
2. Do the Setup.
3. Make an ingestion for `agency_x`. Confirm the Check items. Load to bronze.
4. Make sure that each table has rows and that the Monitor shows Run 1 with the new files of each table.
5. Add one new file. Click **Run now**. Make sure that Run 2 shows 1 new file.
6. Change one loaded file and keep its name. Make sure that Monitor shows 1 changed file. Click **Reload table**. Make sure that the changed mark goes away.
7. Make a sub-folder in a table folder. Make sure that Monitor shows the alert and that **Run now** is refused. Remove the sub-folder.
8. Open a bronze table in Catalog Explorer. Make sure that it has the 9 audit columns (04 Load to bronze, section 4a). Each new row must have values in these columns, also for an Excel table. `_ingested_by` is the application ID of the app service principal (the run-as identity of the pipeline).
9. Run `python test-data/generate_increment.py`. Copy the output to the same folder with `--overwrite`. The increment has 5 new kinds of tables: bad rows dropped, multi-line CSV, XML attributes, Parquet partitions and bzip2 JSON Lines. It also has 5 changes: a new file, a new partition, a new column, a changed file and a file that no table reads. Make sure that the results agree with the increment table in `docs/testing.md`.
