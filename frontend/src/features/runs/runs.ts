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

const PHASE: Record<string, string> = {
  queued: "대기", prepare: "준비", retrieve: "자료 찾기", hypothesize: "가설 세우기", decide: "다음 행동 고르기", execute: "확인 중", await_input: "답변 대기",
  diagnose: "원인 정리", propose_edit: "수정안 만들기", validate_edit: "수정안 검증", await_approval: "승인 대기", approved: "승인됨", approval_stale: "승인 만료", apply_queued: "원본 반영 대기", apply_edit: "원본 반영",
  rebase_edit: "새 기준에 다시 적용", finalize: "마무리", cancelled: "취소됨",
};
/** Step name for people; an unknown one is shown as it is. */
export const phaseLabel = (phase: string) => PHASE[phase] ?? phase;

/** The server's report starts with a verdict line, a blank line and the diagnosis sentence, then
 * `주요 가설 H2: label`. The result view shows these first; the whole text stays one click away. */
export function reportSummary(report: string | null): { summary: string; primary: string | null; label: string | null } {
  const lines = (report ?? "").split("\n").filter((l) => !l.startsWith("[가짜 모델 출력]"));
  const head = lines.findIndex((l) => l.startsWith("진단:"));
  const summary = head < 0 ? "" : (lines.slice(head + 1).find((l) => l.trim()) ?? "").trim();
  const m = lines.map((l) => l.match(/^주요 가설 (H\d+): ?(.*)$/)).find(Boolean);
  return { summary: summary.startsWith("주요 가설") ? "" : summary, primary: m?.[1] ?? null, label: m?.[2]?.trim() || null };
}

export type Tone = "live" | "wait" | "ok" | "fail" | "idle";
/** One plain sentence for where a run stands and what the person should do next. */
export function runHeadline(status: RunStatus, patch: PatchStatus | null): { title: string; next: string; tone: Tone } {
  if (status === "queued") return { title: "곧 시작해요", next: "앞선 작업이 끝나면 바로 조사를 시작해요.", tone: "live" };
  if (status === "running") return { title: "원인을 찾는 중이에요", next: "로그와 코드를 읽고, 격리된 곳에서 실패를 재현해 봐요. 이 화면을 닫아도 계속돼요.", tone: "live" };
  if (status === "waiting_input") return { title: "물어볼 것이 있어요", next: "아래 질문에 답하면 이어서 조사해요.", tone: "wait" };
  if (status === "cancelling") return { title: "취소하는 중이에요", next: "실행 중인 모델과 테스트가 멈추면 끝나요.", tone: "wait" };
  if (status === "waiting_approval" && patch === "approved") return { title: "승인했어요. 반영만 남았어요", next: "원본에 반영을 누르면 파일이 바뀌어요. 커밋은 하지 않아요.", tone: "wait" };
  if (status === "waiting_approval") return { title: "수정안이 테스트를 통과했어요", next: "바뀌는 코드와 테스트 결과를 보고 승인해 주세요. 승인 전에는 원본이 그대로예요.", tone: "wait" };
  if (status === "completed" && patch === "applied") return { title: "수정안을 원본에 반영했어요", next: "커밋·stage는 하지 않았어요. git으로 변경을 확인하세요.", tone: "ok" };
  if (status === "completed" && patch === "rejected") return { title: "수정안을 거절했어요", next: "원본은 그대로예요. 원인 후보와 근거는 아래에 남아 있어요.", tone: "idle" };
  if (status === "completed" && patch === "validation_failed") return { title: "원인 후보는 찾았지만, 수정안이 테스트를 통과하지 못했어요", next: "원인과 근거를 보고 직접 고치거나, 로그를 보태 다시 조사해 보세요.", tone: "idle" };
  if (status === "completed") return { title: "원인 후보를 찾았어요", next: "아직 검증된 수정은 아니에요. 원인과 근거를 확인하세요.", tone: "ok" };
  if (status === "inconclusive") return { title: "근거가 부족해 결론을 내리지 못했어요", next: "무엇이 부족했는지 아래에 적었어요. 더 긴 로그로 다시 시도해 보세요.", tone: "idle" };
  if (status === "cancelled") return { title: "조사를 취소했어요", next: "원본은 그대로예요.", tone: "idle" };
  return { title: "조사가 중단됐어요", next: "아래 오류를 확인하세요.", tone: "fail" };
}

export type StepState = "done" | "now" | "todo" | "stop" | "skip";
const STEP_OF: Record<string, number> = {
  queued: 0, prepare: 0, retrieve: 0, hypothesize: 0, decide: 0, execute: 0, await_input: 0, diagnose: 0,
  propose_edit: 1, validate_edit: 1, rebase_edit: 1, await_approval: 2, approved: 2, approval_stale: 2, apply_queued: 3, apply_edit: 3,
};
/** Four steps a person understands: find the cause, test a fix, approve, apply. */
export function progressSteps(status: RunStatus, phase: string, patch: PatchStatus | null): { label: string; state: StepState }[] {
  const labels = ["원인 찾기", "수정안 검증", "승인", "원본 반영"];
  let states: StepState[];
  if (!isTerminal(status)) {
    const at = status === "waiting_approval" ? (patch === "approved" ? 3 : 2) : (STEP_OF[phase] ?? 0);
    states = labels.map((_, i) => (i < at ? "done" : i === at ? "now" : "todo"));
  } else if (patch === "applied") states = ["done", "done", "done", "done"];
  else if (patch === "rejected" || patch === "stale") states = ["done", "done", "stop", "skip"];
  else if (patch === "validation_failed" || patch === "proposed") states = ["done", "stop", "skip", "skip"];
  else if (status === "completed") states = ["done", "skip", "skip", "skip"];
  else states = ["stop", "skip", "skip", "skip"];
  return labels.map((label, i) => ({ label, state: states[i] }));
}
