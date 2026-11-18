# 01 Product

## 1 Purpose

Ingest Studio is a Databricks App. It loads agency files from a landing folder into bronze tables.

Agencies send files for a data migration. A security process checks the files first. Then the files go into a landing folder in a Unity Catalog volume. The landing folder can hold terabytes of data, many folders and many file formats.

Ingest Studio does these steps:

1. It scans the landing folder.
2. It finds the datasets, the file formats and the reader options.
3. It shows each dataset as a lane from the source folder to the bronze table.
4. It lets the user name the tables and confirm the uncertain options.
5. It writes the sdp-meta onboarding file.
6. It runs the sdp-meta onboarding job.
7. It creates and starts one pipeline that loads the bronze tables.
8. It monitors the runs, the new files and the changed files.

## 2 Scope

Ingest Studio loads data into the bronze layer only.

Ingest Studio does not have a silver layer. It does not transform, clean, deduplicate or merge data. Other tools do these tasks after bronze.

## 3 Use of sdp-meta

Ingest Studio uses Databricks Labs sdp-meta as a library.

- The deploy script downloads the `databricks-labs-sdp-meta` wheel from PyPI and checks its SHA-256 hash. The wheel goes with the app code. The workspace needs no PyPI access.
- The app checks the hash again and puts the wheel in its own workspace folder. The onboarding job installs this wheel. The pipeline installs the same wheel and calls the sdp-meta generic pipeline.
- Ingest Studio does not copy or change the sdp-meta source code.
- The package version and its hash are constants in the deploy script. The version is `0.1.0`.

## 4 General rules

1. Python code finds the datasets, formats and options. The code is deterministic. The same files always give the same result.
2. AI is optional. AI never decides a file format or a reader option. Refer to [05 AI assistance](05-ai.md).
3. AI never receives row values from agency files. AI receives folder names, file names and column names only.
4. The app does not unpack archives (zip, tar, 7z and rar). The app lists them and does not load them.
5. The app loads single compressed files (gzip and bzip2) when the file name has the correct extension.
6. The app lists PDF files, images and other files that are not tables. It does not load them.
7. Bronze keeps the values as the files give them. The default is to keep all values of text formats as strings.
8. Each ingestion has one landing folder. Two ingestions cannot use the same folder or overlapping folders.
9. The app does not delete bronze tables, pipelines or jobs. A loaded table always stays in its ingestion and keeps its name, because the pipeline drops a table that is not in its specs.
10. The user interface and the documents use plain words. They do not use middle dots, double hyphens or arrows in button text.

## 5 Users

| User | Tasks |
|---|---|
| Platform engineer | Deploys the app. Does the one-time setup. |
| Migration engineer | Makes ingestions, confirms options, starts runs and monitors them. |

Access rules:

1. A user needs the CAN USE permission on the app to open it.
2. Only app admins can change the Setup. The deploy configuration names the app admins.
3. To browse, scan, see sample rows, load, run, reload or explain, the user needs READ VOLUME on the volume of the landing folder. The app checks this with the user's own token (Databricks Apps user authorization) each time. App admins are checked too. The result of a check stays valid for 60 seconds.
4. The user who makes an ingestion is its owner. Only the owner or an app admin can change, load, run, reload, stop or explain it, or see its Run screen.
5. All users of the app can see Monitor and Specs. These screens show folder names, file names and column names. They do not show row values.
6. The app runs the jobs and pipelines as the app service principal.

## 6 Limits of this version

| Item | Limit |
|---|---|
| Files in one scan | 200,000. Above this limit the app stops the scan and asks for a smaller folder. |
| Datasets in one scan | 5,000 |
| Time of one scan | 30 minutes |
| Scans at the same time | 2 for the app, 1 for each user |
| Folder depth in one scan | 12 levels |
| Bytes read from one file for detection | 256 KiB from the start, plus the footer for Parquet, ORC and Excel |
| Files sampled in one dataset | 3 (first name, last name and the largest file) |
| ORC files | Listed as not supported. Auto Loader cannot infer an ORC schema. |
| Fixed width files | Loaded as text lines only, after the user confirms. The app does not split the fields. |
| Catalog for bronze tables | The app catalog that the deploy script makes |
