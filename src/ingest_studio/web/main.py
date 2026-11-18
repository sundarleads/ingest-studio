"""The FastAPI app: HTTP routes and the static user interface."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..plan.naming import valid_ingestion_name
from .service import Busy, Forbidden, Studio, UserError

LOG = logging.getLogger("ingest_studio")
STATIC = Path(__file__).parent / "static"
_DATASET_ID = re.compile(r"^[a-f0-9]{12}$")
_UPDATE_ID = re.compile(r"^[A-Za-z0-9\-]{1,64}$")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'; "
        "form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class StepBody(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    test_only: bool = False


class ScanBody(BaseModel):
    folder: str = Field(max_length=1024)
    editing: bool = False
    # Ticked items of the folder picker, below the folder. Empty means the whole folder.
    selection: list[str] = Field(default_factory=list, max_length=200)


class TableChanges(BaseModel):
    changes: dict[str, Any] = Field(default_factory=dict)


class ScheduleBody(BaseModel):
    mode: str = Field(max_length=10)
    time: str = Field(default="08:15", max_length=5)


class AiRequest(BaseModel):
    text: str = Field(max_length=1000)


class AiApply(BaseModel):
    changes: list[dict[str, Any]] = Field(default_factory=list, max_length=200)


class RunBody(BaseModel):
    full_refresh: bool = False
    dataset_id: str | None = None
    confirm_missing: bool = False


class FixBody(BaseModel):
    fix: dict[str, Any]


class ExplainBody(BaseModel):
    update_id: str = Field(max_length=64)


CSRF_HEADER = "x-ingest-studio"
MAX_BODY = 256 * 1024


def _user(request: Request) -> str:
    return request.headers.get("x-forwarded-email", "").strip()


def _token(request: Request) -> str:
    return request.headers.get("x-forwarded-access-token", "").strip()


def _name(name: str) -> str:
    if not valid_ingestion_name(name):
        raise HTTPException(status_code=400, detail="Not a valid ingestion name.")
    return name


def _dataset(dataset_id: str | None) -> str | None:
    if dataset_id is not None and not _DATASET_ID.match(dataset_id):
        raise HTTPException(status_code=400, detail="Not a valid table id.")
    return dataset_id


def create_app(studio: Studio) -> FastAPI:
    app = FastAPI(title="Ingest Studio", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        try:
            size = int(request.headers.get("content-length", "0") or "0")
        except ValueError:
            size = MAX_BODY + 1
        if size > MAX_BODY or (
            request.method not in ("GET", "HEAD", "OPTIONS") and "transfer-encoding" in request.headers
        ):
            return JSONResponse(status_code=413, content={"detail": "The request is too large."})
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            # Cross-site request guard: the page sends a custom header and JSON.
            site = request.headers.get("sec-fetch-site", "same-origin")
            if request.headers.get(CSRF_HEADER) != "1" or site not in ("same-origin", "none"):
                return JSONResponse(status_code=403, content={"detail": "The request is not allowed."})
            if request.headers.get("content-length", "0") != "0" and not request.headers.get(
                "content-type", ""
            ).startswith("application/json"):
                return JSONResponse(status_code=415, content={"detail": "Send JSON."})
        response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        return response

    @app.exception_handler(Forbidden)
    async def forbidden(_request: Request, error: Forbidden):
        return JSONResponse(status_code=403, content={"detail": str(error)})

    @app.exception_handler(Busy)
    async def busy(_request: Request, error: Busy):
        # 409: the request must wait. The screen shows it as a "wait" message, not as an error.
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(UserError)
    async def user_error(_request: Request, error: UserError):
        return JSONResponse(status_code=400, content={"detail": str(error)})

    @app.exception_handler(Exception)
    async def server_error(_request: Request, _error: Exception):
        reference = uuid.uuid4().hex[:8]
        LOG.exception("Request failed, reference %s", reference)
        return JSONResponse(
            status_code=500,
            content={"detail": f"The request failed. Give this reference to the app admin: {reference}."},
        )

    @app.get("/api/me")
    def me(request: Request):
        user = _user(request)
        return {
            "user": user,
            "catalog": studio.catalog,
            "admin": studio.is_admin(user),
            "authorized": bool(_token(request)),
        }

    # Setup
    @app.get("/api/settings")
    def settings(request: Request):
        return studio.settings(_user(request))

    @app.post("/api/settings/{step}")
    def save_step(step: str, body: StepBody, request: Request):
        if step not in ("storage", "compute", "warehouse", "ai"):
            raise HTTPException(status_code=404, detail="Unknown step.")
        return studio.save_step(_user(request), step, body.values, body.test_only)

    @app.get("/api/warehouses")
    def warehouses(request: Request):
        studio.require_admin(_user(request))
        return studio.ws.list_warehouses()

    @app.get("/api/schemas")
    def app_schemas(request: Request):
        studio.require_admin(_user(request))
        return studio.ws.list_schemas(studio.catalog)

    # Browse
    @app.get("/api/browse/catalogs")
    def catalogs():
        return studio.browse_catalogs()

    @app.get("/api/browse/schemas")
    def schemas(catalog: str):
        return studio.browse_schemas(catalog)

    @app.get("/api/browse/volumes")
    def volumes(catalog: str, schema: str, request: Request):
        return studio.browse_volumes(_token(request), catalog, schema)

    @app.get("/api/browse/folders")
    def folders(path: str, request: Request):
        return studio.folders(_user(request), _token(request), path)

    @app.get("/api/browse/entries")
    def entries(path: str, request: Request):
        return studio.entries(_user(request), _token(request), path)

    # New ingestion
    @app.post("/api/ingestions/{name}/scan")
    def start_scan(name: str, body: ScanBody, request: Request):
        return studio.start_scan(
            _user(request), _token(request), _name(name), body.folder, body.editing, body.selection
        )

    @app.get("/api/ingestions/{name}/scan")
    def scan_status(name: str, request: Request):
        return studio.scan_status(_user(request), _token(request), _name(name))

    @app.get("/api/ingestions/{name}/draft")
    def draft(name: str, request: Request):
        return studio.draft_view(_user(request), _token(request), _name(name))

    @app.patch("/api/ingestions/{name}/draft/tables/{dataset_id}")
    def change_table(name: str, dataset_id: str, body: TableChanges, request: Request):
        return studio.change_table(_user(request), _token(request), _name(name), _dataset(dataset_id), body.changes)

    @app.get("/api/ingestions/{name}/draft/tables/{dataset_id}/sample")
    def sample(name: str, dataset_id: str, request: Request):
        return studio.sample(_user(request), _token(request), _name(name), _dataset(dataset_id))

    @app.post("/api/ingestions/{name}/draft/schedule")
    def schedule(name: str, body: ScheduleBody, request: Request):
        return studio.set_schedule(_user(request), _name(name), body.mode, body.time)

    @app.post("/api/ingestions/{name}/ai/suggest")
    def ai_suggest(name: str, request: Request):
        return studio.ai_suggest(_user(request), _name(name))

    @app.post("/api/ingestions/{name}/ai/request")
    def ai_request(name: str, body: AiRequest, request: Request):
        return studio.ai_request(_user(request), _name(name), body.text)

    @app.post("/api/ingestions/{name}/ai/apply")
    def ai_apply(name: str, body: AiApply, request: Request):
        return studio.ai_apply(_user(request), _token(request), _name(name), body.changes)

    @app.get("/api/ingestions/{name}/review")
    def review(name: str, request: Request):
        return studio.review(_user(request), _name(name))

    @app.post("/api/ingestions/{name}/load")
    def load(name: str, request: Request):
        return studio.load(_user(request), _token(request), _name(name))

    @app.get("/api/ingestions/{name}/run")
    def run_status(name: str, request: Request):
        return studio.run_status(_user(request), _name(name))

    # Monitor
    @app.get("/api/monitor")
    def monitor_list():
        return studio.monitor_list()

    @app.get("/api/monitor/{name}")
    def monitor(name: str):
        return studio.monitor(_name(name))

    @app.post("/api/ingestions/{name}/run-now")
    def run_now(name: str, body: RunBody, request: Request):
        return studio.run_now(
            _user(request),
            _token(request),
            _name(name),
            body.full_refresh,
            _dataset(body.dataset_id),
            body.confirm_missing,
        )

    @app.post("/api/ingestions/{name}/stop")
    def stop(name: str, request: Request):
        return studio.stop(_user(request), _name(name))

    @app.post("/api/ingestions/{name}/explain")
    def explain(name: str, body: ExplainBody, request: Request):
        if not _UPDATE_ID.match(body.update_id):
            raise HTTPException(status_code=400, detail="Not a valid run id.")
        return studio.explain(_user(request), _token(request), _name(name), body.update_id)

    @app.post("/api/ingestions/{name}/fix")
    def fix(name: str, body: FixBody, request: Request):
        return studio.apply_fix(_user(request), _token(request), _name(name), body.fix)

    # Specs
    @app.get("/api/specs")
    def specs():
        return studio.specs()

    @app.get("/api/ingestions/{name}/onboarding.json")
    def onboarding_file(name: str):
        text = studio.store.read(_name(name), "onboarding.json")
        if text is None:
            raise HTTPException(status_code=404, detail="There is no onboarding file yet.")
        return PlainTextResponse(
            text,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{name}_onboarding.json"'},
        )

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    return app


def _write_runner_notebook(workspace, attempts: int = 5, wait: float = 30.0) -> bool:
    """Write the pipeline runner notebook. Try again after a short wait when a workspace call fails."""
    for attempt in range(1, attempts + 1):
        try:
            workspace.upload_runner_notebook()
            return True
        except Exception:
            logging.getLogger(__name__).warning(
                "Could not write the pipeline runner notebook (attempt %d of %d).", attempt, attempts, exc_info=True
            )
            if attempt < attempts:
                time.sleep(wait)
    return False


def build() -> FastAPI:
    """Build the app for Databricks Apps from the environment."""
    from databricks.sdk import WorkspaceClient

    from ..platform.state import StateStore
    from ..platform.workspace import Workspace

    logging.basicConfig(level=logging.INFO)
    catalog = os.environ.get("INGEST_STUDIO_CATALOG", "ingest_studio")
    warehouse = os.environ.get("INGEST_STUDIO_WAREHOUSE_ID", "")
    admins = {a for a in os.environ.get("INGEST_STUDIO_ADMINS", "").split(",") if a.strip()}
    workspace = Workspace(WorkspaceClient(), catalog)
    # Existing pipelines use one runner notebook. Write it again at start, so that each pipeline installs the
    # checked sdp-meta wheel from the workspace folder of the app, also before its next load.
    # In the background, so that slow workspace calls do not stop the app from opening its port.
    threading.Thread(target=_write_runner_notebook, args=(workspace,), daemon=True).start()
    studio = Studio(workspace, StateStore(workspace.state_backend()), workspace.storage(), catalog, warehouse, admins)
    return create_app(studio)
