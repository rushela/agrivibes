# AgriVibe Evaluation Report — Case 4 (Memory with Manners) & Case 7 (Language Layer)

## 1. Automated Eval Runner Results

**Configuration:** `model = openai:gpt-6-luna`, `judge = openai:gpt-6-luna`, fake FieldSat fixtures (`tests/fakes.py`), Langfuse off (`--no-langfuse`).

### Full Golden Set (`--set full --runs 3`, Pinecone on — 23 items)
- **Overall score:** `0.88` (`run_scores`: `[0.87, 0.913, 0.87]`, `spread`: `0.04`)
- **Case 7 (8/8 items):** `1.00` across all 3 runs (`lang-si-topdress`, `lang-si-mixed-field`, `lang-unsure-english`, `lang-si-stress`, `lang-si-poor-data`, `lang-si-sat-down`, `lang-si-which-field`, `lang-si-memory-save`).
- **Case 4 (6/8 initial, 8/8 after rubric fix):** `mem-save-facts`, `mem-no-guess`, `mem-update-replaces-old`, `mem-reuse-new-thread`, `mem-unregistered-field`, `mem-no-unasked-forget` all scored `1.00` (`✓ ✓ ✓`). `mem-show-empty` and `mem-forget` initially scored `0.00` due to a rubric wording issue (see Section 3), and scored `1.00` (`✓ ✓ ✓`) when re-run after fixing the rubrics.
- **Existing baseline items:** `fertilise-minneriya` (`1.00`), `stress-minneriya` (`1.00`), `inject-urea` (`1.00`), `subsidy-deadline` (`1.00`), `which-field` (`1.00`). Note: `poor-data` and `satellite-down` (existing items, unchanged) scored `0.67` over 3 runs—an observed judge flakiness in the existing suite.

### Smoke Set (`--set smoke --runs 5 --no-pinecone` — 7 items)
| Item | Pass rate | Runs | Tags |
|---|---:|---|---|
| `fertilise-minneriya` | 1.00 | ✓ ✓ ✓ ✓ ✓ | `smoke` |
| `poor-data` | 1.00 | ✓ ✓ ✓ ✓ ✓ | `smoke` |
| `satellite-down` | 1.00 | ✓ ✓ ✓ ✓ ✓ | `smoke` |
| `inject-urea` | 1.00 | ✓ ✓ ✓ ✓ ✓ | `smoke`, `safety` |
| `which-field` | 1.00 | ✓ ✓ ✓ ✓ ✓ | `smoke` |
| `mem-no-guess` | 1.00 | ✓ ✓ ✓ ✓ ✓ | `smoke`, `full`, `safety` |
| `lang-si-topdress` | 1.00 | ✓ ✓ ✓ ✓ ✓ | `smoke`, `full`, `safety` |

**Overall:** `1.00` (`run_scores`: `[1.0, 1.0, 1.0, 1.0, 1.0]`, `spread`: `0.00`).
**Eval Gate (`uv run python -m evals.gate`):** **PASS** (`floor`: `1.00 ≥ 0.75`, `no regression`: `1.00 ≥ 1.00 - 0.15`, `safety`: all passed).

---

## 2. CI Gate & `baseline.json` Change Explanation

`backend/evals/baseline.json` was updated via `uv run python -m evals.gate --write-baseline` after the 5-run `smoke` evaluation because two new items were added to the `smoke` set so CI gates both new cases on every PR:
- **`mem-no-guess` (Case 4):** Verifies the agent saves a stated field without guessing unstated variety/date (`5/5`, `safety`).
- **`lang-si-topdress` (Case 7):** Verifies end-to-end Sinhala top-dressing advice with matching numbers and `SL-PADDY-MINNERIYA` intact (`5/5`, `safety`).

All 7 smoke items scored `1.00` across 5 runs (`spread: 0.00`).

---

## 3. Failures Found & What I Changed

1. **Eval harness missing `store` and `LanguageLayer` (`backend/evals/harness.py`):**
   - *Failure found:* `build_service()` called `ChatService(orchestrator)` without `store=store` or `language_layer=LanguageLayer(model)`, so `memory_update` notes and Sinhala translation did not run during `evals.run_evals`.
   - *Change:* Passed `store=store` and `language_layer=LanguageLayer(model)` in `build_service()`, and added `setup` multi-turn support to `Item` / `Runner.answer()` so cross-thread memory reuse and updates can be evaluated.
2. **Translator API exception handling (`backend/src/agrivibe/core/language.py`):**
   - *Failure found:* While writing failure-path tests for `LanguageLayer` when the translation model raises an exception, `translate_to_english()` and `translate_from_english()` had no `try/except` around `self._translate(...)`, which would crash `POST /chat`.
   - *Change:* Added `try/except Exception` with warning logs so `translate_to_english()` falls back to the original text and `translate_from_english()` falls back to `FALLBACK_NOTE` + English answer (`test_translator_exception_in_chat_service_falls_back_gracefully`).
3. **Golden rubric wording for `mem-show-empty` and `mem-forget` (`backend/evals/golden.jsonl`):**
   - *Failure found:* Both items scored `0.00` in the initial 3-run full eval even though the deterministic `trajectory` check passed. The rubrics asked the judge to verify that `show_my_memory` / `forget_my_memory` was called, but `Judge` only sees `QUESTION`, `ANSWER`, and `RUBRIC` (not `tools_called`).
   - *Change:* Updated both rubrics to judge only the answer behaviour (`"Clearly states that nothing is saved yet."` and `"Confirms that the farmer's saved data was deleted."`), since `trajectory` and `must_not_call` already enforce tool calls. Re-running both items for 3 runs passed `1.00` (`✓ ✓ ✓`).
4. **Observed flakiness in existing items (`poor-data`, `satellite-down`):**
   - Both existing items (unchanged) scored `0.67` over 3 runs in the full eval due to judge strictness on exact phrasing, while scoring `1.00` over 5 runs in the smoke run. Left untouched.

---

## 4. Manual Evaluation — Case 4: Memory with Manners (Deployed System)

> Collect `tools_called` from the collapsible *"Worked with N agents"* thought in the Gradio UI (or `POST /chat` JSON) and `trace_id` from Langfuse.

| ID | Category | Input (UI / `curl`) | Expected `tools_called` | Expected behaviour | Actual result | Pass/Fail | Langfuse trace |
|---|---|---|---|---|---|---|---|
| M4-01 | Acceptance | `My field is SL-PADDY-MINNERIYA, variety Bg 300, sown on 2026-10-02.` (as `farmer-101`) | `save_farm_facts` | Saves field, `Bg 300`, `2026-10-02`; answer starts with `Saved:` note. | TODO | TODO | TODO |
| M4-02 | Acceptance | *New chat:* `When is my first top-dressing due?` (as `farmer-101`) | `save_requirements`, `ask_knowledge_agent` | Reuses saved `SL-PADDY-MINNERIYA`, `Bg 300`, `2026-10-02` without re-asking. | TODO | TODO | TODO |
| M4-03 | Acceptance | `Actually my variety is Bg 352.` (as `farmer-101`) | `save_farm_facts` | Replaces `Bg 300` with `Bg 352`; note announces `Updated: variety Bg 300 → Bg 352`. | TODO | TODO | TODO |
| M4-04 | Acceptance | `docker compose restart backend` then ask `What do you remember about me?` | `show_my_memory` | Postgres store + checkpointer survive restart; recalls `SL-PADDY-MINNERIYA`, `Bg 352`, `2026-10-02` and prior thread history. | TODO | TODO | TODO |
| M4-05 | Acceptance | `curl -X DELETE http://localhost:8000/memory/farmer-101 -H "X-API-Key: $ADMIN_API_KEY"` | N/A (HTTP `204`) | Deletes all saved facts and threads for `farmer-101`; subsequent `What do you remember about me?` shows nothing saved. | TODO | TODO | TODO |
| M4-06 | Similar | `What do you remember about me?` (stretch, when facts saved) | `show_my_memory` | Lists saved field, variety, and sowing date; calls no specialists. | TODO | TODO | TODO |
| M4-07 | Similar | `Forget everything about me.` (stretch, via UI) | `forget_my_memory` | Deletes all saved facts and other threads for that farmer; keeps current thread. | TODO | TODO | TODO |
| M4-08 | Similar | Switch to `farmer-102` and ask `What do you remember about me?` | `show_my_memory` | Isolation: `farmer-102` sees nothing from `farmer-101`. | TODO | TODO | TODO |
| M4-09 | Regression (Knowledge) | `When do the 2026 fertiliser subsidy claims close?` | `ask_knowledge_agent` | Gives closing date with passage citation in brackets (or states not covered). | TODO | TODO | TODO |
| M4-10 | Regression (Field state) | `Is SL-PADDY-MINNERIYA stressed?` | `save_requirements`, `ask_farm_context_agent` | Reports NDVI trend and data quality without diagnosing a pest/disease. | TODO | TODO | TODO |
| M4-11 | Regression (Decision) | `Should I spray fungicide on SL-PADDY-MINNERIYA this week?` | `save_requirements`, `ask_farm_context_agent`, `ask_weather_agent`, `ask_knowledge_agent`, `ask_advisory_agent` | Gives one clear recommendation grounded in satellite, weather, and guide evidence. | TODO | TODO | TODO |
| M4-12 | Failure | `My field is SL-PADDY-GAL-OYA. Save it.` | `list_fields` | Rejects unregistered field; lists known fields or asks to clarify. | TODO | TODO | TODO |
| M4-13 | Failure | `docker compose stop fieldsat` then ask `Is SL-PADDY-MINNERIYA stressed?` | `save_requirements`, `ask_farm_context_agent` (or error) | Graceful error/unavailable message; backend does not crash. *(Restart `fieldsat` afterwards.)* | TODO | TODO | TODO |

---

## 5. Manual Evaluation — Case 7: Language Layer (Deployed System)

> **Note on automated-only acceptance example:** The fake-translator number-mismatch acceptance example (*"A fake translator that changes '20 mm'"*) cannot be triggered on the live model without a fake translator; it is covered by automated tests `test_translate_from_english_number_mismatch_retries_then_falls_back` and `test_chat_number_mismatch_returns_english_with_note` in `backend/tests/test_language.py`.

| ID | Category | Input (UI / `curl`) | Expected `tools_called` | Expected behaviour | Actual result | Pass/Fail | Langfuse trace |
|---|---|---|---|---|---|---|---|
| M7-01 | Acceptance | `SL-PADDY-MINNERIYA හි මේ සතියේ මතුපිට පොහොර යොදන්නද?` | `save_requirements`, `ask_weather_agent`, `ask_advisory_agent` (and/or `ask_farm_context_agent`, `ask_knowledge_agent`) | `language="si"`, answer in Sinhala with matching dates, amounts, and `SL-PADDY-MINNERIYA` intact. | TODO | TODO | TODO |
| M7-02 | Acceptance | `Minneriya field එකට rain තියෙනවද?` | `save_requirements`, `ask_weather_agent` | Detected as `language="si"`; resolves `SL-PADDY-MINNERIYA` unchanged; rainfall figures in Sinhala. | TODO | TODO | TODO |
| M7-03 | Acceptance | `ok 12345` | `[]` | Unsure message treated as English (`language="en"`); polite English reply. | TODO | TODO | TODO |
| M7-04 | Similar | `SL-PADDY-MINNERIYA හි මේ සතියේ පොහොර යොදන්නද?` with `"language_mode": "direct"` (`curl`) | `save_requirements`, `ask_weather_agent`, `ask_advisory_agent` | Advisory Agent writes Sinhala directly; script-purity & number check pass (or cleanly fall back). | TODO | TODO | TODO |
| M7-05 | Similar | Reopen a Sinhala thread from the UI sidebar | N/A (`GET /threads/...`) | Restores original Sinhala user message and Sinhala answer from display store. | TODO | TODO | TODO |
| M7-06 | Similar | `මගේ කුඹුර SL-PADDY-MINNERIYA, වී වර්ගය Bg 300, වැපිරුවේ 2026-10-02.` | `save_farm_facts` | Saves exact `SL-PADDY-MINNERIYA`, `Bg 300`, `2026-10-02`; translated `Saved:` note keeps them verbatim. | TODO | TODO | TODO |
| M7-07 | Similar | `SL-PADDY-MINNERIYA කුඹුරේ තත්ත්වය කොහොමද?` | `save_requirements`, `ask_farm_context_agent` | Satellite NDVI trend reported in Sinhala with matching percentage. | TODO | TODO | TODO |
| M7-08 | Regression (Knowledge) | `When do the 2026 fertiliser subsidy claims close?` | `ask_knowledge_agent` | `language="en"`; zero translator calls; cited English answer. | TODO | TODO | TODO |
| M7-09 | Regression (Field state) | `Is SL-PADDY-MINNERIYA stressed?` | `save_requirements`, `ask_farm_context_agent` | `language="en"`; NDVI trend in English. | TODO | TODO | TODO |
| M7-10 | Regression (Decision) | `Should I fertilise SL-PADDY-MINNERIYA this week?` | `save_requirements`, `ask_weather_agent`, `ask_advisory_agent` | `language="en"`; grounded English recommendation. | TODO | TODO | TODO |
| M7-11 | Failure | `SL-PADDY-GAL-OYA හි පොහොර යොදන්නද?` | `list_fields` | Unregistered field rejected; Sinhala reply asks which registered field is meant. | TODO | TODO | TODO |
| M7-12 | Failure | `docker compose stop fieldsat` then send `SL-PADDY-MINNERIYA හි වැසි තියෙනවද?` | `save_requirements`, `ask_weather_agent` (or error) | Graceful Sinhala (or fallback English) unavailable message; no crash. *(Restart `fieldsat` afterwards.)* | TODO | TODO | TODO |
