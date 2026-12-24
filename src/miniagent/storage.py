import asyncio
import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from .ports import io
from .runtime import Stop, dump


def uid():
    return uuid.uuid4().hex


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class OwnedConnection(sqlite3.Connection):
    """The sidecar transaction lives exactly as long as this connection."""

    lease = None

    def close(self):
        try:
            super().close()
        finally:
            if self.lease is not None:
                self.lease.close()
                self.lease = None


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=1, factory=OwnedConnection)
        if str(path) != ":memory:":
            try:
                self.db.lease = sqlite3.connect(str(path) + ".lock", timeout=0)
                self.db.lease.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                self.db.close()
                raise Stop("DATABASE_ALREADY_IN_USE") from exc
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA foreign_keys=ON;
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,owner TEXT,title TEXT);
        CREATE INDEX IF NOT EXISTS owners ON sessions(owner);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,sid TEXT REFERENCES sessions,request TEXT,input_hash TEXT,status TEXT,answer TEXT,error TEXT,UNIQUE(sid,request));
        CREATE UNIQUE INDEX IF NOT EXISTS active ON runs(sid) WHERE status IN ('running','reconciling');
        CREATE TABLE IF NOT EXISTS messages(seq INTEGER PRIMARY KEY,sid TEXT REFERENCES sessions,rid TEXT REFERENCES runs,body TEXT);
        CREATE INDEX IF NOT EXISTS history ON messages(sid,seq);
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,rid TEXT REFERENCES runs,body TEXT);
        CREATE INDEX IF NOT EXISTS traces ON events(rid,seq);
        CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY,rid TEXT REFERENCES runs,slot TEXT,status TEXT,UNIQUE(rid,slot));
        CREATE TABLE IF NOT EXISTS call_ops(rid TEXT REFERENCES runs,call_id TEXT,op TEXT REFERENCES operations,PRIMARY KEY(rid,call_id));
        CREATE TABLE IF NOT EXISTS todos(id INTEGER PRIMARY KEY,sid TEXT REFERENCES sessions,op TEXT UNIQUE REFERENCES operations,title TEXT,due_date TEXT);
        CREATE INDEX IF NOT EXISTS tasklist ON todos(sid,id);
        CREATE TABLE IF NOT EXISTS memories(sid TEXT PRIMARY KEY REFERENCES sessions,covered INTEGER,body TEXT);
        """)
        for r in self.rows(
            "select * from runs where status in ('running','reconciling')"
        ):
            self.recover(r["sid"], r["id"])

    def recover(self, sid, rid):
        # Local SQLite only: after the owning writer stops, no remote commit can arrive.
        with self.db:
            self.db.execute(
                """update operations set status=case when exists
              (select 1 from todos where op=operations.id) then 'succeeded' else 'failed' end where rid=?""",
                (rid,),
            )
        Session(self, sid, rid).finish("interrupted", error="RESTART")

    def rows(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args)]

    def create(self, user, title="新会话"):
        sid = uid()
        with self.db:
            self.db.execute(
                "insert into sessions(id,owner,title) values(?,?,?)", (sid, user, title)
            )
        return sid

    def check(self, user, sid):
        if not self.rows("select 1 from sessions where owner=? and id=?", user, sid):
            raise Stop("NOT_FOUND")

    def start(self, user, sid, key, text):
        self.check(user, sid)
        rid = uid()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.rows("select * from runs where sid=? and request=?", sid, key)
            if old:
                if old[0]["input_hash"] != digest(text):
                    raise Stop("KEY_CONFLICT")
                return old[0]["id"], False
            if self.rows(
                "select 1 from runs where sid=? and status in ('running','reconciling')",
                sid,
            ):
                raise Stop("SESSION_BUSY")
            self.db.execute(
                "insert into runs values(?,?,?,?,'running',null,null)",
                (rid, sid, key, digest(text)),
            )
            self.db.execute(
                "insert into messages(sid,rid,body) values(?,?,?)",
                (sid, rid, dump(dict(role="user", content=text))),
            )
            self.db.execute(
                "update sessions set title=? where id=? and title='新会话'",
                (text[:20], sid),
            )
        return rid, True


class Session:
    step = 0
    fault = False
    call_id = None

    def __init__(self, store, sid, rid, today=None):
        self.store, self.db, self.sid, self.rid = store, store.db, sid, rid
        self.dispatch = getattr(store, "dispatch", None)
        self.today = today or datetime.now(timezone(timedelta(hours=8))).date()

    def event(self, kind, **data):
        with self.db:
            self.db.execute(
                "insert into events(rid,body) values(?,?)",
                (self.rid, dump(dict(kind=kind, step=self.step, **data))),
            )

    def insert(self, m):
        self.db.execute(
            "insert into messages(sid,rid,body) values(?,?,?)",
            (self.sid, self.rid, dump(m)),
        )

    def add(self, m):
        with self.db:
            self.insert(m)

    def build(self, tools):
        from .memory import build

        return build(self, tools)

    def save_summary(self, watermark, summary):
        from .memory import save_summary

        save_summary(self, watermark, summary)

    def todos(self):
        return self.store.rows(
            "select id,title,due_date from todos where sid=? order by id desc limit 20",
            self.sid,
        )

    def operation(self, a):
        return self.store.rows(
            "select * from operations where rid=? and slot=?",
            self.rid,
            digest(dump(a.model_dump())),
        )

    def write(self, a):
        with self.db:
            self.db.execute(
                "insert or ignore into operations values(?,?,?,'pending')",
                (uid(), self.rid, digest(dump(a.model_dump()))),
            )
            op = self.operation(a)[0]["id"]
            if self.call_id:
                self.db.execute(
                    "insert into call_ops values(?,?,?)", (self.rid, self.call_id, op)
                )
        with self.db:
            self.db.execute(
                "insert into todos(sid,op,title,due_date) values(?,?,?,?) on conflict(op) do nothing",
                (self.sid, op, a.title, a.due_date),
            )
            self.db.execute(
                "update operations set status='succeeded' where id=?", (op,)
            )
        if self.fault:
            raise TimeoutError
        return self.lookup(op)

    def lookup(self, op):
        return self.store.rows(
            "select id,title,due_date from todos where op=? and sid=?", op, self.sid
        )[0]

    def reconcile(self, a):
        self.event("reconcile")
        ops = self.operation(a)
        if ops and ops[0]["status"] == "succeeded":
            return {"data": self.lookup(ops[0]["id"])}
        if ops:
            with self.db:
                self.db.execute(
                    "update operations set status='failed' where id=?", (ops[0]["id"],)
                )
        return {"error": "WRITE_FAILED"}

    def recovered_result(self, call):
        rows = self.store.rows(
            "select todos.id,title,due_date from todos join call_ops c on c.op=todos.op where c.rid=? and c.call_id=?",
            self.rid,
            call,
        )
        return (
            {"data": rows[0]}
            if rows
            else {"error": "INTERRUPTED", "check": "todo.list"}
        )

    def finish(self, status, answer=None, error=None):
        pending = []
        for row in self.store.rows(
            "select body from messages where rid=? order by seq", self.rid
        ):
            m = json.loads(row["body"])
            if m.get("tool_calls"):
                pending = [c["id"] for c in m["tool_calls"]]
            if m["role"] == "tool":
                pending.remove(m["tool_call_id"])
        with self.db:
            for call in pending:
                self.insert(
                    dict(
                        role="tool",
                        tool_call_id=call,
                        content=dump(self.recovered_result(call)),
                    )
                )
            if answer:
                self.insert(dict(role="assistant", content=answer))
            elif error:
                confirmed = self.store.rows(
                    "select title from todos join operations o on o.id=todos.op where o.rid=?",
                    self.rid,
                )
                detail = (
                    " 已确认写入：" + "、".join(t["title"] for t in confirmed)
                    if confirmed
                    else ""
                )
                self.insert(
                    dict(
                        role="assistant",
                        content=f"执行中断（{error}），请核对待办。{detail}",
                    )
                )
            self.db.execute(
                "update runs set status=?,answer=?,error=? where id=?",
                (status, answer, error, self.rid),
            )

    async def drive(self, runtime):
        try:
            answer = await runtime.run(self)
        except asyncio.CancelledError:
            await io(self, self.finish, "interrupted", error="CANCELLED")
            raise
        except Stop as e:
            await io(
                self,
                self.finish,
                "reconciling" if str(e) == "UNKNOWN_WRITE" else "failed",
                error=str(e),
            )
        except Exception as exc:
            await io(self, self.finish, "failed", error="INTERNAL")
            await io(self, self.event, "failure", category=type(exc).__name__)
        else:
            await io(self, self.finish, "completed", answer)
