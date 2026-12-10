import asyncio
import tempfile
import unittest
from pathlib import Path

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, MessagesState, StateGraph


async def keep(state: MessagesState) -> dict:
    return {}


def compile_graph(saver):
    graph = StateGraph(MessagesState)
    graph.add_node("keep", keep)
    graph.add_edge(START, "keep")
    graph.add_edge("keep", END)
    return graph.compile(checkpointer=saver)


async def round_trip(path: str) -> None:
    config = {"configurable": {"thread_id": "thread-1"}}
    async with AsyncSqliteSaver.from_conn_string(path) as saver:
        graph = compile_graph(saver)
        await graph.ainvoke(
            {"messages": [HumanMessage(content="hello")]},
            config,
        )

    async with AsyncSqliteSaver.from_conn_string(path) as saver:
        graph = compile_graph(saver)
        snapshot = await graph.aget_state(config)

    messages = snapshot.values["messages"]
    assert len(messages) == 1
    assert messages[0].content == "hello"


class CheckpointTests(unittest.TestCase):
    def test_thread_survives_a_new_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "checkpoints.sqlite")
            asyncio.run(round_trip(path))


if __name__ == "__main__":
    unittest.main()
