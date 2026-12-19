# Extended AgriVibe Architecture

Only the **Gradio Frontend** (`:7860`) is exposed publicly. All other services (`backend`, `fieldsat`, `postgres`) communicate strictly inside the Docker Compose network.

```mermaid
flowchart LR
  User["Farmer Browser"] -->|"Public HTTP :7860"| FE["Gradio Frontend (timeout 180s)"]

  subgraph Internal["Docker Compose Internal Network (not public)"]
    FE -->|"Internal HTTP :8000"| BE["FastAPI Backend"]
    subgraph ChatFlow["ChatService + Case 7 LanguageLayer"]
      LL["LanguageLayer (detect si/en, mask/restore, glossary, number + purity check)"]
      ORCH["Orchestrator Agent + Guardrails"]
      SPEC["Specialists: Weather, Farm Context, Knowledge, Advisory"]
      LL -->|"English text"| ORCH
      ORCH --> SPEC
      ORCH -->|"English answer"| LL
    end
    BE --> ChatFlow
    SPEC -->|"Internal MCP :8001"| FS["FieldSat MCP Server"]
    BE -->|"Internal :5432"| PG["PostgreSQL 17: Store (farmers, threads, thread_display) + Checkpointer"]
  end

  LL -->|"Translation"| OAI["OpenAI API"]
  ORCH -->|"Reasoning & Moderation"| OAI
  SPEC -->|"Vector Search + Rerank"| PC["Pinecone"]
  FS -->|"Satellite NDVI"| COP["Copernicus Data Space"]
  FS -->|"Weather Forecast"| OM["Open-Meteo API"]
  BE -->|"Traces & Feedback"| LF["Langfuse"]
```

## Network & Port Summary

| Service | Port | Exposure (with `compose.prod.yaml`) | Purpose |
|---|---:|---|---|
| `frontend` | `7860` | **Public** (EC2 Security Group) | Gradio UI (`AGRIVIBE_TIMEOUT=180`) |
| `backend` | `8000` | Internal Compose network only | FastAPI, `LanguageLayer`, LangGraph agents |
| `fieldsat` | `8001` | Internal Compose network only | Live Copernicus + Open-Meteo MCP tools |
| `postgres` | `5432` | Internal Compose network only (`!reset []`) | `AsyncPostgresStore` (`farmers`, `threads`, `thread_display`) + `AsyncPostgresSaver` |
