import json
import os
from functools import lru_cache
from typing import Literal

from langchain.messages import HumanMessage, SystemMessage
from langchain_core.messages import AIMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from .prompt import (
    ANSWER_PROMPT,
    CLARIFICATION_FALLBACK,
    IDENTIFY_PROMPT,
    INTENT_PROMPT,
    ROUTE_PROMPT,
)
from .tools import get_country


class AgentState(MessagesState):
    answer: str
    clarification: str


class RouteDecision(BaseModel):
    ambiguous: bool = Field(description="Whether the user must choose between countries.")
    question: str = Field(description="The choice question, or empty.")


class IntentDecision(BaseModel):
    kind: Literal["country", "social", "refuse"] = Field(
        description=(
            "country for a country question, social for a greeting or a question "
            "about the assistant, refuse for anything else."
        )
    )
    reply: str = Field(
        description="The reply when kind is social or refuse. Empty when kind is country."
    )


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


@lru_cache(maxsize=2)
def model(*, reasoning: bool = False) -> ChatOpenAI:
    name = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    if reasoning:
        return ChatOpenAI(
            model=name,
            streaming=True,
            reasoning={"effort": "low", "summary": "auto"},
        )
    return ChatOpenAI(model=name, streaming=True)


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


def apply_intent(decision: IntentDecision) -> Command[Literal["identify", "__end__"]]:
    if decision.kind == "country":
        return Command(goto="identify")
    text = decision.reply.strip()
    return Command(
        update={
            "messages": [AIMessage(content=text)],
            "answer": text,
            "clarification": "",
        },
        goto=END,
    )


async def intent(state: AgentState) -> Command[Literal["identify", "__end__"]]:
    decision = await (
        model()
        .with_structured_output(IntentDecision)
        .ainvoke(
            [
                SystemMessage(content=INTENT_PROMPT),
                *state["messages"],
            ]
        )
    )
    return apply_intent(decision)


async def identify(state: AgentState) -> dict:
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
    response = await (
        model(reasoning=True)
        .bind_tools([get_country], tool_choice="any")
        .ainvoke(
            [
                SystemMessage(content=IDENTIFY_PROMPT.format(situation=situation)),
                *state["messages"],
            ]
        )
    )
    return {"messages": [response]}


async def route(state: AgentState) -> Command[Literal["clarify", "answer"]]:
    missing = [item for item in latest_lookups(state["messages"]) if not item.get("found")]
    if not missing:
        return Command(update={"clarification": ""}, goto="answer")

    decision = await (
        model()
        .with_structured_output(RouteDecision)
        .ainvoke(
            [
                SystemMessage(content=ROUTE_PROMPT),
                HumanMessage(content=json.dumps(missing)),
            ]
        )
    )
    if decision.ambiguous:
        question = decision.question.strip() or CLARIFICATION_FALLBACK
        return Command(update={"clarification": question}, goto="clarify")
    return Command(update={"clarification": ""}, goto="answer")


def clarify(state: AgentState) -> dict:
    reply = interrupt(state["clarification"])
    return {"messages": [HumanMessage(content=str(reply))]}


async def answer(state: AgentState) -> dict:
    response = await model(reasoning=True).ainvoke(
        [SystemMessage(content=ANSWER_PROMPT), *state["messages"]]
    )
    return {"messages": [response], "answer": message_text(response)}


def build_graph(checkpointer: BaseCheckpointSaver):
    graph = StateGraph(AgentState)
    graph.add_node("intent", intent)
    graph.add_node("identify", identify)
    graph.add_node("tools", ToolNode([get_country]))
    graph.add_node("route", route)
    graph.add_node("clarify", clarify)
    graph.add_node("answer", answer)
    graph.add_edge(START, "intent")
    graph.add_conditional_edges(
        "identify",
        tools_condition,
        {"tools": "tools", "__end__": "route"},
    )
    graph.add_edge("tools", "route")
    graph.add_edge("clarify", "identify")
    graph.add_edge("answer", END)
    return graph.compile(checkpointer=checkpointer)
