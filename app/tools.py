"""
Deterministic "tools" the agents use.

Design rule for the class: numbers come from code (reproducible, auditable),
judgement and language come from the LLM. Agents never invent stock levels
or prices - they read them from here.
"""
import math
from datetime import date, timedelta
from statistics import mean

from .database import get_conn, rows


# ---------------------------------------------------------------- inventory
def get_products() -> list[dict]:
    with get_conn() as c:
        return rows(c.execute("SELECT * FROM products ORDER BY category, name"))


def get_product(sku: str) -> dict:
    with get_conn() as c:
        r = c.execute("SELECT * FROM products WHERE sku=?", (sku,)).fetchone()
    if not r:
        raise ValueError(f"Unknown SKU {sku}")
    return dict(r)


def get_open_po_qty(sku: str) -> int:
    """Units already ordered but not yet received (avoid double ordering)."""
    with get_conn() as c:
        r = c.execute("SELECT COALESCE(SUM(qty),0) FROM purchase_orders "
                      "WHERE sku=? AND status='PENDING_APPROVAL'", (sku,)).fetchone()
    return int(r[0])


# ---------------------------------------------------------------- demand
def get_sales_history(sku: str, days: int = 90) -> list[dict]:
    since = (date.today() - timedelta(days=days)).isoformat()
    with get_conn() as c:
        return rows(c.execute("SELECT day, units FROM sales_history "
                              "WHERE sku=? AND day>=? ORDER BY day", (sku, since)))


def get_upcoming_events(category: str, horizon: int = 30) -> list[dict]:
    today, end = date.today().isoformat(), (date.today() + timedelta(days=horizon)).isoformat()
    with get_conn() as c:
        evs = rows(c.execute("SELECT * FROM market_events WHERE end_day>=? AND start_day<=?",
                             (today, end)))
    return [e for e in evs if category in e["categories"].split(",")]


def forecast_demand(sku: str, horizon: int = 30) -> dict:
    """
    Simple, explainable forecast:
      baseline (last 28d avg) x trend x weekday factor x event multipliers
    """
    product = get_product(sku)
    hist = get_sales_history(sku, 120)
    units = [h["units"] for h in hist]
    last28, last14, prev14 = units[-28:], units[-14:], units[-28:-14]
    baseline = mean(last28)
    trend = max(0.8, min(1.25, mean(last14) / max(1, mean(prev14))))

    wkend = [h["units"] for h in hist[-56:] if date.fromisoformat(h["day"]).weekday() >= 5]
    wkday = [h["units"] for h in hist[-56:] if date.fromisoformat(h["day"]).weekday() < 5]
    weekend_factor = mean(wkend) / max(1, mean(wkday))

    events = get_upcoming_events(product["category"], horizon)
    daily, base_total = [], 0.0
    for i in range(1, horizon + 1):
        d = date.today() + timedelta(days=i)
        base = baseline * trend * (weekend_factor if d.weekday() >= 5 else 1.0)
        mult = 1.0
        for e in events:
            if e["start_day"] <= d.isoformat() <= e["end_day"]:
                mult *= e["multiplier"]
        base_total += base
        daily.append({"day": d.isoformat(), "units": round(base * mult)})

    total = sum(x["units"] for x in daily)
    peak = max(daily, key=lambda x: x["units"])
    return {
        "sku": sku,
        "horizon_days": horizon,
        "baseline_daily": round(baseline, 1),
        "trend_factor": round(trend, 3),
        "weekend_factor": round(weekend_factor, 3),
        "forecast_total": total,
        "baseline_total": round(base_total),
        "uplift_pct": round((total / base_total - 1) * 100, 1),
        "peak_day": peak,
        "events": [{"name": e["name"], "start": e["start_day"], "end": e["end_day"],
                    "multiplier": e["multiplier"]} for e in events],
        "daily": daily,
    }


# ---------------------------------------------------------------- suppliers & prices
def get_supplier_offers(sku: str) -> list[dict]:
    """Public catalog view - floor_price is deliberately NOT returned (buyer can't see it)."""
    with get_conn() as c:
        return rows(c.execute("""
            SELECT s.id AS supplier_id, s.name, s.city, s.rating, s.lead_time_days,
                   sc.list_price, sc.available_qty
            FROM supplier_catalog sc JOIN suppliers s ON s.id = sc.supplier_id
            WHERE sc.sku=? ORDER BY sc.list_price""", (sku,)))


def get_supplier_private_terms(sku: str, supplier_id: int) -> dict:
    """Only the Vendor (supplier-side) agent may call this."""
    with get_conn() as c:
        r = c.execute("SELECT * FROM supplier_catalog WHERE sku=? AND supplier_id=?",
                      (sku, supplier_id)).fetchone()
    return dict(r)


def get_price_history(sku: str) -> dict:
    with get_conn() as c:
        hist = rows(c.execute("SELECT * FROM purchase_history WHERE sku=? ORDER BY day", (sku,)))
    prices = [h["unit_price"] for h in hist]
    recent = [h["unit_price"] for h in hist
              if h["day"] >= (date.today() - timedelta(days=90)).isoformat()] or prices
    return {
        "n_purchases": len(prices),
        "avg_price": round(mean(prices), 2),
        "min_price": min(prices),
        "max_price": max(prices),
        "last_price": prices[-1],
        "avg_last_90d": round(mean(recent), 2),
        "history": [{"day": h["day"], "price": h["unit_price"], "supplier_id": h["supplier_id"]}
                    for h in hist],
    }


# ---------------------------------------------------------------- stock analysis
def analyse_stock(sku: str, forecast: dict) -> dict:
    """Reorder maths + supplier ranking. Pure code - the Vendor Agent explains it."""
    p = get_product(sku)
    open_qty = get_open_po_qty(sku)
    offers = get_supplier_offers(sku)
    daily = [d["units"] for d in forecast["daily"]]
    avg_next7 = mean(daily[:7])
    days_of_cover = round(p["current_stock"] / max(1, avg_next7), 1)

    cheapest, fastest = min(o["list_price"] for o in offers), min(o["lead_time_days"] for o in offers)
    ranked = []
    for o in offers:
        window = o["lead_time_days"] + p["review_days"]
        need = sum(daily[:window]) + p["safety_stock"] - p["current_stock"] - open_qty
        qty = max(0, int(math.ceil(need / 10.0) * 10))
        score = (0.5 * cheapest / o["list_price"] + 0.3 * o["rating"] / 5
                 + 0.2 * fastest / o["lead_time_days"])
        if o["available_qty"] < qty:
            score *= 0.6  # can't fully supply
        ranked.append({**o, "cover_window_days": window, "required_qty": qty,
                       "score": round(score, 3)})
    ranked.sort(key=lambda x: x["score"], reverse=True)
    best = ranked[0]
    return {
        "sku": sku, "name": p["name"], "current_stock": p["current_stock"],
        "safety_stock": p["safety_stock"], "open_po_qty": open_qty,
        "avg_daily_next7": round(avg_next7, 1), "days_of_cover": days_of_cover,
        "reorder_needed": best["required_qty"] > 0,
        "recommended_qty": best["required_qty"],
        "ranked_suppliers": ranked,
    }


# ---------------------------------------------------------------- write-backs
def create_purchase_order(run_id, sku, supplier_id, qty, unit_price, rationale) -> int:
    from datetime import datetime
    with get_conn() as c:
        cur = c.execute(
            "INSERT INTO purchase_orders (run_id,created_at,sku,supplier_id,qty,unit_price,"
            "total,status,rationale) VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, datetime.now().isoformat(timespec="seconds"), sku, supplier_id, qty,
             unit_price, round(qty * unit_price, 2), "PENDING_APPROVAL", rationale))
        return cur.lastrowid


def log_negotiation(run_id, rnd, speaker, price, message) -> None:
    with get_conn() as c:
        c.execute("INSERT INTO negotiation_log (run_id,round,speaker,price,message) "
                  "VALUES (?,?,?,?,?)", (run_id, rnd, speaker, price, message))


def list_orders() -> list[dict]:
    with get_conn() as c:
        return rows(c.execute("""SELECT po.*, p.name AS product, s.name AS supplier
            FROM purchase_orders po JOIN products p ON p.sku=po.sku
            JOIN suppliers s ON s.id=po.supplier_id ORDER BY po.id DESC"""))


def set_order_status(po_id: int, status: str) -> dict:
    with get_conn() as c:
        po = c.execute("SELECT * FROM purchase_orders WHERE id=?", (po_id,)).fetchone()
        if not po or po["status"] != "PENDING_APPROVAL":
            raise ValueError("Order not found or already processed")
        c.execute("UPDATE purchase_orders SET status=? WHERE id=?", (status, po_id))
        if status == "APPROVED":  # simulate goods received into warehouse
            c.execute("UPDATE products SET current_stock=current_stock+? WHERE sku=?",
                      (po["qty"], po["sku"]))
    return {"id": po_id, "status": status}


if __name__ == "__main__":  # python -m app.tools OIL-SUN-1L
    import json
    import sys
    sku = sys.argv[1] if len(sys.argv) > 1 else "OIL-SUN-1L"
    fc = forecast_demand(sku)
    print("FORECAST:", json.dumps({k: v for k, v in fc.items() if k != "daily"}, indent=2))
    st = analyse_stock(sku, fc)
    print("STOCK:", json.dumps({k: v for k, v in st.items() if k != "ranked_suppliers"}, indent=2))
    for s in st["ranked_suppliers"]:
        print(f'  {s["name"]:28} list Rs {s["list_price"]:>8}  score {s["score"]}  qty {s["required_qty"]}')
    print("PRICE HISTORY:", {k: v for k, v in get_price_history(sku).items() if k != "history"})
