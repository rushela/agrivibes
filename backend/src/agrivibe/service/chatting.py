import logging
from typing import Literal
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.store.base import BaseStore

from agrivibe.agents.orchestrator.memory import FarmerContext, format_memory_update_note
from agrivibe.core.guardrails import start_recording
from agrivibe.core.language import (
    LanguageLayer,
    detect_language,
    is_script_pure,
    verify_direct_against_evidence,
)
from agrivibe.core.tracing import Observability, run_config
from agrivibe.models.chat import ChatResponse
from agrivibe.service.answering import current_turn
from agrivibe.service.threads import record_display_turn, record_thread

logger = logging.getLogger(__name__)


def tools_called(messages: list[BaseMessage]) -> list[str]:
    """Lists the tools the orchestrator called, in order.

    Args:
        messages: The orchestrator's messages for one turn.

    Returns:
        The tool names. A specialist's own tool calls are not here: they stay inside
        the specialist's run.
    """
    return [call["name"] for message in messages if isinstance(message, AIMessage) for call in message.tool_calls]


class ChatService:
    """Runs the farmer's messages through the orchestrator."""

    def __init__(
        self,
        orchestrator,
        tracer: BaseCallbackHandler | None = None,
        observability: Observability | None = None,
        tags: list[str] | None = None,
        store: BaseStore | None = None,
        language_layer: LanguageLayer | None = None,
    ):
        """Initializes the service.

        Args:
            orchestrator: The agent built by `build_orchestrator`.
            tracer: A callback handler to trace with, or None. Tests pass a recording one.
            observability: Langfuse, one trace per turn with a known id (Lesson 3). Takes precedence over `tracer`.
            tags: Tags for every trace, for example ["guardrails:on"].
            store: The long-term store, to index each farmer's threads under ("threads", user_id). None skips it.
            language_layer: Optional Sinhala/English translation & verification layer (Case 7).
        """
        self.orchestrator = orchestrator
        self.tracer = tracer
        self.observability = observability
        self.tags = tags or []
        self.store = store
        self.language_layer = language_layer

    async def chat(
        self,
        message: str,
        user_id: str,
        thread_id: str | None = None,
        language_mode: Literal["translate", "direct"] = "translate",
    ) -> ChatResponse:
        """Sends one message to the orchestrator and returns its reply.

        Args:
            message: What the farmer wrote.
            user_id: Who wrote it. Keys the farmer's long-term memory.
            thread_id: The conversation to continue. A new one is started when empty.

        Returns:
            The reply, the tools the orchestrator called for it, and the saved requirements
            and findings.
        """
        thread_id = thread_id or str(uuid4())
        trace_id, tracer = None, self.tracer
        if self.observability is not None:
            trace_id, tracer = self.observability.new_trace()
        if self.store is not None:
            await record_thread(self.store, user_id, thread_id, message)

        language = self.language_layer.detect(message) if self.language_layer is not None else "en"
        agent_message = (
            await self.language_layer.translate_to_english(message, language)
            if self.language_layer is not None and language != "en"
            else message
        )

        events = start_recording()  # guardrails and tool errors append here during the run
        result = await self.orchestrator.ainvoke(
            # The empty findings clear the last question's evidence (see merge_findings). The memory update
            # is reset too, so only this turn's changes are reported.
            {"messages": [{"role": "user", "content": agent_message}], "findings": {}, "memory_update": None},
            run_config("chat", thread_id, tracer, user_id, self.tags),
            context=FarmerContext(user_id=user_id, target_language=language, language_mode=language_mode),
        )
        if self.observability is not None and trace_id is not None:
            self.observability.record_events(trace_id, events)
        # The note is added here, not by the model, so the farmer always hears what was saved or changed.
        note = format_memory_update_note(result.get("memory_update"))
        raw_answer = result["messages"][-1].text
        called = tools_called(current_turn(result["messages"]))
        findings = result.get("findings") or {}
        requirements = result.get("requirements")

        if self.language_layer is not None and language != "en":
            if language_mode == "direct" and "ask_advisory_agent" in called:
                # Stretch mode: Advisory Agent answered directly in Sinhala, or fell back to English
                # if its direct output failed purity/number checks twice.
                evidence_parts = [str(requirements or "")] + [str(f) for f in findings.values()]
                evidence_text = "\n".join(evidence_parts)
                direct_ok = (
                    detect_language(raw_answer) == language
                    and is_script_pure(raw_answer, language)
                    and verify_direct_against_evidence(raw_answer, evidence_text)
                )
                if direct_ok:
                    translated_note = (
                        (await self.language_layer.translate_from_english(note, language))[0] if note else ""
                    )
                    final_answer = f"{translated_note}\n\n{raw_answer}" if translated_note else raw_answer
                else:
                    combined_english = f"{note}\n\n{raw_answer}" if note else raw_answer
                    final_answer = (await self.language_layer.translate_from_english(combined_english, language))[0]
            else:
                combined_english = f"{note}\n\n{raw_answer}" if note else raw_answer
                final_answer = (await self.language_layer.translate_from_english(combined_english, language))[0]
        else:
            final_answer = f"{note}\n\n{raw_answer}" if note else raw_answer

        if self.store is not None:
            try:
                await record_display_turn(
                    self.store,
                    user_id,
                    thread_id,
                    user_text_original=message,
                    answer_shown=final_answer,
                    language=language,
                    tools_called=called,
                )
            except Exception:
                logger.exception("Failed to record display turn for thread %s", thread_id)

        return ChatResponse(
            message=message,
            user_id=user_id,
            thread_id=thread_id,
            answer=final_answer,
            tools_called=called,
            requirements=requirements,
            findings=findings,
            trace_id=trace_id,
            guardrails=sorted({name for name, _ in events}),
            language=language,
            language_mode=language_mode,
        )
