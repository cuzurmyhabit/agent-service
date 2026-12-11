import asyncio

import pytest

from agent_service.domain.actions import CallScope
from agent_service.llm.capability import ALL_ACTIONS
from agent_service.llm.fake import FakeModel
from agent_service.llm.gateway import decide

OK = dict(action="search_context", target_alias=None, query="tz", line_start=None, line_end=None, test_ids=[], rationale_summary="r", question=None)
BAD = {**OK, "action": "shell"}
MSG = [{"role": "user", "content": "x"}]


def scope():
    return CallScope(allowed_actions=ALL_ACTIONS)


async def test_fake_model_is_labelled():
    m = FakeModel.from_outputs([OK])
    out = await decide(m, MSG, scope())
    assert out.is_fake and out.model_id == "fake-model"
    assert out.decision.action == "search_context" and out.attempts == 1


async def test_single_repair_then_success():
    m = FakeModel.from_outputs([BAD, OK])
    out = await decide(m, MSG, scope())
    assert out.decision is not None and out.attempts == 2 and len(out.errors) == 1
    assert "계약을 위반" in m.calls[1][-1]["content"]


async def test_repair_limited_to_once():
    m = FakeModel.from_outputs([BAD, BAD, OK])
    out = await decide(m, MSG, scope())
    assert out.decision is None and out.attempts == 2
    assert len(m.script) == 1  # third output never requested


async def test_generation_is_serialized():  # LLM-05
    active = 0
    peak = 0

    class Slow(FakeModel):
        async def generate_json(self, messages, schema):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return await super().generate_json(messages, schema)

    m = Slow.from_outputs([OK] * 5)
    outs = await asyncio.gather(*(decide(m, MSG, scope()) for _ in range(5)))
    assert peak == 1 and all(o.decision for o in outs)


@pytest.mark.parametrize("bad", [BAD, "{", '{"action": "finish"}'])
async def test_invalid_output_yields_no_decision(bad):
    out = await decide(FakeModel.from_outputs([bad, bad]), MSG, scope())
    assert out.decision is None
