"""Thread index and thread deletion: DELETE /memory and forget_my_memory remove a farmer's conversations too."""

import asyncio
import os
import uuid

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import empty_checkpoint

from agrivibe.db.postgres import postgres_persistence
from agrivibe.dependencies import get_memory_store, get_settings
from agrivibe.main import app
from tests.test_chat import calls, chat, use_orchestrator


def thread_ids(agent, user_id):
    return {item.key for item in asyncio.run(agent.store.asearch(("threads", user_id)))}


def has_checkpoint(agent, thread_id):
    return asyncio.run(agent.checkpointer.aget_tuple({"configurable": {"thread_id": thread_id}})) is not None


def two_farmers(client, vector_store, replies):
    """farmer-101 chats in two threads, farmer-102 in one. Each has a saved fact."""
    agent, _ = use_orchestrator(vector_store, orchestrator=replies)
    threads = {
        ("farmer-101", "a"): chat(client, "Hi", user_id="farmer-101")["thread_id"],
        ("farmer-101", "b"): chat(client, "Hi again", user_id="farmer-101")["thread_id"],
        ("farmer-102", "a"): chat(client, "Hi", user_id="farmer-102")["thread_id"],
    }
    for user in ("farmer-101", "farmer-102"):
        asyncio.run(agent.store.aput(("farmers", user), "farm", {"variety": "Bg 300"}))
    return agent, threads


def test_a_chat_turn_indexes_the_thread_for_that_user_only(client, vector_store):
    agent, threads = two_farmers(client, vector_store, [AIMessage(content="Hello.")] * 3)

    assert thread_ids(agent, "farmer-101") == {threads["farmer-101", "a"], threads["farmer-101", "b"]}
    assert thread_ids(agent, "farmer-102") == {threads["farmer-102", "a"]}


def test_delete_removes_the_farmers_facts_index_and_threads_only(client, vector_store):
    agent, threads = two_farmers(client, vector_store, [AIMessage(content="Hello.")] * 3)
    app.dependency_overrides[get_memory_store] = lambda: agent.store
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(update={"admin_api_key": None})
    app.state.checkpointer = agent.checkpointer
    try:
        response = client.delete("/memory/farmer-101")
    finally:
        del app.state.checkpointer

    assert response.status_code == 204
    assert agent.store.get(("farmers", "farmer-101"), "farm") is None
    assert thread_ids(agent, "farmer-101") == set()
    assert not has_checkpoint(agent, threads["farmer-101", "a"])
    assert not has_checkpoint(agent, threads["farmer-101", "b"])
    assert agent.store.get(("farmers", "farmer-102"), "farm") is not None
    assert thread_ids(agent, "farmer-102") == {threads["farmer-102", "a"]}
    assert has_checkpoint(agent, threads["farmer-102", "a"])


def test_forget_my_memory_keeps_the_current_thread(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[AIMessage(content="Hello."), calls(("forget_my_memory", {})), AIMessage(content="Forgotten.")],
    )
    first = chat(client, "Hi", user_id="farmer-101")["thread_id"]
    asyncio.run(agent.store.aput(("farmers", "farmer-101"), "farm", {"variety": "Bg 300"}))

    current = chat(client, "Forget everything about me", user_id="farmer-101")["thread_id"]

    assert agent.store.get(("farmers", "farmer-101"), "farm") is None
    assert thread_ids(agent, "farmer-101") == {current}
    assert has_checkpoint(agent, current)
    assert not has_checkpoint(agent, first)


@pytest.mark.postgres
@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL is not set")
def test_a_checkpoint_survives_a_restart():
    url = os.environ["TEST_DATABASE_URL"]
    config = {"configurable": {"thread_id": f"test-{uuid.uuid4()}", "checkpoint_ns": ""}}
    checkpoint = empty_checkpoint()

    async def write():
        async with postgres_persistence(url) as (_, saver):
            await saver.aput(config, checkpoint, {"source": "input", "step": 0}, {})

    async def read_after_restart():
        async with postgres_persistence(url) as (_, saver):  # a new pool and a new saver: the restart
            found = await saver.aget_tuple(config)
            await saver.adelete_thread(config["configurable"]["thread_id"])
            return found

    asyncio.run(write())
    found = asyncio.run(read_after_restart())

    assert found is not None
    assert found.checkpoint["id"] == checkpoint["id"]
