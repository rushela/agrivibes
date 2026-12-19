# AgriVibe Demo Video Script (6–7 Minutes)

**Target URL:** `http://<EC2_PUBLIC_IP>:7860` (deployed on AWS EC2 with `compose.yaml` + `compose.prod.yaml`).

---

## [0:00 – 0:45] Intro & Architecture
- Show the Gradio UI at `http://<EC2_PUBLIC_IP>:7860` and briefly show `docs/architecture.md`.
- Explain: Only port `7860` is public. `backend` (`8000`), `fieldsat` (`8001`, live Copernicus + Open-Meteo), and `postgres` (`5432`) run inside the private Compose network.
- Mention the two extensions: **Case 4 (Memory with Manners)** and **Case 7 (Language Layer — Sinhala)**.

---

## [0:45 – 2:30] Case 4: Memory with Manners
1. **Save stated facts (UI):**
   - Type: `My field is SL-PADDY-MINNERIYA, variety Bg 300, sown on 2026-10-02.`
   - Point out the deterministic `Saved:` note at the top of the reply.
2. **Reuse in a new chat (UI):**
   - Click **New chat**, then ask: `When is my first top-dressing due?`
   - Point out that `Bg 300` and `2026-10-02` are reused automatically without re-asking.
3. **Update replaces old (UI):**
   - Type: `Actually my variety is Bg 352.`
   - Show `Updated: variety Bg 300 → Bg 352.`
4. **Restart persistence (SSH terminal):**
   - Run `docker compose -f compose.yaml -f compose.prod.yaml restart backend`
   - Refresh the browser, click the previous thread in the sidebar, and ask `What do you remember about me?` → show both thread history and saved facts survived.
5. **Per-farmer isolation & admin `DELETE /memory/{user_id}` (SSH terminal):**
   - Note that the `lesson2` UI shares `farmer-001`, so run the internal `docker compose exec backend ...` isolation check (`farmer-101` vs. `farmer-102`) and `DELETE /memory/farmer-101` with `X-API-Key: $ADMIN_API_KEY` (as documented in `docs/deployment.md`).
   - Optionally show in-chat stretch command: `Forget everything about me.`

---

## [2:30 – 4:30] Case 7: Language Layer (Sinhala)
1. **Sinhala top-dressing question (UI):**
   - Type: `SL-PADDY-MINNERIYA හි මේ සතියේ මතුපිට පොහොර යොදන්නද?`
   - Open the collapsible *"Worked with N agents"* thought to show the same English specialists ran unchanged, and point out the Sinhala answer with matching dates, amounts, and `SL-PADDY-MINNERIYA`.
2. **Mixed Sinhala + English (UI):**
   - Type: `Minneriya field එකට rain තියෙනවද?`
   - Show `SL-PADDY-MINNERIYA` resolved and rainfall figures returned in Sinhala.
3. **Unsure/non-Sinhala input (UI):**
   - Type: `ok 12345` → treated as English.
4. **Sidebar reload & Stretch Direct Mode:**
   - Switch threads in the sidebar and click back to the Sinhala thread → show the original Sinhala text and answer are preserved (via `thread_display` store).
   - *(Optional terminal clip)* Show `curl` inside `docker compose exec backend` comparing `"language_mode": "translate"` vs `"direct"` (with script-purity & number checks).

---

## [4:30 – 5:30] Failure Scenario
- **Unregistered field in Sinhala (UI):**
  - Type: `SL-PADDY-GAL-OYA හි පොහොර යොදන්නද?`
  - Show that `save_farm_facts` refuses to save the unregistered field and replies in Sinhala listing known fields / asking to clarify.
- *(Alternative)* Mention `test_chat_number_mismatch_returns_english_with_note` in `test_language.py` for the fake-translator `"20 mm"` fallback.

---

## [5:30 – 6:15] Live Langfuse Trace & Wrap-Up
- Click 👍 on the last answer in Gradio.
- Switch to **Langfuse** (`https://cloud.langfuse.com`), filter by environment `production`, and open the latest `chat` trace:
  - Show the orchestrator + specialist spans, `guardrails` / `user_feedback` scores, and latency/tokens.
- Summarize: `TODO: <ACTUAL_TOTAL_DURATION>` — ready for questions.
