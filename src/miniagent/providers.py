"""Public read-only services. URLs are fixed; no model credentials or message history."""

import asyncio
import html
import re
import time
from collections import OrderedDict
from datetime import date

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

GEO = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
WIKI = "https://zh.wikipedia.org/w/api.php"
CODES = {
    0: "晴",
    1: "大部晴朗",
    2: "局部多云",
    3: "阴",
    45: "雾",
    48: "雾凇",
    51: "轻微毛毛雨",
    53: "毛毛雨",
    55: "强毛毛雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷雨伴冰雹",
    99: "强雷雨伴冰雹",
}


class ProviderError(Exception):
    """Only fixed, public error codes should cross the tool boundary."""


def client():
    return httpx.AsyncClient(
        timeout=10,
        headers={
            "User-Agent": "MiniAgentStudy/1.0 (local educational search; interactive desktop client) python-httpx"
        },
    )


async def fetch(http, url, **params):
    for attempt in range(2):
        try:
            return await fetch_once(http, url, **params)
        except ProviderError as exc:
            if attempt or str(exc) not in ("TOOL_TIMEOUT", "TEMPORARY_FAILURE"):
                raise
            await asyncio.sleep(0.2)


async def fetch_once(http, url, **params):
    try:
        response = await http.get(url, params=params)
        if response.status_code == 429:
            raise ProviderError("RATE_LIMITED")
        if response.status_code in (502, 503, 504):
            raise ProviderError("TEMPORARY_FAILURE")
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ProviderError("INVALID_PROVIDER_RESPONSE")
        if data.get("error"):
            raise ProviderError("PROVIDER_ERROR")
        return data
    except httpx.TimeoutException as exc:
        raise ProviderError("TOOL_TIMEOUT") from exc
    except httpx.HTTPError as exc:
        raise ProviderError("PROVIDER_UNAVAILABLE") from exc
    except ValueError as exc:
        raise ProviderError("INVALID_PROVIDER_RESPONSE") from exc


class Hit(BaseModel):
    pageid: int = Field(gt=0)
    title: str = Field(min_length=1)
    snippet: str


async def search(query, limit):
    async with client() as http:
        payload = await fetch(
            http,
            WIKI,
            action="query",
            list="search",
            srsearch=query,
            srlimit=limit,
            srnamespace=0,
            srprop="snippet",
            format="json",
            formatversion=2,
            utf8=1,
            uselang="zh-cn",
        )
    try:
        rows = payload["query"]["search"]
        if not isinstance(rows, list):
            raise TypeError
        results = []
        for row in rows[:limit]:
            hit = Hit.model_validate(row)
            text = html.unescape(re.sub(r"<[^>]*>", "", hit.snippet))
            results.append(
                {
                    "title": hit.title[:80],
                    "text": " ".join(text.split())[:125],
                    "source": f"https://zh.wikipedia.org/?curid={hit.pageid}",
                }
            )
        return results
    except (KeyError, TypeError, ValidationError) as exc:
        raise ProviderError("INVALID_PROVIDER_RESPONSE") from exc


class Place(BaseModel):
    name: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    country: str = ""
    admin1: str = ""
    timezone: str


class Day(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, strict=True)
    weather_code: int
    temperature_2m_min: float
    temperature_2m_max: float
    precipitation_probability_max: int | None = Field(ge=0, le=100)


async def locate(http, city):
    name = city.removesuffix("市") if len(city) > 2 else city
    data = await fetch(http, GEO, name=name, language="zh", count=5, format="json")
    rows = data.get("results")
    if (rows is None and "generationtime_ms" in data) or rows == []:
        raise ProviderError("CITY_NOT_FOUND")
    if not isinstance(rows, list) or not rows:
        raise ProviderError("INVALID_PROVIDER_RESPONSE")
    # Prefer an exact match over a fuzzy name. Open-Meteo ranks populated places first.
    row = next(
        (
            x
            for x in rows
            if str(x["name"]).removesuffix("市").casefold() == name.casefold()
        ),
        rows[0],
    )
    return Place.model_validate(row)


# Only public place forecasts are cached, never searches, errors or user messages.
_forecasts = OrderedDict()


async def weather(city, day):
    try:
        cached = _forecasts.get(city)
        if (
            cached
            and cached[0] > time.monotonic()
            and day in cached[2]["daily"]["time"]
        ):
            _, place, payload = cached
        else:
            async with client() as http:
                place = await locate(http, city)
                payload = await fetch(
                    http,
                    FORECAST,
                    latitude=place.latitude,
                    longitude=place.longitude,
                    daily=",".join(Day.model_fields),
                    timezone=place.timezone,
                    forecast_days=7,
                )
        daily = payload["daily"]
        dates = daily["time"]
        if not isinstance(dates, list) or not dates:
            raise TypeError
        for d in dates:
            date.fromisoformat(d)
        if day not in dates:
            raise ProviderError("DATE_OUT_OF_RANGE")
        idx = dates.index(day)
        record = Day.model_validate({k: daily[k][idx] for k in Day.model_fields})
        if record.weather_code not in CODES:
            raise ProviderError("UNKNOWN_WEATHER_CODE")
        if not cached or payload is not cached[2]:
            _forecasts[city] = (time.monotonic() + 600, place, payload)
            _forecasts.move_to_end(city)
            if len(_forecasts) > 128:
                _forecasts.popitem(last=False)
        return dict(
            city=place.name,
            region=" ".join([place.country, place.admin1]).strip(),
            date=day,
            timezone=place.timezone,
            weather=CODES[record.weather_code],
            min_c=record.temperature_2m_min,
            max_c=record.temperature_2m_max,
            precipitation_probability_max_pct=record.precipitation_probability_max,
            source="https://open-meteo.com/",
        )
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        raise ProviderError("INVALID_PROVIDER_RESPONSE") from exc
