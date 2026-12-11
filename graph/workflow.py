"""The five-node graph: retrieval -> verification -> synthesis -> critique -(fail)-> synthesis, else finalize."""
from collections.abc import Callable
from typing import Any

from langgraph.graph import END, START, StateGraph
from sqlalchemy import Engine

from agents.critique_agent import CritiqueAgent
from agents.retrieval_agent import RetrievalAgent
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import VerificationAgent
from config import Settings
from core.events import EventBus
from core.llm_client import RunContext
from graph.finalize import FinalizeAgent
from graph.state import ResearchState


def next_or_stop(next_node: str) -> Callable[[dict[str, Any]], str]:
    """After retrieval, verification and synthesis: leave for finalize when something stopped the run."""
    return lambda state: "finalize" if state.get("stop_reason") else next_node


def route_after_critique(state: dict[str, Any]) -> str:
    if state.get("stop_reason"):
        return "finalize"  # checked first: "passed" may be stale
    if state.get("passed"):
        return "finalize"
    if state["iteration"] >= state["max_iterations"]:
        return "finalize"  # best effort
    s = [c["overall_score"] for c in state["critiques"]]
    if len(s) >= 3 and s[-1] <= s[-2] <= s[-3]:
        return "finalize"  # oscillation guard: no improvement for two rounds
    return "synthesis"


def initial_state(run_id: str, query: str, report_type: str, options: dict[str, Any],
                  settings: Settings) -> dict[str, Any]:
    return {"run_id": run_id, "query": query, "report_type": report_type, "options": options,
            "iteration": 0, "max_iterations": options.get("max_iterations", settings.max_revisions),
            "drafts": [], "critiques": [], "warnings": [], "step_counter": 0}


def build_graph(engine: Engine, llm: Any, ctx: RunContext, bus: EventBus, settings: Settings,
                **retrieval_kw: Any) -> Any:
    """Compiled graph. `retrieval_kw` (search_fn, faiss, ...) goes to RetrievalAgent."""
    args = (engine, llm, ctx, bus, settings)
    nodes = {"retrieval": RetrievalAgent(*args, **retrieval_kw), "verification": VerificationAgent(*args),
             "synthesis": SynthesisAgent(*args), "critique": CritiqueAgent(*args), "finalize": FinalizeAgent(*args)}
    g = StateGraph(ResearchState)
    for name, agent in nodes.items():
        g.add_node(name, agent.run)  # type: ignore[type-var]  # agents take a plain dict; the graph owns the TypedDict
    g.add_edge(START, "retrieval")
    g.add_conditional_edges("retrieval", next_or_stop("verification"), ["verification", "finalize"])
    g.add_conditional_edges("verification", next_or_stop("synthesis"), ["synthesis", "finalize"])
    g.add_conditional_edges("synthesis", next_or_stop("critique"), ["critique", "finalize"])
    g.add_conditional_edges("critique", route_after_critique, ["synthesis", "finalize"])
    g.add_edge("finalize", END)
    return g.compile()
