"""completion scene with the real Docker runner (FakeModel only supplies the edit text, labelled):
one small source edit validated in an isolated container, reviewed, approved and applied to the
original working tree of a temporary copy of the sample repo. No commit / stage / push."""

import pytest

from agent_service.worker.__main__ import default_executor
from test_patch_flow import (DIAG_OK, GOOD_EDIT, HYP, ScriptFake, apply_req, approve, d, detail, drain, git, key, repo, sha,  # noqa: F401
                             clean_repo, client, LOG, TESTS)

pytestmark = pytest.mark.docker


def test_real_container_validation_then_approved_apply(client, repo):
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1", "test_ids": TESTS},
                    headers=key())
    run = r.json()
    drain(lambda ctx: ScriptFake.from_outputs([HYP, d(action="run_repro", test_ids=TESTS), d(action="finish"), DIAG_OK, GOOD_EDIT]), default_executor)
    dt = detail(client, run["id"])
    assert dt["run"]["status"] == "waiting_approval", dt["run"]
    xs = client.get(f"/api/v1/runs/{run['id']}/executions").json()
    assert [x["executor"] for x in xs] == ["docker"] * 5
    by = {x["purpose"]: x for x in xs}
    assert by["repro"]["outcome"] == "failed" and by["validate_base"]["outcome"] == "failed"
    assert by["validate_patch"]["outcome"] == "passed" and by["validate_patch_all"]["outcome"] == "passed"
    assert {x["manifest"]["timezone"] for x in xs} == {"Asia/Seoul"}
    assert by["validate_base"]["manifest"]["source_tree_hash"] != by["validate_patch"]["manifest"]["source_tree_hash"]
    assert git(repo["path"], "status", "--porcelain") == ""
    a, p = approve(client, run["id"])
    assert apply_req(client, p, a.json()).status_code == 202
    drain(lambda ctx: ScriptFake(), default_executor)
    dt = detail(client, run["id"])
    assert dt["run"]["status"] == "completed" and dt["patches"][0]["status"] == "applied"
    assert "tz=timezone.utc" in (repo["path"] / "report/cutoff.py").read_text()
    assert git(repo["path"], "status", "--porcelain").strip() == "M report/cutoff.py" and git(repo["path"], "diff", "--cached") == ""
