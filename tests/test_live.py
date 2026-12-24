import json
import os

import pytest

from miniagent.models import Live
from miniagent.runtime import Runtime
from miniagent.storage import Session, Store


@pytest.mark.skipif(
    os.getenv("RUN_LIVE") != "1"
    or not all(os.getenv(k) for k in ("LLM_API_KEY", "LLM_MODEL", "LLM_BASE_URL")),
    reason="opt-in live model only",
)
async def test_live():
    s = Store(":memory:")
    try:
        sid = s.create("live")
        c = Session(s, sid, s.start("live", sid, "1", "请调用 calculator 算 37*19")[0])
        answer = await Runtime(Live()).run(c)
        assert "703" in answer
        assert any(
            json.loads(e["body"]).get("name") == "calculator"
            for e in s.rows("select body from events")
        )
    finally:
        s.db.close()
