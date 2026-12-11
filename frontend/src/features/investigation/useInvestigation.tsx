// Shared by the canvas, comparison and impact screens: selected run, its detail and live refresh.
import { useCallback, useEffect, useState } from "react";
import { api, errorText } from "@/shared/api/client";
import type { Repository, RunDetail, RunListItem } from "@/shared/api/types";
import { runLabel } from "@/features/runs/runs";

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

/** Re-read on any server event for this run (the DB stays the source of truth; SSE is only a nudge). */
export function useRunEvents(runId: string | null, onEvent: () => void) {
  useEffect(() => {
    if (!runId) return;
    const es = new EventSource(api.eventsUrl(runId));
    let t: number | undefined;
    es.onmessage = () => { window.clearTimeout(t); t = window.setTimeout(onEvent, 300); };
    return () => { es.close(); window.clearTimeout(t); };
  }, [runId, onEvent]);
}

export function RunPicker({ runs, value, onChange }: { runs: RunListItem[]; value: string | null; onChange: (id: string) => void }) {
  return (
    <label className="inline">조사
      <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
        {!value && <option value="">조사를 고르세요</option>}
        {runs.map((r) => <option key={r.id} value={r.id}>{short(r.id, 8)} · {runLabel(r.status, r.patch_status)[0]}{r.model_is_fake ? " · 가짜 모델" : ""}</option>)}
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
  const reload = useCallback(async () => {
    if (!runId) return;
    try { setDetail(await api.run(runId)); setErr(null); } catch (e) { setErr(errorText(e)); }
  }, [runId]);
  useEffect(() => { setDetail(null); void reload(); }, [reload]);
  const repo = repos.find((r) => (r.snapshots ?? []).some((s) => s.id === detail?.run.snapshot_id));
  return { runs, repos, repo, runId, setRunId, detail, reload, err, loadLists };
}
