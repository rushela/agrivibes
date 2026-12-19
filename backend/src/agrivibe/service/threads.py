"""Per-farmer conversation listing, metadata, history retrieval and individual deletion."""

import logging
from datetime import UTC, datetime
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.store.base import BaseStore

from agrivibe.models.threads import Thread, ThreadSummary, ThreadTurn

PAGE_SIZE = 100
MAX_TITLE_LENGTH = 60
DISPLAY_NAMESPACE = "thread_display"

logger = logging.getLogger(__name__)


def validate_user_id(user_id: str) -> None:
    """Checks that `user_id` is 1-100 characters with no whitespace.

    Raises:
        ValueError: If `user_id` is empty, longer than 100 characters or contains whitespace.
    """
    if not user_id or len(user_id) > 100 or any(char.isspace() for char in user_id):
        raise ValueError("user_id must be 1-100 characters with no whitespace")


def make_title(message: str, fallback: str = "New conversation") -> str:
    """Builds a short, readable conversation title from the farmer's first message."""
    cleaned = " ".join(message.split())
    if not cleaned:
        return fallback
    if len(cleaned) <= MAX_TITLE_LENGTH:
        return cleaned
    clipped = cleaned[:MAX_TITLE_LENGTH].rsplit(" ", 1)[0]
    return (clipped or cleaned[:MAX_TITLE_LENGTH]) + "…"


def _parse_timestamp(value: Any, fallback: datetime) -> datetime:
    """Reads an ISO-8601 timestamp or datetime, falling back to the store item's own timestamp."""
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    return fallback if fallback.tzinfo is not None else fallback.replace(tzinfo=UTC)


def _summary_from_item(item: Any) -> ThreadSummary:
    """Turns a store item from ("threads", user_id) into a ThreadSummary, supporting legacy `{}` values."""
    data = item.value if isinstance(item.value, dict) else {}
    title = data.get("title") or f"Conversation {item.key[:8]}"
    created_at = _parse_timestamp(data.get("created_at"), item.created_at)
    updated_at = _parse_timestamp(data.get("updated_at"), item.updated_at)
    turns = int(data.get("turns", 0))
    return ThreadSummary(
        thread_id=item.key,
        title=title,
        created_at=created_at,
        updated_at=updated_at,
        turns=turns,
    )


def _messages_to_history(messages: list[BaseMessage]) -> list[ThreadTurn]:
    """Reconstructs chronological turns from a checkpoint's messages list."""
    starts = [i for i, message in enumerate(messages) if isinstance(message, HumanMessage)]
    history: list[ThreadTurn] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(messages)
        turn = messages[start:end]
        rest = turn[1:]
        called = [call["name"] for m in rest if isinstance(m, AIMessage) for call in m.tool_calls]
        answer = rest[-1].text if rest else ""
        history.append(ThreadTurn(message=turn[0].text, answer=answer, tools_called=called))
    return history


async def record_thread(store: BaseStore, user_id: str, thread_id: str, message: str) -> None:
    """Creates or updates the thread-index metadata under ("threads", user_id).

    Preserves the original title and creation timestamp when a conversation continues, and
    updates `updated_at` and the turn count. Legacy `{}` entries are upgraded on their next turn.
    """
    item = await store.aget(("threads", user_id), thread_id)
    existing = item.value if item and isinstance(item.value, dict) else {}
    now = datetime.now(UTC).isoformat()
    title = existing.get("title") or make_title(message, fallback=f"Conversation {thread_id[:8]}")
    created_at = existing.get("created_at") or (item.created_at.isoformat() if item else now)
    turns = int(existing.get("turns", 0)) + 1
    await store.aput(
        ("threads", user_id),
        thread_id,
        {
            "thread_id": thread_id,
            "title": title,
            "created_at": created_at,
            "updated_at": now,
            "turns": turns,
        },
    )


async def record_display_turn(
    store: BaseStore,
    user_id: str,
    thread_id: str,
    *,
    user_text_original: str,
    answer_shown: str,
    language: str,
    tools_called: list[str] | None = None,
) -> None:
    """Appends one display turn (original user text + final shown answer) under ("thread_display", user_id)."""
    item = await store.aget((DISPLAY_NAMESPACE, user_id), thread_id)
    existing = item.value if item and isinstance(item.value, dict) else {}
    turns = list(existing.get("turns") or [])
    turns.append(
        {
            "user_text_original": user_text_original,
            "answer_shown": answer_shown,
            "language": language,
            "timestamp": datetime.now(UTC).isoformat(),
            "tools_called": list(tools_called or []),
        }
    )
    await store.aput((DISPLAY_NAMESPACE, user_id), thread_id, {"turns": turns})


async def list_threads(store: BaseStore, user_id: str) -> list[ThreadSummary]:
    """Returns every conversation belonging to one farmer, most recently updated first."""
    validate_user_id(user_id)
    items = []
    while page := await store.asearch(("threads", user_id), limit=PAGE_SIZE, offset=len(items)):
        items.extend(page)
    summaries = [_summary_from_item(item) for item in items]
    summaries.sort(key=lambda summary: summary.updated_at, reverse=True)
    return summaries


async def get_thread(
    store: BaseStore,
    checkpointer: BaseCheckpointSaver | None,
    user_id: str,
    thread_id: str,
) -> Thread | None:
    """Returns one conversation and its checkpoint history, or None if it does not belong to this farmer."""
    validate_user_id(user_id)
    item = await store.aget(("threads", user_id), thread_id)
    if item is None:
        return None
    summary = _summary_from_item(item)
    history: list[ThreadTurn] = []
    try:
        display_item = await store.aget((DISPLAY_NAMESPACE, user_id), thread_id)
    except Exception:
        logger.exception("Failed to read display turns for thread %s", thread_id)
        display_item = None

    raw_turns = display_item.value.get("turns") if display_item and isinstance(display_item.value, dict) else None
    if isinstance(raw_turns, list) and raw_turns:
        history = [
            ThreadTurn(
                message=str(t.get("user_text_original", "")),
                answer=str(t.get("answer_shown", "")),
                tools_called=list(t.get("tools_called") or []),
            )
            for t in raw_turns
            if isinstance(t, dict)
        ]
    elif checkpointer is not None:
        checkpoint_tuple = await checkpointer.aget_tuple({"configurable": {"thread_id": thread_id}})
        if checkpoint_tuple is not None:
            messages = checkpoint_tuple.checkpoint.get("channel_values", {}).get("messages") or []
            history = _messages_to_history(messages)
    return Thread(
        thread_id=summary.thread_id,
        title=summary.title,
        created_at=summary.created_at,
        updated_at=summary.updated_at,
        turns=max(summary.turns, len(history)),
        history=history,
    )


async def delete_thread(
    store: BaseStore,
    checkpointer: BaseCheckpointSaver | None,
    user_id: str,
    thread_id: str,
) -> bool:
    """Deletes one conversation belonging to a farmer, leaving their other threads and saved facts intact.

    Deletes the checkpoint before removing the index entry so a checkpoint failure never leaves an
    orphaned thread behind while reporting success.

    Returns:
        True if the thread existed for this farmer and was deleted, False otherwise.
    """
    validate_user_id(user_id)
    item = await store.aget(("threads", user_id), thread_id)
    if item is None:
        return False
    if checkpointer is not None:
        await checkpointer.adelete_thread(thread_id)
    await store.adelete((DISPLAY_NAMESPACE, user_id), thread_id)
    await store.adelete(("threads", user_id), thread_id)
    return True
