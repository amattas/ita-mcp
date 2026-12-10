"""Single source of truth for the version: ``[project] version`` in pyproject.toml.

Reads installed package metadata when the distribution is installed; otherwise
falls back to the repository's pyproject.toml (a source checkout on sys.path), and
to "0.0.0" when that file is missing, unreadable or belongs to another project.
"""

import tomllib
from importlib import metadata
from pathlib import Path

DIST_NAME = "itamx"
UNKNOWN_VERSION = "0.0.0"
# src/itamx/_version.py -> the repository root of a source checkout.
PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _version_from_pyproject(path: Path) -> str:
    try:
        with path.open("rb") as f:
            project = tomllib.load(f).get("project", {})
    except (OSError, tomllib.TOMLDecodeError):
        return UNKNOWN_VERSION
    if project.get("name") != DIST_NAME or not isinstance(project.get("version"), str):
        return UNKNOWN_VERSION
    version: str = project["version"]
    return version


def get_version() -> str:
    try:
        return metadata.version(DIST_NAME)
    except metadata.PackageNotFoundError:
        return _version_from_pyproject(PYPROJECT)


__version__ = get_version()
