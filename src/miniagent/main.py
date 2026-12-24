import argparse
import asyncio
import json
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial, wraps
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Config
from .memory import recall
from .models import Live, Offline
from .runtime import Runtime, Stop
from .storage import Session, Store, uid


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    request_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=4000)


def create_app(model=None, path="miniagent.db"):
    config = Config.load()
    runtime = Runtime(model or Offline(), config=config)
    worker = ThreadPoolExecutor(1, thread_name_prefix="miniagent-db")

    async def dispatch(fn, *args, **kwargs):
        return await asyncio.get_running_loop().run_in_executor(
            worker, partial(fn, *args, **kwargs)
        )

    def database(fn):
        @wraps(fn)
        async def routed(*args, **kwargs):
            return await dispatch(fn, *args, **kwargs)

        return routed

    tasks = set()

    @asynccontextmanager
    async def lifespan(app):
        nonlocal store
        store = await dispatch(Store, path)
        store.dispatch = dispatch
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await dispatch(store.db.close)
            worker.shutdown()

    store = None
    app = FastAPI(lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    @app.middleware("http")
    async def identity(request: Request, call_next):
        if request.method == "POST" and request.headers.get(
            "origin", str(request.base_url).rstrip("/")
        ) != str(request.base_url).rstrip("/"):
            return JSONResponse({}, 403)
        user = request.cookies.get("miniuser", "")
        fresh = not re.fullmatch("[0-9a-f]{32}", user)
        request.state.user = uid() if fresh else user
        response = await call_next(request)
        if fresh:
            response.set_cookie(
                "miniuser",
                request.state.user,
                httponly=True,
                samesite="strict",
                max_age=2592000,
            )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Stop)
    async def error(request, e):
        return JSONResponse({"error": str(e)}, 404 if str(e) == "NOT_FOUND" else 409)

    base = "/api/sessions"

    @app.get(base)
    @database
    def sessions(request: Request):
        return dict(
            poll_ms=config.poll_ms,
            budget=config.budget,
            model=getattr(runtime.model, "model", "Offline"),
            mode="本地规则模型" if isinstance(runtime.model, Offline) else "在线模型",
            items=store.rows(
                "select id,title from sessions where owner=? order by rowid desc",
                request.state.user,
            ),
        )

    @app.post(base)
    @database
    def new(request: Request):
        return {"id": store.create(request.state.user)}

    route = base + "/{sid}"

    @app.get(route + "/messages")
    @database
    def history(
        request: Request,
        sid: str,
        after: int = 0,
        limit: int = Query(100, ge=1, le=200),
    ):
        store.check(request.state.user, sid)
        return [
            dict(seq=r["seq"], **json.loads(r["body"]))
            for r in store.rows(
                "select seq,body from messages where sid=? and seq>? order by seq limit ?",
                sid,
                after,
                limit,
            )
        ]

    @app.get(route + "/state")
    @database
    def state(request: Request, sid: str):
        store.check(request.state.user, sid)
        latest = store.rows(
            "select id,status from runs where sid=? order by rowid desc limit 1", sid
        )
        return dict(
            memory=recall(store, sid)[1],
            todos=Session(store, sid, None).todos(),
            latest=latest[0] if latest else None,
        )

    @app.post(route + "/runs", status_code=202)
    async def run(request: Request, sid: str, data: Input):
        # Finish admission even if the HTTP caller disconnects after COMMIT.
        async def admit():
            rid, fresh = await dispatch(
                store.start, request.state.user, sid, data.request_id, data.text
            )
            if fresh:
                task = asyncio.create_task(Session(store, sid, rid).drive(runtime))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            return rid

        admission = asyncio.create_task(admit())
        tasks.add(admission)
        admission.add_done_callback(tasks.discard)
        rid = await asyncio.shield(admission)
        return {"id": rid}

    def get_run(request, sid, rid):
        store.check(request.state.user, sid)
        rows = store.rows(
            "select id,status,answer,error from runs where sid=? and id=?", sid, rid
        )
        if not rows:
            raise Stop("NOT_FOUND")
        return rows[0]

    @app.get(route + "/runs/{rid}")
    @database
    def status(request: Request, sid: str, rid: str):
        result = get_run(request, sid, rid)
        result["writes"] = store.rows(
            "select todos.id,title,due_date from todos join operations on op=operations.id where rid=?",
            rid,
        )
        return result

    @app.get(route + "/runs/{rid}/events")
    @database
    def events(request: Request, sid: str, rid: str, after: int = 0):
        get_run(request, sid, rid)
        return [
            dict(seq=r["seq"], **json.loads(r["body"]))
            for r in store.rows(
                "select seq,body from events where rid=? and seq>? order by seq",
                rid,
                after,
            )
        ]

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default="miniagent.db")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--mock", action="store_true")
    opts = parser.parse_args()
    uvicorn.run(
        create_app(Live() if opts.live else Offline(), path=opts.db),
        host="127.0.0.1",
        port=opts.port,
        access_log=False,
    )
