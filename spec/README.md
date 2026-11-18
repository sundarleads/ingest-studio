# Ingest Studio specification

This folder holds the specification of Ingest Studio. The specification tells you what to build. The `docs` folder tells you how the parts work.

The specification uses ASD-STE100 Simplified Technical English and British spelling.

## Documents

| No. | Document | Contents |
|---|---|---|
| 01 | [Product](01-product.md) | Purpose, scope, terms and general rules |
| 02 | [Detection](02-detection.md) | How the app finds datasets, formats and options in a landing folder |
| 03 | [Screens](03-screens.md) | The screens, what they show and what each control does |
| 04 | [Load to bronze](04-load.md) | The onboarding file, the onboarding job, the pipeline, runs and the file state |
| 05 | [AI assistance](05-ai.md) | The optional AI functions and their limits |
| 06 | [Deploy and security](06-deploy-security.md) | Configuration, Unity Catalog objects, permissions and app state |
| 07 | [Tests](07-tests.md) | The test cases that the build must pass |

## Words used in this specification

| Word | Meaning |
|---|---|
| Landing folder | A folder in a Unity Catalog volume. The agency files arrive in this folder. |
| Dataset | A set of files that loads into one bronze table. |
| Ingestion | One landing folder, one onboarding file, one onboarding job and one pipeline. |
| Run | One update of the pipeline of an ingestion. |
| Onboarding file | The JSON file that tells sdp-meta which datasets to load and how. |
| DataflowSpec table | The Delta table that the sdp-meta onboarding job writes from the onboarding file. |
| File state | The list of files that Auto Loader loaded into a table. Auto Loader keeps it in the table checkpoint. The SQL function `cloud_files_state` reads it. |
| Loaded table | A table of an ingestion whose onboarding job ended with success. The app never removes a loaded table from its ingestion. |
| App service principal | The identity that the Databricks App uses for all calls to the workspace. |
