"""REC-05: a model call that was cancelled (or timed out) client-side may still be generating
on the dedicated Ollama server. Until that is confirmed finished, no new inference starts.

* `mark` records the unconfirmed state in `<data_dir>/model-cancel.json` (shared by the API's
  health check and the worker, survives a worker restart);
* before the next generation the gateway asks the model to `confirm_idle()`: for Ollama a
  1-token request that, with OLLAMA_NUM_PARALLEL=1, can only finish after the earlier request
  finished. Success clears the marker; failure keeps blocking with a recovery hint;
* nothing here restarts, stops or reconfigures the model server.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

HINT = ("이전 추론의 취소 완료를 확인하지 못해 새 추론을 막았습니다. 잠시 뒤 '다시 확인'을 누르거나 `make model-recover`로 확인하세요. "
        "계속되면 `make model-down && make model-up`으로 전용 모델 서버(11435)만 재시작합니다.")


def path_for(data_dir: Path) -> Path:
    return Path(data_dir) / "model-cancel.json"


def mark(p: Path, reason: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"since": time.time(), "reason": reason[:200]}, ensure_ascii=False))
    tmp.replace(p)


def read(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, ValueError):
        return None


def clear(p: Path) -> None:
    p.unlink(missing_ok=True)
