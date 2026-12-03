"""
SQLite "mini-ERP": the single source of truth the agents read from and write to.

Tables
------
products          our SKUs + current warehouse stock
suppliers         vendor master
supplier_catalog  what each vendor sells, list price, hidden floor price, stock
sales_history     180 days of daily units sold (synthetic, with seasonality)
purchase_history  past purchase prices we paid (the Buyer's negotiation memory)
market_events     upcoming/past demand drivers (festivals, sales, weather)
purchase_orders   POs created by the agents (human approves them in the UI)
negotiation_log   every message of every negotiation, for auditing
"""
import random
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY, name TEXT, category TEXT, unit TEXT,
    current_stock INTEGER, safety_stock INTEGER, review_days INTEGER DEFAULT 14
);
CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY, name TEXT, city TEXT, rating REAL, lead_time_days INTEGER
);
CREATE TABLE IF NOT EXISTS supplier_catalog (
    supplier_id INTEGER, sku TEXT, list_price REAL, floor_price REAL, available_qty INTEGER,
    PRIMARY KEY (supplier_id, sku)
);
CREATE TABLE IF NOT EXISTS sales_history (
    sku TEXT, day TEXT, units INTEGER, PRIMARY KEY (sku, day)
);
CREATE TABLE IF NOT EXISTS purchase_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, sku TEXT, supplier_id INTEGER,
    day TEXT, unit_price REAL, qty INTEGER
);
CREATE TABLE IF NOT EXISTS market_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, start_day TEXT, end_day TEXT,
    categories TEXT, multiplier REAL
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, created_at TEXT, sku TEXT,
    supplier_id INTEGER, qty INTEGER, unit_price REAL, total REAL,
    status TEXT, rationale TEXT
);
CREATE TABLE IF NOT EXISTS negotiation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, round INTEGER,
    speaker TEXT, price REAL, message TEXT
);
"""

# sku, name, category, unit, current_stock, safety_stock, base_daily_demand, unit_cost
PRODUCTS = [
    ("RICE-BAS-5KG", "Basmati Rice 5kg", "staples", "bag", 420, 120, 38, 520),
    ("DAL-TOOR-1KG", "Toor Dal 1kg", "staples", "pack", 260, 100, 45, 155),
    ("OIL-SUN-1L", "Sunflower Oil 1L", "edible_oil", "bottle", 180, 90, 52, 165),
    ("ATTA-10KG", "Whole Wheat Atta 10kg", "staples", "bag", 300, 80, 30, 410),
    ("NOOD-INST-4P", "Instant Noodles 4-pack", "snacks", "pack", 900, 200, 85, 56),
    ("GHEE-500ML", "Cow Ghee 500ml", "dairy", "jar", 140, 50, 18, 330),
    ("WATER-1L-12", "Packaged Water 1L x12", "beverages", "case", 1500, 150, 40, 160),
    ("DET-1KG", "Detergent Powder 1kg", "home_care", "pack", 350, 80, 22, 95),
]

SUPPLIERS = [
    (1, "Shree Ganesh Traders", "Bengaluru", 4.5, 2),
    (2, "Deccan Wholesale Mart", "Hyderabad", 4.1, 3),
    (3, "Malabar Agro Distributors", "Kochi", 4.7, 4),
    (4, "Sahyadri FMCG Supply", "Pune", 3.8, 2),
]


def _events(today: date):
    """Dates are relative to today so the demo always has an upcoming spike."""
    d = lambda n: (today + timedelta(days=n)).isoformat()
    return [
        # past event -> visible spike in sales history (teaches the pattern)
        ("Navratri Festive Week", d(-62), d(-55), "staples,edible_oil,dairy,snacks", 1.7),
        # upcoming events -> what the Market Research Agent should catch
        ("Festive Mega Sale (ONDC + quick-commerce)", d(4), d(10),
         "staples,edible_oil,snacks,home_care", 1.8),
        ("Wedding Season", d(12), d(40), "staples,dairy,edible_oil", 1.3),
        ("Cold Wave Advisory", d(6), d(20), "snacks", 1.4),
    ]


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def get_conn():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def rows(cursor) -> list[dict]:
    return [dict(r) for r in cursor.fetchall()]


def init_db(reset: bool = False, seed: int = 42) -> None:
    """Create tables and fill them with reproducible synthetic data."""
    if reset and DB_PATH.exists():
        DB_PATH.unlink()
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]:
            return  # already seeded
        rnd = random.Random(seed)
        today = date.today()
        events = _events(today)

        conn.executemany("INSERT INTO suppliers VALUES (?,?,?,?,?)", SUPPLIERS)
        conn.executemany(
            "INSERT INTO market_events (name,start_day,end_day,categories,multiplier) "
            "VALUES (?,?,?,?,?)", events)

        for sku, name, cat, unit, stock, safety, base, cost in PRODUCTS:
            conn.execute("INSERT INTO products VALUES (?,?,?,?,?,?,14)",
                         (sku, name, cat, unit, stock, safety))

            # --- 180 days of sales: base * weekday effect * trend * events * noise
            for i in range(180, 0, -1):
                day = today - timedelta(days=i)
                mult = 1.2 if day.weekday() >= 5 else 1.0
                mult *= 1 + (180 - i) * 0.0008          # gentle growth trend
                for _, s, e, cats, m in events:
                    if cat in cats.split(",") and s <= day.isoformat() <= e:
                        mult *= m
                units = max(0, int(rnd.gauss(base * mult, base * 0.12)))
                conn.execute("INSERT INTO sales_history VALUES (?,?,?)",
                             (sku, day.isoformat(), units))

            # --- catalog: 2-3 suppliers per SKU, each with a secret floor price
            for sup_id, *_ in rnd.sample(SUPPLIERS, rnd.choice([2, 3])):
                list_price = round(cost * rnd.uniform(1.04, 1.15), 2)
                floor = round(cost * rnd.uniform(0.90, 0.96), 2)
                conn.execute("INSERT INTO supplier_catalog VALUES (?,?,?,?,?)",
                             (sup_id, sku, list_price, floor, rnd.randint(600, 3000)))

            # --- purchase history: what we paid over the last 6 months
            offered = [r[0] for r in conn.execute(
                "SELECT supplier_id FROM supplier_catalog WHERE sku=?", (sku,))]
            for i in range(180, 0, -15):
                conn.execute(
                    "INSERT INTO purchase_history (sku,supplier_id,day,unit_price,qty) "
                    "VALUES (?,?,?,?,?)",
                    (sku, rnd.choice(offered), (today - timedelta(days=i)).isoformat(),
                     round(cost * rnd.uniform(0.95, 1.05), 2), rnd.randint(300, 900)))


if __name__ == "__main__":
    init_db(reset=True)
    print(f"Seeded {DB_PATH}")
