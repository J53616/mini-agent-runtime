from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from miniagent import providers
from miniagent.tools import execute


async def test_search():
    rows = await providers.search("Agent", 1)
    assert rows == [
        dict(
            title="Agent",
            text="Agent & tools",
            source="https://zh.wikipedia.org/?curid=1",
        )
    ]


@pytest.mark.parametrize(
    "status,payload,error",
    [
        (429, {}, "RATE_LIMITED"),
        (403, {}, "PROVIDER_UNAVAILABLE"),
        (200, {}, "INVALID_PROVIDER_RESPONSE"),
        (200, {"error": {"code": "limit"}}, "PROVIDER_ERROR"),
    ],
)
async def test_errors(public_transport, status, payload, error):
    public_transport(lambda req: httpx.Response(status, json=payload))
    assert await execute("search", '{"query":"x"}', None) == {"error": error}


async def test_empty(public_transport):
    public_transport(lambda req: httpx.Response(200, json={"query": {"search": []}}))
    assert await providers.search("空", 1) == []


async def test_retry(public_transport):
    calls = []

    def serve(req):
        calls.append(req)
        if len(calls) == 1:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"query": {"search": []}})

    public_transport(serve)
    assert await providers.search("test", 1) == []
    assert len(calls) == 2 and "authorization" not in calls[1].headers


async def test_date_and_cache(public_transport):
    today = datetime.now(timezone(timedelta(hours=8))).date()
    record = await providers.weather("广州市", str(today))
    assert record["city"] == "广州" and record["min_c"] == 14
    public_transport(lambda req: pytest.fail("unexpected network"))
    assert (await providers.weather("广州市", str(today + timedelta(days=1))))[
        "weather"
    ] == "小雨"


async def test_missing_city():
    with pytest.raises(providers.ProviderError, match="CITY_NOT_FOUND"):
        await providers.weather("未知", "2026-01-01")


async def test_unsupported_date():
    with pytest.raises(providers.ProviderError, match="DATE_OUT_OF_RANGE"):
        await providers.weather("北京", date(2001, 1, 1).isoformat())
