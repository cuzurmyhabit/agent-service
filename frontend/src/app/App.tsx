import { useCallback, useEffect, useState } from "react";
import { ApiError, WROTE, api } from "@/shared/api/client";
import type { Health } from "@/shared/api/types";
import { CanvasPage } from "@/features/investigation/CanvasPage";
import { ComparePage } from "@/features/investigation/ComparePage";
import { ImpactPage } from "@/features/investigation/ImpactPage";
import { ReadinessPage } from "@/features/readiness/ReadinessPage";
import { RunsPage } from "@/features/runs/RunsPage";
import { SourcesPage } from "@/features/sources/SourcesPage";
import { SideNav, type Screen } from "./SideNav";
import { TopBar } from "./TopBar";

const SCREENS: Screen[] = ["readiness", "sources", "runs", "canvas", "compare", "impact"];
const TITLES: Record<Screen, string> = { readiness: "준비 상태", sources: "근거 검색", runs: "실행 접수", canvas: "조사 캔버스", compare: "비교 실험", impact: "변경 영향" };

type Theme = "dark" | "light";
const initialTheme = (): Theme => (localStorage.getItem("agent-service.theme") as Theme | null) ?? "dark";

export function App() {
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [screen, setScreen] = useState<Screen>(() => (SCREENS.find((s) => `#${s}` === location.hash) ?? "readiness"));
  useEffect(() => { history.replaceState(null, "", `${location.search}${screen === "readiness" ? "#" : `#${screen}`}`); }, [screen]);
  useEffect(() => {
    const on = () => setScreen(SCREENS.find((s) => `#${s}` === location.hash) ?? "readiness");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkedAt, setCheckedAt] = useState<Date | null>(null);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("agent-service.theme", theme);
  }, [theme]);

  const refresh = useCallback(async () => {
    setChecking(true);
    try {
      setHealth(await api.health());
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? `${e.envelope?.code ?? e.status}: ${e.message}` : "연결 실패");
      setHealth(null);
    } finally {
      setChecking(false);
      setCheckedAt(new Date());
    }
  }, []);

  useEffect(() => {
    void refresh();
    // a command was accepted: show the job as soon as the worker has picked it up
    let soon: number | undefined;
    const on = () => { window.clearTimeout(soon); soon = window.setTimeout(() => void refresh(), 1500); };
    window.addEventListener(WROTE, on);
    return () => { window.clearTimeout(soon); window.removeEventListener(WROTE, on); };
  }, [refresh]);
  const working = !!health?.active_job_id;
  useEffect(() => {
    const t = setInterval(() => void refresh(), working ? 5000 : 15000);
    return () => clearInterval(t);
  }, [refresh, working]);

  return (
    <div className="shell">
      <TopBar title={TITLES[screen]} health={health} error={error} checking={checking} theme={theme} onRefresh={refresh}
        onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))} />
      <SideNav screen={screen} onSelect={setScreen} />
      <main className="main" id="main">{screen === "sources" ? <SourcesPage /> : screen === "runs" ? <RunsPage /> : screen === "canvas" ? <CanvasPage />
        : screen === "compare" ? <ComparePage /> : screen === "impact" ? <ImpactPage /> : <ReadinessPage health={health} error={error} />}</main>
      <footer className="footbar">
        <span>Agent Service {health?.version ?? ""}</span>
        <span>127.0.0.1 전용 · 외부 전송 없음</span>
        <span className="spacer" />
        <span>{checkedAt ? `마지막 확인 ${checkedAt.toLocaleTimeString("ko-KR")}` : "확인 전"}</span>
      </footer>
    </div>
  );
}
