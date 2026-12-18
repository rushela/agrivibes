"""Asking and answering: the two events behind every question.

`ask` shows the question at once, with a pending thought, without the queue. Its `.success`
then runs `answer`, which waits for the backend (up to two minutes) and fills the page.
"""

import json
import logging

import gradio as gr

import settings
from api import client
from api.client import AuthenticationRequired, BackendUnavailable, ConversationNotFound
from api.models import Turn
from contracts import messages
from handlers.conversations import header_for, invalidate_session, require_token, thread_list

# One JSON line per chat turn, so a turn can be found and read in the terminal.
logger = logging.getLogger("agrivibe.ui")
logger.setLevel(logging.INFO)


def log_turn(farmer_id: str | None = None, **fields) -> None:
    """Writes one chat turn to the log as a single JSON line."""
    resolved_id = farmer_id if farmer_id is not None else settings.FARMER_ID
    logger.info(json.dumps({"event": "chat_turn", "farmer_id": resolved_id, **fields}))


def ask(text: str, turns: list[Turn], request: gr.Request | None = None):
    """Shows the question at once, with a pending thought, before the slow backend call starts."""
    _, allowed = require_token(request)
    if not allowed:
        raise gr.Error("Please sign in to chat with AgriVibe.", duration=4)
    question = text.strip()
    if not question:
        raise gr.Error("Type a question first.", duration=3)
    return "", messages.chat_messages(turns, pending=question), question


def suggest(turns: list[Turn], event: gr.SelectData, request: gr.Request | None = None):
    """A suggestion was clicked: ask it as if typed."""
    return ask(event.value["text"], turns, request)


def answer(question: str, thread_id: str | None, turns: list[Turn], request: gr.Request | None = None):
    """Sends the question to POST /chat and fills the chat, the header and the sidebar."""
    session, allowed = require_token(request)
    if not allowed:
        error = "Your session has expired. Please sign in again."
        return messages.chat_messages(turns, failed=(question, error)), None, turns, gr.skip(), gr.skip()

    thread_id = thread_id or None  # the hidden textbox holds "" for a new conversation
    farmer_id = session.sub if session is not None else settings.FARMER_ID
    call_kwargs = {"bearer_token": session.access_token} if session is not None else {}
    try:
        reply = client.agrivibe.chat(question, thread_id, **call_kwargs)
    except AuthenticationRequired as error:
        invalidate_session(session)
        log_turn(farmer_id=farmer_id, thread_id=thread_id, status="unauthorized")
        return messages.chat_messages(turns, failed=(question, str(error))), None, turns, gr.skip(), gr.skip()
    except ConversationNotFound as error:
        log_turn(farmer_id=farmer_id, thread_id=thread_id, status="not_found")
        return (
            messages.chat_messages([], failed=(question, str(error))),
            None,
            [],
            header_for([]),
            thread_list(None, session),
        )
    except BackendUnavailable as error:
        log_turn(farmer_id=farmer_id, thread_id=thread_id, status="error", error=repr(error.__cause__))
        return messages.chat_messages(turns, failed=(question, str(error))), thread_id, turns, gr.skip(), gr.skip()

    log_turn(
        farmer_id=farmer_id,
        thread_id=reply.thread_id,
        status="ok",
        seconds=reply.seconds,
        field_id=reply.field_id,
        tools_called=reply.tools_called,
        specialists={name: "ok" if finding.ok else "no_data" for name, finding in reply.findings.items()},
    )
    turns = turns + [reply]
    return messages.chat_messages(turns), reply.thread_id, turns, header_for(turns), thread_list(reply.thread_id, session)


def feedback(turns: list[Turn], event: gr.LikeData, request: gr.Request | None = None) -> None:
    """👍/👎 under an answer: send it to the backend for that turn's Langfuse trace (Lesson 3)."""
    n = messages.answer_turns(turns).get(event.index if isinstance(event.index, int) else event.index[0])
    if n is None or event.liked is None or not turns[n].trace_id:
        return  # a thought or a source, an undone vote, or a reply without tracing
    session, allowed = require_token(request)
    if not allowed:
        raise gr.Error("Your session has expired. Please sign in again.", duration=4)
    call_kwargs = {"bearer_token": session.access_token} if session is not None else {}
    try:
        client.agrivibe.feedback(turns[n].trace_id, positive=bool(event.liked), **call_kwargs)
    except AuthenticationRequired as error:
        invalidate_session(session)
        raise gr.Error(str(error), duration=4) from error
    except BackendUnavailable as error:
        raise gr.Error(str(error), duration=4) from error
    farmer_id = session.sub if session is not None else settings.FARMER_ID
    log_turn(farmer_id=farmer_id, thread_id=None, status="feedback", trace_id=turns[n].trace_id, positive=bool(event.liked))
    gr.Info("Thanks, your feedback was recorded.", duration=2)
