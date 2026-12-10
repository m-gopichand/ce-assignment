import json
import os
import sys
import uuid
from typing import Literal

from langchain.messages import HumanMessage, SystemMessage
from langchain_core.messages import AIMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from prompt import (
    ANSWER_PROMPT,
    CLARIFICATION_FALLBACK,
    IDENTIFY_PROMPT,
    ROUTE_PROMPT,
)
from tools import get_country, load_env


class AgentState(MessagesState):
    answer: str
    clarification: str


class RouteDecision(BaseModel):
    ambiguous: bool = Field(description="Whether the user must choose between countries.")
    question: str = Field(description="The choice question, or empty.")


def message_text(message) -> str:
    content = message.content
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts).strip()
    return str(content).strip()


def model() -> ChatOpenAI:
    name = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    return ChatOpenAI(model=name)


def latest_lookups(messages: list) -> list[dict]:
    last_call = None
    for message in reversed(messages):
        if isinstance(message, AIMessage) and message.tool_calls:
            last_call = message
            break
    if last_call is None:
        return []

    results = {
        message.tool_call_id: message
        for message in messages
        if isinstance(message, ToolMessage)
    }
    lookups = []
    for call in last_call.tool_calls:
        requested = (call.get("args") or {}).get("name", "")
        payload = {"found": False, "name": requested}
        tool_message = results.get(call["id"])
        if tool_message is not None:
            try:
                parsed = json.loads(tool_message.content)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                payload = parsed
                payload.setdefault("name", requested)
        lookups.append(payload)
    return lookups


def identify(state: AgentState) -> dict:
    clarification = (state.get("clarification") or "").strip()
    if clarification:
        situation = (
            f"The user was asked {json.dumps(clarification)}. "
            "The latest message is their reply."
        )
    else:
        situation = (
            "The messages are the user's question. Nothing has been looked up yet."
        )
    response = model().bind_tools([get_country], tool_choice="any").invoke(
        [
            SystemMessage(content=IDENTIFY_PROMPT.format(situation=situation)),
            *state["messages"],
        ]
    )
    return {"messages": [response]}


def route(state: AgentState) -> Command[Literal["clarify", "answer"]]:
    missing = [item for item in latest_lookups(state["messages"]) if not item.get("found")]
    if not missing:
        return Command(update={"clarification": ""}, goto="answer")

    decision = model().with_structured_output(RouteDecision).invoke(
        [
            SystemMessage(content=ROUTE_PROMPT),
            HumanMessage(content=json.dumps(missing)),
        ]
    )
    if decision.ambiguous:
        question = decision.question.strip() or CLARIFICATION_FALLBACK
        return Command(update={"clarification": question}, goto="clarify")
    return Command(update={"clarification": ""}, goto="answer")


def clarify(state: AgentState) -> dict:
    reply = interrupt(state["clarification"])
    return {"messages": [HumanMessage(content=str(reply))]}


def answer(state: AgentState) -> dict:
    response = model().invoke(
        [SystemMessage(content=ANSWER_PROMPT), *state["messages"]]
    )
    return {"messages": [response], "answer": message_text(response)}


def build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("identify", identify)
    graph.add_node("tools", ToolNode([get_country]))
    graph.add_node("route", route)
    graph.add_node("clarify", clarify)
    graph.add_node("answer", answer)
    graph.add_edge(START, "identify")
    graph.add_conditional_edges(
        "identify",
        tools_condition,
        {"tools": "tools", "__end__": "route"},
    )
    graph.add_edge("tools", "route")
    graph.add_edge("clarify", "identify")
    graph.add_edge("answer", END)
    return graph.compile(checkpointer=InMemorySaver())


def run_question(graph, question: str) -> str:
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    result = graph.invoke(
        {
            "messages": [HumanMessage(content=question)],
            "answer": "",
            "clarification": "",
        },
        config,
    )
    while result.get("__interrupt__"):
        prompt = result["__interrupt__"][0].value
        print(prompt)
        try:
            reply = input("> ").strip()
        except EOFError:
            print()
            return ""
        result = graph.invoke(Command(resume=reply), config)
    print(result["answer"])
    return result["answer"]


def main() -> None:
    load_env()
    question = " ".join(sys.argv[1:]).strip()
    if not question:
        question = input("Question: ").strip()
    if not question:
        return
    run_question(build_graph(), question)


if __name__ == "__main__":
    main()
