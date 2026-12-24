import asyncio
import json
from contextlib import asynccontextmanager

import httpx

from miniagent.main import create_app
from miniagent.models import Live


@asynccontextmanager
async def client(app):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as c:
            yield c


async def test_http(tmp_path):
    path = tmp_path / "web.db"
    app = create_app(path=path)
    base = "/api/sessions"
    async with client(app) as c:
        assert "MiniAgent" in (await c.get("/")).text
        cookie = c.cookies.get("miniuser")
        a, b = [base + "/" + (await c.post(base)).json()["id"] for _ in range(2)]

        async def ask(route, text):
            data = {"text": text, "request_id": text}
            r = await c.post(route + "/runs", json=data)
            assert r.status_code == 202
            target = route + "/runs/" + r.json()["id"]
            for _ in range(100):
                result = (await c.get(target)).json()
                if result["status"] != "running":
                    break
                await asyncio.sleep(0.02)
            assert result["status"] == "completed", result
            assert (await c.post(route + "/runs", json=data)).json() == r.json()
            return result["answer"], (await c.get(target + "/events")).json()

        assert "广州" in (await ask(a, "我叫小林，查一下广州今天的天气"))[0]
        reply, events = await ask(a, "那明天呢？有雨就记一条带伞的待办")
        assert "带伞" in reply
        assert [e["name"] for e in events if e["kind"] == "tool"] == ["weather", "todo"]
        assert "小林" in (await ask(a, "我叫什么"))[0]
        assert "晴" in (await ask(b, "厦门明天天气，有雨就记带伞"))[0]
        assert not (await c.get(b + "/state")).json()["todos"]
        assert len((await c.get(a + "/state")).json()["todos"]) == 1
        c.cookies.clear()
        assert (await c.get(a + "/messages")).status_code == 404
    async with client(create_app(path=path)) as c:
        c.cookies.set("miniuser", cookie)
        assert (await c.get(a + "/state")).json()["todos"][0]["title"] == "带伞"


async def test_live_transport(monkeypatch):
    for k, v in dict(
        LLM_MODEL="fake",
        LLM_BASE_URL="https://example.invalid/v1",
        LLM_API_KEY="fixture",
    ).items():
        monkeypatch.setenv(k, v)
    sent = []

    def respond(req):
        sent.append(json.loads(req.content))
        if len(sent) < 2:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    assert (await Live(httpx.MockTransport(respond)).chat([], []))["content"] == "ok"
    assert len(sent) == 2 and sent[0] == sent[1]
    assert "thinking" not in sent[0]
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com")
    await Live(httpx.MockTransport(respond)).chat([], [])
    assert sent[-1]["thinking"] == {"type": "disabled"}
