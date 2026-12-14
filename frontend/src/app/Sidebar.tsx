import type { Health, Repository, RunListItem } from "@/shared/api/types";
import { IconChat, IconFolder, IconMoon, IconPlus, IconPulse, IconSun, Logo } from "@/shared/components/Icons";
import { repoName, runLabel, when } from "@/features/runs/runs";
import type { View } from "./App";

/** Today: the time. Earlier: the date only, so the status keeps its one line. */
function listTime(iso: string, now = new Date()): string {
  const d = new Date(iso);
  return d.toDateString() === now.toDateString()
    ? d.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit" })
    : `${d.getMonth() + 1}월 ${d.getDate()}일`;
}

interface Props {
  loaded: boolean; runs: RunListItem[]; repos: Repository[]; selected: string | null; view: View;
  health: Health | null; healthErr: string | null; listErr: string | null; theme: "dark" | "light";
  onNew: () => void; onOpen: (id: string) => void; onGo: (v: View) => void; onToggleTheme: () => void;
}

/** What the person needs all the time: start a new investigation, go back to one, and whether the Mac is ready. */
export function Sidebar({ loaded, runs, repos, selected, view, health, healthErr, listErr, theme, onNew, onOpen, onGo, onToggleTheme }: Props) {
  const sys = healthErr ? { cls: "fail", text: "서버에 연결 안 됨" }
    : !health ? { cls: "idle", text: "확인 중" }
    : health.active_job_id ? { cls: "live", text: "작업 중" }
    : health.status === "ready" ? { cls: "ok", text: "준비됨" }
    : { cls: "fail", text: `준비 필요 ${health.issues.length}개` };
  return (
    <nav className="side" aria-label="조사">
      <div className="sidehead">
        <span className="brand"><Logo size={18} /> Agent Service</span>
        <button className="iconbtn" onClick={onToggleTheme} aria-label={theme === "dark" ? "밝은 테마로" : "어두운 테마로"} title="테마 전환">
          {theme === "dark" ? <IconSun /> : <IconMoon />}
        </button>
      </div>
      <button className={`newbtn${view === "new" ? " on" : ""}`} onClick={onNew}><IconPlus /> 새 조사</button>
      <button className={`sidelink chatlink${view === "chat" ? " on" : ""}`} onClick={() => onGo("chat")}><IconChat /> 모델에게 질문하기</button>

      <div className="sidelabel">조사 기록</div>
      <ul className="sideruns">
        {runs.map((r) => {
          const [label, cls] = runLabel(r.status, r.patch_status);
          return (
            <li key={r.id}>
              <button className={`siderun${r.id === selected ? " on" : ""}`} onClick={() => onOpen(r.id)} aria-current={r.id === selected ? "page" : undefined}>
                <span className="siderun-name">{repoName(repos, r.snapshot_id) || "저장소"}{r.model_is_fake && <span className="tag fake">가짜 모델</span>}</span>
                <span className="siderun-meta"><span className={`dot ${cls}`} aria-hidden /><span className="siderun-label">{label}</span><span className="siderun-time" title={when(r.created_at)}>{listTime(r.created_at)}</span></span>
              </button>
            </li>
          );
        })}
        {loaded && runs.length === 0 && !listErr && <li className="sideempty">아직 조사가 없어요.</li>}
        {listErr && <li className="sideempty err">{listErr}</li>}
      </ul>

      <div className="sidefoot">
        <button className={`sidelink${view === "repos" ? " on" : ""}`} onClick={() => onGo("repos")}>
          <IconFolder /> 저장소 <span className="count">{repos.length}</span>
        </button>
        <button className={`sidelink${view === "status" ? " on" : ""}`} onClick={() => onGo("status")} title={health?.issues.join("\n") || undefined}>
          <IconPulse /> 상태 <span className="sysstate"><span className={`dot ${sys.cls}`} aria-hidden />{sys.text}</span>
        </button>
      </div>
    </nav>
  );
}
