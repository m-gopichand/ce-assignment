import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import app as app_module
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Interrupt

from app import collect_threads, thread_summary, thread_title, thread_view


FRANCE = {
    "found": True,
    "name": "France",
    "official_name": "French Republic",
    "capitals": ["Paris"],
    "population": 68000000,
    "currencies": [{"code": "EUR", "name": "Euro", "symbol": "€"}],
    "languages": ["French"],
    "region": "Europe",
    "subregion": "Western Europe",
    "area_km2": 551695,
}


def france_messages():
    return [
        HumanMessage(content="What is the capital of France?"),
        AIMessage(
            content=[
                {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": "France is one country."}],
                },
                {"type": "text", "text": "internal"},
            ],
            tool_calls=[
                {
                    "id": "call-1",
                    "name": "get_country",
                    "args": {"name": "France"},
                    "type": "tool_call",
                }
            ],
            response_metadata={"output_version": "v1"},
        ),
        ToolMessage(content=json.dumps(FRANCE), tool_call_id="call-1", name="get_country"),
        AIMessage(
            content=[
                {"type": "reasoning", "reasoning": "Use the lookup."},
                {"type": "text", "text": "Paris is the capital."},
            ],
            response_metadata={"output_version": "v1"},
        ),
    ]


class ThreadViewTests(unittest.TestCase):
    def test_empty_snapshot(self):
        view = thread_view(
            "missing",
            SimpleNamespace(values={}, interrupts=(), next=()),
        )
        self.assertEqual(
            view,
            {
                "thread_id": "missing",
                "status": "empty",
                "question": None,
                "turns": [],
            },
        )

    def test_projects_thinking_lookup_and_answer(self):
        view = thread_view(
            "thread-1",
            SimpleNamespace(values={"messages": france_messages()}, interrupts=(), next=()),
        )
        self.assertEqual(view["status"], "complete")
        self.assertIsNone(view["question"])
        self.assertEqual(
            [turn["type"] for turn in view["turns"]],
            ["user", "thinking", "lookup", "thinking", "assistant"],
        )
        self.assertEqual(view["turns"][0]["text"], "What is the capital of France?")
        self.assertEqual(view["turns"][1]["text"], "France is one country.")
        self.assertEqual(view["turns"][2]["args"], {"name": "France"})
        self.assertEqual(view["turns"][2]["output"]["name"], "France")
        self.assertIsNone(view["turns"][2]["error"])
        self.assertEqual(view["turns"][3]["text"], "Use the lookup.")
        self.assertEqual(view["turns"][4]["text"], "Paris is the capital.")
        self.assertNotIn("internal", json.dumps(view["turns"]))

    def test_lookup_error_is_not_an_answer(self):
        messages = [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-e",
                        "name": "get_country",
                        "args": {"name": "France"},
                        "type": "tool_call",
                    }
                ],
            ),
            ToolMessage(content="lookup failed", tool_call_id="call-e", status="error"),
        ]
        view = thread_view(
            "thread-e",
            SimpleNamespace(values={"messages": messages}, interrupts=(), next=()),
        )
        self.assertEqual(view["turns"], [
            {
                "type": "lookup",
                "id": "call-e",
                "name": "get_country",
                "args": {"name": "France"},
                "output": None,
                "error": "lookup failed",
            }
        ])

    def test_pending_interrupt(self):
        messages = [
            HumanMessage(content="Tell me about Georgia"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-2",
                        "name": "get_country",
                        "args": {"name": "Georgia"},
                        "type": "tool_call",
                    }
                ],
            ),
            ToolMessage(
                content=json.dumps({"found": False, "name": "Georgia"}),
                tool_call_id="call-2",
            ),
        ]
        view = thread_view(
            "thread-2",
            SimpleNamespace(
                values={"messages": messages, "clarification": "Which Georgia?"},
                interrupts=(Interrupt(value="Which country do you mean?", id="int-1"),),
                next=("clarify",),
            ),
        )
        self.assertEqual(view["status"], "needs_input")
        self.assertEqual(view["question"], "Which country do you mean?")
        self.assertEqual(view["turns"][-1]["output"], {"found": False, "name": "Georgia"})
        self.assertNotIn("assistant", [turn["type"] for turn in view["turns"]])


class ThreadSummaryTests(unittest.TestCase):
    def test_title_uses_first_user_line(self):
        self.assertEqual(
            thread_title(
                [
                    {"type": "user", "text": "   "},
                    {"type": "thinking", "text": "hidden"},
                    {"type": "user", "text": "  What is\nthe capital of France?  "},
                ]
            ),
            "What is the capital of France?",
        )
        self.assertIsNone(thread_title([]))
        self.assertIsNone(thread_title([{"type": "assistant", "text": "Paris"}]))

    def test_title_truncates_to_eighty_characters(self):
        title = thread_title([{"type": "user", "text": "a" * 81}])
        self.assertEqual(title, ("a" * 79) + "…")
        self.assertEqual(len(title), 80)
        self.assertEqual(thread_title([{"type": "user", "text": "b" * 80}]), "b" * 80)

    def test_summary_skips_threads_with_no_user_text(self):
        self.assertIsNone(
            thread_summary(
                "empty",
                SimpleNamespace(values={}, interrupts=(), next=(), created_at="2026-01-01T00:00:00+00:00"),
            )
        )

    def test_summary_includes_status_and_timestamp(self):
        summary = thread_summary(
            "thread-1",
            SimpleNamespace(
                values={"messages": [HumanMessage(content="Hello   there")]},
                interrupts=(),
                next=(),
                created_at="  2026-12-10T00:00:00+00:00  ",
            ),
        )
        self.assertEqual(
            summary,
            {
                "thread_id": "thread-1",
                "title": "Hello there",
                "status": "complete",
                "updated_at": "2026-12-10T00:00:00+00:00",
            },
        )
        missing_time = thread_summary(
            "thread-2",
            SimpleNamespace(
                values={"messages": [HumanMessage(content="Georgia")]},
                interrupts=(),
                next=(),
            ),
        )
        self.assertEqual(missing_time["updated_at"], None)


class ThreadRouteTests(unittest.TestCase):
    def setUp(self):
        self.original = app_module.graph
        self.original_db = os.environ.get("CHECKPOINT_DB")
        os.environ["CHECKPOINT_DB"] = ":memory:"

    def tearDown(self):
        app_module.graph = self.original
        if self.original_db is None:
            os.environ.pop("CHECKPOINT_DB", None)
        else:
            os.environ["CHECKPOINT_DB"] = self.original_db

    def test_page_and_thread_route(self):
        class SnapshotGraph:
            async def aget_state(self, config):
                self.config = config
                return SimpleNamespace(
                    values={"messages": france_messages()},
                    interrupts=(),
                    next=(),
                )

        app_module.graph = SnapshotGraph()
        with TestClient(app_module.app) as client:
            page = client.get("/")
            script = client.get("/static/app.js")
            thread = client.get("/threads/thread-1")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Countries", page.text)
        self.assertIn("What is the capital of France?", page.text)
        self.assertIn("Tell me about Georgia", page.text)
        self.assertEqual(script.status_code, 200)
        self.assertIn("country-agent-thread", script.text)
        self.assertEqual(thread.status_code, 200)
        body = thread.json()
        self.assertEqual(body["status"], "complete")
        self.assertEqual(body["turns"][2]["output"]["capitals"], ["Paris"])
        self.assertEqual(
            app_module.graph.config["configurable"]["thread_id"],
            "thread-1",
        )

    def test_lists_and_deletes_threads(self):
        class Saver:
            def __init__(self):
                self.ids = ["new", "new", "blank", "old"]
                self.deleted = []

            async def alist(self, config, **kwargs):
                for thread_id in self.ids:
                    yield SimpleNamespace(config={"configurable": {"thread_id": thread_id}})

            async def adelete_thread(self, thread_id):
                self.deleted.append(thread_id)

        class HistoryGraph:
            def __init__(self):
                self.checkpointer = Saver()

            async def aget_state(self, config):
                thread_id = config["configurable"]["thread_id"]
                if thread_id == "blank":
                    return SimpleNamespace(values={}, interrupts=(), next=(), created_at=None)
                if thread_id == "new":
                    return SimpleNamespace(
                        values={
                            "messages": [
                                HumanMessage(content="  What is\nthe capital of France?  ")
                            ]
                        },
                        interrupts=(),
                        next=(),
                        created_at="2026-12-10T12:00:00+00:00",
                    )
                return SimpleNamespace(
                    values={"messages": [HumanMessage(content="Tell me about Georgia")]},
                    interrupts=(),
                    next=(),
                    created_at="2026-12-09T12:00:00+00:00",
                )

        app_module.graph = HistoryGraph()
        with TestClient(app_module.app) as client:
            listed = client.get("/threads")
            deleted = client.delete("/threads/old")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(
            listed.json()["threads"],
            [
                {
                    "thread_id": "new",
                    "title": "What is the capital of France?",
                    "status": "complete",
                    "updated_at": "2026-12-10T12:00:00+00:00",
                },
                {
                    "thread_id": "old",
                    "title": "Tell me about Georgia",
                    "status": "complete",
                    "updated_at": "2026-12-09T12:00:00+00:00",
                },
            ],
        )
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(app_module.graph.checkpointer.deleted, ["old"])


def _keep(state: MessagesState) -> dict:
    return {}


class CheckpointHistoryTests(unittest.TestCase):
    def test_sqlite_list_skips_blank_threads_and_delete_removes_one(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "checkpoints.sqlite")
            asyncio.run(self.exercise(path))

    async def exercise(self, path: str) -> None:
        original = app_module.graph
        try:
            async with AsyncSqliteSaver.from_conn_string(path) as saver:
                graph = StateGraph(MessagesState)
                graph.add_node("keep", _keep)
                graph.add_edge(START, "keep")
                graph.add_edge("keep", END)
                app_module.graph = graph.compile(checkpointer=saver)
                await app_module.graph.ainvoke(
                    {"messages": [HumanMessage(content="Tell me about Georgia")]},
                    {"configurable": {"thread_id": "older"}},
                )
                await asyncio.sleep(0.02)
                await app_module.graph.ainvoke(
                    {"messages": [HumanMessage(content="What is the capital of France?")]},
                    {"configurable": {"thread_id": "newer"}},
                )
                await app_module.graph.ainvoke(
                    {"messages": [HumanMessage(content="   ")]},
                    {"configurable": {"thread_id": "blank"}},
                )
                listed = await collect_threads()
                self.assertEqual(
                    [item["title"] for item in listed],
                    ["What is the capital of France?", "Tell me about Georgia"],
                )
                self.assertTrue(listed[0]["updated_at"])
                await saver.adelete_thread("newer")
                remaining = await collect_threads()
                self.assertEqual(
                    [item["thread_id"] for item in remaining],
                    ["older"],
                )
        finally:
            app_module.graph = original
