"""Wiring. Each function builds one object; FastAPI injects them into routes.

Everything is created once and reused (lru_cache). Tests replace these
functions with fakes through app.dependency_overrides.
"""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from langchain_pinecone import PineconeVectorStore
from langfuse.langchain import CallbackHandler
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from agrivibe.agents.advisory import build_advisory_agent
from agrivibe.agents.advisory.prompts import SYSTEM_PROMPT as ADVISORY_PROMPT
from agrivibe.agents.farm_context import build_farm_context_agent
from agrivibe.agents.farm_context.prompts import SYSTEM_PROMPT as FARM_PROMPT
from agrivibe.agents.fieldoracle import build_fieldoracle_agent
from agrivibe.agents.fieldoracle.prompts import SYSTEM_PROMPT as KNOWLEDGE_PROMPT
from agrivibe.agents.orchestrator import build_orchestrator
from agrivibe.agents.orchestrator.prompts import SYSTEM_PROMPT as ORCHESTRATOR_PROMPT
from agrivibe.agents.weather import build_weather_agent
from agrivibe.agents.weather.prompts import SYSTEM_PROMPT as WEATHER_PROMPT
from agrivibe.config import Settings
from agrivibe.core.auth import AuthenticatedUser, AuthError, CognitoVerifier
from agrivibe.core.guardrails import (
    advisory_guardrails,
    openai_moderation,
    orchestrator_guardrails,
    specialist_guardrails,
)
from agrivibe.core.llm import create_chat_model
from agrivibe.core.mcp import FieldSat
from agrivibe.core.reranker import Reranker
from agrivibe.core.tracing import Observability, create_observability, create_tracer, prompt_tracing
from agrivibe.db.vectorstore import create_vector_store
from agrivibe.service.answering import AnswerService
from agrivibe.service.chatting import ChatService
from agrivibe.service.knowledge import KnowledgeService


@lru_cache
def get_settings() -> Settings:
    """Returns the application settings, loaded once."""
    # The required keys come from .env, which the type checker cannot see.
    return Settings()  # pyright: ignore[reportCallIssue]


@lru_cache
def get_vector_store() -> PineconeVectorStore:
    """Returns the shared Pinecone vector store."""
    return create_vector_store(get_settings())


@lru_cache
def get_reranker() -> Reranker | None:
    """Returns the shared cross-encoder named by `RERANKER`, or None when it is "none"."""
    settings = get_settings()
    if settings.reranker == "none":
        return None
    return Reranker(settings)


@lru_cache
def get_tracer() -> CallbackHandler | None:
    """Returns the shared Langfuse handler, or None when the Langfuse keys are not set."""
    return create_tracer(get_settings())


@lru_cache
def get_observability() -> Observability | None:
    """Returns the shared Langfuse helper for per-turn traces and scores, or None without Langfuse keys."""
    return create_observability(get_settings())


@lru_cache
def get_knowledge_service() -> KnowledgeService:
    """Returns the shared service that indexes and searches PDFs."""
    settings = get_settings()
    return KnowledgeService(get_vector_store(), settings.chunk_size, settings.chunk_overlap, get_reranker())


@lru_cache
def get_answer_service() -> AnswerService:
    """Returns the shared service that answers questions with the RAG agent."""
    settings = get_settings()
    # Threads live in process memory: they reset when the app restarts and are not shared between workers.
    rag_agent = build_fieldoracle_agent(
        create_chat_model(settings),
        get_vector_store(),
        k=settings.search_k,
        checkpointer=InMemorySaver(),
        reranker=get_reranker(),
        middleware=prompt_tracing(settings, "agrivibe-knowledge", KNOWLEDGE_PROMPT),
    )
    return AnswerService(rag_agent, get_tracer())


def build_chat_service(
    settings: Settings,
    fieldsat: FieldSat,
    store: BaseStore | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
) -> ChatService:
    """Builds the specialists and the orchestrator that calls them.

    Called once, from the lifespan in main.py: the FieldSat tools are only known after
    the app has asked the server for them.

    Args:
        settings: Application settings.
        fieldsat: The tools and instructions loaded from the FieldSat MCP server.
        store: The long-term memory store, shared by every thread. In-memory when None.
        checkpointer: Saves each thread's state. In-memory when None, so threads reset on restart.

    Returns:
        The service behind POST /chat.
    """
    store = store if store is not None else InMemoryStore()
    checkpointer = checkpointer if checkpointer is not None else InMemorySaver()
    model = create_chat_model(settings)
    # Lesson 3: the guardrails each agent needs (core/guardrails.py). GUARDRAILS=false leaves only the error counter.
    specialist_guards = specialist_guardrails(settings)
    weather_agent = build_weather_agent(
        model, fieldsat, [*specialist_guards, *prompt_tracing(settings, "agrivibe-weather", fieldsat.prompt(WEATHER_PROMPT))]
    )
    farm_context_agent = build_farm_context_agent(
        model, fieldsat, [*specialist_guards, *prompt_tracing(settings, "agrivibe-farm-context", fieldsat.prompt(FARM_PROMPT))]
    )
    # A second FieldOracle, without a checkpointer: as a specialist it starts fresh on every call.
    # It searches the same way /ask does: vector search, then the cross-encoder.
    knowledge_agent = build_fieldoracle_agent(
        model, get_vector_store(), k=settings.search_k, reranker=get_reranker(),
        middleware=prompt_tracing(settings, "agrivibe-knowledge", KNOWLEDGE_PROMPT),
    )
    advisory_agent = build_advisory_agent(
        model, [*advisory_guardrails(settings), *prompt_tracing(settings, "agrivibe-advisory", ADVISORY_PROMPT)]
    )
    # With DATABASE_URL the store and the checkpointer are PostgreSQL (see main.py), so memory and threads survive a
    # restart. Without it both live in process memory and reset when the app restarts.
    orchestrator = build_orchestrator(
        model,
        fieldsat,
        weather_agent,
        farm_context_agent,
        knowledge_agent,
        advisory_agent,
        checkpointer=checkpointer,
        store=store,
        guardrails=[*orchestrator_guardrails(
            settings,
            openai_moderation(settings.openai_api_key.get_secret_value(), settings.moderation_model)
            if settings.moderation else None,
        ), *prompt_tracing(settings, "agrivibe-orchestrator", fieldsat.prompt(ORCHESTRATOR_PROMPT))],
    )
    tags = [f"guardrails:{'on' if settings.guardrails else 'off'}"]
    return ChatService(
        orchestrator, observability=get_observability(), tags=tags, store=store, checkpointer=checkpointer
    )


def get_chat_service(request: Request) -> ChatService:
    """Returns the chat service the lifespan built at startup."""
    return request.app.state.chat_service


def get_memory_store(request: Request) -> BaseStore:
    """Returns the long-term memory store the lifespan opened at startup."""
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Memory store is not available")
    return store


@lru_cache
def _cached_verifier(region: str, user_pool_id: str, app_client_id: str, cache_seconds: int) -> CognitoVerifier:
    return CognitoVerifier(region, user_pool_id, app_client_id, jwks_cache_seconds=cache_seconds)


def get_cognito_verifier(settings: Annotated[Settings, Depends(get_settings)]) -> CognitoVerifier:
    """Returns the shared Cognito JWT verifier, failing closed when Cognito is not configured."""
    if not settings.cognito_region or not settings.cognito_user_pool_id or not settings.cognito_app_client_id:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Authentication is not configured. Set COGNITO_REGION, COGNITO_USER_POOL_ID, and COGNITO_APP_CLIENT_ID.",
        )
    return _cached_verifier(
        settings.cognito_region,
        settings.cognito_user_pool_id,
        settings.cognito_app_client_id,
        settings.cognito_jwks_cache_seconds,
    )


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid Authorization header.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token.strip()


async def get_current_user(
    authorization: Annotated[str | None, Header()] = None,
    verifier: Annotated[CognitoVerifier, Depends(get_cognito_verifier)] = ...,  # type: ignore[assignment]
) -> AuthenticatedUser:
    """Verifies the Cognito Bearer token and returns the authenticated farmer's identity."""
    token = _extract_bearer_token(authorization)
    try:
        return await verifier.verify_token(token)
    except AuthError as error:
        headers = {"WWW-Authenticate": "Bearer"} if error.status_code == status.HTTP_401_UNAUTHORIZED else None
        raise HTTPException(error.status_code, error.detail, headers=headers) from error
