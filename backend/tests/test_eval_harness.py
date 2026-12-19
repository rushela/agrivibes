"""Tests for evals.harness and evals.run_evals setup/multi-turn support."""

import asyncio
from types import SimpleNamespace

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from agrivibe.agents.advisory import build_advisory_agent
from agrivibe.agents.farm_context import build_farm_context_agent
from agrivibe.agents.fieldoracle import build_fieldoracle_agent
from agrivibe.agents.orchestrator import build_orchestrator
from agrivibe.agents.weather import build_weather_agent
from agrivibe.core.language import LanguageLayer
from agrivibe.service.chatting import ChatService
from evals.harness import Item, load_items
from evals.run_evals import Runner
from tests.fakes import FakeVectorStore, ScriptedChatModel, load_fake_fieldsat


def test_load_items_defaults_setup_to_empty():
    items = load_items("smoke")
    assert items
    assert all(item.setup == [] for item in items)


def test_runner_runs_setup_turns_before_graded_input():
    orchestrator_model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[{"name": "save_farm_facts", "args": {"variety": "Bg 300"}, "id": "c1"}],
            ),
            AIMessage(content="Saved Bg 300."),
            AIMessage(
                content="",
                tool_calls=[{"name": "show_my_memory", "args": {}, "id": "c2"}],
            ),
            AIMessage(content="I remember Bg 300."),
        ]
    )
    translator_model = ScriptedChatModel(replies=[])
    fieldsat = asyncio.run(load_fake_fieldsat())
    store = InMemoryStore()
    orch = build_orchestrator(
        orchestrator_model,
        fieldsat,
        build_weather_agent(ScriptedChatModel(replies=[]), fieldsat),
        build_farm_context_agent(ScriptedChatModel(replies=[]), fieldsat),
        build_fieldoracle_agent(ScriptedChatModel(replies=[]), FakeVectorStore()),
        build_advisory_agent(ScriptedChatModel(replies=[])),
        checkpointer=InMemorySaver(),
        store=store,
    )
    service = ChatService(orch, store=store, language_layer=LanguageLayer(translator_model))
    runner = Runner(service, judge=None, settings=SimpleNamespace(langfuse_public_key=None))  # type: ignore[arg-type]

    item = Item(
        id="mem-reuse",
        setup=["My rice variety is Bg 300."],
        input="What do you remember about me?",
        trajectory=["show_my_memory"],
        rubric="Mentions Bg 300.",
    )
    output = asyncio.run(runner.answer(item, tag="test"))
    assert "Bg 300" in output["answer"]
    assert output["tools"] == ["show_my_memory"]
