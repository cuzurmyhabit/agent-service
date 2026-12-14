// Change impact: which results survive a new base commit, and which need a re-run.
import { useEffect, useMemo, useRef, useState } from "react";
import { api, errorText, newKey } from "@/shared/api/client";
import type { Impact, Snapshot, SourceUsage } from "@/shared/api/types";
import { KindIcon } from "@/shared/components/Icons";
import { KIND_LABEL } from "./CanvasLegend";
import { REASON_LABEL, VALIDITY_LABEL } from "./canvas";
import { short, HSTATUS, useRunEvents, RunPicker, useBase } from "./useInvestigation";

function Usage({ runId, rev }: { runId: string; rev: number }) {
  const [u, setU] = useState<SourceUsage | null>(null);
  useEffect(() => { api.sourceUsage(runId).then(setU).catch(() => undefined); }, [runId, rev]);
  if (!u) return null;
  return (
    <section className="panel">
      <div className="panelhead"><h2>같은 원본 묶음</h2><span className="meta">모델 호출 {u.model_calls}회 · 새 실행 {u.counts.fresh_executions}회</span></div>
      <ul className="usage">
        {u.sources.map((s) => <li key={s.ref}><b>{s.label}</b><span className="pill">{s.text}</span><span className="meta">{s.roles.join(", ")} · {s.calls}회 제공</span></li>)}
        {u.evidence_groups.filter((g) => g.evidence.length > 1).map((g) => <li key={g.source_id}><b>{g.path}</b><span className="pill">{g.text}</span><span className="meta">{g.evidence.join(", ")}</span></li>)}
      </ul>
      <p className="note pad">{u.note}</p>
    </section>
  );
}

export function ImpactPage({ embedded = false }: { embedded?: boolean } = {}) {
  const b = useBase();
  const [target, setTarget] = useState("");
  const [imp, setImp] = useState<Impact | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const fail = (e: unknown) => setMsg({ text: errorText(e), bad: true });
  const key = useRef(newKey());
  useRunEvents(b.runId, b.reload, b.detail?.run.state_revision);
  const d = b.detail;
  const snaps: Snapshot[] = (b.repo?.snapshots ?? []).filter((s) => s.id !== d?.run.snapshot_id);
  const ownTarget = snaps.some((s) => s.id === target) ? target : "";   // never ask about another repository's snapshot
  useEffect(() => { if (d && b.repo && !snaps.some((s) => s.id === target)) setTarget(snaps.at(-1)?.id ?? ""); }, [d, b.repo, snaps, target]);
  useEffect(() => { setMsg(null); setImp(null); }, [b.runId]);
  useEffect(() => {
    if (!b.runId || !ownTarget) { setImp(null); return; }
    let on = true;
    api.impact(b.runId, ownTarget).then((x) => { if (on) setImp(x); }).catch((e) => { if (on) fail(e); });
    return () => { on = false; };
  }, [b.runId, ownTarget, d?.run.state_revision]);
  const newSnap = async () => {
    if (!b.repo) return;
    setBusy(true); setMsg(null);
    try {
      const s = await api.createSnapshot(b.repo.id, "HEAD", newKey());
      await b.loadLists();
      if (s.id === d?.run.snapshot_id) setMsg({ text: "원본의 HEAD가 조사 기준과 같은 커밋이에요. 원본에 새 커밋을 만든 뒤 다시 눌러 주세요." });
      else { setTarget(s.id); setMsg({ text: `새 기준 ${short(s.commit, 10)}을 골랐어요.` }); }
    } catch (e) { fail(e); } finally { setBusy(false); }
  };
  const revalidate = async () => {
    if (!d || !b.runId) return;
    setBusy(true); setMsg(null);
    try { const j = await api.revalidate(b.runId, target, d.run.state_revision, key.current); key.current = newKey(); setMsg({ text: `재검증 작업 ${short(j.id, 8)} 접수 — 영향 받은 실험만 새 기준으로 실행합니다.` }); await b.reload(); }
    catch (e) { fail(e); } finally { setBusy(false); }
  };
  const rebase = async (patchId: string, patchHash: string) => {
    setBusy(true); setMsg(null);
    try {
      const r = await api.rebasePatch(patchId, target, patchHash, newKey());
      location.href = `?run=${r.id}#runs`;   // the new re-validation run: validation → review → approval as usual
    } catch (e) { fail(e); } finally { setBusy(false); }
  };
  const rebasable = (d?.patches ?? []).filter((p) => ["validated_waiting_review", "approved", "stale"].includes(p.status) && p.validation_passed
    && (imp?.nodes[p.id]?.reason_codes ?? []).includes("BASE_COMMIT_CHANGED"));
  const label = useMemo(() => {
    const m = new Map<string, string>();
    d?.evidence.forEach((e, i) => m.set(e.id, `E${i + 1} 근거`));
    d?.hypotheses.forEach((h, i) => m.set(h.id, `H${i + 1} ${h.label}`));
    d?.experiments.forEach((x) => m.set(x.id, `실험 ${x.arms.map((a) => a.timezone).join(" vs ")}`));
    d?.observations.forEach((o) => m.set(o.id, `관찰 ${o.actual_manifest.timezone} #${o.repetition}`));
    d?.patches.forEach((p) => m.set(p.id, `수정안 ${short(p.patch_hash, 8)}`));
    d?.approvals.forEach((a) => m.set(a.id, `승인 ${a.decision === "approve" ? "" : "(거절)"}`));
    return m;
  }, [d]);
  const groups = imp ? (["needs_review", "unknown", "reusable"] as const).map((v) => [v, Object.entries(imp.nodes).filter(([, n]) => n.validity === v && n.kind !== "observation")] as const) : [];
  return (
    <div className={embedded ? "tabpane" : "page wide"}>
      <div className={embedded ? "tabtools" : "pagehead"}>
        {embedded ? <p className="hint tabnote">새 기준 스냅샷에서 바뀐 원본과, 기록된 의존 관계를 따라 영향을 받는 결과를 봅니다. 과거 결과는 그대로 남습니다.</p> : <div><h1>변경 영향</h1><p className="lede">새 기준 스냅샷에서 바뀐 원본과, 기록된 의존 관계를 따라 영향을 받는 결과를 봅니다. 과거 결과는 그대로 남습니다.</p></div>}
        <div className="toolbar">
          {!embedded && <RunPicker runs={b.runs} repos={b.repos} value={b.runId} onChange={b.setRunId} />}
          <label className="inline">새 기준
            <select value={target} onChange={(e) => setTarget(e.target.value)}>
              {snaps.length === 0 && <option value="">다른 스냅샷 없음</option>}
              {snaps.map((s) => <option key={s.id} value={s.id}>{short(s.commit, 10)}</option>)}
            </select>
          </label>
          <button className="btn" disabled={busy || !b.repo} onClick={() => void newSnap()} title="원본 저장소의 현재 HEAD로 스냅샷을 만듭니다">HEAD로 스냅샷</button>
        </div>
      </div>
      {(b.err || msg) && <p className={b.err || msg?.bad ? "formerr" : "note"} role="status">{b.err ?? msg?.text}</p>}
      {d && b.runId && (
        <div className="cols">
          <div className="stack">
            {imp ? <>
              <section className="panel">
                <div className="panelhead"><h2>바뀐 원본</h2><span className="meta mono">{short(imp.base_commit, 10)} → {short(imp.target_commit, 10)}</span></div>
                <ul className="difflist">{imp.diff.map((x) => <li key={x.path}><span className={`chg ${x.change}`}>{x.change === "modified" ? "수정" : x.change === "added" ? "추가" : "삭제"}</span><span className="mono">{x.path}</span></li>)}
                  {imp.diff.length === 0 && <li className="note">내용이 바뀐 파일이 없어요.</li>}
                  {imp.runner_changed && <li><span className="chg modified">환경</span>실행 이미지가 실험 당시와 다름</li>}</ul>
              </section>
              {groups.map(([v, items]) => items.length > 0 && (
                <section className="panel" key={v}>
                  <div className="panelhead"><h2><span className={`badge valid ${v}`}>{VALIDITY_LABEL[v]}</span></h2><span className="meta">{items.length}개</span></div>
                  <ul className="impactlist">{items.map(([id, n]) => (
                    <li key={id}><KindIcon kind={n.kind} size={13} /><b>{label.get(id) ?? KIND_LABEL[n.kind]}</b>
                      {n.kind === "hypothesis" && <span className={`badge judg ${imp.hypothesis_status[id]}`}>당시 {HSTATUS[imp.hypothesis_status[id]]}</span>}
                      <span className="meta">{n.reason_codes.map((r) => REASON_LABEL[r] ?? r).join(" · ")}</span></li>))}</ul>
                </section>
              ))}
            </> : <p className="note">비교할 새 기준 스냅샷을 고르세요. 원본 저장소에 새 커밋을 만든 뒤 “HEAD로 스냅샷”을 누르면 됩니다.</p>}
          </div>
          <div className="stack">
            {imp && (
              <section className="panel">
                <div className="panelhead"><h2>영향 범위 재검증</h2><span className="meta">전체 재실행 아님</span></div>
                <div className="pad stack">
                  {imp.rerun_plan.length ? <ul className="impactlist">{imp.rerun_plan.map((p) => <li key={p.experiment_id}><KindIcon kind="experiment" size={13} /><b>실험 {p.arms.join(" vs ")}</b><span className="meta">{p.reason_codes.map((r) => REASON_LABEL[r] ?? r).join(" · ")}</span></li>)}</ul>
                    : <p className="note">다시 실행할 실험이 없어요. 영향을 받은 실험이 없거나 이미 새 기준에서 실행했어요.</p>}
                  {Object.values(imp.nodes).some((n) => n.kind === "approval" && n.validity !== "reusable") &&
                    <p className="note">원본 반영 승인은 기준 커밋이 바뀌면 다시 확인해야 해요. 자동으로 새로 승인하지 않습니다.</p>}
                  <button className="btn primary" disabled={busy || !target} onClick={() => void revalidate()}>{imp.rerun_plan.length ? "평가 기록 + 영향 받은 실험만 재실행" : "평가만 기록"}</button>
                </div>
              </section>
            )}
            {imp && rebasable.length > 0 && (
              <section className="panel">
                <div className="panelhead"><h2>수정안 새 기준 재검증</h2><span className="meta">모델 호출 없음</span></div>
                <div className="pad stack">
                  <p className="note">같은 편집을 새 기준 {short(imp.target_commit, 10)}에 그대로 적용해 Docker에서 다시 검증하는 새 실행을 만들어요.
                    편집 위치가 바뀌었으면 거절돼요. 통과해도 다시 승인해야 반영돼요. 원래 기록은 그대로예요.</p>
                  <ul className="impactlist">{rebasable.map((p) => (
                    <li key={p.id}><KindIcon kind="patch" size={13} /><b>{label.get(p.id)}</b><span className="meta mono">기준 {short(p.base_commit, 10)}</span>
                      <button className="btn" disabled={busy || !target} onClick={() => void rebase(p.id, p.patch_hash)}>새 기준에서 다시 검증</button></li>))}</ul>
                </div>
              </section>
            )}
            <Usage runId={b.runId} rev={d.run.state_revision} />
          </div>
        </div>
      )}
    </div>
  );
}
