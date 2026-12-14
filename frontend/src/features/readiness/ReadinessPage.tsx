import { useState, type ReactElement } from "react";
import type { Health } from "@/shared/api/types";
import { readinessChecks, type ReadinessCheck } from "./readiness";

function CommandChip({ command }: { command: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      className={`cmd${copied ? " done" : ""}`}
      onClick={() => navigator.clipboard?.writeText(command).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1400); })}
      aria-label={`${command} 복사`}
    >
      {command}<span className="copy">{copied ? "복사됨" : "복사"}</span>
    </button>
  );
}

const ICON: Record<ReadinessCheck["state"], ReactElement> = {
  ok: <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="m2.5 6.2 2.3 2.3 4.7-5" /></svg>,
  fail: <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M3 3l6 6M9 3 3 9" /></svg>,
  wait: <svg width="12" height="12" viewBox="0 0 12 12" fill="currentColor"><circle cx="2.5" cy="6" r="1.1" /><circle cx="6" cy="6" r="1.1" /><circle cx="9.5" cy="6" r="1.1" /></svg>,
};

function CheckRow({ c, open }: { c: ReadinessCheck; open: boolean }) {
  return (
    <li className="check">
      <div className="checkrow">
        <span className={`checkicon ${c.state}`} aria-hidden>{ICON[c.state]}</span>
        <div>
          <div><span className="checktitle">{c.title}</span><span className={`checkstate ${c.state}`}>{c.stateText}</span></div>
          <p className="checkdetail">{c.detail}</p>
          {open && c.issues.length > 0 && <ul className="issues">{c.issues.map((i) => <li key={i}>{i}</li>)}</ul>}
          {open && <p className="why">{c.why}</p>}
        </div>
        {c.command ? <CommandChip command={c.command} /> : <span />}
      </div>
    </li>
  );
}

export function ReadinessPage({ health, error }: { health: Health | null; error: string | null }) {
  if (error) {
    return (
      <div className="page narrow">
        <h1 className="title">서버에 연결할 수 없어요</h1>
        <p className="lede">브라우저는 127.0.0.1:8765의 Agent Service API와만 통신합니다. 터미널에서 서버를 켜고 다시 확인해 주세요.</p>
        <div style={{ marginTop: 16 }}><CommandChip command="make start" /></div>
        <p className="note" style={{ marginTop: 12 }}>{error}</p>
      </div>
    );
  }
  const checks = health ? readinessChecks(health) : [];
  const attention = checks.filter((c) => c.state !== "ok");
  const ok = checks.filter((c) => c.state === "ok");
  const ready = health?.status === "ready";

  return (
    <div className="page narrow">
      <h1 className="title">{!health ? "상태를 확인하는 중" : ready ? "조사를 시작할 수 있어요" : "준비할 것이 있어요"}</h1>
      <p className="lede">모델·DB·테스트 컨테이너·워커가 모두 이 Mac 안에서 돌아요. 실제로 확인한 값만 보여 줘요.</p>

      <section className="panel" aria-labelledby="ready-h">
          <div className="panelhead">
            <h2 id="ready-h">준비 조건</h2>
            <span className="meta">{health ? `${checks.length}개 중 ${ok.length}개 준비됨` : "확인 중"}</span>
          </div>
          <ul className="checklist">
            {[...attention, ...ok].map((c) => <CheckRow key={c.id} c={c} open={c.state !== "ok"} />)}
          </ul>
      </section>
    </div>
  );
}
