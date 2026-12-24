"""Run network smoke tests through the actual Runtime with an isolated session."""

import asyncio
import json
import sys

from miniagent.models import Live, Offline
from miniagent.runtime import Runtime
from miniagent.storage import Session, Store


async def main():
    model = Live() if "--live" in sys.argv else Offline()
    if isinstance(model, Live) and (
        model.url != "https://api.deepseek.com" or model.model != "deepseek-flash"
    ):
        raise SystemExit("Expected DeepSeek Flash")
    runtime = Runtime(model)
    store = Store(":memory:")
    try:
        sid = store.create("network")
        for n, (q, name) in enumerate(
            [
                ("搜索 SQLite", "search"),
                ("杭州今天的天气", "weather"),
                ("那明天呢？", "weather"),
            ]
        ):
            c = Session(store, sid, store.start("network", sid, str(n), q)[0])
            await c.drive(runtime)
            result = store.rows(
                "select status,answer,error from runs where id=?", c.rid
            )[0]
            events = [
                json.loads(x["body"])
                for x in store.rows("select body from events where rid=?", c.rid)
            ]
            tools = [
                (e["name"], e["status"], e["ms"]) for e in events if e["kind"] == "tool"
            ]
            print(q, tools, result["error"] or result["answer"][:200], flush=True)
            assert (name, "ok") in [t[:2] for t in tools] and result[
                "status"
            ] == "completed"
            payloads = [
                json.loads(x["body"])
                for x in store.rows(
                    "select body from messages where rid=? order by seq", c.rid
                )
            ]
            data = next(
                r["data"]
                for m in payloads
                if m["role"] == "tool" and "data" in (r := json.loads(m["content"]))
            )
            if name == "search":
                assert (
                    data
                    and "sqlite" in data[0]["title"].lower()
                    and data[0]["source"].startswith("https://zh.wikipedia.org/")
                )
            else:
                from datetime import timedelta

                assert "杭州" in data["city"] and data["date"] == str(
                    c.today + timedelta(days=n - 1)
                )
                assert (
                    data["min_c"] <= data["max_c"]
                    and data["source"] == "https://open-meteo.com/"
                )
    finally:
        store.db.close()


if __name__ == "__main__":
    asyncio.run(main())
