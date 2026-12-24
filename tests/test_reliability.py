import json

import pytest
from test_runtime import Script, done

from miniagent.memory import summarize
from miniagent.models import Offline, request
from miniagent.runtime import Runtime, Stop
from miniagent.storage import Session, Store
from miniagent.tools import execute


def begin(s):
    sid = s.create("u")
    return Session(s, sid, s.start("u", sid, "1", "有雨才记带伞")[0])


@pytest.mark.parametrize(
    "text,want",
    [
        ("我叫什么？", "小林"),
        ("你知道我叫什么吗", "小林"),
        ("以后叫我小王", "小王"),
        ("我不叫小林", None),
        ("我朋友叫小明", "小林"),
    ],
)
def test_fact(text, want):
    f = summarize(
        {},
        [(i, {"role": "user", "content": t}) for i, t in enumerate(["我叫小林", text])],
    )
    assert f.get("姓名", [None])[0] == want


async def test_repeat():
    msgs = [dict(role="user", content=t) for t in ["我叫小林", "我叫什么", "我叫什么"]]
    assert "小林" in (await Offline().chat(msgs, []))["content"]


add = request("todo", action="add", title="带伞")


@pytest.mark.parametrize("city", ["厦门", "未知", "广州"])
async def test_mixed(city):
    c = begin(Store(":memory:"))
    calls = add["tool_calls"] + request("weather", city=city, date="明天")["tool_calls"]
    later = [request("todo", action="add", title="带伞")] if city == "广州" else []
    m = Script({"tool_calls": calls}, *later, done)
    await Runtime(m).run(c)
    assert "DEFERRED" in m.inputs[1][-2]["content"]
    assert len(c.todos()) == len(later)


def test_double(tmp_path):
    p = tmp_path / "a.db"
    c = begin(Store(p))
    with pytest.raises(Stop, match="DATABASE_ALREADY_IN_USE"):
        Store(p)
    assert c.store.rows("select status from runs")[0]["status"] == "running"
    c.db.close()


async def test_restart_write(tmp_path):
    p = tmp_path / "a.db"
    c = begin(Store(p))
    c.add({"role": "assistant", **add})
    c.call_id = add["tool_calls"][0]["id"]
    await execute("todo", add["tool_calls"][0]["function"]["arguments"], c)
    c.db.close()
    s = Store(p)
    m = json.loads(s.rows("select body from messages order by seq")[2]["body"])
    assert json.loads(m["content"])["data"]["title"] == "带伞"
    s.db.close()


async def test_value_after_commit(monkeypatch):
    c = begin(Store(":memory:"))
    write = c.write

    def fail(a):
        write(a)
        raise ValueError

    monkeypatch.setattr(c, "write", fail)
    await Runtime(Script(add, done)).run(c)
    assert len(c.todos()) == 1 and "带伞" in c.build([])[-1]["content"]


async def test_reword():
    c = begin(Store(":memory:"))
    await Runtime(
        Script(add, request("todo", action="add", title="出门带伞"), done)
    ).run(c)
    assert len(c.todos()) == 1


def test_pending_recovery(tmp_path):
    p = tmp_path / "a.db"
    c = begin(Store(p))
    c.db.execute("update runs set status='reconciling'")
    c.db.commit()
    c.db.close()
    s = Store(p)
    assert s.start("u", c.sid, "2", "next")[1]
    s.db.close()


async def test_failed_read_blocks_next_write():
    c = begin(Store(":memory:"))
    model = Script(request("weather", city="未知"), add, done)
    await Runtime(model).run(c)
    assert not c.todos() and "PREREQUISITE_FAILED" in model.inputs[2][-1]["content"]


@pytest.mark.parametrize("text", ["检查待办记录有没有重复", "不要添加待办，带伞"])
async def test_no_implicit_write(text):
    result = await Offline().chat([{"role": "user", "content": text}], [])
    assert "tool_calls" not in result
