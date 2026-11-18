# 06 Deploy and security

## 1 Configuration

The file `config/deploy.conf` holds all deploy values. The deploy script reads only this file.

| Name | Meaning | Example |
|---|---|---|
| `PROFILE` | Databricks CLI profile | `DEFAULT` |
| `APP_NAME` | Name of the Databricks App | `ingest-studio` |
| `CATALOG` | App catalog. It holds the app state, the specs, the bronze tables and a sample landing volume. | `ingest_studio` |
| `ADMIN_GROUP` | Account group that becomes the owner of the catalog. Empty keeps the deploying user as owner (lab only). | `data_platform_admins` |
| `WAREHOUSE_ID` | SQL warehouse. The deploy script runs its SQL on it. The app reads the pipeline event logs with it. | `a59984df2f4473d9` |
| `LANDING_VOLUMES` | Agency landing volumes as `catalog.schema.volume`, separated by spaces. Empty when only the sample volume is used. | `agency_x.landing.files` |
| `APP_ADMINS` | App admins: e-mail addresses separated by commas. Empty means the user who runs the deploy script. | `ana@agency.gov.sg` |
| `AI_ENDPOINT` | Serving endpoint for AI assistance. Empty when AI is not used. | `databricks-claude-sonnet-4` |
| `BRONZE_READERS` | Account group that can read the bronze tables. Empty when no group needs this. | `data_analysts` |

The agency workspace can have no access to PyPI. So the deploy script gets all Python packages on the deploy computer, checks their SHA-256 hashes, and stops when a hash is wrong. The app installs its packages from the packages volume only. The onboarding job and the pipeline install the job wheels from the workspace folder of the app.

- The script has constants for the job packages: the sdp-meta version (`0.1.0`), the setuptools version (`80.9.0`) and the SHA-256 hash of each wheel on PyPI. The job wheels go with the app code in the folder `wheels`. The app has the same constants (`ingest_studio/platform/packages.py`). Before each use, the app checks the hashes again and puts the wheels in its own workspace folder `/Users/<app service principal>/ingest-studio/wheels`. Only the app and workspace admins can change that folder. So a catalog owner cannot change the code that the jobs run as the app service principal.
- The app packages and their hashes are in `src/requirements.txt`. The script gets the wheels for Linux and Python 3.11 (the Databricks Apps runtime).
- The environment value `PACKAGES_DIR` can name a folder with the packages that were downloaded before. Use it when the deploy computer has no PyPI access. The script checks the hashes of these files too.
- The script keeps the packages of earlier deploys in `.build/package-cache` on the deploy computer. It uses a cached file only when its hash is correct, and downloads only what is missing. It uploads only the app packages that the volume does not have with the same name and size. The environment value `FORCE_UPLOAD=1` uploads all app packages again.

## 2 Unity Catalog objects

The deploy script makes these objects when they are missing. It uses SQL on `WAREHOUSE_ID`, because SQL uses the Default Storage of the workspace.

| Object | Name | Purpose |
|---|---|---|
| Catalog | `<CATALOG>` | All Ingest Studio objects |
| Schema | `<CATALOG>.app` | App state |
| Volume | `<CATALOG>.app.state` | Settings, plans, onboarding files, run file counts |
| Volume | `<CATALOG>.app.packages` | The checked app packages in the folder `app`. The app service principal can read it, but not write to it. |
| Schema | `<CATALOG>.specs` | DataflowSpec tables |
| Schema | `<CATALOG>.bronze` | Bronze tables (default bronze schema) |
| Schema | `<CATALOG>.landing` | Sample landing data |
| Volume | `<CATALOG>.landing.files` | Sample landing folder |

When `ADMIN_GROUP` is set, the script gives the catalog, its schemas and its volumes to that group. A catalog must not stay owned by a person.

## 3 Permissions of the app service principal

The script gives only these privileges. It does not give `ALL PRIVILEGES`.

| Securable | Privileges | Reason |
|---|---|---|
| Catalog `<CATALOG>` | `USE CATALOG`, `CREATE SCHEMA` | Use the objects in the catalog. Make a new bronze schema when an app admin types a new name in Setup. The app owns the schemas that it makes. |
| Schema `<CATALOG>.app` | `USE SCHEMA`, `CREATE TABLE` | Use the state volume. The pipelines publish their event logs here. |
| Volume `<CATALOG>.app.state` | `READ VOLUME`, `WRITE VOLUME` | Read and write the app state |
| Volume `<CATALOG>.app.packages` | `READ VOLUME` | Install the checked app packages. The script also adds this volume to the app as a resource with `READ VOLUME`, so the app deploy can install from it. The script revokes `WRITE VOLUME`. |
| Schema `<CATALOG>.specs` | `USE SCHEMA`, `CREATE TABLE` | The onboarding job writes the DataflowSpec tables |
| Schema `<CATALOG>.bronze` | `USE SCHEMA`, `CREATE TABLE` | The pipelines write the bronze tables |
| Schema `<CATALOG>.landing` | `USE SCHEMA`, `READ VOLUME` | Read the sample landing folder |
| Each volume in `LANDING_VOLUMES` | `USE CATALOG` on its catalog, `USE SCHEMA` on its schema, `READ VOLUME` on the volume | Read the agency landing folders |
| SQL warehouse `WAREHOUSE_ID` | `CAN USE` | Read the pipeline event logs |
| Serving endpoint `AI_ENDPOINT` | `CAN QUERY` | AI assistance |

When `ADMIN_GROUP` is set, that group owns the catalog, so it has all privileges on it. The script gives it no other grant.

When `BRONZE_READERS` is set, the script gives that group `USE CATALOG` on the catalog, and `USE SCHEMA` and `SELECT` on the bronze schema only. The group cannot read the app state, the specs or the event logs. The event logs can hold values from failed records.

The app service principal owns the jobs, the pipelines and the tables that the app makes. It can read and write them as owner.

## 4 Deploy steps

The script `scripts/deploy.sh` does these steps in this order:

1. Read `config/deploy.conf` and check the values.
2. Check the CLI login and the SQL warehouse.
3. Make the app when it is missing. Read the app service principal.
4. Make the catalog, the schemas and the volumes when they are missing.
5. Get the packages from PyPI (or from `PACKAGES_DIR`): the sdp-meta wheel, the setuptools wheel and the app wheels in `src/requirements.txt`. Check the SHA-256 hash of each file. If a hash is not an expected hash, or a package is missing, stop before any grant and before any upload. The script keeps the checked files in `.build/package-cache` (not in git). On the next deploy it uses the cache and does not download again. It still checks each hash. Copy the app wheels to `/Volumes/<CATALOG>/app/packages/app/`. A wheel that is already in the volume with the same name and size is not uploaded again. `FORCE_UPLOAD=1` uploads all wheels. Write the app `requirements.txt`: the first line is `--no-index`, and each other line is the volume path of one wheel. Databricks Apps reads each volume line as one file path, so the lines cannot have `--hash` options. The script checks the hashes before the upload.
6. Give the privileges in section 3, and the grants for `BRONZE_READERS`. Update the app settings one time. In this update, turn on user authorization with the scope `files`, so the app can check the READ VOLUME of each user. Also add the packages volume as a resource. The script uses the app update API with an update mask (`description,user_api_scopes,resources`), so no other app setting changes, for example the compute size. In the resources and the scopes, it keeps the items that it does not own, for example a resource that an admin added. It waits until the update ends, and stops with the reason when the update fails.
7. Give the catalog to `ADMIN_GROUP` when it is set. This step comes after the grants, because the new owner controls the grants.
8. Copy `src/` to a temporary build folder outside the project, so that the git ignore rules of the project cannot make the upload skip files. Write `app.yaml` with the catalog name, the warehouse ID and the app admins. Put the app `requirements.txt` from step 5 and the two job wheels (folder `wheels`) in the build folder.
9. Remove the app code of the earlier deploy from `/Workspace/Admins/<APP_NAME>`, so that no old file goes into the deploy. This is the shared admin folder, and Bricksight also uses it. Only this script uses this folder. When `/Workspace/Admins` is missing, for example in a new workspace, the script makes it. This needs a workspace admin. If the check or the delete fails for a reason other than a missing folder, stop. Upload the build folder to that folder and deploy the app. Only after a deploy that worked, remove the app wheels of earlier deploys from `/Volumes/<CATALOG>/app/packages/app/`. Files outside the folder `app` stay.
10. Show the app URL.

When the app starts, it writes the pipeline runner notebook again, in the background, with up to 5 attempts. So each existing pipeline installs the checked sdp-meta wheel from the workspace folder of the app, also before its next load.

The script is safe to run again. It does not change objects that exist, except the app code and the grants.

All fixes go into the script. Do not give privileges by hand.

## 5 App state

1. The app keeps its state as JSON files in the state volume.
2. `settings.json` holds the Setup values. When the app reads it, it checks each value. A value that fails gets its default, and its Setup step is not done.
3. Each ingestion has a folder `ingestions/<name>/` with `plan.json`, `plan.pending.json`, `onboarding.json`, `onboarding.pending.json`, `runs.json` and `resources.json`. When the app reads `resources.json`, it checks it (only known fields, ids with letters, digits, `_` and `-`, an e-mail address as owner). When the app reads `runs.json`, it also checks it (counts are numbers, the badge kind is from a fixed list). `resources.json` also names the user who started the first load. An ingestion exists when it has `plan.json`. A name whose first load did not end stays with its user. When a state file of an ingestion cannot be read, the app refuses to use that ingestion and refuses folder checks that need it. Monitor lists the other ingestions.
4. The app writes each file in full, in one upload that replaces the old file.
5. Scan results stay in the memory of the app. They do not go to the state volume, because they have sample rows.

## 6 Security rules

1. The app uses the app service principal for all workspace calls. It does not use a personal access token.
2. The app reads only a folder that the user selects and that the user can read with the user's own token. The app checks the token again for each scan result, draft, sample, load, run, reload and explain. App admins are checked too.
3. The app checks each path from the browser. A path must start with `/Volumes/`. It must not have `.` or `..` parts, control characters, backslashes or the pattern characters `* ? [ ] { }`. It must not be in the `app` or `specs` schema of the app catalog. The app compares these names without regard to case.
4. The app checks each name from the browser against the name rules. It does this before it uses the name in SQL, in a path or in an API call.
5. The app does not run SQL text from the browser. Names in SQL are parameter markers, or identifiers that passed the name rules.
6. The app does not log row values.
7. Each request that changes something or calls AI must be a POST or a PATCH request. It must have the header `X-Ingest-Studio: 1` and JSON content. A request from another site is refused. The content security policy allows only the app's own scripts, styles and fonts, and no forms.
8. An unexpected error gives the user a short reference, not the error text. The app writes the details to its log. This also applies to scans, loads and Monitor problems.
9. When the app reads a plan from the state volume, it checks each field again. Unknown fields are not allowed. The checks include the name, the folders (inside the landing folder), the bronze schema (not reserved, any case) and the formats. They also include the option names and values, and the file name filter (at most 1,024 characters, 3 `*` and 3 groups). Other checks are the table properties (only column mapping) and the clustering columns (in the column list). The last checks are the users, the time zone, the schedule and the flow ids. Review and the load run the same checks before the app writes a plan.
10. The app can use a job id or a pipeline id from `resources.json`. Before it uses such an id, it checks that the job or the pipeline has the name of this ingestion.
11. The lists of warehouses and schemas for Setup are for app admins only. The catalog and schema lists for browsing show what the app service principal can use (names only). The volume list shows only the volumes that the user can read.
12. A request body can have at most 256 KiB.
13. The app limits its memory: 2 running scans (1 for each user) and 30 minutes for one scan. For one scan, the limits are 64 MiB of raw samples and 32 MiB of sample values. Other limits are 250,000 entries in one folder listing, 20 kept scans and 50 kept drafts.
14. A load takes its claim before its review, and reviews the same copy of the plan that it writes. The app makes no workspace call while it holds a lock of the whole app.
15. The browser page never puts text from files, folders or the workspace into HTML. It uses text nodes only.
16. The app pins all Python packages with hashes in `src/requirements.txt`, also `defusedxml`, so that openpyxl does not expand XML entities. The app also refuses an xlsx file with a document type in an XML part.
17. No part of the app needs PyPI in the workspace. All wheels are checked with their SHA-256 hashes. The app installs its wheels from the packages volume with `--no-index`. The deploy script checks their hashes before the upload. The onboarding job installs the job wheels from the workspace folder of the app: setuptools and sdp-meta on serverless compute, sdp-meta only on classic compute. The app checks the hash of each wheel that it uses before each use. When that wheel is missing or changed, the app refuses to make a job or a pipeline. The pipeline installs the sdp-meta wheel with `--no-deps --no-index`. sdp-meta also needs `databricks-sdk` 0.20 or later and `PyYAML`. All serverless environments (versions 2 to 6) and Databricks Runtime 15.4 or later have them, so Setup refuses older classic runtimes.
18. The code passes Bandit with no findings.

## 7 Known limits

1. The owner of the app catalog can change the DataflowSpec tables in `<CATALOG>.specs`. The pipelines read these tables and run as the app service principal. So the owner can make a pipeline read any landing volume that the app service principal can read. This changes data, not code. Give the catalog only to a trusted admin group (`ADMIN_GROUP`).
2. Workspace admins can change all objects in the workspace, also the workspace folder of the app.
3. The app install cannot check the hashes of the app packages in the volume, because Databricks Apps does not accept `--hash` on a volume line. The deploy script checks them before the upload. Only the owner of the app catalog can change the volume. To upload all app packages again, run `FORCE_UPLOAD=1 ./scripts/deploy.sh`.
4. The deploy script gives grants, but it does not revoke the grants of earlier deploys. When an admin removes a volume from `LANDING_VOLUMES`, or changes `BRONZE_READERS`, the admin revokes the old grants by hand. The script shows this note at each deploy.
