# Multi-Agent Supply Chain & Procurement Optimizer

A multi-agent system that runs a full procurement cycle for an Indian quick-commerce / ONDC retailer:

1. **Market Research Agent** reads sales history and upcoming events (festive sale, wedding season, cold wave) and predicts demand spikes.
2. **Vendor Agent** analyses warehouse stock against the forecast and decides **whether to reorder, how much, and from which vendor**.
3. **Buyer Agent** negotiates the unit price with the vendor, anchored on **historical purchase prices**.
4. **Supplier Agent** is the simulated counter-party: the vendor's sales rep, who has a secret floor price.
5. **Procurement Manager** (plain code, no LLM) writes the purchase order to the ERP as `PENDING_APPROVAL`. A human approves it in the UI.

**Stack:** LangGraph (orchestration) · Groq API free tier (Llama 3.3 70B, or any Groq model) · FastAPI (backend + live streaming) · SQLite (mock ERP) · plain HTML/JS + Chart.js (UI, no build step)

---

## 1. Local setup (about 5 minutes)

Prerequisite: **Python 3.10 or newer**.

```bash
# 1. unzip and enter the project
cd procurement-mas

# 2. create a virtual environment
python -m venv .venv
# Windows:      .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate

# 3. install dependencies
pip install -r requirements.txt 

# 4. configure
cp .env.example .env          # Windows: copy .env.example .env
#    open .env and paste your key: GROQ_API_KEY=gsk_...
#    (free key: https://console.groq.com/keys)

# 5. create + seed the SQLite ERP
python -m app.database

# 6. start the app
uvicorn app.main:app --reload
```

Open **http://localhost:8000**, or **http://localhost:8000/workflow** for the live LangGraph diagram. Pick a product with low "Days cover" (red), click **Run agents**, and watch the agents work in real time.

**No API key yet?** It still runs. If you leave `GROQ_API_KEY` empty (or set `MOCK_LLM=true`), every agent switches to a deterministic rule-based brain. This also helps in class: start in mock mode, then add the key and compare how the LLM negotiates differently.

**Other ways to run it**

```bash
python -m app.graph OIL-SUN-1L      # run the workflow in the terminal, no UI
python -m tests.test_workflow       # tests (no key needed)
# API docs (Swagger): http://localhost:8000/docs
```

---

## 2. Project structure

```
procurement-mas/
├── app/
│   ├── config.py      # .env loading, mock-mode switch
│   ├── database.py    # SQLite schema + realistic synthetic seed data
│   ├── tools.py       # deterministic "tools": forecast, stock maths, prices, PO writes
│   ├── llm.py         # Groq wrapper: JSON mode, rate-limit retry, rule fallback
│   ├── agents.py      # the 4 agents + finaliser (the core of the lesson)
│   ├── graph.py       # LangGraph state machine (routing, negotiation loop)
│   └── main.py        # FastAPI: REST + Server-Sent Events stream
├── static/            # UI: index.html (dashboard), workflow.html (live graph), app.js, vendor/
├── tests/test_workflow.py
├── data/erp.db        # created at runtime
├── LIVE_CODING_GUIDE.md   # step-by-step order to build this live in class
├── requirements.txt
└── .env.example
```

---

## 3. Architecture

```
 Browser UI ──EventSource──► FastAPI /api/run/stream
                                  │  streams each agent's update as it finishes
                                  ▼
                       LangGraph StateGraph  (shared ProcurementState)
  START → Market Research → Vendor ─(no reorder)──────────────► Procurement Mgr → END
                               │                                      ▲
                          (reorder)                                   │
                               ▼                                      │
                             Buyer ──(accept / walk away)─────────────┤
                             ▲   │ offer                              │
                     counter │   ▼                                    │
                             Supplier ──(accept / reject)─────────────┘
                                  │
                         tools.py ◄──► SQLite ERP (products, sales, vendors, prices, POs)
                                  │
                         llm.py ──► Groq (JSON mode)  │ fallback ► rule-based brain
```

### Database tables (`database.py`)

| Table | Purpose |
|---|---|
| `products` | SKUs, current stock, safety stock, review period |
| `suppliers` | Vendor master: city, rating, lead time |
| `supplier_catalog` | List price, **secret floor price**, available qty per vendor and SKU |
| `sales_history` | 180 days of daily sales with weekends, trend, and a past festival spike |
| `market_events` | Past and upcoming demand drivers (dates are relative to today) |
| `purchase_history` | What we paid before. This is the Buyer's negotiation memory |
| `purchase_orders` | Agent-created POs, approved or rejected by a human |
| `negotiation_log` | Every offer and counter-offer, for audit |

---

## 4. Teaching guide: concepts to explain, in order

### Concept 1: Why multi-agent instead of one big prompt?
One prompt that says "forecast, check stock, pick a vendor, negotiate, write a PO" gives an answer you cannot audit or debug. Splitting the work gives you:
- **Specialisation:** each agent has a short, focused system prompt and sees only the data it needs.
- **Information asymmetry:** the Buyer never sees the vendor's floor price (`get_supplier_offers` leaves it out on purpose), and only the Supplier Agent calls `get_supplier_private_terms`. That is what makes it a real negotiation.
- **Workflow automation:** agents hand off to each other through loops and branches, not a single chat turn.

### Concept 2: The agent pattern (`agents.py`)
Every agent follows the same four steps. Point to them in the code:
1. **Perceive:** fetch facts from the ERP with `tools.py`.
2. **Reason:** send a *compact* JSON context to the LLM and get JSON back (`llm.ask_json`).
3. **Guard:** validate and clamp the output with business rules.
4. **Act:** return a partial state update plus a message for the UI.

### Concept 3: "Numbers from code, judgement from the LLM"
Forecasting, reorder quantity, and supplier scoring are deterministic Python (`tools.py`). The LLM interprets them, picks a strategy, and writes the negotiation messages. LLMs are poor at arithmetic and sometimes invent numbers. Enterprises keep the calculations in code.

- Forecast = 28-day baseline × trend × weekend factor × event multipliers
- Reorder qty = demand over (vendor lead time + 14-day review) + safety stock − stock − open POs
- Vendor score = 0.5·price + 0.3·rating + 0.2·lead time, with a penalty if the vendor can't fill the order

### Concept 4: Guardrails
An LLM in a loop can do something it shouldn't, like agree to a price below cost or order a million units. Look at the `# ---- guardrails` blocks:
- The Buyer never offers above `max_budget` and never lowers its own previous offer.
- The Supplier never goes below its floor, and its counters can only come down.
- The Vendor Agent can change the quantity by at most ±20% and can only pick a vendor that exists.
- `recursion_limit=40` in LangGraph prevents an infinite agent loop.

`tests/test_workflow.py` replaces the LLM with a **rogue model** that returns random prices and actions, and checks that the business rules still hold across 60 runs. This makes a good live demo.

### Concept 5: LangGraph state and routing (`graph.py`)
- `ProcurementState` is the shared memory, like a blackboard all agents read from.
- `Annotated[list, operator.add]` turns `offers` and `messages` into **append-only** lists, so each agent adds to the transcript without overwriting it.
- `add_conditional_edges` holds the routing logic: the Buyer→Supplier→Buyer loop continues until someone accepts or walks away, or the round limit is reached.

### Concept 6: Token economics (why Groq, why compact context)
Agents talking to each other use a lot of tokens. Ways this project keeps usage down:
- It sends summaries, not raw rows (weekly totals instead of 180 days of sales).
- It uses `max_tokens=600` and JSON-only responses.
- It caps the number of negotiation rounds (`MAX_ROUNDS`).
- It retries with backoff when Groq returns 429 rate-limit errors.

The UI shows the tokens used by each message and for the whole run. Try `GROQ_MODEL=llama-3.1-8b-instant` to compare speed, cost, and negotiation quality.

### Concept 7: Human-in-the-loop
Agents only **draft** POs (`PENDING_APPROVAL`). A person approves them in the UI, and approval adds the stock to the warehouse. Run the same SKU again afterwards: the agents now report "no order needed". This shows the closed loop: agents → ERP → agents.

---

## 5. Suggested live demo script (15 min)

1. Start in **mock mode**. Click *Toor Dal* (3.3 days of cover, shown in red) and run the agents. Walk through each message.
2. Point at the **sales chart**: the past Navratri spike, and the dashed forecast jump during the upcoming Festive Mega Sale.
3. Point at the **negotiation chart**: the Buyer's offers rise, the Supplier's asks fall, and the grey dashed line is the Buyer's budget.
4. Add the Groq key and restart. Run it again. The messages are now LLM-written and every negotiation is different.
5. **Approve** the PO, then rerun the same SKU. The result is "no order needed".
6. Run *Packaged Water*. The graph short-circuits straight to the Procurement Manager (conditional edge).
7. Run `python -m tests.test_workflow` to show the guardrails holding against a rogue LLM.

## 6. Student exercises

1. **Easy:** add a new market event (for example, an "IPL Final" weekend for snacks and beverages) in `database.py` and watch the forecast change.
2. **Medium:** let the Buyer negotiate with the **top 2 vendors** in parallel (LangGraph `Send` API) and pick the best deal.
3. **Medium:** add a **Logistics Agent** that weighs lead time against the spike date (a cheaper vendor is useless if stock arrives after the sale).
4. **Hard:** replace the moving-average forecast with Prophet or an ML model, and let the Market Research Agent explain feature importance.
5. **Hard:** put the human approval *inside* the graph with LangGraph `interrupt()` and a checkpointer.

## 7. Troubleshooting

| Problem | Fix |
|---|---|
| Badge says "Mock LLM" even though a key is set | Check that `.env` is in the project root, `MOCK_LLM=false`, and restart uvicorn |
| Messages tagged `fallback` | The Groq call failed (bad key, network, or bad JSON). Check the terminal for the `[llm] falling back` line |
| `429 rate limit` | Lower `MAX_ROUNDS`, use `llama-3.1-8b-instant`, or wait a minute (the free tier resets every minute) |
| Want fresh data | Click **Reset data** in the UI, or run `python -m app.database` |
| Port 8000 in use | `uvicorn app.main:app --port 8001` |

> Note: Groq's free-tier limits differ by model and change over time. Check console.groq.com/settings/limits.
