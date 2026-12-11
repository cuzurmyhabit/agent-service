import type { PatchStatus, RunEvent, RunStatus } from "@/shared/api/types";

/** Label and dot class per run status: colour + shape + text, never colour alone. */
export const RUN_STATUS: Record<RunStatus, [string, string]> = {
  queued: ["대기", "wait"],
  running: ["조사 중", "live"],
  waiting_input: ["입력 필요", "wait"],
  waiting_approval: ["승인 대기", "wait"],
  cancelling: ["취소 중", "wait"],
  completed: ["원인 후보 (미검증)", "ok"],
  inconclusive: ["근거 부족", "idle"],
  cancelled: ["취소됨", "idle"],
  failed: ["실패", "fail"],
};

/** Completed runs say what actually happened to the patch (never "fixed" unless applied after approval). */
export function runLabel(status: RunStatus, patch: PatchStatus | null): [string, string] {
  if (status === "completed" && patch === "applied") return ["검증·승인 후 반영", "ok"];
  if (status === "completed" && patch === "rejected") return ["원인 후보 · 수정 거절", "idle"];
  if (status === "completed" && patch === "validation_failed") return ["원인 후보 · 수정 검증 실패", "idle"];
  if (status === "waiting_approval" && patch === "approved") return ["승인됨 · 반영 대기", "wait"];
  return RUN_STATUS[status];
}

export const TERMINAL: RunStatus[] = ["completed", "inconclusive", "cancelled", "failed"];
export const isTerminal = (s: RunStatus) => TERMINAL.includes(s);

/** SSE may redeliver after reconnect: keep one copy per event_id, ordered by seq (REC-02). */
export function mergeEvents(current: RunEvent[], incoming: RunEvent[]): RunEvent[] {
  if (!incoming.length) return current;
  const seen = new Set(current.map((e) => e.event_id));
  const fresh = incoming.filter((e) => !seen.has(e.event_id) && (seen.add(e.event_id), true));
  if (!fresh.length) return current;
  return [...current, ...fresh].sort((a, b) => a.seq - b.seq);
}

/** Test ids from a free-text box: one per line or comma separated, de-duplicated. */
export function parseTestIds(text: string): string[] {
  return [...new Set(text.split(/[\n,]/).map((t) => t.trim()).filter(Boolean))];
}

/** Pull `path::name` test ids out of a pasted pytest log (user can edit the result). */
export function testIdsFromLog(log: string): string[] {
  return [...new Set([...log.matchAll(/\b([\w./-]+\.py::[\w[\]./-]+)/g)].map((m) => m[1]))];
}
