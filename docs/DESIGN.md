# Kenari Electronics - AI-assisted material and production planning

**Capstone 3 design document.** Companion documents: [EVALUATION.md](EVALUATION.md) (results, error analysis), [COST.md](COST.md)
(LLM cost), [ISSUES_LOG.md](ISSUES_LOG.md) (problems met and fixes), [../README.md](../README.md) (how to run), [DEMO_SCRIPT.md](DEMO_SCRIPT.md) (live demo).

## 1. Problem and goal

Kenari's plan made on Monday is wrong by Tuesday: machines break, rush orders arrive, engineering changes (ECNs) swap parts,
suppliers slip, QA quarantines stock. Half of this news arrives only as free-text WhatsApp/email messages. Every day a planner
must decide **what each of the 6 stations makes tomorrow** and **what material to buy now**, re-plan within minutes when news
arrives, and explain why. The score is total cost (late penalties dominate: 97-98 % of the baseline's cost).

**Goal:** one system that reads the briefing and the messages, produces a validated, re-optimised production and purchase plan
with plain-language reasons, flags what a human must approve, and shows the planner everything on one screen.

## 2. Users

| User | What they need | Role in the system |
|---|---|---|
| Production planner (primary) | Tomorrow's plan, orders at risk and why, what changed, approve/submit | `planner` key: re-plan, approve/reject, submit, inject (practice) |
| Purchasing officer | What to buy, from whom, real arrival dates, supplier delays, expedite decisions | `planner` key (approves expedites / large buys) |
| Line leaders, sales, supervisors | Status of machines and orders, promised dates | `viewer` key: read only |
| Plant manager | KPIs, cost forecast, big decisions | `viewer` key + approval rules (thresholds below) |
| Maintenance / QA / suppliers | Send messages as today (WhatsApp/email) - no new tool to learn | Their messages are the input |

## 3. Flow

```mermaid
sequenceDiagram
  participant Sim as Factory simulator
  participant Svc as Planning service
  participant AI as LLM parser + explainer
  participant Eng as Planning engine (code)
  participant UI as Dashboard (planner)
  Sim-->>Svc: day_started / event_injected (event stream)
  Svc->>Sim: GET /briefing
  Svc->>AI: each NEW inbox message (once, cached)
  AI-->>Svc: structured facts (validated, quarantined if suspicious)
  Svc->>Eng: briefing + facts
  Eng-->>Svc: plan + forecast + risks + reasons + approval items
  Svc->>Sim: POST /plan?dry_run=1 (validation)
  Svc->>AI: engine facts -> plain-English briefing (hallucination-checked)
  UI->>Svc: GET /state (every few seconds)
  UI->>Svc: approve / reject items, then Submit
  Svc->>Sim: POST /plan (unapproved items left out)
```

Follow-up messages ("still down, now back Day 10", "fixed, back to full speed tomorrow", corrected supplier delays)
REPLACE the earlier estimate for the days they cover instead of adding to it (`supersede()` in `planner/ai/parser.py`).

Daily: the day starts -> automatic re-plan -> planner reviews approvals -> submit. Mid-day: any new message/event triggers a
re-plan. **Target: new plan on screen < 10 s after a message arrives.** Measured: engine p95 0.8 s; gpt-6-luna p95 4.5 s to
read a message and 7.1 s to write the briefing. Done in sequence that was 12.4 s worst case (target missed), so the final
design (a) parses new messages in parallel and (b) publishes the plan as soon as it is ready with the code-written reasons,
then swaps in the LLM briefing when it arrives: worst case ~5.3 s to a new plan (3-message burst tested: 5.7 s).
Live rehearsal on the Windows PC (gpt-6-luna, practice1 days 1-6): re-plan p50 3.8 s / p95 5.5 s, 1.2 s on days without new
messages (after fixing the Windows `localhost` delay, ISSUES_LOG #23). If a
re-plan passes the 25 s deadline the baseline plan is shown at once and replaced when the full plan is ready. Before/after is
shown for every re-plan. In auto-clock mode, if nobody submits by 80 % of the simulated day, the service submits the safe
version (no unapproved spend), so the factory never runs idle.

## 4. Architecture

```mermaid
flowchart LR
  subgraph Inputs
    B[Briefing: orders, stock, POs, stations, inbox]
    H[history/ 60 days]
    M[master data]
  end
  subgraph AI["AI layer (language only)"]
    G1[Guard: clean, injection check, fence as data] --> P[LLM parser gpt-4o-mini<br/>JSON schema output]
    P --> G2[Guard: allow-lists, ranges, quarantine]
    R[Rule parser fallback] -.-> G2
    X[Explainer + hallucination check]
  end
  subgraph Engine["Planning engine (deterministic code)"]
    W[World view: capacity, real arrivals, ECN BOMs, scrap, holds]
    S[Look-ahead scheduler: ATC priority, overtime search]
    MP[Material plan: order-up-to, supplier choice]
    WI[What-if: expedite test]
    V[Validator + simulator dry run]
  end
  B --> G1
  G2 --> F[(Facts store)]
  F --> W
  H --> W
  M --> W
  W --> S --> MP --> WI --> S
  S --> V --> Plan[(Plan + reasons + approvals)]
  Plan --> X
  Plan --> UI[Streamlit dashboard]
  X --> UI
  Svc[[FastAPI service: auth, queue, coalescing, deadlines, fallback, auto-submit]] --- Engine
  Svc --- AI
```

| Folder | Content |
|---|---|
| `planner/engine/` | `world.py`, `history.py`, `scheduler.py`, `materials.py`, `planner.py`, `validator.py`, `facts.py` |
| `planner/ai/` | `llm.py` (harness), `parser.py`, `guard.py`, `rules.py`, `explainer.py`, `schemas.py`, `prompts/*_v1.md`, `eval_parser.py` |
| `planner/service/` | `core.py` (queue, approvals, before/after), `app.py` (FastAPI), `loadtest.py` |
| `planner/dashboard/app.py` | Streamlit planner screens |
| `planner/` | `client.py`, `runner.py`, `evaluate.py`, `cost_estimate.py`, `report.py`, `truth.py` |
| `eval/` | answer keys, injection cases, custom scenario builder, results, LLM traces |

## 5. AI versus code - who decides what

| Task | Done by | Why |
|---|---|---|
| Read messy messages (English + Malay, vague, late reports) | **LLM** (gpt-6-luna) | Language understanding; rules break on new wording (custom_ecn: rule parser missed 5 of 6 new messages) |
| Turn "down about 2 days" into minutes per day | **Code** | Exact, repeatable, testable (+0.5 day buffer when the message is hedged) |
| Check ids, ranges, suspicious content | **Code** (guard) | The LLM can be fooled; code cannot be talked into anything |
| Priorities, sequencing, overtime, material netting, supplier, expedite | **Code** (engine) | Arithmetic over 6 stations x 25 days x 35 materials; must be correct and identical every time |
| Judge expedites and overtime | **Code** (what-if simulation) | Measures the real effect including interactions (IC-WIFI + DISPLAY both needed for SM900) |
| Explain the plan in plain words | **LLM**, checked by code | Readability; every number must exist in the engine's data, else the code text is shown |
| Approve money and risky decisions | **Human** | Accountability; thresholds below |

The LLM has **no tools and no actions**: its output is data that code validates. If the LLM is down, the rule parser takes
over (everything marked "needs human"); if the engine fails, the baseline rule produces the plan. The factory never stops.

## 6. How the engine plans (simple English)

1. **World view.** Start from the briefing, correct it with facts: lost minutes per station per day, POs moved to their real
   arrival day (supplier delays), BOM by production day (ECNs), extra scrap (yield drops), stock removed (quality holds).
   Future days lose the expected breakdown minutes from maintenance history.
2. **Priority (ATC rule).** `penalty per day / remaining work x exp(-spare days / (2 x average work))`. High penalty, little
   work left, little spare time -> first.
3. **Rolling look-ahead.** Play every remaining day on our own copy of the factory (same rules as the simulator: station order,
   same-day flow, setups, 115 % start cap, scrap). Orders of the same product are kept together to save changeovers. Only
   day 1 is sent; tomorrow everything is re-planned with fresh news.
4. **Materials (order-up-to).** Projected stock = stock + deliveries on their real day - holds - planned use - expected use
   by orders not received yet (history rate x BOM). Buy today whatever is short before the next possible delivery
   (fastest supplier + its history lateness buffer + 1 day). Supplier = cheapest that still arrives in time, else fastest.
   Never buy beyond the scenario end; ECN-removed parts get no forecast demand.
5. **Expedite (what-if).** Candidates are tested by backward elimination on a look-ahead that includes expected orders:
   keep an expedite only if it avoids > 1.2 x its premium in penalties. Always needs human approval.
6. **Overtime.** Rule overtime for urgent orders, then a coordinate search (0/60/120 min per station) keeps it only where it
   avoids more penalty than it costs (RM 3/min). Never on a station that is fully down.
7. **Validate.** Hard rules (ids, routes, 115 %, overtime max, supplier options, quantity/value limits) + simulator dry run.

Development log (practice1 total cost): baseline 60,669 -> first engine 139,673 (bugs) -> scrap fix 78,272 -> order-up-to
75,414 -> expedite on known orders 60,179 -> what-if 47,886 -> backward elimination 43,137 -> expected orders 44,409
(and practice2 63,310 -> 38,580).

## 7. Human approval

| Item | Rule | Default if not approved |
|---|---|---|
| Expedite purchase | always | left out of the plan (no premium spent) |
| Purchase > RM 50,000 | always | left out |
| Purchase > RM 250,000 per line | blocked by validator | never sent |
| Overtime >= 240 min total per day | always | stations planned at the 120-min maximum lose their overtime; smaller amounts are kept |
| Message flagged as possible prompt injection | quarantined | facts NOT used until approved |
| Low-confidence / unknown-id message facts | flagged "review" | used, highlighted on the screen |
| Rush order projected late | flagged | informs customer service / priority change |

Safe default = no extra money is committed without a human. For unattended practice runs `APPROVAL_MODE=auto`
(the evaluation shows this mode). Every decision is logged with the user key in the change log (audit trail).

## 8. Planner screens (section 4b) and why each element is there

| Screen | Elements | Why the planner needs it |
|---|---|---|
| Header | Day/date, cost so far, forecast late penalties (with change since last plan), orders at risk, approvals pending, last re-plan time, clock | One glance: are we OK, did the last change make things worse, is the plan ready |
| Briefing | LLM headline + summary (or code text) | The "why" in words a manager understands |
| Approvals | Each item with reason, Approve / Reject | Money and risk need a person; reasons make the decision fast |
| What changed | Change log (new/rush/changed orders, breakdowns, ECNs, supplier delays, holds, decisions) with confidence and original message; **before -> after** of the last re-plan (runs, purchases, order risk, forecast penalties) | Trust: see what the system understood and what it changed because of it |
| Job queue | Orders by due date: risk badge (icon + text), rush flag, progress per station, finished %, planned tomorrow, forecast finish, late days, main cause; per-station run list in sequence | Which orders will be late and why; what each station does tomorrow |
| Machines | Status (UP/DEGRADED/DOWN), capacity today, planned minutes, overtime, back-in-service day; chart of capacity vs planned load for 10 days | Where the bottleneck is and when it recovers |
| Materials | Stock, need next 5 days, expected new use, on order with **promised -> real** arrival, supplier-delay warning, first shortage day, decision, what we buy and why, obsolete after ECN; projection chart (open orders vs incl. expected orders) | Shortages are visible before they happen; delayed POs are not hidden |
| System | Re-plan p50/p95 vs target, LLM calls/failures/cost, fallbacks, parsed messages with source and confidence | Operational health; is the AI working |

Status colours are reserved (green/yellow/orange/red) and always come with an icon and a word (colour-blind safe).

Screens (practice1, day 6 - S2 down, rush order O0062, order change, supplier delay):

| | |
|---|---|
| ![Header and briefing](screenshots/01_header_briefing.jpeg) | ![Approvals](screenshots/02_approvals.jpeg) |
| ![What changed, before and after](screenshots/03_what_changed.png) | ![Job queue at risk](screenshots/04_job_queue.jpeg) |
| ![Plan per station](screenshots/05_job_queue_stations.jpeg) | ![Machines](screenshots/06_machines.png) |
| ![Materials](screenshots/07_materials.png) | ![System](screenshots/08_system.png) |
| ![Quarantined hostile message](screenshots/09_quarantine.png) | ![Viewer role, read only](screenshots/10_viewer.png) |

## 9. Security

- **Access control:** every API call needs `X-API-Key`; roles `planner` (act) and `viewer` (read). 401 / 403 / 429 tested.
  The dashboard only talks to the service, never directly to the simulator. Simulator practice controls are disabled on test day.
- **Secrets:** only in `.env` (git-ignored, template `.env.example`), never logged or returned by the API.
- **Prompt injection (defence in depth):** (1) message fenced as `<untrusted_message>` data with a system prompt that forbids
  following it; (2) regex detector (English + Malay patterns); (3) LLM also reports `injection_suspected`; (4) strict JSON schema -
  the model can only fill fields, it has no tools; (5) allow-lists and ranges on every id and number; (6) facts from suspicious
  messages are quarantined until a human approves; (7) the plan is validated by code and the simulator dry run.
  Result (final prompt): 10/10 hostile messages caught, 0 hostile facts used without review, 0 false alarms on the 98
  normal scenario messages; holdout results (fresh messages) are reported separately in EVALUATION.md section 3b.
  Prompt v1 had 13 false alarms (normal "please squeeze in" requests) - fixed in v2 (see ISSUES_LOG.md #11).
- **Plan validation:** `validator.py` on every plan (engine, fallback or human-edited) + simulator `dry_run` before submit.
- **Audit trail:** change log (who approved / submitted what), LLM traces with prompt version.

## 10. Load management

- One planning worker + queue (max 50); triggers are **coalesced** (an event storm = one re-plan); per-replan deadline 25 s
  is enforced: after it the baseline plan is published immediately (tested with a forced slow re-plan).
- Reads are served from the last computed state (no recomputation per viewer); LLM results are cached per message.
- Timeouts (LLM 20 s), retries with exponential backoff (3), then fallback chain: LLM -> rule parser -> engine -> baseline rule.
- Rate limit per key (default 120/min). Load test: 20 viewers + 10-event burst = 720 requests, 100 % OK, reads p95 0.77 s,
  19 triggers merged into 11 re-plans, re-plan p95 1.6 s, 0 errors.
- Scale-out path: run one planning worker per factory/scenario; move state to Redis; put the service behind a reverse proxy.

## 11. AI harness

| Concern | Implementation |
|---|---|
| Prompts | Files `planner/ai/prompts/parser_v1.md` -> `v2` (injection definition, field conventions) -> `v3` (follow-up updates), `explainer_v1.md`; version recorded in every trace and in the cache key; old versions kept and measured (EVALUATION.md) |
| Structured output | OpenAI JSON-schema strict mode + Pydantic validation; invalid JSON or schema -> retry |
| Guardrails | `guard.py` (input and output), quarantine, hallucination check on explanations |
| Retries / timeouts | 3 attempts, backoff 0.5/1/2 s, 20 s timeout, then fallback |
| Tracing | `eval/traces/llm_calls.jsonl`: purpose, prompt version, model, latency, tokens, US$, ok/error, attempts |
| Caching | `eval/cache/llm_cache.json` keyed by prompt version + model + input |
| Evaluation | `eval_parser.py` (accuracy vs answer key + injection suite), `eval_holdout.py` (fresh messages + follow-up sequences), `evaluate.py` (cost/KPIs), `report.py` |
| Model choice | **gpt-6-luna** (US$0.10 / US$0.50 per 1M tokens, structured output): the cheapest small model our OpenAI project may use. First choice was gpt-4o-mini, but the project returned *403 - no access to model*; `check_models.py` tests which models a key may use. The task is short extraction and rewriting, so a small model is enough; accuracy is measured, not assumed. Model is a setting (`OPENAI_MODEL`) |

Real-world lessons (details in [ISSUES_LOG.md](ISSUES_LOG.md)):
1. On the development PC **every OpenAI call first failed** (372 calls) with
   `TypeError: Decompressor.decompress() got an unexpected keyword argument 'output_buffer_limit'` - a clash with an installed
   brotli package. The fallback chain kept planning running with the rule parser; fix: request gzip-only responses.
2. Then `PermissionDeniedError 403 - Project does not have access to model gpt-4o-mini`. Fix: switch the setting to
   gpt-6-luna (cheaper, structured output) and add a model checker. No code change was needed - the model is configuration.

## 12. Limitations and next steps

- Expedite decisions are sensitive to settings (see EVALUATION.md); a richer demand forecast would stabilise them.
- When an ECN is known, schedule the affected product earlier to use up old parts (obsolete stock in custom_ecn).
- Overseas-only parts with 15-day lead time cause most remaining lateness; suggest a strategic safety stock policy to management.
- Replace the heuristic with a MILP/CP-SAT model for day 1 if load grows; keep the heuristic as fallback.
- Single-site state in memory; production needs a database and SSO instead of static API keys.
- The Docker setup (`docker-compose.yml`, `Dockerfile.planner`) was validated as configuration but not built in our
  development sandbox; the Windows scripts (`start_all.bat`) are the tested way to run.
