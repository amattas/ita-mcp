"""End-to-end smoke tests.

Each test invokes a CLI command via Typer's CliRunner against the in-memory
fake Matrix client (see conftest.py). The point isn't to assert specific
prices but to catch crashes, schema regressions, and missing CLI flags as
the codebase evolves.
"""

from __future__ import annotations

import json
import re

import pytest
from typer.testing import CliRunner

from itamx.cli import app

runner = CliRunner()


def test_search_text(fake_matrix):
    result = runner.invoke(app, ["search", "TLV", "SFO", "2026-05-18", "2026-05-24"])
    assert result.exit_code == 0, result.output
    assert "USD500.00" in result.output
    assert "LY" in result.output


def test_search_json(fake_matrix):
    result = runner.invoke(
        app,
        ["search", "TLV", "SFO", "2026-05-18", "2026-05-24", "--output", "json"],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert "solutions" in data
    assert data["solutions"][0]["displayTotal"] == "USD500.00"


def test_search_csv(fake_matrix):
    result = runner.invoke(
        app,
        ["search", "TLV", "SFO", "2026-05-18", "2026-05-24", "--output", "csv"],
    )
    assert result.exit_code == 0, result.output
    lines = result.output.strip().splitlines()
    assert "price,carriers" in lines[0]


def test_search_flight_filter_match(fake_matrix):
    result = runner.invoke(
        app,
        ["search", "TLV", "SFO", "2026-05-18", "2026-05-24", "--flight", "LY5,LY10"],
    )
    assert result.exit_code == 0, result.output
    assert "LY5" in result.output


def test_search_aircraft_filter_match(fake_matrix):
    # Fixture detail has a Boeing 787 segment, so substring "787" matches
    result = runner.invoke(
        app,
        ["search", "TLV", "SFO", "2026-05-18", "2026-05-24", "--aircraft", "787"],
    )
    assert result.exit_code == 0, result.output
    assert "USD500.00" in result.output


def test_search_aircraft_filter_excludes(fake_matrix):
    result = runner.invoke(
        app,
        ["search", "TLV", "SFO", "2026-05-18", "2026-05-24", "--aircraft", "A350"],
    )
    assert result.exit_code == 0
    assert "No solutions" in result.output


def test_search_flight_filter_excludes(fake_matrix):
    result = runner.invoke(
        app,
        ["search", "TLV", "SFO", "2026-05-18", "2026-05-24", "--flight", "LY999"],
    )
    assert result.exit_code == 0
    # filtered to zero — empty diagnostic should NOT crash
    assert "No solutions" in result.output or "filter" in result.output.lower()


def test_search_max_duration(fake_matrix):
    # Fixture has ~32h total duration; --max-duration 10 hours filters it out.
    result = runner.invoke(
        app,
        ["search", "TLV", "SFO", "2026-05-18", "2026-05-24", "--max-duration", "10"],
    )
    assert result.exit_code == 0
    assert "No solutions" in result.output


def test_show_text(fake_matrix):
    result = runner.invoke(
        app,
        ["show", "TLV", "SFO", "2026-05-18", "2026-05-24", "--rank", "1"],
    )
    assert result.exit_code == 0, result.output
    # Rich may hard-wrap "Boeing 787" across lines; check loosely.
    assert "Boeing" in result.output
    assert "LY 5" in result.output


def test_show_list(fake_matrix):
    result = runner.invoke(
        app,
        ["show", "TLV", "SFO", "2026-05-18", "2026-05-24", "--list"],
    )
    assert result.exit_code == 0, result.output
    assert "Rank" in result.output


def test_show_json(fake_matrix):
    result = runner.invoke(
        app,
        [
            "show",
            "TLV",
            "SFO",
            "2026-05-18",
            "2026-05-24",
            "--rank",
            "1",
            "--output",
            "json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["displayTotal"] == "USD500.00"
    assert len(data["slices"]) == 2


def test_lookup(fake_matrix):
    result = runner.invoke(app, ["lookup", "Tel"])
    assert result.exit_code == 0, result.output
    assert "TLV" in result.output


def test_lookup_json(fake_matrix):
    result = runner.invoke(app, ["lookup", "Tel", "--output", "json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data[0]["code"] == "TLV"


def test_airlines_search():
    """No fake_matrix needed — bundled JSON file."""
    result = runner.invoke(app, ["airlines", "Air France"])
    assert result.exit_code == 0, result.output
    assert "AF" in result.output


def test_airlines_csv():
    result = runner.invoke(app, ["airlines", "lufthansa", "--output", "csv"])
    assert result.exit_code == 0, result.output
    assert "LH" in result.output


def test_flex_text(fake_matrix):
    result = runner.invoke(
        app,
        ["flex", "TLV", "SFO", "2026-05-01", "2026-05-08", "--duration", "6"],
    )
    assert result.exit_code == 0, result.output


def test_flex_reports_a_failed_date_whose_error_has_no_message(monkeypatch):
    from itamx.client import MatrixClient

    def failing_post(self, body, path):
        raise RuntimeError()  # str() of this exception is ""

    monkeypatch.setattr(MatrixClient, "_post_batch", failing_post)
    result = runner.invoke(
        app,
        ["flex", "TLV", "SFO", "2026-05-01", "2026-05-01", "--output", "json"],
    )
    assert result.exit_code == 0, result.output
    # A failed date shows its error where the carriers go, like a failure with a
    # message; with no message, the exception type. A no-fare date has carriers null.
    rows = json.loads(result.output[result.output.index("[") :])
    assert [(r["price"], r["carriers"]) for r in rows] == [(None, "RuntimeError")]


def test_flex_json(fake_matrix):
    result = runner.invoke(
        app,
        [
            "flex",
            "TLV",
            "SFO",
            "2026-05-01",
            "2026-05-08",
            "--duration",
            "6",
            "--output",
            "json",
        ],
    )
    assert result.exit_code == 0, result.output
    # CliRunner mixes stderr into stdout; the progress line is on stderr.
    # Strip non-JSON prefix before parsing.
    text = result.output
    json_start = text.find("[")
    assert json_start != -1, text
    data = json.loads(text[json_start:])
    assert isinstance(data, list)


def test_multi(fake_matrix):
    result = runner.invoke(
        app,
        [
            "multi",
            "--leg",
            "TLV:LHR:2026-08-05",
            "--leg",
            "LHR:CDG:2026-08-10",
            "--leg",
            "CDG:TLV:2026-08-15",
        ],
    )
    assert result.exit_code == 0, result.output


SEARCH = ["search", "TLV", "SFO", "2026-05-18", "2026-05-24"]
MULTI = ["multi", "--leg", "TLV:LHR:2026-08-05"]


@pytest.mark.parametrize(
    ("args", "exit_code", "message"),
    [
        # Comma-separated letters, any case, with padding and empty items, still work.
        ([*SEARCH, "--rbd", "s, M,,h"], 0, "USD500.00"),
        ([*SEARCH, "--rbd", "Y f bc=X"], 2, "booking code"),
        ([*SEARCH, "--rbd", "Y;Z"], 2, "booking code"),
        ([*SEARCH, "--out-routing", "UA+\nX"], 2, "--out-routing"),
        ([*SEARCH, "--ret-routing", "UA+ " * 51], 2, "--ret-routing"),
        ([*SEARCH, "--infants-lap", "2"], 2, "lap infants"),
        ([*MULTI, "--leg", "LHR:CDG:2026-08-04"], 2, "leg 2"),
    ],
    ids=[
        "rbd-list",
        "rbd-command",
        "rbd-separator",
        "out-routing-newline",
        "ret-routing-too-long",
        "lap-infants",
        "multi-backwards",
    ],
)
def test_cli_input_validation(fake_matrix, args, exit_code, message):
    result = runner.invoke(app, args)
    assert result.exit_code == exit_code, result.output
    # Typer renders errors in a wrapped, possibly coloured box.
    plain = re.sub(r"[\s│]+", " ", re.sub(r"\x1b\[[0-9;]*m", "", result.output))
    assert message in plain


def test_cache_stats(fake_matrix, monkeypatch):
    monkeypatch.delenv("ITAMX_NO_CACHE", raising=False)
    result = runner.invoke(app, ["cache", "stats"])
    assert result.exit_code == 0, result.output
    assert "Cache entries:" in result.output


def test_cache_clear(fake_matrix, monkeypatch):
    monkeypatch.delenv("ITAMX_NO_CACHE", raising=False)
    result = runner.invoke(app, ["cache", "clear"])
    assert result.exit_code == 0, result.output


def test_mcp_config():
    result = runner.invoke(app, ["mcp-config"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert "mcpServers" in data


def test_watch_once_no_command():
    result = runner.invoke(app, ["watch", "--once", "--"])
    # missing wrapped command
    assert result.exit_code == 2


# ---------- Library API ----------


def test_airlines_resolve():
    from itamx.airlines import resolve

    assert resolve("LY") == "LY"
    assert resolve("Air France") == "AF"
    assert resolve("klm") == "KL"
    assert resolve("nonexistentairline") is None


def test_fleet_hint_ly():
    from itamx import fleet_hints

    assert (
        fleet_hints.hint_for("LY", "Boeing 787-9", has_w=True, has_j=True) is not None
    )
    assert "V.1" in fleet_hints.hint_for("LY", "Boeing 787-9", has_w=True, has_j=True)
    assert "V.2" in fleet_hints.hint_for("LY", "Boeing 787-9", has_w=False, has_j=True)
    assert fleet_hints.hint_for("LY", "Boeing 787-9", has_w=False, has_j=False) is None


def test_fleet_hint_unknown_carrier():
    from itamx import fleet_hints

    assert fleet_hints.hint_for("XX", "Boeing 787", has_w=True, has_j=True) is None


def test_cache_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ITAMX_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("ITAMX_NO_CACHE", raising=False)
    from itamx import cache

    payload = {"some": "request", "n": 1}
    response = {"some": "response"}
    assert cache.get(payload) is None
    cache.put(payload, response)
    assert cache.get(payload) == response


MATRIX_ERROR = {
    "error": {
        "message": 'Input error for "solutionList": cannot sort by price.',
        "type": "input",
    },
    "id": "errReq",
}


@pytest.mark.parametrize(
    ("tool", "failing_path", "cached_entries"),
    [
        ("flight_search", "/v1/search", 0),
        ("flight_detail", "/v1/summarize", 1),  # the successful search is cached
        ("date_search", "/v1/search", 0),
        ("location_lookup", "locationTypes", 0),
        # An error payload already on disk from before error payloads were rejected.
        ("cached_flight_search", None, 1),
    ],
)
def test_matrix_error_payload_is_reported_and_not_cached(
    fake_matrix, monkeypatch, tool, failing_path, cached_entries
):
    from itamx import cache, core
    from itamx.client import MatrixClient

    monkeypatch.delenv("ITAMX_NO_CACHE", raising=False)
    original_post = MatrixClient._post_batch
    original_get = MatrixClient._get_batch

    def post(self, body, path):
        if path == failing_path:
            return MATRIX_ERROR
        return original_post(self, body, path)

    def get(self, path):
        if failing_path and failing_path in path:
            return MATRIX_ERROR
        return original_get(self, path)

    monkeypatch.setattr(MatrixClient, "_post_batch", post)
    monkeypatch.setattr(MatrixClient, "_get_batch", get)

    common = {"source": "TLV", "destination": "SFO"}
    if tool == "cached_flight_search":
        params = core.FlightSearchParams(**common, depart_date="2026-05-18")
        assert core.execute_flight_search(params)["success"] is True
        (entry,) = cache._cache_dir().glob("*.json")
        doc = json.loads(entry.read_text())
        doc["response"] = MATRIX_ERROR
        entry.write_text(json.dumps(doc))
        result = core.execute_flight_search(params)
    elif tool == "location_lookup":
        result = core.execute_location_lookup(core.LookupParams(query="Tel Aviv"))
    elif tool == "flight_search":
        result = core.execute_flight_search(
            core.FlightSearchParams(**common, depart_date="2026-05-18")
        )
    elif tool == "flight_detail":
        result = core.execute_flight_detail(
            core.FlightDetailParams(**common, depart_date="2026-05-18")
        )
    else:
        result = core.execute_date_search(
            core.DateSearchParams(
                **common, start_date="2026-05-18", end_date="2026-05-19"
            )
        )

    assert result["success"] is False
    assert "cannot sort by price" in result["error"]
    assert cache.stats()["entries"] == cached_entries


def test_client_normalize_cabin():
    from itamx.client import _normalize_cabin

    assert _normalize_cabin("PREMIUM_COACH") == "PREMIUM-COACH"
    assert _normalize_cabin("PREMIUM_ECONOMY") == "PREMIUM-COACH"
    assert _normalize_cabin("BUSINESS") == "BUSINESS"
    assert _normalize_cabin("COACH") == "COACH"


def test_keyfetch_env_var(monkeypatch):
    from itamx import keyfetch

    monkeypatch.setenv("ITAMX_API_KEY", "AIzaABCDEFGHIJKLMNOPQRSTUVWXYZ012345678")
    keyfetch.reset_cache()
    assert keyfetch.get_api_key() == "AIzaABCDEFGHIJKLMNOPQRSTUVWXYZ012345678"


def test_keyfetch_rejects_malformed(monkeypatch):
    from itamx import keyfetch

    monkeypatch.setenv("ITAMX_API_KEY", "not-a-real-key")
    keyfetch.reset_cache()
    live_fetches: list[None] = []

    def offline_fetch() -> None:
        live_fetches.append(None)

    # Never contact matrix.itasoftware.com from a test: the live fetch is stubbed
    # to fail, as it would offline.
    monkeypatch.setattr(keyfetch, "_fetch_live", offline_fetch)
    # Falls through env (rejected as malformed) → cache (empty) → live (offline)
    # → the bundled fallback key.
    assert keyfetch.get_api_key() == keyfetch._FALLBACK
    assert live_fetches == [None]
