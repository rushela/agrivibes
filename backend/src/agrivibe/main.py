import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from agrivibe.api import ask, chat, feedback, knowledge, memory, threads
from agrivibe.core.mcp import load_fieldsat
from agrivibe.db.postgres import postgres_persistence
from agrivibe.dependencies import build_chat_service, get_settings

# Print our own INFO lines, such as how long each rerank took. Libraries stay at WARNING.
logging.basicConfig(format="%(levelname)s:     %(name)s: %(message)s")
logging.getLogger("agrivibe").setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Runs once when the app starts, before the first request.

    Asking an MCP server for its tools is async, so it happens here rather than in an
    lru_cache function in dependencies.py. Like the API keys, FieldSat is required:
    the app refuses to start if the server cannot be reached.
    """
    settings = get_settings()
    fieldsat = await load_fieldsat(settings.fieldsat_url)
    print("FieldSat tools:", ", ".join(tool.name for tool in fieldsat.tools))

    async with AsyncExitStack() as stack:
        if settings.database_url:
            store, checkpointer = await stack.enter_async_context(postgres_persistence(settings.database_url))
            print("Memory store: PostgreSQL (store + checkpointer)")
        else:
            store, checkpointer = InMemoryStore(), InMemorySaver()
            print("Memory store: in-memory (DATABASE_URL not set)")
        app.state.store = store  # DELETE /memory uses these two
        app.state.checkpointer = checkpointer
        app.state.chat_service = build_chat_service(settings, fieldsat, store=store, checkpointer=checkpointer)
        yield


app = FastAPI(
    title="AgriVibe",
    description="The AgriVibe backend: FieldOracle's cited answers, and the agents that read FieldSat over MCP.",
    version="0.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(knowledge.router)
app.include_router(ask.router)
app.include_router(chat.router)
app.include_router(feedback.router)
app.include_router(memory.router)
app.include_router(threads.router)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    """Reports that the service is up."""
    return {"status": "ok"}
