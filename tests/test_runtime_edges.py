import asyncio

from test_runtime import Context, Script, call, done

from miniagent.models import Offline
from miniagent.runtime import Runtime, bounded_result, dump
from miniagent.storage import Session, Store
from miniagent.tools import execute, registry


async def test_repair():
    s = Script({}, done)
    await Runtime(s).run(Context())
    assert "格式" in s.inputs[-1][-1]["content"]


async def test_bad_json_feedback():
    s = Script({"tool_calls": [call(raw="{")]}, done)
    await Runtime(s).run(Context())
    assert "INVALID_ARGS" in s.inputs[-1][-1]["content"]


def test_large():
    r = bounded_result({"data": ["内容" * 50] * 30})
    assert r["truncated"] and r["data"] and len(dump(r).encode()) <= 1800


async def test_slow(monkeypatch):
    async def slow(*a):
        await asyncio.sleep(1)

    monkeypatch.setattr(registry["calculator"], "fn", slow)
    monkeypatch.setattr(registry["calculator"], "timeout", 0.01)
    assert (await execute("calculator", '{"expression":"2"}', None))[
        "error"
    ] == "TOOL_TIMEOUT"


async def test_failed_model_after_write():
    s = Store(":memory:")
    try:
        sid = s.create("u")
        c = Session(s, sid, s.start("u", sid, "1", "记待办")[0])
        await c.drive(
            Runtime(
                Script(
                    {
                        "tool_calls": [
                            call(name="todo", raw='{"action":"add","title":"周报"}')
                        ]
                    },
                    {},
                    {},
                )
            )
        )
        assert c.todos()[0]["title"] == "周报"
        assert s.rows("select error from runs")[0]["error"] == "INVALID_RESPONSE"
        assert s.start("u", sid, "2", "查看待办")[1]
    finally:
        s.db.close()


async def test_recall_after_restart(tmp_path):
    path = tmp_path / "d.db"
    s = Store(path)
    sid = s.create("a")
    for i, t in enumerate(["我叫小林，查广州天气"] + ["你好"] * 8):
        c = Session(s, sid, s.start("a", sid, str(i), t)[0])
        await c.drive(Runtime(Offline()))
    s.db.close()
    s = Store(path)
    try:
        c = Session(s, sid, s.start("a", sid, "last", "我叫什么？哪个城市？")[0])
        result = await Runtime(Offline()).run(c)
        assert "小林" in result and "广州" in result
    finally:
        s.db.close()
