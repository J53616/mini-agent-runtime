from collections.abc import Callable
from typing import Protocol


class Model(Protocol):
    async def chat(self, messages: list, tools: list) -> dict: ...


class Context(Protocol):
    step: int
    call_id: str | None

    def build(self, tools: list) -> list: ...
    def add(self, message: dict) -> None: ...
    def event(self, kind: str, **data) -> None: ...


async def io(ctx, fn: Callable, *args, **kwargs):
    """In-memory doubles run inline. SQLite sessions dispatch one whole transaction at a time."""
    dispatch = getattr(ctx, "dispatch", None)
    if dispatch:
        return await dispatch(fn, *args, **kwargs)
    return fn(*args, **kwargs)
