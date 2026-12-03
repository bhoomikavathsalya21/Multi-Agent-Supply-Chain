"""
Run:  python -m tests.test_workflow
No API key needed. Checks the full graph in mock mode, then plugs in a
"misbehaving LLM" to prove the guardrails hold even when the model goes rogue.
"""
import os
import random

os.environ["MOCK_LLM"] = "true"
os.environ["DB_PATH"] = "data/test.db"

from app import agents, tools  # noqa: E402
from app.database import init_db  # noqa: E402
from app.graph import run  # noqa: E402


def test_mock_run():
    init_db(reset=True)
    for p in tools.get_products():
        s = run(p["sku"])
        assert s["outcome"]["status"] in ("PO_CREATED", "NO_DEAL", "NO_ORDER"), s["outcome"]
        print(f'{p["sku"]:14} -> {s["outcome"]["status"]:10} rounds={s.get("round", 0)}')
    assert run("WATER-1L-12")["outcome"]["status"] == "NO_ORDER"


def test_guardrails_with_rogue_llm():
    """LLM returns random/nonsense prices & actions; business rules must still hold."""
    init_db(reset=True)
    rnd = random.Random(7)

    def rogue(system, user, fallback, **kw):
        good = fallback()
        good["price"] = rnd.choice([1, 10_000, good.get("price", 0)])
        good["action"] = rnd.choice(["accept", "offer", "counter", "reject", "walk_away", "lol"])
        good["supplier_id"] = rnd.choice([999, good.get("supplier_id")])
        good["recommended_qty"] = rnd.choice([10**6, good.get("recommended_qty", 0)])
        return good, {"mode": "rogue", "tokens": 0}

    agents.ask_json = rogue
    for _ in range(20):
        for sku in ("OIL-SUN-1L", "DAL-TOOR-1KG", "NOOD-INST-4P"):
            s = run(sku, max_rounds=3)
            o = s["outcome"]
            assert s["round"] <= 4
            if o["status"] == "PO_CREATED":
                floor = tools.get_supplier_private_terms(sku, s["supplier"]["supplier_id"])["floor_price"]
                assert floor <= o["unit_price"] <= s["price_ctx"]["max_budget"], o
                assert o["qty"] <= s["supplier"]["available_qty"]
    print("guardrails held across 60 rogue runs")


if __name__ == "__main__":
    test_mock_run()
    test_guardrails_with_rogue_llm()
    print("ALL TESTS PASSED")
