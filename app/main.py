"""
FastAPI backend.

  GET  /                          -> the web UI (static/index.html)
  GET  /workflow                  -> live LangGraph workflow visualiser (static/workflow.html)
  GET  /api/graph                 -> the compiled LangGraph as a Mermaid diagram
  GET  /api/status                -> LLM mode (groq / mock)
  GET  /api/products              -> inventory table
  GET  /api/products/{sku}        -> sales history + forecast + vendors + price history
  GET  /api/run/stream?sku=...    -> runs the multi-agent workflow, streams events (SSE)
  POST /api/run                   -> same, but blocking JSON result (for Postman / tests)
  GET  /api/orders                -> purchase orders
  POST /api/orders/{id}/approve   -> human-in-the-loop approval (adds stock)
  POST /api/orders/{id}/reject
  POST /api/reset                 -> re-seed the SQLite ERP
"""
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, tools
from .database import init_db
from .graph import GRAPH, run, run_stream

@asynccontextmanager
async def lifespan(_app):
    init_db()            # create + seed SQLite on first start
    yield


app = FastAPI(title="Multi-Agent Procurement Optimizer", lifespan=lifespan)
STATIC = config.BASE_DIR / "static"
if STATIC.exists():  # lets the API run before the UI folder is created (live coding)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    if not (STATIC / "index.html").exists():
        return {"message": "API is running. UI not built yet - open /docs"}
    return FileResponse(STATIC / "index.html")


@app.get("/workflow")
def workflow_page():
    return FileResponse(STATIC / "workflow.html")


@app.get("/api/graph")
def graph_diagram():
    """Mermaid text generated FROM the compiled LangGraph - the diagram is the code."""
    return {"mermaid": GRAPH.get_graph().draw_mermaid()}


@app.get("/api/status")
def status():
    return {"mode": "mock" if config.MOCK_LLM else "groq", "model": config.GROQ_MODEL,
            "max_rounds": config.MAX_ROUNDS}


@app.get("/api/products")
def products():
    out = []
    for p in tools.get_products():
        fc = tools.forecast_demand(p["sku"], 14)
        daily = fc["forecast_total"] / 14
        out.append({**p, "forecast_14d": fc["forecast_total"],
                    "days_of_cover": round(p["current_stock"] / max(1, daily), 1),
                    "uplift_pct": fc["uplift_pct"], "open_po_qty": tools.get_open_po_qty(p["sku"])})
    return out


@app.get("/api/products/{sku}")
def product_detail(sku: str):
    try:
        p = tools.get_product(sku)
    except ValueError:
        raise HTTPException(404, "Unknown SKU")
    return {"product": p, "sales": tools.get_sales_history(sku, 90),
            "forecast": tools.forecast_demand(sku, 30), "vendors": tools.get_supplier_offers(sku),
            "prices": tools.get_price_history(sku)}


@app.get("/api/run/stream")
def run_workflow_stream(sku: str, max_rounds: int | None = None):
    tools.get_product(sku)

    def events():
        try:
            for node, update in run_stream(sku, max_rounds):
                yield f"data: {json.dumps({'node': node, 'update': update}, default=str)}\n\n"
        except Exception as exc:  # surface errors to the UI instead of hanging
            yield f"data: {json.dumps({'node': 'error', 'update': {'error': str(exc)}})}\n\n"
        yield "data: {\"node\": \"done\"}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class RunRequest(BaseModel):
    sku: str
    max_rounds: int | None = None


@app.post("/api/run")
def run_workflow(req: RunRequest):
    s = run(req.sku, req.max_rounds)
    return {k: s.get(k) for k in ("run_id", "market", "plan", "offers", "outcome", "messages", "tokens")}


@app.get("/api/orders")
def orders():
    return tools.list_orders()


@app.post("/api/orders/{po_id}/{action}")
def order_action(po_id: int, action: str):
    if action not in ("approve", "reject"):
        raise HTTPException(400, "action must be approve or reject")
    try:
        return tools.set_order_status(po_id, "APPROVED" if action == "approve" else "REJECTED")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/reset")
def reset():
    init_db(reset=True)
    return {"ok": True}
