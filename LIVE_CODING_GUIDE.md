# Live Build Guide: build it in front of students

Build the project **one file at a time**. After each file you run something, so students see it work before you move on. Total time is about 90–120 minutes.

**Before class**
- Keep the finished project (this zip) open in a **second VS Code window**. Copy each file from there section by section, explaining as you paste. Type the key lines yourself.
- Have your Groq key ready and **DB Browser for SQLite** installed.
- Commands below are for **Windows PowerShell**. Mac/Linux equivalents are in brackets.

Final structure you will build:

```
procurement-mas/
├── requirements.txt         step 1
├── .env                     step 1
├── app/__init__.py          step 2
├── app/config.py            step 2
├── app/database.py          step 3   → see the data
├── app/tools.py             step 4   → see the forecast
├── app/llm.py               step 5   → first LLM call
├── app/agents.py            step 6   → the agents
├── app/graph.py             step 7   → agents talk in the terminal
├── app/main.py              step 8   → API in the browser (/docs)
├── static/index.html, styles.css, app.js, vendor/   step 9  → dashboard
├── static/workflow.html     step 10  → live workflow diagram
└── tests/test_workflow.py   step 11  → guardrail demo
```

---

## Step 1: Project folder, venv, dependencies (5 min)

```powershell
mkdir procurement-mas; cd procurement-mas
python -m venv .venv
.venv\Scripts\Activate.ps1            # [mac/linux: source .venv/bin/activate]
```

**Create `requirements.txt`**, then run:
```powershell
pip install -r requirements.txt
```

**Create `.env`** (copy from `.env.example`) and paste `GROQ_API_KEY=gsk_...`

🗣 **Say:** "LangGraph orchestrates the agents, Groq is the LLM, FastAPI is the backend, and SQLite is our fake ERP."

---

## Step 2: Config (3 min)

Create the folder `app/`, an empty `app/__init__.py`, and `app/config.py`.

▶ **Run:**
```powershell
python -c "from app import config; print('mock:', config.MOCK_LLM, '| model:', config.GROQ_MODEL)"
```
✅ **Expect:** `mock: False | model: llama-3.3-70b-versatile`

🗣 **Say:** "If there's no key, mock mode switches on, so the demo never breaks."

---

## Step 3: The ERP database (15 min)

Create `app/database.py`. Explain it in this order:
1. `SCHEMA`: the 8 tables (products, suppliers, catalog, sales, events, purchase history, POs, negotiation log).
2. `PRODUCTS` / `SUPPLIERS`: Indian quick-commerce items and vendors.
3. `_events()`: dates are **relative to today**, so there's always an upcoming festive spike.
4. `init_db()`: generates 180 days of sales (weekend effect, trend, a past Navratri spike) and a **secret floor_price** per vendor.

▶ **Run:**
```powershell
python -m app.database
```
✅ **Expect:** `Seeded ...\data\erp.db`

👀 **Show:** open `data\erp.db` in **DB Browser for SQLite**, then go to *Browse Data* and look at
`products` → `sales_history` → `market_events` → `supplier_catalog` (point at `floor_price`: *"the buyer will never see this"*).

---

## Step 4: Tools, the deterministic maths (15 min)

Create `app/tools.py`. Key message: **"numbers come from code, judgement comes from the LLM."**
Explain:
- `forecast_demand()`: baseline × trend × weekend × event multipliers
- `analyse_stock()`: reorder qty = demand over (lead time + 14 days) + safety stock − stock − open POs, and the vendor score
- `get_supplier_offers()` **excludes** the floor price, while `get_supplier_private_terms()` includes it (information asymmetry)

▶ **Run:**
```powershell
python -m app.tools DAL-TOOR-1KG
```
✅ **Expect:** the forecast (≈ +38% uplift from the Festive Mega Sale), about 3 days of stock cover, the reorder qty, and the ranked vendors.

🗣 **Ask students:** "Which vendor would *you* choose and why?" Then show the score.

---

## Step 5: The LLM wrapper (8 min)

Create `app/llm.py`. Explain `ask_json()`: JSON mode, retries on 429 rate limits, and the rule-based fallback.

▶ **Run:**
```powershell
python -m app.llm
```
✅ **Expect:** `{'mode': 'groq', 'tokens': ~80} {'festival': 'Diwali', ...}`
(If it says `mock`, the key isn't loaded, so check `.env`.)

🗣 **Say:** "Every agent calls the model through this one function."

---

## Step 6: The agents (25 min)

Create `app/agents.py`. Build it **top to bottom** and stop after each agent to explain:

| Section | Explain |
|---|---|
| `ProcurementState` | The shared "blackboard". `Annotated[list, operator.add]` = append-only |
| `market_research_agent` | The 4-step pattern: **Perceive → Reason → Guard → Act** |
| `vendor_agent` | The LLM can only adjust qty ±20% and must pick a real vendor |
| `buyer_agent` | Anchored on price history; never above budget, never lowers its offer |
| `supplier_agent` | Has the secret floor; never sells below it |
| `finalize` | Pure code, no LLM. Writes the PO as `PENDING_APPROVAL` |

▶ **Quick check** (one agent alone, before we have a graph):
```powershell
python -c "from app.agents import market_research_agent as m; print(m({'sku':'DAL-TOOR-1KG'})['market'])"
```
✅ **Expect:** a JSON verdict with `spike_expected: True` and the drivers.

---

## Step 7: The LangGraph workflow (12 min)

Create `app/graph.py`. Draw the diagram from its docstring on the board, then show:
- `add_node` × 5
- `add_edge`: fixed arrows
- `add_conditional_edges` + the 3 `route_after_*` functions: the dotted arrows and the negotiation **loop**
- `recursion_limit=40`: a safety net against infinite loops

▶ **Run:** watch the agents talk in the terminal:
```powershell
python -m app.graph DAL-TOOR-1KG
python -m app.graph WATER-1L-12
```
✅ **Expect:** Toor Dal goes through the full negotiation and gets a PO. Water goes straight to "No purchase order needed" (the conditional edge skips the buyer).

▶ **Show the graph as a diagram** (optional, before the UI exists):
```powershell
python -c "from app.graph import GRAPH; print(GRAPH.get_graph().draw_mermaid())"
```
Paste the output into **https://mermaid.live** to see the diagram LangGraph generated from your code.

---

## Step 8: FastAPI backend (10 min)

Create `app/main.py`. Explain the endpoints, especially `/api/run/stream` (Server-Sent Events: each agent's result is pushed to the browser as soon as it finishes).

▶ **Run:**
```powershell
uvicorn app.main:app --reload
```
👀 **Show in the browser:**
- http://localhost:8000 → `{"message": "API is running. UI not built yet - open /docs"}`
- http://localhost:8000/docs → **Swagger UI**. Try:
  - `GET /api/products` → *Try it out* → *Execute*
  - `POST /api/run` with body `{"sku": "OIL-SUN-1L"}` → the full agent run as JSON
  - `GET /api/graph` → the Mermaid text of the workflow

🗣 **Say:** "The whole system already works. The UI is just a window into it."

Leave uvicorn running. `--reload` picks up new files automatically.

---

## Step 9: The dashboard UI (10 min, copy rather than type)

Create the `static/` folder with `index.html`, `styles.css`, `app.js`, and the `vendor/` folder (Chart.js + Mermaid). Copy these; don't type them live.

Explain only `app.js`:
- `loadInventory()` → `GET /api/products`
- `runAgents()` → `new EventSource('/api/run/stream?...')`, where each message updates the chat, the pipeline bar and the negotiation chart

👀 **Show:** refresh **http://localhost:8000**
1. Click **Toor Dal** (red) and look at the sales chart (the past spike and the dashed forecast).
2. Click **▶ Run agents** and watch the messages stream in.
3. Look at the negotiation chart: the blue line goes up and the orange line comes down until they meet.
4. **Approve** the PO, then run Toor Dal again: "No order needed".

---

## Step 10: Live workflow view (5 min)

Create `static/workflow.html`.

👀 **Show:** **http://localhost:8000/workflow** (or click *Workflow view →* on the dashboard)
1. The diagram is **generated from `graph.py`** via `/api/graph`, not drawn by hand.
2. Set Speed to **Teaching**, pick Sunflower Oil and click **Run**.
3. Each node lights up **blue while running** and turns **green when done**. Watch it bounce buyer ⇄ supplier.
4. Click any step in the **Execution trace** to see the exact JSON that agent wrote into the shared state.
5. Run **Packaged Water**: only market_research → vendor → finalize lights up.

🗣 **Say:** "This is the difference between a chatbot and an agentic workflow: a state machine where LLMs make decisions at each node."

---

## Step 11: Guardrails demo (5 min)

Create `tests/__init__.py` (empty) and `tests/test_workflow.py`.

▶ **Run:**
```powershell
python -m tests.test_workflow
```
✅ **Expect:** `guardrails held across 60 rogue runs` and `ALL TESTS PASSED`

🗣 **Say:** "I replaced the LLM with a 'rogue' one that returns random prices and actions. The business rules still held: no deal below the vendor's floor, none above the buyer's budget. That's what makes agents safe for enterprise use."

---

## If something breaks live

| Symptom | Quick fix |
|---|---|
| `Activate.ps1 cannot be loaded` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| `ModuleNotFoundError: app` | Run commands from the `procurement-mas` folder, not inside `app\` |
| Badge shows *Mock* | `.env` must be in the project root; restart uvicorn |
| Messages tagged `fallback` | The Groq call failed; check the terminal. The demo continues anyway |
| 429 rate limit | Set `MAX_ROUNDS=2` or `GROQ_MODEL=llama-3.1-8b-instant` in `.env` |
| Messy data after many runs | Click **Reset data** in the dashboard |
| DB Browser shows old data | Press F5, or close and reopen the DB |
