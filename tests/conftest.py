"""Isolate external traffic in pytest only. No provider fallback in application code."""

from collections import OrderedDict
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from miniagent import providers


@pytest.fixture(autouse=True)
def public_transport(monkeypatch):
    monkeypatch.setattr(providers, "_forecasts", OrderedDict())

    def respond(request):
        url = request.url
        if url.host == "zh.wikipedia.org":
            return httpx.Response(
                200,
                json={
                    "query": {
                        "search": [
                            {
                                "pageid": 1,
                                "title": "Agent",
                                "snippet": "<span>Agent</span> &amp; tools",
                            }
                        ]
                    }
                },
            )
        if url.host == "geocoding-api.open-meteo.com":
            city = url.params["name"]
            if city == "未知":
                return httpx.Response(200, json={"generationtime_ms": 1})
            return httpx.Response(
                200,
                json={
                    "results": [
                        dict(
                            name=city,
                            latitude=23 if city == "广州" else 24,
                            longitude=113,
                            timezone="Asia/Shanghai",
                        )
                    ]
                },
            )
        assert url.host == "api.open-meteo.com"
        today = datetime.now(timezone(timedelta(hours=8))).date()
        return httpx.Response(
            200,
            json={
                "daily": dict(
                    time=[str(today), str(today + timedelta(days=1))],
                    weather_code=[0, 61 if float(url.params["latitude"]) == 23 else 0],
                    temperature_2m_min=[14, 13],
                    temperature_2m_max=[23, 21],
                    precipitation_probability_max=[0, 70],
                )
            },
        )

    def install(handler):
        monkeypatch.setattr(
            providers,
            "client",
            lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )

    install(respond)
    return install
