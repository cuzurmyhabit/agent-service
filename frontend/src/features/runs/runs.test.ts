import { describe, expect, it } from "vitest";
import type { RunEvent } from "@/shared/api/types";
import { mergeEvents, parseTestIds, testIdsFromLog } from "./runs";

const ev = (seq: number): RunEvent => ({
  event_id: `r:${seq}`, run_id: "r", seq, state_revision: seq, type: "run.phase_changed", timestamp: "", entity_refs: [],
  payload: { message: `m${seq}`, entity_id: null, entity_kind: null, reason_code: null, changed_ids: [] },
});

describe("mergeEvents", () => {
  it("drops redelivered events and keeps seq order", () => {
    const a = mergeEvents([], [ev(1), ev(2)]);
    const b = mergeEvents(a, [ev(2), ev(4), ev(3), ev(3)]);
    expect(b.map((e) => e.seq)).toEqual([1, 2, 3, 4]);
    expect(mergeEvents(b, [ev(1)])).toBe(b);
  });
});

describe("test ids", () => {
  it("parses lists and extracts ids from a pytest log", () => {
    expect(parseTestIds("a.py::x, b.py::y\na.py::x\n")).toEqual(["a.py::x", "b.py::y"]);
    expect(testIdsFromLog("FAILED tests/test_report.py::test_daily_cutoff - boom\nFAILED tests/test_report.py::test_b")).toEqual([
      "tests/test_report.py::test_daily_cutoff", "tests/test_report.py::test_b",
    ]);
  });
});
