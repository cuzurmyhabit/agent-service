import type { Health } from "@/shared/api/types";
import { IconMoon, IconRefresh, IconSun, Logo } from "@/shared/components/Icons";

interface Props {
  title: string;
  health: Health | null;
  error: string | null;
  checking: boolean;
  theme: "dark" | "light";
  onToggleTheme: () => void;
  onRefresh: () => void;
}

/** Layer 1: one line that says what is happening now and who holds it. */
export function TopBar({ title, health, error, checking, theme, onToggleTheme, onRefresh }: Props) {
  const model = !health
    ? { cls: "idle", text: "확인 중" }
    : health.model_ready
      ? { cls: "ok", text: "준비됨" }
      : health.model_locked
        ? { cls: "fail", text: "서버 응답 없음" }
        : { cls: "fail", text: "잠금 미확정" };
  const db = !health ? { cls: "idle", text: "확인 중" } : health.database_ready ? { cls: "ok", text: "준비됨" } : { cls: "fail", text: "준비 안 됨" };

  const now = error
    ? { dot: "fail", text: "API 서버에 연결할 수 없어요", who: "make dev 또는 make up으로 서버를 켜 주세요" }
    : !health
      ? { dot: "idle", text: "준비 상태 확인 중", who: "" }
      : health.active_job_id
        ? { dot: "live", text: "조사 진행 중", who: `작업 ${health.active_job_id.slice(0, 8)}` }
        : health.status === "ready"
          ? { dot: "ok", text: "새 조사를 시작할 수 있어요", who: "대기 중 · 담당 없음" }
          : { dot: "wait", text: "조사 전에 준비할 것이 있어요", who: `담당: 나 · ${health.issues.length}개 항목` };

  return (
    <header className="topbar">
      <div className="brand"><Logo /> Agent Service</div>
      <span className="crumb">/ <b>{title}</b></span>
      <div className="nowline" role="status" aria-live="polite">
        <span className={`dot ${now.dot}`} aria-hidden />
        <span>{now.text}</span>
        {now.who && <span className="who">· {now.who}</span>}
      </div>
      <div className="chips">
        <span className="chip commit" title="조사를 시작하면 기준 커밋이 표시됩니다"><span className="k">기준 커밋</span><span className="mono">—</span></span>
        <span className={`chip ${model.cls}`} title="생성 모델: qwen3:8b-q4_K_M (로컬)">
          <span className={`dot ${model.cls}`} aria-hidden /><span className="k">로컬 8B</span>{model.text}
        </span>
        <span className={`chip ${db.cls}`}><span className={`dot ${db.cls}`} aria-hidden /><span className="k">DB</span>{db.text}</span>
        <button className="iconbtn" onClick={onRefresh} aria-label="다시 확인" title="다시 확인" disabled={checking}><IconRefresh /></button>
        <button className="iconbtn" onClick={onToggleTheme} aria-label={theme === "dark" ? "밝은 테마로" : "어두운 테마로"} title="테마 전환">
          {theme === "dark" ? <IconSun /> : <IconMoon />}
        </button>
      </div>
    </header>
  );
}
