"""
The LangGraph workflow - this is where "multi-agent" becomes "workflow automation".

    START
      |
  market_research ──> vendor ──(no reorder)──────────────────┐
                         |                                    |
                    (reorder needed)                          v
                         v                                 finalize ──> END
                       buyer ──(accept / walk_away)───────────^
                       ^   |                                  |
                (counter)  (offer)                            |
                       |   v                                  |
                     supplier ──(accept / reject)─────────────┘
"""
import uuid

from langgraph.graph import END, START, StateGraph

from . import config
from .agents import (ProcurementState, buyer_agent, finalize, market_research_agent,
                     supplier_agent, vendor_agent)


def route_after_vendor(state: ProcurementState) -> str:
    return "buyer" if state["plan"]["reorder_needed"] else "finalize"


def route_after_buyer(state: ProcurementState) -> str:
    return "supplier" if state["last_buyer"]["action"] == "offer" else "finalize"


def route_after_supplier(state: ProcurementState) -> str:
    return "buyer" if state["last_supplier"]["action"] == "counter" else "finalize"


def build_graph():
    g = StateGraph(ProcurementState)
    g.add_node("market_research", market_research_agent)
    g.add_node("vendor", vendor_agent)
    g.add_node("buyer", buyer_agent)
    g.add_node("supplier", supplier_agent)
    g.add_node("finalize", finalize)

    g.add_edge(START, "market_research")
    g.add_edge("market_research", "vendor")
    g.add_conditional_edges("vendor", route_after_vendor, ["buyer", "finalize"])
    g.add_conditional_edges("buyer", route_after_buyer, ["supplier", "finalize"])
    g.add_conditional_edges("supplier", route_after_supplier, ["buyer", "finalize"])
    g.add_edge("finalize", END)
    return g.compile()


GRAPH = build_graph()


def initial_state(sku: str, max_rounds: int | None = None) -> ProcurementState:
    return {"run_id": uuid.uuid4().hex[:8], "sku": sku,
            "max_rounds": max_rounds or config.MAX_ROUNDS,
            "round": 0, "offers": [], "messages": [], "tokens": 0}


def run_stream(sku: str, max_rounds: int | None = None):
    """Yield (node_name, update_dict) as each agent finishes - used for live UI streaming."""
    state = initial_state(sku, max_rounds)
    yield "start", {"run_id": state["run_id"], "sku": sku, "max_rounds": state["max_rounds"],
                    "mode": "mock" if config.MOCK_LLM else f"groq:{config.GROQ_MODEL}"}
    # recursion_limit guards against runaway agent loops
    for chunk in GRAPH.stream(state, stream_mode="updates", config={"recursion_limit": 40}):
        for node, update in chunk.items():
            yield node, update


def run(sku: str, max_rounds: int | None = None) -> dict:
    """Blocking run - handy for scripts and tests."""
    return GRAPH.invoke(initial_state(sku, max_rounds), config={"recursion_limit": 40})


if __name__ == "__main__":  # python -m app.graph RICE-BAS-5KG
    import sys
    from .database import init_db
    init_db()
    for node, upd in run_stream(sys.argv[1] if len(sys.argv) > 1 else "OIL-SUN-1L"):
        for m in upd.get("messages", []):
            print(f'[{m["agent"]}] ({m["kind"]}, {m["mode"]}) {m["text"]}')
