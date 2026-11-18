"""Run scripts/deploy.sh with a fake Databricks CLI and check what it does."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SP = "11111111-2222-3333-4444-555555555555"
WHEEL = "databricks_labs_sdp_meta-0.1.0-py3-none-any.whl"
SDP_META_SHA256 = "0a931e08033a795bcd7137333cea9582ffc7d4a26989b35f64b3fc662867780c"
SETUPTOOLS = "setuptools-80.9.0-py3-none-any.whl"
SETUPTOOLS_SHA256 = "062d34222ad13e0cc312a4c02d73f059e86a4acbfbdea8f8f76b28c99f306922"
PACKAGES_VOLUME = "/Volumes/ingest_studio/app/packages"
APP_PACKAGES = f"{PACKAGES_VOLUME}/app"


def no_network(error) -> None:
    """The deploy tests need PyPI one time to get the real packages. Skip only when you allow it."""
    if os.environ.get("ALLOW_SKIP_NETWORK") == "1":
        pytest.skip(f"PyPI cannot be reached: {error}")
    pytest.fail(f"The deploy tests need PyPI to get the real packages ({error}). Set ALLOW_SKIP_NETWORK=1 to skip.")


@pytest.fixture(scope="session")
def wheel(tmp_path_factory) -> Path:
    """The real sdp-meta wheel from PyPI, so the hash check of the script runs as in a real deploy."""
    target = tmp_path_factory.mktemp("wheel") / WHEEL
    try:
        with urllib.request.urlopen("https://pypi.org/pypi/databricks-labs-sdp-meta/json", timeout=30) as response:
            url = next(f["url"] for r in json.load(response)["releases"].values() for f in r if f["filename"] == WHEEL)
        if not url.startswith("https://files.pythonhosted.org/"):
            pytest.fail(f"Unexpected wheel location: {url}")
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - https only, checked above
            target.write_bytes(response.read())
    except OSError as error:
        no_network(error)
    return target


def _download(url: str, expected: str, target: Path) -> None:
    if not url.startswith("https://files.pythonhosted.org/"):
        pytest.fail(f"Unexpected wheel location: {url}")
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - https only, checked above
        data = response.read()
    assert hashlib.sha256(data).hexdigest() == expected
    target.write_bytes(data)


@pytest.fixture(scope="session")
def packages(tmp_path_factory, wheel) -> Path:
    """All packages that the deploy script needs, as in a folder that someone downloaded before (PACKAGES_DIR).

    The deploy script then runs without PyPI, as on a computer without internet access.
    """
    folder = tmp_path_factory.mktemp("packages")
    shutil.copy(wheel, folder / WHEEL)
    try:
        with urllib.request.urlopen("https://pypi.org/pypi/setuptools/80.9.0/json", timeout=30) as response:
            url = next(f["url"] for f in json.load(response)["urls"] if f["filename"] == SETUPTOOLS)
        _download(url, SETUPTOOLS_SHA256, folder / SETUPTOOLS)
    except OSError as error:
        no_network(error)
    result = subprocess.run(  # noqa: S603
        [
            shutil.which("python3") or "python3",
            "-m",
            "pip",
            "download",
            "--quiet",
            "--no-deps",
            "--only-binary=:all:",
            "--implementation",
            "cp",
            "--python-version",
            "3.11",
            "--abi",
            "cp311",
            "--platform",
            "manylinux2014_x86_64",
            "--platform",
            "manylinux_2_17_x86_64",
            "--platform",
            "manylinux_2_28_x86_64",
            "--require-hashes",
            "-r",
            str(ROOT / "src/requirements.txt"),
            "-d",
            str(folder),
        ],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if result.returncode != 0:
        no_network(result.stderr[-300:])
    return folder


FAKE_CLI = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
def out(value):
    print(json.dumps(value))
if args[:2] == ["current-user", "me"]:
    out({"userName": "sundar@example.com"})
elif args[:2] == ["warehouses", "get"]:
    out({"id": args[2]})
elif args[:2] == ["apps", "deploy"] and os.environ.get("FAKE_DEPLOY_FAILS"):
    sys.exit(1)
elif args[:2] == ["workspace", "get-status"] and os.environ.get("FAKE_NO_OLD_CODE"):
    print(f"Error: Path ({args[2]}) doesn't exist.", file=sys.stderr)
    sys.exit(1)
elif args[:2] == ["workspace", "get-status"] and os.environ.get("FAKE_STATUS_FAILS"):
    print("Error: 503 Service Unavailable", file=sys.stderr)
    sys.exit(1)
elif args[:2] == ["workspace", "delete"] and os.environ.get("FAKE_DELETE_FAILS"):
    sys.exit(1)
elif args[:2] == ["workspace", "mkdirs"] and os.environ.get("FAKE_NOT_ADMIN"):
    print("Error: PERMISSION_DENIED", file=sys.stderr)
    sys.exit(1)
elif args[:2] == ["apps", "get"]:
    if os.environ.get("FAKE_NO_APP") and not os.path.exists(os.environ["FAKE_LOG"] + ".created"):
        sys.exit(1)
    if "json" in args and os.environ.get("FAKE_BAD_SETTINGS"):
        count_file = os.environ["FAKE_LOG"] + ".json_gets"
        count = int(open(count_file).read()) + 1 if os.path.exists(count_file) else 1
        open(count_file, "w").write(str(count))
        if count == 2:
            print("not json")
            sys.exit(0)
    # Settings that an admin added in the UI. "apps update" replaces all settings, so the script must keep them.
    out({"name": args[2], "service_principal_client_id": "11111111-2222-3333-4444-555555555555",
         "compute_status": {"state": "ACTIVE"}, "url": "https://ingest-studio.example.com",
         "description": "old", "compute_size": "MEDIUM", "user_api_scopes": ["sql"],
         "resources": [{"name": "warehouse", "sql_warehouse": {"id": "w1", "permission": "CAN_USE"}},
                       {"name": "packages", "uc_securable": {"securable_full_name": "old.app.packages",
                        "securable_type": "VOLUME", "permission": "WRITE_VOLUME"}}]})
elif args[:2] == ["api", "get"] and args[2].startswith("/api/2.0/fs/directories/"):
    folder = args[2][len("/api/2.0/fs/directories"):]
    if folder.endswith("/app") and os.environ.get("FAKE_BAD_LISTING"):
        print("<html>not json</html>")
        sys.exit(0)
    if folder.endswith("/app") and os.environ.get("FAKE_VOLUME_HAS"):
        # The volume has all these wheels already, with the same size.
        have = os.environ["FAKE_VOLUME_HAS"]
        out({"contents": [{"name": n, "path": folder + "/" + n, "is_directory": False,
                           "file_size": os.path.getsize(os.path.join(have, n))}
                          for n in os.listdir(have) if n.endswith(".whl")]})
        sys.exit(0)
    if folder.endswith("/app"):
        names = ["fastapi-0.100.0-py3-none-any.whl", "requests-2.34.2-py3-none-any.whl", "notes.txt"]
    else:
        names = ["databricks_labs_sdp_meta-0.1.0-py3-none-any.whl", "app"]
    out({"contents": [{"name": n, "path": folder + "/" + n, "is_directory": n == "app"} for n in names]})
elif args[:2] == ["apps", "create"]:
    open(os.environ["FAKE_LOG"] + ".created", "w").close()
    out({})
elif args[:2] == ["api", "post"] and args[2].startswith("/api/2.0/apps/") and args[2].endswith("/update"):
    if os.environ.get("FAKE_UPDATE_REFUSED"):
        print("Error: Compute size updates are not supported in this update API.", file=sys.stderr)
        sys.exit(1)
    out({"status": {"state": "IN_PROGRESS"}})
elif args[:2] == ["api", "get"] and args[2].startswith("/api/2.0/apps/") and args[2].endswith("/update"):
    if os.environ.get("FAKE_UPDATE_FAILS"):
        out({"status": {"state": "FAILED", "message": "Scope files is not allowed."}})
    else:
        out({"status": {"state": "SUCCEEDED", "message": "Update succeeded."}})
elif args[:2] == ["api", "post"]:
    out({"statement_id": "s1", "status": {"state": "SUCCEEDED"}})
elif args[:2] == ["serving-endpoints", "get"]:
    out({"id": "ep-123", "name": args[2]})
elif args[0] == "sync":
    src = args[1]
    with open(os.environ["FAKE_LOG"] + ".app_yaml", "w") as f:
        f.write(open(os.path.join(src, "app.yaml")).read())
    with open(os.environ["FAKE_LOG"] + ".requirements", "w") as f:
        f.write(open(os.path.join(src, "requirements.txt")).read())
    import hashlib
    with open(os.environ["FAKE_LOG"] + ".wheels", "w") as f:
        folder = os.path.join(src, "wheels")
        for name in sorted(os.listdir(folder)):
            f.write(name + " " + hashlib.sha256(open(os.path.join(folder, name), "rb").read()).hexdigest() + "\n")
    with open(os.environ["FAKE_LOG"] + ".files", "w") as f:
        for base, dirs, files in os.walk(src):
            for name in files:
                f.write(os.path.relpath(os.path.join(base, name), src) + "\n")
    out({})
else:
    out({})
"""


@pytest.fixture
def project(tmp_path, packages):
    copy = tmp_path / "project"
    shutil.copytree(ROOT / "scripts", copy / "scripts")
    shutil.copytree(ROOT / "src", copy / "src", ignore=shutil.ignore_patterns("__pycache__"))
    (copy / "config").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cli = bin_dir / "databricks"
    cli.write_text(FAKE_CLI)
    cli.chmod(0o755)
    return copy, bin_dir, tmp_path / "log.txt", packages


def run(project, conf: str, extra_env: dict | None = None):
    copy, bin_dir, log, packages = project
    (copy / "config/deploy.conf").write_text(conf)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_LOG": str(log),
        "PACKAGES_DIR": str(packages),
        **(extra_env or {}),
    }
    result = subprocess.run(  # noqa: S603
        [shutil.which("bash") or "/bin/bash", str(copy / "scripts/deploy.sh")],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return result, calls


CONF = """PROFILE="DEFAULT"
APP_NAME="ingest-studio"
CATALOG="ingest_studio"
ADMIN_GROUP="{admin}"
WAREHOUSE_ID="a59984df2f4473d9"
LANDING_VOLUMES="{landing}"
APP_ADMINS="{admins}"
AI_ENDPOINT="{ai}"
BRONZE_READERS="{readers}"
"""


def app_updates(calls):
    """The bodies of the app update API calls (POST /api/2.0/apps/<name>/update)."""
    return [
        json.loads(c[c.index("--json") + 1])
        for c in calls
        if c[:2] == ["api", "post"] and c[2].startswith("/api/2.0/apps/") and c[2].endswith("/update")
    ]


def statements(calls):
    return [
        json.loads(c[c.index("--json") + 1])["statement"]
        for c in calls
        if c[:2] == ["api", "post"] and c[2] == "/api/2.0/sql/statements"
    ]


def test_deploy_least_privilege(project):
    result, calls = run(project, CONF.format(admin="", landing="", ai="", admins="", readers=""))
    assert result.returncode == 0, result.stderr
    sql = statements(calls)
    assert sql[0].startswith("CREATE CATALOG IF NOT EXISTS `ingest_studio`")
    assert "CREATE VOLUME IF NOT EXISTS `ingest_studio`.`app`.`state`" in sql[5]
    assert "CREATE VOLUME IF NOT EXISTS `ingest_studio`.`app`.`packages`" in sql[6]
    assert f"REVOKE WRITE VOLUME ON VOLUME `ingest_studio`.`app`.`packages` FROM `{SP}`" in sql
    grants = [s for s in sql if s.startswith("GRANT")]
    assert grants == [
        f"GRANT USE CATALOG, CREATE SCHEMA ON CATALOG `ingest_studio` TO `{SP}`",
        f"GRANT USE SCHEMA, CREATE TABLE ON SCHEMA `ingest_studio`.`app` TO `{SP}`",
        f"GRANT READ VOLUME, WRITE VOLUME ON VOLUME `ingest_studio`.`app`.`state` TO `{SP}`",
        f"GRANT READ VOLUME ON VOLUME `ingest_studio`.`app`.`packages` TO `{SP}`",
        f"GRANT USE SCHEMA, CREATE TABLE ON SCHEMA `ingest_studio`.`specs` TO `{SP}`",
        f"GRANT USE SCHEMA, CREATE TABLE ON SCHEMA `ingest_studio`.`bronze` TO `{SP}`",
        f"GRANT USE SCHEMA, READ VOLUME ON SCHEMA `ingest_studio`.`landing` TO `{SP}`",
    ]
    assert not any("ALL PRIVILEGES" in s for s in sql)
    assert not any("OWNER" in s for s in sql)
    app_yaml = Path(str(project[2]) + ".app_yaml").read_text()
    assert 'value: "ingest_studio"' in app_yaml
    assert 'value: "a59984df2f4473d9"' in app_yaml
    assert 'value: "sundar@example.com"' in app_yaml
    updates = app_updates(calls)
    assert len(updates) == 1
    assert "files" in updates[0]["app"]["user_api_scopes"]
    assert not any(c[:2] == ["apps", "update"] for c in calls)
    files = Path(str(project[2]) + ".files").read_text().split()
    assert "app.py" in files and "requirements.txt" in files and "app.yaml" in files
    assert "app.yaml.template" not in files
    assert not any("__pycache__" in f for f in files)
    assert any(c[:2] == ["apps", "deploy"] for c in calls)
    assert "Open Ingest Studio: https://ingest-studio.example.com" in result.stdout
    # The checked job wheels go with the app code (the app checks them again), not to the volume.
    wheels = Path(str(project[2]) + ".wheels").read_text().split("\n")
    assert wheels[:2] == [f"{WHEEL} {SDP_META_SHA256}", f"{SETUPTOOLS} {SETUPTOOLS_SHA256}"]
    copies = [c for c in calls if c[:2] == ["fs", "cp"]]
    assert copies and all(c[3].startswith(f"dbfs:{APP_PACKAGES}/") for c in copies)
    assert "WHEEL" not in app_yaml
    assert not any("ON CATALOG" in s and "SELECT" in s for s in sql)


def test_wheel_with_another_hash_stops_the_deploy(project, tmp_path):
    folder = _broken_packages(project[3], tmp_path, lambda f: (f / WHEEL).write_bytes(b"not the real wheel"))
    result, calls = run(
        project, CONF.format(admin="", landing="", ai="", admins="", readers=""), {"PACKAGES_DIR": str(folder)}
    )
    assert result.returncode != 0
    assert "hash" in result.stderr
    assert not any(c[:2] == ["fs", "cp"] for c in calls)
    assert not any(c[:2] == ["apps", "deploy"] for c in calls)
    assert not [s for s in statements(calls) if s.startswith("GRANT")]


def test_bronze_readers_get_the_bronze_schema_only(project):
    result, calls = run(project, CONF.format(admin="", landing="", ai="", admins="", readers="analysts"))
    assert result.returncode == 0, result.stderr
    sql = statements(calls)
    assert "GRANT USE SCHEMA, SELECT ON SCHEMA `ingest_studio`.`bronze` TO `analysts`" in sql
    assert not any("`analysts`" in s and ("`app`" in s or "`specs`" in s) for s in sql)


def test_owner_after_grants_and_extras(project):
    result, calls = run(
        project,
        CONF.format(
            admin="data_admins",
            landing="agency_x.landing.files agency_y.raw.drops",
            ai="chat-model",
            admins="",
            readers="",
        ),
    )
    assert result.returncode == 0, result.stderr
    sql = statements(calls)
    owner = sql.index("ALTER CATALOG `ingest_studio` OWNER TO `data_admins`")
    last_sp_grant = max(i for i, s in enumerate(sql) if f"TO `{SP}`" in s)
    assert owner > last_sp_grant
    assert f"GRANT READ VOLUME ON VOLUME `agency_y`.`raw`.`drops` TO `{SP}`" in sql
    assert f"GRANT USE SCHEMA ON SCHEMA `agency_y`.`raw` TO `{SP}`" in sql
    assert not any("ON CATALOG `agency_y`" in s and "READ VOLUME" in s for s in sql)
    assert "ALTER VOLUME `ingest_studio`.`app`.`state` OWNER TO `data_admins`" in sql
    perms = [c for c in calls if c[:2] == ["serving-endpoints", "update-permissions"]]
    assert perms and perms[0][2] == "ep-123"
    assert "CAN_QUERY" in perms[0][perms[0].index("--json") + 1]


def test_new_app_is_created(project):
    result, calls = run(project, CONF.format(admin="", landing="", ai="", admins="", readers=""), {"FAKE_NO_APP": "1"})
    assert result.returncode == 0, result.stderr
    assert any(c[:2] == ["apps", "create"] for c in calls)


@pytest.mark.parametrize(
    "conf",
    [
        CONF.format(admin="", landing="", ai="", admins="", readers="").replace(
            'CATALOG="ingest_studio"', 'CATALOG="bad-name"'
        ),
        CONF.format(admin="", landing="", ai="", admins="", readers="").replace(
            'WAREHOUSE_ID="a59984df2f4473d9"', 'WAREHOUSE_ID="x; rm -rf /"'
        ),
        CONF.format(admin="", landing="ok.`bad`.x", ai="", admins="", readers=""),
        CONF.format(admin="a`b", landing="", ai="", admins="", readers=""),
        CONF.format(admin="", landing="", ai="bad endpoint", admins="", readers=""),
        CONF.format(admin="", landing="", ai="", admins="a@b.com; rm -rf /", readers=""),
        CONF.format(admin="", landing="only_catalog", ai="", admins="", readers=""),
        CONF.format(admin="", landing="", ai="", admins="", readers="a`b"),
    ],
)
def test_bad_values_stop_before_changes(project, conf):
    result, calls = run(project, conf)
    assert result.returncode != 0
    assert not statements(calls)


def _app_wheel_copies(calls):
    return [c for c in calls if c[:2] == ["fs", "cp"] and c[3].startswith(f"dbfs:{APP_PACKAGES}/")]


def test_offline_app_installs_only_checked_wheels_from_the_volume(project):
    """Option B: the workspace needs no PyPI access. The app requirements name the volume wheels with hashes."""
    result, calls = run(project, CONF.format(admin="", landing="", ai="", admins="", readers=""))
    assert result.returncode == 0, result.stderr
    pins = {}
    for line in (ROOT / "src/requirements.txt").read_text().replace("\\\n", " ").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, rest = line.split("==", 1)
            pins[name.lower().replace("_", "-")] = {h.split(":")[1] for h in rest.split()[1:]}
    lines = Path(str(project[2]) + ".requirements").read_text().splitlines()
    assert lines[0] == "--no-index"
    assert len(lines) == len(pins) + 1
    copied = {Path(c[2]).name: c for c in _app_wheel_copies(calls)}
    assert len(copied) == len(pins)
    for line in lines[1:]:
        # Only a path on each line: Databricks Apps reads each volume line as one file path.
        path = line
        assert " " not in path and "--hash" not in path
        assert path.startswith(f"{APP_PACKAGES}/") and path.endswith(".whl")
        name = Path(path).name
        digest = hashlib.sha256(Path(copied[name][2]).read_bytes()).hexdigest()
        assert digest in pins[name.split("-")[0].lower().replace("_", "-")]
        assert copied[name][3] == f"dbfs:{path}"
        assert "py3-none-any" in name or "manylinux" in name
        assert "cp311" in name or "abi3" in name or "none-any" in name
    # One app update only, with an update mask: no other setting changes (for example the compute size).
    # In the list fields it keeps the items of others. It sets the packages volume with READ VOLUME only.
    updates = app_updates(calls)
    assert len(updates) == 1
    assert updates[0]["update_mask"] == "description,user_api_scopes,resources"
    settings = updates[0]["app"]
    assert "compute_size" not in settings
    assert settings["user_api_scopes"] == ["files", "sql"]
    assert settings["description"] == "Ingest Studio: from landing folder to bronze tables"
    assert {"name": "warehouse", "sql_warehouse": {"id": "w1", "permission": "CAN_USE"}} in settings["resources"]
    packages_resources = [r for r in settings["resources"] if r["name"] == "packages"]
    assert [r["uc_securable"] for r in packages_resources] == [
        {"securable_full_name": "ingest_studio.app.packages", "securable_type": "VOLUME", "permission": "READ_VOLUME"}
    ]
    assert "service_principal_client_id" not in settings and "url" not in settings
    # Old app wheels are removed from the volume. Old job wheels stay: an old pipeline can still use them.
    deleted = [c[2] for c in calls if c[:2] == ["api", "delete"]]
    assert deleted == [f"/api/2.0/fs/files{APP_PACKAGES}/fastapi-0.100.0-py3-none-any.whl"]
    deploy = next(i for i, c in enumerate(calls) if c[:2] == ["apps", "deploy"])
    last_copy = max(i for i, c in enumerate(calls) if c[:2] == ["fs", "cp"])
    assert last_copy < deploy
    # The folder "app" in the volume is made before the first copy into it ("fs cp" does not make folders).
    mkdir = next(i for i, c in enumerate(calls) if c[:2] == ["fs", "mkdir"])
    assert calls[mkdir][2] == f"dbfs:{APP_PACKAGES}"
    assert mkdir < min(i for i, c in enumerate(calls) if c[:2] == ["fs", "cp"])
    # Old wheels are removed only after a deploy that worked, so the running app never loses its packages.
    first_delete = min(i for i, c in enumerate(calls) if c[:2] == ["api", "delete"])
    assert first_delete > deploy
    # The build folder is outside the project, so the git ignore rules of the project cannot skip files.
    sync_index, sync = next((i, c) for i, c in enumerate(calls) if c[0] == "sync")
    assert not Path(sync[1]).resolve().is_relative_to(project[0].resolve())
    assert not Path(sync[1]).exists()
    # The old app code is removed first, so no old file goes into the deploy.
    delete = next(i for i, c in enumerate(calls) if c[:2] == ["workspace", "delete"])
    assert delete < sync_index
    assert calls[delete][2] == "/Workspace/Admins/ingest-studio"
    # /Workspace/Admins is made first when it is missing (a new workspace).
    mkdirs = next(i for i, c in enumerate(calls) if c[:2] == ["workspace", "mkdirs"])
    assert calls[mkdirs][2] == "/Workspace/Admins" and mkdirs < sync_index
    assert sync[2] == calls[delete][2]
    deploy_call = next(c for c in calls if c[:2] == ["apps", "deploy"])
    assert deploy_call[deploy_call.index("--source-code-path") + 1] == calls[delete][2]


def _broken_packages(packages: Path, tmp_path: Path, change) -> Path:
    folder = tmp_path / "broken"
    shutil.copytree(packages, folder)
    change(folder)
    return folder


@pytest.mark.parametrize(
    "change",
    [
        lambda f: next(f.glob("pyarrow-*.whl")).write_bytes(b"changed package"),
        lambda f: next(f.glob("fastapi-*.whl")).unlink(),
        lambda f: (f / SETUPTOOLS).write_bytes(b"changed setuptools"),
        lambda f: (f / SETUPTOOLS).unlink(),
        lambda f: (f / WHEEL).write_bytes(b"changed sdp-meta"),
        lambda f: (f / WHEEL).unlink(),
    ],
    ids=[
        "app-wheel-changed",
        "app-wheel-missing",
        "setuptools-changed",
        "setuptools-missing",
        "sdp-meta-changed",
        "sdp-meta-missing",
    ],
)
def test_offline_bad_package_stops_the_deploy(project, tmp_path, change):
    folder = _broken_packages(project[3], tmp_path, change)
    result, calls = run(
        project, CONF.format(admin="", landing="", ai="", admins="", readers=""), {"PACKAGES_DIR": str(folder)}
    )
    assert result.returncode != 0
    assert not any(c[:2] == ["fs", "cp"] for c in calls)
    assert not any(c[:2] == ["apps", "deploy"] for c in calls)
    assert not app_updates(calls)
    assert not [s for s in statements(calls) if s.startswith("GRANT")]


def test_offline_unpinned_requirement_stops_the_deploy(project, tmp_path):
    """A line without a pinned version and hashes stops the deploy (pip refuses it first).

    The second check in scripts/packages.py has its own tests in test_packages_script.py.
    """
    copy = project[0]
    req = copy / "src/requirements.txt"
    req.write_text(req.read_text() + "extra-package>=1.0\n")
    result, calls = run(project, CONF.format(admin="", landing="", ai="", admins="", readers=""))
    assert result.returncode != 0
    assert not any(c[:2] == ["apps", "deploy"] for c in calls)
    assert not any(c[:2] == ["fs", "cp"] for c in calls)


def test_offline_missing_packages_dir_stops_before_changes(project, tmp_path):
    result, calls = run(
        project,
        CONF.format(admin="", landing="", ai="", admins="", readers=""),
        {"PACKAGES_DIR": str(tmp_path / "no-such-folder")},
    )
    assert result.returncode != 0
    assert "PACKAGES_DIR" in result.stderr
    assert not statements(calls)


def test_offline_requirements_install_in_python_311_without_pypi(project, tmp_path):
    """Install the app requirements that the script writes, as the app deploy does, with no index.

    The volume paths point to the local copies. This needs Linux x86_64 and Python 3.11, as the Apps runtime.
    """
    import platform

    python311 = shutil.which("python3.11")
    if platform.system() != "Linux" or platform.machine() != "x86_64" or not python311:
        pytest.skip("Needs Linux x86_64 with python3.11, as the Databricks Apps runtime")
    result, _ = run(project, CONF.format(admin="", landing="", ai="", admins="", readers=""))
    assert result.returncode == 0, result.stderr
    text = Path(str(project[2]) + ".requirements").read_text().replace(APP_PACKAGES, str(project[3]))
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(text)
    venv = tmp_path / "venv"
    subprocess.run([python311, "-m", "venv", str(venv)], check=True, timeout=120)  # noqa: S603
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
    install = subprocess.run(  # noqa: S603
        [str(venv / "bin/pip"), "install", "--disable-pip-version-check", "-r", str(requirements)],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env=env,
    )
    assert install.returncode == 0, install.stdout[-2000:] + install.stderr[-2000:]
    modules = "fastapi, uvicorn, pyarrow, openpyxl, defusedxml, charset_normalizer, cryptography, databricks.sdk"
    check = subprocess.run(  # noqa: S603
        [str(venv / "bin/python"), "-c", f"import {modules}"], capture_output=True, text=True, timeout=120, check=False
    )
    assert check.returncode == 0, check.stderr


def test_failed_deploy_removes_no_packages_and_no_build_folder_stays(project, tmp_path):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    result, calls = run(
        project,
        CONF.format(admin="", landing="", ai="", admins="", readers=""),
        {"FAKE_DEPLOY_FAILS": "1", "TMPDIR": str(tmp)},
    )
    assert result.returncode != 0
    assert any(c[:2] == ["apps", "deploy"] for c in calls)
    assert not any(c[:2] == ["api", "delete"] for c in calls)
    assert list(tmp.iterdir()) == []


def test_unreadable_app_settings_stop_with_a_message(project):
    result, calls = run(
        project, CONF.format(admin="", landing="", ai="", admins="", readers=""), {"FAKE_BAD_SETTINGS": "1"}
    )
    assert result.returncode != 0
    assert "cannot read the settings of app ingest-studio" in result.stderr
    assert not any(c[:2] == ["apps", "deploy"] for c in calls)
    assert not app_updates(calls)


@pytest.mark.parametrize(("env", "text"), [("FAKE_UPDATE_REFUSED", "refused"), ("FAKE_UPDATE_FAILS", "Scope files")])
def test_failed_app_update_stops_before_the_deploy(project, env, text):
    result, calls = run(project, CONF.format(admin="", landing="", ai="", admins="", readers=""), {env: "1"})
    assert result.returncode != 0
    assert "cannot update the app settings" in result.stderr and text in result.stderr
    assert not any(c[:2] == ["apps", "deploy"] for c in calls)


def test_old_app_code_delete(project):
    """The old app code is removed only when it exists. A failed delete stops the deploy."""
    conf = CONF.format(admin="", landing="", ai="", admins="", readers="")
    result, calls = run(project, conf, {"FAKE_NO_OLD_CODE": "1"})
    assert result.returncode == 0, result.stderr
    assert not any(c[:2] == ["workspace", "delete"] for c in calls)
    Path(str(project[2])).unlink()
    result, calls = run(project, conf, {"FAKE_DELETE_FAILS": "1"})
    assert result.returncode != 0
    assert "cannot remove the old app code" in result.stderr
    assert not any(c[0] == "sync" or c[:2] == ["apps", "deploy"] for c in calls)
    Path(str(project[2])).unlink()
    result, calls = run(project, conf, {"FAKE_STATUS_FAILS": "1"})
    assert result.returncode != 0
    assert "cannot check the old app code" in result.stderr
    assert not any(c[0] == "sync" or c[:2] in (["apps", "deploy"], ["workspace", "delete"]) for c in calls)


def test_second_deploy_uses_the_cache_and_skips_known_uploads(project, packages):
    """No download when the cache has all packages (hashes checked), and no upload when the volume has them."""
    copy = project[0]
    cache = copy / ".build/package-cache"
    (cache / "app").mkdir(parents=True)
    (cache / "jobs").mkdir(parents=True)
    for wheel in packages.glob("*.whl"):
        target = "jobs" if wheel.name in (WHEEL, SETUPTOOLS) else "app"
        shutil.copy(wheel, cache / target / wheel.name)
    app_only = copy.parent / "app-only"
    shutil.copytree(cache / "app", app_only)
    conf = CONF.format(admin="", landing="", ai="", admins="", readers="")
    result, calls = run(
        project, conf, {"PACKAGES_DIR": "", "FAKE_VOLUME_HAS": str(app_only), "https_proxy": "http://127.0.0.1:9"}
    )
    assert result.returncode == 0, result.stderr
    assert "Nothing to download" in result.stdout
    assert "Uploaded 0 app packages" in result.stdout
    assert not any(c[:2] == ["fs", "cp"] for c in calls)
    assert any(c[:2] == ["apps", "deploy"] for c in calls)
    # FORCE_UPLOAD=1 uploads all app packages again.
    Path(str(project[2])).unlink()
    result, calls = run(
        project,
        conf,
        {
            "PACKAGES_DIR": "",
            "FAKE_VOLUME_HAS": str(app_only),
            "FORCE_UPLOAD": "1",
            "https_proxy": "http://127.0.0.1:9",
        },
    )
    assert result.returncode == 0, result.stderr
    assert len([c for c in calls if c[:2] == ["fs", "cp"]]) == len(list(app_only.iterdir()))


def test_changed_file_in_the_cache_is_not_used(project, packages):
    """A changed cached app wheel fails the hash check: pip then gets the package again (here: no network, so stop)."""
    copy = project[0]
    cache = copy / ".build/package-cache"
    (cache / "app").mkdir(parents=True)
    for wheel in packages.glob("*.whl"):
        if wheel.name not in (WHEEL, SETUPTOOLS):
            shutil.copy(wheel, cache / "app" / wheel.name)
    next((cache / "app").glob("fastapi-*.whl")).write_bytes(b"changed")
    env = {"PACKAGES_DIR": "", "PIP_INDEX_URL": "http://127.0.0.1:9/simple", "PIP_RETRIES": "0", "PIP_TIMEOUT": "2"}
    (cache / "jobs").mkdir()
    shutil.copy(packages / WHEEL, cache / "jobs" / WHEEL)
    shutil.copy(packages / SETUPTOOLS, cache / "jobs" / SETUPTOOLS)
    result, calls = run(project, CONF.format(admin="", landing="", ai="", admins="", readers=""), env)
    assert result.returncode != 0
    assert not any(c[:2] in (["fs", "cp"], ["apps", "deploy"]) for c in calls)


@pytest.mark.parametrize("case", ["some-in-volume", "bad-listing"])
def test_upload_only_what_the_volume_needs(project, packages, case):
    """The volume has some wheels: only the others go up. A bad listing: all wheels go up (safe)."""
    copy = project[0]
    have = copy.parent / "volume-has"
    have.mkdir()
    app_wheels = sorted(w for w in packages.glob("*.whl") if w.name not in (WHEEL, SETUPTOOLS))
    for wheel in app_wheels[:10]:
        shutil.copy(wheel, have / wheel.name)
    env = {"FAKE_VOLUME_HAS": str(have)}
    if case == "bad-listing":
        env["FAKE_BAD_LISTING"] = "1"
    result, calls = run(project, CONF.format(admin="", landing="", ai="", admins="", readers=""), env)
    assert result.returncode == 0, result.stderr
    uploaded = sorted(Path(c[2]).name for c in calls if c[:2] == ["fs", "cp"])
    if case == "some-in-volume":
        assert uploaded == [w.name for w in app_wheels[10:]]
    else:
        assert uploaded == [w.name for w in app_wheels]
        assert "Traceback" not in result.stderr


def test_failed_deploy_shows_the_force_upload_hint(project):
    result, _ = run(
        project, CONF.format(admin="", landing="", ai="", admins="", readers=""), {"FAKE_DEPLOY_FAILS": "1"}
    )
    assert result.returncode != 0
    assert "FORCE_UPLOAD=1" in result.stderr


def test_no_admins_folder_and_no_admin_rights_stops_with_a_message(project):
    conf = CONF.format(admin="", landing="", ai="", admins="", readers="")
    result, calls = run(project, conf, {"FAKE_NOT_ADMIN": "1"})
    assert result.returncode != 0
    assert "cannot make the folder /Workspace/Admins" in result.stderr
    assert not any(c[0] == "sync" or c[:2] == ["apps", "deploy"] for c in calls)
