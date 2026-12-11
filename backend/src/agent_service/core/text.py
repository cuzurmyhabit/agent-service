"""Line and pytest node-id helpers shared by indexing, the API, the runner and the prompts."""

from __future__ import annotations

import re

# `path.py::test`, `path.py::Class::test`, optionally `[parameter]`; a parameter may hold spaces and commas.
_BASE = r"[\w.][\w./-]*\.py(?:::\w+)+"
NODE_ID = _BASE + r"(?:\[[^\n]*?\](?=[\s,]|$))?"
_FIND = re.compile(NODE_ID)
_FULL = re.compile(_BASE + r"(?:\[[^\r\n\x00]+\])?")
_FAILED = re.compile(r"\b(FAILED|ERROR)\b")
_OTHER = re.compile(r"\b(PASSED|SKIPPED|XFAIL|XPASS)\b")


def split_lines(text: str) -> list[str]:
    """Lines as Git, editors and `ast` count them. `str.splitlines` also breaks on form feeds and
    U+2028, which would shift every following line number."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]


def is_node_id(value: str) -> bool:
    return _FULL.fullmatch(value) is not None


def failing_node_ids(log: str) -> list[str]:
    """Failing test ids named in a pytest log. A verbose log also names the tests that passed, so
    FAILED/ERROR lines win; without any, lines marked with another result are skipped."""
    lines = log.splitlines()

    def ids(rows: list[str]) -> list[str]:
        return list(dict.fromkeys(m for ln in rows for m in _FIND.findall(ln)))

    return ids([ln for ln in lines if _FAILED.search(ln)]) or ids([ln for ln in lines if not _OTHER.search(ln)])
