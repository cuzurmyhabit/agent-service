"""pure domain rules: comparison (COMP-01..05), fixed clock contract, predictions, validity (VALID-01..03, 06)."""

import json
from pathlib import Path

import pytest

from agent_service.domain import comparison as C
from agent_service.domain import validity as V

ROOT = Path(__file__).resolve().parents[3]
TZS = ["UTC", "Asia/Seoul"]
ARMS = {"control": "Asia/Seoul", "treatment": "UTC"}
BASE = {"snapshot_id": "s1", "source_tree_hash": "a" * 64, "runner_image_digest": "sha256:" + "b" * 64, "test_profile_id": "pytest_sample_v1",
        "command_argv": ["python", "-m", "pytest", "t::x"], "test_ids": ["t::x"], "fixed_clock_contract": "fixture_v1",
        "fixed_clock_value": "2026-02-28T23:00:00Z", "timezone": "Asia/Seoul", "python_version": "3.13.18", "dependency_lock_hash": "c" * 64,
        "network_policy": "none"}
PRED = {"H1": {"Asia/Seoul": "fail", "UTC": "pass"}, "H2": {"Asia/Seoul": "fail", "UTC": "fail"}}


def obs(control="failed", treatment="passed", **over):
    out = []
    for arm, outcome in (("control", control), ("treatment", treatment)):
        for rep in (1, 2, 3):
            m = BASE | {"timezone": ARMS[arm]} | over.get(f"{arm}{rep}", {})
            o = outcome[rep - 1] if isinstance(outcome, list) else outcome
            out.append(C.Obs(arm, rep, m, o))
    return out


def test_comp01_only_tz_differs_is_comparable_and_discriminates():
    r = C.compare(BASE, ARMS, obs(), 3, TZS, PRED)
    assert r.comparability == "comparable" and r.stable
    assert r.pattern == {"Asia/Seoul": "fail", "UTC": "pass"}
    assert r.conclusion == "supports_hypothesis" and r.hypothesis_id == "H1"
    assert r.hypothesis_verdicts == {"H1": "supported", "H2": "refuted"}


@pytest.mark.parametrize("field,value", [("source_tree_hash", "d" * 64), ("runner_image_digest", "sha256:" + "e" * 64),
                                         ("command_argv", ["python", "-m", "pytest", "-x"]), ("test_profile_id", "other"),
                                         ("snapshot_id", "s2")])
def test_comp02_forbidden_difference_is_incomparable_with_fields(field, value):
    r = C.compare(BASE, ARMS, obs(treatment2={field: value}), 3, TZS, PRED)
    assert r.comparability == "incomparable" and r.conclusion == "blocked"
    assert any(d["field"] == f"treatment#2.{field}" for d in r.reasons)
    assert r.hypothesis_verdicts == {}


def test_comp03_missing_manifest_or_clock_is_unknown_and_blocked():
    o = obs()
    o[0].manifest = None
    r = C.compare(BASE, ARMS, o, 3, TZS, PRED)
    assert r.comparability == "unknown" and r.conclusion == "blocked"
    r = C.compare(BASE | {"fixed_clock_contract": "none", "fixed_clock_value": None}, ARMS,
                  obs(**{f"{a}{i}": {"fixed_clock_contract": "none", "fixed_clock_value": None} for a in ARMS for i in (1, 2, 3)}), 3, TZS, PRED)
    assert r.comparability == "unknown" and r.conclusion == "blocked"
    assert any(d["field"] == "fixed_clock_contract" for d in r.reasons)
    o = obs()
    del o[4].manifest["python_version"]
    assert C.compare(BASE, ARMS, o, 3, TZS, PRED).comparability == "unknown"


def test_comp04_unstable_repetitions_are_not_a_stable_result():
    r = C.compare(BASE, ARMS, obs(treatment=["passed", "failed", "passed"]), 3, TZS, PRED)
    assert r.comparability == "comparable" and not r.stable
    assert r.conclusion == "inconclusive" and r.hypothesis_verdicts == {}


def test_comp05_cached_results_do_not_count_as_repetitions():
    o = obs()
    for x in o[3:5]:
        x.fresh_execution, x.reused_from = False, "prev-exec"
    r = C.compare(BASE, ARMS, o, 3, TZS, PRED)
    assert r.comparability == "unknown" and r.conclusion == "blocked"
    assert any(d["field"] == "treatment.repetitions" and d["actual"] == "1" for d in r.reasons)
    assert r.counted_fresh == 4


def test_same_predictions_cannot_discriminate():
    r = C.compare(BASE, ARMS, obs(), 3, TZS, {"H1": {"Asia/Seoul": "fail", "UTC": "pass"}, "H2": {"Asia/Seoul": "fail", "UTC": "pass"}})
    assert r.conclusion == "inconclusive"
    assert r.hypothesis_verdicts == {"H1": "inconclusive", "H2": "inconclusive"}
    r = C.compare(BASE, ARMS, obs(), 3, TZS, {"H1": {"Asia/Seoul": "unknown", "UTC": "pass"}, "H2": {"Asia/Seoul": "fail", "UTC": "fail"}})
    assert r.conclusion == "refutes_hypothesis" and r.hypothesis_verdicts == {"H1": "inconclusive", "H2": "refuted"}


def test_unsupported_timezone_or_same_arms_is_incomparable():
    assert C.compare(BASE, {"control": "UTC", "treatment": "UTC"}, obs(), 3, TZS, PRED).comparability == "incomparable"
    assert C.compare(BASE, {"control": "Asia/Seoul", "treatment": "Europe/Paris"}, obs(), 3, TZS, PRED).comparability == "incomparable"


def test_infrastructure_outcome_is_inconclusive():
    r = C.compare(BASE, ARMS, obs(treatment="timeout"), 3, TZS, PRED)
    assert r.conclusion == "inconclusive" and r.hypothesis_verdicts == {}


def test_clock_contract_on_sample_and_negative_cases():
    files = {str(p.relative_to(ROOT / "samples/tz_cutoff")): p.read_text() for p in (ROOT / "samples/tz_cutoff").rglob("*.py")}
    assert C.clock_contract(files) == ("fixture_v1", "2026-02-28T23:00:00Z", [])
    no_marker = {k: v.replace("Fixed clock contract", "clock") for k, v in files.items()}
    assert C.clock_contract(no_marker)[0] == "none"
    wall = files | {"report/now.py": "import time\nNOW = time.time()\n"}
    c, _, why = C.clock_contract(wall)
    assert c == "none" and "report/now.py" in why[0]
    assert C.clock_contract({"tests/test_a.py": "# Fixed clock contract\n"})[0] == "none"  # no FIXED_INSTANT


def test_parse_predictions_is_strict():
    ok = json.dumps({"predictions": [{"hypothesis": "H1", "UTC": "pass", "Asia/Seoul": "fail", "reason": "r"},
                                     {"hypothesis": "H2", "UTC": "fail", "Asia/Seoul": "fail", "reason": "r"}]})
    p = C.parse_predictions(ok, ["H1", "H2"], TZS)
    assert p["H1"]["UTC"] == "pass" and p["H2"]["Asia/Seoul"] == "fail"
    for bad in [json.dumps({"predictions": [{"hypothesis": "H1", "UTC": "pass", "Asia/Seoul": "fail", "reason": "r"}]}),
                json.dumps({"predictions": [], "x": 1}),
                ok.replace('"H2"', '"H9"'), ok.replace('"pass"', '"maybe"'), ok[:-5]]:
        with pytest.raises(ValueError):
            C.parse_predictions(bad, ["H1", "H2"], TZS)


# ---------- validity ----------

def rev(i, kind, seq, deps=(), complete=True, entity=None):
    return V.Rev(i, entity or f"ent-{i}", kind, seq, tuple(deps), complete)


GRAPH = [rev("srcA", "source", 1), rev("srcB", "source", 2), rev("log", "source", 3),
         rev("e1", "evidence", 4, ["srcA"]), rev("e2", "evidence", 5, ["srcB"]),
         rev("h1", "hypothesis", 6, ["e1", "log"]), rev("h2", "hypothesis", 7, ["e2", "log"]),
         rev("x1", "experiment", 8, ["h1", "h2", "srcA", "srcB"]), rev("o1", "observation", 9, ["x1"]),
         rev("h1r2", "hypothesis", 10, ["h1", "o1"], entity="ent-h1"),
         rev("p1", "patch", 11, ["srcB", "log", "h2"]), rev("a1", "approval", 12, ["p1"])]
CUR = {"ent-e1": "e1", "ent-e2": "e2", "ent-h1": "h1r2", "ent-h2": "h2", "ent-x1": "x1", "ent-o1": "o1", "ent-p1": "p1", "ent-a1": "a1"}


def test_valid01_changed_evidence_file_propagates():
    j = V.assess(GRAPH, CUR, V.Change({"srcA": "sv-A"}, commit_changed=True, runner_changed=False))
    assert j["ent-e1"].validity == "needs_review" and j["ent-e1"].changed_sources == ["sv-A"]
    assert j["ent-h1"].validity == "needs_review" and "DEPENDS_ON_CHANGED" in j["ent-h1"].reasons
    assert j["ent-x1"].validity == "needs_review" and j["ent-o1"].validity == "needs_review"
    assert j["ent-a1"].validity == "needs_review" and "BASE_COMMIT_CHANGED" in j["ent-a1"].reasons


def test_valid02_unrelated_change_keeps_unaffected_results():
    j = V.assess(GRAPH, CUR, V.Change({"srcA": "sv-A"}, commit_changed=True, runner_changed=False))
    assert j["ent-e2"].validity == "reusable" and j["ent-h2"].validity == "reusable"
    assert j["ent-p1"].reasons == ["BASE_COMMIT_CHANGED"]   # only the base binding, not the source


def test_valid03_unclear_dependencies_are_not_safe():
    g = [*GRAPH[:6], rev("h2", "hypothesis", 7, ["e2"], complete=False), *GRAPH[7:]]
    j = V.assess(g, CUR, V.Change({}, commit_changed=False, runner_changed=False))
    assert j["ent-h2"].validity == "unknown"
    assert j["ent-p1"].validity == "unknown" and "DEPENDS_ON_UNKNOWN" in j["ent-p1"].reasons
    j = V.assess(GRAPH + [rev("q", "evidence", 13, ["missing"])], CUR | {"ent-q": "q"}, V.Change({}, False, False))
    assert j["ent-q"].validity == "unknown"


def test_valid06_future_or_self_reference_is_flagged_not_trusted():
    bad = [rev("a", "evidence", 1, ["b"]), rev("b", "evidence", 2), rev("c", "evidence", 3, ["c"])]
    assert set(V.check_dag(bad)) == {"future:a->b", "self:c"}
    j = V.assess(bad, {"ent-a": "a", "ent-c": "c"}, V.Change({}, False, False))
    assert j["ent-a"].validity == "unknown" and j["ent-c"].validity == "unknown"


def test_runner_change_marks_experiments():
    j = V.assess(GRAPH, CUR, V.Change({}, commit_changed=False, runner_changed=True))
    assert j["ent-x1"].validity == "needs_review" and "RUNNER_IMAGE_CHANGED" in j["ent-x1"].reasons
    assert j["ent-e1"].validity == "reusable"


# ---------- runtime clock probe ----------

def test_clock_probe_judgement():
    same = {"t.py::a": "PASSED"}
    ok = C.judge_clock_probe("passed", {0: ("passed", same), -631152000: ("passed", same), 347155200: ("passed", same)})
    assert ok["status"] == "no_clock_effect"
    dep = C.judge_clock_probe("failed", {0: ("failed", {"t.py::a": "FAILED"}), -631152000: ("passed", same), 347155200: ("failed", {"t.py::a": "FAILED"})})
    assert dep["status"] == "clock_dependent" and dep["changed_tests"] == ["t.py::a"]
    # the shim itself changed the result (offset 0 differs from the plain control run): unusable, not "clock dependent"
    assert C.judge_clock_probe("failed", {0: ("passed", same), 1: ("passed", same)})["status"] == "unusable"
    assert C.judge_clock_probe("passed", {0: ("infrastructure_error", {}), 1: ("passed", same)})["status"] == "unusable"


def test_clock_dependent_probe_blocks_the_conclusion():
    obs = [C.Obs(arm, rep, dict(BASE, timezone=tz), out) for arm, tz, out in (("control", "Asia/Seoul", "failed"), ("treatment", "UTC", "passed"))
           for rep in (1, 2, 3)]
    preds = {"h1": {"Asia/Seoul": "fail", "UTC": "pass"}, "h2": {"Asia/Seoul": "fail", "UTC": "fail"}}
    clean = C.compare(BASE, ARMS, obs, 3, TZS, preds, {"status": "no_clock_effect", "reason": "같음"})
    assert clean.comparability == "comparable" and clean.conclusion == "supports_hypothesis"
    dep = C.compare(BASE, ARMS, obs, 3, TZS, preds, {"status": "clock_dependent", "reason": "바뀜"})
    assert dep.comparability == "unknown" and dep.conclusion == "blocked" and any(r["field"] == "clock_probe" for r in dep.reasons)
    unusable = C.compare(BASE, ARMS, obs, 3, TZS, preds, {"status": "unusable", "reason": "장치 영향"})
    assert unusable.comparability == "comparable"     # the static check stands; the unusable probe is reported, not hidden
