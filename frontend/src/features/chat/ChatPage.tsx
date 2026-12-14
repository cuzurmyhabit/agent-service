import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, chatStream, errorText } from "@/shared/api/client";
import type { ChatSource, Health, Repository, SourceContent } from "@/shared/api/types";
import { IconArrowUp } from "@/shared/components/Icons";
import { SourceViewer, type LineRange } from "@/features/sources/SourcesPage";
import { snapshotLabel } from "@/features/runs/runs";
import { MAX_CHARS, historyForApi, loadChat, saveChat, splitAnswer, type ChatMessage } from "./chat";

const EXAMPLES = [{ q: "pytest fixture는 언제 쓰면 좋아?" }, { q: "datetime의 naive와 aware 차이를 알려 줘" },
  { q: "이 저장소에서 날짜는 어떤 시간대로 계산돼?", code: true }];
const SNAP_KEY = "agent-service.chat.snapshot";
const newId = () => crypto.randomUUID();

function Answer({ m, onCite }: { m: ChatMessage; onCite: (s: ChatSource) => void }) {
  const blocks = useMemo(() => splitAnswer(m.content), [m.content]);
  const byAlias = new Map((m.sources ?? []).map((s) => [s.alias, s]));
  return (
    <div className="answer">
      {blocks.map((b, i) => b.kind === "code"
        ? <pre key={i} className="answer-code mono"><code>{b.text}</code></pre>
        : <p key={i}>{b.inline.map((x, j) => {
          if (typeof x === "string") return x;
          const s = byAlias.get(x.cite);
          return s ? <button key={j} className="cite" onClick={() => onCite(s)} title={`${s.path}:${s.start_line}–${s.end_line}`}>{x.cite}</button>
            : <span key={j} className="cite off" title="이 번호의 근거는 없어요">{x.cite}</span>;
        })}</p>)}
      {m.pending && !m.content && <p className="thinking" aria-live="polite"><span className="dot live" aria-hidden />답을 만드는 중… 조사 중인 작업이 있으면 그 뒤에 이어서 답해요.</p>}
      {m.pending && m.content && <span className="caret" aria-hidden />}
      {m.truncated && <p className="hint">답이 길어 중간에 끊겼어요. "이어서"라고 보내면 계속해요.</p>}
      {m.stopped && <p className="hint">여기서 멈췄어요.</p>}
      {m.error && <p className="formerr" role="alert">{m.error}</p>}
      {(m.sources?.length ?? 0) > 0 && (
        <div className="answer-sources">
          <span className="hint">참고한 코드</span>
          {m.sources!.map((s) => (
            <button key={s.alias} className="evchip" onClick={() => onCite(s)}>
              <span className="alias">{s.alias}</span><span className="mono">{s.path}<span className="dimmed">:{s.start_line}–{s.end_line}</span></span>
            </button>
          ))}
        </div>
      )}
      {(m.dropped ?? 0) > 0 && <p className="hint">대화가 길어 앞쪽 {m.dropped}번의 주고받기는 모델에 보내지 않았어요.</p>}
    </div>
  );
}

/** Ask the local model anything; optionally ground the answer in one indexed commit. */
export function ChatPage({ repos, health }: { repos: Repository[]; health: Health | null }) {
  const [messages, setMessages] = useState<ChatMessage[]>(loadChat);
  const [input, setInput] = useState("");
  const [snap, setSnap] = useState(() => localStorage.getItem(SNAP_KEY) ?? "");
  const [open, setOpen] = useState<{ range: LineRange; content: SourceContent | null } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const busy = messages.some((m) => m.pending);

  const ready = repos.flatMap((r) => (r.snapshots ?? []).filter((s) => s.index_status === "ready").map((s) => ({ r, s })))
    .sort((a, b) => b.s.created_at.localeCompare(a.s.created_at));
  useEffect(() => { if (snap && repos.length && !ready.some((x) => x.s.id === snap)) setSnap(""); }, [repos, ready, snap]);
  useEffect(() => { localStorage.setItem(SNAP_KEY, snap); }, [snap]);
  useEffect(() => { if (!busy) saveChat(messages); }, [messages, busy]);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [messages]);
  useEffect(() => () => abort.current?.abort(), []);

  const patch = (id: string, f: (m: ChatMessage) => ChatMessage) => setMessages((cur) => cur.map((m) => (m.id === id ? f(m) : m)));

  const send = async (text: string, snapshotId = snap) => {
    const q = text.trim();
    if (!q || busy) return;
    const user: ChatMessage = { id: newId(), role: "user", content: q.slice(0, MAX_CHARS) };
    const bot: ChatMessage = { id: newId(), role: "assistant", content: "", pending: true };
    const next = [...messages, user];
    setMessages([...next, bot]); setInput(""); setErr(null);
    const ctl = new AbortController(); abort.current = ctl;
    try {
      await chatStream({ messages: historyForApi(next), ...(snapshotId ? { snapshot_id: snapshotId } : {}) }, ctl.signal, (e) => {
        if (e.type === "start") patch(bot.id, (m) => ({ ...m, sources: e.sources, dropped: e.dropped_turns }));
        else if (e.type === "delta") patch(bot.id, (m) => ({ ...m, content: m.content + e.text }));
        else if (e.type === "done") patch(bot.id, (m) => ({ ...m, pending: false, truncated: e.truncated }));
        else patch(bot.id, (m) => ({ ...m, pending: false, error: `${e.message} (${e.code})` }));
      });
      patch(bot.id, (m) => (m.pending ? { ...m, pending: false, stopped: !m.error } : m));
    } catch (e) {
      if (ctl.signal.aborted) patch(bot.id, (m) => ({ ...m, pending: false, stopped: true }));
      else patch(bot.id, (m) => ({ ...m, pending: false, error: e instanceof ApiError || e instanceof TypeError ? errorText(e) : "답을 받지 못했어요." }));
    } finally { abort.current = null; }
  };

  const openSource = async (s: ChatSource) => {
    const range = { path: s.path, start_line: s.start_line, end_line: s.end_line };
    setOpen({ range, content: null });
    try { setOpen({ range, content: await api.source(s.source_version_id, Math.max(1, s.start_line - 4), s.end_line + 4) }); }
    catch (x) { setErr(errorText(x)); setOpen(null); }
  };

  const modelDown = health && !health.model_ready;
  return (
    <div className="chatpage">
      <div className="chatscroll">
        <div className="chatcol">
          {messages.length === 0 ? (
            <div className="chatempty">
              <h1 className="title">무엇이든 물어보세요</h1>
              <p className="lede">이 Mac의 8B 모델이 답해요. 질문은 밖으로 나가지 않아요. 아래에서 저장소를 고르면 그 코드에서 찾은 부분을 근거로 답해요.</p>
              <div className="examples">{EXAMPLES.filter((x) => !x.code || ready.length > 0).map((x) => (
                <button key={x.q} className="chip" disabled={!!modelDown} onClick={() => {
                  // a question about "this repository" needs one: use the newest indexed commit if none is picked
                  const id = x.code && !snap ? ready[0].s.id : snap;
                  if (id !== snap) setSnap(id);
                  void send(x.q, id);
                }}>{x.q}</button>))}</div>
            </div>
          ) : (
            <>
              <div className="chathead">
                <span className="hint">로컬 8B와의 대화 · 이 브라우저에만 저장돼요</span>
                <button className="linkbtn" onClick={() => { abort.current?.abort(); setMessages([]); }} disabled={busy}>새 대화</button>
              </div>
              <ol className="msgs">
                {messages.map((m) => (
                  <li key={m.id} className={`msg ${m.role}`}>
                    {m.role === "user" ? <div className="bubble">{m.content}</div> : <Answer m={m} onCite={(s) => void openSource(s)} />}
                  </li>
                ))}
              </ol>
            </>
          )}
          <div ref={end} />
        </div>
      </div>

      <div className="chatdock">
        <div className="chatcol">
          {modelDown && <p className="notice fail"><span className="dot fail" aria-hidden />로컬 모델이 준비되지 않았어요. 터미널에서 make start로 켜 주세요.</p>}
          {err && <p className="formerr" role="alert">{err}</p>}
          <form className="composer chatbox" onSubmit={(e) => { e.preventDefault(); void send(input); }}>
            <label className="sr-only" htmlFor="ask">질문</label>
            <textarea id="ask" rows={2} value={input} maxLength={MAX_CHARS} placeholder="질문을 입력하세요 (Enter로 보내기, Shift+Enter로 줄바꿈)"
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {   // Korean input composes characters: Enter during composition only finishes the syllable
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(input); }
              }} />
            <div className="composer-bar">
              <label className="pick">
                <span className="sr-only">근거로 쓸 코드</span>
                <select value={snap} onChange={(e) => setSnap(e.target.value)}>
                  <option value="">코드 근거 없이</option>
                  {ready.map(({ r, s }) => <option key={s.id} value={s.id}>{snapshotLabel(r, s, repos)} 코드 참고</option>)}
                </select>
              </label>
              <span className="composer-hint" />
              {busy ? <button type="button" className="btn send" onClick={() => abort.current?.abort()}>멈추기</button>
                : <button className="btn primary send" disabled={!input.trim() || !!modelDown}>보내기 <IconArrowUp size={14} /></button>}
            </div>
          </form>
        </div>
      </div>

      {open && <SourceViewer hit={open.range} content={open.content} onClose={() => setOpen(null)} />}
    </div>
  );
}
