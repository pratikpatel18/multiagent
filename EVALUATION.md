# EVALUATION.md: Benchmark and measurement protocol

> v1.0 · How to produce **honest** numbers. Rule: a number may appear on a resume or in the README only if this protocol produced it.

## 1. What we measure

| Metric | Definition | Source |
|---|---|---|
| Time per report | `duration_ms` per run; compare with a hand-timed manual baseline on ≥ 3 queries | `benchmark_items`, `v_benchmark_summary` |
| Independent sources cited | Distinct domains among chunks cited in the final report | `v_run_metrics` |
| First-pass critique rate | % of runs whose iteration-1 critique passed | `critiques` |
| Spot-checked grounding | % of sampled claims where the cited chunk really supports the claim | `claim_labels`, `v_benchmark_accuracy` |
| Score lift | Mean (final score − first score) | `v_summary_metrics` |
| Cost per report | Sum of `llm_calls.cost_usd` | `research_runs.total_cost_usd` |
| Iterations used | Mean revisions per run | `research_runs.iterations_used` |

Report **both** first-pass rate and final pass rate; hiding the first one would be misleading.

## 2. Benchmark set

15–20 queries in `benchmarks/queries.yaml`, written **before** running and not tuned afterwards.

| Type | Count | Example |
|---|---|---|
| `competitor_brief` | ≈ 12 | "Compare pricing changes of Mixpanel, Amplitude and Heap in 2026" |
| `sales_call_prep` | ≈ 4 | "Research Freshworks: funding, recent news, likely pain points" |
| `regulatory_summary` | ≈ 3 | "Summarise key obligations of India's DPDP Act for SaaS vendors" |

Mix easy (well-covered) and hard (sparse/conflicting) topics. Record the date of the run: web content changes.

## 3. Procedure

1. Freeze the code version and prompt versions; tag the commit.
2. Run `python -m benchmarks.run_benchmark` (sequential, one config). Save `benchmarks/results.md` and the DB dump.
3. **Manual baseline (≥ 3 queries):** with a stopwatch, do the same task by hand, covering search, reading ≥ 3 sources, note-taking and writing a similar brief. Record minutes via `PATCH /benchmarks/{id}/items/{item_id}`. Do these before looking at the pipeline output to avoid bias.
4. **Spot-check (~50 claims):** sample uniformly at random across runs (fixed seed), stratified so each status (`verified`, `low_confidence`, `conflicting`) is represented. For each claim open its cited chunk, decide **grounded / not grounded**, and label error type: `false_verified` · `false_conflict` · `wrong_chunk` · `other` (dashboard E10 or `POST /research/{id}/claims/{ref}/label`).
5. Compute the summaries (`v_benchmark_summary`, `v_benchmark_accuracy`); generate `results.md`.
6. Copy **only** these numbers into the README; include n (queries and claims), date, models, and caveats.

## 4. Labelling guide

| Judgement | Rule |
|---|---|
| Grounded | The chunk states or clearly implies the claim, including the number/date |
| Not grounded | Chunk is on-topic but doesn't contain the claim, or the numbers differ |
| Ambiguous | Mark not grounded and add a note; don't be generous |

If possible, have a second person label 20 claims to estimate inter-annotator agreement; report it.

## 5. Interpreting results

- Accuracy < 85 % → tighten verification prompts, raise `min_independent_sources`, review `false_verified` cases (see optional X2).
- First-pass rate very low → loosen nothing; inspect common critique feedback and fix retrieval/synthesis prompts.
- Large speed-up but low grounding → speed claim is worthless; say so.
- Cost over budget → use the fast model for extraction, reduce `top_k`/`max_subqueries`.

## 6. Reporting template (`benchmarks/results.md`)

```markdown
# Benchmark results: <date>
Config: models, prompt versions, thresholds, commit SHA. n = <queries> queries, <claims> spot-checked claims.

| Metric | Value | Notes |
|---|---|---|
| Avg pipeline time | x.x min | p50 / p95 |
| Manual baseline | xxx min (n=3) | hand-timed by <name> |
| Speed-up | x× | only on the 3 baseline queries |
| First-pass pass rate | xx % | final pass rate xx % |
| Independent sources / report | x.x | |
| Grounded claims | xx % (n=50) | errors: false_verified x, wrong_chunk y |
| Score lift (draft 1 → final) | +0.xx | |
| Cost / report | $0.xx | |

Limitations: LLM judge, sample sizes, single run date, search drift.
```

## 7. Threats to validity (write these down)

Small n · queries chosen by the author · manual baseline by one person · web content drifts between runs · the labeller knows the pipeline's output · same model family generates and judges.

## 8. Resume-safe phrasing

Good: "Reduced research-report turnaround from ~2 h (hand-timed, n=3) to ~4 min on a 15-query benchmark; 9X % of 50 spot-checked claims were grounded." Bad: any number not in `results.md`, or "100 % accurate".

## 9. HG6 cosine cutoff calibration (Phase 7)

**Data:** `eval/calibration_pairs.json`: 31 (statement, chunk) pairs without numbers (numbers go through the numeric check, not the cosine). Chunks are real web passages retrieved with Tavily (Notion/Coda pricing, GDPR Article 33). Statements were written by the author: 16 faithful paraphrases (`pos`), 9 same-topic claims the chunk does not make (`hard_neg`), 6 off-topic (`easy_neg`). Reproduce: `PYTHONPATH=. python scripts/calibrate_threshold.py`.

| Group | n | min | median | max (cosine) |
|---|---|---|---|---|
| supported | 16 | 0.38 | 0.55 | 0.73 |
| same-topic, not stated | 9 | 0.19 | 0.45 | 0.65 |
| off-topic | 6 | 0.00 | 0.08 | 0.21 |

| Cutoff | supported kept | off-topic rejected | same-topic rejected | accuracy |
|---|---|---|---|---|
| 0.35 | 16/16 | 6/6 | 2/9 | 0.77 |
| 0.40 | 15/16 | 6/6 | 3/9 | 0.77 |
| **0.45** | **14/16** | **6/6** | **4/9** | **0.77** |
| 0.50 | 9/16 | 6/6 | 5/9 | 0.65 |
| 0.55 | 8/16 | 6/6 | 7/9 | 0.68 |

**Decision:** keep **0.45**. Accuracy is flat from 0.35 to 0.45 and drops fast above 0.50 (it rejects true paraphrases); 0.45 is the top of the plateau, so it catches the most wrong citations without that drop. Cost: 2 of 16 true statements (cosine 0.38 to 0.45) are flagged and get one revision round.

**What it cannot do:** cosine does not see negation or invented details on the same topic (5 of 9 such claims scored above 0.45). That is the rubric LLM's and the verification judge's job; HG6 is a cheap floor against off-topic citations, not proof of support.

**Threats to validity:** 31 pairs, one annotator, cutoff chosen and measured on the same set, statements written by the author rather than by the writer model. Re-run on real Synthesis output once the live gates are open (`tests/unit/test_calibration.py` guards the current numbers).

