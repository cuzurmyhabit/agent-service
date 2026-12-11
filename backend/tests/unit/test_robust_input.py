"""Regressions found by using the app on an ordinary repository: class-based and parametrized tests,
verbose logs, long lines, form feeds, undecodable file names and unreadable Git input."""

import subprocess
import threading

import pytest

from agent_service.agent import prompt_context as ctxb
from agent_service.core.errors import AgentServiceError
from agent_service.core.text import failing_node_ids, is_node_id, split_lines
from agent_service.execution.docker_runner import parse_results
from agent_service.retrieval import embedding as E
from agent_service.retrieval.chunker import MAX_LINE_CHARS, chunk_file
from agent_service.retrieval.snapshot import Limits, extract, resolve_commit, validate_repository_path

LOG = """PASSED tests/t.py::TestA::test_ok
PASSED tests/t.py::test_codes[a, b]
FAILED tests/t.py::TestA::test_bad - assert 0 == 1
FAILED tests/t.py::test_codes[x - y] - assert
1 failed, 3 passed in 0.14s
"""


def words(s: str) -> int:
    return len(s.split())


def test_node_ids_keep_classes_and_parameters():
    ids = ["tests/t.py::TestA::test_bad", "tests/t.py::test_codes[x - y]"]
    assert failing_node_ids(LOG) == ctxb.failing_tests(LOG) == ids
    assert all(is_node_id(i) for i in ids)
    assert not any(is_node_id(x) for x in ("tests/t.py", "-p.py::x", "t.py::a b", "t.py::a[x\ny]", "t.py::a;rm"))
    assert failing_node_ids("tests/t.py::test_ok PASSED [ 50%]\ntests/t.py::test_bad FAILED [100%]") == ["tests/t.py::test_bad"]


def test_runner_results_keep_classes_and_parameters():
    assert parse_results(LOG) == {"tests/t.py::TestA::test_ok": "PASSED", "tests/t.py::test_codes[a, b]": "PASSED",
                                  "tests/t.py::TestA::test_bad": "FAILED", "tests/t.py::test_codes[x - y]": "FAILED"}


def test_passed_lines_do_not_use_the_log_budget():
    assert not any("PASSED" in ln for ln in ctxb.compact_log(LOG, 10)[0])


def test_lines_are_counted_like_git_and_ast():
    text = '"""doc"""\n\x0c\ndef f():\n    return "a b"\r\n'
    assert len(split_lines(text)) == text.count("\n") == 4 and split_lines("") == []
    ch = [c for c in chunk_file("a.py", "code", text, words) if c.symbol == "f"]
    assert [(c.start_line, c.end_line) for c in ch] == [(3, 4)]


def test_one_long_line_does_not_stop_indexing():
    body = "word " * 4000
    ch = chunk_file("README.md", "document", "# t\n\n" + body + "\n", words)
    assert all(len(ln) <= MAX_LINE_CHARS for c in ch for ln in c.body.split("\n"))
    for c in ch:
        assert words(E.fit_passage(c.path, c.symbol, c.body, words)) <= E.MAX_TOKENS
    short = E.passage_input("a.py", "f", "x = 1")
    assert E.fit_passage("a.py", "f", "x = 1", words) == short   # ordinary chunks keep their exact input (cache key)


def test_long_evidence_line_fits_the_prompt():
    ci = ctxb.ContextInput("FAILED t.py::a", [], [ctxb.EvidenceItem("E1", "README.md", 1, 1, "가" * 8000)])
    assert len(ctxb.build(ci, "", "task", lambda m: 1, 10).messages[1]["content"]) < 1000


def test_concurrent_first_searches_load_one_model(monkeypatch):
    made = []

    class Slow:
        def __init__(self, *a):
            made.append(1)
            threading.Event().wait(0.05)

    monkeypatch.setattr(E, "E5Embedder", Slow)
    monkeypatch.setattr(E, "load_embedding_lock", lambda p: None)
    E._load_embedder.cache_clear()
    try:
        ts = [threading.Thread(target=E.get_embedder, args=("x", "y")) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert len(made) == 1
    finally:
        E._load_embedder.cache_clear()


def git(cwd, *a, **kw):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], cwd=cwd, check=True, capture_output=True, **kw).stdout


def test_git_problems_are_explained(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(AgentServiceError, match="Git 저장소가 아닙니다"):
        validate_repository_path(str(plain), [])
    with pytest.raises(AgentServiceError, match="쓸 수 없는 문자"):
        validate_repository_path("/tmp/\0x", [])
    git(plain, "init", "-q")
    with pytest.raises(AgentServiceError, match="커밋·브랜치·태그가 없습니다"):
        resolve_commit(plain, "HEAD")
    with pytest.raises(AgentServiceError, match="저장소 폴더가 없습니다"):
        resolve_commit(tmp_path / "gone", "HEAD")


def test_undecodable_file_name_is_excluded_not_fatal(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    blob = git(repo, "hash-object", "-w", "--stdin", input=b"x = 1\n").strip()
    git(repo, "update-index", "-z", "--index-info", input=b"100644 " + blob + b"\tok.py\0" + b"100644 " + blob + b"\tbad\xff.py\0")
    git(repo, "commit", "-qm", "c")
    ex = extract(repo, git(repo, "rev-parse", "HEAD").decode().strip(), Limits(10, 1000, 1000), tmp_path / "blobs")
    assert [f.path for f in ex.files] == ["ok.py"] and [x["reason"] for x in ex.excluded] == ["not_utf8"]
    ex.excluded[0]["path"].encode("utf-8")
