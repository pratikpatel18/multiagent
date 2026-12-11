# STRUCTURE.md: Repository layout and conventions

> v1.0 · Where every file lives, what it does, and the order to build it.

## 1. Repository tree

```
multiagent/
├── agents/                      # one class per agent; each ≲ 300 LOC
│   ├── base.py                  # BaseAgent: tracing, cancel check, events, cost accounting
│   ├── retrieval_agent.py
│   ├── verification_rules.py    # pure functions: decide_status, confidence, numbers_agree, is_contradiction
│   ├── verification_agent.py    # extract, cluster, judge, persist
│   ├── synthesis_agent.py
│   ├── report_templates.py      # section sets per report type (Synthesis + HG4)
│   ├── hard_gates.py            # HG1-HG6, structure_errors, weighted overall score (pure code)
│   └── critique_agent.py        # gates + citation check + LLM rubric -> critiques row
├── graph/
│   ├── state.py                 # ResearchState (TypedDict)
│   ├── workflow.py              # build_graph, initial_state, next_or_stop, route_after_critique
│   └── finalize.py              # FinalizeAgent: pick_best, sanitize -> FinalReport + reports row
├── tools/
│   ├── web_search.py            # Tavily + SerpAPI fallback
│   ├── page_fetcher.py          # SSRF-safe page text for snippet-only results
│   ├── faiss_retriever.py       # persistent internal index + in-memory ranking helper
│   ├── citation_checker.py      # deterministic trust anchor
│   ├── chunker.py
│   └── url_safety.py            # SSRF guard, registrable_domain, publisher_group, content_hash
├── schemas/
│   ├── report_schema.py         # Report (draft), FinalReport, CitedStatement, ConflictNote, CritiqueResult…
│   ├── claim_schema.py          # Claim, Evidence
│   └── api_schema.py            # request/response/error models
├── prompts/                     # versioned Markdown prompts
│   ├── retrieval.md  verification.md  synthesis.md  critique.md
├── core/                        # shared infrastructure used by tools, agents and services
│   ├── llm_client.py            # provider abstraction, retries, JSON repair, cost
│   ├── embed_service.py         # singleton embedding model
│   ├── trace_service.py         # repository functions (runs, traces, sources, claims, …)
│   ├── read_service.py          # read-side queries for the evidence endpoints and metrics
│   ├── events.py                # in-process EventBus (replay + SSE)
│   └── logging_setup.py         # JSON logs, run_id contextvar, secret redaction
├── services/
│   ├── run_service.py           # create / execute / cancel / finish runs
│   └── export_service.py        # JSON / Markdown / DOCX
├── api/
│   ├── main.py                  # app factory, lifespan, CORS, error handlers, request-ID
│   ├── deps.py                  # auth, rate limit, shared objects from app.state
│   ├── errors.py                # ApiError + handlers: one error envelope, no stack traces
│   └── routers/                 # research.py evidence.py stream.py metrics.py health.py (documents.py, benchmarks.py later)
├── dashboard/
│   ├── app.py                   # Streamlit entry (Research · History · Documents · Metrics)
│   ├── api_client.py            # HTTP client (SSE, polling fallback); no backend imports
│   ├── helpers.py               # pure: SSE parser, escape_md, view-models
│   └── components/              # trace_view.py report_view.py conflicts_view.py
├── db/
│   ├── schema.sql               # full DDL (see DATABASE.md)
│   ├── migrations/              # Alembic (V1+)
│   └── session.py
├── benchmarks/
│   ├── queries.yaml             # 15–20 queries
│   ├── run_benchmark.py
│   └── report_template.md       # → results.md
├── scripts/
│   ├── run_once.py              # CLI single run
│   ├── ingest_documents.py
│   └── seed_demo_data.py        # conflict pair + fail→pass revision, zero API spend
├── config/
│   └── publisher_groups.yaml    # syndication/parent groups (e.g. prnewswire.com: wire)
├── tests/
│   ├── unit/  integration/  fixtures/  fakes.py
├── docs/                        # project documentation (except AGENTS.md and README.md)
├── docker/                      # api.Dockerfile  dashboard.Dockerfile
├── .github/workflows/ci.yml
├── config.py                    # Pydantic BaseSettings, single source of config
├── docker-compose.yml
├── docker-compose.dev.yml       # publishes Postgres on 127.0.0.1 for local dev
├── AGENTS.md                    # stays at the root so coding agents load it
├── .env.example  .gitignore  .gitattributes  .dockerignore
├── pyproject.toml
└── README.md
```

## 2. Dependency rules

```
api ─▶ services ─▶ graph ─▶ agents ─▶ tools ─▶ core ─▶ schemas / db
```
- A layer may import any layer to its right, never to its left (agents may use `core/llm_client`; tools never import agents; agents never import services or api). `config.py` may be imported anywhere.
- Agents never call other agents; the graph does.
- Only `llm_client` talks to the Anthropic SDK; only `web_search` talks to Tavily/SerpAPI; only `page_fetcher` fetches web pages; only `db/session.py` opens connections.
- Pure logic (status decision, gates, routing, citation checks) stays in plain functions so it can be unit-tested without mocks.

## 3. Conventions

| Topic | Rule |
|---|---|
| Typing | Type hints everywhere; `mypy` clean |
| Style | `ruff`; `pathlib` for paths (no hard-coded `\`) |
| IDs | UUID v4 for exposed entities; `S#-C#` chunk refs; `C#` claim refs |
| Time | UTC ISO-8601 |
| JSON fields | `snake_case` |
| SQL | Parameterised only; no string-built queries |
| Prompts | Versioned; version saved on trace rows |
| Config | Only via `config.py`; no `os.environ` scattered in code |
| Commits | Small, e.g. `feat(verification): flag conflicting claims` |
| Line endings | LF for scripts and Dockerfiles (`.gitattributes`) |

## 4. State ownership

| Agent | Owns (writes) |
|---|---|
| Retrieval | `sub_queries`, `chunks` |
| Verification | `claims` |
| Synthesis | `drafts`, `iteration` |
| Critique | `critiques`, `feedback`, `passed` |
| Finalize | `final_report`, `final_revision`, `outcome` |
| BaseAgent wrapper | `stop_reason` |

Any agent may append to `warnings` (append reducer).

## 5. Build order (each step depends only on earlier ones)

1. `config.py`, `logging_setup.py` → 2. `schemas/` → 3. `db/` + `trace_service.py` → 4. `llm_client.py` + `FakeLLM` → 5. `tools/` (chunker, url_safety, embed, FAISS, web_search, page_fetcher, citation_checker) → 6. `agents/` (base → retrieval → verification → synthesis → critique) → 7. `graph/` → 8. `run_service.py` + `scripts/run_once.py` → 9. `api/` → 10. `dashboard/` → 11. Docker Compose → 12. tests/CI gaps → 13. benchmark.

Add repository functions (`insert_sources`, `insert_claims`, `insert_revision`, …) **as each agent needs them**, not up front. Detailed checklist: [TODO.md](TODO.md).

## 6. Where to find what

| Question | File |
|---|---|
| Which env var controls X? | `docs/PROJECT_SPECS.md` §8 |
| Where is the loop decision? | `graph/workflow.py` → `route_after_critique` |
| Where is a claim's status decided? | `agents/verification_agent.py` → `decide_status` |
| Where are hard gates? | `agents/critique_agent.py` → `hard_gates` |
| Where do citations get checked? | `tools/citation_checker.py` |
| Where is cost tracked? | `core/llm_client.py` → `llm_calls` |
