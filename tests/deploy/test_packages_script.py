"""The package checks of the deploy script (scripts/packages.py), without PyPI (spec/07-tests.md R80 to R85)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("deploy_packages", ROOT / "scripts/packages.py")
packages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(packages)

VOLUME = "/Volumes/c/app/packages/app"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def folder(tmp_path):
    """Two app wheels and the pinned requirements for them."""
    wheels = tmp_path / "app"
    wheels.mkdir()
    (wheels / "alpha_pkg-1.0-py3-none-any.whl").write_bytes(b"alpha")
    (wheels / "beta-2.1.0-cp311-cp311-manylinux2014_x86_64.whl").write_bytes(b"beta")
    text = (
        f"alpha-pkg==1.0 \\\n    --hash=sha256:{digest(b'alpha')} \\\n    --hash=sha256:{'0' * 64}\n"
        f"    # via beta\nbeta==2.1.0 \\\n    --hash=sha256:{digest(b'beta')}\n"
    )
    return wheels, text


def test_app_requirements_names_volume_wheels_with_hashes(folder):
    wheels, text = folder
    out = packages.app_requirements(text, str(wheels), VOLUME).splitlines()
    assert out == [
        "--no-index",
        f"{VOLUME}/alpha_pkg-1.0-py3-none-any.whl",
        f"{VOLUME}/beta-2.1.0-cp311-cp311-manylinux2014_x86_64.whl",
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda w: (w / "gamma-1.0-py3-none-any.whl").write_bytes(b"x"), "does not match"),
        (lambda w: (w / "beta-2.1.0-py3-none-any.whl").write_bytes(b"beta"), "does not match"),
        (lambda w: (w / "alpha_pkg-1.0-py3-none-any.whl").write_bytes(b"changed"), "hash"),
        (lambda w: (w / "beta-2.1.0-cp311-cp311-manylinux2014_x86_64.whl").unlink(), "missing"),
        (lambda w: (w / "notes.txt").write_text("x"), "Unexpected file"),
        (
            lambda w: (
                (w / "beta-2.1.0-cp311-cp311-manylinux2014_x86_64.whl").unlink(),
                (w / "beta-2.2.0-py3-none-any.whl").write_bytes(b"beta"),
            ),
            "does not match",
        ),
    ],
    ids=["extra-wheel", "two-files-one-project", "changed", "missing", "other-file", "other-version"],
)
def test_app_requirements_refuses_bad_folders(folder, change, message):
    wheels, text = folder
    change(wheels)
    with pytest.raises(packages.PackageError, match=message):
        packages.app_requirements(text, str(wheels), VOLUME)


@pytest.mark.parametrize(
    "text",
    [
        "alpha-pkg>=1.0\n",
        "alpha-pkg==1.0\n",
        f"alpha-pkg==1.0 --hash=md5:{'a' * 32}\n",
        f"alpha-pkg==1.0 --hash=sha256:{digest(b'alpha')}\nalpha_pkg==1.0 --hash=sha256:{digest(b'alpha')}\n",
        "# only a comment\n",
        f"-e git+https://example.com/x.git --hash=sha256:{'a' * 64}\n",
    ],
    ids=["unpinned", "no-hash", "md5", "two-times", "empty", "editable"],
)
def test_read_pins_refuses_unpinned_lines(text):
    with pytest.raises(packages.PackageError):
        packages.read_pins(text)


def test_app_update_changes_only_its_own_fields():
    """R84: the update mask names only description, scopes and resources. List fields keep the items of others."""
    app = {
        "name": "ingest-studio",
        "url": "https://x",
        "service_principal_client_id": "sp",
        "description": "old",
        "compute_size": "MEDIUM",
        "budget_policy_id": "bp-1",
        "user_api_scopes": ["sql", "files"],
        "resources": [
            {"name": "warehouse", "sql_warehouse": {"id": "w1", "permission": "CAN_USE"}},
            {"name": "packages", "uc_securable": {"securable_full_name": "x.y.z", "permission": "WRITE_VOLUME"}},
        ],
    }
    body = packages.app_update(app, "Ingest Studio", "c.app.packages")
    assert body["update_mask"] == "description,user_api_scopes,resources"
    settings = body["app"]
    assert set(settings) == {"name", "description", "user_api_scopes", "resources"}
    assert settings["user_api_scopes"] == ["files", "sql"]
    assert settings["description"] == "Ingest Studio"
    assert settings["resources"] == [
        {"name": "warehouse", "sql_warehouse": {"id": "w1", "permission": "CAN_USE"}},
        {
            "name": "packages",
            "description": "Checked Python packages",
            "uc_securable": {
                "securable_full_name": "c.app.packages",
                "securable_type": "VOLUME",
                "permission": "READ_VOLUME",
            },
        },
    ]


def test_app_update_for_a_new_app():
    body = packages.app_update({"name": "ingest-studio"}, "Ingest Studio", "c.app.packages")
    assert body["app"]["user_api_scopes"] == ["files"]
    assert [r["name"] for r in body["app"]["resources"]] == ["packages"]


def test_app_update_fields_are_fields_of_the_apps_api():
    """Each masked field must be a field of the App object, so the API accepts the body."""
    from databricks.sdk.service.apps import App

    body = packages.app_update({"name": "ingest-studio"}, "Ingest Studio", "c.app.packages")
    assert set(body["update_mask"].split(",")) <= set(App.__dataclass_fields__)
    App.from_dict(body["app"])


@pytest.mark.parametrize(
    ("status", "text"),
    [
        ({"status": {"state": "SUCCEEDED", "message": "ok"}}, "SUCCEEDED ok"),
        ({"status": {"state": "FAILED", "message": "no scope"}}, "FAILED no scope"),
        ({"status": {"state": "IN_PROGRESS"}}, "IN_PROGRESS"),
        ({}, "UNKNOWN"),
    ],
)
def test_update_state(status, text):
    assert packages.update_state(status) == text


def test_stale_wheels_lists_only_old_wheel_files():
    listing = {
        "contents": [
            {"name": "keep-1.0-py3-none-any.whl", "is_directory": False},
            {"name": "old-1.0-py3-none-any.whl", "is_directory": False},
            {"name": "app", "is_directory": True},
            {"name": "notes.txt", "is_directory": False},
            {"name": "../evil.whl", "is_directory": False},
        ]
    }
    assert packages.stale_wheels(listing, {"keep-1.0-py3-none-any.whl"}) == ["old-1.0-py3-none-any.whl"]
    assert packages.stale_wheels({}, set()) == []


def test_get_wheel_from_local_folder_checks_the_hash(tmp_path):
    local = tmp_path / "local"
    local.mkdir()
    (local / "x-1.0-py3-none-any.whl").write_bytes(b"x")
    target = tmp_path / "out.whl"
    packages.get_wheel("x", "1.0", "x-1.0-py3-none-any.whl", digest(b"x"), str(target), str(local))
    assert target.read_bytes() == b"x"
    with pytest.raises(packages.PackageError, match="hash"):
        packages.get_wheel("x", "1.0", "x-1.0-py3-none-any.whl", digest(b"y"), str(tmp_path / "o2"), str(local))
    with pytest.raises(packages.PackageError, match="not in PACKAGES_DIR"):
        packages.get_wheel("x", "1.0", "y-1.0-py3-none-any.whl", digest(b"x"), str(tmp_path / "o3"), str(local))
    with pytest.raises(packages.PackageError, match="Not a wheel"):
        packages.get_wheel("x", "1.0", "../x.whl", digest(b"x"), str(tmp_path / "o4"), str(local))
    assert not (tmp_path / "o2").exists()


def test_command_line_exit_codes(tmp_path, folder):
    wheels, text = folder
    source = tmp_path / "requirements.txt"
    source.write_text(text)
    target = tmp_path / "out.txt"
    script = str(ROOT / "scripts/packages.py")
    ok = subprocess.run(  # noqa: S603
        [sys.executable, script, "app-requirements", str(source), str(wheels), VOLUME, str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    assert target.read_text().startswith("--no-index\n")
    (wheels / "gamma-1.0-py3-none-any.whl").write_bytes(b"x")
    bad = subprocess.run(  # noqa: S603
        [sys.executable, script, "app-requirements", str(source), str(wheels), VOLUME, str(tmp_path / "o.txt")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 1 and "Error:" in bad.stderr
    assert not (tmp_path / "o.txt").exists()
    usage = subprocess.run([sys.executable, script, "nothing"], capture_output=True, text=True, check=False)  # noqa: S603
    assert usage.returncode == 2
    body = subprocess.run(  # noqa: S603
        [sys.executable, script, "app-update", "Ingest Studio", "c.app.packages"],
        input=json.dumps({"name": "ingest-studio", "compute_size": "MEDIUM"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert "compute_size" not in json.loads(body.stdout)["app"]


def test_to_upload_skips_wheels_with_the_same_name_and_size(tmp_path):
    folder = tmp_path / "app"
    folder.mkdir()
    (folder / "a-1.0-py3-none-any.whl").write_bytes(b"aaaa")
    (folder / "b-1.0-py3-none-any.whl").write_bytes(b"bbbb")
    (folder / "c-1.0-py3-none-any.whl").write_bytes(b"cccc")
    listing = {
        "contents": [
            {"name": "a-1.0-py3-none-any.whl", "file_size": 4},
            {"name": "b-1.0-py3-none-any.whl", "file_size": 3},
            {"name": "c-1.0-py3-none-any.whl", "is_directory": True},
        ]
    }
    assert packages.to_upload(listing, str(folder)) == ["b-1.0-py3-none-any.whl", "c-1.0-py3-none-any.whl"]
    assert len(packages.to_upload({}, str(folder))) == 3
    as_text = {"contents": [{"name": "a-1.0-py3-none-any.whl", "file_size": "4"}, {"name": "b-1.0-py3-none-any.whl"}]}
    assert packages.to_upload(as_text, str(folder)) == ["b-1.0-py3-none-any.whl", "c-1.0-py3-none-any.whl"]


def test_get_wheel_uses_the_cache_only_with_the_right_hash(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "x-1.0-py3-none-any.whl").write_bytes(b"x")

    def no_network(*args, **kwargs):
        raise OSError("no network in this test")

    monkeypatch.setattr(packages.urllib.request, "urlopen", no_network)
    target = tmp_path / "out.whl"
    packages.get_wheel("x", "1.0", "x-1.0-py3-none-any.whl", digest(b"x"), str(target), "", str(cache))
    assert target.read_bytes() == b"x"
    (cache / "x-1.0-py3-none-any.whl").write_bytes(b"changed")
    with pytest.raises(OSError):
        packages.get_wheel("x", "1.0", "x-1.0-py3-none-any.whl", digest(b"x"), str(tmp_path / "o2"), "", str(cache))
    assert not (tmp_path / "o2").exists()
