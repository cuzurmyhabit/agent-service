import type { PatchStatus, Repository, RunEvent, RunStatus, Snapshot } from "@/shared/api/types";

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

/** pytest node id: `path.py::name`, `path.py::Class::name`, with an optional `[parameter]` that may hold spaces and commas. */
const NODE_ID = /[\w./-]+\.py(?:::\w+)+(?:\[[^\n]*?\](?=[\s,]|$))?/g;
export const MAX_TEST_IDS = 20;
export const MAX_LOG = 65536;

/** Test ids from a free-text box: one per line or comma separated (commas inside `[...]` belong to the id). */
export function parseTestIds(text: string): string[] {
  return [...new Set(text.split(/\n|,(?![^[\n]*\])/).map((t) => t.trim()).filter(Boolean))];
}

/** Pull failing test ids out of a pasted pytest log (user can edit the result). A verbose log also names
 * the tests that passed, so FAILED/ERROR lines win; without any, lines marked as passed are skipped. */
export function testIdsFromLog(log: string): string[] {
  const lines = log.split("\n");
  const ids = (ls: string[]) => [...new Set(ls.flatMap((l) => l.match(NODE_ID) ?? []))];
  const failed = ids(lines.filter((l) => /\b(FAILED|ERROR)\b/.test(l)));
  return failed.length ? failed : ids(lines.filter((l) => !/\b(PASSED|SKIPPED|XFAIL|XPASS)\b/.test(l)));
}

/** The API takes 64K characters. pytest prints failures last, so a longer log keeps its end, from a line start. */
export function fitLog(text: string, max = MAX_LOG): { text: string; dropped: number } {
  const clean = text.replaceAll("\0", "");
  if (clean.length <= max) return { text: clean, dropped: 0 };
  const tail = clean.slice(-max);
  const nl = tail.indexOf("\n");
  const kept = nl >= 0 && nl < max / 2 ? tail.slice(nl + 1) : tail;
  return { text: kept, dropped: clean.length - kept.length };
}

/** Time only for today, date and time otherwise. */
export function when(iso: string, now = new Date()): string {
  const d = new Date(iso);
  const time = d.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === now.toDateString() ? time : `${d.getMonth() + 1}월 ${d.getDate()}일 ${time}`;
}

/** Repositories may share a name (and a commit, when one is a copy): then the folder tells them apart. */
export const snapshotLabel = (r: Repository, s: Snapshot, all: Repository[]) =>
  `${r.display_name} · ${s.commit.slice(0, 7)}${all.filter((x) => x.display_name === r.display_name).length > 1 ? ` · ${r.source_path}` : ""}`;

export const repoName = (repos: Repository[], snapshotId: string) =>
  repos.find((r) => (r.snapshots ?? []).some((s) => s.id === snapshotId))?.display_name ?? "";
