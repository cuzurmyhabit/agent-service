"""Patch rules without DB/model/Docker (PATCH-02, PATCH-03, PATCH-04 shape, LLM-04)."""

import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from agent_service.domain import patches as P
from agent_service.core.errors import AgentServiceError

SRC = '''"""Daily report helpers."""

from datetime import date, datetime


def report_date(epoch_seconds: int) -> date:
    return datetime.fromtimestamp(epoch_seconds).date()
'''


def test_exact_single_anchor_edit_builds_git_diff(tmp_path):
    r = P.apply_edit("report/cutoff.py", SRC, "from datetime import date, datetime\n", "from datetime import date, datetime, timezone\n")
    r = P.apply_edit("report/cutoff.py", r.after, "datetime.fromtimestamp(epoch_seconds)", "datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)")
    assert r.changed_lines == 2 and "+    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).date()" in r.diff
    # The diff is accepted by real `git apply` on a repository holding the original file.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "report").mkdir()
    before = P.apply_edit("report/cutoff.py", SRC, "from datetime import date, datetime\n", "from datetime import date, datetime, timezone\n").after
    (tmp_path / "report/cutoff.py").write_text(before)
    p = subprocess.run(["git", "-C", str(tmp_path), "apply", "--check"], input=r.diff.encode(), capture_output=True)
    assert p.returncode == 0, p.stderr


def test_no_newline_at_eof_diff_applies(tmp_path):
    before = "x = 1\ny = 2"
    r = P.apply_edit("m.py", before, "y = 2", "y = 3")
    assert "\\ No newline at end of file" in r.diff
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "m.py").write_text(before)
    assert subprocess.run(["git", "-C", str(tmp_path), "apply"], input=r.diff.encode(), capture_output=True).returncode == 0
    assert (tmp_path / "m.py").read_text() == "x = 1\ny = 3"


@pytest.mark.parametrize("old", ["not in file", "date"])  # zero matches / several matches
def test_anchor_must_match_exactly_once(old):
    with pytest.raises(AgentServiceError) as e:
        P.apply_edit("report/cutoff.py", SRC, old, "x")
    assert e.value.code == "PATCH_ANCHOR_AMBIGUOUS"


@pytest.mark.parametrize("path", ["tests/test_report.py", "conftest.py", "pkg/test_x.py", "pkg/x_test.py", "README.md", "a/b.txt"])
def test_test_files_and_non_python_are_not_editable(path):
    with pytest.raises(AgentServiceError) as e:
        P.apply_edit(path, "assert f() == 1\n", "assert f() == 1", "assert f() == 2")
    assert e.value.code == "VALIDATION_FAILED"


@pytest.mark.parametrize("new", ['import pytest\npytest.skip("x")\nreturn 0', "import sys; sys.exit(0)", "raise SystemExit(0) if exec('1') else 0"])
def test_evasions_are_refused(new):
    with pytest.raises(AgentServiceError):
        P.apply_edit("report/cutoff.py", SRC, "return datetime.fromtimestamp(epoch_seconds).date()", new)


def test_limits_bytes_lines_and_syntax():
    with pytest.raises(AgentServiceError, match="바이트"):
        P.apply_edit("m.py", "x = 1\n", "x = 1", "x = '" + "가" * 700 + "'")   # 2100 bytes, 700 chars
    big = "\n".join(f"v{i} = {i}" for i in range(40))
    with pytest.raises(AgentServiceError, match="변경 줄"):
        P.apply_edit("m.py", big + "\n", big, big.replace("= ", "=  "))
    with pytest.raises(AgentServiceError, match="구문"):
        P.apply_edit("m.py", "x = 1\n", "x = 1", "x = (")


def test_parse_edit_rejects_unknown_alias_extra_keys_and_truncation():
    good = {"source_alias": "S1", "edits": [{"old_text": "a", "new_text": "b"}], "rationale_summary": "r"}
    assert P.parse_edit(json.dumps(good), {"S1"}).new_text == "b"
    two = good | {"edits": [{"old_text": "a", "new_text": "b"}, {"old_text": "c", "new_text": "d"}]}
    assert P.parse_edit(json.dumps(two), {"S1"}).edits == (("a", "b"), ("c", "d"))
    four = good | {"edits": [{"old_text": c, "new_text": c + "x"} for c in "abcd"]}
    for bad in (good | {"source_alias": "S9"}, good | {"path": "/etc/passwd"}, good | {"edits": []}, four,
                good | {"edits": [{"old_text": "a", "new_text": "b", "path": "x.py"}]},
                good | {"edits": [{"old_text": "a", "new_text": "a"}]}):
        with pytest.raises(AgentServiceError) as e:       # a protocol error the gateway can repair, not an INTERNAL failure
            P.parse_edit(json.dumps(bad), {"S1"})
        assert e.value.code == "MODEL_PROTOCOL_INVALID"
    for raw in (json.dumps(good)[:-5] + "\u0000TRUNCATED", "{not json", "[]"):
        with pytest.raises(AgentServiceError) as e:
            P.parse_edit(raw, {"S1"})
        assert e.value.code == "MODEL_PROTOCOL_INVALID"


def run(outcome, **res):
    return P.TestRun(outcome, {f"t.py::{k}": v for k, v in res.items()})


def test_verdict_needs_reproduction_fix_and_no_regression():
    ids = ["t.py::a"]
    ok = P.judge(ids, run("failed", a="FAILED"), run("passed", a="PASSED"), run("failed", a="FAILED", b="PASSED"), run("passed", a="PASSED", b="PASSED"))
    assert ok.passed and ok.reproduced
    not_repro = P.judge(ids, run("passed", a="PASSED"), run("passed", a="PASSED"), run("passed", a="PASSED", b="PASSED"), run("passed", a="PASSED", b="PASSED"))
    assert not not_repro.passed and any("재현되지" in r for r in not_repro.reasons)
    regress = P.judge(ids, run("failed", a="FAILED"), run("passed", a="PASSED"), run("failed", a="FAILED", b="PASSED"), run("failed", a="PASSED", b="FAILED"))
    assert not regress.passed and any("회귀" in r for r in regress.reasons)
    skipped = P.judge(ids, run("failed", a="FAILED"), run("passed", a="PASSED"), run("failed", a="FAILED", b="PASSED"), run("passed", a="PASSED", b="SKIPPED"))
    assert not skipped.passed
    timeout = P.judge(ids, run("timeout"), run("passed", a="PASSED"), run("failed"), run("passed"))
    assert not timeout.passed and "timeout" in timeout.reasons[0]


def _approval(**kw):
    now = datetime.now(UTC)
    a = {"patch_id": "p", "decision": "approve", "status": "approved", "consumed_at": None, "expires_at": now + timedelta(minutes=5),
         "patch_hash": "a" * 64, "capsule_hash": "c" * 64, "base_commit": "b" * 40}
    return a | kw


PATCH = {"id": "p", "patch_hash": "a" * 64, "validation_capsule_hash": "c" * 64, "base_commit": "b" * 40}


@pytest.mark.parametrize("kw", [{"status": "consumed"}, {"consumed_at": datetime.now(UTC)}, {"decision": "reject", "status": "rejected"},
                                {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}, {"capsule_hash": "d" * 64}, {"base_commit": "e" * 40},
                                {"patch_id": "other"}])
def test_approval_bound_to_hashes_ttl_and_single_use(kw):
    P.check_approval(_approval(), PATCH, datetime.now(UTC), "a" * 64, "c" * 64)
    with pytest.raises(AgentServiceError) as e:
        P.check_approval(_approval(**kw), PATCH, datetime.now(UTC), "a" * 64, "c" * 64)
    assert e.value.code == "APPROVAL_STALE"


def test_source_must_be_unchanged_since_validation():
    P.check_source(P.SourceState("b" * 40, (), "h"), "b" * 40, "x.py", "h")
    for st, code in ((P.SourceState("f" * 40, (), "h"), "APPROVAL_STALE"), (P.SourceState("b" * 40, (" M x.py",), "h"), "SOURCE_DIRTY"),
                     (P.SourceState("b" * 40, ("?? new.txt",), "h"), "SOURCE_DIRTY"), (P.SourceState("b" * 40, (), "other"), "SOURCE_DIRTY")):
        with pytest.raises(AgentServiceError) as e:
            P.check_source(st, "b" * 40, "x.py", "h")
        assert e.value.code == code


def test_docker_result_parsing_and_classification():
    from agent_service.execution.docker_runner import classify, command_argv, parse_results

    out = "FAILED tests/test_report.py::test_daily_cutoff - AssertionError: x\nPASSED tests/t.py::ok\n1 failed, 1 passed"
    assert parse_results(out) == {"tests/test_report.py::test_daily_cutoff": "FAILED", "tests/t.py::ok": "PASSED"}
    assert classify(0, False, False, "") == "passed" and classify(1, False, False, "") == "failed"
    assert classify(137, True, False, "") == "resource_limit" and classify(None, False, True, "") == "timeout"
    assert classify(1, False, False, "BlockingIOError: [Errno 11] Resource temporarily unavailable") == "resource_limit"
    assert classify(5, False, False, "no tests ran") == "infrastructure_error"
    assert command_argv(["a.py::b"])[:3] == ["python", "-m", "pytest"] and "no:cacheprovider" in command_argv([])


def test_up_to_three_edits_in_one_file_against_the_original(tmp_path):
    """Import line and use site are separate edits; both anchors are located in the ORIGINAL text."""
    edits = [("from datetime import date, datetime\n", "from datetime import UTC, date, datetime\n"),
             ("datetime.fromtimestamp(epoch_seconds)", "datetime.fromtimestamp(epoch_seconds, tz=UTC)")]
    r = P.apply_edits("report/cutoff.py", SRC, edits)
    assert r.changed_lines == 4 and "tz=UTC" in r.after and "import UTC, date" in r.after
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "report").mkdir()
    (tmp_path / "report/cutoff.py").write_text(SRC)
    assert subprocess.run(["git", "-C", str(tmp_path), "apply"], input=r.diff.encode(), capture_output=True).returncode == 0
    assert (tmp_path / "report/cutoff.py").read_text() == r.after
    # order of the edits does not matter
    assert P.apply_edits("report/cutoff.py", SRC, list(reversed(edits))).after == r.after


def test_multi_edit_limits():
    with pytest.raises(AgentServiceError, match="편집은"):
        P.apply_edits("m.py", "a = 1\nb = 2\nc = 3\nd = 4\n", [("a = 1", "a = 9"), ("b = 2", "b = 9"), ("c = 3", "c = 9"), ("d = 4", "d = 9")])
    with pytest.raises(AgentServiceError, match="겹칩니다"):
        P.apply_edits("m.py", "a = 1\nb = 2\n", [("a = 1\nb", "a = 2\nb"), ("b = 2", "b = 3")])
    with pytest.raises(AgentServiceError) as e:   # every anchor must match the original exactly once
        P.apply_edits("m.py", "a = 1\nb = 2\n", [("a = 1", "a = 2"), ("a = 2", "a = 3")])
    assert e.value.code == "PATCH_ANCHOR_AMBIGUOUS"
    with pytest.raises(AgentServiceError, match="바이트"):  # the byte limit is over all new_text together
        P.apply_edits("m.py", "a = 1\nb = 2\n", [("a = 1", "a = '" + "가" * 400 + "'"), ("b = 2", "b = '" + "가" * 400 + "'")])


@pytest.mark.parametrize("new,hint", [("datetime.fromtimestamp(epoch_seconds, tz=datetime.UTC)", "new_text `from datetime import date, datetime, UTC`"),
                                      ("datetime.fromtimestamp(epoch_seconds, tz=datetime.timezone.utc)", "new_text `from datetime import date, datetime, timezone`")])
def test_missing_stdlib_attribute_is_refused_with_a_hint(new, hint):
    """The two real 8B failures on tz_cutoff : refused before any container run."""
    with pytest.raises(AgentServiceError) as e:
        P.apply_edit("report/cutoff.py", SRC, "datetime.fromtimestamp(epoch_seconds)", new)
    assert "없는 이름" in e.value.message and hint in e.value.details[0].actual


def test_name_check_only_counts_new_problems_and_respects_rebinding():
    pre = "import os\nx = os.not_a_thing\n"          # already broken before the edit: not blamed on it
    assert P.apply_edit("m.py", pre + "y = 1\n", "y = 1", "y = 2").after.endswith("y = 2\n")
    shadow = "from datetime import datetime\n\ndef f(datetime):\n    return datetime.anything\n"
    assert P.missing_stdlib_names(shadow) == []
    assert P.missing_stdlib_names("from datetime import nope\n")


def test_anchor_miss_reports_the_closest_real_line_as_feedback_only():
    with pytest.raises(AgentServiceError) as e:
        P.apply_edit("report/cutoff.py", SRC, "    return datetime.fromtimestamp(epoch).date()", "x")
    hint = {d.field: d for d in e.value.details}["old_text_line"]
    assert "return datetime.fromtimestamp(epoch_seconds).date()" in hint.expected


def test_stored_edit_shapes_are_both_readable():
    assert P.record_edits({"old_text": "a", "new_text": "b", "rationale": "r"}) == [("a", "b")]
    assert P.record_edits({"edits": [{"old_text": "a", "new_text": "b"}, {"old_text": "c", "new_text": "d"}], "rationale": "r"}) == [("a", "b"), ("c", "d")]


def test_edit_that_drops_a_still_used_import_is_refused():
    """Real 8B trial: `from datetime import datetime, timezone` dropped `date`, still used
    in the signature → NameError at import. Refused before any container run, with the original import line."""
    with pytest.raises(AgentServiceError) as e:
        P.apply_edits("report/cutoff.py", SRC, [("from datetime import date, datetime", "from datetime import datetime, timezone"),
                                                ("datetime.fromtimestamp(epoch_seconds)", "datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)")])
    actual = e.value.details[0].actual
    assert "`date`" in actual and "from datetime import date, datetime" in actual
    assert P.undefined_names("import os\n\ndef f(x):\n    y = [i for i in x]\n    return os.sep, y, len(x)\n") == []
    assert P.undefined_names("from m import *\nprint(anything)\n") == []
    assert P.undefined_names("def f():\n    return missing\n") == ["missing"]


def test_collection_error_is_a_code_failure_not_infrastructure():
    from agent_service.execution.docker_runner import classify

    out = "ERROR collecting tests/test_report.py\nE   NameError: name 'date' is not defined\nInterrupted: 1 error during collection\n"
    assert classify(2, False, False, out) == "failed"
    assert classify(2, False, False, "KeyboardInterrupt") == "infrastructure_error"


def test_proposing_the_current_code_is_said_plainly():
    """Real 8B case: a misremembered old_text and the file's own line as the "fix", three times in a row."""
    before = 'import re\n\n\ndef slugify(t):\n    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")\n'
    with pytest.raises(AgentServiceError) as e:
        P.apply_edits("pkg/slug.py", before, [('return re.sub(r"[^"]+", "-", t).strip("-")', 'return re.sub(r"[^a-z0-9]+", "-", t).strip("-")')])
    assert e.value.code == "PATCH_ANCHOR_AMBIGUOUS" and "바뀌는 것이 없습니다" in e.value.message


def test_the_edit_schema_is_free_text_or_the_real_lines():
    listed, free = P.edit_model_schema({"S1": ["a = 1", "b = 2"], "S2": []})["anyOf"]
    assert list(listed["properties"]) == ["source_alias", "edits", "rationale_summary"]   # reason last (measured)
    assert listed["properties"]["edits"]["items"]["properties"]["old_text"] == {"enum": ["a = 1", "b = 2"]}
    assert free["properties"]["edits"]["items"]["properties"]["old_text"]["type"] == "string"


def test_unchanged_lines_of_a_proposal_that_changes_nothing():
    same = {"edits": [{"old_text": "    return 1", "new_text": "return 1"}]}
    block = {"edits": [{"old_text": "def f():\n    return 1", "new_text": "def f():\n    return 1"}]}
    assert P.unchanged_lines(json.dumps(same)) == ["return 1"] and P.unchanged_lines(json.dumps(block)) == []
    assert P.removed_lines("--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-    a = 1\n+    a = 2\n b\n") == ["a = 1"]
    assert P.unchanged_lines('{"edits": [{"old_text": "a", "new_text": "b"}]}') == [] == P.unchanged_lines("not json")


def test_anchors_are_unique_exact_pieces_of_the_file():
    text = "def f(x):\n    if x:\n        return 1\n\n\ndef g(x):\n    if x:\n        return 1\n    return 10\n"
    found = P.anchors(text)
    assert all(text.count(a) == 1 for a in found)
    assert "def f(x):" in found and "def f(x):\n    if x:" in found          # a repeated line comes with the lines above it
    assert "def g(x):\n    if x:\n        return 1" in found and "    return 10" in found
    assert P.anchors(text, shown={1, 9}) == ["def f(x):", "    return 10"]   # only what the model was shown
    assert P.anchors(text, shown={1, 9}, exclude={"return 10"}) == ["def f(x):"]


def test_new_text_takes_the_indentation_of_the_line_it_replaces():
    assert P.fit_new_text("    return a", "return b") == "    return b"
    assert P.fit_new_text("    return a", "if x:\n    return b\nreturn c\n") == "    if x:\n        return b\n    return c"
    assert P.fit_new_text("    return a", "    return b") == "    return b" and P.fit_new_text("    x = 1", "") == ""
