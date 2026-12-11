"""`make model-recover`: confirm the dedicated model server finished any cancelled generation (REC-05).

Read-only towards the server (one 1-token request); clears the block marker only on success.
Never restarts, stops or pulls anything.
"""

import asyncio
import sys

from agent_service.core.config import get_settings
from agent_service.llm import cancel_guard as G
from agent_service.llm.factory import make_model


async def main() -> int:
    s = get_settings()
    p = G.path_for(s.data_dir)
    if G.read(p) is None:
        print("차단 표시 없음 — 새 추론 가능")
        return 0
    ok = await make_model(s).confirm_idle()
    if ok:
        G.clear(p)
        print("확인됨: 이전 추론이 끝났습니다. 차단을 해제했습니다.")
        return 0
    print("아직 확인하지 못했습니다. " + G.HINT)
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
