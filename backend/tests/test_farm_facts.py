"""Case 4: long-term memory keeps only what the farmer said, replaces old values and tells the farmer."""

import asyncio

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from tests.test_chat import MINNERIYA, calls, chat, use_orchestrator

KALA_WEWA = "SL-PADDY-KALA-WEWA"
STATED = "I grow Bg 300 on my Minneriya field, sown on 10 October."


def saved(agent, user_id="farmer-101"):
    item = agent.store.get(("farmers", user_id), "farm")
    return item.value if item else None


def tool_reply(agent, body):
    messages = agent.get_state({"configurable": {"thread_id": body["thread_id"]}}).values["messages"]
    return next(m.text for m in messages if isinstance(m, ToolMessage) and m.name == "save_farm_facts")


def test_facts_the_farmer_stated_are_saved_exactly_and_announced(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("save_farm_facts", {"field_id": MINNERIYA, "variety": "Bg 300", "sowing_date": "10 October"})),
            AIMessage(content="Noted."),
        ],
    )

    body = chat(client, STATED, user_id="farmer-101")

    assert saved(agent) == {"field_id": MINNERIYA, "variety": "Bg 300", "sowing_date": "10 October"}
    assert body["answer"].startswith(f"Saved: field {MINNERIYA}. Saved: variety Bg 300. Saved: sowing date 10 October.")
    assert body["answer"].endswith("Noted.")


def test_a_guessed_variety_or_date_is_rejected(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("save_farm_facts", {"variety": "Bg 300", "sowing_date": "10 October 2026"})),
            AIMessage(content="Which variety do you grow?"),
        ],
    )

    body = chat(client, "Is my paddy stressed?", user_id="farmer-101")

    assert saved(agent) is None
    assert "Saved" not in body["answer"]
    reply = tool_reply(agent, body)
    assert "variety 'Bg 300'" in reply and "sowing date '10 October 2026'" in reply
    assert "Ask the farmer instead of guessing" in reply


def test_an_unregistered_or_unmentioned_field_is_rejected(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("save_farm_facts", {"field_id": KALA_WEWA})),  # registered, but the farmer never said it
            calls(("save_farm_facts", {"field_id": "SL-PADDY-NOWHERE"})),
            AIMessage(content="Which field?"),
        ],
    )

    chat(client, "Is my paddy stressed?", user_id="farmer-101")

    assert saved(agent) is None


def test_a_new_field_replaces_the_old_one_and_the_note_says_so(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[calls(("save_farm_facts", {"field_id": KALA_WEWA})), AIMessage(content="Understood.")],
    )
    asyncio.run(agent.store.aput(("farmers", "farmer-101"), "farm", {"field_id": MINNERIYA, "variety": "Bg 300"}))

    body = chat(client, "I sold the Minneriya field. I now rent one in Kala Wewa.", user_id="farmer-101")

    assert saved(agent) == {"field_id": KALA_WEWA}  # the variety belonged to the old field
    assert body["answer"] == (
        f"Updated: field {MINNERIYA} → {KALA_WEWA}. Cleared: variety Bg 300 (they belonged to the old field)."
        "\n\nUnderstood."
    )


def test_an_unchanged_fact_makes_no_note(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[calls(("save_farm_facts", {"variety": "Bg 300"})), AIMessage(content="Noted.")],
    )
    asyncio.run(agent.store.aput(("farmers", "farmer-101"), "farm", {"variety": "Bg 300"}))

    body = chat(client, "Still Bg 300 here.", user_id="farmer-101")

    assert body["answer"] == "Noted."


def test_the_record_is_isolated_per_user(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[calls(("save_farm_facts", {"variety": "Bg 300"})), AIMessage(content="Noted.")],
    )

    chat(client, "I grow Bg 300.", user_id="farmer-101")

    assert saved(agent, "farmer-101") == {"variety": "Bg 300"}
    assert saved(agent, "farmer-102") is None


def test_saved_facts_go_into_the_knowledge_brief(client, vector_store):
    agent, models = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("ask_knowledge_agent", {"question": "When is the first top dressing due?"})),
            AIMessage(content="Not covered."),
        ],
        knowledge=[calls(("CitedAnswer", {"found": False, "sentences": []}))],
    )
    asyncio.run(
        agent.store.aput(("farmers", "farmer-101"), "farm", {"variety": "Bg 300", "sowing_date": "10 October"})
    )

    chat(client, "When is the first top dressing due?", user_id="farmer-101")

    sent = models["knowledge"].received[0][-1].text
    assert sent.startswith(
        "Farmer-stated variety / sowing date (use these, not the farm records):\nVariety: Bg 300\n"
        "Sowing date: 10 October\n\n"
    )


def test_the_farmers_date_beats_the_farm_record_in_the_brief(client, vector_store):
    agent, models = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("ask_knowledge_agent", {"question": "The farm record says sown 2 October. When is top dressing?"})),
            AIMessage(content="Not covered."),
        ],
        knowledge=[calls(("CitedAnswer", {"found": False, "sentences": []}))],
    )
    asyncio.run(agent.store.aput(("farmers", "farmer-101"), "farm", {"sowing_date": "10 October"}))

    chat(client, "When is top dressing?", user_id="farmer-101")

    sent = models["knowledge"].received[0][-1].text
    assert "(use these, not the farm records)" in sent
    assert sent.index("Sowing date: 10 October") < sent.index("sown 2 October")


@pytest.mark.parametrize("message, field_id, saved_id", [
    ("my crop looks poor", "SL-PADDY-POOR", None),
    ("the poor field", "SL-PADDY-POOR", None),
    ("I use SL-PADDY-POOR", "SL-PADDY-POOR", "SL-PADDY-POOR"),
    ("Minneriya", MINNERIYA, MINNERIYA),
    ("my minneriya field", MINNERIYA, MINNERIYA),
    ("the Minneriyas", MINNERIYA, None),  # a part of a word is not the word
    ("I rent one in Kala Wewa", KALA_WEWA, KALA_WEWA),
])
def test_a_field_must_be_named_as_a_whole_word(client, vector_store, message, field_id, saved_id):
    agent, _ = use_orchestrator(
        vector_store, orchestrator=[calls(("save_farm_facts", {"field_id": field_id})), AIMessage(content="Ok.")]
    )

    chat(client, message, user_id="farmer-101")

    assert (saved(agent) or {}).get("field_id") == saved_id


def test_the_update_note_comes_first_on_the_advisory_path(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("save_farm_facts", {"field_id": KALA_WEWA})),
            calls(("save_requirements", {"field_id": KALA_WEWA, "crop": "paddy", "problem": "spray",
                                         "timeframe": "this week"})),
            calls(("ask_advisory_agent", {"decision": "Should the farmer spray this week?"})),
        ],
        advisory=[AIMessage(content="Wait. Heavy rain is expected.")],
    )
    asyncio.run(agent.store.aput(("farmers", "farmer-101"), "farm", {"field_id": MINNERIYA}))

    body = chat(client, "I now rent a field in Kala Wewa. Should I spray this week?", user_id="farmer-101")

    assert body["tools_called"][-1] == "ask_advisory_agent"
    assert body["answer"].startswith(f"Updated: field {MINNERIYA} → {KALA_WEWA}.")
    assert body["answer"].endswith("Wait. Heavy rain is expected.")


# One turn, several facts; and what a new field does to the old field's variety and date


def test_two_calls_in_one_turn_are_all_in_the_note(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("save_farm_facts", {"field_id": MINNERIYA})),
            calls(("save_farm_facts", {"variety": "Bg 300", "sowing_date": "10 October"})),
            AIMessage(content="Noted."),
        ],
    )

    body = chat(client, STATED, user_id="farmer-101")

    assert body["answer"] == (
        f"Saved: field {MINNERIYA}. Saved: variety Bg 300. Saved: sowing date 10 October.\n\nNoted."
    )
    assert saved(agent) == {"field_id": MINNERIYA, "variety": "Bg 300", "sowing_date": "10 October"}


def test_one_call_with_all_three_gives_the_same_note(client, vector_store):
    use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("save_farm_facts", {"field_id": MINNERIYA, "variety": "Bg 300", "sowing_date": "10 October"})),
            AIMessage(content="Noted."),
        ],
    )

    body = chat(client, STATED, user_id="farmer-101")

    assert body["answer"] == (
        f"Saved: field {MINNERIYA}. Saved: variety Bg 300. Saved: sowing date 10 October.\n\nNoted."
    )


def test_a_new_field_clears_the_old_fields_variety_and_date(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[calls(("save_farm_facts", {"field_id": KALA_WEWA})), AIMessage(content="Understood.")],
    )
    asyncio.run(agent.store.aput(
        ("farmers", "farmer-101"), "farm",
        {"field_id": MINNERIYA, "variety": "Bg 300", "sowing_date": "10 October"},
    ))

    body = chat(client, "I sold the Minneriya field. I now rent one in Kala Wewa.", user_id="farmer-101")

    assert saved(agent) == {"field_id": KALA_WEWA}
    assert body["answer"] == (
        f"Updated: field {MINNERIYA} → {KALA_WEWA}. "
        "Cleared: variety Bg 300, sowing date 10 October (they belonged to the old field).\n\nUnderstood."
    )


def test_a_new_field_with_a_new_date_keeps_the_date_and_clears_only_the_variety(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("save_farm_facts", {"field_id": KALA_WEWA, "sowing_date": "3 November"})),
            AIMessage(content="Understood."),
        ],
    )
    asyncio.run(agent.store.aput(
        ("farmers", "farmer-101"), "farm",
        {"field_id": MINNERIYA, "variety": "Bg 300", "sowing_date": "10 October"},
    ))

    body = chat(client, "I now rent one in Kala Wewa, sown on 3 November.", user_id="farmer-101")

    assert saved(agent) == {"field_id": KALA_WEWA, "sowing_date": "3 November"}
    assert "Updated: sowing date 10 October → 3 November." in body["answer"]
    assert "Cleared: variety Bg 300 (they belonged to the old field)." in body["answer"]
    assert "Cleared: variety Bg 300, sowing" not in body["answer"]


def test_a_first_save_clears_nothing(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[calls(("save_farm_facts", {"field_id": MINNERIYA})), AIMessage(content="Noted.")],
    )
    asyncio.run(agent.store.aput(("farmers", "farmer-101"), "farm", {"variety": "Bg 300"}))

    body = chat(client, "My field is Minneriya.", user_id="farmer-101")

    assert saved(agent) == {"variety": "Bg 300", "field_id": MINNERIYA}
    assert "Cleared" not in body["answer"]


def test_show_my_memory_when_nothing_saved(client, vector_store):
    use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("show_my_memory", {})),
            AIMessage(content="Nothing is saved about you yet."),
        ],
    )

    body = chat(client, "What do you remember about me?", user_id="farmer-empty")

    assert body["tools_called"] == ["show_my_memory"]
    assert "Nothing is saved" in body["answer"]


def test_forget_my_memory_without_store_returns_clean_message():
    from agrivibe.agents.orchestrator.memory import FarmerContext
    from agrivibe.agents.orchestrator.tools import make_forget_my_memory

    tool = make_forget_my_memory(None)
    runtime = type("R", (), {"store": None, "context": FarmerContext(user_id="farmer-101"), "config": {}})()
    result = asyncio.run(tool.coroutine(runtime=runtime))
    assert "Nothing is saved" in result


def test_save_farm_facts_handles_list_fields_failure():
    import pytest
    from langchain_core.messages import HumanMessage
    from langchain_core.tools import tool as lc_tool
    from langgraph.store.memory import InMemoryStore

    from agrivibe.agents.orchestrator.memory import FarmerContext
    from agrivibe.agents.orchestrator.tools import make_save_farm_facts

    @lc_tool
    async def broken_list_fields() -> str:
        """Broken list_fields tool."""
        raise RuntimeError("FieldSat unreachable")

    save_tool = make_save_farm_facts(broken_list_fields)
    store = InMemoryStore()
    state = {"messages": [HumanMessage(content="My field is Minneriya.")]}
    runtime = type(
        "R",
        (),
        {
            "store": store,
            "state": state,
            "context": FarmerContext(user_id="farmer-101"),
            "tool_call_id": "tc-1",
        },
    )()

    with pytest.raises(RuntimeError, match="FieldSat unreachable"):
        asyncio.run(save_tool.coroutine(field_id=MINNERIYA, runtime=runtime))
