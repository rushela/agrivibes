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

```bash
cp .env.example .env
docker compose up -d --build
```

The app runs at http://localhost:7860.

## Tests

```bash
cd backend && uv run pytest
cd frontend && uv run pytest
cd fieldsat && uv run pytest
```

## Language layer (Sinhala)

- **How it works:** `POST /chat` detects Sinhala script (`U+0D80–U+0DFF`) per message (`"si"` vs `"en"`), returning `language` in the response. Non-English messages are translated to English before the orchestrator so all agents and guardrails run unchanged, then translated back with a number and field-ID verification check (retrying once on mismatch, or returning the English answer with a short note). Protected tokens (`SL-PADDY-*`, `Bg` varieties, ISO dates, citation IDs) are masked before translation and restored verbatim. Original display turns (original Sinhala input and shown answer) are stored separately in the Store so reopening a thread from the sidebar restores the Sinhala conversation while keeping the agent checkpointer in English.
- **Glossary:** Editable 12-term English/Sinhala farm glossary at `backend/src/agrivibe/core/glossary.json`.
- **Modes (`language_mode` on `POST /chat`):**
  - `"translate"` (default): translates the final English answer back to Sinhala.
  - `"direct"` (stretch): instructs the Advisory Agent to write its recommendation directly in Sinhala and verifies its numbers against the gathered evidence.
