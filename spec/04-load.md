# 04 Load to bronze

This document tells how Ingest Studio uses sdp-meta to load the bronze tables.

## 1 Objects for one ingestion

| Object | Name | Owner |
|---|---|---|
| Plan file | `/Volumes/<app catalog>/app/state/ingestions/<name>/plan.json` | App |
| Onboarding file | `/Volumes/<app catalog>/app/state/ingestions/<name>/onboarding.json` | App |
| Next onboarding file | `/Volumes/<app catalog>/app/state/ingestions/<name>/onboarding.pending.json` | App |
| Run file counts | `/Volumes/<app catalog>/app/state/ingestions/<name>/runs.json` | App |
| Job wheels (setuptools, sdp-meta) | `/Workspace/Users/<app service principal>/ingest-studio/wheels/` | The app, from its own code, after a hash check |
| DataflowSpec table | `<app catalog>.specs.<name>_bronze` | App service principal |
| Onboarding job | `ingest_studio_onboard_<name>` | App service principal |
| Pipeline | `ingest_studio_<name>` | App service principal |
| Schedule job (optional) | `ingest_studio_schedule_<name>` | App service principal |
| Event log table | `<app catalog>.app.<name>_event_log` | App service principal |
| Bronze tables | `<app catalog>.<bronze schema>.<table>` | App service principal |

Each ingestion has its own DataflowSpec table. The onboarding job replaces this table each time. So a table that is not in the plan is not in the pipeline. For this reason the app never removes a loaded table from the plan. A table that never loaded can leave the plan.

## 2 Onboarding file

The onboarding file is a JSON list. It has one object for each included dataset. The environment name is `prod`.

| Field | Value |
|---|---|
| `data_flow_id` | A number as text. The app gives each table a number when the table first goes into the plan. The number does not change. |
| `data_flow_group` | The ingestion name |
| `source_system` | `ingest_studio` |
| `source_format` | `cloudFiles` |
| `source_details.source_path_prod` | The dataset folder, with a `/` at the end |
| `bronze_catalog_prod` | The app catalog |
| `bronze_database_prod` | The bronze schema |
| `bronze_table` | The table name |
| `bronze_table_comment` | The description, when there is one |
| `bronze_reader_options` | The reader options from [02 Detection](02-detection.md) and the Map screen |
| `bronze_cluster_by` | The clustering columns, when the user selects columns |
| `bronze_cluster_by_auto` | `true`, when the user selects Automatic |
| `bronze_table_properties` | `delta.columnMapping.mode` = `name`, when the detection asks for it |

The app writes the file with keys in a fixed order and 2 spaces of indent. The same plan always gives the same file.

## 3 Onboarding job

1. The app makes the job one time. At each **Load to bronze** it writes the next onboarding file, updates the job settings and starts a run. The job reads the next onboarding file.
2. Only when the job run ends with success, the app writes the plan file and the onboarding file. So Monitor and Specs always use the plan that the DataflowSpec table has. The included tables then become loaded tables.
3. The job has one task, a Python wheel task:
   - package `databricks_labs_sdp_meta`, entry point `run`
   - dependencies: the setuptools wheel and the sdp-meta wheel in the workspace folder of the app (refer to [06 Deploy and security](06-deploy-security.md)). Before each use, the app checks the hash of each wheel in its own code, then puts the checked wheel in that folder. When a wheel that the job or the pipeline uses is missing or changed, the app does not make that job or pipeline. It never uses PyPI.
4. Serverless compute uses a job environment with the environment version from Setup. Classic compute uses a new job cluster with the values from Setup and the sdp-meta wheel as a library (the runtime has setuptools). Classic compute must be Databricks Runtime 15.4 or later, because older runtimes have a `databricks-sdk` that is too old for sdp-meta.
5. The named parameters are:

| Parameter | Value |
|---|---|
| `onboard_layer` | `bronze` |
| `database` | `<app catalog>.specs` |
| `onboarding_file_path` | The next onboarding file path |
| `bronze_dataflowspec_table` | `<name>_bronze` |
| `import_author` | `ingest_studio` |
| `version` | `v1` |
| `overwrite` | `True` |
| `env` | `prod` |
| `uc_enabled` | `True` |

6. The app waits until the job run ends. If the run fails, the Run screen shows the error and stops. The current plan does not change.
7. If the job run does not end in one hour, or if the wait stops for another reason, the app cancels the job run. The current plan does not change. The app tries a status read up to 5 times before it stops waiting. A run that does not end with success has an unknown result (section 9).
8. The app does not start an onboarding run while an earlier run of the same job has not ended. It does not change the pending plan then.
9. `plan.pending.json` is a list of the plans of onboarding jobs whose result is not known. Each of them can be the current specs.
   - Before the job starts, the app adds the plan to the list.
   - After an error before the app asks for the run, the app removes only that plan from the list.
   - Sometimes a run does not end with success (failed, timed out, skipped, cancelled, or no answer). After such a run, the plan stays in the list, because the run can have written the specs before it stopped.
   - After success, the app empties the list.
   - When the list is not empty:
     - A new draft takes the tables of the pending plans (names, options, flow ids, descriptions). It keeps all tables that are included in any of them as loaded tables.
     - A loaded table reloads when its options are different from the stored plan or from one of the pending plans.
     - Until a load ends with success, **Run now**, **Reload table** and **Apply fix and reload** are refused. Until then, the scheduled run also stops at its check task.
   - The list has at most 50 plans. Then the app refuses a new load. The app admin must compare the DataflowSpec table with the plans in the list, and then remove the old plans from the file.
   - When the file cannot be read, the app refuses to use the ingestion, so it never forgets a plan.
10. At the start of a load, the app reserves the folder and the table names. Then it checks the same copy of the plan that it writes. The pending reloads come from the stored plan. A pending plan of a first load with an unknown result also reserves its folder and table names.
11. A table of the specs that is left out, or that is missing from the plan, leaves the specs. The load refuses when such a table holds data. It also refuses when the app cannot check the table (for example while a pipeline update or a scheduled run is going). The app checks this in Review, and again just before the onboarding run starts.
12. During a load, `plan.pending.json` is not empty, so the scheduled run stops at its check task.
13. After the job, the included tables are loaded tables, and a table that left is not. The app writes `resources.json` as soon as the pipeline exists. Until the first load ends, the app refuses a second load of the same ingestion. It also refuses a load of another ingestion with the same folder or table names.

## 4 Pipeline

1. The app uploads one runner notebook to the workspace folder of the app service principal: `/Users/<app service principal>/ingest-studio/sdp_meta_runner`. It writes the notebook when the app starts (in the background, up to 5 tries, 30 seconds apart) and again before each load. One lock stops two uploads at the same time.
2. The notebook installs the sdp-meta wheel without its dependencies and without an index (`--no-deps --no-index`; the pipeline compute has the dependencies) and calls `DataflowPipeline.invoke_dlt_pipeline(spark, "bronze", bronze_custom_transform_func=add_audit_columns)`. The function `add_audit_columns` adds the audit columns to each bronze row (section 4a).
3. The app makes one pipeline for each ingestion. At each **Load to bronze** it updates the pipeline settings.
4. Pipeline settings:

| Setting | Value |
|---|---|
| Catalog | The app catalog |
| Schema | The bronze schema |
| Compute | Serverless, or a classic cluster with the values from Setup |
| Channel | `PREVIEW` (the sdp-meta default) |
| Mode | Triggered |
| Configuration `layer` | `bronze` |
| Configuration `bronze.group` | The ingestion name |
| Configuration `bronze.dataflowspecTable` | `<app catalog>.specs.<name>_bronze` |
| Configuration `ingest_studio.pipeline_name` | `ingest_studio_<name>`, the value of the audit column `_pipeline_name` |
| Configuration `version` | `v1` |
| Configuration `spark.sql.session.timeZone` | The time zone of the ingestion: the Setup time zone at its first load. A later Setup change does not change an ingestion, so its rows are read the same way. |
| Event log | Published to the table `<app catalog>.app.<name>_event_log` |
| Tag `ingest_studio` | The ingestion name |

5. After the job and the pipeline exist, the app gives CAN VIEW on each of them. The owner of the ingestion and the app admins get this permission. Then the links of the Run screen open for them. This is best effort: when the app cannot give CAN VIEW, it writes a warning in the app log and the load continues.
6. **Load to bronze** starts an update. **Run now** starts an update. **Reload all files** starts a full refresh. **Reload table** starts a full refresh of one table. The app gives the full table name (`<catalog>.<schema>.<table>`) in the refresh selection.
7. When the reader options of a loaded table change, **Load to bronze** starts a full refresh of that table. The user must confirm this on the Map screen first. A change of the file name filter alone does not need a reload, because Auto Loader remembers the files that it loaded.
8. The plan keeps such a table as "reload pending" until a run that refreshes it completes. Only a run that starts after the onboarding job ended counts. Monitor, the Monitor list and the Run screen clear the mark. While a reload is pending:
   - **Run now** is refused. **Reload table** and **Reload all files** are allowed.
   - The next **Load to bronze** reloads the table again.
   - The scheduled run stops at its check task.
9. **Run now** and **Reload table** are refused when a table folder has a sub-folder that is not a partition folder.
10. Before a full refresh, the app compares the file state of the tables with the landing folder. A full refresh empties the table, so the rows of files that are no longer in the folder are lost. When loaded files are missing, or the app cannot check this, the user must confirm. Review also fails "Tables that reload still have all their loaded files" for a reload in a load.
11. Before a run that refreshes tables, the app keeps the file counts of the earlier runs (section 5).
12. If the user selects a schedule, the app makes a job with a daily cron schedule in the time zone of the ingestion. The job has two tasks:
    - `check`: a notebook that reads the plan files. It stops the run when a table folder has a sub-folder that is not a partition folder. It also stops the run when a table waits for a full reload, or when the result of the last onboarding job is not known. A missing table folder has no files and does not stop the run.
    - `refresh`: the pipeline task. It runs only when `check` ends with success.

## 4a Audit columns

Each bronze table has the columns of the file and the rescued data column (section 2 of [02 Detection](02-detection.md)). It also has these audit columns, in this order, after the file columns. A file column that a later file adds comes after the audit columns.

| Column | Type | Value |
|---|---|---|
| `_source_file_path` | string | The full path of the source file (`_metadata.file_path`) |
| `_source_file_name` | string | The file name (`_metadata.file_name`) |
| `_source_file_type` | string | The reader format of the table: `csv`, `json`, `xml`, `parquet`, `avro`, `excel` or `text` |
| `_source_file_size` | long | The file size in bytes (`_metadata.file_size`) |
| `_source_file_modified_at` | timestamp | The time of the last change of the file (`_metadata.file_modification_time`) |
| `_ingested_at` | timestamp | The time when the pipeline loaded the row (`current_timestamp()`) |
| `_ingested_by` | string | The run-as identity of the pipeline (`current_user()`): the application ID of the app service principal, which owns the pipeline |
| `_ingestion_name` | string | The ingestion name (the sdp-meta data flow group) |
| `_pipeline_name` | string | The pipeline name, `ingest_studio_<name>` |

1. The bronze transform of the runner notebook adds the columns. The onboarding file does not change.
2. A file column with the name of an audit column or the name `_metadata` stops the load. The case does not matter. Review fails "No column has the name of an audit column". The detail names up to 20 columns, then "and <n> more". Review sees only the sample files. When a later file adds such a column, the pipeline update fails with a duplicate column error until that file is changed.

## 5 Runs

1. A run is a pipeline update. The app reads the updates with the Pipelines API.
2. **Rows added.** The app runs a query on the Setup warehouse against the event log table. The query adds the `num_output_rows` values of all `flow_progress` events of each update and each flow. It works as in the Databricks example "Query metrics for all flows in a pipeline". It also gives the first `STARTING` or `RUNNING` time and the final status of each flow. The query uses parameter markers for the table name. It does not join text from the browser.
3. **Flow and table.** A flow belongs to a table only when the flow name is `<app catalog>.<bronze schema>.<table>` of this ingestion.
4. **New files of a run.** The app reads the file state of each table (section 6) before it lists the runs. This makes sure that the commits of each listed run are complete. Each file has a commit time. The runs of one pipeline do not overlap, so a run owns the commits from its start to the start of the next run. The app keeps the file counts of each finished run in `runs.json`. A later full refresh replaces the file state of its tables. Then a run that was not kept before the refresh shows "Not known" for these tables.
5. **Run details.** For each table of the run, the app shows the rows added, the new files and the type. The type is "New table" when the table has no rows in an earlier run, and "New rows" when it has. It is "Reloaded" when the run was a full refresh of the table. It is "No new data" when the run added no rows to the table. A run that reloads some tables shows only these tables.
6. **Run state.** Running, Loaded (completed with rows), Nothing new (completed with 0 rows), Failed, Stopped.
7. **Explain.** The app reads the events with level `ERROR` of the update with the Pipelines API.
8. **Waiting.** Monitor and a running load do not wait for each other. Monitor keeps its values for 60 seconds. When another request reads the same ingestion, Monitor shows the kept values, or "Monitor is busy with this ingestion. Try again in a moment." **Run now** is not possible while a load of the ingestion runs.
9. **New folders.** The app looks for new folders at most every 5 minutes.
10. While a run is active, the screen asks for new values every 10 seconds.

## 6 File state

The file state tells the user which files are loaded, which files are new and which files changed. The app does not keep its own list of files. It reads the list that Auto Loader keeps.

1. Auto Loader keeps, for each table, the files that it loaded, in the table checkpoint. The app reads this list on the Setup warehouse with the SQL function `cloud_files_state(TABLE(<catalog>.<schema>.<table>))`. The app reads only tables that exist.
2. A file is loaded when it has a commit time and its ingestion state is empty or `INGESTED`. The columns `commit_time` and `ingestion_state` are filled only on Databricks Runtime 18.2 and later, or with clean source. On older runtimes they are empty, so the app uses `COALESCE(commit_time, discovery_time)` as the time of the file. When the warehouse does not know `discovery_time`, the app uses `commit_time` only.
3. The files of a table are the files that Auto Loader reads for the table. These are all files below the table folder, also in sub-folders, whose names match the file name filter.
4. **New file.** A file of the table that is not loaded. The next run loads it.
5. **Changed file.** A loaded file whose size is different, or whose change time is more than 2 seconds after the time in the file state. Auto Loader does not load a changed file again.
6. A full refresh starts a new checkpoint. After **Reload table** the file state of the table has only the files of the reload, so the changed mark goes away.
7. A file that two tables read (for example one Excel file with two sheets) counts one time in Files loaded and in the run line.
8. The app compares paths in the form `/Volumes/...`. It removes `dbfs:` and decodes `%` codes. The file state can give a cloud storage URL (for example `s3://...` or `abfss://...`) in place of the volume path. Then the app compares the part of the path below the volume. When the file state of a table has files but no file of the folder matches, the values of that table are "Not known". Monitor also names the table. The app does not show its files as new.
9. The app reads the file state in groups of 50 tables. There is no limit to the number of tables.
10. **Files that no table reads.** Monitor lists some files in the table folders. No table filter matches these files, and the last scan did not list them. These are often later files with another form of name.
11. When the app cannot read the file state, Monitor shows the problem and the values "Not known". It does not guess.

Auto Loader does not read a file again when its content changes but its path stays the same. Bronze only adds rows. So the agencies must send each data drop as a new file with a new name.
