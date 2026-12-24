import ast
import asyncio
import math
import operator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import providers
from .ports import io


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


@dataclass
class Spec:
    args: type[Args]
    fn: object
    timeout: float
    effect: object


registry = {}


def tool(name, args, timeout=5, effect=lambda a: "read"):
    def register(fn):
        if name in registry:
            raise ValueError(name)
        registry[name] = Spec(args, fn, timeout, effect)
        return fn

    return register


def schemas():
    return [
        dict(
            type="function",
            function=dict(
                name=k, description=v.fn.__doc__, parameters=v.args.model_json_schema()
            ),
        )
        for k, v in sorted(registry.items())
    ]


def policy(f):
    spec = registry.get(f["name"])
    if not spec:
        return "invalid"
    try:
        return spec.effect(spec.args.model_validate_json(f["arguments"]))
    except ValidationError:
        return "invalid"


class InvalidInput(ValueError):
    pass


async def execute(name, raw, ctx):
    spec = registry.get(name)
    if not spec:
        return {"error": "UNKNOWN_TOOL"}
    try:
        args = spec.args.model_validate_json(raw)
    except ValidationError as e:
        return {
            "error": "INVALID_ARGS",
            "fields": [list(i["loc"]) for i in e.errors()[:4]],
        }
    effect = spec.effect(args)
    try:
        async with asyncio.timeout(spec.timeout):
            return {"data": await spec.fn(args, ctx)}
    except providers.ProviderError as exc:
        return {"error": str(exc)}
    except InvalidInput:
        return {"error": "INVALID_INPUT"}
    except Exception as exc:
        if effect == "keyed":
            return await io(ctx, ctx.reconcile, args)
        if isinstance(exc, (ArithmeticError, SyntaxError, ValueError, RecursionError)):
            return {"error": "INVALID_INPUT"}
        if isinstance(exc, TimeoutError):
            return {"error": "TOOL_TIMEOUT"}
        return {"error": "TOOL_FAILED"}


class Expression(Args):
    expression: str = Field(min_length=1, max_length=160)


OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
}


def calc(node, depth=0):
    if depth > 15:
        raise ValueError
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        value = node.value
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = calc(node.operand, depth + 1) * (
            -1 if isinstance(node.op, ast.USub) else 1
        )
    elif isinstance(node, ast.BinOp) and type(node.op) in OPS:
        a, b = calc(node.left, depth + 1), calc(node.right, depth + 1)
        if isinstance(node.op, ast.Pow) and abs(b) > 12:
            raise ValueError
        value = OPS[type(node.op)](a, b)
    else:
        raise ValueError
    if isinstance(value, complex) or abs(value) > 1e50 or not math.isfinite(value):
        raise ValueError
    return value


@tool("calculator", Expression)
async def calculator(a, ctx):
    """计算数字表达式，支持 + - * / % ** 及括号。"""
    root = ast.parse(a.expression, mode="eval")
    if len(list(ast.walk(root))) > 64:
        raise ValueError
    return calc(root.body)


class Search(Args):
    query: str = Field(min_length=1, max_length=80)
    top_k: int = Field(default=3, ge=1, le=5)


@tool("search", Search, timeout=22)
async def search(a, ctx):
    """联网检索中文维基百科，query 用简短公开关键词，返回条目、摘要及来源 URL，不适合实时新闻。"""
    return await providers.search(a.query, a.top_k)


def day(s, ctx):
    if s in ("今天", "明天"):
        return str(ctx.today + timedelta(days=int(s == "明天")))
    return date.fromisoformat(s).isoformat()


class Weather(Args):
    city: str = Field(min_length=1, max_length=32)
    date: str = "今天"


@tool("weather", Weather, timeout=35)
async def weather(a, ctx):
    """查询 Open-Meteo 城市日预报。city 为城市名，date 为今天、明天或未来七日内 ISO 日期（相对日期按北京时间）。"""
    return await providers.weather(a.city, day(a.date, ctx))


class Todo(Args):
    action: Literal["add", "list"]
    title: str | None = Field(default=None, min_length=1, max_length=120)
    due_date: str | None = None

    @model_validator(mode="after")
    def validate_action(self):
        if (
            self.action == "add"
            and not self.title
            or self.action == "list"
            and (self.title or self.due_date is not None)
        ):
            raise ValueError
        return self


@tool("todo", Todo, effect=lambda a: "read" if a.action == "list" else "keyed")
async def todo(a, ctx):
    """list 查看最近待办。add 必填 title，可填 due_date (今天/明天/ISO)，仅用户明确要求且条件已满足时添加。"""
    if a.action == "list":
        return await io(ctx, ctx.todos)
    if a.due_date is not None:
        try:
            a.due_date = day(a.due_date, ctx)
        except ValueError as exc:
            raise InvalidInput from exc
    return await io(ctx, ctx.write, a)


def preview(name, raw, result):
    """Only show allowlisted non-personal fields. Never log free-form queries or titles."""
    if "data" not in result:
        return None
    data = result["data"]
    if name == "weather" and isinstance(data, dict):
        return f"{data['city']} · {data['date']} → {data['weather']} · Open-Meteo"
    if name == "calculator":
        expression = Expression.model_validate_json(raw).expression
        if all(ch in "0123456789.()+-*/% " for ch in expression):
            return f"{expression[:48]} → {data}"
    if name == "todo" and isinstance(data, dict):
        return f"添加 → 已保存 #{data['id']}"
    if isinstance(data, list):
        return f"返回 {len(data)} 条" + (
            "（已截断）" if result.get("truncated") else ""
        )
    return None
