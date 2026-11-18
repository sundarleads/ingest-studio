"""Package checks for scripts/deploy.sh (spec/06-deploy-security.md).

The agency workspace can have no access to PyPI. So the deploy computer gets each package
and this script checks it before the deploy script uploads it.

Commands:
    get-wheel PROJECT VERSION FILE SHA256 TARGET [LOCAL_DIR] [CACHE_DIR]
        Get one wheel from LOCAL_DIR, or from CACHE_DIR when its hash is correct there, or from PyPI.
        Check its SHA-256 hash. Write it to TARGET, and a downloaded wheel also to CACHE_DIR.
    app-requirements SOURCE FOLDER VOLUME TARGET
        Check each wheel in FOLDER against the pinned versions and hashes in SOURCE.
        Write the requirements file of the app: "--no-index", then one volume path on each line.
    app-update DESCRIPTION VOLUME
        Read the app JSON (databricks apps get) on stdin. Print the body for the app update API
        (POST /api/2.0/apps/<name>/update). Its update mask names only the fields that the script owns:
        description, user_api_scopes and resources. All other app settings (for example the compute size)
        do not change. In resources and user_api_scopes, the body keeps the values of others.
    update-state
        Read the app update status JSON (GET /api/2.0/apps/<name>/update) on stdin. Print the state
        (SUCCEEDED, FAILED, IN_PROGRESS or NOT_UPDATED) and, after it, the message.
    stale-wheels KEEP_FILE
        Read a volume folder listing (Files API JSON) on stdin. Print the wheel names that are not in KEEP_FILE.
    to-upload FOLDER
        Read a volume folder listing (Files API JSON) on stdin. Print the wheel names in FOLDER that the volume
        does not have with the same size. The app install cannot check hashes of volume wheels
        (spec/06-deploy-security.md, section 7), so a changed wheel with the same name and size stays
        until FORCE_UPLOAD=1. Only the owner of the app catalog and the deploy admin can write the volume.

Only the Python standard library is used, so the script runs on any computer with python3.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.request

PYPI_FILES = "https://files.pythonhosted.org/"
WHEEL_NAME = re.compile(r"[A-Za-z0-9_.+-]{1,200}\.whl")
PIN = re.compile(r"([A-Za-z0-9._-]+)==([A-Za-z0-9.+!_-]+)((?:\s+--hash=sha256:[0-9a-f]{64})+)")
# The app fields that the script changes. The update mask names only these, so no other setting changes.
UPDATE_MASK = "description,user_api_scopes,resources"
RESOURCE_NAME = "packages"


class PackageError(Exception):
    """A package problem. The deploy stops."""


def norm(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cached(cache_dir: str, name: str, expected: str) -> bytes | None:
    """A wheel from the cache of earlier deploys, only when its hash is correct."""
    path = os.path.join(cache_dir, name)
    if not cache_dir or not os.path.isfile(path):
        return None
    with open(path, "rb") as handle:
        data = handle.read()
    return data if sha256(data) == expected else None


def get_wheel(
    project: str, version: str, name: str, expected: str, target: str, local_dir: str = "", cache_dir: str = ""
) -> None:
    if not WHEEL_NAME.fullmatch(name):
        raise PackageError(f"Not a wheel file name: {name}")
    cached = None if local_dir else _cached(cache_dir, name, expected)
    if local_dir:
        local = os.path.join(local_dir, name)
        if not os.path.isfile(local):
            raise PackageError(f"{name} is not in PACKAGES_DIR.")
        with open(local, "rb") as handle:
            data = handle.read()
    elif cached is not None:
        data = cached
    else:
        index_url = f"https://pypi.org/pypi/{project}/{version}/json"
        # Safe: a fixed https address on pypi.org.
        with urllib.request.urlopen(index_url, timeout=60) as response:  # nosec B310
            files = [f for f in json.load(response)["urls"] if f["filename"] == name]
        if not files or not files[0]["url"].startswith(PYPI_FILES):
            raise PackageError(f"{name} is not on PyPI.")
        file_url = files[0]["url"]
        # Safe: the code above checks that this is an https address on files.pythonhosted.org.
        with urllib.request.urlopen(file_url, timeout=120) as response:  # noqa: S310  # nosec B310
            data = response.read()
    if sha256(data) != expected:
        raise PackageError(f"The SHA-256 hash of {name} is not the expected hash. The script stops.")
    with open(target, "wb") as handle:
        handle.write(data)
    if cache_dir and not local_dir and cached is None:
        os.makedirs(cache_dir, exist_ok=True)
        with open(os.path.join(cache_dir, name), "wb") as handle:
            handle.write(data)


def read_pins(text: str) -> dict[str, tuple[str, set[str]]]:
    pins: dict[str, tuple[str, set[str]]] = {}
    for line in text.replace("\\\n", " ").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = PIN.fullmatch(line)
        if not match:
            raise PackageError(f"src/requirements.txt has a line without a pinned version and hashes: {line}")
        name = norm(match.group(1))
        if name in pins:
            raise PackageError(f"src/requirements.txt names {match.group(1)} two times.")
        pins[name] = (norm(match.group(2)), set(re.findall(r"[0-9a-f]{64}", match.group(3))))
    if not pins:
        raise PackageError("src/requirements.txt has no packages.")
    return pins


def app_requirements(source_text: str, folder: str, volume: str) -> str:
    """Check the app wheels in FOLDER and return the requirements text of the app."""
    pins = read_pins(source_text)
    lines, found = ["--no-index"], set()
    for name in sorted(os.listdir(folder)):
        if not WHEEL_NAME.fullmatch(name):
            raise PackageError(f"Unexpected file in the app packages: {name}")
        project, version = name.split("-")[:2]
        pin = pins.get(norm(project))
        if pin is None or pin[0] != norm(version) or norm(project) in found:
            raise PackageError(f"{name} does not match src/requirements.txt.")
        with open(os.path.join(folder, name), "rb") as handle:
            digest = sha256(handle.read())
        if digest not in pin[1]:
            raise PackageError(f"The SHA-256 hash of {name} is not in src/requirements.txt. The script stops.")
        found.add(norm(project))
        # Only the path: Databricks Apps reads each volume line as one file path, so a "--hash" option on the
        # line breaks the install. The deploy checks the hash here, and only admins can change the volume.
        lines.append(f"{volume}/{name}")
    missing = sorted(set(pins) - found)
    if missing:
        raise PackageError("These app packages are missing: " + ", ".join(missing))
    return "\n".join(lines) + "\n"


def app_update(app: dict, description: str, volume: str) -> dict:
    """The body for the app update API. A list field is replaced as a whole, so keep the items of others."""
    settings: dict = {"name": app.get("name", "")}
    settings["description"] = description
    settings["user_api_scopes"] = sorted(set(app.get("user_api_scopes") or []) | {"files"})
    resources = [r for r in app.get("resources") or [] if isinstance(r, dict) and r.get("name") != RESOURCE_NAME]
    resources.append(
        {
            "name": RESOURCE_NAME,
            "description": "Checked Python packages",
            "uc_securable": {"securable_full_name": volume, "securable_type": "VOLUME", "permission": "READ_VOLUME"},
        }
    )
    settings["resources"] = resources
    return {"update_mask": UPDATE_MASK, "app": settings}


def update_state(status: dict) -> str:
    state = (status.get("status") or {}).get("state") or "UNKNOWN"
    message = (status.get("status") or {}).get("message") or ""
    return f"{state} {message}".strip()


def stale_wheels(listing: dict, keep: set[str]) -> list[str]:
    names = []
    for entry in listing.get("contents") or []:
        name = entry.get("name", "")
        if not entry.get("is_directory") and WHEEL_NAME.fullmatch(name) and name not in keep:
            names.append(name)
    return sorted(names)


def to_upload(listing: dict, folder: str) -> list[str]:
    """The local wheels that the volume does not have with the same name and size."""
    remote = {}
    for entry in listing.get("contents") or []:
        if entry.get("is_directory"):
            continue
        try:
            remote[entry.get("name")] = int(entry.get("file_size"))
        except (TypeError, ValueError):
            continue
    names = []
    for name in sorted(os.listdir(folder)):
        if WHEEL_NAME.fullmatch(name) and remote.get(name) != os.path.getsize(os.path.join(folder, name)):
            names.append(name)
    return names


def main(argv: list[str]) -> int:
    command, args = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if command == "get-wheel" and len(args) in (5, 6, 7):
            get_wheel(*args)
        elif command == "app-requirements" and len(args) == 4:
            source, folder, volume, target = args
            with open(source) as handle:
                text = app_requirements(handle.read(), folder, volume)
            with open(target, "w") as handle:
                handle.write(text)
        elif command == "app-update" and len(args) == 2:
            print(json.dumps(app_update(json.load(sys.stdin), args[0], args[1])))
        elif command == "update-state" and not args:
            print(update_state(json.load(sys.stdin)))
        elif command == "to-upload" and len(args) == 1:
            print("\n".join(to_upload(json.load(sys.stdin), args[0])))
        elif command == "stale-wheels" and len(args) == 1:
            with open(args[0]) as handle:
                keep = {line.strip() for line in handle if line.strip()}
            print("\n".join(stale_wheels(json.load(sys.stdin), keep)))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except PackageError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"Error: the input is not valid JSON: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
