# AgriVibe Extensions — Case 4 & Case 7

This document describes the two extensions added to the base AgriVibe system: **Case 4 (Memory with Manners)** and **Case 7 (Language Layer — Sinhala)**.

---

## Case 4: Memory with Manners

### Problem
In the starter repository, farmer context and conversation history lived in process memory (`InMemoryStore` and `InMemorySaver`). A container restart wiped all saved farm facts and threads, and there was no way for a farmer to inspect, update, or delete their stored data.

### Design
1. **PostgreSQL Persistence (`backend/src/agrivibe/db/postgres.py`, `compose.yaml`):** Added a `postgres:17` service and `postgres_persistence()` using LangGraph's `AsyncPostgresStore` (long-term facts and thread index) and `AsyncPostgresSaver` (per-thread checkpoints). Falls back to in-memory when `DATABASE_URL` is unset (for unit tests).
2. **Farmer-Stated Facts & Validation (`agents/orchestrator/tools.py`, `memory.py`):**
   - `save_farm_facts` saves `field_id`, `variety`, and `sowing_date` under `("farmers", user_id)` **only** when explicitly stated in the farmer's latest message (verified against FieldSat's `list_fields` and substring/whole-word checks—never guessed).
   - Updating a field clears stale `variety` and `sowing_date` from the old field unless re-stated, and `format_memory_update_note()` prepends a deterministic `Saved:` / `Updated:` / `Cleared:` note to the reply.
3. **Thread Management & Forget Controls (`api/threads.py`, `service/threads.py`, `api/memory.py`, `service/memory.py`):**
   - Thread metadata is indexed under `("threads", user_id)` and exposed via `GET/DELETE /threads/...` and the Gradio sidebar.
   - `DELETE /memory/{user_id}` (guarded by `X-API-Key` when `ADMIN_API_KEY` is set) and in-chat tools (`show_my_memory`, `forget_my_memory`) let farmers inspect or erase their data.

### Where It Plugs Into AgriVibe
- `backend/src/agrivibe/main.py` (lifespan opens `postgres_persistence` and attaches `store` and `checkpointer` to `app.state` and `build_chat_service`)
- `backend/src/agrivibe/agents/orchestrator/agent.py`, `memory.py`, `tools.py`, `prompts.py`
- `backend/src/agrivibe/api/threads.py`, `api/memory.py`, `service/threads.py`, `service/memory.py`
- `frontend/api/client.py`, `frontend/handlers/conversations.py`, `frontend/app.py` (sidebar thread list and delete)

### Alternatives Considered & Trade-Offs
- **Mem0 vs. LangGraph `AsyncPostgresStore`:** Mem0 adds another external service/dependency; `AsyncPostgresStore` + `AsyncPostgresSaver` share a single PostgreSQL 17 container and use LangGraph's native `Store`/`Checkpointer` interfaces.
- **Model-written vs. code-written update notes:** Letting the LLM write `"Saved: ..."` was rejected because models sometimes omit or alter values; `format_memory_update_note()` builds the note deterministically in `ChatService.chat()`.

### Known Limitation
In `compose.yaml`, the frontend runs with `AGRIVIBE_BACKEND_MODE=lesson2` and a fixed `AGRIVIBE_LESSON2_USER_ID` (default `farmer-001`), so all visitors using the public Gradio UI share one farmer profile. Per-farmer isolation (`farmer-101` vs. `farmer-102`) and `DELETE /memory/{user_id}` are verified via `POST /chat` / `DELETE /memory` inside the Compose network (or in full-stack auth mode with Cognito).

---

## Case 7: Language Layer (Sinhala)

### Problem
Many Sri Lankan farmers write in Sinhala—often mixed with English terms such as `"Minneriya field"` or `"rain"`—while AgriVibe's specialist agents, FieldSat tools, Pinecone documents, and safety guardrails operate in English.

### Design (`backend/src/agrivibe/core/language.py`, `core/glossary.json`)
1. **Deterministic Script Detection (`detect_language`):** Checks for Sinhala Unicode characters (`U+0D80–U+0DFF`). Any message containing Sinhala script (even mixed with English) is detected as `"si"`; anything else (including ambiguous inputs like `"ok 12345"`) is treated as `"en"` with zero extra LLM calls.
2. **Mask & Restore (`mask_protected_tokens`, `restore_protected_tokens`):** Before translation, `SL-*` field IDs, `Bg` rice varieties, ISO dates (`YYYY-MM-DD`), and citation brackets (`[guide:p3]`) are replaced with `__TOKEN_0__`, `__TOKEN_1__`, etc., and restored verbatim afterwards so `save_farm_facts` and citations are never corrupted.
3. **Glossary-Backed Translation:** `core/glossary.json` holds an editable 12-term English/Sinhala paddy farming glossary injected into the translator prompt.
4. **Number, Field-ID & Script-Purity Checks:** Every number (with Sinhala/Tamil Unicode digits normalized to ASCII), field ID, and placeholder in the English answer must appear in the Sinhala translation, and `is_script_pure()` rejects any non-Sinhala/non-Latin letters (e.g. Hangul, Bengali, CJK). On failure, it retries once with a stricter prompt; if it still fails, it returns the English answer with `FALLBACK_NOTE`.
5. **Display-Turn Persistence (`service/threads.py`):** Original Sinhala user messages and shown Sinhala answers are stored under `("thread_display", user_id)` so reopening a thread from the sidebar restores Sinhala while the agent checkpointer remains in English.
6. **Stretch Mode (`language_mode="direct"`):** Instructs `ask_advisory_agent` (`return_direct=True`) to write its recommendation directly in Sinhala using the glossary, verified by `is_script_pure()` and `verify_direct_against_evidence()`, with automatic fallback to the translate pipeline on failure.

### Where It Plugs Into AgriVibe
- `backend/src/agrivibe/service/chatting.py` (`ChatService.chat()` wraps `orchestrator.ainvoke()`)
- `backend/src/agrivibe/models/chat.py` & `api/chat.py` (`language` and `language_mode` fields)
- `backend/src/agrivibe/dependencies.py` & `evals/harness.py` (wires `LanguageLayer(model)`)
- `backend/src/agrivibe/agents/orchestrator/tools.py` & `memory.py` (direct-mode context in `ask_advisory_agent`)

### Alternatives Considered & Trade-Offs
- **Multilingual prompts in every agent vs. `LanguageLayer` boundary:** Asking every specialist to speak Sinhala would degrade Pinecone English retrieval and break English regex guardrails (`DoseRangeCheck`, `INSTRUCTION_LIKE`). Translating at the `ChatService` boundary keeps all agents, guardrails, and RAG unchanged at the cost of 1–2 extra LLM calls per Sinhala turn.

### Known Limitation
Script-based detection treats Romanized Sinhala (Singlish typed in Latin letters, e.g. `"mage kumbura"`) as `"en"` rather than `"si"`, by design to avoid false positives on short or ambiguous English inputs.
