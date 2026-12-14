"""integration: structured edit → isolated validation → approval → apply to the original tree.

Uses a labelled FakeModel and a labelled FakeExecutor (no repository code runs here; the real
Docker runner has its own `docker` tests) on a *temporary copy* of the tz_cutoff sample repo,
with real PostgreSQL, real LangGraph checkpoints and real `git apply`.

Covers PATCH-01..06, DB-03/REC-01 (approval wait survives a new worker), idempotent commands.
"""

import hashlib
import shutil
import subprocess
from dataclasses import dataclass

import pytest

from agent_service.core.contracts import validate
from agent_service.execution.fake_executor import FakeExecutor
from agent_service.agent import patching
from agent_service.llm.fake import FakeModel
from test_runs import DIAG_NO, DIAG_OK, HYP, LOG, SAMPLES, client, d, drain, key, ledger, sql  # noqa: F401  (client fixture)

TESTS = ["tests/test_report.py::test_daily_cutoff", "tests/test_report.py::test_buckets_group_by_utc_day"]
OLD = "from datetime import date, datetime\n\n\ndef report_date(epoch_seconds: int) -> date:\n"
FIX_OLD = "    return datetime.fromtimestamp(epoch_seconds).date()"
FIX_NEW = "    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).date()"


def git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout


def tz_rule(files: dict[str, str], tz: str) -> dict[str, str]:
    """FakeExecutor rule: the sample passes under UTC or once report_date pins UTC."""
    fixed = "tz=timezone.utc" in files.get("report/cutoff.py", "") and "import date, datetime, timezone" in files.get("report/cutoff.py", "")
    v = "PASSED" if fixed or tz == "UTC" else "FAILED"
    return {t: v for t in TESTS}


def alias_of(messages, path: str) -> str:
    for ln in messages[1]["content"].splitlines():
        if ln.startswith("[S") and f"] {path} " in ln:
            return ln[1:ln.index("]")]
    raise AssertionError("cutoff.py not offered: " + messages[1]["content"][:400])


def edit(old: str, new: str, path="report/cutoff.py"):
    return lambda msgs: {"source_alias": alias_of(msgs, path), "edits": [{"old_text": old, "new_text": new}], "rationale_summary": "UTC 기준으로 날짜 계산"}


GOOD_EDIT = edit(OLD + "    \"\"\"Report day for an event. Reports are cut at UTC midnight (docs/reporting.md).\"\"\"\n"
                 "    # simplified: rely on the runtime clock settings\n" + FIX_OLD,
                 OLD.replace("date, datetime", "date, datetime, timezone") +
                 "    \"\"\"Report day for an event. Reports are cut at UTC midnight (docs/reporting.md).\"\"\"\n" + FIX_NEW)


@dataclass
class ScriptFake(FakeModel):
    """FakeModel whose script items may be functions of the prompt (to pick the server-assigned alias)."""

    async def generate_json(self, messages, schema):
        if self.script and callable(self.script[0]):
            self.script[0] = self.script[0](messages)
        return await super().generate_json(messages, schema)


@pytest.fixture(scope="module")
def repo(tmp_path_factory, client):
    from agent_service.core.config import get_settings

    s = get_settings()
    if '"pipeline_fingerprint": null' in s.path(s.model.lock_file).read_text():
        pytest.skip("E5 잠금 없음")
    dst = tmp_path_factory.mktemp("orig") / "tz_cutoff"
    shutil.copytree(SAMPLES / "tz_cutoff", dst, ignore=shutil.ignore_patterns(".pytest_cache", "__pycache__"))
    assert git(dst, "status", "--porcelain") == ""
    r = client.post("/api/v1/repositories", json={"source_path": str(dst), "display_name": "tz-copy"}, headers=key()).json()
    snap = client.post(f"/api/v1/repositories/{r['id']}/snapshots", json={"revision": "HEAD"}, headers=key()).json()
    client.post(f"/api/v1/snapshots/{snap['id']}/index", json={}, headers=key())
    drain()
    return {"path": dst, "snapshot": snap, "base": git(dst, "rev-parse", "HEAD").strip()}


@pytest.fixture(autouse=True)
def clean_repo(request):
    if "repo" not in request.fixturenames:
        yield
        return
    repo = request.getfixturevalue("repo")
    git(repo["path"], "reset", "-q", "--hard", repo["base"])
    git(repo["path"], "clean", "-fdq")
    patching.AFTER_WRITE = None
    yield
    patching.AFTER_WRITE = None


def sha(p) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def start(client, repo, outputs, executor=None) -> tuple[dict, FakeExecutor]:
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1", "test_ids": TESTS},
                    headers=key())
    assert r.status_code == 202, r.text
    ex = executor or FakeExecutor(tz_rule)
    drain(lambda ctx: ScriptFake.from_outputs(outputs), lambda ctx: ex)
    return r.json(), ex


def detail(client, run_id) -> dict:
    dt = client.get(f"/api/v1/runs/{run_id}").json()
    assert validate("RunDetail", dt) == [], validate("RunDetail", dt)
    return dt


def approve(client, run_id, decision="approve", k=None):
    dt = detail(client, run_id)
    p = dt["patches"][-1]
    body = {"decision": decision, "scope": "apply_working_tree", "expected_patch_hash": p["patch_hash"], "expected_capsule_hash": p["validation_capsule_hash"],
            "expected_base_commit": p["base_commit"], "expected_run_revision": dt["run"]["state_revision"]}
    return client.post(f"/api/v1/patches/{p['id']}/approvals", json=body, headers=k or key()), p


def apply_req(client, p, approval, k=None):
    return client.post(f"/api/v1/patches/{p['id']}/apply", json={"approval_id": approval["id"], "expected_patch_hash": p["patch_hash"],
                                                                  "expected_capsule_hash": p["validation_capsule_hash"]}, headers=k or key())


def waiting(client, repo) -> tuple[dict, dict]:
    run, ex = start(client, repo, [HYP, d(action="finish"), DIAG_OK, GOOD_EDIT])
    dt = detail(client, run["id"])
    assert dt["run"]["status"] == "waiting_approval", dt["run"]
    return run, ex


# ---------- tests ----------

def test_validated_patch_waits_for_approval_and_original_is_untouched(client, repo):
    before = (sha(repo["path"] / "report/cutoff.py"), git(repo["path"], "rev-parse", "HEAD"), git(repo["path"], "status", "--porcelain"))
    run, ex = waiting(client, repo)
    dt = detail(client, run["id"])
    p = dt["patches"][0]
    assert p["status"] == "validated_waiting_review" and p["validation_passed"] and "+from datetime import date, datetime, timezone" in p["diff"]
    # PATCH-01: HEAD, index and working tree unchanged while waiting.
    assert (sha(repo["path"] / "report/cutoff.py"), git(repo["path"], "rev-parse", "HEAD"), git(repo["path"], "status", "--porcelain")) == before
    # four fresh executions on snapshot workspaces under the log's TZ, all labelled fake
    assert [c.purpose for c in ex.calls] == ["validate_base", "validate_patch", "validate_base_all", "validate_patch_all"]
    assert {c.timezone for c in ex.calls} == {"Asia/Seoul"}
    xs = client.get(f"/api/v1/runs/{run['id']}/executions").json()
    assert [x["executor"] for x in xs] == ["fake"] * 4 and all(x["fresh_execution"] for x in xs)
    assert all(validate("EnvironmentManifest", x["manifest"]) == [] for x in xs)
    extra = client.get(f"/api/v1/patches/{p['id']}").json()
    assert extra["extra"]["capsule"]["reproduced"] is True and extra["extra"]["capsule"]["passed"] is True
    # waiting for a person holds no job/slot
    assert sql("SELECT count(*) FROM app.jobs WHERE run_id=%s AND status IN ('queued','running')", run["id"])[0][0] == 0
    types = [r[0] for r in sql("SELECT type FROM app.run_events WHERE run_id=%s ORDER BY seq", run["id"])]
    assert "approval.required" in types and types.count("experiment.completed") == 4


def test_approve_then_apply_writes_working_tree_only_once(client, repo):
    run, _ = waiting(client, repo)
    base_head = git(repo["path"], "rev-parse", "HEAD")
    r, p = approve(client, run["id"])
    assert r.status_code == 201 and validate("Approval", r.json()) == [] and r.json()["status"] == "approved"
    assert sha(repo["path"] / "report/cutoff.py") == client.get(f"/api/v1/patches/{p['id']}").json()["extra"]["before_hash"]  # approval ≠ write
    k = key()
    a1, a2 = apply_req(client, p, r.json(), k), apply_req(client, p, r.json(), k)
    assert a1.status_code == 202 and a1.json() == a2.json()                       # PATCH-05 same key → same command result
    other = apply_req(client, p, r.json())
    assert other.status_code == 409 and other.json()["code"] == "APPROVAL_STALE"  # second distinct apply refused
    drain(lambda ctx: FakeModel(), lambda ctx: FakeExecutor(tz_rule))
    dt = detail(client, run["id"])
    extra = client.get(f"/api/v1/patches/{p['id']}").json()
    assert dt["run"]["status"] == "completed" and dt["patches"][0]["status"] == "applied"
    assert dt["approvals"][0]["status"] == "consumed" and dt["approvals"][0]["consumed_at"]
    assert sha(repo["path"] / "report/cutoff.py") == extra["extra"]["after_hash"] and extra["apply_ledger"]["state"] == "applied"
    # no commit, no stage, no push: HEAD same, file only modified in the working tree
    assert git(repo["path"], "rev-parse", "HEAD") == base_head
    assert git(repo["path"], "status", "--porcelain").strip() == "M report/cutoff.py"
    assert git(repo["path"], "diff", "--cached", "--name-only") == ""
    assert "원본 작업 트리에 반영" in dt["run"]["report_text"] and "커밋·stage·push는 하지 않았습니다" in dt["run"]["report_text"]
    assert "patch.applied" in [r[0] for r in sql("SELECT type FROM app.run_events WHERE run_id=%s", run["id"])]
    # replaying the same key after completion still returns the stored result, nothing new is queued
    assert apply_req(client, p, r.json(), k).json() == a1.json()
    assert sql("SELECT count(*) FROM app.jobs WHERE run_id=%s AND kind='apply'", run["id"])[0][0] == 1


@pytest.mark.parametrize("change", ["commit", "untracked", "edit"])
def test_apply_refused_when_original_changed_after_approval(client, repo, change):
    run, _ = waiting(client, repo)
    r, p = approve(client, run["id"])
    f = repo["path"] / "report/cutoff.py"
    if change == "commit":
        (repo["path"] / "NOTE.md").write_text("x\n")
        git(repo["path"], "add", "NOTE.md")
        git(repo["path"], "commit", "-qm", "moved on")
    elif change == "untracked":
        (repo["path"] / "scratch.txt").write_text("x\n")
    else:
        f.write_text(f.read_text() + "# local edit\n")
    snapshot = sha(f)
    a = apply_req(client, p, r.json())
    assert a.status_code == 409
    assert a.json()["code"] == ("APPROVAL_STALE" if change == "commit" else "SOURCE_DIRTY")
    assert sha(f) == snapshot
    dt = detail(client, run["id"])
    if change == "commit":  # base moved: authorization is dead, patch must be re-validated on a new base
        assert dt["approvals"][0]["status"] == "stale" and dt["patches"][0]["status"] == "stale"
    else:                   # dirty tree is the user's to clean; approval stays usable
        assert dt["approvals"][0]["status"] == "approved"


def test_worker_rechecks_right_before_writing(client, repo):
    run, _ = waiting(client, repo)
    r, p = approve(client, run["id"])
    assert apply_req(client, p, r.json()).status_code == 202
    f = repo["path"] / "report/cutoff.py"
    f.write_text(f.read_text() + "# changed after the API check\n")     # between API check and worker
    changed = sha(f)
    drain(lambda ctx: FakeModel(), lambda ctx: FakeExecutor(tz_rule))
    dt = detail(client, run["id"])
    assert sha(f) == changed and dt["patches"][0]["status"] == "stale" and dt["approvals"][0]["status"] == "stale"
    assert "원본 반영 직전 검사에서 거절" in dt["run"]["report_text"]


class SimulatedCrash(BaseException):
    pass


def test_crash_after_file_write_reconciles_without_reapplying(client, repo, monkeypatch):
    from agent_service.execution import source_repo

    run, _ = waiting(client, repo)
    r, p = approve(client, run["id"])
    assert apply_req(client, p, r.json()).status_code == 202
    calls = []
    real_apply = source_repo.apply
    monkeypatch.setattr(source_repo, "apply", lambda repo_, diff: (calls.append(1), real_apply(repo_, diff)))

    def crash():
        raise SimulatedCrash()

    patching.AFTER_WRITE = crash
    with pytest.raises(SimulatedCrash):
        drain(lambda ctx: FakeModel(), lambda ctx: FakeExecutor(tz_rule))
    patching.AFTER_WRITE = None
    after = client.get(f"/api/v1/patches/{p['id']}").json()
    assert calls == [1] and after["apply_ledger"]["state"] == "intent" and after["patch"]["status"] == "approved"  # DB not updated yet
    assert sha(repo["path"] / "report/cutoff.py") == after["extra"]["after_hash"]
    sql("UPDATE app.jobs SET lease_expires_at = now() - interval '1 second' WHERE run_id=%s AND status='running'", run["id"])
    drain(lambda ctx: FakeModel(), lambda ctx: FakeExecutor(tz_rule))   # a new worker reclaims the expired lease
    dt = detail(client, run["id"])
    after = client.get(f"/api/v1/patches/{p['id']}").json()
    assert calls == [1], "file must not be applied a second time"
    assert dt["patches"][0]["status"] == "applied" and after["apply_ledger"]["state"] == "applied" and after["apply_ledger"]["detail"]["reconciled"]
    assert git(repo["path"], "status", "--porcelain").strip() == "M report/cutoff.py"


def test_reject_completes_without_touching_original(client, repo):
    run, _ = waiting(client, repo)
    h = sha(repo["path"] / "report/cutoff.py")
    r, p = approve(client, run["id"], "reject")
    assert r.status_code == 201 and r.json()["status"] == "rejected"
    drain(lambda ctx: FakeModel(), lambda ctx: FakeExecutor(tz_rule))
    dt = detail(client, run["id"])
    assert dt["run"]["status"] == "completed" and dt["patches"][0]["status"] == "rejected" and "승인 거절" in dt["run"]["report_text"]
    assert sha(repo["path"] / "report/cutoff.py") == h and git(repo["path"], "status", "--porcelain") == ""
    assert apply_req(client, p, r.json()).status_code == 409


def test_bad_candidates_are_refused_and_second_candidate_used(client, repo):
    test_edit = edit("assert report_date(FIXED_INSTANT).isoformat() == \"2026-02-28\"", "assert True", "tests/test_report.py")
    ambiguous = edit("date", "day")  # several matches → never fuzzy-applied

    def offered_tests(msgs):  # test files are never offered as editable aliases
        assert "tests/test_report.py" not in "".join(ln for ln in msgs[1]["content"].splitlines() if ln.startswith("[S"))
        return ambiguous(msgs)

    run, _ = start(client, repo, [HYP, d(action="finish"), DIAG_OK, offered_tests, GOOD_EDIT])
    dt = detail(client, run["id"])
    assert dt["run"]["status"] == "waiting_approval"
    reasons = [r[0] for r in sql("SELECT payload->>'message' FROM app.run_events WHERE run_id=%s AND payload->>'message' LIKE '수정안 #1%%'", run["id"])]
    assert any("PATCH_ANCHOR_AMBIGUOUS" in m for m in reasons)
    assert test_edit  # the alias rule above is what blocks test edits; the domain rule is unit-tested


def test_validation_failure_tries_every_candidate_then_reports(client, repo):
    from agent_service.core.config import get_settings

    n = get_settings().execution.max_patch_candidates
    weak = [edit(FIX_OLD, f"    return datetime.fromtimestamp(epoch_seconds + {i}).date()") for i in range(1, n + 1)]   # each one different, all wrong
    run, ex = start(client, repo, [HYP, d(action="finish"), DIAG_OK, *weak])
    dt = detail(client, run["id"])
    assert dt["run"]["status"] == "completed" and [p["status"] for p in dt["patches"]] == ["validation_failed"] * n
    assert "수정 후에도 통과하지 않은 테스트" in dt["run"]["report_text"] and "원본은 바뀌지 않았습니다" in dt["run"]["report_text"]
    assert git(repo["path"], "status", "--porcelain") == ""
    assert len(ex.calls) == 4 * n


def test_two_edit_patch_after_name_check_feedback_is_validated_and_applied(client, repo):
    """The real 8B failure shape: `datetime.UTC` is refused by the server (no container run), the
    feedback names the fix, and a two-edit patch (import line + use site) is validated and applied."""
    bad = edit(FIX_OLD, FIX_OLD.replace("fromtimestamp(epoch_seconds)", "fromtimestamp(epoch_seconds, tz=datetime.UTC)"))
    seen = {}

    def two_edits(msgs):
        seen["prompt"] = msgs[1]["content"]
        return {"source_alias": alias_of(msgs, "report/cutoff.py"), "rationale_summary": "UTC 기준으로 날짜 계산",
                "edits": [{"old_text": "from datetime import date, datetime\n", "new_text": "from datetime import date, datetime, timezone\n"},
                          {"old_text": FIX_OLD, "new_text": FIX_NEW}]}

    run, ex = start(client, repo, [HYP, d(action="finish"), DIAG_OK, bad, two_edits])
    assert "from datetime import date, datetime, UTC" in seen["prompt"]               # the name-check hint reached the model
    assert len(ex.calls) == 4                                          # the refused candidate never ran a container
    dt = detail(client, run["id"])
    assert dt["run"]["status"] == "waiting_approval" and dt["patches"][0]["status"] == "validated_waiting_review"
    diff = dt["patches"][0]["diff"]
    assert "+from datetime import date, datetime, timezone" in diff and "tz=timezone.utc" in diff
    r, p = approve(client, run["id"])
    assert apply_req(client, p, r.json()).status_code == 202
    drain(lambda ctx: FakeModel(), lambda ctx: FakeExecutor(tz_rule))
    assert detail(client, run["id"])["patches"][0]["status"] == "applied"
    text = (repo["path"] / "report/cutoff.py").read_text()
    assert "import date, datetime, timezone" in text and "tz=timezone.utc" in text
    assert git(repo["path"], "diff", "--cached", "--name-only") == ""


def test_run_repro_action_and_approval_survives_new_worker(client, repo):
    run, ex = start(client, repo, [HYP, d(action="run_repro", test_ids=TESTS), d(action="finish"), DIAG_OK, GOOD_EDIT])
    assert ex.calls[0].purpose == "repro" and ex.calls[0].timezone == "Asia/Seoul"
    assert any("재현 (TZ=Asia/Seoul): 2/2 실패" in r[0] for r in sql("SELECT payload->>'message' FROM app.run_events WHERE run_id=%s", run["id"]))
    # DB-03 / REC-01: the waiting run is resumed later by a brand-new worker context (drain opens new pools).
    r, p = approve(client, run["id"])
    assert apply_req(client, p, r.json()).status_code == 202
    drain(lambda ctx: FakeModel(), lambda ctx: FakeExecutor(tz_rule))
    assert detail(client, run["id"])["patches"][0]["status"] == "applied"
    keys = ledger(run["id"])
    assert keys.count("edit:1") == 1 and sum(k.startswith("exec:") for k in keys) == 4 and keys[-1] == "report"


def test_cancel_while_waiting_for_approval(client, repo):
    run, _ = waiting(client, repo)
    r, p = approve(client, run["id"])
    rev = detail(client, run["id"])["run"]["state_revision"]
    c = client.post(f"/api/v1/runs/{run['id']}/cancel", json={"expected_run_revision": rev}, headers=key())
    assert c.status_code == 202 and c.json()["status"] == "cancelled"
    assert detail(client, run["id"])["approvals"][0]["status"] == "stale"
    assert apply_req(client, p, r.json()).status_code == 409
    assert git(repo["path"], "status", "--porcelain") == ""


def test_unchanged_edit_from_the_model_is_a_refused_candidate_not_a_failed_run(client, repo):
    """Real Kapitsa 9B case (shop-02): the model proposed old_text == new_text. That is a contract
    violation the gateway repairs once; after that the round is refused and the next candidate runs."""
    same = edit(FIX_OLD, FIX_OLD)
    run, ex = start(client, repo, [HYP, d(action="finish"), DIAG_OK, same, same, GOOD_EDIT])
    dt = detail(client, run["id"])
    assert dt["run"]["status"] == "waiting_approval" and dt["patches"][0]["status"] == "validated_waiting_review", dt["run"]
    assert len(ex.calls) == 4                                        # only the valid candidate ran containers
    msgs = [r[0] for r in sql("SELECT payload->>'message' FROM app.run_events WHERE run_id=%s", run["id"])]
    assert any("수정안 #1: 출력이 계약을 어겨 저장하지 않음" in m for m in msgs)


@pytest.mark.parametrize("reproduces", [True, False])
def test_a_person_is_asked_only_when_the_failure_does_not_reproduce(client, repo, reproduces):
    offered = []

    class Recording(ScriptFake):
        async def generate_json(self, messages, schema):
            if "anyOf" in schema:
                offered.append({v["properties"]["action"]["const"] for v in schema["anyOf"]})
            return await super().generate_json(messages, schema)

    ex = FakeExecutor(tz_rule if reproduces else (lambda files, tz: {t: "PASSED" for t in TESTS}))
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1",
                                           "test_ids": TESTS}, headers=key())
    last = [d(action="finish"), DIAG_OK, GOOD_EDIT] if reproduces else [d(action="request_input", question="CI 러너의 시간대는?")]
    drain(lambda ctx: Recording.from_outputs([HYP, d(action="run_repro", test_ids=TESTS), *last]), lambda ctx: ex)
    assert "request_input" not in offered[0] and "run_repro" in offered[0]
    assert ("request_input" in offered[1]) is (not reproduces)
    assert detail(client, r.json()["id"])["run"]["status"] == ("waiting_approval" if reproduces else "waiting_input")


@pytest.mark.parametrize("reproduces", [True, False])
def test_giving_up_without_a_reproduction_tries_it_once(client, repo, reproduces):
    """"Insufficient evidence" without ever running the test: reproduce first, then judge again or report the fact."""
    ex = FakeExecutor(tz_rule if reproduces else (lambda files, tz: {t: "PASSED" for t in TESTS}))
    fake = ScriptFake.from_outputs([HYP, d(action="finish"), DIAG_NO, *([DIAG_OK, GOOD_EDIT] if reproduces else [])])
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1",
                                           "test_ids": TESTS}, headers=key())
    drain(lambda ctx: fake, lambda ctx: ex)
    run = detail(client, r.json()["id"])["run"]
    assert [c.purpose for c in ex.calls].count("repro") == 1
    if reproduces:
        assert run["status"] == "waiting_approval" and "재현되었습니다" in fake.calls[3][1]["content"]
    else:
        assert run["status"] == "inconclusive" and "재현되지 않음" in run["report_text"]


def test_edits_that_change_nothing_or_repeat_a_failure_are_refused_without_running_tests(client, repo):
    """Real 8B case: the same parentheses-only edit came back three times and was tested three times."""
    layout = edit(FIX_OLD, "    return (datetime.fromtimestamp(epoch_seconds)).date()  # 괄호")
    wrong = edit(FIX_OLD, "    return datetime.fromtimestamp(epoch_seconds + 1).date()")
    seen = []

    def fix(msgs):
        seen.append(msgs[1]["content"])
        return wrong(msgs)

    run, ex = start(client, repo, [HYP, d(action="finish"), DIAG_OK, layout, wrong, fix])
    msgs = [r[0] for r in sql("SELECT payload->>'message' FROM app.run_events WHERE run_id=%s ORDER BY seq", run["id"])]
    assert any("수정안 #1 거절" in m and "동작이 바뀌지 않는" in m for m in msgs)
    assert any("수정안 #3 거절" in m and "수정안 #2과 같은 수정" in m for m in msgs)
    assert len(ex.calls) == 4   # only candidate 2 ran containers
    assert "epoch_seconds + 1" in seen[0]   # the model is told what already failed
    report = detail(client, run["id"])["run"]["report_text"]
    assert "서버 검사에서 거절" in report and "동작이 바뀌지 않는" in report


def test_a_reproduced_failure_gets_a_second_verdict(client, repo):
    """The model reproduced the failure itself and still said "insufficient": the fact is put in front of it once more."""
    fake = ScriptFake.from_outputs([HYP, d(action="run_repro", test_ids=TESTS), d(action="finish"), DIAG_NO, DIAG_OK, GOOD_EDIT])
    ex = FakeExecutor(tz_rule)
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1",
                                           "test_ids": TESTS}, headers=key())
    drain(lambda ctx: fake, lambda ctx: ex)
    assert detail(client, r.json()["id"])["run"]["status"] == "waiting_approval"
    assert [c.purpose for c in ex.calls].count("repro") == 1 and "앞선 판단은 근거 부족" in fake.calls[4][1]["content"]


def test_a_log_about_tests_this_snapshot_does_not_have_says_so(client, repo):
    """A log from another commit: the run must say that instead of showing a runner error."""
    log = LOG.replace("tests/test_report.py", "tests/test_gone.py")
    fake = ScriptFake.from_outputs([HYP, d(action="request_input", question="어느 커밋의 로그인가요?")])
    ex = FakeExecutor(tz_rule)
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": log, "test_profile_id": "pytest_sample_v1", "test_ids": []},
                    headers=key())
    drain(lambda ctx: fake, lambda ctx: ex)
    run = detail(client, r.json()["id"])["run"]
    msgs = [m for (m,) in sql("SELECT payload->>'message' FROM app.run_events WHERE run_id=%s ORDER BY seq", run["id"])]
    assert any("이 스냅샷에 없음: tests/test_gone.py::test_daily_cutoff" in m for m in msgs)
    assert "이 스냅샷에 없음" in fake.calls[1][1]["content"]   # the model knows it too
    assert run["status"] == "waiting_input" and not ex.calls     # nothing to run, so asking is right


@pytest.mark.parametrize("fixes", [True, False])
def test_a_reproduced_failure_lets_the_tests_judge_an_unsure_model(client, repo, fixes):
    """"Insufficient" twice, although the failure reproduces and a hypothesis exists: one edit is tried in isolation."""
    unsure = DIAG_NO | {"primary_hypothesis": "H1"}
    wrong = [edit(FIX_OLD, f"    return datetime.fromtimestamp(epoch_seconds + {i}).date()") for i in (1, 2, 3)]
    fake = ScriptFake.from_outputs([HYP, d(action="run_repro", test_ids=TESTS), d(action="finish"), unsure, unsure, *([GOOD_EDIT] if fixes else wrong)])
    r = client.post("/api/v1/runs", json={"snapshot_id": repo["snapshot"]["id"], "log_text": LOG, "test_profile_id": "pytest_sample_v1",
                                           "test_ids": TESTS}, headers=key())
    drain(lambda ctx: fake, lambda ctx: FakeExecutor(tz_rule))
    run = detail(client, r.json()["id"])["run"]
    if fixes:
        assert run["status"] == "waiting_approval"
    else:   # nothing passed: the model's own verdict stands
        assert run["status"] == "inconclusive" and "진단: 근거 부족" in run["report_text"]
        assert "수정 전과 실제 값이 똑같음" not in run["report_text"]
