"""Timezone comparison experiments. Pure.

* Every observation's *actual* manifest must equal the experiment baseline on every fixed field;
  the only allowed difference is `timezone`, and it must be the arm's supported value.
* Missing manifests, a missing/unverified fixed-clock contract, or fewer fresh repetitions than
  required → `unknown`. A forbidden difference → `incomparable` with the differing fields.
  Neither produces a synthesized conclusion (`blocked`).
* Cached / reused results never count as repetitions (fresh_execution=true, reused_from=null).
* Repetitions that disagree → not stable → `inconclusive`.
* Runtime clock probe (complements the static check): the control arm also runs with the wall
  clock shifted (offsets 0, about -20 y, about +11 y) through a Python shim. If the shifted runs
  disagree with the offset-0 run, the tests read the real clock → `unknown` (CLOCK_DEPENDENT).
  If the offset-0 shim run already differs from the plain control run, the probe is `unusable`
  and only the static result stands (reported, not hidden).
* Hypothesis predictions are recorded before the runs; a hypothesis is supported only when its
  prediction matches every arm and the other hypothesis's prediction does not. Matching the
  recorded conditions is not proof that every hidden condition was equal, nor of causation.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

FIXED_FIELDS = ("snapshot_id", "source_tree_hash", "runner_image_digest", "test_profile_id", "command_argv", "test_ids",
                "fixed_clock_contract", "fixed_clock_value", "python_version", "dependency_lock_hash", "network_policy")
OBSERVATIONAL = ("started_at", "duration_ms", "container", "execution_id")   # audit only; never compared

CLOCK_MARKER = re.compile(r"Fixed clock contract", re.I)
WALL_CLOCK = re.compile(r"\b(time\.time|time\.time_ns|datetime\.now|datetime\.utcnow|datetime\.today|date\.today)\s*\(")
FIXED_INSTANT = re.compile(r"^FIXED_INSTANT\s*=\s*(\d{9,11})\b", re.M)


def clock_contract(files: dict[str, str]) -> tuple[str, str | None, list[str]]:
    """Static check of the sample fixture contract on the snapshot's Python files.
    Returns (contract, fixed value ISO or None, reasons). An env var alone never counts."""
    reasons: list[str] = []
    tests = {p: t for p, t in files.items() if p.endswith(".py") and ("/tests/" in f"/{p}" or p.split("/")[-1].startswith("test_"))}
    if not any(CLOCK_MARKER.search(t) for t in tests.values()):
        reasons.append("테스트에 고정 시각 계약 표시(Fixed clock contract)가 없음")
    readers = sorted(p for p, t in files.items() if p.endswith(".py") and WALL_CLOCK.search(t))
    if readers:
        reasons.append("실제 시계를 읽는 코드가 있음: " + ", ".join(readers[:3]))
    values = {int(m.group(1)) for t in tests.values() for m in FIXED_INSTANT.finditer(t)}
    if len(values) != 1:
        reasons.append("고정 시각 상수(FIXED_INSTANT)를 하나로 확인하지 못함")
    if reasons:
        return "none", None, reasons
    return "fixture_v1", datetime.fromtimestamp(values.pop(), UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), []


@dataclass
class Obs:
    arm: str                      # control | treatment
    repetition: int
    manifest: dict | None
    outcome: str                  # passed | failed | timeout | resource_limit | infrastructure_error
    fresh_execution: bool = True
    reused_from: str | None = None


@dataclass
class Result:
    comparability: str            # comparable | incomparable | unknown
    reasons: list[dict] = field(default_factory=list)   # ErrorDetail dicts
    stable: bool = False
    conclusion: str = "blocked"   # supports_hypothesis | refutes_hypothesis | inconclusive | blocked
    hypothesis_id: str | None = None
    pattern: dict[str, str] = field(default_factory=dict)          # arm timezone -> pass/fail
    hypothesis_verdicts: dict[str, str] = field(default_factory=dict)  # id -> supported/refuted/inconclusive
    counted_fresh: int = 0


def judge_clock_probe(control_outcome: str | None, runs: dict[int, tuple[str, dict[str, str]]]) -> dict:
    """runs: {offset_seconds: (outcome, {test_id: result})}. Offset 0 is the shim control."""
    ok = ("passed", "failed")
    base = runs.get(0)
    if base is None or base[0] not in ok or any(o not in ok for o, _ in runs.values()):
        return {"status": "unusable", "reason": "시계 확인 실행이 통과/실패로 끝나지 않음", "runs": _probe_rows(runs)}
    if control_outcome is not None and base[0] != control_outcome:
        return {"status": "unusable", "reason": f"시계를 옮기지 않은 확인 실행({base[0]})이 원래 관찰({control_outcome})과 다름 — 확인 장치 자체의 영향",
                "runs": _probe_rows(runs)}
    changed = sorted({t for off, (_, res) in runs.items() if off for t in set(res) | set(base[1]) if res.get(t) != base[1].get(t)})
    if changed:
        return {"status": "clock_dependent", "reason": "시계를 옮기자 결과가 바뀐 테스트: " + ", ".join(changed[:3]), "changed_tests": changed,
                "runs": _probe_rows(runs)}
    return {"status": "no_clock_effect", "reason": "시계를 약 20년 전·11년 뒤로 옮겨도 결과가 같음", "runs": _probe_rows(runs)}


def _probe_rows(runs: dict[int, tuple[str, dict[str, str]]]) -> list[dict]:
    return [{"offset_seconds": off, "outcome": o, "results": res} for off, (o, res) in sorted(runs.items())]


def _d(f: str, expected, actual) -> dict:
    s = lambda v: None if v is None else (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))  # noqa: E731
    return {"field": f, "expected": s(expected), "actual": s(actual)}


def compare(baseline: dict, arms: dict[str, str], observations: list[Obs], repetitions: int, supported_tz: list[str],
            predictions: dict[str, dict[str, str]] | None, clock_probe: dict | None = None) -> Result:
    """arms: {"control": tz, "treatment": tz}. predictions: {hypothesis_id: {tz: pass|fail|unknown}}."""
    unknown: list[dict] = []
    forbidden: list[dict] = []
    if set(arms) != {"control", "treatment"} or arms["control"] == arms["treatment"]:
        forbidden.append(_d("arms", "control/treatment with different timezone", arms))
    for tz in arms.values():
        if tz not in supported_tz:
            forbidden.append(_d("timezone", " | ".join(supported_tz), tz))
    if baseline.get("fixed_clock_contract") != "fixture_v1" or not baseline.get("fixed_clock_value"):
        unknown.append(_d("fixed_clock_contract", "fixture_v1 (verified)", baseline.get("fixed_clock_contract")))
    if clock_probe and clock_probe.get("status") == "clock_dependent":
        unknown.append(_d("clock_probe", "same results with the clock shifted", clock_probe.get("reason")))
    fresh = [o for o in observations if o.fresh_execution and o.reused_from is None]
    for o in observations:
        if not (o.fresh_execution and o.reused_from is None):
            unknown.append(_d(f"{o.arm}#{o.repetition}.fresh_execution", "true (new run)", f"reused_from={o.reused_from}"))
    for arm in ("control", "treatment"):
        n = len({o.repetition for o in fresh if o.arm == arm})
        if n < repetitions:
            unknown.append(_d(f"{arm}.repetitions", str(repetitions), str(n)))
    for o in fresh:
        tag = f"{o.arm}#{o.repetition}"
        if not o.manifest:
            unknown.append(_d(f"{tag}.manifest", "actual manifest", None))
            continue
        for f in FIXED_FIELDS:
            if f not in o.manifest:
                unknown.append(_d(f"{tag}.{f}", baseline.get(f), None))
            elif o.manifest[f] != baseline.get(f):
                forbidden.append(_d(f"{tag}.{f}", baseline.get(f), o.manifest[f]))
        if o.manifest.get("timezone") != arms.get(o.arm):
            forbidden.append(_d(f"{tag}.timezone", arms.get(o.arm), o.manifest.get("timezone")))
        if o.manifest.get("fixed_clock_contract") != "fixture_v1":
            unknown.append(_d(f"{tag}.fixed_clock_contract", "fixture_v1", o.manifest.get("fixed_clock_contract")))
    res = Result("comparable", counted_fresh=len(fresh))
    if forbidden:
        res.comparability, res.reasons = "incomparable", forbidden + unknown
        return res
    if unknown:
        res.comparability, res.reasons = "unknown", unknown
        return res

    outcomes = {arm: [o.outcome for o in sorted(fresh, key=lambda o: o.repetition) if o.arm == arm] for arm in ("control", "treatment")}
    res.stable = all(len(set(v)) == 1 for v in outcomes.values())
    if not res.stable:
        res.conclusion = "inconclusive"
        res.reasons = [_d(f"{arm}.outcomes", "same result on every repetition", v) for arm, v in outcomes.items() if len(set(v)) != 1]
        return res
    bad = {arm: v[0] for arm, v in outcomes.items() if v[0] not in ("passed", "failed")}
    if bad:
        res.conclusion = "inconclusive"
        res.reasons = [_d(f"{arm}.outcome", "passed | failed", v) for arm, v in bad.items()]
        return res
    res.pattern = {arms[arm]: ("pass" if v[0] == "passed" else "fail") for arm, v in outcomes.items()}

    preds = predictions or {}
    match, contra = [], []
    for hid, p in preds.items():
        known = {tz: p.get(tz) for tz in res.pattern if p.get(tz) in ("pass", "fail")}
        if len(known) < len(res.pattern):
            res.hypothesis_verdicts[hid] = "inconclusive"
        elif all(known[tz] == res.pattern[tz] for tz in known):
            match.append(hid)
        else:
            contra.append(hid)
    for h in contra:
        res.hypothesis_verdicts[h] = "refuted"
    if len(match) == 1 and len(preds) == 2 and len(contra) == 1:
        res.conclusion, res.hypothesis_id = "supports_hypothesis", match[0]
        res.hypothesis_verdicts[match[0]] = "supported"
    elif not match and contra:
        res.conclusion = "refutes_hypothesis"
        res.hypothesis_id = contra[0] if len(contra) == 1 else None
    else:
        res.conclusion = "inconclusive"   # both predicted the same outcome (cannot discriminate) or predictions unknown
        for h in match:
            res.hypothesis_verdicts[h] = "inconclusive"
        if len(match) == 2:
            res.reasons = [_d("predictions", "different predictions per hypothesis", "both hypotheses predicted the observed result")]
    return res


def predictions_schema(hyp_aliases: list[str], tzs: list[str]) -> dict:
    item = {"type": "object", "properties": {"hypothesis": {"type": "string", "enum": hyp_aliases},
                                             **{tz: {"type": "string", "enum": ["pass", "fail", "unknown"]} for tz in tzs},
                                             "reason": {"type": "string", "maxLength": 200}},
            "required": ["hypothesis", *tzs, "reason"], "additionalProperties": False}
    return {"type": "object", "properties": {"predictions": {"type": "array", "items": item, "minItems": len(hyp_aliases), "maxItems": len(hyp_aliases)}},
            "required": ["predictions"], "additionalProperties": False}


def parse_predictions(raw: str, hyp_aliases: list[str], tzs: list[str]) -> dict[str, dict[str, str]]:
    if "\u0000TRUNCATED" in raw:
        raise ValueError("출력이 잘렸습니다")
    obj = json.loads(raw)
    if not isinstance(obj, dict) or set(obj) != {"predictions"} or not isinstance(obj["predictions"], list):
        raise ValueError("predictions 배열 하나만 있어야 합니다")
    out: dict[str, dict[str, str]] = {}
    for p in obj["predictions"]:
        if not isinstance(p, dict) or set(p) != {"hypothesis", *tzs, "reason"}:
            raise ValueError("예측 항목 키가 계약과 다릅니다")
        if p["hypothesis"] not in hyp_aliases or p["hypothesis"] in out:
            raise ValueError("알 수 없거나 중복된 가설 별칭")
        if any(p[tz] not in ("pass", "fail", "unknown") for tz in tzs):
            raise ValueError("예측은 pass/fail/unknown")
        out[p["hypothesis"]] = {tz: p[tz] for tz in tzs} | {"reason": str(p["reason"])[:200]}
    if set(out) != set(hyp_aliases):
        raise ValueError("두 가설 모두 예측해야 합니다")
    return out
