import json

import pytest
from jsonschema import Draft202012Validator

from agent_service.domain.hypotheses import (Diagnosis, diagnosis_schema, enforce_evidence, hypotheses_schema, parse_diagnosis,
                                           parse_hypotheses, render_report)
from agent_service.core.errors import AgentServiceError

EV = {"E1", "E2"}
H = {"label": "로컬 시간대 의존", "summary": "fromtimestamp가 TZ를 따른다", "evidence_aliases": ["E1"], "expected_observation": "UTC 통과"}


def test_parse_hypotheses_ok_and_dedupes_labels():
    out = parse_hypotheses({"hypotheses": [H, H | {"evidence_aliases": ["E2"]}]}, EV)
    assert len(out) == 1 and out[0].evidence_aliases == ("E1",)


@pytest.mark.parametrize("bad", [
    {"hypotheses": []},
    {"hypotheses": [H | {"evidence_aliases": ["E9"]}]},          # unknown evidence (LLM-02)
    {"hypotheses": [H | {"evidence_aliases": []}]},              # no evidence
    {"hypotheses": [H | {"path": "/etc/passwd"}]},               # extra field
    {"hypotheses": [H], "run": "rm -rf /"},
    {"hypotheses": [H] * 4},
])
def test_parse_hypotheses_rejects(bad):
    with pytest.raises(AgentServiceError):
        parse_hypotheses(bad, EV)


def test_truncated_output_is_never_accepted():  # LLM-04
    with pytest.raises(AgentServiceError):
        parse_hypotheses(json.dumps({"hypotheses": [H]}) + "\u0000TRUNCATED", EV)
    with pytest.raises(AgentServiceError):
        parse_hypotheses('{"hypotheses": [', EV)


def test_schemas_admit_valid_outputs_only():
    hv = Draft202012Validator(hypotheses_schema(["E1", "E2"]))
    assert hv.is_valid({"hypotheses": [H]}) and not hv.is_valid({"hypotheses": [H | {"evidence_aliases": ["E3"]}]})
    dv = Draft202012Validator(diagnosis_schema(["E1"], ["H1"]))
    good = {"verdict": "likely_cause", "primary_hypothesis": "H1", "summary": "s", "evidence_aliases": ["E1"], "missing_information": []}
    assert dv.is_valid(good) and not dv.is_valid(good | {"primary_hypothesis": "H7"})
    assert Draft202012Validator(diagnosis_schema([], [])).is_valid(
        {"verdict": "insufficient_evidence", "primary_hypothesis": None, "summary": "s", "evidence_aliases": [], "missing_information": ["로그"]})


def test_claimed_cause_without_evidence_is_downgraded():
    d = parse_diagnosis({"verdict": "likely_cause", "primary_hypothesis": "H1", "summary": "s", "evidence_aliases": [],
                         "missing_information": []}, EV, {"H1"})
    assert d.verdict == "insufficient_evidence" and d.downgraded and d.missing_information
    assert enforce_evidence(Diagnosis("likely_cause", "H1", "s", ("E1",), ())).verdict == "likely_cause"


def test_report_labels_fake_and_never_claims_fix():
    r = render_report(Diagnosis("likely_cause", "H1", "요약", ("E1",), ()), model_id="fake-model", is_fake=True,
                      evidence={"E1": "report/cutoff.py:6-9"}, hypotheses={"H1": "시간대"}, stop_reason="finish")
    assert r.startswith("[가짜 모델 출력]") and "실험·수정 검증 전" in r and "수정 성공을 뜻하지 않습니다" in r
    assert "<" not in r.replace("<=", "")


@pytest.mark.parametrize("label", ["E1", "E1, E2", "H2", " S3 "])
def test_alias_as_label_is_rejected(label):  # seen with the real 8B in backend/eval/results/m2-agent-20261209T055150Z.json
    with pytest.raises(AgentServiceError):
        parse_hypotheses({"hypotheses": [H | {"label": label}]}, EV)
