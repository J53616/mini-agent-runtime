import asyncio
import json
import sqlite3

import httpx
import pytest
from test_api import client
from test_runtime import Context, Script, batch, done

from miniagent.config import Config, estimate
from miniagent.main import create_app
from miniagent.memory import recall
from miniagent.models import Live
from miniagent.runtime import Runtime
from miniagent.storage import Session, Store
from miniagent.tools import registry


async def test_simultaneous_reads(monkeypatch):
    gate = asyncio.Event()
    starts = []

    async def read(*args):
        starts.append(True)
        if len(starts) == 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), 0.5)
        return 96

    monkeypatch.setattr(registry["calculator"], "fn", read)
    s = Script(batch, done)
    await Runtime(s).run(Context())
    assert all("96" in m["content"] for m in s.inputs[1][-2:])


def long_history():
    s = Store(":memory:")
    sid = s.create("u")
    for n, t in enumerate(
        [
            "我叫小林。我是一名 Java 后端工程师。以后代码优先使用 Java 21。回答尽量简洁。",
            "代码优先使用 Python",
        ]
        + ["测试"] * 8
    ):
        c = Session(s, sid, s.start("u", sid, str(n), t)[0])
        if n < 9:
            c.finish("completed", "好")
    return c


@pytest.mark.parametrize("bad", [False, True])
async def test_online_summary(monkeypatch, bad):
    for k, v in {
        "LLM_MODEL": "test",
        "LLM_BASE_URL": "https://example.invalid",
        "LLM_API_KEY": "fixture",
    }.items():
        monkeypatch.setenv(k, v)
    inputs = []

    def respond(req):
        msg = json.loads(req.content)
        inputs.append(msg)
        answer = "ok" if bad or "tools" in msg else '{"summary":"准备笔试"}'
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})

    c = long_history()
    await Runtime(Live(httpx.MockTransport(respond))).run(c)
    assert len(inputs) == 2 and "tools" not in inputs[0]
    assert ("准备笔试" in inputs[1]["messages"][1]["content"]) is not bad
    _, facts = recall(c.store, c.sid)
    assert facts["语言偏好"][0] == "Python" and facts["职业"][0].endswith("工程师")
    assert facts["回答风格"][0] == "简洁"
    c.db.close()


def test_config(monkeypatch):
    monkeypatch.setenv("MINI_WINDOW", "4096")
    assert Config.load().budget == 2560
    assert estimate("广州") < len("广州".encode())
    with pytest.raises(ValueError):
        Config(window=600)


async def test_db_lock_does_not_block_event_loop(tmp_path):
    path = tmp_path / "test.db"
    async with client(create_app(path=path)) as http:
        base = "/api/sessions"
        sid = (await http.post(base)).json()["id"]
        lock = sqlite3.connect(path)
        try:
            lock.execute("BEGIN IMMEDIATE")
            task = asyncio.create_task(
                http.post(
                    base + "/" + sid + "/runs",
                    json={"text": "hello", "request_id": "a"},
                )
            )
            await asyncio.sleep(0.08)
            assert not task.done()
            assert (await http.get("/")).status_code == 200
            lock.rollback()
            assert (await task).status_code == 202
        finally:
            lock.close()


async def test_race(tmp_path):
    async with client(create_app(path=tmp_path / "race.db")) as http:
        base = "/api/sessions"
        sid = (await http.post(base)).json()["id"]
        res = await asyncio.gather(
            *(
                http.post(
                    base + "/" + sid + "/runs", json={"text": "hello", "request_id": k}
                )
                for k in ("a", "b")
            )
        )
        assert sorted(r.status_code for r in res) == [202, 409]


def test_multiple_compressions():
    c = long_history()
    c.build([])
    first = recall(c.store, c.sid)[0]
    for i in range(10):
        c.finish("completed", "ok")
        c = Session(c.store, c.sid, c.store.start("u", c.sid, str(20 + i), "测试")[0])
        c.add({"role": "assistant", **batch})
        for k in ("1", "2"):
            c.add(dict(role="tool", tool_call_id=k, content='{"data":96}'))
        msgs = c.build([])
        for n, m in enumerate(msgs):
            if m.get("tool_calls"):
                assert [x["tool_call_id"] for x in msgs[n + 1 : n + 3]] == ["1", "2"]
    end, facts = recall(c.store, c.sid)
    assert end > first and facts["语言偏好"][0] == "Python"
    c.db.close()
