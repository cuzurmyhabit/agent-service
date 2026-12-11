"""Structured hypotheses and the final diagnosis. Pure rules, testable without a model.

The model only refers to evidence/hypotheses by the short aliases registered for *this*
call (E1, H1 …). The server resolves aliases; unknown aliases are rejected. A diagnosis
that names a likely cause must cite evidence and a hypothesis — otherwise it is downgraded
to "insufficient evidence" instead of being reported as a finding. Nothing here marks a
fix as successful (verification is a separate step).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail

MAX_HYPOTHESES = 3
ALIAS_ONLY = re.compile(r"^\s*([EHSD]\d+[\s,/]*)+$")


def _err(msg: str, field: str = "", got: str = "") -> AgentServiceError:
    return AgentServiceError(Code.MODEL_PROTOCOL_INVALID, msg, details=[ErrorDetail(field, "valid", got[:80])] if field else [], http_status=422)


def _load(raw: str | dict) -> dict:
    if isinstance(raw, dict):
        return raw
    if "\u0000TRUNCATED" in raw:
        raise _err("출력이 길이 제한으로 잘렸습니다.")
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _err(f"JSON이 아닙니다: {exc.msg}") from exc
    if not isinstance(obj, dict):
        raise _err("JSON 객체가 아닙니다.")
    return obj


def _text(obj: dict, key: str, max_len: int, required: bool = True) -> str:
    v = obj.get(key)
    if not isinstance(v, str) or (required and not v.strip()) or len(v) > max_len:
        raise _err(f"{key} 값이 올바르지 않습니다.", key, repr(v))
    return v.strip()


# ---------- hypotheses ----------

def hypotheses_schema(evidence_aliases: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "hypotheses": {
                "type": "array", "minItems": 1, "maxItems": MAX_HYPOTHESES,
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {"type": "string", "minLength": 1, "maxLength": 80},
                        "summary": {"type": "string", "minLength": 1, "maxLength": 400},
                        "evidence_aliases": {"type": "array", "items": {"enum": evidence_aliases}, "minItems": 1, "maxItems": 4},
                        "expected_observation": {"type": "string", "minLength": 1, "maxLength": 300},
                    },
                    "required": ["label", "summary", "evidence_aliases", "expected_observation"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["hypotheses"],
        "additionalProperties": False,
    }


@dataclass(frozen=True)
class HypothesisDraft:
    label: str
    summary: str
    evidence_aliases: tuple[str, ...]
    expected_observation: str


def parse_hypotheses(raw: str | dict, evidence_aliases: set[str]) -> list[HypothesisDraft]:
    obj = _load(raw)
    if set(obj) != {"hypotheses"}:
        raise _err("허용되지 않은 필드가 있습니다.", "keys", ",".join(sorted(obj)))
    items = obj["hypotheses"]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_HYPOTHESES:
        raise _err("가설은 1~3개여야 합니다.", "hypotheses", str(len(items) if isinstance(items, list) else items))
    out: list[HypothesisDraft] = []
    seen: set[str] = set()
    for it in items:
        if not isinstance(it, dict) or set(it) != {"label", "summary", "evidence_aliases", "expected_observation"}:
            raise _err("가설 항목의 필드가 올바르지 않습니다.", "hypothesis", str(it)[:80])
        aliases = it["evidence_aliases"]
        if not isinstance(aliases, list) or not aliases or any(a not in evidence_aliases for a in aliases):
            raise _err("등록되지 않은 근거 별칭을 인용했습니다.", "evidence_aliases", str(aliases))
        label = _text(it, "label", 80)
        if ALIAS_ONLY.match(label):
            raise _err("가설 이름은 원인을 설명하는 짧은 구여야 하며 별칭만 쓸 수 없습니다.", "label", label)
        if label.casefold() in seen:
            continue  # duplicate label: keep the first
        seen.add(label.casefold())
        out.append(HypothesisDraft(label, _text(it, "summary", 400), tuple(dict.fromkeys(aliases)), _text(it, "expected_observation", 300)))
    return out


# ---------- diagnosis ----------

def diagnosis_schema(evidence_aliases: list[str], hypothesis_aliases: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "verdict": {"enum": ["likely_cause", "insufficient_evidence"]},
            "primary_hypothesis": {"anyOf": [{"enum": hypothesis_aliases}, {"type": "null"}]} if hypothesis_aliases else {"type": "null"},
            "summary": {"type": "string", "minLength": 1, "maxLength": 600},
            "evidence_aliases": {"type": "array", "items": {"enum": evidence_aliases}, "maxItems": 6} if evidence_aliases
            else {"type": "array", "maxItems": 0},
            "missing_information": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 200}, "maxItems": 3},
        },
        "required": ["verdict", "primary_hypothesis", "summary", "evidence_aliases", "missing_information"],
        "additionalProperties": False,
    }


@dataclass(frozen=True)
class Diagnosis:
    verdict: str                      # likely_cause | insufficient_evidence
    primary_hypothesis: str | None
    summary: str
    evidence_aliases: tuple[str, ...]
    missing_information: tuple[str, ...]
    downgraded: bool = False          # server turned a claimed cause into insufficient evidence


def parse_diagnosis(raw: str | dict, evidence_aliases: set[str], hypothesis_aliases: set[str]) -> Diagnosis:
    obj = _load(raw)
    if set(obj) != {"verdict", "primary_hypothesis", "summary", "evidence_aliases", "missing_information"}:
        raise _err("진단 필드가 올바르지 않습니다.", "keys", ",".join(sorted(obj)))
    verdict = obj["verdict"]
    if verdict not in ("likely_cause", "insufficient_evidence"):
        raise _err("verdict 값이 올바르지 않습니다.", "verdict", str(verdict))
    ph = obj["primary_hypothesis"]
    if ph is not None and ph not in hypothesis_aliases:
        raise _err("등록되지 않은 가설 별칭입니다.", "primary_hypothesis", str(ph))
    ev = obj["evidence_aliases"]
    if not isinstance(ev, list) or any(a not in evidence_aliases for a in ev):
        raise _err("등록되지 않은 근거 별칭을 인용했습니다.", "evidence_aliases", str(ev))
    missing = obj["missing_information"]
    if not isinstance(missing, list) or len(missing) > 3 or any(not isinstance(m, str) or not m.strip() or len(m) > 200 for m in missing):
        raise _err("missing_information 값이 올바르지 않습니다.", "missing_information", str(missing))
    d = Diagnosis(verdict, ph, _text(obj, "summary", 600), tuple(dict.fromkeys(ev)), tuple(m.strip() for m in missing))
    return enforce_evidence(d)


def enforce_evidence(d: Diagnosis) -> Diagnosis:
    """A likely cause needs a hypothesis and at least one cited evidence; otherwise it is not a finding."""
    if d.verdict == "likely_cause" and (d.primary_hypothesis is None or not d.evidence_aliases):
        missing = d.missing_information or ("원인을 뒷받침하는 근거 인용",)
        return Diagnosis("insufficient_evidence", d.primary_hypothesis, d.summary, d.evidence_aliases, missing, downgraded=True)
    return d


def render_report(d: Diagnosis, *, model_id: str, is_fake: bool, evidence: dict[str, str], hypotheses: dict[str, str],
                  stop_reason: str, patch_lines: list[str] | None = None) -> str:
    """Plain-text report assembled by the server (model text is data, never HTML)."""
    lines = []
    if is_fake:
        lines.append("[가짜 모델 출력] FakeModel이 만든 결과입니다. 실제 로컬 8B 추론이 아닙니다.")
    head = "진단: 원인 후보 (실험·수정 검증 전)" if d.verdict == "likely_cause" else "진단: 근거 부족"
    lines += [head, "", d.summary, ""]
    if d.primary_hypothesis:
        lines.append(f"주요 가설 {d.primary_hypothesis}: {hypotheses.get(d.primary_hypothesis, '')}")
    if d.evidence_aliases:
        lines.append("인용 근거:")
        lines += [f"- {a} {evidence.get(a, '')}" for a in d.evidence_aliases]
    if d.missing_information:
        lines.append("부족한 정보:")
        lines += [f"- {m}" for m in d.missing_information]
    if d.downgraded:
        lines.append("서버 판정: 근거 인용이 없어 원인 후보로 보고하지 않았습니다.")
    if patch_lines:
        lines += ["", "수정·검증:", *patch_lines]
    lines += ["", f"종료 사유: {stop_reason}", f"모델: {model_id}"]
    if any("원본 작업 트리에 반영" in ln for ln in patch_lines or []):
        lines.append("검증은 기록된 격리 테스트 프로파일 기준입니다. 원본에는 반영만 했고 커밋·stage·push는 하지 않았습니다.")
    else:
        lines.append("이 결과는 아직 수정 성공을 뜻하지 않습니다. 원인 후보는 비교 실험 전 판단이며, 원본은 바뀌지 않았습니다.")
    return "\n".join(lines)
