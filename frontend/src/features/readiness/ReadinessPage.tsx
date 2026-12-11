import { useState } from "react";
import type { Health } from "@/shared/api/types";
import { IconChevron } from "@/shared/components/Icons";
import { CanvasLegend } from "@/features/investigation/CanvasLegend";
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

const ICON: Record<ReadinessCheck["state"], string> = { ok: "✓", fail: "✕", wait: "…" };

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
  const [showOk, setShowOk] = useState(false);
  if (error) {
    return (
      <div className="page">
        <p className="eyebrow">준비 상태</p>
        <h1>API 서버에 연결할 수 없어요</h1>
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
    <div className="page">
      <div className="pagehead">
        <div>
          <p className="eyebrow">환경과 모델 계약</p>
          <h1>{!health ? "준비 상태를 확인하는 중" : ready ? "이 Mac에서 조사를 시작할 수 있어요" : "조사를 시작하기 전에 준비할 것이 있어요"}</h1>
          <p className="lede">
            Agent Service는 이 Mac 안에서만 동작합니다. 모델·DB·테스트 컨테이너가 모두 준비되어야 조사를 받습니다.
            준비 상태는 실제로 확인한 값만 보여 줍니다.
          </p>
        </div>
      </div>

      <div className="cols">
        <section className="panel" aria-labelledby="ready-h">
          <div className="panelhead">
            <h2 id="ready-h">준비 조건</h2>
            <span className="meta">{health ? `${checks.length}개 중 ${ok.length}개 준비됨` : "확인 중"}</span>
          </div>
          {health && (
            <div style={{ padding: "0 16px 12px" }}>
              <div className="meter" aria-hidden>{checks.map((c) => <span key={c.id} className={c.state === "ok" ? "ok" : c.state === "fail" ? "fail" : ""} />)}</div>
            </div>
          )}
          <ul className="checklist">
            {attention.map((c) => <CheckRow key={c.id} c={c} open />)}
          </ul>
          {ok.length > 0 && (
            <>
              <button className="collapsed" aria-expanded={showOk} onClick={() => setShowOk((v) => !v)}>
                <span className="checkicon ok" aria-hidden>✓</span> 준비된 항목 {ok.length}개
                <span className="chev"><IconChevron /></span>
              </button>
              {showOk && <ul className="checklist">{ok.map((c) => <CheckRow key={c.id} c={c} open={false} />)}</ul>}
            </>
          )}
        </section>

        <CanvasLegend />
      </div>
    </div>
  );
}
