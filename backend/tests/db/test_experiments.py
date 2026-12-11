"""Comparison experiments / canvas and change impact, with real PostgreSQL.

A labelled FakeModel and a labelled FakeExecutor stand in for the 8B model and Docker (no
repository code runs here). The fake executor's manifest uses a fake image digest, so the
experiment baseline is pinned to that same fake runner via `app.state.runner_info` — except in
the COMP-02 test, which leaves the real lock in place to prove a different image is incomparable.
"""

import uuid

import pytest

from agent_service.core.contracts import validate
from agent_service.execution.docker_runner import RunnerInfo
from agent_service.execution.fake_executor import FAKE_IMAGE, FakeExecutor
from test_runs import DIAG_OK, LOG, client, d, drain, key, sql  # noqa: F401
from test_patch_flow import TESTS, ScriptFake, approve, clean_repo, detail, git, repo, start, tz_rule, waiting  # noqa: F401

FAKE_RUNNER = RunnerInfo("fake", FAKE_IMAGE, "fake", "0" * 64)
HYP2 = {"hypotheses": [
    {"label": "러너 시간대 의존", "summary": "report_date가 로컬 시간대를 따른다", "evidence_aliases": ["E1"], "expected_observation": "UTC에서는 통과"},
    {"label": "기대값 오류", "summary": "테스트 기대 날짜 자체가 틀렸다", "evidence_aliases": ["E1"], "expected_observation": "시간대와 무관하게 실패"}]}


def preds(h1=("fail", "pass"), h2=("fail", "fail")):
    return {"predictions": [{"hypothesis": "H1", "Asia/Seoul": h1[0], "UTC": h1[1], "reason": "로컬 시간대 의존이면 UTC에서만 통과"},
                            {"hypothesis": "H2", "Asia/Seoul": h2[0], "UTC": h2[1], "reason": "기대값이 틀렸다면 어디서나 실패"}]}


@pytest.fixture
def fake_runner(client):
    client.app.state.runner_info = FAKE_RUNNER
    yield
    client.app.state.runner_info = None


def investigated(client, repo) -> dict:
    """Completed investigation with two hypotheses (no executor → no patch phase)."""
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1", "test_ids": TESTS},
                    headers=key())
    assert r.status_code == 202, r.text
    drain(lambda ctx: ScriptFake.from_outputs([HYP2, d(action="finish"), DIAG_OK]))
    dt = detail(client, r.json()["id"])
    assert dt["run"]["status"] == "completed" and len(dt["hypotheses"]) == 2, dt["run"]
    return dt


def experiment(client, dt, k=None, ids=None):
    body = {"hypothesis_ids": ids or [h["id"] for h in dt["hypotheses"]], "intervention": "timezone", "expected_run_revision": dt["run"]["state_revision"]}
    return client.post(f"/api/v1/runs/{dt['run']['id']}/experiments", json=body, headers=k or key())


def run_compare(outputs, executor=None):
    ex = executor or FakeExecutor(tz_rule)
    drain(lambda ctx: ScriptFake.from_outputs(outputs), lambda ctx: ex)
    return ex


def events(run_id):
    return sql("SELECT seq, type, payload->>'reason_code', payload->>'message' FROM app.run_events WHERE run_id=%s ORDER BY seq", uuid.UUID(run_id))


def test_comp01_experiment_records_predictions_first_then_six_fresh_runs(client, repo, fake_runner):
    dt = investigated(client, repo)
    pv = client.get(f"/api/v1/runs/{dt['run']['id']}/experiment-preview", params={"hypothesis_ids": ",".join(h["id"] for h in dt["hypotheses"])}).json()
    assert pv["baseline"]["fixed_clock_contract"] == "fixture_v1" and pv["baseline"]["fixed_clock_value"] == "2026-02-28T23:00:00Z"
    assert [a["timezone"] for a in pv["arms"]] == ["Asia/Seoul", "UTC"] and pv["warnings"] == []
    r = experiment(client, dt)
    assert r.status_code == 202, r.text
    assert validate("Experiment", r.json()) == []
    ex = run_compare([preds()])
    runs_ = [c for c in ex.calls if c.purpose == "experiment"]
    probes = [c for c in ex.calls if c.purpose == "clock_probe"]
    assert len(runs_) == 6 and [c.timezone for c in runs_] == ["Asia/Seoul"] * 3 + ["UTC"] * 3
    from agent_service.execution.clock_shim import OFFSETS
    assert [c.clock_offset_seconds for c in probes] == list(OFFSETS) and {c.timezone for c in probes} == {"Asia/Seoul"}
    assert all(c.clock_offset_seconds is None for c in runs_) and len(ex.calls) == 9
    out = detail(client, dt["run"]["id"])
    c = out["comparisons"][0]
    assert c["comparability"] == "comparable" and c["stable_repetitions"] and c["conclusion"] == "supports_hypothesis"
    assert c["hypothesis_id"] == dt["hypotheses"][0]["id"]
    assert len(out["observations"]) == 6 and all(o["fresh_execution"] and o["reused_from"] is None for o in out["observations"])
    st = {h["alias"] if "alias" in h else h["label"]: h["status"] for h in out["hypotheses"]}
    assert sorted(st.values()) == ["refuted", "supported"]
    # predictions were recorded before the first observation
    ev = events(dt["run"]["id"])
    first_pred = next(s for s, _, rc, _ in ev if rc == "predictions_recorded")
    first_obs = next(s for s, _, rc, _ in ev if rc == "observation")
    assert first_pred < first_obs
    # hypotheses got a new revision whose parents include the observations (no back-edge on the old one)
    revs = {r["id"]: r for r in out["artifact_revisions"]}
    h1 = out["hypotheses"][0]
    newrev = revs[h1["artifact_revision_id"]]
    assert newrev["revision"] == 2 and any(revs.get(p, {}).get("artifact_kind") == "observation" for p in newrev["dependency_artifact_ids"])
    g = client.get(f"/api/v1/runs/{dt['run']['id']}/graph").json()
    assert validate("GraphSnapshot", g) == [], validate("GraphSnapshot", g)
    kinds = {e["kind"] for e in g["edges"]}
    assert {"supports", "refutes", "tested_by", "derived_from"} <= kinds
    # a replayed job does not repeat executions (step ledger)
    view = client.get(f"/api/v1/experiments/{r.json()['id']}").json()
    assert view["clock_probe"]["status"] == "no_clock_effect" and len(view["clock_probe"]["runs"]) == 3
    run_compare([preds()], ex)
    assert len(ex.calls) == 9


def test_comp02_different_runner_image_is_incomparable_and_blocks(client, repo):
    client.app.state.runner_info = RunnerInfo("x", "sha256:" + "1" * 64, "3.13.18", "2" * 64)
    try:
        dt = investigated(client, repo)
        assert experiment(client, dt).status_code == 202
    finally:
        client.app.state.runner_info = None
    run_compare([preds()])
    out = detail(client, dt["run"]["id"])
    c = out["comparisons"][0]
    assert c["comparability"] == "incomparable" and c["conclusion"] == "blocked" and c["hypothesis_id"] is None
    fields = {r["field"].split(".")[-1] for r in c["reason_details"]}
    assert {"runner_image_digest", "python_version", "dependency_lock_hash"} <= fields
    assert all(h["status"] == "proposed" for h in out["hypotheses"])
    assert any(t == "comparison.blocked" for _, t, _, _ in events(dt["run"]["id"]))
    g = client.get(f"/api/v1/runs/{dt['run']['id']}/graph").json()
    assert not any(e["kind"] in ("supports", "refutes") and e["target"] in {h["id"] for h in out["hypotheses"]} and
                   e["source"] in {o["id"] for o in out["observations"]} for e in g["edges"])


def test_same_predictions_are_inconclusive(client, repo, fake_runner):
    dt = investigated(client, repo)
    assert experiment(client, dt).status_code == 202
    run_compare([preds(h2=("fail", "pass"))])
    c = detail(client, dt["run"]["id"])["comparisons"][0]
    assert c["comparability"] == "comparable" and c["conclusion"] == "inconclusive"


def test_experiment_request_validation_and_idempotency(client, repo, fake_runner):
    dt = investigated(client, repo)
    h = dt["hypotheses"][0]["id"]
    assert experiment(client, dt, ids=[h, h]).status_code == 422
    assert experiment(client, dt, ids=[h, str(uuid.uuid4())]).status_code == 422
    stale = dict(dt, run=dict(dt["run"], state_revision=dt["run"]["state_revision"] - 1))
    assert experiment(client, stale).status_code == 409
    k = key()
    a, b = experiment(client, dt, k), experiment(client, dt, k)
    assert a.status_code == b.status_code == 202 and a.json() == b.json()
    body = {"hypothesis_ids": [x["id"] for x in dt["hypotheses"]], "intervention": "timezone", "expected_run_revision": 0}
    assert client.post(f"/api/v1/runs/{dt['run']['id']}/experiments", json=body | {"intervention": "network"}, headers=key()).status_code == 422
    assert client.post(f"/api/v1/runs/{dt['run']['id']}/experiments", json=body | {"edges": []}, headers=key()).status_code == 422
    run_compare([preds()])


def test_rec03_layout_saved_and_restored_canvas_cannot_add_edges(client, repo):
    dt = investigated(client, repo)
    rid = dt["run"]["id"]
    g = client.get(f"/api/v1/runs/{rid}/graph").json()
    assert g["layout"]["layout_revision"] == 0
    n = g["nodes"][0]["id"]
    body = {"layout_revision": 0, "positions": [{"node_id": n, "x": 120.5, "y": -40}], "viewport": {"x": 10, "y": 20, "zoom": 0.8}}
    r = client.put(f"/api/v1/runs/{rid}/layout", json=body, headers=key())
    assert r.status_code == 200 and r.json()["layout_revision"] == 1 and validate("CanvasLayout", r.json()) == []
    assert client.put(f"/api/v1/runs/{rid}/layout", json=body, headers=key()).status_code == 409   # stale layout_revision
    g2 = client.get(f"/api/v1/runs/{rid}/graph").json()          # "browser refresh"
    assert g2["layout"]["positions"] == body["positions"] and g2["layout"]["viewport"]["zoom"] == 0.8
    assert g2["edges"] == g["edges"]
    bad = body | {"layout_revision": 1, "edges": [{"source": n, "target": n, "kind": "supports"}]}
    assert client.put(f"/api/v1/runs/{rid}/layout", json=bad, headers=key()).status_code == 422
    alien = body | {"layout_revision": 1, "positions": [{"node_id": str(uuid.uuid4()), "x": 0, "y": 0}]}
    assert client.put(f"/api/v1/runs/{rid}/layout", json=alien, headers=key()).status_code == 422
    assert client.get(f"/api/v1/runs/{rid}/graph").json()["edges"] == g["edges"]


def new_base(client, repo, path="report/cutoff.py", text=None):
    p = repo["path"] / path
    p.write_text(text if text is not None else p.read_text().replace("from datetime import date, datetime", "from datetime import date, datetime, timezone")
                 .replace("datetime.fromtimestamp(epoch_seconds).date()", "datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).date()"))
    git(repo["path"], "add", "-A")
    git(repo["path"], "commit", "-qm", "change")
    rid = repo["snapshot"]["repository_id"]
    s = client.post(f"/api/v1/repositories/{rid}/snapshots", json={"revision": "HEAD"}, headers=key())
    assert s.status_code in (200, 201, 202), s.text
    return s.json()


def test_valid01_02_04_impact_and_scoped_revalidation(client, repo, fake_runner):
    dt = investigated(client, repo)
    assert experiment(client, dt).status_code == 202
    run_compare([preds()])
    before = detail(client, dt["run"]["id"])
    target = new_base(client, repo)
    rid = dt["run"]["id"]
    imp = client.get(f"/api/v1/runs/{rid}/impact", params={"target_snapshot_id": target["id"]}).json()
    assert [x["path"] for x in imp["diff"]] == ["report/cutoff.py"]
    ev = {e["id"]: e for e in before["evidence"]}
    paths = {e["id"]: sql("SELECT path FROM app.source_versions WHERE id=%s", uuid.UUID(e["source_version_id"]))[0][0] for e in ev.values()}
    for eid, path in paths.items():
        want = "needs_review" if path == "report/cutoff.py" else "reusable"
        assert imp["nodes"][eid]["validity"] == want, (path, imp["nodes"][eid])      # VALID-01 / VALID-02
    x = before["experiments"][0]["id"]
    assert imp["nodes"][x]["validity"] == "needs_review" and [p["experiment_id"] for p in imp["rerun_plan"]] == [x]
    assert imp["hypothesis_status"][before["hypotheses"][0]["id"]] == "supported"   # past judgement kept separately
    g = client.get(f"/api/v1/runs/{rid}/graph", params={"target_snapshot_id": target["id"]}).json()
    assert validate("GraphSnapshot", g) == [] and {n["validity"] for n in g["nodes"]} >= {"needs_review"}
    r = client.post(f"/api/v1/runs/{rid}/revalidations", json={"target_snapshot_id": target["id"], "expected_run_revision": before["run"]["state_revision"]},
                    headers=key())
    assert r.status_code == 202 and validate("Job", r.json()) == [], r.text
    ex = run_compare([], FakeExecutor(tz_rule))           # predictions carried over; no new model call
    assert len(ex.calls) == 9 and all(c.snapshot_id == target["id"] for c in ex.calls)     # 6 observations + 3 clock probes
    after = detail(client, rid)
    assert len(after["experiments"]) == 2
    old_c = next(c for c in after["comparisons"] if c["experiment_id"] == x)
    assert old_c == next(c for c in before["comparisons"] if c["experiment_id"] == x)     # VALID-04: original result preserved
    new_c = next(c for c in after["comparisons"] if c["experiment_id"] != x)
    assert new_c["comparability"] == "comparable"                                      # fixed code passes in both arms
    assert {h["id"]: h["status"] for h in after["hypotheses"]} == {h["id"]: h["status"] for h in before["hypotheses"]}  # past judgement kept
    assert after["validity_assessments"] and all(validate("ValidityAssessment", v) == [] for v in after["validity_assessments"])
    imp2 = client.get(f"/api/v1/runs/{rid}/impact", params={"target_snapshot_id": target["id"]}).json()
    assert imp2["rerun_plan"] == []
    newx = next(e["id"] for e in after["experiments"] if e["id"] != x)
    assert imp2["nodes"][newx]["validity"] == "reusable"
    # the graph draws support/refute only from original-base comparisons, never from the re-validation
    g2 = client.get(f"/api/v1/runs/{rid}/graph").json()
    new_obs = {o["id"] for o in after["observations"] if o["experiment_id"] == newx}
    old_obs = {o["id"] for o in after["observations"] if o["experiment_id"] == x}
    judged = [e for e in g2["edges"] if e["kind"] in ("supports", "refutes")]
    assert not [e for e in judged if e["source"] in new_obs] and [e for e in judged if e["source"] in old_obs]


def test_valid_approval_needs_reconfirmation_on_new_base(client, repo):
    run, _ = waiting(client, repo)
    r, p = approve(client, run["id"])
    assert r.status_code == 201
    target = new_base(client, repo, "docs/reporting.md", (repo["path"] / "docs/reporting.md").read_text() + "\nmore\n")
    dt = detail(client, run["id"])
    imp = client.get(f"/api/v1/runs/{run['id']}/impact", params={"target_snapshot_id": target["id"]}).json()
    assert imp["nodes"][r.json()["id"]]["validity"] == "needs_review" and "BASE_COMMIT_CHANGED" in imp["nodes"][r.json()["id"]]["reason_codes"]
    client.app.state.runner_info = FAKE_RUNNER
    try:
        rv = client.post(f"/api/v1/runs/{run['id']}/revalidations", json={"target_snapshot_id": target["id"], "expected_run_revision": dt["run"]["state_revision"]},
                         headers=key())
    finally:
        client.app.state.runner_info = None
    assert rv.status_code == 202, rv.text
    out = detail(client, run["id"])
    assert out["approvals"][-1]["status"] == "stale" and out["patches"][-1]["status"] == "stale"
    assert git(repo["path"], "status", "--porcelain") == ""          # nothing applied to the original tree
    assert "timezone" not in (repo["path"] / "report/cutoff.py").read_text()


def test_valid05_same_log_read_by_several_roles_is_one_source(client, repo):
    dt = investigated(client, repo)
    u = client.get(f"/api/v1/runs/{dt['run']['id']}/source-usage").json()
    log = next(s for s in u["sources"] if s["kind"] == "log")
    assert len(log["roles"]) >= 2 and log["text"] == f"의견 {len(log['roles'])}개, 원본 1개"
    assert all(g["text"].endswith("원본 1개") for g in u["evidence_groups"])
    assert u["model_calls"] == 3 and u["counts"]["fresh_executions"] == 0


# ---------- patch re-validation on a newer base ----------

def rebase(client, patch, target, k=None):
    client.app.state.runner_info = FAKE_RUNNER
    try:
        return client.post(f"/api/v1/patches/{patch['id']}/rebase", json={"target_snapshot_id": target["id"], "expected_patch_hash": patch["patch_hash"]},
                           headers=k or key())
    finally:
        client.app.state.runner_info = None


def test_patch_revalidated_on_new_base_without_model_then_approved_and_applied(client, repo):
    from agent_service.llm.fake import FakeModel

    run, _ = waiting(client, repo)
    old = detail(client, run["id"])["patches"][-1]
    target = new_base(client, repo, "docs/reporting.md", (repo["path"] / "docs/reporting.md").read_text() + "\nmore\n")
    k = key()
    r = rebase(client, old, target, k)
    assert r.status_code == 202, r.text
    assert rebase(client, old, target, k).json() == r.json()            # idempotent per key
    new_id = r.json()["id"]
    ex = FakeExecutor(tz_rule)
    drain(lambda ctx: FakeModel(), lambda ctx: ex)                       # FakeModel without a script: any model call would fail
    assert len(ex.calls) == 4 and all(c.snapshot_id == target["id"] for c in ex.calls)
    nd = detail(client, new_id)
    p = nd["patches"][0]
    assert nd["run"]["status"] == "waiting_approval" and p["status"] == "validated_waiting_review"
    assert p["base_commit"] == target["commit"] != old["base_commit"] and p["patch_hash"] != old["patch_hash"]
    assert sql("SELECT count(*) FROM app.model_calls WHERE run_id=%s", uuid.UUID(new_id))[0][0] == 0
    deps = sql("SELECT dependency_artifact_ids FROM app.artifact_revisions WHERE id=%s", uuid.UUID(p["artifact_revision_id"]))[0][0]
    assert uuid.UUID(old["artifact_revision_id"]) in deps                  # the new patch depends on the original patch revision
    od = detail(client, run["id"])
    assert od["patches"][-1]["status"] == old["status"] and od["patches"][-1]["patch_hash"] == old["patch_hash"]   # original not rewritten
    assert any(e[2] == "rebase_requested" for e in events(run["id"]))
    a, p2 = approve(client, new_id)
    assert a.status_code == 201
    from test_patch_flow import apply_req
    assert apply_req(client, p2, a.json()).status_code == 202
    drain(lambda ctx: FakeModel(), lambda ctx: FakeExecutor(tz_rule))
    assert detail(client, new_id)["patches"][0]["status"] == "applied"
    assert git(repo["path"], "status", "--porcelain").strip() == "M report/cutoff.py"
    assert git(repo["path"], "diff", "--cached", "--name-only") == ""
    # the old base's patch can no longer be applied: approving it now is refused at apply time (HEAD moved)
    a_old, p_old = approve(client, run["id"])
    assert a_old.status_code == 201, a_old.text
    refused = apply_req(client, p_old, a_old.json())
    assert refused.status_code == 409 and refused.json()["code"] == "APPROVAL_STALE", refused.text


def test_rebase_refused_when_edit_no_longer_applies_or_base_is_the_same(client, repo):
    run, _ = waiting(client, repo)
    old = detail(client, run["id"])["patches"][-1]
    same = client.get(f"/api/v1/snapshots/{repo['snapshot']['id']}").json()
    r = rebase(client, old, same)
    assert r.status_code == 409 and "새 기준" in r.json()["message"]
    target = new_base(client, repo)                                       # cutoff.py itself changed: the anchor line is gone
    n_runs = sql("SELECT count(*) FROM app.runs")[0][0]
    r = rebase(client, old, target)
    assert r.status_code == 409 and r.json()["code"] == "PATCH_ANCHOR_AMBIGUOUS", r.text
    assert sql("SELECT count(*) FROM app.runs")[0][0] == n_runs          # no run was created
    assert any(e[2] == "PATCH_ANCHOR_AMBIGUOUS" for e in events(run["id"]))


def test_tests_that_read_the_wall_clock_are_caught_at_runtime(client, repo, fake_runner):
    """The static check passes (marker + FIXED_INSTANT, no clock call in the files), but the outcome
    changes when the probe shifts the clock → unknown, no hypothesis judgement, blocked event."""
    dt = investigated(client, repo)
    r = experiment(client, dt)
    assert r.status_code == 202

    def clock_rule(files, tz, offset=None):
        out = tz_rule(files, tz)
        return {t: "PASSED" for t in out} if (offset or 0) < 0 else out   # a hidden clock read

    run_compare([preds()], FakeExecutor(clock_rule))
    out = detail(client, dt["run"]["id"])
    c = out["comparisons"][0]
    assert c["comparability"] == "unknown" and c["conclusion"] == "blocked"
    assert any(x["field"] == "clock_probe" for x in c["reason_details"])
    assert all(h["status"] == "proposed" for h in out["hypotheses"])
    view = client.get(f"/api/v1/experiments/{r.json()['id']}").json()
    assert view["clock_probe"]["status"] == "clock_dependent" and set(view["clock_probe"]["changed_tests"]) == set(TESTS)
    assert any(code == "clock_probe_clock_dependent" for _, _, code, _ in events(dt["run"]["id"]))


def test_events_stay_open_for_an_experiment_and_then_end(client, repo, fake_runner):
    """`run.finished` is not the last event of a run, and a settled stream says so."""
    dt = investigated(client, repo)
    rid = dt["run"]["id"]
    assert experiment(client, dt).status_code == 202
    run_compare([preds()])
    with client.stream("GET", f"/api/v1/runs/{rid}/events") as r:
        body = "\n".join(r.iter_lines())
    assert body.index("run.finished") < body.index("experiment_queued")
    last = max(s for s, *_ in events(rid))
    assert client.get(f"/api/v1/runs/{rid}/events", params={"after": last}).status_code == 204   # the browser stops reconnecting


def test_cancelling_a_waiting_run_cancels_its_queued_experiment(client, repo, fake_runner):
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1", "test_ids": TESTS},
                    headers=key())
    drain(lambda ctx: ScriptFake.from_outputs([HYP2, d(action="request_input", question="러너 시간대는?")]))
    dt = detail(client, r.json()["id"])
    assert dt["run"]["status"] == "waiting_input"
    assert experiment(client, dt).status_code == 202
    dt = detail(client, dt["run"]["id"])
    c = client.post(f"/api/v1/runs/{dt['run']['id']}/cancel", json={"expected_run_revision": dt["run"]["state_revision"]}, headers=key())
    assert c.status_code == 202
    assert [x["status"] for x in detail(client, dt["run"]["id"])["experiments"]] == ["cancelled"]


def test_class_and_parameter_test_ids_are_accepted(client, repo):
    body = {"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1"}
    f = TESTS[0].split("::")[0]
    r = client.post("/api/v1/runs", json=body | {"test_ids": [f"{f}::TestX::test_y", f"{f}::test_z[a, b]"]}, headers=key())
    assert r.status_code == 202, r.text
    sql("UPDATE app.jobs SET status='cancelled' WHERE run_id=%s", uuid.UUID(r.json()["id"]))
    assert client.post("/api/v1/runs", json=body | {"log_text": "a\0b", "test_ids": []}, headers=key()).status_code == 422
