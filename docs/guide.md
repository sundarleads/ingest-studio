# Ingest Studio guide

## Purpose

Ingest Studio is a Databricks App. It loads agency files from a landing folder into Unity Catalog bronze tables.

Agencies send files for a data migration. The files go into a landing folder in a Unity Catalog volume. The folder can hold many folders and many file formats. Ingest Studio finds the datasets, writes the onboarding file for Databricks Labs sdp-meta, and starts one pipeline that loads the bronze tables. It then monitors the runs, the new files and the changed files.

Ingest Studio uses Databricks Labs sdp-meta as a package. It does not copy or change the sdp-meta code. The deploy script downloads `databricks-labs-sdp-meta` 0.1.0 from PyPI and checks its SHA-256 hash. The onboarding job and the pipeline install this checked wheel.

Scope: bronze only. Ingest Studio does not transform, clean, deduplicate or merge data.

![The Discover screen](images/screens/04-discover.png)

## Who uses it

| User | Tasks |
|---|---|
| Platform engineer | Deploys the app. Does the one-time Setup as an app admin. |
| Migration engineer | Makes ingestions, confirms options, starts runs and monitors them. |

1. A user needs CAN USE on the app to open it.
2. Only app admins can change Setup. `APP_ADMINS` in `config/deploy.conf` names them.
3. To scan, see sample rows, load, run, reload or explain, the user needs READ VOLUME on the landing volume. The app checks this with the token of the user each time.
4. The user who makes an ingestion is its owner. Only the owner or an app admin can change or run it.
5. All users can see Monitor and Specs. These screens show folder, file and column names, not row values.

## How it works

1. **Setup.** An app admin sets the bronze schema, the compute (serverless or classic) and the SQL warehouse. The admin also sets the source time zone and, optionally, an AI serving endpoint.
2. **Source.** The user selects a volume and ticks folders or files in the folder picker. The user types the ingestion name.
3. **Discover.** Python code scans the landing folder. It reads the first bytes of up to 3 files of each dataset. It finds the file kind, the encoding, the structure and the reader options. The same files always give the same result. No AI is used.
4. **Map.** The user names the tables and confirms each uncertain option (state Check). The user can set the column types, the encoding, the delimiter, the header, bad rows, the XML row element and clustering.
5. **Review.** The app runs its checks: valid and unique names, no overlap with other ingestions, no audit column names, no file in two tables. The user can set a daily schedule.
6. **Load to bronze.** The app writes the onboarding file and runs the sdp-meta onboarding job. The job writes the DataflowSpec table. Then the app makes or updates the pipeline and starts an update.
7. **Run.** The Run screen shows the steps and the progress of each table.
8. **Monitor.** The app reads the pipeline event log and the Auto Loader file state. It shows the runs, the rows added, the new files, the changed files and the files that no table reads. The user can run now, reload a table, reload all files or explain a failed run.
9. **Specs.** The user sees and downloads the onboarding file of each ingestion.

| Screen | Screenshot |
|---|---|
| Setup | [01-setup-start.png](images/screens/01-setup-start.png), [02-setup-done.png](images/screens/02-setup-done.png) |
| Source | [03-source.png](images/screens/03-source.png) |
| Discover | [04-discover.png](images/screens/04-discover.png) |
| Map | [05-map.png](images/screens/05-map.png), [06-map-open.png](images/screens/06-map-open.png), [13-map-xml.png](images/screens/13-map-xml.png) |
| Review | [07-review.png](images/screens/07-review.png) |
| Run | [08-run.png](images/screens/08-run.png) |
| Monitor | [09-monitor.png](images/screens/09-monitor.png) |
| Specs | [10-specs.png](images/screens/10-specs.png) |
| User panel and menu | [11-user-panel.png](images/screens/11-user-panel.png), [12-menu-collapsed.png](images/screens/12-menu-collapsed.png) |

## What it creates

The deploy script makes these objects in the app catalog (`CATALOG`, default `ingest_studio`):

| Object | Name | Purpose |
|---|---|---|
| Schema and volume | `<catalog>.app.state` | Settings, plans, onboarding files, run file counts |
| Volume | `<catalog>.app.packages` | The checked app packages |
| Schema | `<catalog>.specs` | DataflowSpec tables |
| Schema | `<catalog>.bronze` | Bronze tables (default bronze schema) |
| Schema and volume | `<catalog>.landing.files` | Sample landing folder |

The app makes these objects for each ingestion `<name>`:

| Object | Name |
|---|---|
| DataflowSpec table | `<catalog>.specs.<name>_bronze` |
| Onboarding job | `ingest_studio_onboard_<name>` |
| Pipeline | `ingest_studio_<name>` |
| Schedule job (optional) | `ingest_studio_schedule_<name>` |
| Event log table | `<catalog>.app.<name>_event_log` |
| Bronze tables | `<catalog>.<bronze schema>.<table>` |
| State files | `/Volumes/<catalog>/app/state/ingestions/<name>/` |

Each bronze row has the file columns, the rescued data column `_rescued_data`, and 9 audit columns: `_source_file_path`, `_source_file_name`, `_source_file_type`, `_source_file_size`, `_source_file_modified_at`, `_ingested_at`, `_ingested_by`, `_ingestion_name` and `_pipeline_name`.

The app does not delete bronze tables, pipelines or jobs.

## Databricks features it uses

| Feature | Use |
|---|---|
| Databricks Apps | The app, with user authorization (scope `files`) to check READ VOLUME for each user |
| Unity Catalog volumes and the Files API | The landing folders, the app state and the packages |
| Databricks Labs sdp-meta | The onboarding job and the generic pipeline |
| Lakeflow Spark Declarative Pipelines | One triggered pipeline for each ingestion, with the event log published to a table |
| Auto Loader | Loads only the new files. The SQL function `cloud_files_state` gives the file state. |
| Lakeflow Jobs | The onboarding job (Python wheel task) and the optional daily schedule job |
| Serverless compute or classic compute | Setup selects one. Classic needs Databricks Runtime 15.4 or later. |
| SQL warehouse | The deploy SQL, the event log queries and the file state queries |
| Liquid clustering | Optional: Automatic, or up to 4 columns |
| Model Serving and Unity AI Gateway | Optional AI assistance |

## Security

1. The app uses the app service principal for all workspace calls. It does not use a personal access token.
2. The deploy script gives the app service principal only the privileges that it needs. It does not give `ALL PRIVILEGES`.
3. The app checks each path and each name from the browser. It does not run SQL text from the browser.
4. AI receives folder names, file names, column names, format names and error classes only. AI never receives row values. AI never decides a format or a reader option.
5. The workspace needs no PyPI access. The deploy script checks the SHA-256 hash of each package. The app checks the hashes of the job wheels again before each use.
6. Each request that changes something must be a POST or a PATCH request with the header `X-Ingest-Studio: 1` and JSON content.
7. The app does not log row values. An unexpected error gives the user a short reference, not the error text.
8. When `ADMIN_GROUP` is set, that group owns the app catalog. Give the catalog only to a trusted admin group.

The full rules are in [spec/06-deploy-security.md](../spec/06-deploy-security.md).

## Limits

| Item | Limit |
|---|---|
| Files in one scan | 200,000 |
| Datasets in one scan | 5,000 |
| Time of one scan | 30 minutes |
| Scans at the same time | 2 for the app, 1 for each user |
| Folder depth | 12 levels |
| Bytes read from one file | 256 KiB from the start, plus the footer for Parquet and Excel |
| Archives (zip, tar, 7z, rar) | Listed, not unpacked, not loaded |
| PDF files and images | Listed, not loaded |
| ORC files | Not supported |
| Fixed width files | Loaded as one text column after the user confirms |
| Changed files | Not loaded again. Use **Reload table**. Agencies must send each new set of data as a new file with a new name. |
| Layers | Bronze only |

When the owner of the app catalog changes a DataflowSpec table, a pipeline can read any landing volume that the app service principal can read. Refer to [spec/06-deploy-security.md](../spec/06-deploy-security.md), section 7.
