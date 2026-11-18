# Ingest Studio setup

This document tells you how to deploy Ingest Studio and do the first ingestion.

## What you need

On the deploy computer:

- The Databricks CLI, with a profile that can log in to the workspace (`databricks auth login -p <profile>`)
- Python 3 with pip
- Access to PyPI, or a folder with the packages (refer to "Deploy without PyPI")

In the workspace:

- Unity Catalog, Databricks Apps and a SQL warehouse
- Serverless compute, or classic compute with Databricks Runtime 15.4 or later
- The right to make a catalog, apps, jobs and pipelines
- A workspace admin, when the folder `/Workspace/Admins` does not exist yet
- Optional: a chat model serving endpoint for AI assistance

## Deploy

1. Open `config/deploy.conf`. Set the values. The table below tells what each value does.
2. Run `bash scripts/deploy.sh`.
3. Open the URL that the script shows at the end.
4. Do the Setup in the app (section "Setup in the app").

| Value | Meaning |
|---|---|
| `PROFILE` | The Databricks CLI profile |
| `APP_NAME` | The name of the app. Use lowercase letters, numbers and hyphens. |
| `CATALOG` | The app catalog. It holds the app state, the specs, the bronze tables and a sample landing volume. |
| `ADMIN_GROUP` | The account group that becomes the owner of the catalog. Empty keeps your user as owner (lab use only). |
| `BRONZE_READERS` | Optional. The account group that gets SELECT on the bronze schema only. |
| `WAREHOUSE_ID` | The SQL warehouse. To see the IDs, run `databricks warehouses list -p <profile>`. |
| `LANDING_VOLUMES` | The agency landing volumes as `catalog.schema.volume`, separated by spaces. Empty when you only use the sample volume. |
| `APP_ADMINS` | E-mail addresses, separated by commas, with no spaces. Empty means the user who runs the script. |
| `AI_ENDPOINT` | Optional. The serving endpoint for AI assistance. |

The script does these steps:

1. It reads `config/deploy.conf` and checks the values.
2. It checks the CLI login and the SQL warehouse.
3. It makes the app when it is missing, and reads the app service principal.
4. It makes the catalog, the schemas and the volumes when they are missing.
5. It gets all Python packages and checks their SHA-256 hashes. It stops before any grant or upload when a hash is wrong.
6. It puts the app packages in the packages volume.
7. It gives the app service principal only the privileges that it needs. It turns on user authorization with the scope `files`.
8. It gives the catalog to `ADMIN_GROUP` when it is set.
9. It uploads the app code to `/Workspace/Admins/<APP_NAME>` and deploys the app.
10. It shows the app URL.

You can run the script again. It does not change objects that exist, except the app code and the grants.

The script does not revoke the grants of earlier deploys. When you remove a volume from `LANDING_VOLUMES`, or change `BRONZE_READERS`, revoke the old grants by hand.

## Packages

The first deploy downloads and uploads about 60 MB of packages. The script keeps them in `.build/package-cache` on the deploy computer. A later deploy uses the cache after a hash check, and uploads only the new packages.

To upload all packages again, run `FORCE_UPLOAD=1 bash scripts/deploy.sh`.

### Deploy without PyPI

1. On a computer with PyPI access, get the packages that `src/requirements.txt` names, plus `databricks_labs_sdp_meta-0.1.0-py3-none-any.whl` and `setuptools-80.9.0-py3-none-any.whl`. Get the app packages for Linux and Python 3.11 (the Databricks Apps runtime).
2. Copy the packages to a folder on the deploy computer.
3. Run `PACKAGES_DIR=<folder> bash scripts/deploy.sh`.

The script checks the hashes of these files too.

## Setup in the app

An app admin does Setup one time. Setup is at the bottom of the menu.

1. **Storage.** Select or type the bronze schema. Click **Save and continue**.
2. **Compute.** Select Serverless (environment version 2 to 6) or Classic (Databricks Runtime 15.4 or later).
3. **Warehouse and time zone.** Select the SQL warehouse. Set the source time zone.
4. **AI assistance.** Optional. Turn it on and type the serving endpoint name.

Click **Test** on each step to check the values.

## First ingestion with sample data

1. On your computer, run `python test-data/generate.py`.
2. Copy the sample folder to the sample volume:
   `databricks fs cp -r test-data/out/agency_x dbfs:/Volumes/<CATALOG>/landing/files/agency_x -p <profile>`
3. In the app, click **New ingestion**. Tick the folder `agency_x`. Type a name and click **Scan 1 folder**.
4. In Map, name the tables and confirm each Check item.
5. In Review, click **Load to bronze**.
6. Open **Monitor** to see the runs, the new files and the changed files.

To test new tables and changes, copy the increment to the same folder:

```
python test-data/generate_increment.py
databricks fs cp -r test-data/out/increment/agency_x dbfs:/Volumes/<CATALOG>/landing/files/agency_x --overwrite -p <profile>
```

The expected results are in [testing.md](testing.md).

## Use the app

1. **New ingestion**: tick the landing folders or files, scan, name the tables in Map, check the plan in Review and click **Load to bronze**.
2. **Monitor** shows the runs, the new files and the changed files.
3. **Specs** shows the onboarding file of each ingestion.
4. The user button at the bottom of the menu sets the colours and the text size. The pin collapses the menu.
