"""Regressions for catalog repair and overlapping writers, using real processes."""

import json
import multiprocessing
from pathlib import Path
from unittest.mock import patch

import pytest

from src import engine_catalog
from src.engine_input_rules import get_search_input_spec
from src.mcp_components.resources import get_engine_schema
from tests.catalog_support import PARAMETERS, PROPS, snapshot


@pytest.mark.parametrize("engine", ["google", "extract"])
def test_generated_catalog_advertises_only_supported_output_formats(engine):
    payload = {
        **PARAMETERS,
        "serpapi_parameters": {
            "parameters": {
                "output": {
                    "type": "select",
                    "options": ["json", "html", "md"],
                    "html": "Return JSON, raw HTML, or Markdown.",
                }
            }
        },
    }
    schemas = engine_catalog.build_schemas(
        {"parameters": {**PROPS["parameters"], engine: payload}}
    )
    schema = json.loads(schemas[f"{engine}.json"])
    output = schema["common_params"]["output"]
    assert output["options"] == ["json", "md"]
    assert "html" not in output["description"].lower()
    assert "optimized for LLMs and AI agents" in output["description"]


def _publish(directory, monkeypatch, **payloads):
    """Build schemas from Playground payloads and serve them from directory."""
    directory.mkdir()
    schemas = engine_catalog.build_schemas(
        {"parameters": {**PROPS["parameters"], **payloads}}
    )
    for name, content in schemas.items():
        (directory / name).write_bytes(content)
    monkeypatch.setattr(engine_catalog, "ENGINES_DIR", directory)


def test_engine_resources_show_playground_defaults(tmp_path, monkeypatch):
    language = {
        "name": "Language",
        "type": "select",
        "options": [["en", "English"], ["fr", "French"]],
        "default": "en",
        "html": "Language code.",
    }
    no_cache = {
        "name": "Disable caching",
        "type": "checkbox",
        "non_default_value": "true",
        "default": "false",
        "html": "Fetch fresh results.",
    }
    _publish(
        tmp_path / "engines",
        monkeypatch,
        fixture_engine={
            **PARAMETERS,
            "localization": {"parameters": {"hl": language}},
            "serpapi_parameters": {"parameters": {"no_cache": no_cache}},
        },
    )
    schema = json.loads(get_engine_schema("fixture_engine").contents[0].content)
    assert schema["params"]["hl"] == {
        "type": "select",
        "options": ["en", "fr"],
        "default": "en",
        "description": "Language code.",
        "group": "localization",
    }
    assert schema["common_params"]["no_cache"] == {
        "type": "checkbox",
        "default": "false",
        "description": "Fetch fresh results.",
        "group": "serpapi_parameters",
    }


def test_engine_schemas_require_engine_without_a_default(tmp_path, monkeypatch):
    # The Playground says engine defaults to google, but the MCP tools use google_light.
    engine = {
        "name": "Search engine",
        "html": (
            "Set parameter to <code>google</code> (default) "
            "to use the Google API engine."
        ),
        "required": False,
        "default": "google",
    }
    _publish(
        tmp_path / "engines",
        monkeypatch,
        google={**PARAMETERS, "serpapi_parameters": {"parameters": {"engine": engine}}},
    )
    schema = json.loads(get_engine_schema("google").contents[0].content)
    assert schema["common_params"]["engine"] == {
        "required": True,
        "description": "Set parameter to `google` to use the Google API engine.",
        "group": "serpapi_parameters",
    }


def test_catalog_leaves_out_discontinued_trending_now_parameters(tmp_path, monkeypatch):
    # The Playground still lists the Daily and Realtime trends parameters. SerpApi
    # rejects frequency with HTTP 400 and ignores date, cat and next_page_token.
    def old(**metadata):
        return {"deprecated": True, "html": "Old version.", **metadata}

    _publish(
        tmp_path / "engines",
        monkeypatch,
        google_trends_trending_now={
            "search_query": {
                "parameters": {
                    "geo": {"type": "select", "default": "US", "html": "Location."}
                }
            },
            "advanced_parameters": {
                "parameters": {"hours": {"default": "24", "html": "Past hours."}}
            },
            "old_version_parameters": {
                "name": "Old version parameters",
                "hidden": True,
                "parameters": {
                    "frequency": old(
                        type="select",
                        options=[["daily", "Daily"], ["realtime", "Realtime"]],
                        required=True,
                    ),
                    "date": old(),
                    "cat": old(type="select", options=[["all", "All categories"]]),
                    "next_page_token": old(),
                },
            },
        },
        # The Playground also marks Google Maps' data deprecated, but the Maps
        # input rule still reads it, so only the old-version group is dropped.
        google_maps={
            "advanced_google_maps_parameters": {
                "parameters": {"data": {"deprecated": True, "html": "Data."}}
            }
        },
    )
    trends = get_engine_schema("google_trends_trending_now").contents[0].content
    assert list(json.loads(trends)["params"]) == ["geo", "hours"]
    maps = json.loads(get_engine_schema("google_maps").contents[0].content)
    assert list(maps["params"]) == ["data"]
    # With frequency gone from the catalog, search has nothing to ask for.
    assert get_search_input_spec({"engine": "google_trends_trending_now"}).fields == {}


# Google Maps' type is optional in the Playground; marking it required must not matter.
@pytest.mark.parametrize(
    "flags", [{}, {"required": True}], ids=["optional", "required"]
)
def test_playground_defaults_do_not_change_what_search_asks_for(
    tmp_path, monkeypatch, flags
):
    search_type = {
        "type": "select",
        "options": ["search", "place"],
        "default": "search",
        "html": "Search type.",
        **flags,
    }
    _publish(
        tmp_path / "engines",
        monkeypatch,
        google_maps={"search_type": {"parameters": {"type": search_type}}},
        fixture_engine={
            "search_query": {
                "parameters": {
                    "q": {"required": True, "html": "Query"},
                    "num": {"required": True, "default": "10", "html": "Results"},
                }
            }
        },
    )
    # The Google Maps rule asks for a blank type; no default cancels a rule.
    maps = {"engine": "google_maps", "type": ""}
    assert get_search_input_spec(maps).missing_fields(maps) == ["type"]
    # A Playground default still releases the Playground's own required flag.
    assert list(get_search_input_spec({"engine": "fixture_engine"}).fields) == ["q"]


def _start(engines, entered, release, fetched, publisher):
    from filelock import FileLock

    engine_catalog.ENGINES_DIR = engines
    parameters = {
        **PROPS["parameters"],
        ("first_only" if publisher else "second_only"): PARAMETERS,
    }

    def fetch(url):
        fetched.set()
        return {"parameters": parameters}

    engine_catalog.fetch_props = fetch
    replace, acquire = Path.replace, FileLock.acquire

    def publish(source, target):
        result = replace(source, target)
        if publisher and not entered.is_set():
            entered.set()
            assert release.wait(30), "Publisher was not released"
        return result

    def lock(self, *args, **kwargs):
        if not publisher:
            entered.set()
        return acquire(self, *args, **kwargs)

    with (
        patch.object(Path, "replace", publish),
        patch.object(FileLock, "acquire", lock),
    ):
        engine_catalog.ensure_engines()


@pytest.mark.parametrize("initial", ["missing", "damaged"])
@pytest.mark.parametrize("ending", ["complete", "killed"])
def test_overlapping_starters_wait_for_publication_and_recover_a_killed_writer(
    tmp_path, monkeypatch, initial, ending
):
    engines = tmp_path / "engines"
    monkeypatch.setattr(engine_catalog, "ENGINES_DIR", engines)
    monkeypatch.setattr(engine_catalog, "fetch_props", lambda url: PROPS)
    if initial == "damaged":
        engine_catalog.ensure_engines()
        (engines / "google.json").write_text("old checkout")

    context = multiprocessing.get_context("spawn")
    entered, waiting, release, first_fetch, second_fetch = [
        context.Event() for _ in range(5)
    ]
    first = context.Process(
        target=_start, args=(engines, entered, release, first_fetch, True)
    )
    second = context.Process(
        target=_start, args=(engines, waiting, release, second_fetch, False)
    )
    first.start()
    try:
        assert entered.wait(20), "First writer did not publish a file"
        assert engine_catalog.catalog_generated_at(engines) is None
        second.start()
        assert waiting.wait(20), "Second starter did not try to acquire the writer lock"
        if ending == "killed":
            first.kill()
        else:
            release.set()
        first.join(20)
        second.join(20)
        assert second.exitcode == 0
        if ending == "complete":
            assert first.exitcode == 0
        assert second_fetch.is_set() == (ending == "killed")
        expected = {
            **PROPS["parameters"],
            ("first_only" if ending == "complete" else "second_only"): PARAMETERS,
        }
        assert {
            p.name: p.read_bytes() for p in engines.glob("*.json")
        } == engine_catalog.build_schemas({"parameters": expected})
        assert engine_catalog.catalog_generated_at(engines) is not None
        before = snapshot(engines)
        monkeypatch.setattr(
            engine_catalog,
            "fetch_props",
            lambda url: pytest.fail("Complete catalog must work offline"),
        )
        engine_catalog.ensure_engines()
        assert snapshot(engines) == before
    finally:
        for process in (first, second):
            if process.pid is not None:
                if process.is_alive():
                    process.kill()
                process.join(5)
            process.close()


@pytest.mark.parametrize(
    "damage", ["checkout-deletions", "checkout-overwrites", "leftovers-only", "legacy"]
)
def test_startup_repairs_catalog_damage_and_then_reuses_it_offline(
    tmp_path, monkeypatch, damage
):
    engines = tmp_path / "engines"
    monkeypatch.setattr(engine_catalog, "ENGINES_DIR", engines)
    monkeypatch.setattr(engine_catalog, "fetch_props", lambda url: PROPS)
    engine_catalog.ensure_engines()
    expected = {p.name: p.read_bytes() for p in engines.glob("*.json")}
    if damage == "checkout-deletions":
        for path in sorted(engines.glob("*.json"))[:80]:
            path.unlink()
    elif damage == "checkout-overwrites":
        (engines / "google.json").write_text('{"engine":"google","params":{}}')
    elif damage == "leftovers-only":
        for path in engines.glob("*.json"):
            path.unlink()
        (engines / ".DS_Store").write_bytes(b"fixture")
        (engines / ".generated-at").write_text("2026-10-30T00:00:00+00:00")
    else:
        (engines / ".catalog").unlink()
    calls = []
    monkeypatch.setattr(
        engine_catalog, "fetch_props", lambda url: calls.append(url) or PROPS
    )
    engine_catalog.ensure_engines()
    assert len(calls) == 1
    assert {p.name: p.read_bytes() for p in engines.glob("*.json")} == expected
    assert engine_catalog.catalog_generated_at(engines) is not None
    before = snapshot(engines)
    monkeypatch.setattr(
        engine_catalog, "fetch_props", lambda url: pytest.fail("Unexpected fetch")
    )
    engine_catalog.ensure_engines()
    assert snapshot(engines) == before


def test_failed_publication_is_not_accepted_and_can_be_retried(tmp_path, monkeypatch):
    engines = tmp_path / "engines"
    monkeypatch.setattr(engine_catalog, "ENGINES_DIR", engines)
    monkeypatch.setattr(engine_catalog, "fetch_props", lambda url: PROPS)
    with patch.object(
        Path, "replace", side_effect=PermissionError("Cannot publish catalog")
    ):
        with pytest.raises(
            RuntimeError, match="uv run python build-engines.py"
        ) as failure:
            engine_catalog.ensure_engines()
        assert isinstance(failure.value.__cause__, PermissionError)
    assert engine_catalog.catalog_generated_at(engines) is None
    engine_catalog.ensure_engines()
    assert engine_catalog.catalog_generated_at(engines) is not None
