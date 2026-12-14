import { describe, expect, it } from "vitest";
import type { RunEvent } from "@/shared/api/types";
import { fitLog, mergeEvents, parseTestIds, phaseLabel, progressSteps, reportSummary, runHeadline, testIdsFromLog, snapshotLabel } from "./runs";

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
  it("keeps class methods and parameters whole", () => {
    expect(testIdsFromLog("FAILED tests/t.py::TestA::test_b - x\nFAILED tests/t.py::test_c[a b, 1-x] - y\nERROR tests/t.py::test_d")).toEqual([
      "tests/t.py::TestA::test_b", "tests/t.py::test_c[a b, 1-x]", "tests/t.py::test_d"]);
    expect(parseTestIds("t.py::c[a, b], t.py::d")).toEqual(["t.py::c[a, b]", "t.py::d"]);
  });
  it("does not list passed tests of a verbose log as failing", () => {
    expect(testIdsFromLog("tests/t.py::test_ok PASSED [ 50%]\ntests/t.py::test_bad FAILED [100%]")).toEqual(["tests/t.py::test_bad"]);
    expect(testIdsFromLog("tests/t.py::test_ok PASSED\n_ tests/t.py::test_x _")).toEqual(["tests/t.py::test_x"]);
  });
});

describe("fitLog", () => {
  it("keeps the end of a long log, from a line start, and reports what was dropped", () => {
    expect(fitLog("abc\0", 10)).toEqual({ text: "abc", dropped: 0 });
    expect(fitLog("first line\nsecond\nFAILED x", 12)).toEqual({ text: "FAILED x", dropped: 18 });
  });
});

describe("snapshotLabel", () => {
  it("adds the folder only when repositories share a name", () => {
    const r = (id: string, display_name: string) => ({ id, display_name, source_path: `/${id}`, created_at: "" });
    const s = { id: "s", repository_id: "a", commit: "1797964606ab", source_tree_hash: "", created_at: "", index_status: "ready" as const };
    expect(snapshotLabel(r("a", "tz"), s, [r("a", "tz"), r("b", "unit")])).toBe("tz · 1797964");
    expect(snapshotLabel(r("a", "tz"), s, [r("a", "tz"), r("b", "tz")])).toBe("tz · 1797964 · /a");
  });
});

describe("phaseLabel", () => {
  it("names the steps for people and keeps unknown ones visible", () => {
    expect(phaseLabel("await_approval")).toBe("승인 대기");
    expect(phaseLabel("new_step")).toBe("new_step");
  });
});

describe("reportSummary", () => {
  it("reads the diagnosis sentence and the primary hypothesis", () => {
    const r = ["[가짜 모델 출력] x", "진단: 원인 후보 (실험·수정 검증 전)", "", "cutoff가 UTC로 계산됨", "", "주요 가설 H2: tz 인자 누락", "인용 근거:"].join("\n");
    expect(reportSummary(r)).toEqual({ summary: "cutoff가 UTC로 계산됨", primary: "H2", label: "tz 인자 누락" });
  });
  it("is empty for no report", () => {
    expect(reportSummary(null)).toEqual({ summary: "", primary: null, label: null });
  });
});

describe("runHeadline", () => {
  it("never calls an unapplied patch fixed", () => {
    expect(runHeadline("completed", "validation_failed").title).not.toContain("반영");
    expect(runHeadline("waiting_approval", "validated_waiting_review").next).toContain("승인 전에는 원본이 그대로");
    expect(runHeadline("completed", "applied").tone).toBe("ok");
  });
});

describe("progressSteps", () => {
  const s = (...a: Parameters<typeof progressSteps>) => progressSteps(...a).map((x) => x.state).join(",");
  it("follows the phase while running", () => {
    expect(s("running", "retrieve", null)).toBe("now,todo,todo,todo");
    expect(s("running", "validate_edit", null)).toBe("done,now,todo,todo");
    expect(s("waiting_approval", "await_approval", "validated_waiting_review")).toBe("done,done,now,todo");
  });
  it("says where a finished run stopped", () => {
    expect(s("completed", "finalize", "validation_failed")).toBe("done,stop,skip,skip");
    expect(s("completed", "finalize", "applied")).toBe("done,done,done,done");
    expect(s("inconclusive", "finalize", null)).toBe("stop,skip,skip,skip");
  });
});
