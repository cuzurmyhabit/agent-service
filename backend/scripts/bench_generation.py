"""Generation speed on this Mac, same requests to each backend (no app, no DB).

    uv run --project backend --frozen python backend/scripts/bench_generation.py ollama            # config/app.yaml server (11435)
    uv run --project backend --frozen python backend/scripts/bench_generation.py kapitsa <label>   # Kapitsa server (11436), label e.g. dflash / no-dflash

Three request shapes taken from the app's real calls (short decision, longer hypothesis list,
small edit), each with a JSON Schema constraint, temperature 0, thinking off; every shape runs
3 times after one warm-up. Reported: wall seconds per request, output tokens, output tokens per
wall second, and whether the three outputs were identical. Appends to backend/eval/results/bench-generation.jsonl.
Nothing else is running is NOT checked: run it alone.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import UTC, datetime

import httpx

from agent_service.core.config import BACKEND_ROOT, load_settings

SRC = (BACKEND_ROOT / "eval/corpus/shop/shop/cart.py").read_text() + (BACKEND_ROOT / "eval/corpus/shop/shop/discounts.py").read_text()
LOG = "FAILED tests/test_cart.py::test_total_with_coupon - AssertionError: assert 1080 == 1000\n"
SHAPES = {
    "decide": ([{"role": "system", "content": "You pick the next debugging action. JSON only."},
                {"role": "user", "content": f"Failure log:\n{LOG}\nSource S1 shop/cart.py + shop/discounts.py:\n{SRC}\nPick one action: search, read or finish, with a one-sentence reason."}],
               {"type": "object", "properties": {"action": {"enum": ["search", "read", "finish"]}, "reason": {"type": "string"}}, "required": ["action", "reason"]}),
    "hypothesize": ([{"role": "system", "content": "You are a debugging assistant. JSON only."},
                     {"role": "user", "content": f"Failure log:\n{LOG}\nSource:\n{SRC}\nGive three distinct hypotheses about the cause. Each: label (short), summary (3 sentences), expected_observation (2 sentences)."}],
                    {"type": "object", "properties": {"hypotheses": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "object",
                     "properties": {"label": {"type": "string"}, "summary": {"type": "string"}, "expected_observation": {"type": "string"}},
                     "required": ["label", "summary", "expected_observation"]}}}, "required": ["hypotheses"]}),
    "edit": ([{"role": "system", "content": "You write minimal code edits. JSON only."},
              {"role": "user", "content": f"Failure log:\n{LOG}\nSource S1 (shop/discounts.py + shop/cart.py):\n{SRC}\nPropose one edit: old_text (an exact line from the source) and new_text, and a one-sentence rationale."}],
             {"type": "object", "properties": {"old_text": {"type": "string"}, "new_text": {"type": "string"}, "rationale": {"type": "string"}},
              "required": ["old_text", "new_text", "rationale"]}),
}


def call(backend: str, base: str, model: str, msgs, schema) -> tuple[float, int, str, dict]:
    t0 = time.perf_counter()
    with httpx.Client(base_url=base, timeout=600, trust_env=False, follow_redirects=False) as c:
        if backend == "ollama":
            r = c.post("/api/chat", json={"model": model, "messages": msgs, "stream": False, "think": False, "format": schema,
                                          "options": {"temperature": 0, "num_predict": 1024, "num_ctx": 4096}})
            r.raise_for_status()
            d = r.json()
            return time.perf_counter() - t0, d["eval_count"], d["message"]["content"], {
                "prompt_tokens": d["prompt_eval_count"], "prefill_s": d["prompt_eval_duration"] / 1e9, "decode_s": d["eval_duration"] / 1e9}
        r = c.post("/v1/chat/completions", json={"model": model, "messages": msgs, "stream": False, "temperature": 0, "max_tokens": 1024,
                                                 "chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none",
                                                 "response_format": {"type": "json_schema", "json_schema": {"name": "b", "schema": schema, "strict": True}}})
        r.raise_for_status()
        d = r.json()
        return time.perf_counter() - t0, d["usage"]["completion_tokens"], d["choices"][0]["message"]["content"], {
            "prompt_tokens": d["usage"]["prompt_tokens"], "timings": d.get("timings") or d["usage"].get("timings")}


def main(backend: str, label: str = "") -> int:
    cfg = "app.yaml" if backend == "ollama" else "app.kapitsa.yaml"
    m = load_settings(BACKEND_ROOT / "config" / cfg).model
    out = {"at": datetime.now(UTC).isoformat(), "backend": backend, "label": label, "model": m.local_alias, "shapes": {}}
    for name, (msgs, schema) in SHAPES.items():
        call(backend, m.base_url, m.local_alias, msgs, schema)                 # warm-up (prompt cache, load)
        runs = [call(backend, m.base_url, m.local_alias, msgs, schema) for _ in range(3)]
        walls = [r[0] for r in runs]
        toks = [r[1] for r in runs]
        valid = all(_json_ok(r[2]) for r in runs)
        out["shapes"][name] = {"wall_s": [round(w, 2) for w in walls], "median_wall_s": round(statistics.median(walls), 2),
                               "out_tokens": toks, "out_tok_per_wall_s": round(statistics.median(t / w for t, w in zip(toks, walls)), 1),
                               "identical_outputs": len({r[2] for r in runs}) == 1, "valid_json": valid, "detail": runs[-1][3]}
        s = out["shapes"][name]
        print(f"{backend:7} {label:10} {name:12} wall {s['median_wall_s']:6.2f}s  out {toks[-1]:4} tok  {s['out_tok_per_wall_s']:5.1f} tok/s  "
              f"same={s['identical_outputs']} json={valid}", flush=True)
    with (BACKEND_ROOT / "eval/results/bench-generation.jsonl").open("a") as f:
        f.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


def _json_ok(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except ValueError:
        return False


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
