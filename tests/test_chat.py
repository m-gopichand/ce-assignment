import json
import unittest
from types import SimpleNamespace

import backend.app as app_module
from backend.main import IntentDecision, apply_intent
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk
from langgraph.graph import END
from langgraph.types import Command, Interrupt


def parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        name = "message"
        data = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data = line.removeprefix("data:").strip()
        events.append((name, json.loads(data)))
    return events


def message_part(node: str, content) -> dict:
    chunk = AIMessageChunk(
        content=content,
        response_metadata={"output_version": "v1"},
    )
    return {
        "type": "messages",
        "ns": (),
        "data": (chunk, {"langgraph_node": node}),
    }


class ScriptedGraph:
    def __init__(self, runs: list[list[dict]]):
        self.runs = runs
        self.inputs = []
        self.pending = False

    async def aget_state(self, config):
        if self.pending:
            return SimpleNamespace(
                interrupts=(Interrupt(value="Which country do you mean?", id="int-1"),),
                next=("clarify",),
            )
        return SimpleNamespace(interrupts=(), next=())

    async def astream(self, graph_input, config, **kwargs):
        self.inputs.append((graph_input, config, kwargs))
        for part in self.runs.pop(0):
            data = part.get("data")
            if isinstance(data, dict) and "__interrupt__" in data:
                self.pending = True
            yield part


class ChatStreamTests(unittest.TestCase):
    def setUp(self):
        self.original = app_module.graph

    def tearDown(self):
        app_module.graph = self.original

    def test_health(self):
        with TestClient(app_module.app) as client:
            response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_blank_message_rejected(self):
        with TestClient(app_module.app) as client:
            response = client.post("/chat", json={"message": "  "})
        self.assertEqual(response.status_code, 422)

    def test_streams_thinking_tools_and_answer(self):
        scripted = ScriptedGraph(
            [
                [
                    message_part(
                        "identify",
                        [
                            {
                                "type": "reasoning",
                                "summary": [
                                    {
                                        "type": "summary_text",
                                        "text": "France is one country.",
                                    }
                                ],
                            },
                            {"type": "text", "text": "internal"},
                        ],
                    ),
                    {
                        "type": "tools",
                        "ns": (),
                        "data": {
                            "event": "tool-started",
                            "tool_call_id": "call-1",
                            "tool_name": "get_country",
                            "input": {"name": "France"},
                        },
                    },
                    {
                        "type": "tools",
                        "ns": (),
                        "data": {
                            "event": "tool-finished",
                            "tool_call_id": "call-1",
                            "output": '{"found": true, "name": "France"}',
                        },
                    },
                    message_part(
                        "route",
                        [{"type": "text", "text": '{"ambiguous": false}'}],
                    ),
                    message_part(
                        "answer",
                        [
                            {"type": "reasoning", "reasoning": "Use the lookup."},
                            {"type": "text", "text": "Paris is the capital."},
                        ],
                    ),
                ]
            ]
        )
        app_module.graph = scripted
        with TestClient(app_module.app) as client:
            response = client.post(
                "/chat",
                json={"message": "capital of France", "thread_id": "thread-1"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.headers["content-type"])
        self.assertEqual(response.headers["cache-control"], "no-cache")
        self.assertEqual(response.headers["x-accel-buffering"], "no")
        events = parse_sse(response.text)
        self.assertEqual(
            [name for name, _ in events],
            [
                "thread",
                "thinking",
                "tool_call",
                "tool_result",
                "thinking",
                "text",
                "done",
            ],
        )
        self.assertEqual(events[0][1], {"thread_id": "thread-1"})
        self.assertEqual(
            events[1][1], {"node": "identify", "text": "France is one country."}
        )
        self.assertEqual(
            events[2][1],
            {"id": "call-1", "name": "get_country", "args": {"name": "France"}},
        )
        self.assertEqual(
            events[3][1],
            {
                "id": "call-1",
                "name": "get_country",
                "output": {"found": True, "name": "France"},
            },
        )
        self.assertEqual(events[4][1], {"node": "answer", "text": "Use the lookup."})
        self.assertEqual(events[5][1], {"text": "Paris is the capital."})
        self.assertEqual(events[6][1], {"thread_id": "thread-1", "status": "complete"})
        self.assertNotIn("internal", response.text)
        self.assertNotIn("ambiguous", response.text)

        graph_input, config, kwargs = scripted.inputs[0]
        self.assertEqual(graph_input["messages"][0].content, "capital of France")
        self.assertNotIsInstance(graph_input, Command)
        self.assertEqual(config["configurable"]["thread_id"], "thread-1")
        self.assertEqual(kwargs["stream_mode"], ["messages", "updates", "tools"])
        self.assertEqual(kwargs["version"], "v2")

    def test_interrupt_then_resume(self):
        scripted = ScriptedGraph(
            [
                [
                    message_part(
                        "identify",
                        [{"type": "reasoning", "reasoning": "The name is shared."}],
                    ),
                    {
                        "type": "tools",
                        "ns": (),
                        "data": {
                            "event": "tool-error",
                            "tool_call_id": "call-2",
                            "message": "lookup failed",
                        },
                    },
                    {
                        "type": "updates",
                        "ns": (),
                        "data": {
                            "__interrupt__": (
                                Interrupt(
                                    value="Which country do you mean?",
                                    id="int-1",
                                ),
                            )
                        },
                    },
                ],
                [
                    message_part(
                        "answer",
                        [{"type": "text", "text": "Tbilisi is the capital."}],
                    )
                ],
            ]
        )
        app_module.graph = scripted
        with TestClient(app_module.app) as client:
            first = client.post("/chat", json={"message": "capital of Georgia"})
            events = parse_sse(first.text)
            thread_id = events[0][1]["thread_id"]
            self.assertEqual(
                [name for name, _ in events],
                ["thread", "thinking", "tool_error", "interrupt", "done"],
            )
            self.assertEqual(
                events[2][1],
                {"id": "call-2", "name": "", "message": "lookup failed"},
            )
            self.assertEqual(
                events[3][1],
                {"thread_id": thread_id, "question": "Which country do you mean?"},
            )
            self.assertEqual(
                events[4][1], {"thread_id": thread_id, "status": "needs_input"}
            )

            second = client.post(
                "/chat",
                json={"message": "Georgia the country", "thread_id": thread_id},
            )
        resumed = parse_sse(second.text)
        self.assertEqual([name for name, _ in resumed], ["thread", "text", "done"])
        self.assertEqual(resumed[1][1], {"text": "Tbilisi is the capital."})
        self.assertEqual(
            resumed[2][1], {"thread_id": thread_id, "status": "complete"}
        )
        self.assertIsInstance(scripted.inputs[1][0], Command)
        self.assertEqual(scripted.inputs[1][0].resume, "Georgia the country")

    def test_stream_error_ends_the_response(self):
        class FailingGraph(ScriptedGraph):
            async def astream(self, graph_input, config, **kwargs):
                raise RuntimeError("model unavailable")
                yield  # pragma: no cover

        app_module.graph = FailingGraph([])
        with TestClient(app_module.app) as client:
            response = client.post("/chat", json={"message": "capital of France"})
        events = parse_sse(response.text)
        self.assertEqual([name for name, _ in events], ["thread", "error"])
        self.assertEqual(events[1][1], {"message": "model unavailable"})

    def test_intent_update_streams_its_reply(self):
        reply = "I look up countries and can share the capital and population."
        events = app_module.map_part(
            {
                "type": "updates",
                "ns": (),
                "data": {"intent": {"answer": reply}},
            },
            "thread-1",
            {},
        )
        self.assertEqual(events, [("text", {"text": reply})])


class IntentDecisionTests(unittest.TestCase):
    def test_country_continues_to_lookup(self):
        command = apply_intent(IntentDecision(kind="country", reply="Paris"))
        self.assertEqual(command.goto, "identify")
        self.assertIsNone(command.update)

    def test_social_and_refuse_end_with_the_reply(self):
        cases = (
            ("social", "Hi. I look up countries."),
            ("refuse", "I can't help with code. I look up countries."),
        )
        for kind, reply in cases:
            with self.subTest(kind=kind):
                command = apply_intent(IntentDecision(kind=kind, reply=f"  {reply}  "))
                self.assertEqual(command.goto, END)
                self.assertEqual(command.update["answer"], reply)
                self.assertEqual(command.update["clarification"], "")
                self.assertEqual(command.update["messages"][0].content, reply)


if __name__ == "__main__":
    unittest.main()
