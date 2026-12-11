"""Current-base validity over the immutable ArtifactRevision DAG. Pure.

Start from what actually changed between the run's snapshot and the target snapshot (source
content by logical key, environment such as the locked runner image, the base commit) and
propagate along *recorded* dependencies only — never along canvas edges or the execution loop.

* a revision depending on a changed source/revision → needs_review (reason + changed sources);
* dependencies_complete=false, or depending on something unknown → unknown (VALID-03: not safe);
* otherwise → reusable.
Patches and approvals are bound to base_commit: a different target commit always needs review
(an approval is never carried over automatically). Past hypothesis *status* is not touched;
validity is a separate, current-base judgement.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ORDER = {"reusable": 0, "unknown": 1, "needs_review": 2}


@dataclass(frozen=True)
class Rev:
    id: str
    entity_id: str
    kind: str
    created_seq: int
    deps: tuple[str, ...]
    complete: bool


@dataclass
class Judgement:
    validity: str = "reusable"
    reasons: list[str] = field(default_factory=list)
    changed_sources: list[str] = field(default_factory=list)   # SourceVersion ids (old base) that changed

    def raise_to(self, v: str, reason: str) -> None:
        if ORDER[v] > ORDER[self.validity]:
            self.validity = v
        if reason not in self.reasons:
            self.reasons.append(reason)


@dataclass(frozen=True)
class Change:
    """changed_source_revs: source ArtifactRevision id → old SourceVersion id (content differs or file removed)."""
    changed_source_revs: dict[str, str]
    commit_changed: bool
    runner_changed: bool


def check_dag(revs: list[Rev]) -> list[str]:
    """Problems in the recorded graph (self, missing, future, cycle). Storage already rejects them
    (VALID-06); this re-checks what it is given so a bad graph is never trusted silently."""
    by_id = {r.id: r for r in revs}
    problems = []
    for r in revs:
        for d in r.deps:
            if d == r.id:
                problems.append(f"self:{r.id}")
            elif d in by_id and by_id[d].created_seq >= r.created_seq:
                problems.append(f"future:{r.id}->{d}")
    return problems


def assess(revs: list[Rev], current: dict[str, str], change: Change) -> dict[str, Judgement]:
    """revs: every revision reachable from the run (sources included). current: entity_id → the
    entity's current revision id. Returns entity_id → Judgement for the current revisions."""
    by_id = {r.id: r for r in revs}
    problems = set(p.split(":")[1].split("->")[0] for p in check_dag(revs))
    memo: dict[str, Judgement] = {}
    for r in sorted(revs, key=lambda r: r.created_seq):   # parents are strictly older → one pass
        j = Judgement()
        if r.id in change.changed_source_revs:
            j.raise_to("needs_review", "SOURCE_CHANGED")
            j.changed_sources.append(change.changed_source_revs[r.id])
        if not r.complete:
            j.raise_to("unknown", "DEPENDENCIES_INCOMPLETE")
        if r.id in problems:
            j.raise_to("unknown", "DEPENDENCY_GRAPH_INVALID")
        for d in r.deps:
            pj = memo.get(d)
            if pj is None:
                if d not in by_id:
                    j.raise_to("unknown", "DEPENDENCY_UNRESOLVED")
                continue
            if pj.validity == "needs_review":
                j.raise_to("needs_review", "DEPENDS_ON_CHANGED")
            elif pj.validity == "unknown":
                j.raise_to("unknown", "DEPENDS_ON_UNKNOWN")
            for c in pj.changed_sources:
                if c not in j.changed_sources:
                    j.changed_sources.append(c)
        if r.kind in ("experiment", "observation") and change.runner_changed:
            j.raise_to("needs_review", "RUNNER_IMAGE_CHANGED")
        if r.kind in ("patch", "approval") and change.commit_changed:
            j.raise_to("needs_review", "BASE_COMMIT_CHANGED")
        memo[r.id] = j
    out = {}
    for entity, rev in current.items():
        out[entity] = memo.get(rev) or Judgement("unknown", ["REVISION_MISSING"])
    return out
