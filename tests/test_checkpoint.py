import asyncio
import unittest

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph


async def keep(state: MessagesState) -> dict:
    return {}


def compile_graph(saver):
    graph = StateGraph(MessagesState)
    graph.add_node("keep", keep)
    graph.add_edge(START, "keep")
    graph.add_edge("keep", END)
    return graph.compile(checkpointer=saver)


async def round_trip() -> None:
    config = {"configurable": {"thread_id": "thread-1"}}
    saver = InMemorySaver()
    graph = compile_graph(saver)
    await graph.ainvoke(
        {"messages": [HumanMessage(content="hello")]},
        config,
    )
    snapshot = await graph.aget_state(config)

    messages = snapshot.values["messages"]
    assert len(messages) == 1
    assert messages[0].content == "hello"


class CheckpointTests(unittest.TestCase):
    def test_thread_stays_on_the_in_memory_checkpointer(self):
        asyncio.run(round_trip())


if __name__ == "__main__":
    unittest.main()
