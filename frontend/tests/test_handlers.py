from types import SimpleNamespace

import gradio as gr
import pytest

import app
from api import client
from api.client import BackendUnavailable, ConversationNotFound
from api.models import ChatReply, Finding, Source, Thread, ThreadSummary, Turn
from contracts import messages
from handlers import chat, conversations

UPDATED = "2026-11-01T10:00:24Z"


class FakeClient:
    """Stands in for AgriVibeClient: canned replies, optional errors, and a record of each call."""

    def __init__(self, reply=None, error=None, threads=(), thread=None):
        self.reply, self.error, self.threads, self.thread, self.calls = reply, error, list(threads), thread, []

    def is_up(self):
        return self.error is None

    def chat(self, message, thread_id=None, *, bearer_token=None):
        self.calls.append(("chat", message, thread_id))
        if self.error:
            raise self.error
        return self.reply

    def list_threads(self, *, bearer_token=None):
        return self.threads

    def get_thread(self, thread_id, *, bearer_token=None):
        self.calls.append(("get_thread", thread_id))
        if self.thread is None:
            raise ConversationNotFound("That conversation no longer exists. Start a new one.")
        return self.thread

    def delete_thread(self, thread_id, *, bearer_token=None):
        self.calls.append(("delete_thread", thread_id))

    def feedback(self, trace_id, positive, *, bearer_token=None):
        self.calls.append(("feedback", trace_id, positive))


TURN = Turn(
    message="Should I spray?",
    answer="Wait. Heavy rain is expected. [cg-06-fertiliser-3]",
    tools_called=["list_fields", "save_requirements", "ask_weather_agent", "ask_farm_context_agent",
                  "ask_knowledge_agent", "ask_advisory_agent"],
    requirements={"field_id": "SL-PADDY-SAT-FAIL", "crop": "paddy", "problem": "spraying", "timeframe": "this week"},
    findings={
        "weather": Finding(summary="**46 mm** forecast.", data={"rainfall_forecast_next_48_hours_mm": 46.0, "heavy_rain_expected": True}),
        "farm_context": Finding(summary="Satellite data timed out.", data={}),
        "knowledge": Finding(
            summary="Do not spray before rain. [cg-06-fertiliser-3]",
            data={"found": True, "citations": ["cg-06-fertiliser-3"]},
            sources=[Source(id="cg-06-fertiliser-3", source="CG-06.pdf", page=3, text="Avoid spraying…", rerank_score=0.991)],
        ),
    },
    seconds=44.9,
)
REPLY = ChatReply(**TURN.model_dump(), thread_id="thread-1")
SUMMARY = ThreadSummary(thread_id="thread-1", title="Should I spray?", updated_at=UPDATED, turns=1)
FOLLOW_UP = Turn(message="Thanks", answer="You're welcome.", tools_called=[], seconds=2.0)
THREAD = Thread(**SUMMARY.model_dump(), history=[TURN, FOLLOW_UP])


def opening(url_thread_id=None):
    """A stand-in for the gr.Request of a page opened at /?thread=<id>."""
    return SimpleNamespace(query_params={"thread": url_thread_id} if url_thread_id else {})


def text(messages):
    """All the text in a list of chat messages, titles included, for simple `in` checks."""
    return "\n".join(m["content"] + " " + " ".join(str(v) for v in m.get("metadata", {}).values()) for m in messages)


@pytest.fixture
def fake(monkeypatch):
    def use(**kwargs):
        fake_client = FakeClient(**kwargs)
        monkeypatch.setattr(client, "agrivibe", fake_client)  # handlers look it up when they run
        return fake_client
    return use


def test_asking_shows_the_question_and_a_pending_thought_at_once():
    box, messages, question = chat.ask("  Should I spray?  ", [])

    assert box == "" and question == "Should I spray?"
    assert messages[0] == {"role": "user", "content": "Should I spray?"}
    assert messages[1]["metadata"]["status"] == "pending"


def test_an_empty_question_is_refused():
    with pytest.raises(gr.Error):
        chat.ask("   ", [])


def test_a_suggestion_is_asked_as_if_typed():
    _, messages, question = chat.suggest([], gr.SelectData(None, {"index": 0, "value": {"text": "Is it raining?"}}))
    assert question == "Is it raining?" and messages[0]["content"] == "Is it raining?"


def test_answer_fills_the_chat_the_header_and_the_sidebar(fake, caplog):
    client = fake(reply=REPLY, threads=[SUMMARY])

    messages, thread_id, turns, header, threads = chat.answer("Should I spray?", None, [])

    assert client.calls == [("chat", "Should I spray?", None)]  # no farmer id is ever sent
    assert thread_id == "thread-1" and turns == [REPLY]
    assert messages[0] == {"role": "user", "content": "Should I spray?"}
    assert any(m["content"] == "Wait. Heavy rain is expected. [1]" for m in messages)  # the citation became [1]
    assert "Used 1 source" in text(messages)
    assert "Should I spray?" in header and "SL-PADDY-SAT-FAIL" in header
    assert threads.value == "thread-1" and threads.choices[0] == ("Should I spray?", "thread-1")
    assert '"farmer_id": "frm_7f3a9c2e"' in caplog.text
    assert '"specialists": {"weather": "ok", "farm_context": "no_data", "knowledge": "ok"}' in caplog.text


def test_a_backend_failure_is_shown_in_the_chat_not_a_crash(fake):
    fake(error=BackendUnavailable("AgriVibe took too long to answer."))

    messages, thread_id, turns, *_ = chat.answer("Should I spray again?", "thread-1", [TURN])

    assert "took too long" in messages[-1]["content"] and messages[-2]["content"] == "Should I spray again?"
    assert messages[0]["content"] == "Should I spray?"  # earlier turns stay
    assert thread_id == "thread-1" and turns == [TURN]  # the conversation is kept, so the farmer can try again


def test_a_deleted_conversation_starts_fresh(fake):
    fake(error=ConversationNotFound("That conversation no longer exists. Start a new one."))

    messages, thread_id, turns, *_ = chat.answer("Hi", "deleted-thread", [TURN])

    assert "no longer exists" in messages[-1]["content"]
    assert thread_id is None and turns == []


def test_opening_a_conversation_restores_it(fake):
    fake(thread=THREAD, threads=[SUMMARY])

    messages, thread_id, turns, header, _ = conversations.open_thread("thread-1")

    assert [m["content"] for m in messages if m["role"] == "user"] == ["Should I spray?", "Thanks"]
    assert messages[-1]["content"] == "You're welcome."
    assert thread_id == "thread-1" and turns == [TURN, FOLLOW_UP]
    assert "SL-PADDY-SAT-FAIL" in header  # the last field saved, even though the last turn saved none


def test_the_url_reopens_its_conversation(fake):
    fake(thread=THREAD, threads=[SUMMARY])

    alert, _, thread_id, turns, header, threads, *_ = conversations.on_load(opening("thread-1"))

    assert alert.visible is False and thread_id == "thread-1" and len(turns) == 2
    assert "Backend online" in header and threads.value == "thread-1"


def test_a_url_conversation_that_is_gone_starts_fresh(fake):
    fake(thread=None, threads=[])

    _, messages, thread_id, turns, *_ = conversations.on_load(opening("deleted-thread"))

    assert messages == [] and thread_id is None and turns == []


def test_a_plain_url_opens_a_new_conversation(fake):
    fake(threads=[SUMMARY])

    _, messages, thread_id, turns, *_ = conversations.on_load(opening())

    assert messages == [] and thread_id is None and turns == []


def test_an_offline_backend_shows_the_alert_and_keeps_the_url_conversation(fake):
    fake(error=BackendUnavailable("down"))

    alert, _, thread_id, _, header, _, *_ = conversations.on_load(opening("thread-1"))

    assert alert.visible is True and "Backend offline" in header
    assert thread_id == "thread-1"  # the URL keeps it, so a reload reopens it once the backend is back


def test_deleting_clears_the_conversation(fake):
    client = fake(threads=[])

    messages, thread_id, turns, *_ = conversations.delete_thread("thread-1")

    assert ("delete_thread", "thread-1") in client.calls
    assert messages == [] and thread_id is None and turns == []


def test_cancelling_the_delete_does_nothing(fake):
    client = fake()
    conversations.delete_thread(None)  # the browser's confirm returned null
    assert client.calls == []


def test_the_chat_sanitises_html_from_the_backend():
    # The presenters emit Markdown only and rely on this for agent and document text.
    assert app.chat.sanitize_html is True


def test_lesson2_answer_refreshes_the_sidebar_thread_list(fake, monkeypatch):
    monkeypatch.setattr(conversations.settings, "BACKEND_MODE", "lesson2")
    fake(reply=REPLY, threads=[SUMMARY])

    messages, thread_id, turns, _, threads = chat.answer("Should I spray?", None, [])

    assert messages and thread_id == "thread-1" and turns == [REPLY]
    assert threads.value == "thread-1" and threads.choices[0] == ("Should I spray?", "thread-1")


def test_failed_delete_keeps_the_conversation_in_the_sidebar(fake, monkeypatch):
    warnings = []
    monkeypatch.setattr(gr, "Warning", lambda msg, *a, **k: warnings.append(msg))
    fake_client = fake(threads=[SUMMARY])

    def fail_delete(thread_id):
        raise BackendUnavailable("Backend error")

    fake_client.delete_thread = fail_delete
    result = conversations.delete_thread("thread-1")

    assert warnings == ["Backend error"]
    assert all(item == gr.skip() for item in result)


def test_deleting_an_inactive_conversation_keeps_the_active_chat(fake, monkeypatch):
    monkeypatch.setattr(gr, "Info", lambda *a, **k: None)
    fake_client = fake(threads=[SUMMARY])

    messages, thread_id, turns, header, threads = conversations.delete_thread("thread-2", active_thread_id="thread-1")

    assert ("delete_thread", "thread-2") in fake_client.calls
    assert messages == gr.skip() and thread_id == gr.skip() and turns == gr.skip() and header == gr.skip()
    assert threads.value == "thread-1" and threads.choices == [("Should I spray?", "thread-1")]


def test_new_chat_clears_active_thread_and_keeps_sidebar_list(fake):
    fake(threads=[SUMMARY])

    messages, thread_id, turns, header, threads = conversations.fresh()

    assert messages == [] and thread_id is None and turns == []
    assert "New conversation" in header
    assert threads.value is None and threads.choices == [("Should I spray?", "thread-1")]


def test_continuing_a_selected_conversation_sends_its_thread_id(fake):
    fake_client = fake(reply=REPLY, threads=[SUMMARY])

    chat.answer("Follow-up question", "thread-1", [TURN])

    assert fake_client.calls == [("chat", "Follow-up question", "thread-1")]


def test_sidebar_elements_are_in_expected_order():
    sidebar = next(c for c in app.demo.children if isinstance(c, gr.Sidebar))

    def flatten(node):
        for child in getattr(node, "children", []):
            if isinstance(child, gr.Column):
                yield from flatten(child)
            else:
                yield child

    items = list(flatten(sidebar))
    assert len(items) == 6
    assert items[0].value == "### AgriVibe"
    assert items[1].value == (
        "Your conversations and saved farm details (field, variety, sowing date) are remembered across restarts. "
        "Ask 'What do you remember about me?' or say 'Forget everything about me.'"
    )
    assert items[2].value == "New chat"
    assert items[3].label == "Conversations"
    assert items[4].value == "Delete conversation"
    assert "app-farmer" in items[5].elem_classes


# 👍/👎 (Lesson 3)


def like(index, liked=True):
    return SimpleNamespace(index=index, liked=liked)


def test_a_thumbs_up_on_an_answer_is_sent_for_that_turns_trace(fake, monkeypatch):
    monkeypatch.setattr(gr, "Info", lambda *a, **k: None)
    fake_client = fake()
    turns = [TURN.model_copy(update={"trace_id": "t-1"}), FOLLOW_UP.model_copy(update={"trace_id": "t-2"})]
    shown = messages.chat_messages(turns)
    answers = [i for i, m in enumerate(shown) if m["role"] == "assistant" and not m.get("metadata")]

    chat.feedback(turns, like(answers[-1], liked=False))

    assert fake_client.calls == [("feedback", "t-2", False)]


def test_feedback_on_a_thought_or_an_untraced_reply_sends_nothing(fake):
    fake_client = fake()
    turns = [TURN]  # no trace_id: the backend runs without Langfuse

    chat.feedback(turns, like(1))
    chat.feedback(turns, like(0))

    assert fake_client.calls == []
