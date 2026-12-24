"""Explicit paid long-dialogue check. No user database or chat history is read."""

import asyncio
import json
import os

from miniagent.models import Live
from miniagent.runtime import Runtime
from miniagent.storage import Session, Store


async def run():
    model = Live()
    if (
        os.getenv("RUN_LIVE") != "1"
        or model.url != "https://api.deepseek.com"
        or model.model != "deepseek-flash"
    ):
        raise SystemExit("Requires RUN_LIVE=1 and the official DeepSeek Flash endpoint")
    store = Store(":memory:")
    sid = store.create("fixture")
    runtime = Runtime(model)
    prompts = [
        "我叫小林。我是一名 Java 后端工程师。以后代码优先使用 Java 21。回复收到。",
        "代号为湖畔，回复收到。",
        "查询广州今天的天气。",
        "计算器算 6*7",
        "请简短解释接口",
        "请简短解释类",
        "简述事务",
        "简述索引",
        "我叫什么？职业、代码偏好和之前查过的城市是什么？项目代号是什么？",
        "那明天呢？用 weather 查询之前那个城市，若有雨则帮我记一条明天带伞的待办。",
    ]
    try:
        for i, prompt in enumerate(prompts):
            c = Session(store, sid, store.start("fixture", sid, str(i), prompt)[0])
            await c.drive(runtime)
            result = store.rows(
                "select status,answer,error from runs where id=?", c.rid
            )[0]
            print(
                i + 1,
                result["status"],
                result["error"] or result["answer"][:120],
                flush=True,
            )
            assert result["status"] == "completed"
            if i == 8:
                assert all(
                    t in result["answer"].replace(" ", "")
                    for t in ["小林", "Java21", "广州", "湖畔", "工程师"]
                )
        events = [
            json.loads(x["body"])
            for x in store.rows("select body from events order by seq")
        ]
        kinds = [e["kind"] for e in events]
        print(
            "summary",
            kinds.count("summary"),
            "fallback",
            kinds.count("summary_fallback"),
            "tokens",
            sum(e.get("usage", {}).get("total_tokens", 0) for e in events),
        )
        assert "summary" in kinds
        payloads = [
            json.loads(row["body"])
            for row in store.rows(
                "select body from messages where rid=? order by seq", c.rid
            )
        ]
        weather = next(
            json.loads(m["content"])["data"]
            for m in payloads
            if m["role"] == "tool" and '"weather"' in m["content"]
        )
        assert weather["city"].startswith("广州")
        rain = "雨" in weather["weather"]
        assert len(c.todos()) == int(rain)
        if rain:
            assert "伞" in c.todos()[0]["title"]
    finally:
        store.db.close()


if __name__ == "__main__":
    asyncio.run(run())
