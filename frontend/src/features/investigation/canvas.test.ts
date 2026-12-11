import { describe, expect, it } from "vitest";
import type { GraphNode } from "@/shared/api/types";
import { COL_W, edgeEmphasis, outcomeGrid, placeNodes, reasonText, samePredictions, validityCounts, visibleEdges } from "./canvas";

const n = (id: string, kind: GraphNode["kind"]): GraphNode => ({ id, kind, entity_id: id, label: id, role: null, status_text: "", validity: null, artifact_revision_id: id });

describe("canvas helpers", () => {
  it("keeps saved positions and lays the rest out by kind column", () => {
    const nodes = [n("e1", "evidence"), n("e2", "evidence"), n("h1", "hypothesis"), n("x1", "experiment")];
    const pos = placeNodes(nodes, [{ node_id: "e2", x: 700, y: 900 }]);
    expect(pos.get("e2")).toEqual({ x: 700, y: 900 });
    expect(pos.get("e1")).toEqual({ x: 0, y: 0 });
    expect(pos.get("h1")?.x).toBe(COL_W);
    expect(pos.get("x1")?.x).toBe(2 * COL_W);
  });

  it("does not put a new node on top of one with a saved position", () => {
    const pos = placeNodes([n("h1", "hypothesis"), n("h2", "hypothesis"), n("h3", "hypothesis")], [{ node_id: "h1", x: COL_W, y: 0 }, { node_id: "h2", x: COL_W + 5, y: 100 }]);
    expect(pos.get("h3")!.y).toBeGreaterThanOrEqual(192);
  });

  it("never draws edges to nodes the server did not return", () => {
    const nodes = [n("a", "evidence"), n("b", "hypothesis")];
    expect(visibleEdges(nodes, [{ id: "1", source: "a", target: "b", kind: "supports" }, { id: "2", source: "a", target: "zz", kind: "refutes" }]).map((e) => e.id)).toEqual(["1"]);
  });

  it("focuses the selected node's edges, dims the rest and only hides kinds from the drawing", () => {
    const es = [{ id: "1", source: "a", target: "b", kind: "supports" as const }, { id: "2", source: "c", target: "b", kind: "refutes" as const },
      { id: "3", source: "c", target: "d", kind: "derived_from" as const }];
    expect(edgeEmphasis(es, null, new Set()).map((x) => [x.edge.id, x.focus, x.dim])).toEqual([["1", false, false], ["2", false, false], ["3", false, false]]);
    expect(edgeEmphasis(es, "a", new Set()).map((x) => [x.edge.id, x.focus, x.dim])).toEqual([["1", true, false], ["2", false, true], ["3", false, true]]);
    expect(edgeEmphasis(es, null, new Set(["derived_from"])).map((x) => x.edge.id)).toEqual(["1", "2"]);
  });

  it("counts validity and formats reasons", () => {
    expect(validityCounts(["reusable", "needs_review", null, "needs_review"])).toEqual({ reusable: 1, needs_review: 2, unknown: 0 });
    expect(reasonText({ field: "treatment#2.runner_image_digest", expected: "sha256:" + "a".repeat(64), actual: null })).toBe(
      "treatment#2.runner_image_digest: 기대 sha256:aaaaaaaaaaaaaa… → 실제 없음");
  });

  it("builds the outcome grid per arm and repetition", () => {
    expect(outcomeGrid([{ arm: "control", repetition: 2, outcome: "failed" }, { arm: "treatment", repetition: 1, outcome: "passed" }])).toEqual({
      control: ["—", "failed", "—"], treatment: ["passed", "—", "—"] });
  });
});

describe("samePredictions", () => {
  it("compares outcomes per arm and ignores the written reason", () => {
    const a = { "Asia/Seoul": "fail", UTC: "pass", reason: "x" }, b = { UTC: "pass", "Asia/Seoul": "fail", reason: "y" };
    expect(samePredictions({ H1: a, H2: b })).toBe(true);
    expect(samePredictions({ H1: a, H2: { ...b, UTC: "fail" } })).toBe(false);
    expect(samePredictions({ H1: a })).toBe(false);
    expect(samePredictions(null)).toBe(false);
  });
});
