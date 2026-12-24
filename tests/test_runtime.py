import asyncio

import pytest

from miniagent.runtime import Runtime, Stop
from miniagent.tools import execute


class Script:
    def __init__(self, *items):
        self.items = iter(items)
        self.inputs = []

    async def chat(self, messages, tools):
        self.inputs.append(messages)
        assert any(t["function"]["name"] == "calculator" for t in tools)
        return next(self.items)


class Context:
    def __init__(self):
        self.messages = []

    def add(self, m):
        self.messages.append(m)

    def build(self, t):
        return self.messages.copy()

    def event(self, *a, **kw):
        pass


def call(id="1", name="calculator", raw='{"expression":"12*8"}'):
    return dict(id=id, type="function", function=dict(name=name, arguments=raw))


batch = {"tool_calls": [call(), call("2")]}
done = {"content": "完成"}


async def test_direct():
    assert await Runtime(Script(done)).run(Context()) == "完成"


async def test_feedback():
    s = Script(batch, done)
    await Runtime(s).run(Context())
    assert [x["tool_call_id"] for x in s.inputs[1][1:]] == ["1", "2"]
    assert "96" in s.inputs[1][1]["content"]


@pytest.mark.parametrize(
    "bad", [{}, {"finish_reason": "length", **done}, {"tool_calls": [call(), call()]}]
)
async def test_invalid(bad):
    with pytest.raises(Stop, match="INVALID_RESPONSE"):
        await Runtime(Script(bad, bad)).run(Context())


@pytest.mark.parametrize(
    "expr", ["1/0", "True", "2**9999", "open('x')", "(1).__class__", "1e999"]
)
async def test_guard(expr):
    assert "error" in await execute("calculator", '{"expression":"' + expr + '"}', None)


@pytest.mark.parametrize(
    "settings,reason",
    [({"steps": 1}, "STEP_LIMIT"), ({"limit": 1}, "CALL_LIMIT"), ({}, "NO_PROGRESS")],
)
async def test_bound(settings, reason):
    with pytest.raises(Stop, match=reason):
        await Runtime(Script(batch, batch), **settings).run(Context())


async def test_timeout():
    class Slow:
        async def chat(self, *a):
            await asyncio.sleep(1)

    with pytest.raises(Stop, match="TIMEOUT"):
        await Runtime(Slow(), timeout=0.01).run(Context())
