"""The evaluation corpus itself is sound (no DB, no model): the clean repos pass, every injected bug
applies exactly once and fails exactly the tests the case names, and every insufficient-evidence
case names a failure that the repository alone cannot explain."""

import sys

import pytest

from agent_service.core.config import BACKEND_ROOT

sys.path.insert(0, str(BACKEND_ROOT / "eval"))
import harness as H  # noqa: E402

CASES = H.cases()


def test_counts_match_the_acceptance_plan():
    assert sum(1 for c in CASES if c["kind"] != "insufficient") == 20
    assert sum(1 for c in CASES if c["kind"] == "insufficient") == 5
    assert len(H.queries()) == 40 and len({c["id"] for c in CASES}) == len(CASES)


def _failed_after(case: dict, base) -> tuple[str, list[str], str]:
    root = H.copy_repo(case["repo"], base / case["id"])
    H.inject(case, root)
    log = H.run_pytest(root)
    return case["id"], H.failed_ids(log), log


def test_corpus_cases_fail_exactly_as_named(tmp_path):
    """Clean repos pass; each injected bug fails exactly the named tests; each insufficient case's
    named failure does not happen in the repository itself. Runs the 22 pytest processes in parallel."""
    from concurrent.futures import ThreadPoolExecutor

    clean = [{"id": f"clean-{r}", "repo": r, "path": None} for r in ("shop", "telemetry")]
    with ThreadPoolExecutor(8) as pool:
        got = {cid: (failed, log) for cid, failed, log in pool.map(lambda c: _failed_after(c, tmp_path), clean + [c for c in CASES if c.get("path")])}
    for r in ("shop", "telemetry"):
        failed, log = got[f"clean-{r}"]
        assert " passed" in log and not failed, log[-400:]
    for c in CASES:
        if c.get("path"):
            assert got[c["id"]][0] == sorted(c["failing"]), c["id"]
        else:
            assert set(c["failing"]) <= set(H.failed_ids(c["log"])), c["id"]   # named in the crafted log, absent from the clean run


@pytest.mark.parametrize("q", H.queries(), ids=lambda q: q["q"][:30])
def test_query_answers_exist(q):
    for p in q["expect"]:
        assert (H.CORPUS / q["repo"] / p).is_file(), p
