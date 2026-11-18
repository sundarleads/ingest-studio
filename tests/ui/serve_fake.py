"""Run the app on this computer with a fake workspace, for screen tests.

Usage:
    python tests/ui/serve_fake.py <landing folder that holds agency_x> <state folder> [port]
"""

from __future__ import annotations

import sys
from pathlib import Path

import uvicorn

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2] / "src")]

from ingest_studio.platform.state import LocalBackend, StateStore  # noqa: E402
from ingest_studio.web.main import create_app  # noqa: E402
from ingest_studio.web.service import Studio  # noqa: E402

from fakes import ADMIN, FakeWorkspace, MappedStorage  # noqa: E402


def main() -> None:
    landing, state = Path(sys.argv[1]), Path(sys.argv[2])
    port = int(sys.argv[3]) if len(sys.argv) > 3 else 8765
    storage = MappedStorage(landing)
    store = StateStore(LocalBackend(str(state)))
    ws = FakeWorkspace(storage, store)
    studio = Studio(ws, store, storage, "ingest_studio", "a59984df2f4473d9", admins={ADMIN})
    uvicorn.run(create_app(studio), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
