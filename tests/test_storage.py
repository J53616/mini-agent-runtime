import pytest
from test_runtime import Script, call, done

from miniagent.runtime import Runtime, Stop
from miniagent.storage import Session, Store
from miniagent.tools import execute

raw = '{"action":"add","title":"带伞"}'


@pytest.fixture
def db(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.db.close()


def begin(db, sid, key="1"):
    return Session(db, sid, db.start("u", sid, key, "添加")[0])


async def test_post_commit(db):
    sid = db.create("u")
    c = begin(db, sid)
    c.fault = True
    result = await execute("todo", raw, c)
    assert result["data"] == c.todos()[0]
    c.fault = False
    await c.drive(Runtime(Script({"tool_calls": [call("new", "todo", raw)]}, done)))
    assert len(c.todos()) == 1
    assert db.start("u", sid, "1", "添加") == (c.rid, False)
    with pytest.raises(Stop, match="KEY_CONFLICT"):
        db.start("u", sid, "1", "另一条")
    other = begin(db, sid, "2")
    await execute("todo", raw, other)
    assert len(c.todos()) == 2


async def test_windows(db):
    a, b = db.create("u"), db.create("u")
    x, y = begin(db, a), begin(db, b)
    await execute("todo", raw, x)
    assert not y.todos()
    with pytest.raises(Stop, match="SESSION_BUSY"):
        begin(db, a, "2")
    with pytest.raises(Stop, match="NOT_FOUND"):
        db.start("v", a, "3", "x")


def test_restart(tmp_path):
    path = tmp_path / "r.db"
    s = Store(path)
    a = begin(s, s.create("u"))
    a.add({"role": "assistant", "tool_calls": [call()]})
    s.db.close()
    s = Store(path)
    assert s.rows("select status from runs")[0]["status"] == "interrupted"
    assert begin(s, a.sid, "next").build([])[3]["tool_call_id"] == "1"
    s.db.close()


@pytest.mark.parametrize(
    "name,args,expected",
    [
        ("bad", "{}", "UNKNOWN_TOOL"),
        ("calculator", "{", "INVALID_ARGS"),
        ("todo", '{"action":"list","sid":"b"}', "INVALID_ARGS"),
        ("weather", '{"city":"广州","date":"明天"}', "小雨"),
        ("search", '{"query":"Agent"}', "zh.wikipedia.org"),
    ],
)
async def test_tools(db, name, args, expected):
    assert expected in str(await execute(name, args, begin(db, db.create("u"))))
