import type { ChatSource, ChatTurn } from "@/shared/api/types";

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources?: ChatSource[];
  /** set while the answer is still streaming */
  pending?: boolean;
  error?: string;
  truncated?: boolean;
  stopped?: boolean;
  dropped?: number;
}

export const MAX_TURNS = 40;
export const MAX_CHARS = 8000;
const KEY = "agent-service.chat.v1";

/** What the API gets: finished turns only, newest last, within the request limits. A user turn whose
 * answer failed is left out with that answer, so the conversation still alternates. */
export function historyForApi(messages: ChatMessage[]): ChatTurn[] {
  const out: ChatTurn[] = [];
  for (let i = 0; i < messages.length; i++) {
    const m = messages[i];
    if (m.role === "user") {
      const a = messages[i + 1];
      if (a && a.role === "assistant" && (a.error || a.pending || !a.content.trim())) { i++; continue; }
    }
    if (m.pending || m.error || !m.content.trim()) continue;
    out.push({ role: m.role, content: m.content.slice(0, MAX_CHARS) });
  }
  const tail = out.slice(-MAX_TURNS);
  while (tail.length && tail[0].role !== "user") tail.shift();
  return tail;
}

export type Inline = string | { cite: string };
export type Block = { kind: "code"; lang: string; text: string } | { kind: "text"; text: string; inline: Inline[] };

/** Answer text → paragraphs and fenced code blocks; `[S1]` becomes a citation. Never HTML. An
 * unclosed fence (still streaming) is shown as code so far. */
export function splitAnswer(text: string): Block[] {
  const blocks: Block[] = [];
  const re = /```([\w+-]*)\n?([\s\S]*?)(```|$)/g;
  let at = 0;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > at) pushText(blocks, text.slice(at, m.index));
    blocks.push({ kind: "code", lang: m[1], text: m[2].replace(/\n$/, "") });
    at = m.index + m[0].length;
    if (m[0].length === 0) break;
  }
  if (at < text.length) pushText(blocks, text.slice(at));
  return blocks;
}

function pushText(blocks: Block[], raw: string) {
  const text = raw.replace(/^\n+|\n+$/g, "");
  if (!text) return;
  const inline: Inline[] = [];
  let at = 0;
  for (const m of text.matchAll(/\[(S\d{1,2})\]/g)) {
    if (m.index! > at) inline.push(text.slice(at, m.index));
    inline.push({ cite: m[1] });
    at = m.index! + m[0].length;
  }
  if (at < text.length) inline.push(text.slice(at));
  blocks.push({ kind: "text", text, inline });
}

export function loadChat(): ChatMessage[] {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    if (!Array.isArray(v)) return [];
    return v.filter((m) => m && (m.role === "user" || m.role === "assistant") && typeof m.content === "string")
      .map((m) => (m.pending ? { ...m, pending: false, stopped: true } : m));   // a reload stops a streaming answer
  } catch { return []; }
}

export function saveChat(messages: ChatMessage[]) {
  try { localStorage.setItem(KEY, JSON.stringify(messages.slice(-80))); } catch { /* storage full: the chat still works */ }
}
