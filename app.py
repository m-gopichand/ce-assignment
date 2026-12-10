import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langchain.messages import HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from pydantic import BaseModel, field_validator

from main import build_graph, message_text
from tools import load_env

STATIC_DIR = Path(__file__).resolve().parent / "static"

load_env()

graph = None


def checkpoint_path() -> str:
    override = os.environ.get("CHECKPOINT_DB", "").strip()
    if override:
        return override
    path = Path(__file__).resolve().parent / "data" / "checkpoints.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global graph
    if graph is not None:
        yield
        return
    async with AsyncSqliteSaver.from_conn_string(checkpoint_path()) as saver:
        graph = build_graph(saver)
        try:
            yield
        finally:
            graph = None


app = FastAPI(title="Country agent", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

THINKING_NODES = {"identify", "answer"}
ANSWER_NODE = "answer"


class ChatRequest(BaseModel):
    message: str
    thread_id: str | None = None

    @field_validator("message")
    @classmethod
    def message_required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("message is required")
        return stripped

    @field_validator("thread_id")
    @classmethod
    def thread_or_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


def format_sse(event: str, data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


def blocks_of(message: Any) -> list:
    blocks = getattr(message, "content_blocks", None)
    if isinstance(blocks, list) and blocks:
        return blocks
    content = getattr(message, "content", None)
    if isinstance(content, list):
        return content
    if isinstance(content, str) and content:
        return [{"type": "text", "text": content}]
    return []


def as_block(block: Any) -> dict | None:
    if isinstance(block, dict) and block.get("type") == "non_standard":
        value = block.get("value")
        if isinstance(value, dict):
            return value
    if isinstance(block, dict):
        return block
    return None


def reasoning_text(block: dict) -> str:
    reasoning = block.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        return reasoning
    summary = block.get("summary")
    if not isinstance(summary, list):
        return ""
    parts = []
    for part in summary:
        if isinstance(part, dict) and part.get("text"):
            parts.append(str(part["text"]))
        elif isinstance(part, str) and part:
            parts.append(part)
    return "".join(parts)


def json_value(value: Any) -> Any:
    if not isinstance(value, (str, bytes, dict, list)) and hasattr(value, "content"):
        value = value.content
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    if isinstance(value, (dict, list, int, float, bool)) or value is None:
        return value
    return str(value)


def interrupt_question(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("value", ""))
    return str(getattr(item, "value", item))


def state_values(snapshot: Any) -> dict:
    values = getattr(snapshot, "values", None)
    if isinstance(values, dict):
        return values
    return {}


def thinking_text(message: Any) -> str:
    parts = []
    for raw in blocks_of(message):
        block = as_block(raw)
        if block is None or block.get("type") != "reasoning":
            continue
        text = reasoning_text(block)
        if text:
            parts.append(text)
    return "".join(parts)


def project_turns(messages: list) -> list[dict]:
    results = {
        message.tool_call_id: message
        for message in messages
        if getattr(message, "type", None) == "tool" and getattr(message, "tool_call_id", None)
    }
    turns = []
    for message in messages:
        kind = getattr(message, "type", None)
        if kind == "human":
            text = message_text(message)
            if text:
                turns.append({"type": "user", "text": text})
            continue
        if kind != "ai":
            continue
        thinking = thinking_text(message)
        if thinking:
            turns.append({"type": "thinking", "text": thinking})
        calls = getattr(message, "tool_calls", None) or []
        if calls:
            for call in calls:
                call_id = str(call.get("id") or "")
                result = results.get(call_id)
                output = None
                error = None
                if result is not None and getattr(result, "status", None) == "error":
                    error = message_text(result) or "Lookup failed"
                elif result is not None:
                    output = json_value(getattr(result, "content", None))
                turns.append(
                    {
                        "type": "lookup",
                        "id": call_id,
                        "name": call.get("name") or "get_country",
                        "args": call.get("args") or {},
                        "output": output,
                        "error": error,
                    }
                )
            continue
        text = message_text(message)
        if text:
            turns.append({"type": "assistant", "text": text})
    return turns


def thread_view(thread_id: str, snapshot: Any) -> dict:
    values = state_values(snapshot)
    messages = values.get("messages") or []
    paused = bool(getattr(snapshot, "interrupts", ()) or ()) or bool(
        getattr(snapshot, "next", ()) or ()
    )
    question = None
    if paused:
        interrupts = getattr(snapshot, "interrupts", ()) or ()
        if interrupts:
            question = interrupt_question(interrupts[0]).strip() or None
        if question is None:
            clarification = values.get("clarification")
            if isinstance(clarification, str) and clarification.strip():
                question = clarification.strip()
    if not messages and not paused:
        status = "empty"
    elif paused:
        status = "needs_input"
    else:
        status = "complete"
    return {
        "thread_id": thread_id,
        "status": status,
        "question": question,
        "turns": project_turns(messages),
    }


TITLE_LIMIT = 80


def thread_title(turns: list) -> str | None:
    for turn in turns:
        if not isinstance(turn, dict) or turn.get("type") != "user":
            continue
        collapsed = " ".join(str(turn.get("text") or "").split())
        if not collapsed:
            continue
        if len(collapsed) <= TITLE_LIMIT:
            return collapsed
        return collapsed[: TITLE_LIMIT - 1].rstrip() + "…"
    return None


def thread_summary(thread_id: str, snapshot: Any) -> dict | None:
    view = thread_view(thread_id, snapshot)
    title = thread_title(view["turns"])
    if title is None:
        return None
    updated = getattr(snapshot, "created_at", None)
    if not isinstance(updated, str) or not updated.strip():
        updated = None
    else:
        updated = updated.strip()
    return {
        "thread_id": thread_id,
        "title": title,
        "status": view["status"],
        "updated_at": updated,
    }


def configured_thread_id(item: Any) -> str | None:
    config = getattr(item, "config", None)
    if not isinstance(config, dict):
        return None
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return None
    thread_id = configurable.get("thread_id")
    if thread_id is None:
        return None
    text = str(thread_id).strip()
    return text or None


async def collect_threads() -> list[dict]:
    checkpointer = getattr(graph, "checkpointer", None)
    if checkpointer is None or not hasattr(checkpointer, "alist"):
        return []
    ordered: list[str] = []
    seen: set[str] = set()
    async for item in checkpointer.alist(None):
        thread_id = configured_thread_id(item)
        if thread_id is None or thread_id in seen:
            continue
        seen.add(thread_id)
        ordered.append(thread_id)
    items = []
    for thread_id in ordered:
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        summary = thread_summary(thread_id, snapshot)
        if summary is not None:
            items.append(summary)
    return items


def map_part(part: dict, thread_id: str, tool_names: dict[str, str]) -> list[tuple[str, dict]]:
    kind = part.get("type")
    data = part.get("data")
    events: list[tuple[str, dict]] = []

    if kind == "messages" and isinstance(data, tuple) and len(data) == 2:
        message, metadata = data
        node = metadata.get("langgraph_node") if isinstance(metadata, dict) else None
        for raw in blocks_of(message):
            block = as_block(raw)
            if block is None:
                continue
            if block.get("type") == "reasoning" and node in THINKING_NODES:
                text = reasoning_text(block)
                if text:
                    events.append(("thinking", {"node": node, "text": text}))
            elif block.get("type") == "text" and node == ANSWER_NODE:
                text = str(block.get("text") or "")
                if text:
                    events.append(("text", {"text": text}))
        return events

    if kind == "tools" and isinstance(data, dict):
        event = data.get("event")
        call_id = str(data.get("tool_call_id", ""))
        if event == "tool-started":
            name = str(data.get("tool_name") or "")
            tool_names[call_id] = name
            args = data.get("input")
            events.append(
                ("tool_call", {"id": call_id, "name": name, "args": json_value(args)})
            )
        elif event == "tool-finished":
            output = data.get("output")
            name = tool_names.get(call_id) or str(getattr(output, "name", "") or "")
            events.append(
                (
                    "tool_result",
                    {"id": call_id, "name": name, "output": json_value(output)},
                )
            )
        elif event == "tool-error":
            events.append(
                (
                    "tool_error",
                    {
                        "id": call_id,
                        "name": tool_names.get(call_id, ""),
                        "message": str(data.get("message", "")),
                    },
                )
            )
        return events

    if kind == "updates" and isinstance(data, dict) and "__interrupt__" in data:
        for item in data["__interrupt__"] or ():
            events.append(
                (
                    "interrupt",
                    {"thread_id": thread_id, "question": interrupt_question(item)},
                )
            )
    return events


def graph_input(message: str, snapshot: Any) -> dict | Command:
    paused = bool(getattr(snapshot, "interrupts", ())) or bool(
        getattr(snapshot, "next", ())
    )
    if paused:
        return Command(resume=message)
    return {"messages": [HumanMessage(content=message)]}


async def chat_events(thread_id: str, message: str) -> AsyncIterator[str]:
    yield format_sse("thread", {"thread_id": thread_id})
    interrupted = False
    try:
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await graph.aget_state(config)
        tool_names: dict[str, str] = {}
        async for part in graph.astream(
            graph_input(message, snapshot),
            config,
            stream_mode=["messages", "updates", "tools"],
            version="v2",
        ):
            for event, data in map_part(part, thread_id, tool_names):
                if event == "interrupt":
                    interrupted = True
                yield format_sse(event, data)
    except Exception as exc:
        yield format_sse("error", {"message": str(exc)})
        return
    yield format_sse(
        "done",
        {
            "thread_id": thread_id,
            "status": "needs_input" if interrupted else "complete",
        },
    )


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/")
def home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/threads")
async def read_threads() -> dict:
    if graph is None:
        raise HTTPException(status_code=503, detail="The agent is not ready.")
    return {"threads": await collect_threads()}


@app.get("/threads/{thread_id}")
async def read_thread(thread_id: str) -> dict:
    if graph is None:
        raise HTTPException(status_code=503, detail="The agent is not ready.")
    snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    return thread_view(thread_id, snapshot)


@app.delete("/threads/{thread_id}", status_code=204)
async def delete_thread(thread_id: str) -> Response:
    if graph is None:
        raise HTTPException(status_code=503, detail="The agent is not ready.")
    checkpointer = getattr(graph, "checkpointer", None)
    delete = getattr(checkpointer, "adelete_thread", None)
    if delete is None:
        raise HTTPException(status_code=503, detail="The agent is not ready.")
    await delete(thread_id)
    return Response(status_code=204)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.post("/chat")
async def chat(body: ChatRequest) -> StreamingResponse:
    thread_id = body.thread_id or str(uuid.uuid4())
    return StreamingResponse(
        chat_events(thread_id, body.message),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
