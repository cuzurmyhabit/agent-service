import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorText, newKey } from "@/shared/api/client";
import { IconClose } from "@/shared/components/Icons";
import type { Repository, SearchHit, SearchResult, Snapshot, SnapshotDetail, SourceContent } from "@/shared/api/types";

export const KIND_LABEL: Record<string, string> = { code: "코드", test: "테스트", document: "문서", config: "설정", log: "로그" };
const INDEX_LABEL: Record<Snapshot["index_status"], [string, string]> = {
  not_indexed: ["색인 전", "idle"], queued: ["대기", "wait"], indexing: ["색인 중", "live"], ready: ["검색 가능", "ok"], failed: ["실패", "fail"],
};
const REASON_LABEL: Record<string, string> = {
  secret_file: "비밀 파일", generated: "생성물", file_too_large: "1MiB 초과", unsupported_type: "지원하지 않는 형식", symlink: "심벌 링크",
  binary: "바이너리", not_utf8: "UTF-8 아님", file_count_limit: "파일 수 제한", total_size_limit: "전체 크기 제한", submodule_or_non_blob: "하위 모듈",
};
const EXAMPLES = ["report_date", "보고 기준일은 UTC 자정", "timezone of the runner changes the report day", "밀리초를 초로 바꾸는 함수"];

const short = (h: string, n = 7) => h.slice(0, n);

function useKey() {
  // Same key while the same intent is retried; a new key after success.
  const ref = useRef(newKey());
  return { key: () => ref.current, rotate: () => { ref.current = newKey(); } };
}

export interface LineRange { path: string; start_line: number; end_line: number }

export function SourceViewer({ hit, content, onClose }: { hit: LineRange; content: SourceContent | null; onClose: () => void }) {
  const lines = content?.text.split("\n") ?? [];
  return (
    <section className="panel viewer" aria-label="원본 보기">
      <div className="panelhead">
        <div style={{ minWidth: 0 }}>
          <h2 className="mono" style={{ fontSize: 13 }}>{hit.path}<span className="dimmed">:{hit.start_line}–{hit.end_line}</span></h2>
          {content && (
            <span className="meta">
              {KIND_LABEL[content.source.kind]} · 스냅샷 원본 sha256 <span className="mono">{short(content.source.content_hash, 12)}</span>
            </span>
          )}
        </div>
        <button className="iconbtn" onClick={onClose} aria-label="원본 닫기"><IconClose /></button>
      </div>
      {!content ? <p className="pad note">불러오는 중…</p> : (
        <pre className="code" tabIndex={0}>
          {lines.map((l, i) => {
            const n = content.start_line + i;
            const on = n >= hit.start_line && n <= hit.end_line;
            return <div key={n} className={`ln${on ? " hl" : ""}`}><span className="no">{n}</span><span className="tx">{l || " "}</span></div>;
          })}
        </pre>
      )}
      {content?.truncated && <p className="pad note">400줄까지만 보여 줍니다.</p>}
    </section>
  );
}

function HitRow({ h, rank, active, onOpen }: { h: SearchHit; rank: number; active: boolean; onOpen: () => void }) {
  const why = [
    h.exact && "이름 정확 일치",
    h.keyword_rank && `키워드 ${h.keyword_rank}위`,
    h.semantic_rank && `의미 ${h.semantic_rank}위`,
  ].filter(Boolean) as string[];
  const preview = h.body.split("\n").filter((l) => l.trim()).slice(0, 3).join("\n");
  return (
    <li>
      <button className={`hit${active ? " active" : ""}`} onClick={onOpen} aria-pressed={active}>
        <span className="hitrank">{rank}</span>
        <span className="hitmain">
          <span className="hitpath"><span className="mono">{h.path}</span><span className="dimmed">:{h.start_line}–{h.end_line}</span>
            <span className={`tag k-${h.kind}`}>{KIND_LABEL[h.kind] ?? h.kind}</span>
            {h.symbol && <span className="sym mono">{h.symbol}</span>}
          </span>
          <code className="hitprev">{preview}</code>
          <span className="why">{why.map((w) => <span key={w}>{w}</span>)}</span>
        </span>
      </button>
    </li>
  );
}

export function SourcesPage({ onChanged }: { onChanged?: () => void } = {}) {
  const [repos, setRepos] = useState<Repository[]>([]);
  const [repoId, setRepoId] = useState<string | null>(null);
  const [snapId, setSnapId] = useState<string | null>(null);
  const current = useRef<string | null>(null);
  current.current = snapId;   // answers for a snapshot that is no longer selected are dropped
  const indexJob = useRef<{ snap: string; job: string } | null>(null);
  const [detail, setDetail] = useState<SnapshotDetail | null>(null);
  const [path, setPath] = useState("");
  const [revision, setRevision] = useState("HEAD");
  const [q, setQ] = useState("");
  const [result, setResult] = useState<SearchResult | null>(null);
  const [open, setOpen] = useState<{ hit: SearchHit; content: SourceContent | null } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [showExcluded, setShowExcluded] = useState(false);
  const regKey = useKey(); const snapKey = useKey(); const idxKey = useKey();

  const load = useCallback(async () => {
    try {
      const r = await api.repositories();
      setRepos(r);
      return r;
    } catch (e) { setErr(errorText(e)); return []; }
  }, []);

  const pickRepo = (r: Repository) => { setRepoId(r.id); pickSnap(r.snapshots?.at(-1)?.id ?? null); };
  const pickSnap = (id: string | null) => { setSnapId(id); setDetail(null); setResult(null); setOpen(null); setShowExcluded(false); };

  useEffect(() => { void load().then((r) => {   // open on the newest snapshot
    const last = r.filter((x) => x.snapshots?.length).at(-1) ?? r.at(-1);
    if (last) { setRepoId(last.id); setSnapId(last.snapshots?.at(-1)?.id ?? null); }
  }); }, [load]);

  const refresh = useCallback(async (id: string) => {
    try { const d = await api.snapshot(id); if (current.current === id) setDetail(d); return d; }
    catch (e) { if (current.current === id) setErr(errorText(e)); return null; }
  }, []);
  useEffect(() => { if (snapId) void refresh(snapId); }, [snapId, refresh]);

  // Follow an index job from the stored status, so it also works after a reload or on another screen.
  const indexing = detail?.index_status === "queued" || detail?.index_status === "indexing";
  useEffect(() => {
    if (!snapId || !indexing) return;
    const t = window.setInterval(() => void refresh(snapId).then(async (d) => {
      if (!d || d.index_status === "queued" || d.index_status === "indexing") return;
      void load(); onChanged?.();
      const j = indexJob.current;
      if (d.index_status === "failed" && j?.snap === snapId) {
        const job = await api.job(j.job).catch(() => null);
        setErr(`색인 실패: ${job?.error?.message ?? "워커 로그를 확인하세요"}`);
      }
    }), 1000);
    return () => window.clearInterval(t);
  }, [snapId, indexing, refresh, load]);

  const repoOf = useMemo(() => repos.find((r) => r.id === repoId), [repos, repoId]);

  async function run<T>(label: string, f: () => Promise<T>): Promise<T | undefined> {
    setBusy(label); setErr(null);
    try { return await f(); } catch (e) { setErr(errorText(e)); return undefined; } finally { setBusy(null); }
  }

  // Adding a repository also pins its HEAD and starts indexing: one step for the person, three commands for the server.
  const register = () => run("register", async () => {
    const r = await api.createRepository(path.trim(), path.trim().split("/").filter(Boolean).at(-1) || "repo", regKey.key());
    regKey.rotate(); setPath(""); await load(); pickRepo(r);
    const s = await api.createSnapshot(r.id, "HEAD", snapKey.key());
    snapKey.rotate(); pickSnap(s.id);
    const job = await api.indexSnapshot(s.id, idxKey.key());
    idxKey.rotate(); indexJob.current = { snap: s.id, job: job.id };
    await refresh(s.id); await load(); onChanged?.();
  });

  const snapshot = () => repoOf && run("snapshot", async () => {
    const s = await api.createSnapshot(repoOf.id, revision.trim(), snapKey.key());
    snapKey.rotate(); pickSnap(s.id); await load(); onChanged?.();
  });

  const index = () => snapId && run("index", async () => {
    const job = await api.indexSnapshot(snapId, idxKey.key());
    idxKey.rotate();
    indexJob.current = { snap: snapId, job: job.id };
    await refresh(snapId); await load(); onChanged?.();
  });

  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (busy !== "search") { setSlow(false); return; }
    const t = window.setTimeout(() => setSlow(true), 2000);
    return () => window.clearTimeout(t);
  }, [busy]);
  const search = (query = q) => snapId && query.trim() && run("search", async () => {
    setQ(query); setOpen(null);
    const r = await api.search(snapId, query.trim());
    if (current.current === snapId) setResult(r);
  });

  const openHit = async (hit: SearchHit) => {
    setOpen({ hit, content: null });
    try {
      const start = Math.max(1, hit.start_line - 6);
      const content = await api.source(hit.source_version_id, start, hit.end_line + 6);
      setOpen({ hit, content });
    } catch (e) { setErr(errorText(e)); setOpen(null); }
  };

  const status = detail ? INDEX_LABEL[detail.index_status] : null;
  const ready = detail?.index_status === "ready";

  return (
    <div className="page wide">
      <h1 className="title">저장소</h1>
      <p className="lede">조사할 Git 저장소 폴더를 추가하세요. 커밋 하나를 고정해서 읽기 때문에, 조사하는 동안 파일을 고쳐도 결과가 섞이지 않아요. 코드는 이 Mac 밖으로 나가지 않아요.</p>

      {err && <div className="alert" role="alert"><span className="dot fail" aria-hidden /> {err}<button className="iconbtn" onClick={() => setErr(null)} aria-label="닫기"><IconClose /></button></div>}

      <div className="srcgrid">
        <aside className="stack">
          <form className="addrepo" onSubmit={(e) => { e.preventDefault(); void register(); }}>
            <label htmlFor="repo-path">저장소 추가</label>
            <div className="row">
              <input id="repo-path" className="mono" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/Users/me/projects/my-app" spellCheck={false} required />
              <button className="btn primary" disabled={busy !== null || !path.trim()}>{busy === "register" ? "추가하는 중…" : "추가"}</button>
            </div>
            <p className="hint">Git 저장소의 최상위 폴더 절대 경로. 추가하면 지금 HEAD를 고정하고 검색 준비(색인)까지 해요.</p>
          </form>
          <section className="panel">
            <div className="panelhead"><h2>추가한 저장소</h2><span className="meta">{repos.length}개</span></div>
            <ul className="repolist">
              {repos.map((r) => (
                <li key={r.id}>
                  <button className={`reponame${r.id === repoId ? " on" : ""}`} aria-pressed={r.id === repoId} onClick={() => pickRepo(r)}>{r.display_name}</button>
                  <div className="repopath mono" title={r.source_path}>{r.source_path}</div>
                  <div className="snaps">
                    {(r.snapshots ?? []).map((s) => (
                      <button key={s.id} className={`snap${s.id === snapId ? " on" : ""}`} onClick={() => { setRepoId(r.id); pickSnap(s.id); }}>
                        <span className="mono">{short(s.commit)}</span>
                        <span className={`dot ${INDEX_LABEL[s.index_status][1]}`} aria-hidden />
                        <span>{INDEX_LABEL[s.index_status][0]}</span>
                      </button>
                    ))}
                    {!r.snapshots?.length && <span className="note">스냅샷 없음</span>}
                  </div>
                </li>
              ))}
              {repos.length === 0 && <li className="hint">아직 없어요. 위에 폴더 경로를 넣어 보세요.</li>}
            </ul>
          </section>

        </aside>

        <div className="stack">
          {repoOf && !snapId && (
            <section className="panel"><p className="pad note">{repoOf.display_name}에는 아직 고정한 커밋이 없어요.</p>
              <form className="form row" onSubmit={(e) => { e.preventDefault(); void snapshot(); }}>
                <label>커밋·브랜치·태그<input className="mono" value={revision} onChange={(e) => setRevision(e.target.value)} spellCheck={false} maxLength={100} required /></label>
                <button className="btn primary" disabled={busy !== null || !revision.trim()}>{busy === "snapshot" ? "고정 중…" : "고정"}</button>
              </form></section>
          )}
          {detail && status && (
            <section className="panel">
              <div className="snaphead">
                <div>
                  <div className="kv"><span>커밋</span><b className="mono">{short(detail.commit, 12)}</b></div>
                  <div className="kv"><span>원본 트리</span><b className="mono">{short(detail.source_tree_hash, 12)}</b></div>
                  <div className="kv"><span>포함</span><b>{detail.included_files}개 · {(detail.included_bytes / 1024).toFixed(1)}KB</b></div>
                  <div className="kv"><span>제외</span><b>{detail.excluded.length}개</b></div>
                </div>
                <div className="snapact">
                  <span className={`chip ${status[1] === "live" ? "wait" : status[1]}`}><span className={`dot ${status[1]}`} aria-hidden />{status[0]}</span>
                  <button className="btn" onClick={() => void index()} disabled={busy !== null || indexing}>
                    {busy === "index" || indexing ? "색인 중…" : ready ? "다시 색인" : "색인"}
                  </button>
                </div>
              </div>
              {repoOf && (
                <details className="fold inpanel">
                  <summary><span>다른 커밋으로 고정</span></summary>
                  <form className="form row" onSubmit={(e) => { e.preventDefault(); void snapshot(); }}>
                    <label>커밋·브랜치·태그<input className="mono" value={revision} onChange={(e) => setRevision(e.target.value)} spellCheck={false} maxLength={100} required /></label>
                    <button className="btn" disabled={busy !== null || !revision.trim()}>{busy === "snapshot" ? "고정 중…" : "고정"}</button>
                  </form>
                </details>
              )}
              {detail.excluded.length > 0 && (
                <>
                  <button className="collapsed" aria-expanded={showExcluded} onClick={() => setShowExcluded((v) => !v)}>
                    제외한 파일 {detail.excluded.length}개 · 이유와 함께 기록됨<span className="chev">›</span>
                  </button>
                  {showExcluded && (
                    <ul className="excluded">{detail.excluded.map((x) => <li key={x.path}><span className="mono">{x.path}</span><span className="tag">{REASON_LABEL[x.reason] ?? x.reason}</span></li>)}</ul>
                  )}
                </>
              )}
            </section>
          )}

          <section className="panel">
            <div className="panelhead"><h2>코드에서 찾기</h2><span className="meta">조사 때 모델이 쓰는 것과 같은 검색</span></div>
            <form className="searchbar" onSubmit={(e) => { e.preventDefault(); void search(); }}>
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={ready ? "한국어·영어로 질문하거나 함수 이름을 넣어 보세요" : indexing ? "색인이 끝나면 검색할 수 있어요" : "먼저 스냅샷을 색인하세요"}
                disabled={!ready} maxLength={300} aria-label="검색어" />
              <button className="btn primary" disabled={!ready || busy !== null || !q.trim()}>{busy === "search" ? "찾는 중…" : "검색"}</button>
            </form>
            {slow && <p className="note" role="status">첫 검색은 임베딩 모델을 불러오느라 10초 넘게 걸릴 수 있어요.</p>}
            {ready && !result && (
              <div className="examples">{EXAMPLES.map((x) => <button key={x} className="chip" onClick={() => void search(x)}>{x}</button>)}</div>
            )}
            {result && (
              <>
                <div className="resulthead">
                  <span>“{result.query}” · {result.hits.length}건</span>
                  <span className="meta" title={`키워드 + 의미(E5) + 이름 일치 · 임베딩 지문 ${short(result.embedding_fingerprint, 10)}`}>키워드·의미 검색</span>
                </div>
                <ol className="hits">
                  {result.hits.map((h, i) => <HitRow key={h.chunk_id} h={h} rank={i + 1} active={open?.hit.chunk_id === h.chunk_id} onOpen={() => void openHit(h)} />)}
                </ol>
                {result.hits.length === 0 && <p className="pad note">찾은 근거가 없어요. 근거가 없다는 것도 결과로 남깁니다.</p>}
              </>
            )}
          </section>
        </div>

        {open && <SourceViewer hit={open.hit} content={open.content} onClose={() => setOpen(null)} />}
      </div>
    </div>
  );
}
