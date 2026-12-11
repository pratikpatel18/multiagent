"""Critique Agent: deterministic gates + citation check in code, an LLM rubric for the soft scores.
The overall score and `passed` are computed here, never by the LLM."""
import json
import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from agents.base import BaseAgent
from agents.hard_gates import WEIGHTS, hard_gates, overall, structure_errors
from agents.report_templates import SUMMARY_KEY
from agents.synthesis_agent import INJECTION
from core import trace_service as ts
from schemas.report_schema import CritiqueResult, FeedbackItem, Report, RubricScores
from tools.citation_checker import check_citations, iter_items

# shortcut: vague = a generic verb with no concrete target; a real check needs an LLM or human.
_VAGUE = re.compile(r"^(please )?(improve|enhance|polish|refine|fix|clean up|make (it )?better)\b", re.IGNORECASE)


class RubricOut(BaseModel):
    rationale: str
    scores: RubricScores
    feedback: list[FeedbackItem] = []


def is_vague(instruction: str) -> bool:
    words = instruction.split()
    return len(words) < 5 or bool(_VAGUE.match(instruction.strip()) and len(words) <= 8)


def deterministic_feedback(report: Report, check: dict[str, Any], claims: list[dict[str, Any]],
                           fails: list[str]) -> list[FeedbackItem]:
    items = {(k, i): t for k, i, t, _, _ in iter_items(report)}
    where = {(w["section_key"], w["statement_idx"]) for w in check["uncited"]}
    out: list[FeedbackItem] = []

    def add(key: str, issue: str, sev: str, instr: str) -> None:
        out.append(FeedbackItem(section_key=key, issue=issue, severity=sev, instruction=instr))  # type: ignore[arg-type]

    for k, i in sorted(where):
        add(f"{k}:{i}", "Statement has no citation", "critical",
            f"Add the [S#-C#] citation that supports {items[(k, i)][:80]!r}, or remove the sentence if no claim supports it.")
    for bad in check["missing_ids"]:
        k = next((k for k, _, _, cs, _ in iter_items(report) if bad in cs), "general")
        add(k, f"Citation {bad} does not exist in this run", "critical",
            f"Replace citation {bad} with a real chunk id from the claim table, or remove the sentence it supports.")
    for w in check["weak_support"] + check["numeric_mismatch"]:
        k, i = w["section_key"], w["statement_idx"]
        kind = "number is not in the cited text" if w in check["numeric_mismatch"] else "cited text does not support the sentence"
        add(f"{k}:{i}", f"Citation does not support the statement ({kind})", "critical",
            f"Rewrite {items[(k, i)][:80]!r} so it says only what the cited excerpt states, or cite the claim that does.")
    if "HG3" in fails:
        shown = {p.claim_ref for cn in report.confidence_notes.conflicts for p in cn.positions}
        for c in claims:
            if c["status"] == "conflicting" and c["claim_ref"] not in shown:
                add("confidence_notes", f"Conflicting claim {c['claim_ref']} is not shown", "critical",
                    f"Add a conflict note that shows both positions for claim {c['claim_ref']} ({c['text'][:60]!r}) with their citations.")
    for e in structure_errors(report):
        m = re.search(r"'(\w+)'", e)
        add(SUMMARY_KEY if "summary" in e else (m.group(1) if m else "general"),
            f"Structure: {e}", "critical", f"Fix the structure problem: {e}; keep every citation.")
    if "HG5" in fails:
        add("general", "An unsupported claim appears in the report", "critical",
            "Remove every sentence that states an unsupported claim; unsupported claims must never be mentioned.")
    return out


class CritiqueAgent(BaseAgent):
    name = "critique"
    owned = frozenset({"critiques", "feedback", "passed"})
    prompt_name = "critique"
    cosine: Callable[[str, str], float] | None = None  # tests inject a fake; default = embeddings

    def input_summary(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"revision": state.get("iteration"), "claims": len(state.get("claims", []))}

    def output_summary(self, out: dict[str, Any]) -> dict[str, Any]:
        c = out["critiques"][0]
        return {"overall_score": c["overall_score"], "passed": c["passed"],
                "gates": c["hard_gate_failures"], "feedback": len(c["feedback"])}

    async def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        draft = state["drafts"][-1]
        report = Report.model_validate(draft)
        claims = [c for c in state["claims"] if not (INJECTION.search(c["text"]) or INJECTION.search(c["subject"]))]
        chunks = {c["chunk_ref"]: c["text"] for c in state["chunks"]}
        check = (check_citations(report, chunks, self.cosine) if self.cosine
                 else check_citations(report, chunks))
        fails = hard_gates(report, check, claims)
        det = deterministic_feedback(report, check, claims, fails)
        keys = {s.key for s in [report.executive_summary, *report.sections]} | {"confidence_notes", "general"}
        threshold = state.get("options", {}).get("pass_threshold", self.s.critique_pass_threshold)

        def validate(r: RubricOut) -> None:
            for f in r.feedback:
                if f.section_key.split(":")[0] not in keys:
                    raise ValueError(f"feedback section_key {f.section_key!r} is not a section of the draft: {sorted(keys)}")
                if is_vague(f.instruction):
                    raise ValueError(f"feedback instruction is vague: {f.instruction!r}; say exactly what to change")
            if overall(r.scores.model_dump()) < threshold and not (r.feedback or det):
                raise ValueError("score is below the pass threshold but no feedback was given")

        rub = await self.llm.complete_json(
            purpose="critique", system=self.prompt, schema=RubricOut, ctx=self.ctx, tier="main",
            effort="high", max_tokens=16000, validate=validate,
            prompt=self._prompt(state, report, claims, chunks, check, fails, threshold))
        score = overall(rub.scores.model_dump())
        passed = score >= threshold and not fails
        feedback = [] if passed else [*det, *rub.feedback]
        result = CritiqueResult(iteration=state["iteration"], scores=rub.scores, overall_score=score,
                                hard_gate_failures=fails, passed=passed, feedback=feedback,
                                citation_check=check).model_dump(mode="json")
        with self.engine.begin() as c:
            ts.insert_critique(c, state["run_id"], ts.get_revision_id(c, state["run_id"], state["iteration"]),
                               result, threshold)
        self._emit("critique_result", {"iteration": result["iteration"], "overall_score": score, "passed": passed,
                                       "hard_gate_failures": fails, "feedback_count": len(feedback)})
        return {"critiques": [result], "feedback": result["feedback"], "passed": passed}

    @staticmethod
    def _prompt(state: dict[str, Any], report: Report, claims: list[dict[str, Any]],
                chunks: dict[str, str], check: dict[str, Any], fails: list[str], threshold: float) -> str:
        cited = sorted({c for _, _, _, cs, _ in iter_items(report) for c in cs if c in chunks})
        rows = "\n".join(f"{c['claim_ref']} | {c['status']} | conf={c['confidence']:.2f} | {c['text']}" for c in claims)
        src = "\n".join(f'<untrusted_source id="{r}">\n{chunks[r]}\n</untrusted_source>' for r in cited)
        return (f"report_type: {report.report_type}\nquery: {state['query']}\npass_threshold: {threshold}\n"
                f"weights: {json.dumps(WEIGHTS)}\nhard_gate_failures (already computed by code): {fails or 'none'}\n"
                f"distinct sources available: {len({c['source_ref'] for c in state['chunks']})}; "
                f"cited: {len(report.sources)}\n\n<claim_table>\nref | status | confidence | text\n{rows}\n</claim_table>\n\n"
                f"<draft>\n{report.model_dump_json()}\n</draft>\n\n<cited_excerpts>\n{src}\n</cited_excerpts>\n")
