"""App state as JSON files in the state volume (spec/06-deploy-security.md section 5)."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Protocol
from zoneinfo import available_timezones

from ..plan.naming import IDENTIFIER, valid_ingestion_name

DEFAULT_SETTINGS: dict = {
    "storage": {"bronze_schema": "bronze", "done": False},
    "compute": {
        "type": "serverless",
        "environment_version": "4",
        "spark_version": "",
        "node_type_id": "",
        "num_workers": 1,
        "done": False,
    },
    "warehouse": {"warehouse_id": "", "time_zone": "Asia/Singapore", "done": False},
    "ai": {"enabled": False, "endpoint": "", "done": False},
}

INGESTION_FILES = (
    "plan.json",
    "onboarding.json",
    "onboarding.pending.json",
    "plan.pending.json",
    "runs.json",
    "resources.json",
)

_WAREHOUSE = re.compile(r"^[a-f0-9]{16}$")
_ENDPOINT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,62}$")
_SPARK_VERSION = re.compile(r"^[0-9]{1,2}\.[0-9x]{1,2}\.x-[a-z0-9][a-z0-9.\-]{0,39}$")
# sdp-meta needs databricks-sdk 0.20 or later. Classic runtimes before 15.4 have an older one, so the job would
# need PyPI. The agency workspace can have no PyPI access.
MIN_CLASSIC_RUNTIME = (15, 4)


def classic_runtime_ok(value: object) -> bool:
    """A Databricks Runtime version key, for example 16.4.x-scala2.12, of version 15.4 or later."""
    if not isinstance(value, str) or not _SPARK_VERSION.match(value):
        return False
    major, minor = value.split(".")[:2]
    try:
        return (int(major), 99 if minor == "x" else int(minor)) >= MIN_CLASSIC_RUNTIME
    except ValueError:
        return False


_NODE_TYPE = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")

# The check for each settings value. A value that fails gets the default and its step is not done.
_SETTING_RULES = {
    "storage": {
        "bronze_schema": lambda v: (
            isinstance(v, str)
            and bool(IDENTIFIER.match(v))
            and v.lower() not in ("app", "specs", "landing", "information_schema")
        )
    },
    "compute": {
        "type": lambda v: v in ("serverless", "classic"),
        "environment_version": lambda v: v in ("2", "3", "4", "5", "6"),
        "spark_version": lambda v: v == "" or classic_runtime_ok(v),
        "node_type_id": lambda v: v == "" or (isinstance(v, str) and bool(_NODE_TYPE.match(v))),
        "num_workers": lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100,
    },
    "warehouse": {
        "warehouse_id": lambda v: v == "" or (isinstance(v, str) and bool(_WAREHOUSE.match(v))),
        "time_zone": lambda v: isinstance(v, str) and v in available_timezones(),
    },
    "ai": {
        "enabled": lambda v: isinstance(v, bool),
        "endpoint": lambda v: v == "" or (isinstance(v, str) and bool(_ENDPOINT.match(v))),
    },
}


def clean_settings(stored) -> dict:
    """Merge stored settings into the defaults. Values that fail their check are not used."""
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    if not isinstance(stored, dict):
        return merged
    for step, rules in _SETTING_RULES.items():
        values = stored.get(step)
        if not isinstance(values, dict):
            continue
        valid = True
        for key, rule in rules.items():
            if key in values:
                if rule(values[key]):
                    merged[step][key] = values[key]
                else:
                    valid = False
        merged[step]["done"] = valid and values.get("done") is True
    return merged


TEXT_FILES = ("onboarding.json", "onboarding.pending.json")


class Backend(Protocol):
    def read(self, path: str) -> bytes | None: ...

    def write(self, path: str, data: bytes) -> None: ...

    def list_dirs(self, path: str) -> list[str]: ...


class LocalBackend:
    """State on the local disk. Used by the tests and for local runs."""

    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def _path(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    def read(self, path: str) -> bytes | None:
        target = self._path(path)
        return target.read_bytes() if target.exists() else None

    def write(self, path: str, data: bytes) -> None:
        target = self._path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(target.suffix + ".tmp")
        temp.write_bytes(data)
        os.replace(temp, target)

    def list_dirs(self, path: str) -> list[str]:
        target = self._path(path)
        if not target.exists():
            return []
        return sorted(p.name for p in target.iterdir() if p.is_dir())


class StateStore:
    """Read and write the settings and the ingestion files."""

    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self._lock = threading.RLock()

    def _read_json(self, path: str, default):
        data = self.backend.read(path)
        if data is None:
            return default
        return json.loads(data.decode("utf-8"))

    def _write_json(self, path: str, value) -> None:
        text = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        self.backend.write(path, text.encode("utf-8"))

    # Settings ---------------------------------------------------------------

    def settings(self) -> dict:
        with self._lock:
            try:
                stored = self._read_json("settings.json", {})
            except ValueError:
                stored = {}
            return clean_settings(stored)

    def save_settings(self, settings: dict) -> None:
        with self._lock:
            self._write_json("settings.json", settings)

    # Ingestions -------------------------------------------------------------

    @staticmethod
    def _folder(name: str) -> str:
        if not valid_ingestion_name(name):
            raise ValueError(f"Not a valid ingestion name: {name!r}")
        return f"ingestions/{name}"

    def ingestion_names(self) -> list[str]:
        return [n for n in self.backend.list_dirs("ingestions") if valid_ingestion_name(n)]

    def read(self, name: str, file: str, default=None):
        if file not in INGESTION_FILES:
            raise ValueError(f"Unknown state file {file}")
        with self._lock:
            if file in TEXT_FILES:
                data = self.backend.read(f"{self._folder(name)}/{file}")
                return default if data is None else data.decode("utf-8")
            return self._read_json(f"{self._folder(name)}/{file}", default)

    def write(self, name: str, file: str, value) -> None:
        if file not in INGESTION_FILES:
            raise ValueError(f"Unknown state file {file}")
        with self._lock:
            path = f"{self._folder(name)}/{file}"
            if file in TEXT_FILES:
                self.backend.write(path, value.encode("utf-8"))
            else:
                self._write_json(path, value)

    def plans(self) -> list[dict]:
        """The stored plans that can be read. Lists only: checks of folders and names read each file strictly."""
        plans = []
        for name in self.ingestion_names():
            try:
                plan = self.read(name, "plan.json")
            except ValueError:
                continue
            if isinstance(plan, dict):
                plans.append(plan)
        return plans
