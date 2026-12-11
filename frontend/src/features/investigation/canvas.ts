// Pure helpers for the investigation canvas, comparison and impact screens (unit-tested).
import type { ComparisonResult, GraphEdge, GraphNode, NodeKind, Position, Prediction, Validity } from "@/shared/api/types";

/** Column per node kind: the default arrangement reads left → right as evidence → judgement → test → change. */
const COLUMN: Record<NodeKind, number> = { evidence: 0, hypothesis: 1, experiment: 2, observation: 3, patch: 2, approval: 3 };
export const COL_W = 300;
export const ROW_H = 96;

const NODE_W = 240;

/** Saved positions win; nodes without one get the first free slot of their column. */
export function placeNodes(nodes: GraphNode[], saved: Position[]): Map<string, { x: number; y: number }> {
  const out = new Map<string, { x: number; y: number }>();
  const byId = new Map(saved.map((p) => [p.node_id, p]));
  const used: Record<number, number> = {};
  const patchOffset = nodes.filter((n) => n.kind === "experiment").length + nodes.filter((n) => n.kind === "observation").length / 2;
  for (const n of nodes) { const s = byId.get(n.id); if (s) out.set(n.id, { x: s.x, y: s.y }); }
  const taken = (x: number, y: number) => [...out.values()].some((p) => Math.abs(p.x - x) < NODE_W && Math.abs(p.y - y) < ROW_H);
  for (const n of nodes) {
    if (out.has(n.id)) continue;
    const col = COLUMN[n.kind];
    const lane = n.kind === "patch" || n.kind === "approval" ? `${col}b` : `${col}`;
    const key = lane.endsWith("b") ? col + 100 : col;
    const base = lane.endsWith("b") ? Math.ceil(Math.max(patchOffset, 2)) + 1 : 0;
    let row = used[key] ?? 0;
    while (taken(col * COL_W, (base + row) * ROW_H)) row += 1;
    used[key] = row + 1;
    out.set(n.id, { x: col * COL_W, y: (base + row) * ROW_H });
  }
  return out;
}

/** Only edges between nodes the server returned; the canvas never invents relations. */
export function visibleEdges(nodes: GraphNode[], edges: GraphEdge[]): GraphEdge[] {
  const ids = new Set(nodes.map((n) => n.id));
  return edges.filter((e) => ids.has(e.source) && ids.has(e.target));
}

/** Edge emphasis for a selected node: its own edges are focused (label shown), the rest dimmed.
 * Hidden kinds are only filtered from the drawing; the count of server relations is unchanged. */
export function edgeEmphasis(edges: GraphEdge[], selected: string | null, hidden: ReadonlySet<GraphEdge["kind"]>): { edge: GraphEdge; focus: boolean; dim: boolean }[] {
  return edges.filter((e) => !hidden.has(e.kind)).map((e) => {
    const touches = selected !== null && (e.source === selected || e.target === selected);
    return { edge: e, focus: touches, dim: selected !== null && !touches };
  });
}

export const VALIDITY_LABEL: Record<Validity, string> = { reusable: "재사용 가능", needs_review: "재검토 필요", unknown: "알 수 없음" };

export function validityCounts(values: (Validity | null | undefined)[]): Record<Validity, number> {
  const c: Record<Validity, number> = { reusable: 0, needs_review: 0, unknown: 0 };
  for (const v of values) if (v) c[v] += 1;
  return c;
}

export const COMPARABILITY: Record<ComparisonResult["comparability"], [string, string]> = {
  comparable: ["비교 가능", "ok"], incomparable: ["비교 불가", "fail"], unknown: ["판단 불가 · 조건 미확인", "wait"],
};

export const CONCLUSION: Record<ComparisonResult["conclusion"], string> = {
  supports_hypothesis: "한 가설의 예측과만 일치",
  refutes_hypothesis: "예측이 관찰과 어긋남",
  inconclusive: "판별 불가",
  blocked: "결론을 만들지 않음 (비교 차단)",
};

/** Why an experiment could not tell the hypotheses apart. Two that predict the same outcome in every arm never can. */
export function samePredictions(predictions: Record<string, Prediction> | null): boolean {
  const rows = Object.values(predictions ?? {}).map((p) => Object.entries(p).filter(([k]) => k !== "reason").sort().join("|"));
  return rows.length > 1 && rows.every((r) => r === rows[0]);
}

export const REASON_LABEL: Record<string, string> = {
  SOURCE_CHANGED: "원본 내용이 바뀜", DEPENDS_ON_CHANGED: "바뀐 자료에 의존", DEPENDENCIES_INCOMPLETE: "의존 관계를 다 알지 못함",
  DEPENDS_ON_UNKNOWN: "판단할 수 없는 자료에 의존", DEPENDENCY_UNRESOLVED: "의존 자료를 찾지 못함", DEPENDENCY_GRAPH_INVALID: "의존 그래프가 올바르지 않음",
  RUNNER_IMAGE_CHANGED: "실행 이미지가 바뀜", BASE_COMMIT_CHANGED: "기준 커밋이 바뀜 (승인 재확인)", NEW_FILES_IN_TARGET: "새 기준에 처음 보는 파일이 있음",
  RUN_ON_TARGET: "새 기준에서 실행한 결과", REVISION_MISSING: "현재 버전을 찾지 못함",
};

/** Human text for a blocked/mismatched manifest field: `treatment#2.runner_image_digest`. */
export function reasonText(d: { field: string; expected: string | null; actual: string | null }): string {
  const short = (v: string | null) => (v === null ? "없음" : v.length > 24 ? `${v.slice(0, 21)}…` : v);
  return `${d.field}: 기대 ${short(d.expected)} → 실제 ${short(d.actual)}`;
}

/** Outcome grid: arm → repetition outcomes in order (missing = "—"). */
export function outcomeGrid<T extends { arm: string; repetition: number; outcome: string }>(obs: T[], reps = 3): Record<string, string[]> {
  const g: Record<string, string[]> = { control: Array(reps).fill("—"), treatment: Array(reps).fill("—") };
  for (const o of obs) if (g[o.arm] && o.repetition >= 1 && o.repetition <= reps) g[o.arm][o.repetition - 1] = o.outcome;
  return g;
}
