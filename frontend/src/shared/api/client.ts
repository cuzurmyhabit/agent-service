import type { Approval, ChatEvent, ChatTurn, CanvasLayout, ErrorEnvelope, Experiment, ExperimentPreview, ExperimentView, GraphSnapshot, Impact, PatchView, SourceUsage, Health, Job, Repository, RunDetail, RunListItem, RunSummary, SearchResult, Snapshot, SnapshotDetail, SourceContent } from "./types";

export class ApiError extends Error {
  constructor(public status: number, public envelope: ErrorEnvelope | null) {
    super(envelope?.message ?? `HTTP ${status}`);
  }
}

const PREFIX = "/api/v1";

/** A proxy or a crashed server may answer with plain text: treat that as "no envelope", not as a parse error. */
export function parseBody(text: string): unknown {
  if (!text) return null;
  try { return JSON.parse(text); } catch { return null; }
}
const envelope = (b: unknown) => (b && typeof b === "object" && "code" in b ? (b as ErrorEnvelope) : null);

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(PREFIX + path, { signal, headers: { Accept: "application/json" }, credentials: "same-origin" });
  const text = await res.text();
  const body = parseBody(text);
  if (!res.ok) throw new ApiError(res.status, envelope(body));
  return body as T;
}

/** Sent after every accepted command, so the top bar does not show "idle" until its next poll. */
export const WROTE = "agent-service:wrote";

async function postJson<T>(path: string, body: unknown, idempotencyKey: string, method: "POST" | "PUT" = "POST"): Promise<T> {
  const res = await fetch(PREFIX + path, {
    method,
    headers: { "Content-Type": "application/json", Accept: "application/json", "Idempotency-Key": idempotencyKey },
    body: JSON.stringify(body ?? {}),
    credentials: "same-origin",
  });
  const text = await res.text();
  const parsed = parseBody(text);
  if (!res.ok) throw new ApiError(res.status, envelope(parsed));
  if (method === "POST") window.dispatchEvent(new Event(WROTE));
  return parsed as T;
}

/** One key per user intent; reusing it on retry returns the same command result. */
export const newKey = () => `ui-${crypto.randomUUID()}`;

export const api = {
  health: (signal?: AbortSignal) => getJson<Health>("/health", signal),
  repositories: () => getJson<Repository[]>("/repositories"),
  createRepository: (source_path: string, display_name: string, key: string) =>
    postJson<Repository>("/repositories", { source_path, display_name }, key),
  createSnapshot: (repositoryId: string, revision: string, key: string) =>
    postJson<Snapshot>(`/repositories/${repositoryId}/snapshots`, { revision }, key),
  snapshot: (id: string) => getJson<SnapshotDetail>(`/snapshots/${id}`),
  indexSnapshot: (id: string, key: string) => postJson<Job>(`/snapshots/${id}/index`, {}, key),
  job: (id: string) => getJson<Job>(`/jobs/${id}`),
  search: (snapshotId: string, q: string, limit = 6) =>
    getJson<SearchResult>(`/snapshots/${snapshotId}/search?q=${encodeURIComponent(q)}&limit=${limit}`),
  runs: () => getJson<RunListItem[]>("/runs"),
  run: (id: string) => getJson<RunDetail>(`/runs/${id}`),
  createRun: (snapshot_id: string, log_text: string, test_ids: string[], key: string) =>
    postJson<RunSummary>("/runs", { snapshot_id, log_text, test_profile_id: "pytest_sample_v1", test_ids }, key),
  cancelRun: (id: string, expected_run_revision: number, key: string) =>
    postJson<RunSummary>(`/runs/${id}/cancel`, { expected_run_revision }, key),
  resumeRun: (id: string, expected_run_revision: number, input_text: string, key: string) =>
    postJson<Job>(`/runs/${id}/resume`, { expected_run_revision, input_text }, key),
  eventsUrl: (id: string, after = 0) => `${PREFIX}/runs/${id}/events${after ? `?after=${after}` : ""}`,
  patch: (id: string) => getJson<PatchView>(`/patches/${id}`),
  reviewPatch: (id: string, body: { decision: "approve" | "reject"; scope: "apply_working_tree"; expected_patch_hash: string;
    expected_capsule_hash: string; expected_base_commit: string; expected_run_revision: number }, key: string) =>
    postJson<Approval>(`/patches/${id}/approvals`, body, key),
  applyPatch: (id: string, body: { approval_id: string; expected_patch_hash: string; expected_capsule_hash: string }, key: string) =>
    postJson<Job>(`/patches/${id}/apply`, body, key),
  graph: (runId: string, target?: string) => getJson<GraphSnapshot>(`/runs/${runId}/graph${target ? `?target_snapshot_id=${target}` : ""}`),
  saveLayout: (runId: string, layout: CanvasLayout, key: string) => postJson<CanvasLayout>(`/runs/${runId}/layout`, layout, key, "PUT"),
  experimentPreview: (runId: string, ids: string[]) => getJson<ExperimentPreview>(`/runs/${runId}/experiment-preview?hypothesis_ids=${ids.join(",")}`),
  createExperiment: (runId: string, hypothesis_ids: string[], expected_run_revision: number, key: string) =>
    postJson<Experiment>(`/runs/${runId}/experiments`, { hypothesis_ids, intervention: "timezone", expected_run_revision }, key),
  experiment: (id: string) => getJson<ExperimentView>(`/experiments/${id}`),
  impact: (runId: string, target: string) => getJson<Impact>(`/runs/${runId}/impact?target_snapshot_id=${target}`),
  revalidate: (runId: string, target_snapshot_id: string, expected_run_revision: number, key: string) =>
    postJson<Job>(`/runs/${runId}/revalidations`, { target_snapshot_id, expected_run_revision }, key),
  rebasePatch: (id: string, target_snapshot_id: string, expected_patch_hash: string, key: string) =>
    postJson<RunSummary>(`/patches/${id}/rebase`, { target_snapshot_id, expected_patch_hash }, key),
  sourceUsage: (runId: string) => getJson<SourceUsage>(`/runs/${runId}/source-usage`),
  source: (id: string, start?: number, end?: number) =>
    getJson<SourceContent>(`/sources/${id}/content${start ? `?start_line=${start}${end ? `&end_line=${end}` : ""}` : ""}`),
};

const SHOW_VALUE = new Set(["VALIDATION_FAILED", "NOT_FOUND", "SOURCE_DIRTY", "MODEL_MISSING", "MODEL_UNAVAILABLE", "DATABASE_NOT_READY"]);

export function errorText(e: unknown): string {
  if (e instanceof ApiError) {
    if (!e.envelope) return `서버가 요청을 처리하지 못했어요 (HTTP ${e.status})`;
    const { code, message, details } = e.envelope;
    const value = SHOW_VALUE.has(code) ? details.find((d) => d.actual)?.actual?.trim() : undefined;
    return `${message}${value ? ` — ${value.slice(0, 160)}` : ""} (${code})`;
  }
  if (e instanceof TypeError) return "API 서버에 연결할 수 없어요. `make start`로 켜져 있는지 확인하세요.";
  return e instanceof Error ? e.message : "알 수 없는 오류";
}

/** Chat answers stream as server-sent events over a POST, so EventSource cannot be used: read the body.
 * Errors found before the stream starts (model not ready, bad request) come back as an envelope. */
export async function chatStream(body: { messages: ChatTurn[]; snapshot_id?: string }, signal: AbortSignal, on: (e: ChatEvent) => void): Promise<void> {
  const res = await fetch(PREFIX + "/chat", {
    method: "POST", signal, credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) throw new ApiError(res.status, envelope(parseBody(await res.text())));
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += value;
    let cut: number;
    while ((cut = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, cut); buf = buf.slice(cut + 2);
      for (const line of block.split("\n")) {
        if (!line.startsWith("data: ")) continue;
        const e = parseBody(line.slice(6));
        if (e && typeof e === "object" && "type" in e) on(e as ChatEvent);
      }
    }
  }
}
