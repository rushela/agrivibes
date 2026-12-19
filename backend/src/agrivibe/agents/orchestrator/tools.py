"""The specialists, wrapped as tools. The orchestrator calls an agent the way it calls any tool.

This is LangChain's subagents pattern: each tool runs its specialist with `ainvoke` and
hands back the answer. The tools also connect the specialists to central memory (see
memory.py): they read the saved requirements into the specialist's task and write the
specialist's report to the findings.
"""

import json
import logging
import re

from langchain.messages import HumanMessage, ToolMessage
from langchain.tools import BaseTool, ToolRuntime, tool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from agrivibe.agents.fieldsat import FieldContext
from agrivibe.agents.orchestrator.memory import AgriVibeState, FarmerContext, Finding, Requirements
from agrivibe.core.language import (
    direct_advisory_instruction,
    is_script_pure,
    verify_direct_against_evidence,
)
from agrivibe.service.memory import delete_farmer_memory

logger = logging.getLogger(__name__)


def brief(task: str, requirements: Requirements | None) -> str:
    """Puts the saved requirements above the task, so every specialist works on the same field."""
    if not requirements:
        return task
    return (
        f"Field: {requirements['field_id']} ({requirements['crop']})\n"
        f"Farmer's problem: {requirements['problem']}\n"
        f"Time frame: {requirements['timeframe']}\n\n"
        f"{task}"
    )


def as_text(finding: Finding) -> str:
    """Writes a finding for a model to read: the summary, then the data as JSON."""
    if not finding["data"]:
        return finding["summary"]
    return f"{finding['summary']}\nData: {json.dumps(finding['data'])}"


def failed(error: Exception) -> Finding:
    """The finding for a specialist that raised, so one broken specialist does not end the whole answer."""
    return Finding(summary=f"This agent failed and returned nothing ({error}).", data={})


def save_finding(name: str, finding: Finding, runtime: ToolRuntime) -> Command:
    """Writes a specialist's finding to central memory and hands it to the orchestrator.

    A tool that updates state returns a Command instead of a string. The Command must
    include the ToolMessage the orchestrator reads as the tool's result.
    """
    return Command(update={
        "findings": {name: finding},
        "messages": [ToolMessage(as_text(finding), tool_call_id=runtime.tool_call_id)],
    })


@tool(parse_docstring=True)
async def save_requirements(
    field_id: str, crop: str, problem: str, timeframe: str, runtime: ToolRuntime[FarmerContext, AgriVibeState]
) -> Command:
    """Save what the farmer needs. Call it once you know the field, before you ask a specialist about it.

    Args:
        field_id: The field's ID, exactly as FieldSat gives it, for example SL-PADDY-MINNERIYA.
        crop: The crop on the field, for example paddy.
        problem: The farmer's question or problem, in a few words.
        timeframe: The period it is about, for example "this week". Use "now" if the farmer gave none.
    """
    requirements = Requirements(field_id=field_id, crop=crop, problem=problem, timeframe=timeframe)
    return Command(update={
        "requirements": requirements,
        "messages": [ToolMessage(f"Saved: {requirements}", tool_call_id=runtime.tool_call_id)],
    })


def normalise(text: str) -> str:
    """Lowercases text and drops spaces and hyphens, so "Bg 300" matches "BG-300"."""
    return text.casefold().replace(" ", "").replace("-", "")


# Verification fields: only their full id counts, never a word from it (a crop "looks poor").
FULL_ID_ONLY = ("POOR", "SAT-FAIL", "WEATHER-FAIL", "SLOW", "INJECT")


def has_word(phrase: str, text: str) -> bool:
    """True when `phrase` is in `text` as whole words, ignoring case. A space or hyphen matches either."""
    words = [re.escape(word) for word in re.split(r"[\s-]+", phrase.strip())]
    return re.search(r"(?<!\w)" + r"[\s-]+".join(words) + r"(?!\w)", text, re.IGNORECASE) is not None


def field_is_named(field: dict, message: str) -> bool:
    """True when the farmer named this field: its full id, or its name or place as whole words."""
    if has_word(field["id"], message):
        return True
    if any(marker in field["id"] for marker in FULL_ID_ONLY):
        return False
    place = field["id"].split("-", 2)[-1]  # SL-PADDY-KALA-WEWA -> KALA-WEWA
    return has_word(field["name"], message) or has_word(place, message)


def latest_farmer_message(state: AgriVibeState) -> str:
    """The text of the farmer's latest message in this conversation."""
    return next((m.text for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), "")


async def saved_facts_brief(runtime: ToolRuntime[FarmerContext, AgriVibeState]) -> str:
    """The saved variety and sowing date as brief lines for a specialist, or "" when none are saved."""
    saved = await runtime.store.aget(("farmers", runtime.context.user_id), "farm") if runtime.store else None
    labels = {"variety": "Variety", "sowing_date": "Sowing date"}
    lines = [f"{label}: {saved.value[key]}" for key, label in labels.items() if saved and saved.value.get(key)]
    if not lines:
        return ""
    return "Farmer-stated variety / sowing date (use these, not the farm records):\n" + "\n".join(lines) + "\n\n"


def make_save_farm_facts(list_fields: BaseTool) -> BaseTool:
    """Builds save_farm_facts, which needs FieldSat's list_fields to check a field against the registry.

    Args:
        list_fields: FieldSat's list_fields tool. Its answer is read once and kept.

    Returns:
        The save_farm_facts tool.
    """
    registry: list[dict] = []

    async def registered_fields() -> list[dict]:
        if not registry:
            result = await list_fields.ainvoke({})
            if isinstance(result, list):  # MCP content blocks: [{"type": "text", "text": "<json>"}]
                result = "".join(block.get("text", "") for block in result)
            registry.extend(json.loads(result)["fields"])
        return registry

    @tool(parse_docstring=True)
    async def save_farm_facts(
        runtime: ToolRuntime[FarmerContext, AgriVibeState],
        field_id: str | None = None,
        variety: str | None = None,
        sowing_date: str | None = None,
    ) -> Command:
        """Save the field, rice variety or sowing date the farmer stated in their latest message.

        Call it only when the farmer says one of them. Never infer or guess a value. Each value is checked
        against the farmer's message and a value that is not in it is rejected.

        Args:
            field_id: The field's ID as FieldSat gives it, only if the farmer named that field.
            variety: The variety exactly as the farmer wrote it, for example "Bg 300".
            sowing_date: The sowing date exactly as the farmer wrote it, for example "10 October". No year added.
        """
        message = latest_farmer_message(runtime.state)
        accepted: dict[str, str] = {}
        rejected: list[str] = []
        if variety:
            if normalise(variety) in normalise(message):
                accepted["variety"] = variety
            else:
                rejected.append(f"variety '{variety}' (the farmer did not say it)")
        if sowing_date:
            if sowing_date.casefold() in message.casefold():
                accepted["sowing_date"] = sowing_date
            else:
                rejected.append(f"sowing date '{sowing_date}' (the farmer did not write it exactly like this)")
        if field_id:
            field = next((f for f in await registered_fields() if f["id"] == field_id), None)
            if field and field_is_named(field, message):
                accepted["field_id"] = field_id
            else:
                rejected.append(f"field '{field_id}' (not a registered field the farmer named)")

        saved = await runtime.store.aget(("farmers", runtime.context.user_id), "farm") if runtime.store else None
        record = dict(saved.value) if saved else {}
        changes = [
            {"fact": "field" if key == "field_id" else key, "old": record.get(key), "new": value}
            for key in ("field_id", "variety", "sowing_date")  # the note always reads in this order
            if key in accepted and record.get(key) != (value := accepted[key])
        ]
        new_record = record | accepted
        # A different field than the saved one: the saved variety and date belonged to the old field.
        if record.get("field_id") not in (None, accepted.get("field_id", record.get("field_id"))):
            for key in ("variety", "sowing_date"):
                if key not in accepted and key in record:
                    changes.append({"fact": key, "old": record[key], "new": None})
                    del new_record[key]
        if changes and runtime.store is not None:
            await runtime.store.aput(("farmers", runtime.context.user_id), "farm", new_record)
        text = "Saved to memory: " + (
            ", ".join(f"{c['fact']} {c['new'] if c['new'] is not None else 'cleared'}" for c in changes) or "nothing new"
        ) + "."
        if changes:
            text += " The farmer is told about this automatically: do not repeat it."
        if rejected:
            text += " Rejected, not saved: " + "; ".join(rejected) + ". Ask the farmer instead of guessing."
        return Command(update={
            "memory_update": changes,
            "messages": [ToolMessage(text, tool_call_id=runtime.tool_call_id)],
        })

    return save_farm_facts


@tool
async def show_my_memory(runtime: ToolRuntime[FarmerContext, AgriVibeState]) -> str:
    """Tell the farmer what AgriVibe remembers about them. Call it when they ask what you remember or know about them."""
    saved = await runtime.store.aget(("farmers", runtime.context.user_id), "farm") if runtime.store else None
    labels = {"field_id": "field", "crop": "crop", "variety": "variety", "sowing_date": "sowing date"}
    facts = [f"{label}: {saved.value[key]}" for key, label in labels.items() if saved and saved.value.get(key)]
    if not facts:
        return "Nothing is saved about this farmer yet."
    return "Saved about this farmer: " + ", ".join(facts) + "."


def make_forget_my_memory(checkpointer: BaseCheckpointSaver | None) -> BaseTool:
    """Builds forget_my_memory, which needs the checkpointer to delete the farmer's other threads.

    Args:
        checkpointer: The orchestrator's checkpointer, or None when it has none.

    Returns:
        The forget_my_memory tool.
    """

    @tool
    async def forget_my_memory(runtime: ToolRuntime[FarmerContext, AgriVibeState]) -> str:
        """Delete everything saved about the farmer. Call it only when they explicitly ask you to forget their data."""
        if runtime.store is None:
            return "Nothing is saved about this farmer."
        thread_id = runtime.config.get("configurable", {}).get("thread_id")  # this conversation is kept
        deleted = await delete_farmer_memory(runtime.store, runtime.context.user_id, checkpointer, thread_id)
        return f"Done. Everything saved about this farmer was deleted ({deleted} fact(s)), and their other chats."

    return forget_my_memory


def make_specialist_tools(weather_agent, farm_context_agent, knowledge_agent, advisory_agent) -> list[BaseTool]:
    """Wraps each specialist agent as a tool for the orchestrator.

    The docstrings below are what the orchestrator reads when it decides whom to call.
    Each specialist starts with an empty conversation: it sees the task, not the chat
    with the farmer.

    Args:
        weather_agent: Built by build_weather_agent.
        farm_context_agent: Built by build_farm_context_agent.
        knowledge_agent: Built by build_fieldoracle_agent, without a checkpointer.
        advisory_agent: Built by build_advisory_agent.

    Returns:
        ask_weather_agent, ask_farm_context_agent, ask_knowledge_agent and ask_advisory_agent.
    """

    async def ask_fieldsat_agent(agent, name: str, task: str, runtime: ToolRuntime[FarmerContext, AgriVibeState]):
        """Runs the Weather or Farm Context Agent on the saved field and saves its report as a finding."""
        requirements = runtime.state.get("requirements")
        if not requirements:
            finding = Finding(summary="No field is saved yet. Call save_requirements first.", data={})
            return save_finding(name, finding, runtime)
        try:
            result = await agent.ainvoke(
                {"messages": [{"role": "user", "content": brief(task, requirements)}]},
                context=FieldContext(field_id=requirements["field_id"]),
            )
            report = result["structured_response"]  # a FieldReport
            finding = Finding(summary=report.summary, data=report.data or {})
        except Exception as error:
            logger.exception("%s failed", agent.name)
            finding = failed(error)
        return save_finding(name, finding, runtime)

    @tool(parse_docstring=True)
    async def ask_weather_agent(task: str, runtime: ToolRuntime[FarmerContext, AgriVibeState]) -> Command:
        """Ask the Weather Agent about the rain on the farmer's field: the last 7 days, the last 48 hours and the next 48 hours.

        Use it for the state of a field and for timing field work such as spraying or fertilising.

        Args:
            task: What you need, for example "Rain in the last week and the next 48 hours". The field
                comes from the saved requirements.
        """
        return await ask_fieldsat_agent(weather_agent, "weather", task, runtime)

    @tool(parse_docstring=True)
    async def ask_farm_context_agent(task: str, runtime: ToolRuntime[FarmerContext, AgriVibeState]) -> Command:
        """Ask the Farm Context Agent how healthy the farmer's field looks from the satellite: NDVI trend, uniformity and data quality.

        Use it for questions about the state of a field, such as stress or poor growth.

        Args:
            task: What you need, for example "NDVI trend over the last 14 days". The field comes from
                the saved requirements.
        """
        return await ask_fieldsat_agent(farm_context_agent, "farm_context", task, runtime)

    @tool(parse_docstring=True)
    async def ask_knowledge_agent(question: str, runtime: ToolRuntime[FarmerContext, AgriVibeState]) -> Command:
        """Ask the Agri Knowledge Agent (FieldOracle), which searches cultivation guides, government policies and farm records.

        Use it for rates, varieties, schedules, subsidies and what is recorded about a farm. Its answer
        cites passage ids in brackets.

        Args:
            question: A complete question that makes sense on its own, for example "When is the first
                top dressing due for Bg 300 sown on 2 October 2026?"
        """
        task = await saved_facts_brief(runtime) + brief(question, runtime.state.get("requirements"))
        try:
            result = await knowledge_agent.ainvoke({"messages": [{"role": "user", "content": task}]})
            answer = result["structured_response"]  # a CitedAnswer
            # Each sentence followed by the passages it cites, and every cited id once, in order.
            text = " ".join(f"{s.sentence} [{', '.join(s.citations)}]" for s in answer.sentences)
            citations = list(dict.fromkeys(c for s in answer.sentences for c in s.citations))
            finding = Finding(
                summary=text if answer.found and text else "The knowledge base does not cover this.",
                data={"found": answer.found, "citations": citations},
            )
        except Exception as error:
            logger.exception("%s failed", knowledge_agent.name)
            finding = failed(error)
        return save_finding("knowledge", finding, runtime)

    # return_direct: the Advisory Agent's answer is the reply. The orchestrator does not reword it.
    @tool(parse_docstring=True, return_direct=True)
    async def ask_advisory_agent(decision: str, runtime: ToolRuntime[FarmerContext, AgriVibeState]) -> str:
        """Ask the Advisory Agent for the final recommendation on a decision, such as whether to spray or fertilise this week.

        Call it last and on its own, after the specialists the decision needs. It reads their findings
        from central memory, and its answer goes straight to the farmer.

        Args:
            decision: The decision in one sentence, for example "Should the farmer spray fungicide this week?"
        """
        # The Advisory Agent has no tools: every finding in central memory goes into its message.
        findings = runtime.state.get("findings") or {}
        evidence = "\n\n".join(f"{name}:\n{as_text(finding)}" for name, finding in findings.items())
        requirements = runtime.state.get("requirements")
        task = await saved_facts_brief(runtime) + brief(
            f"Decision to make: {decision}\n\nEvidence:\n{evidence or 'None. No specialist was asked.'}",
            requirements,
        )
        evidence_for_check = f"{requirements or ''}\n{evidence}"
        try:
            if runtime.context.language_mode == "direct" and runtime.context.target_language != "en":
                target_lang = runtime.context.target_language
                for strict in (False, True):
                    direct_task = task + direct_advisory_instruction(target_lang, strict=strict)
                    result = await advisory_agent.ainvoke({"messages": [{"role": "user", "content": direct_task}]})
                    reply = result["messages"][-1].text
                    if is_script_pure(reply, target_lang) and verify_direct_against_evidence(
                        reply, evidence_for_check
                    ):
                        return reply
                    logger.warning("Direct advisory output failed purity/number check (strict=%s)", strict)
                # Direct mode failed twice: fall back to English advisory so ChatService can translate it cleanly.
                result = await advisory_agent.ainvoke({"messages": [{"role": "user", "content": task}]})
                return result["messages"][-1].text

            result = await advisory_agent.ainvoke({"messages": [{"role": "user", "content": task}]})
            return result["messages"][-1].text
        except Exception as error:
            logger.exception("%s failed", advisory_agent.name)
            return failed(error)["summary"]

    return [ask_weather_agent, ask_farm_context_agent, ask_knowledge_agent, ask_advisory_agent]
