import { useCallback, useEffect, useState } from "react";
import { ApiError, WROTE, api, errorText } from "@/shared/api/client";
import type { Health, Repository, RunListItem } from "@/shared/api/types";
import { ChatPage } from "@/features/chat/ChatPage";
import { ReadinessPage } from "@/features/readiness/ReadinessPage";
import { NewRunPage } from "@/features/runs/NewRunPage";
import { RunView, type RunTab } from "@/features/runs/RunsPage";
import { SourcesPage } from "@/features/sources/SourcesPage";
import { Sidebar } from "./Sidebar";

/** Screens: a new investigation, one investigation (with its tabs), repositories, system status.
 * The old hashes (#runs, #sources, #readiness) still open the matching screen. */
export type View = "new" | "chat" | RunTab | "repos" | "status";
const TABS: RunTab[] = ["run", "canvas", "compare", "impact"];
const ALIAS: Record<string, View> = { runs: "run", sources: "repos", readiness: "status" };

const readRun = () => new URLSearchParams(location.search).get("run");
function readView(run: string | null): View {
  const h = location.hash.slice(1);
  const v = (ALIAS[h] ?? h) as View;
  if (TABS.includes(v as RunTab)) return run ? v : "new";
  if (v === "new" || v === "chat" || v === "repos" || v === "status") return v;
  return run ? "run" : "new";
}

type Theme = "dark" | "light";
const initialTheme = (): Theme => (localStorage.getItem("agent-service.theme.v2") as Theme | null) ?? "light";

export function App() {
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [runId, setRunIdState] = useState<string | null>(readRun);
  const [view, setView] = useState<View>(() => readView(readRun()));
  const [health, setHealth] = useState<Health | null>(null);
  const [healthErr, setHealthErr] = useState<string | null>(null);
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [repos, setRepos] = useState<Repository[]>([]);
  const [listErr, setListErr] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);   // until the first answer, "nothing yet" would be a guess

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("agent-service.theme.v2", theme);
  }, [theme]);

  // URL: ?run=<id>#<view>, so a reload or a copied link opens the same place
  const go = useCallback((v: View, id: string | null = runId) => {
    const q = new URLSearchParams(location.search);
    if (id) q.set("run", id); else q.delete("run");
    const search = q.toString();
    history.pushState(null, "", `${search ? `?${search}` : location.pathname}#${v}`);
    setRunIdState(id); setView(v);
  }, [runId]);
  useEffect(() => {
    const on = () => { const r = readRun(); setRunIdState(r); setView(readView(r)); };
    window.addEventListener("popstate", on); window.addEventListener("hashchange", on);
    return () => { window.removeEventListener("popstate", on); window.removeEventListener("hashchange", on); };
  }, []);

  const refreshHealth = useCallback(async () => {
    try { setHealth(await api.health()); setHealthErr(null); }
    catch (e) { setHealth(null); setHealthErr(e instanceof ApiError ? `${e.envelope?.code ?? e.status}: ${e.message}` : "연결 실패"); }
  }, []);
  const loadLists = useCallback(async () => {
    try { const [r, p] = await Promise.all([api.runs(), api.repositories()]); setRuns(r); setRepos(p); setListErr(null); setLoaded(true); }
    catch (e) { setListErr(errorText(e)); }
  }, []);

  useEffect(() => {
    void refreshHealth(); void loadLists();
    // a command was accepted: show its effect as soon as the worker has picked it up
    let soon: number | undefined;
    const on = () => { window.clearTimeout(soon); soon = window.setTimeout(() => { void refreshHealth(); void loadLists(); }, 1200); };
    window.addEventListener(WROTE, on);
    return () => { window.clearTimeout(soon); window.removeEventListener(WROTE, on); };
  }, [refreshHealth, loadLists]);
  const busy = !!health?.active_job_id || runs.some((r) => ["queued", "running", "cancelling"].includes(r.status));
  useEffect(() => {
    const t = window.setInterval(() => { void refreshHealth(); void loadLists(); }, busy ? 4000 : 15000);
    return () => window.clearInterval(t);
  }, [refreshHealth, loadLists, busy]);

  const current = runs.find((r) => r.id === runId);
  const main = view === "chat" ? <ChatPage repos={repos} health={health} />
    : view === "repos" ? <SourcesPage onChanged={loadLists} />
    : view === "status" ? <ReadinessPage health={health} error={healthErr} />
    : view === "new" || !runId ? <NewRunPage loaded={loaded} repos={repos} health={health} healthErr={healthErr} onCreated={(id) => { void loadLists(); go("run", id); }} onGo={go} />
    : <RunView key={runId} id={runId} tab={view} listItem={current} repos={repos} onTab={(t) => go(t)} onChanged={loadLists} />;

  return (
    <div className="shell">
      <Sidebar loaded={loaded} runs={runs} repos={repos} selected={view === "new" || view === "chat" || view === "repos" || view === "status" ? null : runId} view={view}
        health={health} healthErr={healthErr} listErr={listErr} theme={theme}
        onNew={() => go("new", null)} onOpen={(id) => go("run", id)} onGo={(v) => go(v, null)}
        onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))} />
      <main className="main" id="main">{main}</main>
    </div>
  );
}
