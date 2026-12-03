// Front-end: plain JS, no build step. Talks to FastAPI + listens to the SSE agent stream.
const $ = (s) => document.querySelector(s);
const inr = (n) => n == null ? "—" : "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const api = async (url, opts) => { const r = await fetch(url, opts); if (!r.ok) throw new Error(await r.text()); return r.json(); };

let selectedSku = null, salesChart = null, negoChart = null, running = false;
const AGENT_CLASS = (a) => a.startsWith("Market") ? "market" : a.startsWith("Vendor") ? "vendor"
  : a.startsWith("Buyer") ? "buyer" : a.startsWith("Supplier") ? "supplier" : "mgr";

// ------------------------------------------------------------------ status & inventory
async function loadStatus() {
  const s = await api("/api/status");
  const el = $("#mode");
  el.textContent = s.mode === "mock" ? "Mock LLM (offline rules)" : `Groq · ${s.model}`;
  el.className = "badge" + (s.mode === "mock" ? " mock" : "");
  $("#rounds").value = s.max_rounds;
}

async function loadInventory() {
  const items = await api("/api/products");
  $("#invTable tbody").innerHTML = items.map((p) => {
    const cls = p.days_of_cover < 5 ? "low" : p.days_of_cover < 10 ? "mid" : "ok";
    return `<tr data-sku="${p.sku}" class="${p.sku === selectedSku ? "sel" : ""}">
      <td><b>${p.name}</b><br><span class="muted">${p.sku} · ${p.category}</span></td>
      <td class="num">${p.current_stock}${p.open_po_qty ? `<br><span class="muted">+${p.open_po_qty} on PO</span>` : ""}</td>
      <td class="num"><span class="pill ${cls}">${p.days_of_cover}d</span></td>
      <td class="num">${p.forecast_14d}</td>
      <td class="num">${p.uplift_pct > 0 ? "+" : ""}${p.uplift_pct}%</td></tr>`;
  }).join("");
  document.querySelectorAll("#invTable tbody tr").forEach((tr) => tr.onclick = () => selectProduct(tr.dataset.sku));
  if (!selectedSku && items.length) selectProduct(items.find((p) => p.days_of_cover < 5)?.sku || items[0].sku);
}

// ------------------------------------------------------------------ product detail
async function selectProduct(sku) {
  selectedSku = sku;
  document.querySelectorAll("#invTable tbody tr").forEach((tr) => tr.classList.toggle("sel", tr.dataset.sku === sku));
  const d = await api(`/api/products/${sku}`);
  $("#detailTitle").textContent = `${d.product.name}`;
  $("#runBtn").disabled = running;

  $("#vendorTable tbody").innerHTML = d.vendors.map((v) =>
    `<tr><td><b>${v.name}</b><br><span class="muted">${v.city} · ★${v.rating} · ${v.lead_time_days}d lead</span></td>
     <td class="num">${inr(v.list_price)}<br><span class="muted">${v.available_qty} avail</span></td></tr>`).join("");

  const p = d.prices;
  $("#priceStats").innerHTML = [["90-day avg", p.avg_last_90d], ["Last paid", p.last_price],
    ["Lowest", p.min_price], ["Highest", p.max_price]]
    .map(([k, v]) => `<div class="stat"><b>${inr(v)}</b><span>${k}</span></div>`).join("");

  drawSales(d);
}

function drawSales(d) {
  if (!window.Chart) return;
  const labels = [...d.sales.map((s) => s.day), ...d.forecast.daily.map((f) => f.day)];
  const hist = [...d.sales.map((s) => s.units), ...d.forecast.daily.map(() => null)];
  const fc = [...d.sales.map((_, i) => i === d.sales.length - 1 ? d.sales[i].units : null), ...d.forecast.daily.map((f) => f.units)];
  salesChart?.destroy();
  salesChart = new Chart($("#salesChart"), {
    type: "line",
    data: { labels, datasets: [
      { label: "Units sold (90d)", data: hist, borderColor: "#2f5bea", borderWidth: 1.5, pointRadius: 0, tension: .25 },
      { label: "Forecast (30d)", data: fc, borderColor: "#c2410c", borderDash: [5, 4], borderWidth: 2, pointRadius: 0, tension: .25 },
    ] },
    options: { maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } },
      scales: { x: { ticks: { maxTicksLimit: 8 }, grid: { display: false } }, y: { beginAtZero: true } } },
  });
}

// ------------------------------------------------------------------ agent run (SSE)
function resetRunUI() {
  $("#transcript").innerHTML = "";
  $("#outcome").innerHTML = "";
  document.querySelectorAll("#pipeline li").forEach((li) => li.className = "");
  negoChart?.destroy(); negoChart = null;
  if (window.Chart) negoChart = new Chart($("#negoChart"), {
    type: "line",
    data: { labels: [], datasets: [
      { label: "Buyer offer", data: [], borderColor: "#2f5bea", backgroundColor: "#2f5bea", tension: .2 },
      { label: "Supplier ask", data: [], borderColor: "#c2410c", backgroundColor: "#c2410c", tension: .2 },
      { label: "Buyer budget", data: [], borderColor: "#9aa3b2", borderDash: [4, 4], pointRadius: 0 },
    ] },
    options: { maintainAspectRatio: false, plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } },
      scales: { y: { ticks: { callback: (v) => "₹" + v } } } },
  });
}

function setActive(node) {
  const order = ["market_research", "vendor", "buyer", "supplier", "finalize"];
  document.querySelectorAll("#pipeline li").forEach((li) => {
    if (li.classList.contains("active")) li.className = "done";
    if (li.dataset.node === node) li.className = "active";
  });
  if (node === "finalize") document.querySelector('[data-node="finalize"]').className = "done";
}

function chipHtml(data) {
  const skip = ["shortlist", "drivers"];
  return Object.entries(data).filter(([k, v]) => !skip.includes(k) && v != null && typeof v !== "object")
    .map(([k, v]) => `<span class="chip">${k.replace(/_/g, " ")}: <b>${typeof v === "number" && /price|budget|target|total|saving/.test(k) ? inr(v) : v}</b></span>`).join("");
}

function addMessage(m) {
  const div = document.createElement("div");
  div.className = "msg " + AGENT_CLASS(m.agent);
  const src = m.mode === "groq" ? `LLM · ${m.tokens} tok` : m.mode;
  div.innerHTML = `<div class="who"><span>${m.agent}</span><span class="tag">${m.kind.toUpperCase()} · ${src}</span></div>
    <div>${m.text}</div><div class="chips">${chipHtml(m.data)}</div>`;
  $("#transcript").appendChild(div);
  $("#transcript").scrollTop = $("#transcript").scrollHeight;
}

function plotOffer(node, m) {
  if (!negoChart || m.data.price == null) return;
  const r = `R${m.data.round}`, ds = negoChart.data;
  if (!ds.labels.includes(r)) { ds.labels.push(r); ds.datasets.forEach((d) => d.data.push(null)); }
  const i = ds.labels.indexOf(r);
  if (node === "buyer") { ds.datasets[0].data[i] = m.data.price; ds.datasets[2].data[i] = m.data.budget; }
  if (node === "supplier") ds.datasets[1].data[i] = m.data.price;
  negoChart.update();
}

function showOutcome(o) {
  const el = $("#outcome");
  if (o.status === "PO_CREATED") {
    el.innerHTML = `<div class="box"><b>PO #${o.po_id} drafted</b><br>${o.qty} units · ${o.supplier}<br>
      ${inr(o.unit_price)}/unit · total <b>${inr(o.total)}</b><br>
      <span class="muted">Saved ${inr(o.saving_vs_list)} vs list · ${o.vs_hist_avg_pct > 0 ? "+" : ""}${o.vs_hist_avg_pct}% vs 90-day avg · ${o.rounds} round(s)</span></div>`;
  } else if (o.status === "NO_DEAL") {
    el.innerHTML = `<div class="box fail"><b>No deal</b><br>${o.reason}</div>`;
  } else {
    el.innerHTML = `<div class="box none"><b>No order needed</b><br>${o.reason}</div>`;
  }
}

function runAgents() {
  if (!selectedSku || running) return;
  running = true; $("#runBtn").disabled = true; resetRunUI();
  let tokens = 0;
  const es = new EventSource(`/api/run/stream?sku=${selectedSku}&max_rounds=${$("#rounds").value}`);
  es.onmessage = (ev) => {
    const { node, update } = JSON.parse(ev.data);
    if (node === "start") { $("#runMeta").textContent = `run ${update.run_id} · ${update.mode}`; return; }
    if (node === "error") { addMessage({ agent: "System", kind: "error", text: update.error, data: {}, mode: "code", tokens: 0 }); }
    if (node === "done") {
      es.close(); running = false; $("#runBtn").disabled = false;
      loadOrders(); loadInventory(); return;
    }
    setActive(node);
    tokens += update.tokens || 0;
    (update.messages || []).forEach((m) => { addMessage(m); plotOffer(node, m); });
    if (update.outcome) showOutcome(update.outcome);
    $("#runMeta").textContent = $("#runMeta").textContent.replace(/ · \d+ tokens$/, "") + ` · ${tokens} tokens`;
  };
  es.onerror = () => { es.close(); running = false; $("#runBtn").disabled = false; };
}

// ------------------------------------------------------------------ purchase orders
async function loadOrders() {
  const orders = await api("/api/orders");
  $("#poTable tbody").innerHTML = orders.length ? orders.map((o) => `<tr>
    <td>${o.id}</td><td>${o.created_at.replace("T", " ")}</td><td>${o.product}</td><td>${o.supplier}</td>
    <td class="num">${o.qty}</td><td class="num">${inr(o.unit_price)}</td><td class="num">${inr(o.total)}</td>
    <td><span class="status ${o.status}">${o.status.replace("_", " ")}</span></td>
    <td>${o.status === "PENDING_APPROVAL" ? `<button class="sm ok" data-a="approve" data-id="${o.id}">Approve</button>
      <button class="sm bad" data-a="reject" data-id="${o.id}">Reject</button>` : ""}</td></tr>`).join("")
    : `<tr><td colspan="9" class="muted">No purchase orders yet.</td></tr>`;
  document.querySelectorAll("#poTable button").forEach((b) => b.onclick = async () => {
    await api(`/api/orders/${b.dataset.id}/${b.dataset.a}`, { method: "POST" });
    loadOrders(); loadInventory();
  });
}

$("#runBtn").onclick = runAgents;
$("#resetBtn").onclick = async () => {
  await api("/api/reset", { method: "POST" });
  selectedSku = null; resetRunUI(); loadInventory(); loadOrders();
};
loadStatus(); loadInventory(); loadOrders(); resetRunUI();
