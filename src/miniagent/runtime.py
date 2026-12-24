import asyncio
import json
import time

from .config import Config, estimate
from .ports import Context, Model, io
from .tools import execute, policy, preview, schemas


def dump(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Stop(Exception):
    pass


def bounded_result(result, limit=1800):
    if len(dump(result).encode()) <= limit:
        return result
    data = result.get("data")
    if isinstance(data, list):
        kept = []
        for row in data:
            if len(dump(kept + [row]).encode()) > limit - 100:
                break
            kept.append(row)
        if kept:
            return {"data": kept, "truncated": True, "total": len(data)}
    return {"error": "RESULT_TOO_LARGE", "truncated": True}


# Only these public labels can enter the trace, never arbitrary model text.
PURPOSES = {
    ("weather", "read"): ("查询天气", "根据天气判断是否需要添加待办"),
    ("calculator", "read"): ("计算结果",),
    ("search", "read"): ("查找资料",),
    ("todo", "read"): ("查看待办",),
    ("todo", "keyed"): ("添加待办",),
}


def decision(message, content):
    if message is None:
        return "模型响应格式异常"
    calls = message.get("tool_calls")
    if not calls:
        return "返回最终回答"
    if len(calls) > 1:
        return f"计划发起 {len(calls)} 次工具调用"
    fn = calls[0]["function"]
    labels = PURPOSES.get((fn["name"], policy(fn)))
    if not labels:
        return "请求调用工具"
    if isinstance(content, str) and content.strip() in labels:
        return "模型说明：" + content.strip()
    return "按调用推断：" + labels[0]


def parse(m):
    calls = m.get("tool_calls") or []
    if m.get("finish_reason") in ("length", "content_filter"):
        raise ValueError
    if calls:
        ids = set()
        for c in calls:
            f = c["function"]
            if (
                c["type"] != "function"
                or not isinstance(c["id"], str)
                or not c["id"].strip()
                or c["id"] in ids
                or not isinstance(f["name"], str)
                or not isinstance(f["arguments"], str)
            ):
                raise ValueError
            ids.add(c["id"])
        return {"role": "assistant", "tool_calls": calls, "content": None}
    if not isinstance(m.get("content"), str) or not m["content"].strip():
        raise ValueError
    return {"role": "assistant", "content": m["content"]}


class Runtime:
    def __init__(self, model: Model, config=None, **overrides):
        self.model = model
        self.config = config or Config(**overrides)

    async def run(self, ctx: Context):
        ctx.config = self.config
        start = time.monotonic()
        try:
            async with asyncio.timeout(self.config.timeout):
                return await self.loop(ctx)
        except TimeoutError:
            raise Stop("TIMEOUT") from None
        finally:
            await io(
                ctx, ctx.event, "duration", ms=round((time.monotonic() - start) * 1000)
            )

    async def context(self, ctx, tools):
        messages = await io(ctx, ctx.build, tools)
        pending = getattr(ctx, "pending_summary", None)
        if (
            pending
            and hasattr(self.model, "summarize")
            and estimate(dump(pending[1])) + 200 < self.config.budget
        ):
            start = time.monotonic()
            try:
                async with asyncio.timeout(min(6, self.config.timeout / 4)):
                    summary, usage = await self.model.summarize(pending[1])
            except (Stop, ValueError, TypeError, KeyError, TimeoutError):
                await io(ctx, ctx.event, "summary_fallback")
            else:
                await io(ctx, ctx.save_summary, pending[0], summary)
                await io(
                    ctx,
                    ctx.event,
                    "summary",
                    usage=usage,
                    ms=round((time.monotonic() - start) * 1000),
                )
                messages = await io(ctx, ctx.build, tools)
        return messages

    async def loop(self, ctx):
        last = None
        seen = set()
        written = set()
        failed_reads = set()
        count = 0
        correction = []
        corrected = False
        for step in range(1, self.config.steps + 1):
            ctx.step = step
            tools = schemas()
            messages = await self.context(ctx, tools) + correction
            if correction and estimate(dump([tools, messages])) > getattr(
                ctx, "budget", self.config.budget
            ):
                raise Stop("CONTEXT_TOO_LARGE")
            start = time.monotonic()
            raw = await self.model.chat(messages, tools)
            elapsed = round((time.monotonic() - start) * 1000)
            try:
                m = parse(raw)
                ids = {c["id"] for c in m.get("tool_calls", [])}
                if ids & seen and any(
                    policy(c["function"]) == "keyed" for c in m["tool_calls"]
                ):
                    raise ValueError
                seen.update(ids)
            except (ValueError, KeyError, TypeError, AttributeError):
                m = None
            await io(
                ctx,
                ctx.event,
                "model",
                decision=decision(m, raw.get("content") if m else None),
                retries=raw.get("retries", 0) if isinstance(raw, dict) else 0,
                ms=elapsed,
                usage=raw.get("usage", {}) if isinstance(raw, dict) else {},
            )
            if m is None:
                if corrected:
                    raise Stop("INVALID_RESPONSE") from None
                corrected = True
                correction = [
                    dict(
                        role="user",
                        content="上次输出格式有误，请重新返回有效工具调用或非空回答。",
                    )
                ]
                continue
            correction = []
            if "tool_calls" not in m:
                return m["content"]
            count += len(m["tool_calls"])
            if count > self.config.limit:
                raise Stop("CALL_LIMIT")
            await io(ctx, ctx.add, m)
            observations = []
            batch = m["tool_calls"]
            effects = [policy(c["function"]) for c in batch]
            mixed = any(e in ("read", "invalid") for e in effects)
            prior = written.copy()

            async def invoke(call):
                fn = call["function"]
                start = time.monotonic()
                result = bounded_result(
                    await execute(fn["name"], fn["arguments"], ctx),
                    self.config.result_bytes,
                )
                return result, round((time.monotonic() - start) * 1000)

            reads = [c for c, e in zip(batch, effects, strict=True) if e == "read"]
            completed = dict(
                zip(
                    [c["id"] for c in reads],
                    await asyncio.gather(*(invoke(c) for c in reads)),
                    strict=True,
                )
            )
            for c, effect in zip(batch, effects, strict=True):
                f = c["function"]
                elapsed = 0
                ctx.call_id = c["id"]
                signature = (f["name"], f["arguments"])
                if effect == "keyed" and mixed:
                    result = {
                        "error": "DEFERRED",
                        "hint": "未执行。根据读取结果核对用户条件，满足后单独提交写入。",
                    }
                elif effect == "keyed" and failed_reads:
                    result = {
                        "error": "PREREQUISITE_FAILED",
                        "hint": "请先成功重查失败的读取工具。",
                    }
                elif effect == "keyed" and prior and signature not in prior:
                    result = {
                        "error": "WRITE_ALREADY_COMMITTED",
                        "hint": "已有写入，请用户确认额外操作。",
                    }
                else:
                    if c["id"] in completed:
                        result, elapsed = completed[c["id"]]
                    else:
                        result, elapsed = await invoke(c)
                    if effect == "keyed" and "data" in result:
                        written.add(signature)
                if effect == "read":
                    if "error" in result:
                        failed_reads.add(f["name"])
                    else:
                        failed_reads.discard(f["name"])
                await io(
                    ctx,
                    ctx.event,
                    "tool",
                    effect=effect,
                    preview=preview(f["name"], f["arguments"], result),
                    call_id=c["id"],
                    name=f["name"][:64],
                    ms=elapsed,
                    status=result.get("error", "ok"),
                )
                await io(
                    ctx,
                    ctx.add,
                    dict(role="tool", tool_call_id=c["id"], content=dump(result)),
                )
                try:
                    args = json.loads(f["arguments"])
                except (ValueError, RecursionError):
                    args = f["arguments"]
                observations.append((f["name"], args, result))
                if result.get("error") == "UNKNOWN_WRITE":
                    raise Stop("UNKNOWN_WRITE")
            if observations == last:
                raise Stop("NO_PROGRESS")
            last = observations
        raise Stop("STEP_LIMIT")
