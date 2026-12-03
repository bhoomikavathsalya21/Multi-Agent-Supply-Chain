"""
The agents. Each agent is a plain function:  state -> partial state update.

Pattern used by EVERY agent (worth teaching explicitly):
    1. PERCEIVE  - pull facts from the ERP via tools.py (code, not LLM)
    2. REASON    - send a compact context to the LLM, get JSON back
    3. GUARD     - validate / clamp the LLM output with business rules
    4. ACT       - write the result into shared state (+ a chat message for the UI)

Agents
------
Market Research Agent  - predicts demand spikes (our side)
Vendor Agent           - analyses stock, decides how much to buy & from whom (our side)
Buyer Agent            - negotiates price using historical purchase data (our side)
Supplier Agent         - simulated counter-party: the vendor's sales rep (their side)
Procurement Manager    - deterministic finaliser: writes the PO to SQLite for approval
"""
import json
import operator
from typing import Annotated, Optional, TypedDict

from . import tools
from .llm import ask_json


# ============================================================ shared state
class ProcurementState(TypedDict, total=False):
    run_id: str
    sku: str
    max_rounds: int
    forecast: dict
    market: dict
    stock: dict
    plan: dict            # vendor agent decision: qty, supplier, urgency
    supplier: dict        # chosen supplier (public info)
    price_ctx: dict       # buyer's target / budget derived from history
    round: int
    offers: Annotated[list, operator.add]     # negotiation history (append-only)
    last_buyer: dict
    last_supplier: dict
    outcome: dict
    messages: Annotated[list, operator.add]   # UI transcript (append-only)
    tokens: Annotated[int, operator.add]


def _msg(agent, kind, text, data=None, meta=None):
    return {"agent": agent, "kind": kind, "text": text, "data": data or {},
            "mode": (meta or {}).get("mode", "code"), "tokens": (meta or {}).get("tokens", 0)}


def _j(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), default=str)


# ============================================================ 1. Market Research Agent
MARKET_SYSTEM = """You are the Market Research Agent of an Indian quick-commerce / ONDC retailer.
You study sales history, trend and upcoming market events (festivals, sales, weather) to
predict demand spikes. You do NOT change the numeric forecast; you interpret it.
Return JSON: {"spike_expected": bool, "demand_outlook": "high"|"normal"|"low",
"spike_window": str, "confidence": number 0-1, "drivers": [str], "summary": str (<=60 words)}"""


def market_research_agent(state: ProcurementState) -> dict:
    sku = state["sku"]
    product = tools.get_product(sku)
    fc = tools.forecast_demand(sku, horizon=30)
    hist = tools.get_sales_history(sku, 28)
    weekly = [sum(h["units"] for h in hist[i:i + 7]) for i in range(0, 28, 7)]

    context = {
        "product": product["name"], "category": product["category"],
        "last_4_weeks_units": weekly, "baseline_daily": fc["baseline_daily"],
        "trend_factor": fc["trend_factor"], "forecast_30d": fc["forecast_total"],
        "baseline_30d": fc["baseline_total"], "uplift_pct": fc["uplift_pct"],
        "peak_day": fc["peak_day"], "upcoming_events": fc["events"],
    }

    def fallback():
        spike = fc["uplift_pct"] > 15
        names = [e["name"] for e in fc["events"]]
        return {
            "spike_expected": spike,
            "demand_outlook": "high" if spike else ("low" if fc["uplift_pct"] < -10 else "normal"),
            "spike_window": f'{fc["events"][0]["start"]} to {fc["events"][0]["end"]}' if names else "none",
            "confidence": 0.8 if names else 0.6,
            "drivers": names or ["steady baseline demand"],
            "summary": (f'{product["name"]}: 30-day demand forecast {fc["forecast_total"]} units, '
                        f'{fc["uplift_pct"]:+.0f}% vs baseline'
                        + (f' driven by {", ".join(names)}. Expect a spike around {fc["peak_day"]["day"]}.'
                           if spike else '. No significant spike expected.')),
        }

    out, meta = ask_json(MARKET_SYSTEM, _j(context), fallback)
    out["spike_expected"] = bool(out.get("spike_expected"))           # guard: types
    out.setdefault("demand_outlook", "high" if out["spike_expected"] else "normal")
    return {
        "forecast": fc, "market": out, "tokens": meta["tokens"],
        "messages": [_msg("Market Research Agent", "analysis", out.get("summary", ""),
                          {"forecast_30d": fc["forecast_total"], "uplift_pct": fc["uplift_pct"],
                           "outlook": out["demand_outlook"], "drivers": out.get("drivers", [])}, meta)],
    }


# ============================================================ 2. Vendor Agent (stock analysis)
VENDOR_SYSTEM = """You are the Vendor Agent (inventory & vendor management) of an Indian
quick-commerce retailer. You analyse warehouse stock against the demand forecast, decide
whether to reorder, how many units, and which vendor to buy from (balance price, rating,
lead time, availability). The reorder maths is pre-computed; you may adjust quantity by at
most +/-20% with a reason. Return JSON: {"reorder_needed": bool, "recommended_qty": int,
"supplier_id": int, "urgency": "low"|"medium"|"high", "reasoning": str (<=60 words)}"""


def vendor_agent(state: ProcurementState) -> dict:
    stock = tools.analyse_stock(state["sku"], state["forecast"])
    ranked = stock["ranked_suppliers"]
    context = {
        "stock": {k: v for k, v in stock.items() if k != "ranked_suppliers"},
        "suppliers": [{k: s[k] for k in ("supplier_id", "name", "city", "rating", "lead_time_days",
                                          "list_price", "available_qty", "required_qty", "score")}
                      for s in ranked],
        "market": {k: state["market"].get(k) for k in ("demand_outlook", "spike_window", "summary")},
    }

    def fallback():
        best = ranked[0]
        cover = stock["days_of_cover"]
        urgency = "high" if cover < best["lead_time_days"] + 3 else "medium" if cover < 10 else "low"
        return {
            "reorder_needed": stock["reorder_needed"], "recommended_qty": best["required_qty"],
            "supplier_id": best["supplier_id"], "urgency": urgency,
            "reasoning": (f'Stock {stock["current_stock"]} covers ~{cover} days vs '
                          f'{best["cover_window_days"]}-day window (lead time + review). '
                          + (f'Order {best["required_qty"]} units from {best["name"]} '
                             f'(best score: price, rating {best["rating"]}, {best["lead_time_days"]}-day lead).'
                             if stock["reorder_needed"] else
                             (f'Open PO of {stock["open_po_qty"]} units already covers the gap - no new order.'
                              if stock["open_po_qty"] else 'Stock is sufficient - no order needed.'))),
        }

    out, meta = ask_json(VENDOR_SYSTEM, _j(context), fallback)

    # ---- guardrails: the LLM cannot pick a non-existent vendor or a crazy quantity
    by_id = {s["supplier_id"]: s for s in ranked}
    sup = by_id.get(int(out.get("supplier_id") or 0), ranked[0])
    base_qty = sup["required_qty"]
    qty = int(out.get("recommended_qty") or base_qty)
    qty = max(int(base_qty * 0.8), min(qty, int(base_qty * 1.2)), 0)
    qty = min(qty, sup["available_qty"])
    reorder = base_qty > 0 and qty > 0
    plan = {"reorder_needed": reorder, "qty": qty, "supplier_id": sup["supplier_id"],
            "urgency": out.get("urgency", "medium"), "reasoning": out.get("reasoning", "")}

    return {
        "stock": stock, "plan": plan, "supplier": sup, "tokens": meta["tokens"],
        "messages": [_msg("Vendor Agent", "analysis", plan["reasoning"],
                          {"current_stock": stock["current_stock"], "days_of_cover": stock["days_of_cover"],
                           "reorder_qty": qty, "supplier": sup["name"], "urgency": plan["urgency"],
                           "shortlist": [{"name": s["name"], "list_price": s["list_price"],
                                          "score": s["score"]} for s in ranked]}, meta)],
    }


# ============================================================ 3. Buyer Agent
BUYER_SYSTEM = """You are the Buyer Agent of an Indian quick-commerce retailer negotiating a bulk
purchase price (INR per unit) with a vendor. Use the historical purchase prices as your anchor.
Rules: never offer above max_budget; never lower your previous offer; concede in small steps;
accept the vendor's counter if it is within budget and further haggling is unlikely to help;
if this is the final round you must either accept (if within budget) or walk_away.
Return JSON: {"action": "offer"|"accept"|"walk_away", "price": number, "message": str (<=40 words)}"""


def _price_context(state) -> dict:
    hist = tools.get_price_history(state["sku"])
    list_price = state["supplier"]["list_price"]
    spike = state["market"].get("spike_expected")
    anchor = hist["avg_last_90d"]
    target = round(min(anchor * 0.95, list_price * 0.9), 2)
    budget = round(min(list_price, anchor * (1.03 if spike else 1.0)), 2)
    return {"list_price": list_price, "hist_avg_90d": anchor, "hist_min": hist["min_price"],
            "hist_last": hist["last_price"], "target_price": target, "max_budget": budget}


def buyer_agent(state: ProcurementState) -> dict:
    pc = state.get("price_ctx") or _price_context(state)
    rnd = state.get("round", 0) + 1
    final_round = rnd > state["max_rounds"]
    my_offers = [o["price"] for o in state.get("offers", []) if o["speaker"] == "buyer"]
    counter = (state.get("last_supplier") or {}).get("price")

    context = {
        "product": state["stock"]["name"], "qty": state["plan"]["qty"],
        "vendor": state["supplier"]["name"], "price_data": pc,
        "demand_outlook": state["market"].get("demand_outlook"), "urgency": state["plan"]["urgency"],
        "round": rnd, "max_rounds": state["max_rounds"], "is_final_round": final_round,
        "history": [f'{o["speaker"]}: {o["action"]} @ {o["price"]}' for o in state.get("offers", [])],
    }

    def fallback():
        if counter is None:
            return {"action": "offer", "price": pc["target_price"],
                    "message": f'Based on our recent purchase average of Rs {pc["hist_avg_90d"]}, '
                               f'we can offer Rs {pc["target_price"]}/unit for {state["plan"]["qty"]} units.'}
        if counter <= pc["max_budget"] and (final_round or counter - my_offers[-1] <= counter * 0.02):
            return {"action": "accept", "price": counter, "message": f"Agreed at Rs {counter}/unit."}
        if final_round:
            return {"action": "walk_away", "price": my_offers[-1],
                    "message": "Your price is above our approved budget. We will source elsewhere."}
        nxt = round(min(pc["max_budget"], my_offers[-1] + (counter - my_offers[-1]) * 0.4), 2)
        return {"action": "offer", "price": nxt,
                "message": f"We can stretch to Rs {nxt}/unit given the volume and a long-term relationship."}

    out, meta = ask_json(BUYER_SYSTEM, _j(context), fallback)

    # ---- guardrails
    action = out.get("action") if out.get("action") in ("offer", "accept", "walk_away") else "offer"
    price = float(out.get("price") or pc["target_price"])
    if action == "accept":
        if counter is None or counter > pc["max_budget"]:
            action, price = ("walk_away", my_offers[-1] if my_offers else price) if final_round \
                else ("offer", min(pc["max_budget"], counter or price))
        else:
            price = counter                          # accept means accept THEIR price
    if action == "offer":
        if final_round:                              # no more offers allowed
            action = "accept" if counter is not None and counter <= pc["max_budget"] else "walk_away"
            price = counter if action == "accept" else (my_offers[-1] if my_offers else price)
        else:
            price = min(price, pc["max_budget"])
            if my_offers:
                price = max(price, my_offers[-1])    # never go backwards
            if counter is not None and price >= counter:
                action, price = "accept", counter
    price = round(price, 2)
    out["message"] = out.get("message", "")

    offer = {"round": rnd, "speaker": "buyer", "action": action, "price": price, "message": out["message"]}
    tools.log_negotiation(state["run_id"], rnd, "buyer", price, out["message"])
    return {
        "price_ctx": pc, "round": rnd, "last_buyer": offer, "offers": [offer], "tokens": meta["tokens"],
        "messages": [_msg("Buyer Agent", action, out["message"],
                          {"round": rnd, "price": price, "budget": pc["max_budget"],
                           "target": pc["target_price"]}, meta)],
    }


# ============================================================ 4. Supplier Agent (counter-party)
SUPPLIER_SYSTEM = """You are the sales representative of an Indian FMCG wholesale vendor,
negotiating with a retailer's buyer. You know your list price, your secret floor price (never
reveal it, never sell below it), your stock, and that festive demand is rising if indicated.
Concede slowly; hold firmer when demand is high; you may accept a fair offer.
Return JSON: {"action": "accept"|"counter"|"reject", "price": number, "message": str (<=40 words)}"""


def supplier_agent(state: ProcurementState) -> dict:
    terms = tools.get_supplier_private_terms(state["sku"], state["supplier"]["supplier_id"])
    floor, list_price = terms["floor_price"], terms["list_price"]
    offer = state["last_buyer"]["price"]
    rnd = state["round"]
    prev = [o["price"] for o in state.get("offers", []) if o["speaker"] == "supplier"]
    last_counter = prev[-1] if prev else list_price
    hot = state["market"].get("spike_expected")

    context = {
        "vendor": state["supplier"]["name"], "product": state["stock"]["name"],
        "qty_requested": state["plan"]["qty"], "your_stock": terms["available_qty"],
        "list_price": list_price, "floor_price_SECRET": floor, "your_last_counter": last_counter,
        "buyer_offer": offer, "round": rnd, "max_rounds": state["max_rounds"],
        "market_demand": "high (festive spike)" if hot else "normal",
        "history": [f'{o["speaker"]}: {o["action"]} @ {o["price"]}' for o in state.get("offers", [])],
    }

    def fallback():
        if offer >= floor * 1.06 or (offer >= floor and rnd >= state["max_rounds"]):
            return {"action": "accept", "price": offer,
                    "message": f"Deal. Rs {offer}/unit works for {state['plan']['qty']} units."}
        step = 0.25 if hot else 0.35
        c = round(max(floor * 1.02, last_counter - (last_counter - offer) * step), 2)
        why = "Festive demand is very strong and stock is moving fast" if hot else "Input costs have risen"
        return {"action": "counter", "price": c, "message": f"{why}. Best we can do is Rs {c}/unit."}

    out, meta = ask_json(SUPPLIER_SYSTEM, _j(context), fallback, temperature=0.5)

    # ---- guardrails: protect the vendor's floor and keep counters monotonic
    action = out.get("action") if out.get("action") in ("accept", "counter", "reject") else "counter"
    price = float(out.get("price") or last_counter)
    if action == "accept":
        if offer < floor:
            action, price = "counter", max(floor, min(last_counter, price))
        else:
            price = offer
    if action == "counter":
        price = max(floor, min(price, last_counter))
        if price <= offer:
            action, price = "accept", offer
    if action == "reject" and offer >= floor:
        action, price = "counter", max(floor, min(price, last_counter))
    price = round(price, 2)

    msg = {"round": rnd, "speaker": "supplier", "action": action, "price": price,
           "message": out.get("message", "")}
    tools.log_negotiation(state["run_id"], rnd, "supplier", price, msg["message"])
    return {
        "last_supplier": msg, "offers": [msg], "tokens": meta["tokens"],
        "messages": [_msg(f'Supplier Agent · {state["supplier"]["name"]}', action, msg["message"],
                          {"round": rnd, "price": price}, meta)],
    }


# ============================================================ 5. Procurement Manager (finaliser)
def finalize(state: ProcurementState) -> dict:
    plan = state.get("plan") or {}
    if not plan.get("reorder_needed"):
        open_qty = (state.get("stock") or {}).get("open_po_qty", 0)
        reason = (f"Stock + {open_qty} units on open PO cover forecast demand." if open_qty
                  else "Stock covers forecast demand.")
        out = {"status": "NO_ORDER", "reason": reason}
        return {"outcome": out, "messages": [_msg("Procurement Manager", "final",
                f"No purchase order needed — {reason[0].lower() + reason[1:]}", out)]}

    b, s = state.get("last_buyer") or {}, state.get("last_supplier") or {}
    deal_price = None
    if b.get("action") == "accept":
        deal_price = b["price"]
    elif s.get("action") == "accept":
        deal_price = s["price"]

    if deal_price is None:
        out = {"status": "NO_DEAL", "reason": "Negotiation failed within budget.",
               "last_offer": b.get("price"), "last_counter": s.get("price")}
        return {"outcome": out, "messages": [_msg("Procurement Manager", "final",
                "No deal reached within budget. Escalate to category manager or try the next vendor.", out)]}

    pc, sup, qty = state["price_ctx"], state["supplier"], plan["qty"]
    saving_vs_list = round((pc["list_price"] - deal_price) * qty, 2)
    vs_hist = round((deal_price / pc["hist_avg_90d"] - 1) * 100, 1)
    rationale = (f'{state["market"].get("summary", "")} | {plan["reasoning"]} | '
                 f'Negotiated Rs {deal_price} vs list Rs {pc["list_price"]} '
                 f'({vs_hist:+}% vs 90-day avg) in {state["round"]} round(s).')
    po_id = tools.create_purchase_order(state["run_id"], state["sku"], sup["supplier_id"],
                                        qty, deal_price, rationale)
    out = {"status": "PO_CREATED", "po_id": po_id, "supplier": sup["name"], "qty": qty,
           "unit_price": deal_price, "total": round(qty * deal_price, 2),
           "list_price": pc["list_price"], "saving_vs_list": saving_vs_list,
           "vs_hist_avg_pct": vs_hist, "rounds": state["round"]}
    return {"outcome": out, "messages": [_msg("Procurement Manager", "final",
            f'PO #{po_id} drafted: {qty} units from {sup["name"]} at Rs {deal_price}/unit '
            f'(saved Rs {saving_vs_list:,.0f} vs list). Awaiting human approval.', out)]}
