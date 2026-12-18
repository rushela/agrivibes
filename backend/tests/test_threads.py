"""Thread index and thread deletion: DELETE /memory and forget_my_memory remove a farmer's conversations too."""

import asyncio
import os
import uuid

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import empty_checkpoint

from agrivibe.core.auth import AuthenticatedUser
from agrivibe.db.postgres import postgres_persistence
from agrivibe.dependencies import get_current_user, get_memory_store, get_settings
from agrivibe.main import app
from agrivibe.service.threads import delete_thread, record_thread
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
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(sub="farmer-101")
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


def mount_persistence(agent, user_id="farmer-101"):
    """Wires the test orchestrator's store, checkpointer and authenticated farmer into FastAPI."""
    app.dependency_overrides[get_memory_store] = lambda: agent.store
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(sub=user_id)
    app.state.checkpointer = agent.checkpointer


def unmount_persistence():
    app.dependency_overrides.pop(get_current_user, None)
    if hasattr(app.state, "checkpointer"):
        del app.state.checkpointer


def test_list_threads_returns_empty_for_new_farmer(client, vector_store):
    agent, _ = use_orchestrator(vector_store)
    mount_persistence(agent, user_id="farmer-empty")
    try:
        response = client.get("/threads")
    finally:
        unmount_persistence()

    assert response.status_code == 200
    assert response.json() == []


def test_list_threads_isolates_farmers_and_sorts_newest_first(client, vector_store):
    agent, threads = two_farmers(client, vector_store, [AIMessage(content="Hello.")] * 3)
    # Give thread "a" an older updated_at and thread "b" a newer one so ordering is deterministic.
    asyncio.run(agent.store.aput(
        ("threads", "farmer-101"), threads["farmer-101", "a"],
        {"thread_id": threads["farmer-101", "a"], "title": "Older chat",
         "created_at": "2026-10-01T10:00:00+00:00", "updated_at": "2026-10-01T10:00:00+00:00", "turns": 1},
    ))
    asyncio.run(agent.store.aput(
        ("threads", "farmer-101"), threads["farmer-101", "b"],
        {"thread_id": threads["farmer-101", "b"], "title": "Newer chat",
         "created_at": "2026-10-02T10:00:00+00:00", "updated_at": "2026-10-02T10:00:00+00:00", "turns": 2},
    ))
    mount_persistence(agent, user_id="farmer-101")
    try:
        r101 = client.get("/threads")
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(sub="farmer-102")
        r102 = client.get("/threads")
    finally:
        unmount_persistence()

    assert r101.status_code == 200
    assert [t["thread_id"] for t in r101.json()] == [threads["farmer-101", "b"], threads["farmer-101", "a"]]
    assert [t["title"] for t in r101.json()] == ["Newer chat", "Older chat"]
    assert [t["thread_id"] for t in r102.json()] == [threads["farmer-102", "a"]]


def test_list_threads_handles_legacy_empty_metadata(client, vector_store):
    agent, _ = use_orchestrator(vector_store)
    asyncio.run(agent.store.aput(("threads", "farmer-101"), "legacy-12345678", {}))
    mount_persistence(agent, user_id="farmer-101")
    try:
        response = client.get("/threads")
    finally:
        unmount_persistence()

    assert response.status_code == 200
    [summary] = response.json()
    assert summary["thread_id"] == "legacy-12345678"
    assert summary["title"] == "Conversation legacy-1"
    assert summary["created_at"] and summary["updated_at"]


def test_continuing_a_chat_preserves_title_and_updates_timestamp(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[AIMessage(content="First reply."), AIMessage(content="Second reply.")],
    )
    first = chat(client, "I grow Bg 300 on my Minneriya field.", user_id="farmer-101")
    before = agent.store.get(("threads", "farmer-101"), first["thread_id"]).value

    chat(client, "When should I apply urea?", user_id="farmer-101", thread_id=first["thread_id"])
    after = agent.store.get(("threads", "farmer-101"), first["thread_id"]).value

    assert before["title"] == "I grow Bg 300 on my Minneriya field."
    assert after["title"] == before["title"]
    assert after["created_at"] == before["created_at"]
    assert after["updated_at"] >= before["updated_at"]
    assert after["turns"] == 2


def test_get_thread_restores_history_and_enforces_ownership(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[AIMessage(content="First reply."), AIMessage(content="Second reply.")],
    )
    first = chat(client, "Question one", user_id="farmer-101")
    chat(client, "Question two", user_id="farmer-101", thread_id=first["thread_id"])
    mount_persistence(agent, user_id="farmer-101")
    try:
        ok = client.get(f"/threads/{first['thread_id']}")
        missing = client.get("/threads/no-such-thread")
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(sub="farmer-102")
        wrong_user = client.get(f"/threads/{first['thread_id']}")
        forged_user_path = client.get(f"/threads/farmer-101/{first['thread_id']}")
    finally:
        unmount_persistence()

    assert ok.status_code == 200
    body = ok.json()
    assert body["thread_id"] == first["thread_id"]
    assert body["title"] == "Question one"
    assert [(t["message"], t["answer"]) for t in body["history"]] == [
        ("Question one", "First reply."),
        ("Question two", "Second reply."),
    ]
    assert wrong_user.status_code == 404
    assert forged_user_path.status_code == 403
    assert missing.status_code == 404


def test_delete_single_thread_preserves_other_threads_and_farmer_facts(client, vector_store):
    agent, threads = two_farmers(client, vector_store, [AIMessage(content="Hello.")] * 3)
    target = threads["farmer-101", "a"]
    kept = threads["farmer-101", "b"]
    other = threads["farmer-102", "a"]
    mount_persistence(agent, user_id="farmer-101")
    try:
        first_delete = client.delete(f"/threads/{target}")
        repeat_delete = client.delete(f"/threads/{target}")
        missing = client.delete("/threads/does-not-exist")
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(sub="farmer-102")
        cross_user = client.delete(f"/threads/{kept}")
        cross_user_path = client.delete(f"/threads/farmer-101/{kept}")
    finally:
        unmount_persistence()

    assert first_delete.status_code == 204
    assert repeat_delete.status_code == 404
    assert cross_user.status_code == 404
    assert cross_user_path.status_code == 403
    assert missing.status_code == 404
    # Target thread's index and checkpoint are gone.
    assert target not in thread_ids(agent, "farmer-101")
    assert not has_checkpoint(agent, target)
    # Other thread, other farmer, and saved farmer facts are untouched.
    assert thread_ids(agent, "farmer-101") == {kept}
    assert has_checkpoint(agent, kept)
    assert agent.store.get(("farmers", "farmer-101"), "farm").value == {"variety": "Bg 300"}
    assert thread_ids(agent, "farmer-102") == {other}
    assert has_checkpoint(agent, other)
    assert agent.store.get(("farmers", "farmer-102"), "farm").value == {"variety": "Bg 300"}


def test_delete_thread_does_not_remove_index_if_checkpointer_fails(vector_store):
    agent, _ = use_orchestrator(vector_store)
    asyncio.run(record_thread(agent.store, "farmer-101", "t-fail", "First question"))

    class BrokenCheckpointer:
        async def adelete_thread(self, thread_id: str) -> None:
            raise RuntimeError("db down")

    with pytest.raises(RuntimeError, match="db down"):
        asyncio.run(delete_thread(agent.store, BrokenCheckpointer(), "farmer-101", "t-fail"))

    assert agent.store.get(("threads", "farmer-101"), "t-fail") is not None


@pytest.mark.postgres
@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL is not set")
def test_individual_thread_deletion_in_postgres_preserves_other_thread_and_facts():
    url = os.environ["TEST_DATABASE_URL"]
    user_id = f"pg-farmer-{uuid.uuid4().hex[:8]}"
    t1, t2 = f"test-{uuid.uuid4()}", f"test-{uuid.uuid4()}"
    c1 = {"configurable": {"thread_id": t1, "checkpoint_ns": ""}}
    c2 = {"configurable": {"thread_id": t2, "checkpoint_ns": ""}}

    async def setup_and_delete():
        async with postgres_persistence(url) as (store, saver):
            await store.aput(("farmers", user_id), "farm", {"variety": "Bg 300"})
            await record_thread(store, user_id, t1, "First conversation")
            await record_thread(store, user_id, t2, "Second conversation")
            await saver.aput(c1, empty_checkpoint(), {"source": "input", "step": 0}, {})
            await saver.aput(c2, empty_checkpoint(), {"source": "input", "step": 0}, {})
            assert await delete_thread(store, saver, user_id, t1) is True

    async def verify_after_restart_and_cleanup():
        async with postgres_persistence(url) as (store, saver):
            t1_cp = await saver.aget_tuple(c1)
            t2_cp = await saver.aget_tuple(c2)
            t1_idx = await store.aget(("threads", user_id), t1)
            t2_idx = await store.aget(("threads", user_id), t2)
            facts = await store.aget(("farmers", user_id), "farm")
            # Clean up test records.
            await delete_thread(store, saver, user_id, t2)
            await store.adelete(("farmers", user_id), "farm")
            return t1_cp, t2_cp, t1_idx, t2_idx, facts

    asyncio.run(setup_and_delete())
    t1_cp, t2_cp, t1_idx, t2_idx, facts = asyncio.run(verify_after_restart_and_cleanup())

    assert t1_cp is None and t1_idx is None
    assert t2_cp is not None and t2_idx is not None
    assert facts is not None and facts.value == {"variety": "Bg 300"}
