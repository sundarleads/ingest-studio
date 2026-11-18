"""The job packages: the wheels that the onboarding job and the pipeline install (spec/06-deploy-security.md).

The deploy script checks these wheels and puts them with the app code in the folder "wheels".
The app checks the hashes again before each use, and puts the wheels in its own workspace folder.
Only the app service principal and workspace admins can change that folder. A catalog owner cannot.
So nobody else can change the code that the jobs run as the app service principal, and no job needs PyPI.

Keep these constants the same as the constants in scripts/deploy.sh (a test checks this).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

# setuptools first: sdp-meta needs it. sdp-meta also needs databricks-sdk and PyYAML; all compute has them.
SDP_META_WHEEL = "databricks_labs_sdp_meta-0.1.0-py3-none-any.whl"
JOB_WHEELS: dict[str, str] = {
    "setuptools-80.9.0-py3-none-any.whl": "062d34222ad13e0cc312a4c02d73f059e86a4acbfbdea8f8f76b28c99f306922",
    SDP_META_WHEEL: "0a931e08033a795bcd7137333cea9582ffc7d4a26989b35f64b3fc662867780c",
}
# The folder "wheels" next to app.py in the deployed app code.
DEFAULT_WHEEL_DIR = Path(__file__).resolve().parents[2] / "wheels"


class PackageError(Exception):
    """A job package is missing or changed."""


def read_checked(folder: Path, name: str) -> bytes:
    """Read one job wheel from the app code and check its SHA-256 hash."""
    expected = JOB_WHEELS[name]
    try:
        data = (folder / name).read_bytes()
    except OSError as error:
        raise PackageError(f"The job package {name} is missing. Run the deploy script again.") from error
    if hashlib.sha256(data).hexdigest() != expected:
        raise PackageError(f"The job package {name} is changed. Run the deploy script again.")
    return data
