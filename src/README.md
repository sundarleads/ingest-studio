# Source

- `app.py`: the entry point of the Databricks App.
- `app.yaml.template`: the deploy script writes `app.yaml` from it.
- `requirements.in` and `requirements.txt`: the Python packages, pinned with hashes.
- `ingest_studio/`: the Python package.
  - `detect/`: the scan of the landing folder (no AI).
  - `plan/`: the plan, the onboarding file and the file state.
  - `platform/`: the calls to the workspace and the app state.
  - `ai/`: the optional AI assistance.
  - `web/`: the HTTP routes, the service and the page.
