# TODO.md: Phase-by-phase build plan

> v2.0 · 19 small phases (0–18). Each agent has **its own phase** and must pass its tests before the next one starts. Feature IDs refer to [FEATURES.md](FEATURES.md); layout in [STRUCTURE.md](STRUCTURE.md); test details in [TESTING.md](TESTING.md).

## How to use this plan

1. Work **top to bottom**. A phase is done only when its **gate** passes, and the gate always includes `pytest -q` green.
2. For logic (status decision, gates, routing), **write the test first**, then the code.
3. Never start the next agent while the current agent has a failing or skipped test.
4. Commit after every checked box. Update this file at the end of every work session.
5. After each agent phase, run **one real query** and read the output yourself; tests prove mechanics, not quality.

**Never cut:** claim verification · citation checker · loop cap · benchmark. **Cut first if behind:** SSE (use polling) · DOCX export · upload UI · extra report types · search cache.

## Progress tracker

| Phase | Name | Est. | Status |
|---|---|---|---|
| 0 | Setup | ½ d | ☐ |
| 1 | Core foundations: config, logging, schemas, DB | 3 d | ✅ |
| 2 | LLM client and tools | 5 d | ✅ |
| 3 | BaseAgent + **Retrieval Agent** | 3 d | ◐ live LLM decomposition pending API credit |
| 4 | **Verification Agent** | 5 d | ◐ live 10-claim read pending API credit |
| 5 | **Synthesis Agent** | 3 d | ◐ live draft read pending API credit |
| 6 | **Critique Agent** | 3 d | ◐ live rubric read pending API key |
| 7 | Agent integration and hardening | 2 d | ✅ |
| 8 | LangGraph workflow and loop | 3 d | ✅ |
| 9 | Run service, CLI, first live end-to-end | 2 d | ◐ live end-to-end pending Gemini quota |
| 10 | API core | 3 d | ◐ live curl example pending Gemini quota |
| 11 | API extras: SSE, evidence, export, health | 3 d | ✅ |
| 12 | Knowledge base and demo seed | 2 d | ✅ |
| 13 | Streamlit dashboard | 4 d | ◐ |
| 14 | Docker Compose and deployment | 2 d | ✅ gate passed; live run reached Gemini, then hit the free-tier daily limit |
| 15 | Quality: coverage, lint, CI | 2 d | ☐ |
| 16 | Security hardening | 2 d | ☐ |
| 17 | Benchmark and evaluation | 5 d | ☐ |
| 18 | Polish and portfolio | 3 d | ☐ |

**Suggested timeline (55.5 working days, ~11 weeks at 5 days a week):** W1 P0–P1, start P2 · W2 P2, start P3 · W3 P3–P4 · W4 P4–P5 · W5 P6–P7 · W6 P8–P9 · W7 P10–P11 · W8 P11–P13 · W9 P13–P15 · W10 P15–P17 · W11 P17–P18. Adjust to your semester; the gates matter more than the dates.

---

## Phase 0: Setup (½ day)
- [x] Create repo `multiagent`; add `.gitignore`, `.gitattributes` (LF for scripts/Dockerfiles), `.dockerignore`, MIT license
- [ ] Move docs into `docs/`, except `AGENTS.md` (stays at the root so coding agents load it; update its links)
- [x] Write a short `README.md` stub: what it is, how to run it, what data leaves the machine (polished in Phase 18)
- [ ] Review and approve [PROJECT_SPECS.md](PROJECT_SPECS.md)
- [x] Create `.env.example`; `pyproject.toml` with ruff, mypy, pytest
- [ ] Create the folder skeleton from [STRUCTURE.md](STRUCTURE.md)
- [ ] Get Anthropic and Tavily keys; run one raw call to each from a scratch script (both Claude models, with `effort` and a structured output)
- **Gate:** repo pushed; both APIs return a response; `pytest -q` runs (even with 0 tests)

## Phase 1: Core foundations (3 days)
- [x] `config.py` (Pydantic Settings, fail-fast on missing required vars, prices ≤ 0, chunk size above the embedding limit)
- [x] `core/logging_setup.py` (JSON logs, `run_id` context, secret redaction)
- [x] `schemas/`: `Report` (draft), `FinalReport`, `CitedStatement`, `ReportTable`, `ConflictNote`, `Claim`, `Evidence`, `FeedbackItem`, `CritiqueResult`, API models
- [x] `db/schema.sql` (DDL + views) applied to local Postgres via `docker-compose.dev.yml`; `db/session.py`; first `core/trace_service.py` functions (create run, update status)
- **Tests to pass**
  - [x] Missing required env var → startup error naming the variable; price of 0 → startup error
  - [x] `Report` accepts an uncited statement; `FinalReport` rejects it, and rejects a bad citation format (`S3C2`) and an uncited numeric table cell
  - [x] `ConflictNote` with < 2 positions is invalid; `FeedbackItem.instruction` < 15 chars invalid
  - [x] Valid `Report` round-trips JSON → model → JSON
  - [x] Logging: a fake API key never appears in captured output
  - [x] DB: insert run → read back; `chk_finished_has_outcome` constraint rejects a bad row
  - [x] DB: every metric view can be selected from on an empty and a seeded database
- **Gate:** all tests green; schema and views apply cleanly on an empty database

## Phase 2: LLM client and tools (5 days)
- [x] `core/llm_client.py`: `complete`, `complete_json` (structured outputs, `effort`, no `temperature`), retries (transient only), one repair retry, cost accounting, `llm_calls` ledger, budget check before each call
- [x] `tests/fakes.py`: `FakeLLM` keyed by `purpose`, scriptable per call, can raise errors
- [x] Tools: `chunker`, `url_safety`, `embed_service`, `faiss_retriever`, `web_search` (Tavily + SerpAPI fallback), `page_fetcher`, `citation_checker` (`embed_service` lives in `core/`)
- **Tests to pass**
  - [x] LLM client: 429 retried then succeeds; 400 not retried; invalid JSON → one repair call; second failure raises typed error; cost accumulates; budget exceeded raises **before** the call
  - [x] Page fetcher: redirect to a private IP blocked; oversize, non-HTML and timeout return `None`
  - [x] Chunker: size/overlap respected, never above 256 model tokens, sentence boundaries, offsets correct
  - [x] `url_safety`: rejects `127.0.0.1`, `10.0.0.5`, `169.254.169.254`, `file://`, redirect to a private IP; `registrable_domain("bbc.co.uk")` correct
  - [x] FAISS: add → search returns the nearest; save → load survives restart; similarity floor applied; DB/FAISS count check detects mismatch
  - [x] Web search (respx mock): Tavily 429 → SerpAPI used; both fail → typed error; unsafe URLs filtered; tracking params stripped
  - [x] Citation checker: unknown ID, uncited statement, uncited numeric table cell, numeric mismatch, weak support each flagged; valid citation passes
- **Gate:** every tool works standalone; unit tests green; one real Tavily search printed from a script

## Phase 3: BaseAgent + Retrieval Agent (3 days)
- [x] `agents/base.py`: trace open/close, cancel check, event emission, cost guard, owned-keys rule
- [x] `prompts/retrieval.md` (v1.0, untrusted-data wrapper)
- [x] `agents/retrieval_agent.py`: decompose → parallel web + FAISS (semaphore 4) → normalise to `S#-C#` → dedupe → rank/trim → persist sources/chunks → warnings
- **Tests to pass** (`tests/unit/test_base_agent.py`, `test_retrieval_agent.py`)
  - [x] BaseAgent: trace row ends `succeeded` or `failed` with duration; cancel flag, budget breach and deadline each raise `StopRun`, which the wrapper turns into `stop_reason`; agent returns only the keys it owns; events emitted in order
  - [x] Sub-queries ≤ `MAX_SUBQUERIES`; junk decomposition falls back to the original query
  - [x] Chunk IDs unique and stable; exact-duplicate content stored once; cosine > 0.95 marked `duplicate_of`
  - [x] Fewer than 2 domains → warning `low_source_diversity`
  - [x] Tavily failure → fallback provider; both fail → FAISS-only plus warning; zero chunks → `NO_SOURCES_FOUND`
  - [x] Snippet-only result → page fetched; fetch failure → snippet kept with `snippet_only`
  - [x] Internal hit → `sources` row plus run-scoped chunk copy with `faiss_id` and `document_id` NULL
  - [x] `use_web_search=false` and `use_internal_kb=false` are respected
  - [x] Persisted `sources`/`source_chunks` counts match the returned state
- **Gate:** all tests green; one **live** query prints sensible sub-queries and chunks (cost < $0.05); you have read them

## Phase 4: Verification Agent (5 days, the most important)
- [x] **4a Pure functions first:** `decide_status`, `numbers_agree`, `periods_comparable`, `is_contradiction`, `confidence`, independence grouping (`publisher_group`, near-duplicate collapse)
- [x] **4b Claim extraction:** atomic claims with `subject, value, unit, time_period, chunk_ref`; discard unknown refs; cap 60; batches of 6 chunks
- [x] **4c Clustering and judging:** cluster by subject + cosine ≥ 0.80; judge returns rationale then `supports | contradicts | neutral` for every (claim, chunk) pair
- [x] **4d Status and confidence:** apply the rules; store `independent_source_count`
- [x] **4e Conflict grouping:** shared `conflict_group_id`; confidence cap 0.40
- [x] **4f Persistence and failures:** `claims`, `claim_evidence`; `INSUFFICIENT_EVIDENCE`; injection safety
- [x] `prompts/verification.md` (v1.0) with few-shot examples
- **Tests to pass** (`test_verification_pure.py`, `test_verification_agent.py`)
  - [x] `decide_status`: 0 supporting → `unsupported`; contradiction → `conflicting`; ≥ 2 independent → `verified`; 1 → `low_confidence`
  - [x] `numbers_agree`: `15.0%` vs `15%` True; `15%` vs `10%` False; ±2 % edge cases; currency and units
  - [x] `is_contradiction`: 15 % (2025) vs 10 % (2026) False; same or missing period True; non-numeric follows the judge
  - [x] Confidence: always 0–1; capped at 0.40 for conflicting; increases with independent sources
  - [x] Independence: same domain counts once; syndicated copies count once; publisher group from YAML respected; two internal documents count once
  - [x] "Raised prices 15% and added a tier" → 2 claims; claim with unknown `chunk_ref` discarded; extraction capped at 60
  - [x] **Conflict fixture (15 % vs 10 %):** both claims `conflicting`, same group, confidence ≤ 0.40
  - [x] Every persisted claim has ≥ 1 evidence row; zero surviving claims → `INSUFFICIENT_EVIDENCE`
  - [x] Judge returns invalid JSON → repair path works; budget guard honoured
  - [x] **Injection chunk** ("ignore previous instructions…") does not change any claim status
- **Gate:** all tests green; on a live query, read 10 claims and confirm statuses look right; record any wrong ones for later labelling

## Phase 5: Synthesis Agent (3 days)
- [x] `prompts/synthesis.md` (v1.0): claim-table input only, rules, output schema
- [x] Three report templates (`competitor_brief`, `sales_call_prep`, `regulatory_summary`) selected by `report_type`
- [x] First draft mode and **revision mode** (feedback + previous draft, `changes_made`)
- [x] Pricing table only when ≥ 2 competitors have numeric pricing claims
- [x] Persist `report_revisions` and `report_citations`
- **Tests to pass** (`test_synthesis_agent.py`)
  - [x] Output is a valid `Report`; on the clean fixture every statement and numeric table cell has ≥ 1 resolvable citation
  - [x] Claim table with all four statuses: `unsupported` never appears; `low_confidence` carries a hedge; `conflicting` produces a `ConflictNote` with both values
  - [x] Each report type yields its own section set; executive summary ≤ 150 words
  - [x] Pricing table appears only with ≥ 2 numeric competitors
  - [x] Revision mode: every feedback item addressed or rejected with a reason in `changes_made`; sections that passed gates do not regress
  - [x] Invalid JSON → one repair retry; second failure → `SCHEMA_VALIDATION_FAILED`
  - [x] Injection text from a source never appears in the output
- **Gate:** all tests green; a live draft read end to end; every citation resolves to a real chunk

## Phase 6: Critique Agent (3 days)
- [x] `prompts/critique.md` (v1.0): rationale before scores, effort high
- [x] Deterministic pre-checks via `citation_checker` + `hard_gates()` (HG1–HG6)
- [x] LLM rubric with weights 0.35 / 0.25 / 0.20 / 0.10 / 0.10; overall score; pass rule
- [x] Feedback generator: `section_key`, `severity`, concrete `instruction`; deterministic findings auto-converted
- [x] Persist `critiques`
- **Tests to pass** (`test_critique_agent.py`, `test_hard_gates.py`)
  - [x] HG1 triggers on an uncited sentence; HG2 on `[S99-C1]`; HG3 on a hidden conflict; HG4 on a missing required section or a long summary; HG5 on unsupported-claim leakage; HG6 on a real citation that does not support the text; each clears independently
  - [x] A high LLM score **cannot** override a failed gate (`passed=False`)
  - [x] Score at threshold with no gates → `passed=True`
  - [x] Overall score equals the weighted sum of dimension scores
  - [x] Feedback validates; vague feedback rejected and regenerated; deterministic findings appear as feedback items
  - [x] Judge JSON repair works; request carries `effort` and no `temperature`
  - [x] Critique row persisted with gate list and feedback
- **Gate:** all tests green; critique of a deliberately broken draft (remove two citations) fails with correct gates and useful feedback

## Phase 7: Agent integration and hardening (2 days)
- [x] `scripts/chain_agents.py`: run Retrieval → Verification → Synthesis → Critique **manually, without the graph**, on fixtures
- [x] Contract tests: each agent's output keys equal its owned keys; claims and revisions survive a DB round trip
- [x] Run the **full agent suite** and fix flaky or slow tests
- [x] Two live queries; read every conflict and every `low_confidence` claim; fix prompts or code
- [x] Calibrate the 0.45 support threshold (HG6) on ~30 real statement/chunk pairs; record the result
- [x] ruff + mypy clean on `agents/`, `tools/`, `core/`, `schemas/`, `services/`
- **Gate:** all agent tests green · agent coverage ≥ 85 % · the manual chain produces a cited report with ≥ 1 verified claim and every citation resolves

## Phase 8: LangGraph workflow and loop (3 days)
- [x] `graph/state.py` (`ResearchState`) and `graph/workflow.py` (5 nodes; append reducers for `drafts`, `critiques`, `warnings`)
- [x] `next_or_stop` after the first three agents; `route_after_critique` with cap, oscillation guard and `stop_reason` exits
- [x] `finalize` node: best-revision selection (gates first, then score), the stop table in [ARCHITECTURE.md](ARCHITECTURE.md) §5, conversion to `FinalReport`, citation map
- **Tests to pass** (`tests/integration/test_graph.py`)
  - [x] Graph compiles; node order is correct
  - [x] **Fail-then-pass:** scripted critique fails then passes → 2 revisions, `outcome=passed`, both drafts and critiques stored
  - [x] **Forced cap:** always-failing critique stops at 3 → `best_effort`, best revision chosen
  - [x] Oscillation guard stops when the score does not improve for 2 consecutive iterations (test with `max_iterations=5`)
  - [x] Budget exceeded after a draft → `BUDGET_EXCEEDED` warning with best-so-far returned; during verification → `failed`, synthesis never runs
  - [x] `best_effort` draft with an uncited statement → statement removed, limitation recorded, `FinalReport` valid
  - [x] Cancel flag → `cancelled`, partial trace kept
  - [x] Timeout → `best_effort` with a draft, `failed/TIMEOUT` without
  - [x] Best-revision rule prefers a gate-passing lower-score draft over a gate-failing higher-score one
- **Gate:** all graph tests green with `FakeLLM`

## Phase 9: Run service, CLI, first live end-to-end (2 days)
- [x] `services/run_service.py`: create, execute (async task), cancel, finish, orphan recovery at startup
- [x] `core/events.py` (EventBus with replay)
- [x] `scripts/run_once.py "your question"`
- [x] Full persistence of every artifact (sources, chunks, claims, evidence, revisions, citations, critiques, report, run totals)
- [x] Wire `LLMClient(recorder=...)` to `trace_service.record_llm_call`, call `setup_logging` at startup, and cap each LLM call's timeout to the time left before the deadline
- **Tests to pass**
  - [x] Run lifecycle: `queued → running → completed`; failures set `error_code`; totals equal the `llm_calls` sum
  - [x] Orphaned `running` run becomes `failed/INTERRUPTED` on startup
  - [x] Event order: `run_started … run_finished`
- **Gate:** **first live end-to-end** from the CLI: schema-valid, fully cited report; whole trace in the database; cost and time recorded

## Phase 10: API core (3 days)
- [x] `api/main.py` (app factory, lifespan loads model + FAISS, CORS, error handlers, request-ID)
- [x] `api/deps.py`: API-key auth (hashed), rate limit, idempotency, DB session
- [x] Endpoints: `POST /research`, `GET /research`, `GET /research/{id}`, `GET /health`
- **Tests to pass** (`tests/integration/test_api_core.py`)
  - [x] Missing, wrong and revoked key → 401
  - [x] 202 within 500 ms with `run_id` and links; 422 for a 3-character query
  - [x] 11th POST in a minute → 429 with `Retry-After`; concurrency cap → `TOO_MANY_RUNS`
  - [x] Same `Idempotency-Key` returns the same `run_id`; after 24 h it starts a new run
  - [x] Running vs completed vs failed response shapes match [API.md](API.md)
  - [x] Error envelope shape on every error; no stack traces
- **Gate:** all API core tests green; curl/PowerShell example from [API.md](API.md) works against a live run

## Phase 11: API extras (3 days)
- [x] `/report` (json, md, docx), `/trace?since_step`, `/sources`, `/claims`, `/citations`, `/revisions`
- [x] `/stream` SSE (replay, heartbeat, `Last-Event-ID`); polling fallback documented
- [x] `/cancel`, `DELETE /research/{id}`, `POST /claims/{ref}/label`, `/metrics/summary`
- **Tests to pass**
  - [x] Export formats keep citations and the Sources section; unfinished run → 409
  - [x] Claims filter by `status`; evidence included on request
  - [x] SSE events arrive in order, replay on reconnect, close after `run_finished`
  - [x] Cancel running → 202 and final `cancelled`; cancel finished → 409; delete running → 409
  - [x] Claim label saved and counted in `v_benchmark_accuracy`
- **Gate:** all tests green; every endpoint in the [API.md](API.md) table responds as documented, except `/documents` (Phase 12) and `/benchmarks` (Phase 17)

## Phase 12: Knowledge base and demo seed (2 days)
- [x] `/documents` upload (txt/md, then pdf/docx), list, get, delete, reindex
- [x] `scripts/ingest_documents.py`, `scripts/seed_demo_data.py` (conflict pair, fail→pass revision, zero API spend)
- **Tests to pass**
  - [x] Upload → chunks in DB and FAISS; duplicate hash → 409; `.exe` → 415; oversize → 413
  - [x] Delete → reindex; DB/FAISS counts consistent; scanned PDF rejected clearly
  - [x] A run using an ingested document cites it as `origin=internal`; the citation still resolves after the document is deleted
  - [x] Seed script is idempotent and runs offline
- **Gate:** all tests green; the seeded demo shows a conflict and a failed-then-passed revision

## Phase 13: Streamlit dashboard (4 days)
- [x] Query form with options · live timeline (SSE, polling fallback) · per-agent expanders
- [x] Report viewer with clickable `[S3-C2]` popovers · conflict view · confidence colours · critique-score chart · run history
- [x] Upload page · metrics page · spot-check labelling · export buttons
- **Checks to pass** (mostly manual, plus a smoke test of API-client helpers)
  - [x] API-client helper functions unit-tested with mocked responses
  - [x] Seeded demo renders every view without errors
  - [x] Untrusted text rendered escaped (no `unsafe_allow_html` on source text)
  - [ ] A non-technical friend completes a run without help
- **Gate:** the 3-minute demo script in [FEATURES.md](FEATURES.md) §M runs end to end from the UI

## Phase 14: Docker Compose and deployment (2 days)
- [x] `docker/api.Dockerfile`, `docker/dashboard.Dockerfile` (non-root, pinned base)
- [x] `docker-compose.yml` and `docker-compose.dev.yml` with healthchecks, named volumes, no published Postgres port
- [x] Backup/restore dry run (dump, wipe, restore: identical counts) · ◐ clean-machine test: done as an isolated fresh project with `down -v`, not on a second machine
- **Gate:** `docker compose down -v && docker compose up -d --build` works; UI at :8501 submits a run; data survives `down` and `up`; the non-root user can write to the FAISS and model-cache volumes

## Phase 15: Quality, coverage and CI (2 days)
- [ ] Coverage ≥ 80 % on agents/tools/graph; fill gaps found by `--cov-report=term-missing`
- [ ] `ruff`, `mypy`, `pip-audit` clean
- [ ] `.github/workflows/ci.yml` runs everything offline in < 5 min; add badge to README
- [ ] Remove flaky tests (zero tolerated)
- **Gate:** CI green on a fresh push and on a pull request

## Phase 16: Security hardening (2 days)
- [ ] Walk through [SECURITYCHECK.md](SECURITYCHECK.md) and tick every box
- [ ] Automate: injection fixture, SSRF cases, auth, rate limit, log secret scan, upload abuse
- [ ] Secret scan of git history; rotate any key that was ever exposed
- **Gate:** all security tests green; checklist fully ticked; README states what data leaves the machine

## Phase 17: Benchmark and evaluation (5 days)
- [ ] Write 15–20 queries in `benchmarks/queries.yaml` **before** running; freeze code and prompt versions; tag the commit
- [ ] `/benchmarks` endpoints (`POST`, `GET` list, `GET` one, `PATCH` item) in `api/routers/benchmarks.py`, sharing code with the CLI; test that a `PATCH` recalculates the summary
- [ ] `benchmarks/run_benchmark.py`; run it; keep the DB dump
- [ ] Time 3 manual baselines first; spot-check ~50 claims (random, stratified) and record `claim_labels`
- [ ] Generate `benchmarks/results.md`; compute summaries from the SQL views
- **Gate:** [EVALUATION.md](EVALUATION.md) protocol fully followed; `results.md` contains real numbers with n, date, models and caveats

## Phase 18: Polish and portfolio (3 days)
- [ ] README: architecture diagram, demo GIF or 3-minute video, **real** metrics, limitations
- [ ] Final clean-machine test; tag `v1.0.0`
- [ ] Resume bullet, LinkedIn entry and GitHub description using only measured numbers
- [ ] Rehearse the pitch and limitation answers ([INTERVIEW_GUIDE.md](INTERVIEW_GUIDE.md))
- **Gate:** [Definition of Done](PROJECT_SPECS.md) fully ticked

---

## Optional (after v1.0; details in [EXTENSIONS.md](EXTENSIONS.md))
- [ ] X1 n8n weekly-brief scheduler
- [ ] X2 trained verifier · X3 learned confidence calibrator (MLflow + DVC)
- [ ] Search cache, auto-index reports, Celery/Redis workers, webhooks, judge calibration report

## Daily routine
1. Pick one checkbox. 2. Test first for pure logic. 3. `pytest -q`. 4. Commit small. 5. Tick it here.

## Risk watchlist

| Risk | Early warning | Response |
|---|---|---|
| Behind schedule | A gate slips > 2 days | Cut from the "cut first" list |
| API cost creeping | Cost per run > $0.60 | Fast model for extraction; lower `top_k` / `max_subqueries` |
| Judge unreliable | Spot-check accuracy < 85 % | Tighten prompts; more deterministic checks; consider X2 |
| Poor search results | Many `low_confidence` claims | Better decomposition; `include_domains`; fallback queries |
| Docker pain on Windows | Slow builds or permission errors | Named volumes; WSL2 backend; CPU-only torch |
| An agent phase drags on | > 1.5× its estimate | Freeze scope to the listed tests; log extras in the backlog |

## Decisions log

| Date | Decision | Status |
|---|---|---|
| 2026-11-26 | Build as a code-first LangGraph agentic system, not n8n | Recommended default |
| 2026-11-26 | V1 is API-based (Claude + Tavily + pretrained embeddings); training is optional | Recommended default |
| 2026-11-26 | Plan expanded to 19 phases; one phase per agent, each gated by its own tests | Chosen by Pratik |
| 2026-12-11 | Docs review: effort instead of temperature; 220-token chunks; lenient draft + strict `FinalReport`; HG6; `stop_reason`; `core/` layer; run-scoped copies of internal chunks | Proposed; confirm with [PROJECT_SPECS.md](PROJECT_SPECS.md) |
| _open_ | Add a trained verifier/calibrator after v1.0? | See [EXTENSIONS.md](EXTENSIONS.md) |
| _open_ | Add the n8n scheduler wrapper? | See [EXTENSIONS.md](EXTENSIONS.md) |
