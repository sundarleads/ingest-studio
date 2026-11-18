"""Entry point for Databricks Apps."""

import os

import uvicorn

from ingest_studio.web.main import build

app = build()

if __name__ == "__main__":
    # Databricks Apps sends traffic to this port on all interfaces of the app container.
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("DATABRICKS_APP_PORT", "8000")))  # noqa: S104  # nosec B104
