"""Conservative input-token budget with the locked Qwen3 tokenizer.

The count is made *before* the call from the ChatML layout Qwen3 uses; the real
`prompt_eval_count` reported afterwards is compared and recorded, never presented
as a pre-check. Over-budget input is refused, not silently truncated.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from agent_service.core.errors import AgentServiceError, Code, ErrorDetail

# Safety margin for template differences between the HF chat template and Ollama's.
TEMPLATE_MARGIN_TOKENS = 32


@lru_cache(maxsize=2)
def _tokenizer(path: str):
    from tokenizers import Tokenizer

    return Tokenizer.from_file(str(Path(path) / "tokenizer.json"))


def render_chatml(messages: list[dict[str, str]]) -> str:
    """Qwen3 ChatML with thinking disabled (empty think block on the assistant turn)."""
    parts = [f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages]
    parts.append("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    return "".join(parts)


@dataclass(frozen=True)
class Budget:
    counted: int
    limit: int

    @property
    def remaining(self) -> int:
        return self.limit - self.counted


def count_tokens(tokenizer_dir: Path, messages: list[dict[str, str]]) -> int:
    tok = _tokenizer(str(tokenizer_dir))
    return len(tok.encode(render_chatml(messages), add_special_tokens=False).ids) + TEMPLATE_MARGIN_TOKENS


def check_budget(tokenizer_dir: Path, messages: list[dict[str, str]], input_target: int) -> Budget:
    n = count_tokens(tokenizer_dir, messages)
    if n > input_target:
        raise AgentServiceError(
            Code.CONTEXT_BUDGET_EXCEEDED,
            "모델 입력이 문맥 예산을 넘습니다. 근거를 줄이거나 나눠야 합니다.",
            details=[ErrorDetail("input_tokens", f"<= {input_target}", str(n))],
            http_status=422,
        )
    return Budget(n, input_target)
