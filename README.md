# Ingest Studio

Brings landing files into Unity Catalog bronze tables, with Databricks Labs sdp-meta.

Agencies send many files in many formats to a landing folder for a data migration. To load them, an engineer must find each dataset, its format and its reader options, and then write the pipeline specs by hand. Ingest Studio is a Databricks App that scans the landing folder, finds the datasets with deterministic Python, and writes the sdp-meta onboarding file. It then runs one pipeline that loads the bronze tables and monitors the new and changed files.

![The Discover screen](docs/images/screens/04-discover.png)

## What it does

| Step | What the app does |
|---|---|
| Scan | Finds the datasets, file formats, encodings and reader options. No AI is used. |
| Map | Lets you name the tables and confirm the uncertain options |
| Load | Writes the sdp-meta onboarding file, runs the onboarding job and starts one pipeline |
| Audit | Adds 9 audit columns to each bronze row (source file, load time, identity, ingestion, pipeline) |
| Monitor | Shows the runs, the rows added, the new files, the changed files and the files that no table reads |
| AI (optional) | Suggests names and clustering, and explains failed runs. AI never sees row values. |

Scope: bronze only.

## What you need

- A Databricks workspace with Unity Catalog, Databricks Apps and a SQL warehouse
- Serverless compute, or classic compute with Databricks Runtime 15.4 or later
- The right to make a catalog, apps, jobs and pipelines
- The Databricks CLI with a profile for the workspace
- Python 3 with pip, and PyPI access on the deploy computer (or a folder with the packages)
- Optional: a chat model serving endpoint for AI assistance

## Quick start

1. Set the values in `config/deploy.conf`.
2. Run `bash scripts/deploy.sh`.
3. Open the URL that the script shows.
4. Do the Setup in the app (bottom of the menu).
5. Click **New ingestion**, tick a landing folder and scan it.

The full steps are in [docs/setup.md](docs/setup.md).

## Folder map

| Path | Content |
|---|---|
| `README.md` | This file |
| `LICENSE`, `NOTICE` | The licence and the third-party parts |
| `CHANGELOG.md` | The versions and their changes |
| `config/` | `deploy.conf`: the deploy values |
| `docs/` | The guide, the setup steps, the testing steps and the screenshots (`docs/images/screens/`) |
| `scripts/` | `deploy.sh` deploys the app and gives the grants. `packages.py` checks the packages. |
| `spec/` | The design specification in 7 parts. Start with `spec/README.md`. |
| `src/` | The app. `src/app.py` is the entry point. `src/ingest_studio/` is the Python package. |
| `tests/` | Unit, integration, deploy and screen tests |
| `test-data/` | Generators for a sample agency landing folder and for an increment |
| `pyproject.toml`, `uv.lock` | The Python project settings (pytest, ruff, bandit) and the lock file |

## Docs

- [Guide](docs/guide.md): what the app does, how it works, security and limits
- [Setup](docs/setup.md): deploy and first ingestion
- [Testing](docs/testing.md): the checks and the test data
- [Specification](spec/README.md): the design of version 1

## Licence

Copyright (c) 2026 Yougasundar Panneer Selvam. All rights reserved. No use without written permission. See LICENSE and NOTICE.

Ingest Studio uses Databricks Labs sdp-meta (Databricks License). The deploy script downloads the package `databricks-labs-sdp-meta` 0.1.0 and checks its hash. This repository does not include sdp-meta code.
