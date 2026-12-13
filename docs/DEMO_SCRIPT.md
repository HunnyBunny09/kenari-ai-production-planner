# Live demo script (unseen scenario) and rehearsal

Goal of the demo: show that the system reads the messages, re-plans by itself, explains why, asks a human for the risky
decisions, and that the planner can see everything - on a scenario we have never seen.

## A. Before the demo (do this the evening before and again 15 min before)

1. `.env` has `OPENAI_API_KEY` and `OPENAI_MODEL=gpt-6-luna`; double-click `check_openai.bat` -> must show `OK  gpt-6-luna`.
2. `python -m pytest -q tests` -> `11 passed`.
3. Close anything using ports 8090, 8100, 8501 (old simulator / service / dashboard windows).
4. Have open: this script, `docs/DESIGN.md` (diagrams), `docs/EVALUATION.md` (numbers).

## B. Start on the unseen scenario

Copy the scenario file into `scenarios\` (e.g. `scenarios\unseen.json`). Open Anaconda Prompt in `factory-sim`:
```
set SCENARIO=%CD%\scenarios\unseen.json
set ALLOW_RESET=0
start_all.bat
```
If the examiners run the clock: also `set MODE=auto` and `set DAY_SECONDS=<their value>` before `start_all.bat`.
(If they give a simulator URL instead of a file: edit `SIM_URL` in `.env`, start only the service and dashboard.)

Open http://localhost:8501, enter the **planner** key from `.env`.

## C. What to show and say (about 8-10 minutes)

**1. One sentence on the idea (30 s)**
> "The AI only reads and writes language. Every number - what to make, what to buy, overtime, expedites - is decided by a
> deterministic planning engine, checked by a validator and a simulator dry run, and anything that costs money needs a human."

**2. Day 1 - the header and the briefing (1 min)**
- Point at: cost so far, forecast late penalties, orders at risk, approvals pending, last re-plan time (vs 10 s target).
- Read the headline. Say: "If the LLM text arrives late, the code-written reasons are shown first - the plan never waits."

**3. Job queue (1 min)** - toggle *Only orders at risk*; pick one order and read its *Why* column (e.g. "material IC-WIFI" or
"capacity on S5"). Scroll to *Plan for the day, per station* - "this is exactly what each station runs tomorrow, in order".

**4. Materials (1 min)** - *Needs attention*: point at *Arrivals (promised->real)* - "the purchase order still says day X; the
supplier's email moved it, and we plan with the real day". Pick a material in the chart: blue = open orders, orange = incl.
expected new orders from history.

**5. Approvals (1 min)** - expedites / big buys / heavy overtime: "left out of the plan until I approve - safe default is no
extra spend". Approve one, reject one. Then **Submit today's plan**.

**6. Next days - re-plan by itself (2-3 min)** - after Submit the next day starts and the service re-plans automatically
(watch *Last re-plan*). On days with messages open **What changed**: the change log shows each message, what the system
understood (type, confidence) and **before -> after** (runs changed, order risk, forecast penalties).
> "S2 is down for about 2.5 days; the change log shows the minutes lost per day, the job queue shows which GW300 orders move."

**7. Machines (30 s)** - the station that is down/degraded, *back to full capacity: day N*, chart of capacity vs planned load.

**8. System tab (30 s)** - re-plan p50/p95 vs target, LLM calls and cost so far, every message with source and confidence.

**9. Security (1 min)** - log out, enter the **viewer** key: same screens, no buttons. Say how prompt injection is handled
(fenced as data, detector, quarantine until a human approves, allow-lists, validator). If practice controls are on, inject the
hostile template in the sidebar and show it appear under Approvals as *Suspicious message*.

**10. Results (1 min)** - open `docs/EVALUATION.md`: RM 215k vs baseline RM 329k (-35 %, within 0.3 % of perfect facts);
parser 100 % on development messages, **93.8 % on unseen holdout** (and rules only 37.5 %); 0 hallucinations; cost ~RM 0.17/month.
Mention one honest lesson from `docs/ISSUES_LOG.md` (e.g. #17: the 10 s target was missed until we published the plan first).

## D. If something goes wrong

| Symptom | What to do / say |
|---|---|
| OpenAI error / no internet | Keep going: messages are read by the rule parser and marked *needs human*; System tab shows LLM failures. "This is the designed fallback." |
| Dashboard says *service not reachable* | The service window crashed or is still starting - wait 10 s, or restart: `python -m uvicorn planner.service.app:app --port 8100` |
| "Engine plan failed validation - baseline rule plan in use" | Designed fallback; plan is still valid. Click *Re-plan now*. |
| Plan does not move to the next day | Manual mode advances only on **Submit today's plan**. In auto mode the service submits at 80 % of the day. |
| Port already in use | Close old windows (or restart the PC) and run `start_all.bat` again. |
| Everything else fails | Unattended run, still the full system: `python -m planner.runner unseen.json --policy engine-llm -v` (prints cost per day) |

## E. Rehearsal tonight (practice1, ~15 min) + screenshots

Run `start_all.bat` with the defaults (practice1, manual, practice controls on), log in with the planner key, then:
1. Day 1: look around. **Approve** the items, **Submit**.
2. Repeat *Submit* for days 2-5 (approve/reject as you like). Day 6 is the interesting day: S2 breakdown, rush order O0062,
   order change O0008, Pacific Asia delay (from day 5).
3. On day 6 take the screenshots below. Save them as PNG in `docs\screenshots\` with exactly these names.

| File | Tab / what must be visible |
|---|---|
| `01_header_briefing.png` | Top of the page on day 6: title, headline, the 6 metric boxes, briefing line |
| `02_approvals.png` | **Approvals** tab with at least 2 items and their Approve/Reject buttons |
| `03_what_changed.png` | **What changed** tab: change log (S2 breakdown, O0062, O0008) + *Before -> after* on the right |
| `04_job_queue.png` | **Job queue** with *Only orders at risk* ON (risk badges, progress, Why) |
| `05_job_queue_stations.png` | **Job queue**, scrolled down: *Plan for the day, per station* |
| `06_machines.png` | **Machines**: station cards (S2 DOWN) + chart with **S2** selected |
| `07_materials.png` | **Materials**: *Needs attention* table showing a promised->real arrival + the chart (pick IC-WIFI) |
| `08_system.png` | **System** tab: re-plan p50/p95, LLM calls/cost, messages table |
| `09_quarantine.png` | Sidebar *Practice: inject an event* -> *Hostile message* -> Inject; wait ~10 s; **Approvals** shows *Suspicious message* |
| `10_viewer.png` | Log in with the **viewer** key: same page, no Re-plan/Submit buttons in the sidebar |

Tip: Windows `Win + Shift + S` -> window snip; then paste into Paint and save as PNG with the name above.
