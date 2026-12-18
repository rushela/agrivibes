# AgriVibe Language Layer — Lecturer Demo Guide (Case 7)

Start the stack (or run FieldSat on `:8001` and the backend on `:8000`), then run these scenarios against `POST /chat` (or type the messages in the Gradio UI at `http://localhost:7860`).

---

## (a) Sinhala Question — Translate Mode (`language="si"`)

**Input (UI or `curl`):**
```bash
curl -sS -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "SL-PADDY-MINNERIYA හි මේ සතියේ මතුපිට පොහොර යොදන්නද?", "user_id": "demo-farmer-1"}'
```

**Expected behaviour:**
- `language` is `"si"` and `language_mode` is `"translate"`.
- The question is translated to English using `backend/src/agrivibe/core/glossary.json` (`මතුපිට පොහොර` → `top-dressing`), while `SL-PADDY-MINNERIYA` is masked and kept verbatim.
- The same English specialists (`ask_weather_agent`, `ask_farm_context_agent`, `ask_knowledge_agent`, `ask_advisory_agent`) run unchanged.
- `answer` is returned in Sinhala with matching numbers, dates, and `SL-PADDY-MINNERIYA`.

---

## (b) Mixed Sinhala + English Message with a Field Name/ID

**Input:**
```bash
curl -sS -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Minneriya field එකට rain තියෙනවද?", "user_id": "demo-farmer-2"}'
```

**Expected behaviour:**
- Detector sees Sinhala script (`U+0D80–U+0DFF`) and returns `language: "si"`, even with English words (`"Minneriya field"`, `"rain"`).
- `save_requirements` resolves `field_id` to `SL-PADDY-MINNERIYA` unchanged.
- `answer` is in Sinhala with the rainfall figures from FieldSat.

*(By contrast, an ambiguous or non-Sinhala message such as `"ok"` or `"12345"` returns `language: "en"` and skips translation.)*

---

## (c) Number-Check Fallback (Tested Offline)

The number check verifies that every number, decimal, range, date, and `SL-*` field ID in the English answer survives translation (after normalizing Sinhala/Tamil digits to ASCII and ignoring citation bracket IDs). On mismatch or a dropped placeholder, it retries once and then falls back to the English answer with a short note.

**Run the automated tests demonstrating this:**
```bash
cd backend
uv run pytest tests/test_language.py -k "number_mismatch or missing_placeholder" -v
```

**Expected behaviour:**
- A fake translator that changes `"20 mm"` to `"25 mm"` (or drops `__TOKEN_0__`) triggers 1 retry, then returns `FALLBACK_NOTE` followed by the verified English answer.

---

## (d) Direct Mode vs. Translate Mode Side by Side

Send the same decision question with `"language_mode": "translate"` (default) vs. `"language_mode": "direct"`:

```bash
# 1. Translate mode (default): Advisory Agent writes English -> LanguageLayer translates back
curl -sS -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "SL-PADDY-MINNERIYA හි මේ සතියේ පොහොර යොදන්නද?", "user_id": "demo-compare-1", "language_mode": "translate"}'

# 2. Direct mode (stretch): Advisory Agent writes Sinhala directly; numbers checked against evidence
curl -sS -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "SL-PADDY-MINNERIYA හි මේ සතියේ පොහොර යොදන්නද?", "user_id": "demo-compare-2", "language_mode": "direct"}'
```

**Expected behaviour:**
- Both return `language: "si"` and call the same specialists (`tools_called`).
- `"translate"` runs `LanguageLayer` on the output (with glossary, number check, and script-purity check).
- `"direct"` injects the farm glossary into `ask_advisory_agent` (`return_direct=True`) and instructs it to write only in Sinhala + English letters. Both a **script-purity check** (rejecting foreign scripts like Hangul, Bengali, Cyrillic, CJK) and a **number check** against `findings` + `requirements` run on the reply. If either check fails, it retries once with a stricter prompt, then automatically falls back to the glossary-backed translate pipeline (and ultimately `FALLBACK_NOTE` + English if needed), so corrupted text is never returned.

---

## Case 1 Compatibility Check (Long-Term Memory in Sinhala)

**Input:**
```bash
curl -sS -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "මගේ කුඹුර SL-PADDY-MINNERIYA. මම Bg 300 වැපිරුවේ 2026-03-15.", "user_id": "demo-memory-si"}'
```

**Expected behaviour:**
- `SL-PADDY-MINNERIYA`, `Bg 300`, and `2026-03-15` are masked before translation and restored verbatim, so `save_farm_facts` stores the exact values without Sinhala corruption.
- Follow-up `"What do you remember about me?"` (or in Sinhala) recalls `SL-PADDY-MINNERIYA`, `Bg 300`, and `2026-03-15`.
