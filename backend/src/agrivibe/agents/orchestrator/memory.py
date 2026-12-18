"""Central memory: what the orchestrator and the specialists share, and for how long.

- Context (`FarmerContext`): who is asking. The app passes it with every run. Agents read it
  and never change it.
- State (`AgriVibeState`): one conversation, saved per thread_id by the checkpointer.
  `messages` belong to the orchestrator alone. `requirements` and `findings` are the shared
  workflow state: specialist tools read the requirements and write their findings.
- Store: what outlives a conversation. The facts a farmer stated (field, variety, sowing date), under
  ("farmers", user_id).
"""

from dataclasses import dataclass
from typing import Annotated, Any, NotRequired, TypedDict

from langchain.agents import AgentState
from langchain.agents.middleware import ModelRequest, dynamic_prompt


@dataclass
class FarmerContext:
    """Who is asking (and optional language-mode metadata). Passed with every run."""

    user_id: str
    target_language: str = "en"
    language_mode: str = "translate"


class Requirements(TypedDict):
    """What the orchestrator gathered from the farmer before calling a specialist."""

    field_id: str
    crop: str
    problem: str
    timeframe: str


class Finding(TypedDict):
    """One specialist's report: a summary to read, and the data it is based on."""

    summary: str
    data: dict[str, Any]  # FieldSat's reply, or FieldOracle's found and citations; empty if it failed


def merge_findings(current: dict[str, Finding], update: dict[str, Finding]) -> dict[str, Finding]:
    """Combines the findings that specialists write.

    Specialists called in parallel finish in the same step, each under its own key, so
    their updates are merged instead of one replacing the other. An empty update clears
    the findings: the service sends one with every new message, so the evidence gathered
    for one question never leaks into the next.
    """
    if not update:
        return {}
    return current | update


def merge_memory_update(current: list[dict] | None, update: list[dict] | None) -> list[dict] | None:
    """Collects what save_farm_facts changed during one turn.

    The tool may run more than once in a turn, so its changes are appended instead of the last call
    replacing the first. None clears them: the service sends one with every new message.
    """
    if update is None:
        return None
    return (current or []) + update


class AgriVibeState(AgentState):
    """The orchestrator's state: its messages, plus the shared workflow state."""

    requirements: NotRequired[Requirements]
    findings: Annotated[dict[str, Finding], merge_findings]
    # What save_farm_facts changed this turn (a change per fact); reset every turn.
    memory_update: NotRequired[Annotated[list[dict] | None, merge_memory_update]]


def format_memory_update_note(changes: list[dict] | None) -> str:
    """Writes the note that tells the farmer what was saved or changed in their memory.

    Args:
        changes: The `memory_update` list: {"fact": "field" | "variety" | "sowing_date", "old": ..., "new": ...}.
            A change whose `new` is None cleared a fact.

    Returns:
        For example "Saved: variety Bg 300. Updated: field SL-PADDY-MINNERIYA → SL-PADDY-KALA-WEWA. Cleared:
        variety Bg 300 (they belonged to the old field)." Empty when nothing changed.
    """
    parts = []
    cleared = []
    for change in changes or []:
        fact = change["fact"].replace("_", " ")
        if change["new"] is None:
            cleared.append(f"{fact} {change['old']}")
        elif change["old"] is None:
            parts.append(f"Saved: {fact} {change['new']}.")
        else:
            parts.append(f"Updated: {fact} {change['old']} → {change['new']}.")
    if cleared:
        parts.append(f"Cleared: {', '.join(cleared)} (they belonged to the old field).")
    return " ".join(parts)


@dynamic_prompt
async def remember_the_farm(request: ModelRequest[FarmerContext]) -> str:
    """Adds the facts the farmer told us earlier, from the store, to the orchestrator's system prompt.

    This runs before every model call, so a new conversation already knows the farmer's field,
    variety and sowing date.
    """
    prompt = request.system_prompt or ""
    store = request.runtime.store
    # Without a store (the orchestrator was built without one) there is nothing to remember.
    saved = await store.aget(("farmers", request.runtime.context.user_id), "farm") if store else None
    if saved is None:
        return prompt
    labels = {"field_id": "field", "variety": "variety", "sowing_date": "sowing date"}
    facts = [f"{label}: {saved.value[key]}" for key, label in labels.items() if saved.value.get(key)]
    if not facts:
        return prompt
    return (
        prompt + f"\n\nWhat this farmer told us earlier: {', '.join(facts)}. Use these when they do not name them. "
        "If you need a field, variety or sowing date that is not saved, ask the farmer. Do not guess."
    )
