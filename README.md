# AgriVibe

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Docker with Compose v2
- OpenAI and Pinecone API keys
- Copernicus Data Space OAuth client credentials

## Run locally

```bash
cd fieldsat
uv sync
cp .env.example .env
uv run fieldsat --transport http --port 8001
```

```bash
cd backend
uv sync
cp .env.example .env
uv run fastapi dev
```

```bash
cd frontend
uv sync
cp .env.example .env
AGRIVIBE_BACKEND_MODE=lesson2 uv run python app.py
```

## Run with Docker Compose

**Local development:**
```bash
cp .env.example .env
docker compose up -d --build
```

**Production (AWS EC2, Compose v2.24+):**
```bash
docker compose -f compose.yaml -f compose.prod.yaml up -d --build
```

The app runs at `http://localhost:7860` (or `http://<EC2_PUBLIC_IP>:7860` on EC2).

## Environment Variables (`.env`)

| Variable | Required | Default / Example | Purpose |
|---|---|---|---|
| `OPENAI_API_KEY` | Yes | — | OpenAI chat, moderation, embeddings, and judge models |
| `PINECONE_API_KEY` | Yes | — | Pinecone vector search and reranking |
| `COPERNICUS_CLIENT_ID`, `COPERNICUS_CLIENT_SECRET` | Yes | — | Live Sentinel-2 NDVI in FieldSat |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Yes | `agrivibe` / `replace-with-...` | PostgreSQL 17 credentials |
| `DATABASE_URL` | Yes | `postgresql://agrivibe:...@postgres:5432/agrivibe` | Persistent LangGraph store + checkpointer |
| `ADMIN_API_KEY` | Prod | `replace-with-...` | Guards `DELETE /memory/{user_id}` (`X-API-Key`); required by `compose.prod.yaml` |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Optional | — | Enables Langfuse tracing and 👍/👎 feedback |
| `LANGFUSE_BASE_URL`, `LANGFUSE_ENVIRONMENT` | Optional | `https://cloud.langfuse.com`, `production` | Langfuse host and environment tag |
| `CHAT_MODEL`, `JUDGE_MODEL` | Optional | `openai:gpt-6-luna` | Chat and eval judge models |
| `GUARDRAILS`, `MODERATION` | Optional | `true`, `true` | Safety guardrails and input moderation |
| `FRONTEND_PORT` | Optional | `7860` | Public host port for the Gradio UI |
| `AGRIVIBE_LESSON2_USER_ID`, `FARMER_NAME` | Optional | `farmer-001`, `Nimal Perera` | Demo farmer ID and display name in `lesson2` mode |

## Architecture

See [docs/architecture.md](docs/architecture.md) for the full port & component breakdown.

```mermaid
flowchart LR
  User["Farmer Browser"] -->|"Public HTTP :7860"| FE["Gradio Frontend (timeout 180s)"]
  subgraph Internal["Docker Compose Internal Network (not public)"]
    FE -->|"Internal HTTP :8000"| BE["FastAPI Backend (LanguageLayer + Orchestrator + 4 Specialists)"]
    BE -->|"Internal MCP :8001"| FS["FieldSat MCP (Copernicus + Open-Meteo)"]
    BE -->|"Internal :5432"| PG["PostgreSQL 17 (Store + Checkpointer + Display Turns)"]
  end
  BE --> OAI["OpenAI API"]
  BE --> PC["Pinecone"]
  BE --> LF["Langfuse"]
```

## Documentation

- [docs/extension.md](docs/extension.md) — Design, integration, alternatives, trade-offs, and limitations for Case 4 & Case 7
- [docs/architecture.md](docs/architecture.md) — Extended architecture diagram and public vs. internal port table
- [docs/deployment.md](docs/deployment.md) — End-to-end AWS EC2 deployment, security verification, cost controls, and teardown
- [docs/evaluation.md](docs/evaluation.md) — Automated eval results, CI gate baseline, and manual evaluation tables
- [docs/demo-script.md](docs/demo-script.md) — 6-minute lecturer demo video script
- [DEMO.md](DEMO.md) — Quick `curl` commands for Case 7 & Case 1

## Tests

```bash
cd backend && uv run pytest
cd frontend && uv run pytest
cd fieldsat && uv run pytest
```

## Evaluations

Run from `backend/`:

### Run the evaluation suite

```bash
uv run python -m evals.run_evals
```

Executes the evaluation suite using the configured golden dataset (`backend/evals/golden.jsonl`).

### Run the evaluation gate

```bash
uv run python -m evals.gate
```

Executes the evaluation gate against `backend/evals/baseline.json` and the thresholds in `backend/evals/gate.toml`.

## Memory with Manners (Case 4)

- **Persistent storage:** Uses PostgreSQL 17 (`DATABASE_URL`) with LangGraph's `AsyncPostgresStore` (farmer facts under `("farmers", user_id)` and thread metadata under `("threads", user_id)`) and `AsyncPostgresSaver` (per-thread checkpoints), so facts and conversations survive restarts. Falls back to in-memory when `DATABASE_URL` is unset.
- **Farmer-stated facts only:** `save_farm_facts` saves `field_id`, `variety`, and `sowing_date` only when explicitly stated in the farmer's message (validated against FieldSat's `list_fields` and whole-word/substring checks, never guessed). Updating a field clears stale variety/date from the old field, and a deterministic `Saved:` / `Updated:` / `Cleared:` note is prepended to the reply.
- **Conversation & memory controls:**
  - Sidebar thread list, history reload, and delete (`GET/DELETE /threads/...`).
  - `DELETE /memory/{user_id}` (guarded by `X-API-Key` when `ADMIN_API_KEY` is set) erases all saved facts and threads for that farmer.
  - In-chat stretch commands: `"What do you remember about me?"` (`show_my_memory`) and `"Forget everything about me."` (`forget_my_memory`).

## Language layer (Sinhala, Case 7)

- **How it works:** `POST /chat` detects Sinhala script (`U+0D80–U+0DFF`) per message (`"si"` vs `"en"`), returning `language` in the response. Non-English messages are translated to English before the orchestrator so all agents and guardrails run unchanged, then translated back with a number and field-ID verification check (retrying once on mismatch, or returning the English answer with a short note). Protected tokens (`SL-PADDY-*`, `Bg` varieties, ISO dates, citation IDs) are masked before translation and restored verbatim. Original display turns (original Sinhala input and shown answer) are stored separately in the Store so reopening a thread from the sidebar restores the Sinhala conversation while keeping the agent checkpointer in English.
- **Glossary:** Editable 12-term English/Sinhala farm glossary at `backend/src/agrivibe/core/glossary.json`.
- **Modes (`language_mode` on `POST /chat`):**
  - `"translate"` (default): translates the final English answer back to Sinhala.
  - `"direct"` (stretch): instructs the Advisory Agent to write its recommendation directly in Sinhala and verifies its numbers against the gathered evidence.