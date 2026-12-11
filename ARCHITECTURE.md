# ARCHITECTURE.md: How the system is built

> v1.0 · Scope and goals: [PROJECT_SPECS.md](PROJECT_SPECS.md) · Agent internals: [AGENTS.md](AGENTS.md) · Data: [DATABASE.md](DATABASE.md)

## 1. Principles

| # | Principle | Consequence |
|---|---|---|
| P1 | One agent, one job | Narrow prompts and tools; independently testable |
| P2 | Nothing enters the report without a source | Citation IDs mandatory; hard gates enforce it |
| P3 | Disagreement is data | Conflicts are shown, never silently resolved |
| P4 | Bounded autonomy | Caps on loops, time, cost, sub-queries |
| P5 | Deterministic checks beat LLM judgement where possible | Citation checker, schema validation, URL safety are plain code |
| P6 | Everything is traceable | Every step persisted; every claim → chunk → URL |
| P7 | Swappable providers | LLM, search and embeddings sit behind thin interfaces |
| P8 | Simple infra | Embedded FAISS, one Postgres, in-process async for the MVP |

## 2. System context

```
 Analyst / Sales rep / Integrator ──▶ Streamlit UI or REST API ──▶ Research System
                                                                    │   │   │
                                              LLM API (Anthropic) ◀─┘   │   └─▶ Internal docs (FAISS)
                                              Search API (Tavily/SerpAPI) ◀┘
```
External dependencies: LLM API and Search API. Everything else is self-hosted in Docker.

## 3. Containers (Docker Compose network `research_net`)

```
 dashboard (Streamlit :8501) ──HTTP/SSE──▶ api (FastAPI :8000)
                                            ├─ routers, services, LangGraph workflow
                                            ├─ embedded FAISS + sentence-transformers
                                            └──SQL──▶ postgres :5432   (volume pg_data)
                                  FAISS file ──────▶ volume faiss_data;  model cache ▶ hf_cache
```
FAISS is an **in-process library** inside `api`, not a separate server. Postgres is **not** published to the host by default.

## 4. Layers and responsibilities

| Layer | Contents | Must NOT |
|---|---|---|
| API | Routers, auth, rate limit, validation | Contain business logic |
| Services | `run_service`, `export_service` | Know about agent prompts |
| Orchestration | `graph/workflow.py`, `graph/state.py` | Call the LLM directly |
| Agents | Retrieval, Verification, Synthesis, Critique (extend `BaseAgent`) | Call each other (the graph does) |
| Tools | `web_search`, `page_fetcher`, `faiss_retriever`, `citation_checker`, `chunker`, `url_safety` | Hold state across runs |
| Core | `llm_client`, `trace_service`, `events`, `embed_service`, `logging_setup` | Import tools, agents, graph or services |
| Persistence | PostgreSQL + FAISS file | n/a |

Dependency direction is one-way: **api → services → graph → agents → tools → core → schemas/db**. A layer may import any layer to its right. `core/` exists because agents and tools need the LLM client, tracing and embeddings, while `run_service` sits above the graph.

## 5. Agent graph (LangGraph)

```
START ▶ retrieval ▶ verification ▶ synthesis ▶ critique ─┬─ pass / cap / stop_reason ▶ finalize ▶ END
                                       ▲                  │
                                       └──── fail ◀───────┘   (feedback list passed back)

retrieval, verification and synthesis also exit straight to finalize when stop_reason is set.
```
Nodes: `retrieval`, `verification`, `synthesis`, `critique`, `finalize`. Every agent node has a conditional edge: the first three only check `stop_reason`; `critique` also decides the loop.

```python
def next_or_stop(next_node):                                  # after retrieval, verification, synthesis
    return lambda state: "finalize" if state.get("stop_reason") else next_node

def route_after_critique(state) -> str:
    if state.get("stop_reason"):                                return "finalize"   # checked first: "passed" may be stale
    if state["passed"]:                                         return "finalize"
    if state["iteration"] >= state["max_iterations"]:           return "finalize"   # best-effort
    s = [c["overall_score"] for c in state["critiques"]]
    if len(s) >= 3 and s[-1] <= s[-2] <= s[-3]:                 return "finalize"   # oscillation guard
    return "synthesis"
```
With the default cap of 3 the cap always fires first; the oscillation guard only matters when `max_iterations` ≥ 4.

**State (`ResearchState`)**: inputs (`run_id, query, report_type, options`) · retrieval (`sub_queries, chunks`) · verification (`claims`) · loop (`iteration, max_iterations, drafts, critiques, feedback`) · control (`stop_reason`: `cancelled` / `budget` / `timeout` / unset, `warnings`) · final (`final_report, final_revision, passed, outcome`) · `step_counter`. Each agent returns **only the keys it owns**; LangGraph merges them. `drafts`, `critiques` and `warnings` use an append reducer (`Annotated[list, operator.add]`), so a node returns only its **new** items.

**Finalize** picks the best revision: prefer revisions with all gates passing, then highest overall score. `outcome = passed` if that revision passed, else `best_effort`. A draft that was never critiqued is used only if no critiqued one exists, with a null score.

| How the run stopped | At least one draft | No draft |
|---|---|---|
| Pass, cap or oscillation | `completed` (`passed` or `best_effort`) | n/a |
| `budget` | `completed / best_effort` + warning `BUDGET_EXCEEDED` | `failed`, `error_code=BUDGET_EXCEEDED` |
| `timeout` | `completed / best_effort` + warning `TIMEOUT` | `failed`, `error_code=TIMEOUT` |
| `cancelled` | `cancelled`, partial artifacts kept, no report | `cancelled` |

Finalize then converts the chosen draft to `FinalReport`. In a `best_effort` draft, deterministic code removes any statement or numeric table cell with a missing or unknown citation and records each removal under `confidence_notes.limitations`. A conflict note left with fewer than two positions is removed the same way. If no section has content left, the run is `failed / INSUFFICIENT_EVIDENCE`. Citations that only failed HG6 stay, with a limitation naming the section.

## 6. Request flow

1. `POST /research` validates input, inserts a `queued` run, returns **202** + `run_id` + links.
2. `run_service` starts the graph as a background `asyncio` task (status → `running`).
3. Retrieval → Verification → Synthesis → Critique; each step writes an `agent_traces` row and emits SSE events.
4. On fail, Synthesis revises using structured feedback; on pass/cap, Finalize writes `reports`, run totals and the citation map.
5. Client polls `GET /research/{id}`, streams `/stream`, or replays `/trace`.

## 7. Run lifecycle and concurrency

```
queued ▶ running ▶ completed (passed | best_effort)
                ├▶ failed (error_code)
                └▶ cancelled
```

| Concern | Design |
|---|---|
| Execution (MVP) | `asyncio.create_task` in the API process; state in Postgres |
| Execution (V2) | Celery/RQ + Redis workers; API only enqueues |
| Restart | Runs left `queued/running` become `failed / INTERRUPTED` at startup |
| Inside a run | Sub-queries via `asyncio.gather` (semaphore 4); claim LLM calls semaphore 4; agents themselves are sequential |
| Cancel | `cancel_requested` flag in DB; checked at each node entry and before each LLM call |
| Timeout | Deadline = start + `RUN_TIMEOUT_SECONDS`, checked in the same places; each LLM call's timeout is capped at the time left. `run_service` also wraps the graph in `asyncio.wait_for` (deadline + 30 s) as a backstop, which ends the run `failed/TIMEOUT` |
| Global guards | `RUN_TIMEOUT_SECONDS`, `RUN_MAX_COST_USD`, `MAX_SUBQUERIES`, `MAX_CONCURRENT_RUNS`, per-key rate limit |
| Events | In-process `EventBus` (per-run queue + history); also derivable from `agent_traces` for replay after restart |

## 8. Retrieval and indexing

| Scope | Content | Lifetime | Storage |
|---|---|---|---|
| **Internal (persistent)** | Uploaded company docs, prior reports | Until deleted | FAISS file + `documents` / `source_chunks` rows; hits are copied into the run ([DATABASE.md](DATABASE.md) §7) |
| **Run-scoped (ephemeral)** | Web chunks for one run | One run | In-memory ranking; chunk text saved in Postgres for citations |

Web content is time-sensitive, so it never pollutes the persistent index. **Chunk IDs** are `S{source}-C{chunk}`, stable within a run, e.g. `[S3-C2]`.

| Parameter | Default |
|---|---|
| Web results per sub-query | 8 |
| Internal k per sub-query | 5 (similarity floor 0.30) |
| Chunks kept per sub-query | 8 (README range 5–10) |
| Diversity rule | ≥ 2 distinct domains when available |
| Recency boost | Chunks dated within 12 months for `competitor_brief` and `regulatory_summary` |

## 9. Error handling

| Failure | Response |
|---|---|
| LLM 429/5xx/timeout | Retry ×5 with backoff + jitter (about 30 s), then fail the node |
| Invalid JSON/schema | One repair call with the validation error; second failure fails the node |
| Search provider down | Fallback provider → FAISS-only → fail only if zero chunks (`NO_SOURCES_FOUND`) |
| Budget exceeded | Stop LLM calls; route to finalize (table in §5) |
| Timeout | Route to finalize (table in §5) |
| LLM refusal or truncated output | Failed call, not retried (the same input gives the same result); fail the node with `LLM_FAILURE` |
| No claim survives | `INSUFFICIENT_EVIDENCE` |
| Unsafe URL | Skip and log |
| DB failure | Short retry; then fail the run |

Principle: **fail loudly, degrade gracefully.** Partial results are always labelled.

## 10. Observability

`agent_traces` (timing, tokens, summaries, tool calls) · `llm_calls` ledger (model, tokens, latency, cost) · JSON logs with `run_id` · `/metrics/summary` · Streamlit timeline. Traces store **summaries**, not full prompts, unless `TRACE_FULL_PROMPTS=true`.

## 11. Design decisions and trade-offs

| Decision | Alternative | Why | Gives up |
|---|---|---|---|
| Separate agents | One mega-prompt | Testable roles, isolated failures | More calls and latency |
| LangGraph | Hand-rolled loop | Typed state, conditional edges, visualisable | Framework dependency |
| RAG grounding | Pure generation | Prevents hallucination; enables citations | Quality bounded by retrieval |
| FAISS (embedded) | pgvector, Pinecone | Zero ops | No metadata filtering |
| Exact `IndexFlatIP` | IVF/HNSW | Small corpus | Won't scale to millions |
| Ephemeral web index | Persist everything | Avoid stale bleed | Re-embedding per run |
| LLM-as-judge | Trained NLI | Fast to build | Shared blind spots (mitigated) |
| Deterministic citation checker | LLM only | Independent trust anchor | Similarity threshold can misjudge paraphrases |
| Lenient draft, strict `FinalReport` | One strict schema | Critique can see and fix an uncited draft | Two models to keep in step |
| 220-token chunks | 500-token chunks | MiniLM reads only 256 tokens | Less context per chunk |
| Pydantic output | Free text | Parseable, validated | Repair retries |
| Cap = 3 | Unlimited | Bounded cost | May return best-effort |
| Show conflicts | Pick majority | Honest | Longer reports |
| In-process async | Celery now | Simple Compose | Runs lost on restart |
| Streamlit | React | Hours not days | Less customisable |
| Postgres + JSONB | NoSQL | Relational integrity | Migrations |

## 12. Cross-cutting rules

- **Prompts** live in `prompts/*.md` with a version header; the version is stored on trace rows.
- **Untrusted data:** retrieved text is wrapped in `<untrusted_source id=…>` tags and treated as data only.
- **Synthesis sees the claim table, not raw chunks**, so ungrounded content cannot re-enter.
- **Config** is read once by `config.py`; **cost** is accumulated in `llm_client`.

## 13. Security (summary)

Untrusted-data delimiters, no side-effecting agent tools, SSRF guard, hashed API keys, rate limits, run caps, secret redaction. Full checklist: [SECURITYCHECK.md](SECURITYCHECK.md).

## 14. Scaling and production path

| Concern | Today | Production |
|---|---|---|
| Execution | In-process async | Celery/Arq workers + Redis |
| Vector store | Embedded FAISS | pgvector or managed vector DB |
| Search cache | None | Redis keyed by normalised sub-query + date |
| Judge reliability | Prompted LLM | Benchmark vs labels; trained verifier; cross-model judging |
| Fact-checking | LLM verification | External fact-check APIs, primary-source connectors (filings, regulators) |
| Auth | Static key seeded to hashed table | OAuth/SSO, per-tenant quotas |
| Observability | Postgres + logs | OpenTelemetry, Langfuse/LangSmith, Grafana |
| Cost control | Per-run cap | Per-tenant budgets, model routing |
| Human oversight | None | Approval queue; reviewer edits become eval data |
| Data | Local volumes | Managed Postgres, S3 for exports and index snapshots |
