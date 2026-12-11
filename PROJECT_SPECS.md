# PROJECT_SPECS.md: Goals, scope, configuration and Definition of Done

> v0.1 **DRAFT for review** · Compiled from the other project docs. Items marked 🔶 are assumptions to confirm (listed in §11).

## 1. Summary

A multi-agent research system that turns a business question into a cited report. Four agents work in order: **Retrieval** gathers web and internal sources, **Verification** checks each claim against independent sources, **Synthesis** writes the report, and **Critique** scores it and sends it back for revision, up to 3 drafts. Conflicting facts are shown side by side, never silently resolved.

## 2. Problem and users

Analysts spend hours searching, cross-checking and writing up. A single LLM call is fast, but it can invent facts and cannot show where they came from.

| User | Needs | Report type |
|---|---|---|
| Market or strategy analyst | Compare competitors with sources they can check | `competitor_brief` |
| Sales rep | Company background before a call | `sales_call_prep` |
| Compliance or product lead | Key obligations from a regulation | `regulatory_summary` |
| Integrator | The same reports through a REST API | any |

🔶 Primary purpose: a portfolio project that runs as a single-tenant demo, not a commercial product.

## 3. Goals and success metrics

| # | Goal | Target | Measured by |
|---|---|---|---|
| G1 | Every statement is traceable | 100 % of final statements and numeric table cells have a valid citation | HG1, HG2, `FinalReport` |
| G2 | Claims are grounded | ≥ 90 % of ~50 spot-checked claims | `claim_labels` |
| G3 | Faster than manual work | p50 ≤ 4 min, p95 ≤ 8 min (3 sub-queries), compared with ≥ 3 hand-timed baselines | Benchmark |
| G4 | Affordable | Mean < $0.60 per report; hard cap $1.00 per run | `v_summary_metrics` |
| G5 | Conflicts are visible | Every `conflicting` claim appears in the Confidence Notes | HG3 |
| G6 | Reproducible | Clean-machine start with one Compose command; CI offline and green | Release checklist |

These are targets, not results. Only numbers produced by [EVALUATION.md](EVALUATION.md) may be published. If a target is missed, report the real number.

## 4. Scope by release

| Release | Contents | Feature priority |
|---|---|---|
| **MVP** | Four agents, tools, loop, core API, traces, Compose | 🟥 P0 |
| **V1.0** | Evidence endpoints, SSE, export, dashboard, CI, benchmark, security hardening | 🟧 P1 |
| **V1.5** | Search cache, upload page, metrics page, labelling UI, idempotency | 🟨 P2 |
| **V2** | Queue workers, webhooks, judge calibration, spend alerts | 🟦 P3 |
| **Optional** | n8n scheduler, trained verifier, learned calibrator | [EXTENSIONS.md](EXTENSIONS.md) |

[TODO.md](TODO.md) already schedules several P2 items (idempotency, upload page, metrics page, labelling, export buttons) before `v1.0.0`. They are the first to cut if time runs short. Acceptance criteria for every feature are in [FEATURES.md](FEATURES.md).

**Never cut:** claim verification, citation checker, loop cap, benchmark.

## 5. Out of scope for V1

Model training · multi-tenant accounts, billing or SSO · paywalled content · OCR and scanned PDFs · languages other than English · mobile app · certified fact-checking · general-purpose research in every domain.

## 6. Core rules

1. Nothing enters the final report without a source.
2. Plain code beats LLM judgement where possible. An LLM score cannot override a failed hard gate.
3. Disagreement between sources is shown, not hidden.
4. Every run has caps on loops, time, cost and sub-queries.
5. Retrieved text is data, never instructions.
6. A weak or partial result is labelled `best_effort`, never presented as passed.

## 7. Technology and constraints

| Area | Choice |
|---|---|
| Language | Python 3.11 |
| Orchestration | LangGraph |
| LLM | Claude Sonnet 5.5 (main), Claude Haiku 5.5 (fast) |
| Search | Tavily, with SerpAPI as optional fallback |
| Embeddings and vectors | `all-MiniLM-L6-v2` (384-d, 256-token limit), FAISS |
| Storage | PostgreSQL 16 |
| API and UI | FastAPI, Streamlit |
| Packaging | Docker Compose, GitHub Actions |

Constraints: developed on Windows 11 with Docker Desktop · single API worker, because the event bus is in-process · a restart interrupts active runs · queries and retrieved text (including internal excerpts) are sent to Anthropic, and search queries go to the search provider.

🔶 One developer, about 11 weeks at 5 days a week (55.5 days in [TODO.md](TODO.md)).

## 8. Configuration reference

`config.py` is the only reader of environment variables. The copyable file is in [DEPLOYMENT.md](DEPLOYMENT.md) §4. Startup fails and names the variable when a **required** one is missing or a value breaks its rule.

### Providers and cost
| Variable | Default | Rule and purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | none | **Required** |
| `LLM_MODEL` | `claude-sonnet-5-5` | Judge, synthesis, critique |
| `LLM_MODEL_FAST` | `claude-haiku-5-5` | Decomposition, claim extraction |
| `PRICE_IN_PER_MTOK` / `PRICE_OUT_PER_MTOK` | 2.00 / 10.00 | USD per million tokens, main model; must be > 0 |
| `PRICE_FAST_IN_PER_MTOK` / `PRICE_FAST_OUT_PER_MTOK` | 0.10 / 0.50 | Same for the fast model, prompts ≤ 100K tokens; must be > 0 |
| `TAVILY_API_KEY` | none | **Required** |
| `SERPAPI_API_KEY` | empty | Optional; enables the fallback |

Update the prices whenever you change a model. Effort per agent is set in code ([AGENTS.md](AGENTS.md) §2), not here.

### Database and access
| Variable | Default | Rule and purpose |
|---|---|---|
| `POSTGRES_HOST` | `postgres` | Use `localhost` for local development |
| `POSTGRES_PORT` | 5432 | |
| `POSTGRES_DB` / `POSTGRES_USER` | `research` | |
| `POSTGRES_PASSWORD` | none | **Required** |
| `API_KEY` | none | **Required**; seeds the first hashed key |
| `ALLOW_QUERY_API_KEY` | false | Allows `?api_key=` on the SSE endpoint |

### Retrieval
| Variable | Default | Rule and purpose |
|---|---|---|
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Changing it means a reindex and re-tuning every similarity threshold |
| `FAISS_INDEX_PATH` | `/data/faiss/internal.index` | Use a relative path for local development |
| `CHUNK_SIZE_TOKENS` | 220 | Must be below the embedding model's limit (256) |
| `CHUNK_OVERLAP_TOKENS` | 40 | Must be less than the chunk size |
| `TOP_K_PER_SUBQUERY` | 8 | Chunks kept per sub-query, 5–10 |
| `MAX_SUBQUERIES` | 5 | 1–8 |

### Quality and run limits
| Variable | Default | Rule and purpose |
|---|---|---|
| `MIN_INDEPENDENT_SOURCES` | 2 | Sources needed for `verified`, 1–4 |
| `CRITIQUE_PASS_THRESHOLD` | 0.80 | 0.5–0.95 |
| `MAX_REVISIONS` | 3 | Maximum drafts per run, counting the first; default for `max_iterations`, 1–5 |
| `RUN_TIMEOUT_SECONDS` | 600 | Run deadline |
| `RUN_MAX_COST_USD` | 1.00 | Upper limit for `options.max_cost_usd` |
| `RATE_LIMIT_PER_MINUTE` | 10 | POST requests per key |
| `MAX_CONCURRENT_RUNS` | 2 | More than this returns 429 |
| `MAX_UPLOAD_MB` | 10 | |

### Logging
| Variable | Default | Rule and purpose |
|---|---|---|
| `TRACE_FULL_PROMPTS` | false | Stores full prompts for 7 days; keep off with confidential data |
| `LOG_LEVEL` | INFO | |

## 9. Known limitations

- Verification measures **agreement between sources**, not truth.
- The LLM judge can share blind spots with the LLM writer.
- Source independence and reliability are heuristics.
- The HG6 similarity threshold can misjudge a paraphrase.
- Report quality is bounded by search quality.

## 10. Definition of Done (v1.0)

### Product
- [ ] All P0 and P1 features meet their acceptance criteria, or the cut is recorded in the [TODO.md](TODO.md) decisions log
- [ ] All three report types produce a cited report from a live query
- [ ] The 3-minute demo ([FEATURES.md](FEATURES.md) §M) runs from the dashboard

### Quality
- [ ] CI is green and offline; coverage ≥ 80 % on agents, tools and graph
- [ ] Each hard gate (HG1–HG6) has a test that triggers it and one that clears it
- [ ] Budget, timeout and cancel are tested from every agent node

### Evaluation
- [ ] 15–20 query benchmark completed with ≥ 3 manual baselines and ~50 spot-checked claims
- [ ] `benchmarks/results.md` has real numbers with n, date, models and caveats
- [ ] Every target in §3 is met, or the miss is reported in the README

### Security and operations
- [ ] [SECURITYCHECK.md](SECURITYCHECK.md) §3 is fully ticked
- [ ] Clean-machine install and backup/restore work as in [DEPLOYMENT.md](DEPLOYMENT.md)

### Portfolio
- [ ] README has an architecture diagram, demo, measured metrics, limitations, and what data leaves the machine
- [ ] `v1.0.0` is tagged

## 11. To confirm

| # | Question | Assumed in this draft |
|---|---|---|
| 1 | Is this mainly a portfolio project, or will real users rely on it? | Portfolio, single-tenant demo |
| 2 | Is ~11 weeks realistic, or is there a fixed deadline? | No fixed deadline |
| 3 | Must all three report types ship in v1.0? | Yes; the two extra types can be cut if behind |
| 4 | Is $0.60 average / $1.00 cap per report acceptable? The benchmark (15–20 runs) could cost up to $20 at the cap. | Yes |
| 5 | Will you upload confidential documents? Excerpts are sent to Anthropic. | No; demo documents only |
