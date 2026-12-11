"""Chunking for the local index.

Boundaries: Python functions/classes (ast), Markdown headings, otherwise line windows.
Sizes are measured in **E5 tokens** of the full passage input (prefix + metadata + body):
target 220, max 384 body tokens, 32-token overlap when a unit must be split.
These counts are never used as generation-model token counts.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass

from agent_service.core.text import split_lines

TARGET = 220
MAX = 384
OVERLAP = 32
MAX_LINE_CHARS = 8000   # a single longer line (minified data) is stored and searched by its beginning only


@dataclass(frozen=True)
class Chunk:
    path: str
    kind: str
    symbol: str | None
    start_line: int
    end_line: int
    body: str


def normalize_symbol(symbol: str | None) -> str | None:
    """`report_date` → `report date report_date` style token for exact lookups (underscores kept)."""
    if not symbol:
        return None
    return symbol.lower()


def search_text(path: str, symbol: str | None, body: str) -> str:
    """Text fed to to_tsvector('simple'): adds split forms of identifiers so `report_date`
    is findable as `report`, `date` and `report_date`."""
    idents = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", body + " " + path + " " + (symbol or "")))
    split = {p for i in idents if "_" in i for p in i.split("_") if len(p) > 1}
    camel = {w for i in idents for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", i) if len(w) > 1}
    return " ".join([path.replace("/", " ").replace(".", " "), symbol or "", body, " ".join(sorted(split | camel))])


def _units_python(text: str) -> list[tuple[str | None, int, int]]:
    lines = split_lines(text)
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):   # not parseable: plain line windows
        return [(None, 1, max(1, len(lines)))]
    units: list[tuple[str | None, int, int]] = []
    covered_until = 0
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            end = node.end_lineno or node.lineno
            if start - 1 > covered_until:
                units.append((None, covered_until + 1, start - 1))
            if isinstance(node, ast.ClassDef):
                methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                head_end = (min(m.lineno for m in methods) - 1) if methods else end
                units.append((node.name, start, max(start, head_end)))
                for m in methods:
                    ms = min([d.lineno for d in m.decorator_list] + [m.lineno])
                    units.append((f"{node.name}.{m.name}", ms, m.end_lineno or m.lineno))
            else:
                units.append((node.name, start, end))
            covered_until = end
    if covered_until < len(lines):
        units.append((None, covered_until + 1, len(lines)))
    return [(s, a, b) for s, a, b in units if any(lines[i].strip() for i in range(a - 1, b))]


def _units_markdown(text: str) -> list[tuple[str | None, int, int]]:
    lines = split_lines(text)
    heads = [i for i, line in enumerate(lines) if re.match(r"^#{1,6}\s", line)]
    if not heads or heads[0] != 0:
        heads = [0] + heads
    units = []
    for k, start in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        title = lines[start].lstrip("#").strip() if lines and re.match(r"^#{1,6}\s", lines[start]) else None
        units.append((title, start + 1, max(start + 1, end)))
    return [(s, a, b) for s, a, b in units if any(lines[i].strip() for i in range(a - 1, b))]


def _split(lines: list[str], symbol: str | None, start: int, end: int, count: Callable[[str], int]) -> list[tuple[str | None, int, int]]:
    """Greedy line windows ≤ MAX tokens aiming for TARGET, with ~OVERLAP tokens of overlap."""
    out = []
    i = start
    while i <= end:
        j = i
        while j + 1 <= end and count("\n".join(lines[i - 1 : j + 1])) <= TARGET:
            j += 1
        while j > i and count("\n".join(lines[i - 1 : j])) > MAX:
            j -= 1
        out.append((symbol, i, j))
        if j >= end:
            break
        back = j
        while back > i and count("\n".join(lines[back - 1 : j])) < OVERLAP:
            back -= 1
        i = max(i + 1, back)
    return out


def chunk_file(path: str, kind: str, text: str, count_tokens: Callable[[str], int]) -> list[Chunk]:
    lines = [ln[:MAX_LINE_CHARS] for ln in split_lines(text)]
    if not lines:
        return []
    if path.endswith(".py"):
        units = _units_python(text)
    elif path.endswith((".md", ".rst")):
        units = _units_markdown(text)
    else:
        units = [(None, 1, len(lines))]
    chunks: list[Chunk] = []
    for symbol, a, b in units:
        while a < b and not lines[a - 1].strip():
            a += 1
        while b > a and not lines[b - 1].strip():
            b -= 1
        body = "\n".join(lines[a - 1 : b])
        pieces = [(symbol, a, b)] if count_tokens(body) <= MAX else _split(lines, symbol, a, b, count_tokens)
        for sym, s, e in pieces:
            chunks.append(Chunk(path, kind, sym, s, e, "\n".join(lines[s - 1 : e])))
    return chunks
