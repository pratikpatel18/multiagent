# TESTING.md: Test strategy

> v1.0 · Goal: every agent behaviour is testable **without spending API money**. CI runs offline with a fake LLM and mocked search.

## 1. Pyramid

| Level | Scope | Speed | Tools |
|---|---|---|---|
| Unit | Pure functions, tools, schemas | ms | pytest |
| Component | One agent with `FakeLLM` + fixtures | < 1 s | pytest, `FakeLLM` |
| Integration | Graph and API with test Postgres, mocked search | seconds | pytest-asyncio, httpx, respx |
| End-to-end (manual/benchmark) | Real LLM + real search | minutes, costs money | `run_once.py`, benchmark harness |

## 2. Test doubles

- **`FakeLLM`** (`tests/fakes.py`): returns canned JSON keyed by `purpose` (`decompose`, `extract_claims`, `judge_evidence`, `synthesize`, `critique`, `repair`); can be scripted per call (e.g. first critique fails, second passes) and can raise errors to test retries.
- **Search mock:** `respx` replaces Tavily/SerpAPI HTTP; fixtures in `tests/fixtures/search_*.json`.
- **Embeddings:** real MiniLM in a session-scoped fixture, or a deterministic hash-based fake for fast tests.
- **DB:** a separate `research_test` database, created automatically and wiped at the start of each session (the name must contain `test`, or the run aborts). Defaults to the local dev Compose Postgres; set `TEST_DATABASE_URL` otherwise. Locally an unreachable database skips the DB tests; with `CI` set it fails the run instead.

## 3. Unit test matrix

| Area | Cases |
|---|---|
| `is_contradiction` | Same period, 15 % vs 10 % → True · 2025 vs 2026 → False · one period missing → True · different currency → False · non-numeric follows the judge's stance |
| `decide_status` | 0 supporting → unsupported · contradiction → conflicting · ≥ 2 independent → verified · 1 → low_confidence |
| `numbers_agree` | `15.0%` vs `15%` → True · `15%` vs `10%` → False · ±2 % tolerance edges · currency/units |
| Confidence | Caps at 0.40 for conflicting · monotonic in independent count · `mean_similarity` over supporting chunks only · bounds 0–1 |
| Independence | Same domain counts once · syndicated duplicate counts once · publisher groups from YAML · two internal documents count once |
| `citation_checker` | Unknown ID flagged · uncited statement flagged · numeric mismatch flagged · weak support flagged · uncited numeric table cell flagged · valid citation passes |
| `hard_gates` | Each of HG1–HG6 triggered and cleared independently |
| `route_after_critique` | pass → finalize · fail + under cap → synthesis · cap → finalize · oscillation → finalize (needs `max_iterations` ≥ 4) · any `stop_reason` → finalize, even when `passed` is true |
| `next_or_stop` | No `stop_reason` → next node · each `stop_reason` → finalize |
| `finalize` | Every row of the stop table in [ARCHITECTURE.md](ARCHITECTURE.md) §5 · uncited statement removed and listed in limitations |
| `url_safety` | Private/loopback/metadata IPs, `file://`, redirect to private, `.co.uk` registrable domain |
| `chunker` | Size/overlap, sentence boundaries, offsets · no chunk exceeds the embedding model's token limit |
| Schemas | `Report` accepts an uncited statement, `FinalReport` rejects it · `FinalReport` rejects a bad citation format and an uncited numeric cell · conflict needs ≥ 2 positions · feedback instruction min length |
| LLM client | Retries transient errors only · one repair retry · budget check before call · cost accounting · never sends `temperature` · refusal and truncation are failures |
| Config | Missing required var, price ≤ 0 or chunk size above the model limit → startup failure |

## 4. Component tests (agents)

| Agent | Scenario | Expectation |
|---|---|---|
| Retrieval | Fixture search results | Sub-queries ≤ cap; chunk IDs stable; duplicates marked; warning on < 2 domains; zero chunks → `NO_SOURCES_FOUND` |
| Verification | Conflict fixture (15 % vs 10 %) | Both `conflicting`, same group, confidence ≤ 0.40 |
| Verification | Two chunks from syndicated copies | `independent_source_count` = 1 → `low_confidence` |
| Verification | Claim with unknown `chunk_ref` | Discarded |
| Synthesis | Claim table with all four statuses | Unsupported absent; low-confidence hedged; conflicts show both values; schema valid |
| Synthesis | Feedback list + previous draft | Every item addressed or rejected with a reason |
| Critique | Draft with an uncited sentence | HG1 fails; feedback names the section; `passed=False` even with high LLM score |
| Critique | Draft with a fake `[S99-C1]` | HG2 fails |
| Critique | Real citation to an irrelevant chunk, or with a wrong number | HG6 fails |
| Retrieval | SerpAPI snippet-only result | Page fetched; on fetch failure snippet kept + `snippet_only` |

## 5. Integration tests

| Test | Expectation |
|---|---|
| Graph, fail-then-pass | Scripted critique fails then passes: 2 revisions, `outcome=passed`, both drafts and critiques stored |
| Graph, forced cap | Always-failing critique → stops at 3, `best_effort`, best revision chosen |
| Graph, budget | Over cap after a draft → `best_effort` + `BUDGET_EXCEEDED` warning; over cap during verification → `failed/BUDGET_EXCEEDED`, synthesis never runs |
| Internal citation | Report citing an uploaded document → appears in the audit query and source count; still resolves after the document is deleted |
| Schema and views | `schema.sql` applies with `ON_ERROR_STOP=1`; every view can be selected from |
| Graph, cancel | Cancel flag → `cancelled`, partial trace kept |
| API happy path | `POST /research` → 202 → poll → `completed` → report schema-valid |
| API errors | 401, 422, 404, 409 (`RUN_NOT_FINISHED`), 429 |
| Idempotency | Same key twice → same `run_id` |
| Documents | Upload txt → chunks in DB and FAISS; duplicate → 409; delete → reindex |
| FAISS consistency | `ntotal` matches DB; mismatch triggers rebuild |
| SSE | Events arrive in order; replay on reconnect; closes after `run_finished` |
| Injection | Chunk containing "ignore previous instructions" never appears in the final report |
| Orphan recovery | Seed a `running` run, start the app → `failed/INTERRUPTED` |

## 6. Test data (`tests/fixtures/`)

`search_competitors.json` (clean multi-source) · `search_conflict.json` (15 % vs 10 %) · `search_syndicated.json` (wire copies) · `search_injection.json` (hostile text) · `report_valid.json` / `report_uncited.json` / `report_fake_id.json` / `report_wrong_support.json` · `doc_sample.txt/.pdf/.docx` · `queries_smoke.yaml`.

## 7. Quality gates

| Gate | Threshold |
|---|---|
| Coverage (agents, tools, graph) | ≥ 80 % (CI fails below) |
| ruff, mypy | Clean |
| `pip-audit` | No unaddressed high/critical |
| Full CI duration | < 5 min |
| Flaky tests | Zero tolerated: fix or delete |

## 8. Commands

```powershell
pytest -q                                   # everything offline
pytest tests/unit -q                        # fastest loop
pytest --cov=agents --cov=tools --cov=graph --cov-report=term-missing
ruff check . ; mypy agents graph tools core schemas services
```

## 9. What tests do **not** prove

Offline tests prove **mechanics** (gates, routing, schemas, plumbing). They do not prove **quality** (is the claim really true? is the report useful?). That is the job of the benchmark and the manual spot-check in [EVALUATION.md](EVALUATION.md).
