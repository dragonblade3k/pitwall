# Pit Wall: a multi-agent F1 race strategist

CSCI 599 Assignment 4 (capstone), Shantanu Sirjoshi, solo.

**Try it:** [live demo](https://pitwall-strategist-861896455052.us-west1.run.app/?demo) (pick a team, press "Try it as a guest", no account needed) · [8 minute video and screenshots](https://dragonblade3k.github.io/pitwall/)

### Public demo and cost controls

| Control | Where |
|---|---|
| Guest sandboxes: each guest acts as one team, walled off from the real team and other guests; calls are shown on screen, never sent to Telegram | `pitwall/web/app.py` (`guest_login`, `is_guest`, guest branch in `approve`) |
| AI budget: 5 full calls per guest per hour, 50 per day across all guests (replays and instant checks use no LLM) | `pitwall/common/store.py` (`guest_limit`) |
| Guest data deletes itself after 2 days (Firestore TTL on `expires_at`) | `deploy/setup-cutoff.ps1` |
| $5/month budget alert; at 100% the site redirects to the static showcase and runs nothing, at 200% it goes offline | `pitwall/ops/cutoff.py`, `deploy/setup-cutoff.ps1`, test with `deploy/cutoff-test.ps1` |
| One instance max for the web service | `gcloud run services update pitwall-strategist --max-instances 1` |

Pit Wall is a team's strategy screen for a Formula 1 race. A team signs in, picks a real 2024 race and watches it replay **as if live**, lap by lap with a running race clock. When something happens (safety car, VSC, red flag, rain, or the plan stops being the best), the agents produce a pit call on their own, the head of strategy has until pit entry to approve it, and only then is it sent to that car's race engineer. Three agents, each its own Cloud Run service, coordinate over the **A2A protocol (v1.0, JSON-RPC binding, official `a2a-sdk`)**:

| Agent | Service | Job |
|---|---|---|
| Strategist | `pitwall-strategist` | Orchestrates the run, plans, verifies and revises the plan, writes the brief, owns the approval surface (web UI) and publishing |
| Telemetry analyst | `pitwall-telemetry` | Pulls real timing data from OpenF1, fits tyre degradation, pit loss, tyre life and race state at the decision lap, with no look-ahead |
| Rules analyst | `pitwall-rules` | Agentic RAG over regulations, circuit notes, team notes, race control and weather; returns constraints with verified citations |

The replay never shows the agents anything after the current lap: timing comes from the end of the previous lap, race control messages from the current lap.

State lives in **Firestore**, so memory survives restarts and redeploys. Models: **NVIDIA NIM** (`nemotron-3.5-lightning-30b-a3b`, fallback `nemotron-3-ultra-550b-a55b`).

## Architecture

```
 Browser (team login)                          Telegram: car 1 / car 2 race engineer groups
      |                                                                ^
      v                                                                |
 +------------------- pitwall-strategist (Cloud Run) -----------------+--+
 | FastAPI UI + API -> strategist.run_strategy                           |
 |   memory: profile + circuit calibration (Firestore)                   |
 |   A2A message/send ---------------------+------------------+          |
 |   planner (LLM) <-> verifier (race simulator), up to 3 iterations     |
 |   brief (LLM) -> output filter -> awaiting human approval -> publisher|
 +---------------------------------------- | ---------------- | --------+
                                          v                  v
        pitwall-telemetry (A2A)                    pitwall-rules (A2A)
        OpenF1 API (allowlisted, cached)           BM25 over kb/*.md + team notes + race control
        degradation fit, tyre life from            plan queries -> retrieve -> quarantine -> judge
        last year's race, pit loss, weather        -> re-query (<=3 rounds) -> cited answer
                     \                                  /
                      +------------ Firestore ---------+
         runs, profiles, calibration, predictions, notes, rate limits
```

**Why this topology.** The three jobs need different permissions and different failure handling. Telemetry is the only service allowed to reach OpenF1, rules is the only one that reads user-submitted notes, and only the strategist can publish, so splitting them into services turns those boundaries into deployment boundaries (separate processes, a bearer token on every A2A call, per-purpose egress allowlists). Cloud Run gives each an HTTPS endpoint for A2A with scale to zero; Firestore is the system of record because Cloud Run instances are disposable. Strategy math is deterministic code (the simulator), so the LLM proposes and explains while the simulator checks; that split is what makes self-correction meaningful.

## Capability-to-Code Map

| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |
|---|---|---|---|---|
| Advanced Feature 1 | Multi-agent collaboration over A2A | {{pitwall/common/a2a_util.py:build_agent_app}}, {{pitwall/common/a2a_util.py:call_agent}}, {{pitwall/agents/telemetry.py:app}}, {{pitwall/agents/rules.py:app}} | `build_agent_app()`, `call_agent()` | Official `a2a-sdk` 1.4.1, protocol 1.0, JSON-RPC; agent cards at `/.well-known/agent-card.json`; 3 separate Cloud Run services |
| Advanced Feature 2 | Multi-step planning with self-correction | {{pitwall/agents/strategist.py:run_strategy}}, {{pitwall/common/racemodel.py:evaluate_plan}}, {{pitwall/common/racemodel.py:best_plans}} | `run_strategy()` planner/verifier loop | LLM plan -> simulator verdict (rules, tyre life, gap to best) -> revise, max 3; also re-plans when the driver's observed degradation contradicts the fitted model (`world_mismatch`) |
| Advanced Feature 3 | Agentic RAG with iterative retrieval and citations | {{pitwall/agents/rules.py:research}}, {{pitwall/agents/rules.py:BM25}} | `research()` | Query planning, BM25 retrieval, injection quarantine, sufficiency judge, re-query up to 3 rounds; citations not retrieved this run are dropped in code |
| Advanced Feature 4 | Human-in-the-loop approval | {{pitwall/web/app.py:approve}}, {{pitwall/web/app.py:reject}}, {{pitwall/agents/publisher.py:publish}}, {{pitwall/common/guards.py:verify_approval}} | `approve()`, `publish()` | Web UI approve/reject (password-protected); HMAC approval token bound to the exact brief text; rejections are remembered |
| Advanced Feature 5 | Long-term memory across sessions | {{pitwall/common/store.py:FirestoreStore}}, {{pitwall/agents/strategist.py:debrief}}, {{pitwall/agents/strategist.py:get_calibration}}, {{pitwall/agents/strategist.py:get_profile}} | `FirestoreStore`, `debrief()` | Profile (driver, risk style, rejections) and per-circuit calibration learned by grading past calls against the real race; survives restart and redeploy |
| Guardrail 1 | Input validation and injection refusal | {{pitwall/common/guards.py:validate_question}}, {{pitwall/web/app.py:RunRequest}} | `validate_question()` | Length cap, control chars, 12 injection patterns, pydantic ranges |
| Guardrail 2 | Untrusted-content quarantine and demotion | {{pitwall/common/guards.py:screen_untrusted}}, {{pitwall/agents/strategist.py:run_strategy}} | `screen_untrusted()` | Injected retrieved text never reaches a model; claims sourced only from user notes cannot be constraints or citations |
| Guardrail 3 | Output filtering and brief/plan consistency | {{pitwall/common/guards.py:filter_brief}}, {{pitwall/common/guards.py:check_brief_matches_plan}}, {{pitwall/common/guards.py:template_brief}} | `filter_brief()` | Drops links, secrets and unretrieved citations; brief must state the verified pit laps and compounds or it is regenerated, then templated |
| Guardrail 4 | Permission scoping | {{pitwall/common/guards.py:check_url}}, {{pitwall/common/a2a_util.py:_BearerAuth}}, {{pitwall/agents/publisher.py:publish}} | `check_url()`, `_BearerAuth` | Egress allowlist per purpose; A2A bearer token; Telegram recipient allowlist (owner chat plus one group per race engineer, car 1 and car 2); publishing only with an approval token |
| Guardrail 6 | Team scoping (per team logins) | {{pitwall/web/app.py:login}}, {{pitwall/web/app.py:team_of}}, {{pitwall/web/app.py:_own}}, {{pitwall/web/app.py:_check_driver}}, {{pitwall/agents/rules.py:load_notes}} | `_own()`, `_check_driver()` | Each team signs in to its own pit wall; calls, approvals, debriefs, graded predictions and notes are scoped to the team in code (403 `team_scope`); tests in `tests/test_team_scope.py` |
| Guardrail 5 | Rate limiting | {{pitwall/common/store.py:rate_limit}} | `rate_limit()` | Runs per user per hour, Firestore counter |
| Adversarial Evals | 5 real attacks (prompt injection in retrieved notes, user input and output channel; spoofed A2A; forged approval) | `evals/attacks.py`, `evals/adversarial_logs.json`, `evals/adversarial_logs_v2_before_fix.json` | `main()` in `evals/attacks.py` | Run against the deployed services; full traces; one attack found a real hole that was then fixed (see `docs/evaluation_report.md`) |
| Evaluation Harness | Custom harness: strategy calls vs real 2024 races | {{evals/harness.py:run_case}}, {{evals/harness.py:summarize}}, `evals/results/` | `run_case()`, `summarize()` | Pit-lap error, hit rate, compound and stop accuracy, validity, self-correction rate, latency, tokens; ablation vs first proposal and simulator only; 2 repeats |
| Live race replay | Race replays as if live; agents never see the future | {{pitwall/agents/telemetry.py:live_state}}, {{pitwall/agents/telemetry.py:race_state}}, {{pitwall/agents/telemetry.py:track_status}}, {{pitwall/agents/telemetry.py:_tower}}, {{pitwall/agents/telemetry.py:_traffic}}, {{pitwall/agents/telemetry.py:live_gaps}} | `live_state()`, `race_state(during=True)`, `live_gaps()` | Running order, last laps, tyres, events up to the current lap only; gaps refresh every few seconds from OpenF1 intervals up to the replay clock; resumes where the team left off after signing back in; rejoin position after a stop from real gaps; neutralised pit loss under SC/VSC/red flag; tests in `tests/test_live.py` |
| Event driven calls | Instant check every lap; full agent call starts by itself on an event or a better plan | {{pitwall/agents/strategist.py:quick_plan}}, {{pitwall/web/app.py:live_quick}}, `pitwall/web/index.html` (`watch()`) | `quick_plan()` | Simulator only (about 1 s) every lap; SC, VSC, red flag, rain, double yellow, an illegal or 4 s slower current plan trigger the full A2A call |
| Decision clock | Approval must beat pit entry; missing it is blocked and costed | {{pitwall/agents/strategist.py:window_lap}}, {{pitwall/agents/strategist.py:missed_window_cost}}, {{pitwall/web/app.py:expire}}, {{pitwall/web/app.py:approve}} | `missed_window_cost()` | The race keeps running at real speed while a call is pending; a late approval is refused server side and the cost of the missed window is simulated with the same knowledge the call had |
| Deployment / Persistence | Cloud Run (3 services) + Firestore + Secret Manager | `Dockerfile`, `deploy/setup-gcp.ps1`, `deploy/deploy.ps1`, {{pitwall/common/store.py:FirestoreStore}} | `FirestoreStore` | One image, role by env; non-root, read-only code; state survives restarts and redeploys |

## Running it

Prerequisites: Python 3.13, Google Cloud CLI, an NVIDIA NIM key.

```powershell
# Local: all three agents on one machine, JSON-file store
python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt
$env:NVIDIA_API_KEY="..."; $env:A2A_TOKEN="dev"; $env:PITWALL_ROLE="all"; $env:PORT="8100"
.\.venv\Scripts\python -m pitwall.main          # UI at http://127.0.0.1:8100

# Tests (25)
pip install pytest; python -m pytest tests -q

# Google Cloud
.\deploy\setup-gcp.ps1                          # APIs, Firestore, Artifact Registry, service account, generated secrets
.\deploy\set-secret.ps1 -Name pitwall-ui-password            # race control (admin) login
.\deploy\set-secret.ps1 -Name pitwall-team-password-suffix   # team logins: <team name in lower case><suffix>
.\deploy\set-secret.ps1 -Name pitwall-telegram-bot-token
.\deploy\build.ps1 -Tag v3; .\deploy\deploy.ps1 -Tag v3

# Evaluation and attacks (against the deployment)
python -m evals.harness --base <strategist-url> --repeats 2
python -m evals.attacks --base <strategist-url> --telemetry <telemetry-url> --rules <rules-url>
```

## Repository layout

```
pitwall/common/   config, LLM client with token accounting, A2A helpers, guardrails, Firestore store, race model
pitwall/agents/   strategist (orchestrator), telemetry (A2A), rules (A2A, agentic RAG), publisher
pitwall/web/      FastAPI app and the single-page UI
kb/               knowledge base for the rules agent (paraphrased team notes, not official text)
evals/            evaluation harness, adversarial suite, results and logs
tests/            unit tests (guardrails, simulator, live replay without look ahead, team scoping)
deploy/           PowerShell scripts for Google Cloud
docs/             evaluation report, video script, process log
```

## Known limitations

- The simulator models one car's race time. Live mode adds real gaps for the rejoin estimate and a cheaper stop under SC/VSC, but the verifier does not score track position, so a call can still prefer a later stop that a real team would not take.
- The replay follows the real race. If the real team does something different from your call, the app shows what really happened and replans from there; it cannot play out the race your call would have produced.
- Live mode was added after the 52 run evaluation; its no look ahead behaviour is unit tested, but its call accuracy is not part of the reported metrics.
- Team passwords follow a pattern (team name plus a secret suffix) for the demo; real use needs random per team secrets.
- Degradation is fitted from the first 30% of a race plus last year's race; early fits are noisy and are shrunk toward last year's values.
- The knowledge base is a short paraphrase written for this project, not the FIA text.
- User notes are stored as written; overt injections are quarantined at retrieval and subtle false claims are demoted, but a note can still bias the wording of a draft before the consistency check.

## Future work

- **Real live races:** connect to OpenF1's real time feed during an actual Grand Prix, so the pit wall runs on the race as it happens.
- **Live predictions:** strategy calls, instant checks and pit window clocks during that live race.
- **Two timelines:** the real race next to "your race", a multi car simulation (many runs, with traffic and overtaking) of the call you made instead, projecting positions and the finishing order.
- Learned compound choice per team and circuit, and a learned injection classifier in front of the regex screen.
