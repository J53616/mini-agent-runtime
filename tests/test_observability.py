import asyncio

from test_api import client

from miniagent.main import create_app
from miniagent.storage import Session, Store


async def test_incremental_history(tmp_path):
    path = tmp_path / "scroll.db"
    s = Store(path)
    user = "a" * 32
    sid = s.create(user)
    for i in range(65):
        rid, _ = s.start(user, sid, str(i), "input")
        Session(s, sid, rid).finish("completed", "response")
    s.db.close()
    async with client(create_app(path=path)) as c:
        c.cookies.set("miniuser", user)
        url = f"/api/sessions/{sid}/messages"
        first = (await c.get(url)).json()
        second = (await c.get(url, params={"after": first[-1]["seq"]})).json()
        assert len(first) == 100 and len(second) == 30
        assert len({m["seq"] for m in first + second}) == 130


async def test_trace_privacy(tmp_path):
    async with client(create_app(path=tmp_path / "trace.db")) as c:
        root = "/api/sessions"
        sid = (await c.post(root)).json()["id"]
        url = f"{root}/{sid}/runs"
        r = await c.post(url, json={"request_id": "x", "text": "添加待办，私人标题"})
        run = url + "/" + r.json()["id"]
        for _ in range(100):
            state = (await c.get(run)).json()
            if state["status"] != "running":
                break
            await asyncio.sleep(0.02)
        assert state["writes"][0]["title"] == "私人标题"
        events = (await c.get(run + "/events")).json()
        assert "私人标题" not in str(events)
        assert events[-1]["kind"] == "duration"
        assert any("已保存" in (e.get("preview") or "") for e in events)
        assert (
            await c.get(run + "/events", params={"after": events[1]["seq"]})
        ).json() == events[2:]
        c.cookies.clear()
        assert (await c.get(run + "/events")).status_code == 404
