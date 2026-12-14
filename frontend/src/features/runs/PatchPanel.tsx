import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorText, newKey } from "@/shared/api/client";
import type { PatchProposal, PatchStatus, PatchView, RunSummary } from "@/shared/api/types";

const short = (h: string, n = 12) => h.slice(0, n);

export const PATCH_STATUS: Record<PatchStatus, [string, string]> = {
  proposed: ["제안됨", "idle"],
  validation_failed: ["검증 실패", "fail"],
  validated_waiting_review: ["검증 통과 · 검토 대기", "wait"],
  approved: ["승인됨 · 반영 전", "wait"],
  rejected: ["거절됨 · 원본 그대로", "idle"],
  stale: ["승인 만료 · 원본 그대로", "fail"],
  applied: ["원본에 반영됨", "ok"],
  reconciliation_required: ["반영 확인 필요", "fail"],
};

const PURPOSE: Record<string, string> = {
  validate_base: "수정 전 · 실패 테스트", validate_patch: "수정 후 · 실패 테스트",
  validate_base_all: "수정 전 · 전체", validate_patch_all: "수정 후 · 전체",
};
const OUTCOME: Record<string, [string, string]> = {
  passed: ["통과", "ok"], failed: ["실패", "fail"], timeout: ["시간 초과", "wait"], resource_limit: ["자원 한도", "wait"], infrastructure_error: ["실행 오류", "fail"],
};

/** Unified diff as text rows. +/- prefixes stay visible so meaning never depends on colour alone. */
export function DiffView({ diff }: { diff: string }) {
  const rows = diff.split("\n").filter((l, i, a) => !(i === a.length - 1 && l === ""));
  return (
    <pre className="diff" aria-label="변경 내용 diff">
      {rows.map((l, i) => {
        const cls = l.startsWith("+++") || l.startsWith("---") || l.startsWith("diff ") ? "dh"
          : l.startsWith("@@") ? "dhunk" : l.startsWith("+") ? "dadd" : l.startsWith("-") ? "ddel" : l.startsWith("\\") ? "dnote" : "";
        return <span key={i} className={`dl ${cls}`}>{l || " "}{"\n"}</span>;
      })}
    </pre>
  );
}

function useKey() {
  const ref = useRef(newKey());
  return { key: () => ref.current, rotate: () => { ref.current = newKey(); } };
}

function Remaining({ until, now }: { until: string; now: number }) {
  const s = Math.max(0, Math.round((new Date(until).getTime() - now) / 1000));
  return <span className={`mono ${s === 0 ? "dimmed" : ""}`}>{s === 0 ? "만료됨" : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} 남음`}</span>;
}

function PatchCard({ p, run, onChanged }: { p: PatchProposal; run: RunSummary; onChanged: () => void }) {
  const [view, setView] = useState<PatchView | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const reviewKey = useKey(); const applyKey = useKey();
  const load = useCallback(async () => { try { setView(await api.patch(p.id)); } catch (e) { setErr(errorText(e)); } }, [p.id]);
  useEffect(() => { void load(); }, [load, p.status, run.state_revision]);

  const [label, cls] = PATCH_STATUS[p.status];
  const cap = view?.extra.capsule;
  const live = view?.approvals.find((a) => a.status === "approved");
  const waiting = run.status === "waiting_approval";
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {   // the approval runs out while this screen is open
    if (!waiting || p.status !== "approved") return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [waiting, p.status]);
  const canApply = waiting && p.status === "approved" && !!live && new Date(live.expires_at).getTime() > now;
  const expired = waiting && p.status === "approved" && !!view && !canApply;
  const canReview = waiting && (p.status === "validated_waiting_review" || expired);

  const act = async (f: () => Promise<unknown>) => {
    setBusy(true); setErr(null);
    try { await f(); } catch (e) { setErr(errorText(e)); } finally { setBusy(false); await load(); onChanged(); }
  };
  const review = (decision: "approve" | "reject") => act(async () => {
    const fresh = await api.run(run.id);
    await api.reviewPatch(p.id, { decision, scope: "apply_working_tree", expected_patch_hash: p.patch_hash, expected_capsule_hash: p.validation_capsule_hash,
      expected_base_commit: p.base_commit, expected_run_revision: fresh.run.state_revision }, reviewKey.key());
    reviewKey.rotate();
  });
  const apply = () => act(async () => {
    if (!live) return;
    await api.applyPatch(p.id, { approval_id: live.id, expected_patch_hash: p.patch_hash, expected_capsule_hash: p.validation_capsule_hash }, applyKey.key());
    applyKey.rotate();
  });

  return (
    <li className="pcard">
      <div className="phead">
        <b className="mono">{view?.extra.path ?? "…"}</b>
        <span className="count">수정안 {view?.extra.candidate ?? "?"}</span>
        <span className={`chip ${cls}`}><span className={`dot ${cls}`} aria-hidden />{label}</span>
      </div>
      {view?.extra.rationale && <p className="meta">모델이 적은 이유: {view.extra.rationale}</p>}
      <DiffView diff={p.diff} />

      {cap && (
        <div className="vgrid">
          <div className="vhead">
            <b>테스트 결과</b>
            <span className="meta">TZ={cap.timezone}{cap.timezone_from_log ? " (실패 로그의 러너 값)" : " (로그에 없어 기본값)"}</span>
            {cap.executions.some((x) => x.executor === "fake")
              ? <span className="tag fake" title="저장소 코드를 실행하지 않은 개발·테스트용 결과">가짜 실행기</span>
              : <span className="tag" title="network none · 읽기 전용 · 비특권 · 자원 제한">Docker 격리</span>}
          </div>
          <ul className="vrows">
            {cap.executions.map((x) => {
              const [ol, oc] = OUTCOME[x.outcome] ?? [x.outcome, "idle"];
              const all = Object.entries(x.results);
              const bad = all.filter(([, v]) => v !== "PASSED");
              return (
                <li key={x.purpose}>
                  <div className="vrow">
                    <span className="vname">{PURPOSE[x.purpose] ?? x.purpose}</span>
                    <span className={`chip ${oc}`}><span className={`dot ${oc}`} aria-hidden />{ol}</span>
                    <span className="count">{all.length ? `${all.length - bad.length}개 통과${bad.length ? ` · ${bad.length}개 실패` : ""}` : ""}</span>
                  </div>
                  {(bad.length > 0 || (x.error_lines ?? []).length > 0) && (
                    <div className="vfail mono">
                      {bad.map(([name, v]) => <div key={name}>{v} {name.split("::").slice(1).join("::") || name}</div>)}
                      {(x.error_lines ?? []).slice(0, 4).map((l, i) => <div key={i} className="errline">{l}</div>)}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
          <p className={cap.passed ? "okline" : "formerr"}>
            {cap.passed ? "원래 실패를 재현했고, 수정 후 해당 테스트가 통과했으며, 전에 통과하던 테스트가 깨지지 않았어요."
              : "검증 실패: " + cap.reasons.join(" · ")}
          </p>
        </div>
      )}

      <p className="pfacts" title="승인은 이 값들에 묶여요. 하나라도 바뀌면 승인이 무효가 돼요.">
        승인 대상 · 기준 커밋 <span className="mono">{short(p.base_commit, 10)}</span> · 수정 <span className="mono">{short(p.patch_hash)}</span> · 검증 기록 <span className="mono">{short(p.validation_capsule_hash)}</span>
        {cap?.executions[0] && <> · 실행 이미지 <span className="mono">{short(cap.executions[0].runner_image_digest.replace("sha256:", ""), 10)}</span></>}
        {live && <> · 승인 만료 <Remaining until={live.expires_at} now={now} /></>}
        {view?.apply_ledger && <> · 반영 기록 <span className="mono">{view.apply_ledger.state}</span></>}
      </p>

      {err && <p className="formerr" role="alert">{err}</p>}
      {canReview && (
        <div className="approvebar">
          {expired && <p className="formerr" role="status">승인 시간이 지났어요. 내용을 다시 확인하고 승인하거나 거절하세요.</p>}
          <p className="meta">승인해도 파일은 아직 바뀌지 않아요. 승인한 다음 ‘원본에 반영’을 눌러야 바뀌어요.</p>
          <div className="row">
            <button className="btn primary" disabled={busy} onClick={() => void review("approve")}>{expired ? "다시 승인" : "이 수정 승인"}</button>
            <button className="btn" disabled={busy} onClick={() => void review("reject")}>거절하고 끝내기</button>
          </div>
        </div>
      )}
      {canApply && (
        <div className="approvebar">
          <p className="meta">반영 직전에 원본이 그사이 바뀌지 않았는지 다시 확인해요. 커밋·stage·push는 하지 않아요.</p>
          <div className="row">
            <button className="btn primary" disabled={busy} onClick={() => void apply()}>원본에 반영</button>
          </div>
        </div>
      )}
      {p.status === "stale" && <p className="note">원본에 새 커밋이 생겨 이 승인은 쓸 수 없어요. <a href="#impact">변경 영향</a> 탭에서 새 기준으로 다시 검증하세요.</p>}
      {p.status === "applied" && <p className="okline">원본 작업 트리에 반영했어요. 커밋·stage는 하지 않았어요. 변경은 git으로 직접 확인하세요.</p>}
    </li>
  );
}

/** The newest candidate is the one to review; earlier ones that failed stay one click away. */
export function PatchPanel({ patches, run, onChanged }: { patches: PatchProposal[]; run: RunSummary; onChanged: () => void }) {
  if (!patches.length) return null;
  const [latest, ...older] = [...patches].reverse();
  return (
    <section className="patches">
      <h3>수정안</h3>
      <ul className="cards bare"><PatchCard key={latest.id} p={latest} run={run} onChanged={onChanged} /></ul>
      {older.length > 0 && (
        <details className="fold">
          <summary><span>먼저 시도한 수정안</span><span className="count">{older.length}</span></summary>
          <ul className="cards bare">{older.map((p) => <PatchCard key={p.id} p={p} run={run} onChanged={onChanged} />)}</ul>
        </details>
      )}
    </section>
  );
}
