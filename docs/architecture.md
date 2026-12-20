# Extended AgriVibe Architecture

Only the **Gradio Frontend** (`:7860`) is exposed publicly. All other services (`backend`, `fieldsat`, `postgres`) communicate strictly inside the Docker Compose network.

## 1. High-Level System Architecture

```mermaid
flowchart TB
  F(["Farmer"]) -->|"Public HTTP :7860"| UI["Gradio Frontend (app.py, timeout 180s)"]

  subgraph Internal["Docker Compose Internal Network (not public)"]
    UI -->|"POST /chat, GET/DELETE /threads, POST /feedback (:8000)"| API["FastAPI Backend (main.py)"]

    subgraph Chat["ChatService & Case 7 Language Layer"]
      LL["LanguageLayer (core/language.py + core/glossary.json)"]
    end

    API --> LL
    LL -->|"English text (or direct-mode context)"| ORC["Orchestrator Agent + Guardrails (LangGraph)"]
    ORC <-->|"Per-turn state"| MEM[("Central State: requirements, findings, memory_update")]
    ORC -->|"list_fields"| FS["FieldSat MCP Server (:8001)"]
    ORC -->|"ask_weather_agent"| WX["Weather Agent"]
    ORC -->|"ask_farm_context_agent"| FC["Farm Context Agent"]
    ORC -->|"ask_knowledge_agent"| KN["Agri Knowledge Agent (FieldOracle)"]
    ORC -->|"ask_advisory_agent"| ADV["Advisory Agent"]

    WX -->|"MCP"| FS
    FC -->|"MCP"| FS

    API -->|"Threads & Memory APIs"| PG_STORE[("PostgreSQL 17 AsyncPostgresStore: farmers, threads, thread_display")]
    ORC <-->|"save_farm_facts, show/forget_my_memory"| PG_STORE
    ORC <-->|"Thread checkpoints"| PG_CKPT[("PostgreSQL 17 AsyncPostgresSaver")]
    LL -->|"Grounded answer (Sinhala or English)"| UI
  end

  LL -->|"Translation (OpenAI)"| OAI["OpenAI API"]
  ORC -->|"Reasoning & Moderation"| OAI
  FS -->|"Weather"| OM["Open-Meteo API"]
  FS -->|"Satellite NDVI"| COP["Copernicus Sentinel-2"]
  KN -->|"search + rerank"| PC[("Pinecone Index")]
  API -->|"Traces, scores, phone redaction"| LF["Langfuse (LANGFUSE_ENVIRONMENT=production)"]
```

## 2. Case 4 & Case 7 Request Flow (`ChatService.chat`)

```mermaid
flowchart LR
  IN["1. Farmer message (POST /chat)"] --> TH["2. record_thread (original title in threads store)"]
  TH --> DET["3. detect_language (U+0D80-U+0DFF -> si else en)"]
  DET -->|"si"| TR_IN["4a. mask_protected_tokens + translate_to_english (glossary.json)"]
  DET -->|"en"| ORCH["5. Orchestrator + Specialists + Guardrails (English)"]
  TR_IN --> ORCH
  ORCH -->|"translate mode"| TR_OUT["6a. translate_from_english + verify_numbers_and_fields + is_script_pure"]
  ORCH -->|"direct mode (ask_advisory_agent)"| DIR_CHK["6b. verify_direct_against_evidence + is_script_pure (fallback to 6a on fail)"]
  ORCH -->|"en"| DISP["7. record_display_turn (thread_display store)"]
  TR_OUT --> DISP
  DIR_CHK --> DISP
  DISP --> OUT["8. ChatResponse (answer, language, language_mode, tools_called, trace_id)"]
```

## 3. Network & Port Summary

| Service | Port | Exposure (with `compose.prod.yaml`) | Purpose |
|---|---:|---|---|
| `frontend` | `7860` | **Public** (EC2 Security Group) | Gradio UI (`AGRIVIBE_TIMEOUT=180`, `AGRIVIBE_BACKEND_MODE=lesson2`) |
| `backend` | `8000` | Internal Compose network only | FastAPI, `LanguageLayer`, LangGraph Orchestrator + 4 Specialists, Guardrails |
| `fieldsat` | `8001` | Internal Compose network only | Live Copernicus Sentinel-2 + Open-Meteo MCP server (`fieldsat.asgi:app`) |
| `postgres` | `5432` | Internal Compose network only (`!reset []`) | `AsyncPostgresStore` (`farmers`, `threads`, `thread_display`) + `AsyncPostgresSaver` |
