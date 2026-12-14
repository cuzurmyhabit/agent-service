import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorText, newKey } from "@/shared/api/client";
import type { Repository, RunDetail, RunEvent, RunListItem, SnapshotDetail, SourceContent } from "@/shared/api/types";
import { KIND_LABEL, SourceViewer, type LineRange } from "@/features/sources/SourcesPage";
import { CanvasPage } from "@/features/investigation/CanvasPage";
import { ComparePage } from "@/features/investigation/ComparePage";
import { ImpactPage } from "@/features/investigation/ImpactPage";
import { HSTATUS, followEvents } from "@/features/investigation/useInvestigation";
import { PatchPanel } from "./PatchPanel";
import { isTerminal, mergeEvents, phaseLabel, progressSteps, repoName, reportSummary, runHeadline, when } from "./runs";

export type RunTab = "run" | "canvas" | "compare" | "impact";
const TAB_LABEL: Record<RunTab, string> = { run: "결과", canvas: "캔버스", compare: "비교 실험", impact: "변경 영향" };

const short = (h: string, n = 7) => h.slice(0, n);
const time = (iso: string) => new Date(iso).toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
const EVENT_KIND: Record<string, string> = {
  "evidence.added": "evidence", "hypothesis.updated": "hypothesis", "experiment.completed": "experiment", "approval.required": "approval", "patch.applied": "patch",
};

function useKey() {
  const ref = useRef(newKey());
  return { key: () => ref.current, rotate: () => { ref.current = newKey(); } };
}

/** A section that stays out of the way until asked for. */
function Fold({ title, count, open, children }: { title: string; count?: number; open?: boolean; children: React.ReactNode }) {
  return (
    <details className="fold" open={open}>
      <summary><span>{title}</span>{count !== undefined && <span className="count">{count}</span>}</summary>
      <div className="fold-body">{children}</div>
    </details>
  );
}

interface Props { id: string; tab: RunTab; listItem?: RunListItem; repos: Repository[]; onTab: (t: RunTab) => void; onChanged: () => void }

export function RunView({ id, tab, listItem, repos, onTab, onChanged }: Props) {
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [snap, setSnap] = useState<SnapshotDetail | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [open, setOpen] = useState<{ range: LineRange; content: SourceContent | null } | null>(null);
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const cancelKey = useKey(); const resumeKey = useKey();

  const reload = useCallback(async () => {
    try { setDetail(await api.run(id)); setErr(null); } catch (e) { setErr(errorText(e)); }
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
      event: (ev) => {
        setEvents((cur) => mergeEvents(cur, [ev]));
        window.clearTimeout(timer);
        timer = window.setTimeout(() => { void reload(); onChanged(); }, 250);
      },
    });
    return () => { stop(); window.clearTimeout(timer); };
  }, [id, reload, onChanged]);

  const paths = useMemo(() => new Map((snap?.sources ?? []).map((s) => [s.id, s])), [snap]);
  if (!detail) return <div className="page">{err ? <p className="formerr" role="alert">{err}</p> : <p className="hint">불러오는 중…</p>}</div>;

  const run = detail.run;
  const patch = detail.patches.at(-1)?.status ?? null;
  const head = runHeadline(run.status, patch);
  const steps = progressSteps(run.status, run.phase, patch);
  const terminal = isTerminal(run.status);
  const working = run.status === "running" || run.status === "queued";
  const evAlias = new Map(detail.evidence.map((e, i) => [e.id, `E${i + 1}`]));
  const rep = reportSummary(run.report_text);
  const primary = rep.primary ? detail.hypotheses[Number(rep.primary.slice(1)) - 1] : undefined;
  const lastMsg = [...events].reverse().find((e) => e.payload.message)?.payload.message;
  const commit = snap?.commit ?? repos.flatMap((r) => r.snapshots ?? []).find((s) => s.id === run.snapshot_id)?.commit;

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
  const evButton = (eid: string) => {
    const e = detail.evidence.find((x) => x.id === eid);
    const src = e && paths.get(e.source_version_id);
    return (
      <button key={eid} className="evchip" onClick={() => void openEvidence(eid)} title="원문 보기">
        <span className="alias">{evAlias.get(eid) ?? "?"}</span>
        <span className="mono">{src?.path ?? "원본"}{e && <span className="dimmed">:{e.start_line}–{e.end_line}</span>}</span>
      </button>
    );
  };

  return (
    <div className="page run">
      <header className="runtop">
        <div className="runtop-main">
          <h1 className="title">{repoName(repos, run.snapshot_id) || "조사"}</h1>
          <p className="runmeta">
            {commit && <span title="조사 기준 커밋">커밋 <span className="mono">{short(commit)}</span></span>}
            {listItem?.model_is_fake ? <span className="tag fake" title="개발·테스트용 FakeModel. 실제 추론이 아닙니다">가짜 모델</span>
              : listItem?.model_is_fake === false && <span title={listItem.model_id ?? ""}>로컬 8B</span>}
            <span>{when(run.created_at)} 시작</span>
          </p>
        </div>
        {!terminal && run.status !== "cancelling" && <button className="btn" onClick={() => void cancel()} disabled={busy}>조사 취소</button>}
      </header>

      <div className="tabs" role="tablist" aria-label="조사 화면">
        {(Object.keys(TAB_LABEL) as RunTab[]).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={`tab${tab === t ? " on" : ""}`} onClick={() => onTab(t)}>{TAB_LABEL[t]}</button>
        ))}
      </div>

      {tab === "canvas" ? <CanvasPage embedded /> : tab === "compare" ? <ComparePage embedded /> : tab === "impact" ? <ImpactPage embedded /> : (
        <div className="result">
          <section className={`outcome ${head.tone}`} aria-live="polite">
            <h2><span className={`dot ${head.tone}`} aria-hidden />{head.title}</h2>
            <p>{head.next}</p>
            {working && <p className="current"><b>{phaseLabel(run.phase)}</b>{lastMsg && <span> · {lastMsg}</span>}</p>}
            <ol className="steps" aria-label="진행 단계">
              {steps.map((s) => <li key={s.label} className={s.state}><span className="stepdot" aria-hidden />{s.label}
                <span className="sr-only">{{ done: " 끝남", now: " 진행 중", todo: " 남음", stop: " 여기서 멈춤", skip: " 건너뜀" }[s.state]}</span></li>)}
            </ol>
          </section>

          {run.error && <p className="formerr">{run.error.message} ({run.error.code}{run.error.retryable ? " · 다시 시도 가능" : ""})</p>}
          {err && <p className="formerr" role="alert">{err}</p>}

          {run.status === "waiting_input" && (
            <form className="ask" onSubmit={(e) => { e.preventDefault(); void resume(); }}>
              <p><b>질문</b> {listItem?.pending_question ?? ""}</p>
              <textarea rows={3} value={answer} onChange={(e) => setAnswer(e.target.value)} maxLength={8192} placeholder="예: CI 러너는 TZ=Asia/Seoul" />
              <button className="btn primary" disabled={busy || !answer.trim()}>답하고 이어서 조사</button>
            </form>
          )}

          {(rep.summary || primary) && (
            <section className="cause">
              <h3>{run.status === "inconclusive" ? "지금까지 본 것" : "원인 후보"}</h3>
              {rep.summary && <p className="cause-text">{rep.summary}</p>}
              {primary && (
                <div className="cause-hyp">
                  <span className="badge judg">{rep.primary}</span><b>{primary.label}</b>
                  <span className={`badge judg ${primary.status}`}>{HSTATUS[primary.status]}</span>
                </div>
              )}
              {primary && primary.evidence_ids.length > 0 && <div className="evchips">{primary.evidence_ids.map(evButton)}</div>}
            </section>
          )}

          <PatchPanel patches={detail.patches} run={run} onChanged={() => { void reload(); onChanged(); }} />

          <div className="folds">
            <Fold title="가설" count={detail.hypotheses.length}>
              <ul className="hyps">
                {detail.hypotheses.map((h, i) => (
                  <li key={h.id}>
                    <div className="hrow"><span className="badge judg">H{i + 1}</span><b>{h.label}</b><span className={`badge judg ${h.status}`}>{HSTATUS[h.status]}</span></div>
                    <p>{h.summary}</p>
                    <p className="hint">맞다면 보일 것: {h.expected_observation}</p>
                    {h.evidence_ids.length > 0 && <div className="evchips">{h.evidence_ids.map(evButton)}</div>}
                  </li>
                ))}
                {detail.hypotheses.length === 0 && <li className="hint">아직 가설이 없어요.</li>}
              </ul>
            </Fold>
            <Fold title="근거" count={detail.evidence.length}>
              <p className="hint">조사 기준 커밋 안의 파일만 근거로 써요. 누르면 원문을 볼 수 있어요.</p>
              <ul className="evlist">
                {detail.evidence.map((e) => {
                  const src = paths.get(e.source_version_id);
                  return <li key={e.id}>{evButton(e.id)}{src && <span className={`tag k-${src.kind}`}>{KIND_LABEL[src.kind]}</span>}</li>;
                })}
              </ul>
            </Fold>
            <Fold title="진행 기록" count={events.length} open={working}>
              <ol className="timeline">
                {events.map((e) => (
                  <li key={e.event_id} className={`ev ${EVENT_KIND[e.type] ?? ""}`}>
                    <span className="evtime mono">{time(e.timestamp)}</span>
                    <span className="evmsg">{e.payload.message}</span>
                  </li>
                ))}
              </ol>
            </Fold>
            {run.report_text && (
              <Fold title="보고서 전문">
                <pre className="report">{run.report_text}</pre>
              </Fold>
            )}
          </div>
        </div>
      )}

      {open && <SourceViewer hit={open.range} content={open.content} onClose={() => setOpen(null)} />}
    </div>
  );
}
