import { useEffect, useRef, useState } from "react";
import { api, errorText, newKey } from "@/shared/api/client";
import type { Health, Repository } from "@/shared/api/types";
import { IconArrowUp } from "@/shared/components/Icons";
import { readinessChecks } from "@/features/readiness/readiness";
import type { View } from "@/app/App";
import { MAX_TEST_IDS, fitLog, parseTestIds, snapshotLabel, testIdsFromLog } from "./runs";

interface Props { loaded: boolean; repos: Repository[]; health: Health | null; healthErr: string | null; onCreated: (id: string) => void; onGo: (v: View, id?: string | null) => void }

/** The first screen: one box for the failure log, one choice of code, one button. */
export function NewRunPage({ loaded, repos, health, healthErr, onCreated, onGo }: Props) {
  const ready = repos.flatMap((r) => (r.snapshots ?? []).filter((s) => s.index_status === "ready").map((s) => ({ r, s })))
    .sort((a, b) => b.s.created_at.localeCompare(a.s.created_at));   // newest first: usually the one just prepared
  const preparing = repos.some((r) => (r.snapshots ?? []).some((s) => s.index_status === "queued" || s.index_status === "indexing"));
  const [snap, setSnap] = useState("");
  const [log, setLog] = useState("");
  const [dropped, setDropped] = useState(0);
  const [tests, setTests] = useState("");
  const [testsTouched, setTestsTouched] = useState(false);  // auto-fill from the log until the user edits the field
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const key = useRef(newKey());
  useEffect(() => { if (!snap && ready.length) setSnap(ready[0].s.id); }, [ready, snap]);

  const ids = parseTestIds(tests);
  const tooMany = ids.length > MAX_TEST_IDS;
  const blocker = healthErr ? { text: "Agent Service 서버에 연결할 수 없어요.", fix: "터미널에서 make start로 켜 주세요." }
    : health && health.status !== "ready" ? (() => {
      const c = readinessChecks(health).find((x) => x.state !== "ok");
      return { text: `${c?.title ?? "필요한 항목"} 준비가 안 됐어요.`, fix: c?.command ? `터미널에서 ${c.command}` : "상태 화면에서 확인하세요." };
    })() : null;

  const submit = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await api.createRun(snap, log, ids, key.current);
      key.current = newKey(); onCreated(r.id);
    } catch (e) { setErr(errorText(e)); } finally { setBusy(false); }
  };

  return (
    <div className="page narrow">
      <h1 className="title">무엇이 실패했나요?</h1>
      <p className="lede">pytest 실패 로그를 붙여 넣으세요. 이 Mac의 8B 모델이 원인을 찾고, 격리된 곳에서 수정안을 테스트해요. 원본 코드는 승인해야만 바뀌어요.</p>

      {blocker && (
        <div className="notice fail" role="status">
          <span className="dot fail" aria-hidden />
          <span><b>{blocker.text}</b> {blocker.fix}</span>
          <button className="linkbtn" onClick={() => onGo("status", null)}>상태 보기</button>
        </div>
      )}

      {!loaded ? <p className="hint">불러오는 중…</p> : ready.length === 0 ? (
        <div className="empty">
          <h2>먼저 조사할 저장소를 추가하세요</h2>
          <p>{preparing ? "저장소를 읽는 중이에요. 끝나면 여기서 바로 고를 수 있어요." : "Git 저장소 폴더를 추가하면 코드를 읽어 검색할 수 있게 준비해요. 1분쯤 걸려요."}</p>
          <button className="btn primary" onClick={() => onGo("repos", null)}>저장소 추가</button>
        </div>
      ) : (
        <form className="composer" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <label className="sr-only" htmlFor="log">실패 로그</label>
          <textarea id="log" className="mono" rows={11} value={log} spellCheck={false} required autoFocus
            onChange={(e) => {
              const fit = fitLog(e.target.value);
              setLog(fit.text); setDropped(fit.dropped);
              if (!testsTouched) setTests(testIdsFromLog(e.target.value).slice(0, MAX_TEST_IDS).join("\n"));
            }}
            placeholder={"여기에 pytest 출력을 붙여 넣으세요\n\nFAILED tests/test_report.py::test_daily_cutoff - AssertionError: assert '2026-12-09' == '2026-12-10'"} />
          <div className="composer-bar">
            <label className="pick">
              <span className="sr-only">조사할 코드</span>
              <select value={snap} onChange={(e) => setSnap(e.target.value)} required>
                {ready.map(({ r, s }) => <option key={s.id} value={s.id}>{snapshotLabel(r, s, repos)}</option>)}
              </select>
            </label>
            <span className="composer-hint">{log.trim() ? (ids.length ? `실패 테스트 ${ids.length}개를 찾았어요` : "로그에서 테스트 이름을 못 찾았어요. 그래도 조사할 수 있어요") : ""}</span>
            <button className="btn primary send" disabled={busy || !snap || !log.trim() || tooMany}>
              {busy ? "시작하는 중…" : <>조사 시작 <IconArrowUp size={14} /></>}
            </button>
          </div>
        </form>
      )}
      {dropped > 0 && <p className="hint" role="status">로그가 길어 앞부분 {dropped.toLocaleString("ko-KR")}자를 빼고 끝부분만 넣었어요.</p>}
      {err && <p className="formerr" role="alert">{err}</p>}

      {ready.length > 0 && (
        <details className="more">
          <summary>조사할 테스트 직접 고르기</summary>
          <p className="hint">한 줄에 하나, 최대 {MAX_TEST_IDS}개. 비워 두면 로그에서 찾은 테스트를 써요.</p>
          <textarea className="mono" rows={3} value={tests} spellCheck={false} aria-label="실패 테스트 ID"
            onChange={(e) => { setTests(e.target.value); setTestsTouched(true); }} />
          {tooMany && <p className="formerr" role="alert">테스트는 {MAX_TEST_IDS}개까지 넣을 수 있어요. 지금 {ids.length}개예요.</p>}
        </details>
      )}

      <ol className="flow" aria-label="진행 순서">
        <li><b>원인 찾기</b><span>로그·코드를 읽고 실패를 다시 돌려 봐요</span></li>
        <li><b>수정안 검증</b><span>Docker 안에서 테스트를 통과하는지 확인해요</span></li>
        <li><b>내가 승인</b><span>diff를 보고 승인해야 원본이 바뀌어요</span></li>
      </ol>
    </div>
  );
}
