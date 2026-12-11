from agent_service.retrieval.chunker import MAX, chunk_file, normalize_symbol, search_text
from agent_service.retrieval.search import rrf


def words(s: str) -> int:
    return len(s.split())


PY = '''"""mod doc"""
import os


def report_date(ts):
    return ts


class Report:
    """A report."""

    def build(self):
        return 1

    async def send(self):
        return 2
'''


def test_python_units_follow_ast():
    ch = chunk_file("report/cutoff.py", "code", PY, words)
    assert [(c.symbol, c.start_line, c.end_line) for c in ch] == [
        (None, 1, 2), ("report_date", 5, 6), ("Report", 9, 10), ("Report.build", 12, 13), ("Report.send", 15, 16)
    ]


def test_markdown_units_follow_headings():
    md = "intro\n# 일일 보고\n본문\n## 세부\n내용\n"
    ch = chunk_file("docs/a.md", "document", md, words)
    assert [(c.symbol, c.start_line) for c in ch] == [(None, 1), ("일일 보고", 2), ("세부", 4)]


def test_long_unit_is_split_within_max_with_overlap():
    body = "def big():\n" + "".join(f"    x{i} = {i}\n" for i in range(600))
    ch = chunk_file("m.py", "code", body, words)
    assert len(ch) > 1
    assert all(words(c.body) <= MAX for c in ch)
    assert all(b.start_line <= a.end_line for a, b in zip(ch, ch[1:]))  # overlap
    assert ch[-1].end_line == 601


def test_search_text_splits_identifiers():
    t = search_text("report/cutoff.py", "report_date", "def report_date(epochSeconds): pass")
    assert "report_date" in t and " date" in t and "Seconds" in t


def test_rrf_prefers_items_in_both_lists():
    s = rrf([["a", "b", "c"], ["c", "a", "d"]], 60)
    assert max(s, key=s.get) == "a"
    assert s["c"] > s["b"] > s["d"]


def test_normalize_symbol():
    assert normalize_symbol("Report.build") == "report.build" and normalize_symbol(None) is None
