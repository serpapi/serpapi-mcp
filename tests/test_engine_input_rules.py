"""Check the hand-written engine rules against the engine catalog."""

import json

import pytest

from src import engine_catalog
from src.engine_input_rules import (
    CONTROL_FIELDS,
    ENGINE_INPUT_RULES,
    EngineInputRules,
    get_search_input_spec,
)
from tests.catalog_support import write_catalog


def rule_problems(engine, rules):
    """List what a rule names that the catalog lacks, and what it fails to keep."""
    path = engine_catalog.ENGINES_DIR / f"{engine}.json"
    if not path.is_file():
        return [f"{engine}: not in the catalog"]
    catalog = json.loads(path.read_text())["params"]
    named = {*rules.defaulted, *rules.tokens, *rules.fields, *rules.alternatives}
    for alternative in rules.alternatives.values():
        if not callable(alternative):
            named.update(alternative)
    # A rule can ask for different fields from one call to the next, so try the
    # bare call and each parameter on its own, with each of its options.
    calls = [{}] + [
        {name: option[0] if isinstance(option, list) else option}
        for name, metadata in catalog.items()
        for option in ["x", *metadata.get("options", [])]
    ]
    for call in calls:
        named.update(get_search_input_spec({"engine": engine, **call}).fields)
    # A rule's own required list replaces the catalog's flags, so it has to
    # keep every field the catalog requires.
    flagged = {
        name
        for name, metadata in catalog.items()
        if metadata.get("required") is True
        and "default" not in metadata
        and name not in CONTROL_FIELDS
        and name not in rules.defaulted
    }
    asked = set(get_search_input_spec({"engine": engine}).fields)
    return [
        f"{engine}: {name} is not a catalog parameter"
        for name in sorted(named - set(catalog))
    ] + [
        f"{engine}: the catalog requires {name}, but the rule leaves it out"
        for name in sorted(flagged - asked)
    ]


def test_rules_agree_with_the_generated_catalog(pytestconfig):
    if not pytestconfig.getoption("--live-catalog"):
        pytest.skip("run with --live-catalog to check the generated catalog")
    problems = [
        problem
        for engine, rules in ENGINE_INPUT_RULES.items()
        for problem in rule_problems(engine, rules)
    ]
    assert not problems, "\n".join(problems)


def test_a_rule_that_drifts_from_the_catalog_is_reported(monkeypatch, tmp_path):
    catalog = {
        "q": {"required": True},
        "zip": {"required": True},
        "limit": {"required": True, "default": 10},
        "type": {"type": "select", "options": [["a", "Type A"], ["b", "Type B"]]},
    }
    write_catalog(tmp_path, {"example": {"params": catalog}})
    monkeypatch.setattr(engine_catalog, "ENGINES_DIR", tmp_path)

    def check(**rule):
        rules = EngineInputRules(**rule)
        monkeypatch.setitem(ENGINE_INPUT_RULES, "example", rules)
        return rule_problems("example", rules)

    def only_for_type_b(params):
        fields = ("q", "zip")
        return fields + ("renamed",) if params.get("type") == "b" else fields

    assert check(required=("q", "zip"), alternatives={"q": ("type",)}) == []
    assert check(defaulted=("zip",), tokens=("type",)) == []
    assert check(
        required=only_for_type_b,
        alternatives={"q": ("removed",)},
        tokens=("old_token",),
    ) == [
        "example: old_token is not a catalog parameter",
        "example: removed is not a catalog parameter",
        "example: renamed is not a catalog parameter",
    ]
    assert check(required=("q",)) == [
        "example: the catalog requires zip, but the rule leaves it out"
    ]
    assert rule_problems("missing_engine", EngineInputRules()) == [
        "missing_engine: not in the catalog"
    ]
