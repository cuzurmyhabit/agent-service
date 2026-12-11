import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorText, newKey } from "@/shared/api/client";
import type { Repository, RunDetail, RunEvent, RunListItem, SnapshotDetail, SourceContent } from "@/shared/api/types";
import { KIND_LABEL, SourceViewer, type LineRange } from "@/features/sources/SourcesPage";
import { PatchPanel } from "./PatchPanel";
import { HSTATUS, followEvents, useRunParam } from "@/features/investigation/useInvestigation";
import { MAX_TEST_IDS, fitLog, isTerminal, mergeEvents, parseTestIds, repoName, runLabel, snapshotLabel, testIdsFromLog, when } from "./runs";

const short = (h: string, n = 7) => h.slice(0, n);
const time = (iso: string) => new Date(iso).toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

const EVENT_LABEL: Record<string, string> = {
  "run.started": "시작", "run.phase_changed": "진행", "evidence.added": "근거", "hypothesis.updated": "가설", "run.finished": "종료",
  "experiment.completed": "실행", "approval.required": "승인", "patch.applied": "반영", "comparison.blocked": "비교 차단", "validity.updated": "유효성",
};
const EVENT_KIND: Record<string, string> = {
  "evidence.added": "evidence", "hypothesis.updated": "hypothesis", "experiment.completed": "experiment", "approval.required": "approval", "patch.applied": "patch",
};

function ModelBadge({ run }: { run?: RunListItem }) {
  if (!run || run.model_is_fake === null) return null;
  return run.model_is_fake
    ? <span className="tag fake" title="개발·테스트용 FakeModel. 실제 추론이 아닙니다">가짜 모델</span>
    : <span className="tag" title={run.model_id ?? ""}>로컬 8B</span>;
}

function useKey() {
  const ref = useRef(newKey());
  return { key: () => ref.current, rotate: () => { ref.current = newKey(); } };
}

function NewRun({ repos, onCreated }: { repos: Repository[]; onCreated: (id: string) => void }) {
  const ready = repos.flatMap((r) => (r.snapshots ?? []).filter((s) => s.index_status === "ready").map((s) => ({ r, s })))
    .sort((a, b) => b.s.created_at.localeCompare(a.s.created_at));   // newest first: usually the one just prepared
  const [snap, setSnap] = useState("");
  const [log, setLog] = useState("");
  const [dropped, setDropped] = useState(0);
  const [tests, setTests] = useState("");
  const [testsTouched, setTestsTouched] = useState(false);  // auto-fill from the log until the user edits the field
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const k = useKey();
  useEffect(() => { if (!snap && ready.length) setSnap(ready[0].s.id); }, [ready, snap]);

  const tooMany = parseTestIds(tests).length > MAX_TEST_IDS;

  const submit = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await api.createRun(snap, log, parseTestIds(tests), k.key());
      k.rotate(); setLog(""); setDropped(0); setTests(""); setTestsTouched(false); onCreated(r.id);
    } catch (e) { setErr(errorText(e)); } finally { setBusy(false); }
  };

  return (
    <section className="panel">
      <div className="panelhead"><h2>새 조사</h2><span className="meta">pytest_sample_v1</span></div>
      <form className="form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <label>스냅샷 (색인 완료만)
          <select value={snap} onChange={(e) => setSnap(e.target.value)} required>
            {ready.length === 0 && <option value="">근거 검색 화면에서 먼저 색인하세요</option>}
            {ready.map(({ r, s }) => <option key={s.id} value={s.id}>{snapshotLabel(r, s, repos)}</option>)}
          </select>
        </label>
        <label>실패 로그 (붙여 넣기 · 데이터로만 취급)
          <textarea className="mono" rows={8} value={log} spellCheck={false} required
            onChange={(e) => {
              const fit = fitLog(e.target.value);
              setLog(fit.text); setDropped(fit.dropped);
              if (!testsTouched) setTests(testIdsFromLog(e.target.value).slice(0, MAX_TEST_IDS).join("\n"));
            }}
            placeholder={"FAILED tests/test_report.py::test_daily_cutoff - AssertionError …"} />
        </label>
        {dropped > 0 && <p className="note" role="status">로그가 길어 앞부분 {dropped.toLocaleString("ko-KR")}자를 빼고 끝부분만 넣었어요.</p>}
        <label>실패 테스트 ID (한 줄에 하나, 최대 {MAX_TEST_IDS}개, 비워도 됨)
          <textarea className="mono" rows={2} value={tests} spellCheck={false} onChange={(e) => { setTests(e.target.value); setTestsTouched(true); }} />
        </label>
        {tooMany && <p className="formerr" role="alert">테스트 ID는 {MAX_TEST_IDS}개까지 넣을 수 있어요. 지금 {parseTestIds(tests).length}개예요.</p>}
        {err && <p className="formerr" role="alert">{err}</p>}
        <button className="btn primary" disabled={busy || !snap || !log.trim() || tooMany}>{busy ? "접수 중…" : "조사 시작"}</button>
      </form>
    </section>
  );
}

function RunList({ runs, repos, selected, onSelect }: { runs: RunListItem[]; repos: Repository[]; selected: string | null; onSelect: (id: string) => void }) {
  return (
    <section className="panel">
      <div className="panelhead"><h2>조사 기록</h2><span className="meta">{runs.length}건</span></div>
      <ul className="runlist">
        {runs.map((r) => {
          const [label, cls] = runLabel(r.status, r.patch_status);
          return (
            <li key={r.id}>
              <button className={`runitem${r.id === selected ? " on" : ""}`} onClick={() => onSelect(r.id)} aria-pressed={r.id === selected}>
                <span className={`dot ${cls}`} aria-hidden />
                <span className="runmain"><b>{label}</b><span className="meta">{[repoName(repos, r.snapshot_id), when(r.created_at)].filter(Boolean).join(" · ")}</span></span>
                <ModelBadge run={r} />
              </button>
            </li>
          );
        })}
        {runs.length === 0 && <li className="note pad">아직 조사가 없어요.</li>}
      </ul>
    </section>
  );
}

function RunView({ id, listItem, onChanged }: { id: string; listItem?: RunListItem; onChanged: () => void }) {
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [snap, setSnap] = useState<SnapshotDetail | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [open, setOpen] = useState<{ range: LineRange; content: SourceContent | null } | null>(null);
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [live, setLive] = useState(false);
  const cancelKey = useKey(); const resumeKey = useKey();

  const reload = useCallback(async () => {
    try { setDetail(await api.run(id)); } catch (e) { setErr(errorText(e)); }
  }, [id]);
  useEffect(() => { void reload(); }, [reload]);   // the parent keys this view by run id: no state from another run
  useEffect(() => {
    if (!detail) return;
    if (snap?.id !== detail.run.snapshot_id) api.snapshot(detail.run.snapshot_id).then(setSnap).catch(() => undefined);
  }, [detail, snap]);

  // Live events. The browser resends Last-Event-ID on reconnect; duplicates are merged away.
  // `run.finished` is not the last event: experiments and revalidations on a finished run add more.
  useEffect(() => {
    let timer: number | undefined;
    const stop = followEvents(id, 0, {
      live: setLive,
      event: (ev) => {
        setEvents((cur) => mergeEvents(cur, [ev]));
        window.clearTimeout(timer);
        timer = window.setTimeout(() => { void reload(); onChanged(); }, 250);
      },
    });
    return () => { stop(); window.clearTimeout(timer); };
  }, [id, reload, onChanged]);

  const paths = useMemo(() => new Map((snap?.sources ?? []).map((s) => [s.id, s])), [snap]);
  if (!detail) return <section className="panel">{err ? <p className="pad formerr" role="alert">{err}</p> : <p className="pad note">불러오는 중…</p>}</section>;

  const run = detail.run;
  const [label, cls] = runLabel(run.status, detail.patches.at(-1)?.status ?? null);
  const evAlias = new Map(detail.evidence.map((e, i) => [e.id, `E${i + 1}`]));
  const terminal = isTerminal(run.status);

  const command = async (f: () => Promise<unknown>) => {
    setBusy(true); setErr(null);
    try { await f(); await reload(); onChanged(); } catch (e) { setErr(errorText(e)); await reload(); } finally { setBusy(false); }
  };
  const cancel = () => command(async () => {
    const fresh = await api.run(id);
    await api.cancelRun(id, fresh.run.state_revision, cancelKey.key()); cancelKey.rotate();
  });
  const resume = () => command(async () => {
    const fresh = await api.run(id);
    await api.resumeRun(id, fresh.run.state_revision, answer.trim(), resumeKey.key()); resumeKey.rotate(); setAnswer("");
  });
  const openEvidence = async (eid: string) => {
    const e = detail.evidence.find((x) => x.id === eid);
    if (!e) return;
    const range = { path: paths.get(e.source_version_id)?.path ?? "원본", start_line: e.start_line, end_line: e.end_line };
    setOpen({ range, content: null });
    try { setOpen({ range, content: await api.source(e.source_version_id, Math.max(1, e.start_line - 4), e.end_line + 4) }); }
    catch (x) { setErr(errorText(x)); setOpen(null); }
  };

  return (
    <div className="stack">
      <section className="panel">
        <div className="runhead">
          <div className="runtitle">
            <span className={`chip ${cls === "live" ? "wait" : cls}`}><span className={`dot ${cls}`} aria-hidden />{label}</span>
            <ModelBadge run={listItem} />
            <span className="meta">단계 <b>{run.phase}</b> · 상태 버전 {run.state_revision}</span>
            <span className="meta" title="SSE 연결">{live ? "실시간 연결" : terminal ? "종료됨" : "재연결 중…"}</span>
          </div>
          {!terminal && run.status !== "cancelling" && (
            <button className="btn" onClick={() => void cancel()} disabled={busy}>취소</button>
          )}
        </div>
        {run.error && <p className="pad formerr">{run.error.message} ({run.error.code}{run.error.retryable ? " · 다시 시도 가능" : ""})</p>}
        {err && <p className="pad formerr" role="alert">{err}</p>}
        {run.status === "waiting_input" && (
          <form className="askbox" onSubmit={(e) => { e.preventDefault(); void resume(); }}>
            <p><b>추가 정보가 필요해요.</b> {listItem?.pending_question ?? ""}</p>
            <textarea rows={3} value={answer} onChange={(e) => setAnswer(e.target.value)} maxLength={8192} placeholder="예: CI 러너는 TZ=Asia/Seoul" />
            <button className="btn primary" disabled={busy || !answer.trim()}>보내고 재개</button>
          </form>
        )}
      </section>

      <div className="rungrid">
        <section className="panel">
          <div className="panelhead"><h2>가설</h2><span className="meta">{detail.experiments.length ? `비교 실험 ${detail.experiments.length}건 반영` : "비교 실험 전"}</span></div>
          <ul className="cards">
            {detail.hypotheses.map((h, i) => (
              <li key={h.id} className="hcard">
                <div className="hrow"><span className="alias k-hypothesis">H{i + 1}</span><b>{h.label}</b><span className={`badge judg ${h.status}`}>{HSTATUS[h.status]}</span></div>
                <p>{h.summary}</p>
                <p className="meta">맞다면 관찰될 것: {h.expected_observation}</p>
                <div className="cites">{h.evidence_ids.map((e) => (
                  <button key={e} className="alias k-evidence" onClick={() => void openEvidence(e)}>{evAlias.get(e) ?? "?"}</button>
                ))}</div>
              </li>
            ))}
            {detail.hypotheses.length === 0 && <li className="note pad">아직 가설이 없어요.</li>}
          </ul>

          <div className="panelhead sub"><h2>근거</h2><span className="meta">{detail.evidence.length}개 · 스냅샷 안에서만</span></div>
          <ul className="evlist">
            {detail.evidence.map((e, i) => {
              const src = paths.get(e.source_version_id);
              return (
                <li key={e.id}>
                  <button className="evitem" onClick={() => void openEvidence(e.id)}>
                    <span className="alias k-evidence">E{i + 1}</span>
                    <span className="mono">{src?.path ?? short(e.source_version_id, 8)}<span className="dimmed">:{e.start_line}–{e.end_line}</span></span>
                    {src && <span className={`tag k-${src.kind}`}>{KIND_LABEL[src.kind]}</span>}
                  </button>
                </li>
              );
            })}
          </ul>
        </section>

        <section className="panel">
          <div className="panelhead"><h2>진행</h2><span className="meta">이벤트 {events.length}개</span></div>
          <ol className="timeline">
            {events.map((e) => (
              <li key={e.event_id} className={`ev ${EVENT_KIND[e.type] ?? ""}`}>
                <span className="evseq mono">{e.seq}</span>
                <span className="evtype">{EVENT_LABEL[e.type] ?? e.type}</span>
                <span className="evmsg">{e.payload.message}</span>
                <span className="evtime mono">{time(e.timestamp)}</span>
              </li>
            ))}
          </ol>
        </section>
      </div>

      <PatchPanel patches={detail.patches} run={run} onChanged={() => { void reload(); onChanged(); }} />

      {open && <SourceViewer hit={open.range} content={open.content} onClose={() => setOpen(null)} />}

      {run.report_text && (
        <section className="panel">
          <div className="panelhead"><h2>보고서</h2><span className="meta">서버가 구조화 출력으로 조립 · HTML 실행 없음</span></div>
          <pre className="report">{run.report_text}</pre>
        </section>
      )}
    </div>
  );
}

export function RunsPage() {
  const [repos, setRepos] = useState<Repository[]>([]);
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [selected, setSelected] = useRunParam();   // kept in the URL, so the other screens open the same run
  const [err, setErr] = useState<string | null>(null);

  const loadRuns = useCallback(async () => {
    try {
      setRuns(await api.runs());
    } catch (e) { setErr(errorText(e)); }
  }, []);
  useEffect(() => { if (!selected && runs.length) setSelected(runs[0].id); }, [selected, runs, setSelected]);
  useEffect(() => { void loadRuns(); api.repositories().then(setRepos).catch((e) => setErr(errorText(e))); }, [loadRuns]);
  // Light polling for the list (statuses of other runs); the selected run is live via SSE.
  useEffect(() => { const t = window.setInterval(() => void loadRuns(), 5000); return () => window.clearInterval(t); }, [loadRuns]);

  return (
    <div className="page wide">
      <div className="pagehead">
        <div>
          <p className="eyebrow">조사 · 격리 검증 · 승인 후 반영</p>
          <h1>실패 로그로 조사를 시작해요</h1>
          <p className="lede">로컬 8B가 허용된 행동(검색·원본 조회·격리 재현·종료·질문) 중 하나를 고르면 서버가 검증한 뒤 실행해요. 원인 후보가 나오면 작은 수정안을 Docker 격리 공간에서 검증하고, 사람이 diff와 결과를 보고 승인해야만 원본 작업 트리에 반영해요.</p>
        </div>
      </div>
      {err && <div className="alert" role="alert"><span className="dot fail" aria-hidden /> {err}<button className="iconbtn" onClick={() => setErr(null)} aria-label="닫기">✕</button></div>}
      <div className="runsgrid">
        <aside className="stack">
          <NewRun repos={repos} onCreated={(id) => { setSelected(id); void loadRuns(); }} />
          <RunList runs={runs} repos={repos} selected={selected} onSelect={setSelected} />
        </aside>
        {selected ? <RunView key={selected} id={selected} listItem={runs.find((r) => r.id === selected)} onChanged={loadRuns} />
          : <section className="panel"><p className="pad note">왼쪽에서 조사를 시작하거나 기록을 고르세요.</p></section>}
      </div>
    </div>
  );
}
