import pytest
from test_runtime import call

from miniagent.memory import recall
from miniagent.runtime import Stop
from miniagent.storage import Session, Store
from miniagent.tools import schemas


@pytest.fixture
def history(tmp_path):
    s = Store(tmp_path / "mem.db")
    sid = s.create("u")
    for n in range(11):
        text = ["我叫小林", "现在叫我小周"][n] if n < 2 else str(n)
        c = Session(s, sid, s.start("u", sid, str(n), text)[0])
        if n == 0:
            c.add(dict(role="assistant", tool_calls=[call()]))
            c.add(
                dict(role="tool", tool_call_id="1", content='{"data":{"city":"广州"}}')
            )
        if n != 10:
            c.finish("completed", "ok")
    yield c
    s.db.close()


def test_compress(history):
    msgs = history.build(schemas())
    assert "小周" in msgs[1]["content"] and "广州" in msgs[1]["content"]
    assert all(m["role"] != "tool" for m in msgs)
    assert len(msgs) <= 15 and msgs == history.build(schemas())
    assert recall(history.store, history.sid)[1]["姓名"][0] == "小周"


def test_degrade(history, monkeypatch):
    def fail(*args):
        raise ValueError

    monkeypatch.setattr("miniagent.memory.summarize", fail)
    assert history.build([])[-1]["content"] == "10"
    assert recall(history.store, history.sid) == (0, {})


def test_too_long(history):
    history.budget = 12
    with pytest.raises(Stop, match="CONTEXT_TOO_LARGE"):
        history.build([])
