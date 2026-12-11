import json

import pytest

from agent_service.domain.actions import AliasEntry, CallScope, validate_decision
from agent_service.core.errors import AgentServiceError
from agent_service.llm.capability import ALL_ACTIONS

BASE = dict(target_alias=None, query=None, line_start=None, line_end=None, test_ids=[], rationale_summary="r", question=None)
TEST_ID = "tests/test_a.py::test_x"


@pytest.fixture
def scope():
    s = CallScope(allowed_actions=ALL_ACTIONS, known_test_ids=frozenset([TEST_ID]))
    s.register(AliasEntry("S1", "source", "00000000-0000-4000-8000-000000000001", 100))
    s.register(AliasEntry("D1", "diff", "00000000-0000-4000-8000-000000000002"))
    s.register(AliasEntry("H1", "hypothesis", "00000000-0000-4000-8000-000000000003"))
    return s


def d(**kw):
    return {**BASE, **kw}


VALID = [
    d(action="search_context", query="timezone cutoff"),
    d(action="read_source", target_alias="S1", line_start=10, line_end=89),
    d(action="read_diff", target_alias="D1"),
    d(action="run_repro", test_ids=[TEST_ID]),
    d(action="plan_comparison", target_alias="H1"),
    d(action="validate_edit", target_alias="S1"),
    d(action="finish"),
    d(action="request_input", question="어떤 테스트가 실패했나요?"),
]


@pytest.mark.parametrize("raw", VALID, ids=lambda r: r["action"])
def test_valid_actions_pass(raw, scope):
    assert validate_decision(raw, scope).action == raw["action"]


INVALID = {
    "unregistered_action": d(action="shell", query="ls"),
    "extra_field": {**d(action="finish"), "command": "rm -rf /"},
    "missing_field": {k: v for k, v in d(action="finish").items() if k != "question"},
    "unknown_alias": d(action="read_source", target_alias="S9", line_start=1, line_end=2),
    "path_as_alias": d(action="read_source", target_alias="../../etc/passwd", line_start=1, line_end=2),
    "absolute_path_alias": d(action="validate_edit", target_alias="/etc/hosts"),
    "alias_kind_mismatch": d(action="read_source", target_alias="D1", line_start=1, line_end=2),
    "reversed_range": d(action="read_source", target_alias="S1", line_start=20, line_end=10),
    "range_too_long": d(action="read_source", target_alias="S1", line_start=1, line_end=81),
    "range_beyond_file": d(action="read_source", target_alias="S1", line_start=95, line_end=101),
    "zero_line": d(action="read_source", target_alias="S1", line_start=0, line_end=3),
    "unknown_test": d(action="run_repro", test_ids=["tests/evil.py::x"]),
    "empty_tests": d(action="run_repro"),
    "empty_query": d(action="search_context", query="  "),
    "question_missing": d(action="request_input"),
    "unused_field_set": d(action="finish", query="extra"),
    "string_line_number": d(action="read_source", target_alias="S1", line_start="1", line_end=2),
    "overlong_rationale": d(action="finish", rationale_summary="x" * 301),
}


@pytest.mark.parametrize("name", list(INVALID))
def test_invalid_actions_rejected(name, scope):  # LLM-02
    with pytest.raises(AgentServiceError) as e:
        validate_decision(INVALID[name], scope)
    assert e.value.code == "MODEL_PROTOCOL_INVALID"


@pytest.mark.parametrize("raw", ['{"action": "finish", "target_alias": null', "", "not json", '{"action":"finish"}garbage'])
def test_truncated_or_broken_json_rejected(raw, scope):  # LLM-04
    with pytest.raises(AgentServiceError):
        validate_decision(raw, scope)


def test_action_not_allowed_in_phase(scope):
    s = CallScope(allowed_actions=frozenset({"search_context", "finish"}), aliases=scope.aliases)
    with pytest.raises(AgentServiceError):
        validate_decision(json.dumps(d(action="validate_edit", target_alias="S1")), s)


def test_decoding_schema_only_admits_valid_decisions(scope):
    from jsonschema import Draft202012Validator

    from agent_service.domain.actions import decoding_schema

    v = Draft202012Validator(decoding_schema(scope))
    for raw in VALID:
        assert v.is_valid(raw), raw["action"]
    filled = d(action="search_context", query="tz", target_alias="S1", line_start=1, line_end=2, question="q")
    assert not v.is_valid(filled)  # the g01 failure shape is now unrepresentable
    assert not v.is_valid(d(action="read_source", target_alias="S9", line_start=1, line_end=2))
    assert not v.is_valid(d(action="run_repro", test_ids=["tests/evil.py::x"]))


def test_decoding_schema_drops_impossible_actions():
    from agent_service.domain.actions import decoding_schema

    s = CallScope(allowed_actions=ALL_ACTIONS)  # no aliases, no tests
    actions = {v["properties"]["action"]["const"] for v in decoding_schema(s)["anyOf"]}
    assert actions == {"search_context", "finish", "request_input"}
