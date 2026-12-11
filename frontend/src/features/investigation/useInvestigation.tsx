// Shared by the canvas, comparison and impact screens: selected run, its detail and live refresh.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorText } from "@/shared/api/client";
import type { Repository, RunDetail, RunEvent, RunListItem } from "@/shared/api/types";
import { repoName, runLabel, when } from "@/features/runs/runs";

export const short = (h: string, n = 7) => h.slice(0, n);
export const HSTATUS: Record<string, string> = { proposed: "제안", supported: "지지됨", refuted: "반증됨", inconclusive: "판별 불가" };
export const OUTCOME: Record<string, string> = { passed: "통과", failed: "실패", timeout: "시간 초과", resource_limit: "자원 제한", infrastructure_error: "실행 오류", "—": "—" };

export function useRunParam(): [string | null, (id: string) => void] {
  const [id, setId] = useState<string | null>(() => new URLSearchParams(location.search).get("run"));
  const set = useCallback((v: string) => {
    const q = new URLSearchParams(location.search); q.set("run", v);
    history.replaceState(null, "", `?${q.toString()}${location.hash}`); setId(v);
  }, []);
  return [id, set];
}

/** Follow one run's event stream. The server replays stored events and closes; once nothing is running
 * for the run, the browser's reconnect gets a 204 and stops. Another refusal (API or DB restarting)
 * also closes an EventSource for good, so ask which one it was and reopen in that case. */
export function followEvents(runId: string, after: number, on: { event: (e: RunEvent) => void; live?: (v: boolean) => void; end?: () => void }) {
  let es: EventSource, seq = after, stopped = false, t: number | undefined;
  const open = () => {
    es = new EventSource(api.eventsUrl(runId, seq));
    es.onopen = () => on.live?.(true);
    es.onmessage = (m) => { const e = JSON.parse(m.data) as RunEvent; seq = Math.max(seq, e.seq); on.event(e); };
    es.onerror = async () => {
      on.live?.(false);
      if (es.readyState !== EventSource.CLOSED) return;   // the browser reconnects by itself
      const status = await fetch(api.eventsUrl(runId, seq)).then((r) => { void r.body?.cancel(); return r.status; }, () => 0);
      if (stopped) return;
      if (status === 204 || status === 404) on.end?.();
      else t = window.setTimeout(open, 3000);
    };
  };
  open();
  return () => { stopped = true; window.clearTimeout(t); es.close(); };
}

/** Re-read on any server event for this run (the DB stays the source of truth; SSE is only a nudge).
 * `rev` (state revision) reopens a stream that had ended, e.g. after an experiment on a finished run. */
export function useRunEvents(runId: string | null, onEvent: () => void, rev?: number) {
  const pos = useRef({ run: runId, seq: 0, ended: false });
  const [gen, setGen] = useState(0);
  useEffect(() => { if (pos.current.ended) { pos.current.ended = false; setGen((g) => g + 1); } }, [rev]);
  useEffect(() => {
    if (!runId) return;
    if (pos.current.run !== runId) pos.current = { run: runId, seq: 0, ended: false };
    const at = pos.current;
    let t: number | undefined;
    const stop = followEvents(runId, at.seq, {
      event: (e) => { at.seq = Math.max(at.seq, e.seq); window.clearTimeout(t); t = window.setTimeout(onEvent, 300); },
      end: () => { at.ended = true; },
    });
    return () => { stop(); window.clearTimeout(t); };
  }, [runId, onEvent, gen]);
}

export function RunPicker({ runs, repos, value, onChange }: { runs: RunListItem[]; repos: Repository[]; value: string | null; onChange: (id: string) => void }) {
  return (
    <label className="inline">조사
      <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
        {!value && <option value="">조사를 고르세요</option>}
        {runs.map((r) => <option key={r.id} value={r.id}>{[repoName(repos, r.snapshot_id), when(r.created_at), runLabel(r.status, r.patch_status)[0]].filter(Boolean).join(" · ")}{r.model_is_fake ? " · 가짜 모델" : ""}</option>)}
      </select>
    </label>
  );
}

export function useBase() {
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [repos, setRepos] = useState<Repository[]>([]);
  const [runId, setRunId] = useRunParam();
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const loadLists = useCallback(async () => {
    try { const [r, p] = await Promise.all([api.runs(), api.repositories()]); setRuns(r); setRepos(p); } catch (e) { setErr(errorText(e)); }
  }, []);
  useEffect(() => { void loadLists(); }, [loadLists]);
  useEffect(() => { if (!runId && runs.length) setRunId(runs[0].id); }, [runId, runs, setRunId]);
  const current = useRef(runId);
  current.current = runId;
  const reload = useCallback(async () => {
    if (!runId) return;
    // a slow answer for the previously selected run must not replace the current one
    try { const d = await api.run(runId); if (current.current === runId) { setDetail(d); setErr(null); } }
    catch (e) { if (current.current === runId) setErr(errorText(e)); }
  }, [runId]);
  useEffect(() => { setDetail(null); void reload(); }, [reload]);
  const repo = repos.find((r) => (r.snapshots ?? []).some((s) => s.id === detail?.run.snapshot_id));
  return { runs, repos, repo, runId, setRunId, detail, reload, err, loadLists };
}
