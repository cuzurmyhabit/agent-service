import { describe, expect, it } from "vitest";
import { historyForApi, splitAnswer, type ChatMessage } from "./chat";

const m = (role: "user" | "assistant", content: string, extra: Partial<ChatMessage> = {}): ChatMessage => ({ id: Math.random().toString(), role, content, ...extra });

describe("historyForApi", () => {
  it("keeps finished turns and drops a failed exchange", () => {
    const h = historyForApi([m("user", "a"), m("assistant", "b"), m("user", "c"), m("assistant", "", { error: "x" }), m("user", "d")]);
    expect(h).toEqual([{ role: "user", content: "a" }, { role: "assistant", content: "b" }, { role: "user", content: "d" }]);
  });
  it("starts with a user turn and stays within the limit", () => {
    const many = Array.from({ length: 50 }, (_, i) => m(i % 2 ? "assistant" : "user", `t${i}`));
    const h = historyForApi([...many, m("user", "last")]);
    expect(h.length).toBeLessThanOrEqual(40);
    expect(h[0].role).toBe("user");
    expect(h.at(-1)).toEqual({ role: "user", content: "last" });
  });
});

describe("splitAnswer", () => {
  it("separates code and turns citations into links, never HTML", () => {
    const b = splitAnswer("이유는 이래요 [S1].\n\n```python\nx = 1\n```\n<b>끝</b> [S2]");
    expect(b[0]).toEqual({ kind: "text", text: "이유는 이래요 [S1].", inline: ["이유는 이래요 ", { cite: "S1" }, "."] });
    expect(b[1]).toEqual({ kind: "code", lang: "python", text: "x = 1" });
    expect(b[2]).toEqual({ kind: "text", text: "<b>끝</b> [S2]", inline: ["<b>끝</b> ", { cite: "S2" }] });
  });
  it("shows an unfinished code block while streaming", () => {
    expect(splitAnswer("보세요\n```py\ndef f(")).toEqual([
      { kind: "text", text: "보세요", inline: ["보세요"] }, { kind: "code", lang: "py", text: "def f(" }]);
  });
});
