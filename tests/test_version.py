import tomllib
from importlib import metadata
from pathlib import Path

import pytest

from src import _version

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
DECLARED = tomllib.loads(PYPROJECT.read_text())["project"]["version"]


@pytest.mark.parametrize(
    ("installed_version", "pyproject_text", "expected"),
    [
        ("9.9.9", None, "9.9.9"),
        (None, None, DECLARED),  # the repository's own pyproject.toml
        (None, '[project]\nname = "ita-mcp"\nversion = "1.2.3"\n', "1.2.3"),
        (None, '[project]\nname = "other"\nversion = "1.2.3"\n', "0.0.0"),
        (None, "not = [toml", "0.0.0"),
        (None, "", "0.0.0"),  # no pyproject.toml at all
    ],
    ids=["metadata", "repo", "own", "foreign", "malformed", "missing"],
)
def test_get_version_prefers_metadata_then_own_pyproject(
    monkeypatch, tmp_path, installed_version, pyproject_text, expected
):
    def fake_version(name):
        assert name == "ita-mcp"
        if installed_version is None:
            raise metadata.PackageNotFoundError(name)
        return installed_version

    monkeypatch.setattr(_version.metadata, "version", fake_version)
    if pyproject_text is not None:
        candidate = tmp_path / "pyproject.toml"
        if pyproject_text:
            candidate.write_text(pyproject_text)
        monkeypatch.setattr(_version, "PYPROJECT", candidate)
    assert _version.get_version() == expected
