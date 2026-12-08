// Owner screens: overview, orders, order detail, attendance, history, specifications.
// Everything shown is derived by the backend; this file only renders it and sends the owner's facts.

const REFRESH_MS = 60_000;
const ALERTS_SHOWN = 5;
const STAGE_SHORT = {
  "CNC Cutting": "Cutting", "CNC Edging": "Edging", "CNC Routing": "Routing",
  "Assembly": "Assembly", "Quality Assurance": "QA", "Packing": "Packing",
};
const ALERT_LABEL = {
  late: "Late", unplanned: "No plan", unassigned: "No worker", tight: "Tight", absent: "Absent", drafts: "Drafts",
};
const GROUP_MESSAGE = {
  late: "{n} orders will miss their due date.",
  tight: "{n} orders have less than 3 days to spare.",
  unplanned: "{n} orders cannot be planned.",
};
const SEVERITY_CLASS = { high: "tag-late", medium: "tag-warn", info: "muted" };

const state = {
  orders: [], drafts: [], plan: null, alerts: [], events: [], attendance: [], resources: [],
  showAllAlerts: false, editingDraft: null, loaded: false,
};

const $ = (id) => document.getElementById(id);

async function loadAll() {
  const [orders, plan, alerts, events, attendance] = await Promise.all([
    api("/orders"), api("/schedule"), api("/alerts"), api(`/events?date=${localDateKey()}`), api("/attendance"),
  ]);
  state.orders = orders.orders;
  state.drafts = orders.drafts;
  state.plan = plan;
  state.alerts = alerts.alerts;
  state.events = events.events;
  state.attendance = attendance.attendance;
  state.resources = attendance.resources;
  state.loaded = true;
  render();
}

function route() {
  const [view, id] = (location.hash.slice(1) || "overview").split("/");
  return { view: $(`view-${view}`) ? view : "overview", id };
}

function render() {
  const { view, id } = route();
  document.querySelectorAll(".view").forEach((el) => { el.hidden = el.id !== `view-${view}`; });
  const navTarget = view === "order" ? "orders" : view;
  document.querySelectorAll(".sidenav nav a").forEach((a) => {
    if (a.getAttribute("href") === `#${navTarget}`) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  if (!state.loaded) return;
  renderCounts();
  const views = {
    overview: renderOverview,
    orders: () => { $("ordersTable").innerHTML = ordersTable(openOrders()); },
    order: () => renderOrderDetail(Number(id)),
    attendance: renderAttendance,
    history: renderHistory,
    specs: () => {},
  };
  views[view]();
}

const openOrders = () => state.orders.filter((o) => o.status === "In Progress");

function renderCounts() {
  const open = openOrders();
  const setCount = (id, n, title, alarm = false) => {
    $(id).textContent = n || "";
    $(id).title = n ? title : "";
    $(id).classList.toggle("alarm", alarm);
  };
  const behind = open.filter((o) => o.at_risk).length;
  setCount("countOrders", open.length, `${plural(open.length, "order")} in production, ${behind} behind plan`, behind > 0);
  const absent = state.attendance.filter((a) => a.date === localDateKey()).length;
  setCount("countAbsent", absent, `${plural(absent, "worker")} absent today`);
  const done = state.orders.filter((o) => o.status === "Completed").length;
  setCount("countHistory", done, `${plural(done, "completed order")}`);
}

// --- shared pieces -----------------------------------------------------------

function orderStatus(order) {
  if (order.status === "Completed") return ["Done", "tag-ok"];
  if (order.projected_finish === null) return ["Cannot be planned", "tag-late"];
  if (order.at_risk) return [order.completion_date < localDateKey() ? "Overdue" : "Behind plan", "tag-late"];
  if (order.priority === "MEDIUM") return ["Tight", "tag-warn"];
  return ["On track", "tag-ok"];
}

/** Six segments, one per stage: done (walnut) and ready (oak) as a share of the order. */
function stageStrip(order) {
  const pct = (n) => (n / order.quantity) * 100;
  const current = STAGES.find((s) => (order.stages[s] || 0) < order.quantity);
  const label = current
    ? `${STAGE_SHORT[current]} <span class="muted">${order.stages[current] || 0} of ${order.quantity}</span>`
    : "All stages done";
  return `<div class="strip-label">${label}</div>
    <div class="strip">${STAGES.map((s) => {
      const done = order.stages[s] || 0;
      const ready = readyUnits(order, s);
      return `<span title="${escapeHtml(s)}: ${done} of ${order.quantity} done, ${ready} ready"><i style="width:${pct(done)}%"></i><b style="width:${pct(ready)}%"></b></span>`;
    }).join("")}</div>`;
}

function ordersTable(orders) {
  if (!orders.length) {
    return `<p class="empty" style="margin: 0 1.25rem 1.25rem">No orders in production. Add one on the Orders page.</p>`;
  }
  return `<table class="data orders">
    <thead><tr>
      <th>Order</th><th>Cabinet</th><th class="num">Qty</th><th>Stage</th>
      <th>Due</th><th>Projected finish</th><th>Status</th>
    </tr></thead>
    <tbody>${orders.map((o) => {
      const [label, cls] = orderStatus(o);
      const late = o.projected_finish ? dayDiff(o.completion_date, o.projected_finish) : 0;
      return `<tr class="link" data-href="#order/${o.id}">
        <td class="nowrap"><a href="#order/${o.id}" class="row-link">Order ${o.id}</a><div class="sub">${escapeHtml(o.customer_name)}</div></td>
        <td class="nowrap">${escapeHtml(o.cabinet_type)}<div class="sub">${colorLabel(o.color)}</div></td>
        <td class="num">${o.quantity}</td>
        <td class="strip-cell">${stageStrip(o)}</td>
        <td class="nowrap">${shortDate(o.completion_date)}</td>
        <td class="nowrap">${o.projected_finish ? shortDate(o.projected_finish) : `<span class="muted">No plan</span>`}${late > 0 ? `<div class="sub tag-late">${plural(late, "day")} late</div>` : ""}</td>
        <td class="nowrap"><span class="status ${cls}">${label}</span></td>
      </tr>`;
    }).join("")}</tbody>
  </table>`;
}

/** Two-tap confirmation for destructive buttons. Returns true on the second tap. */
function confirmTwice(button, armedLabel) {
  if (button.classList.contains("armed")) return true;
  const original = button.textContent;
  button.classList.add("armed");
  button.textContent = armedLabel;
  setTimeout(() => {
    if (button.isConnected) {
      button.classList.remove("armed");
      button.textContent = original;
    }
  }, 4000);
  return false;
}

async function act(fn, success) {
  try {
    await fn();
    if (success) showToast(success);
    await loadAll();
    return true;
  } catch (error) {
    showToast(error.message, true);
    return false;
  }
}

// --- overview ----------------------------------------------------------------

function renderOverview() {
  const today = localDateKey();
  const open = openOrders();
  const behind = open.filter((o) => o.at_risk).length;
  const planDay = state.plan.plan_date;
  const dayWord = planDay === today ? "today" : `on ${longDate(planDay).split(",")[0]}`;
  const absent = state.attendance.filter((a) => a.date === planDay).length;
  $("todayTitle").textContent = longDate(today);

  const parts = [`<strong>${plural(open.length, "order")}</strong> in production`];
  parts.push(behind ? `<strong class="late">${behind} behind plan</strong>` : "all on plan");
  let summary = parts.join(", ") + ".";
  if (state.drafts.length) summary += ` ${plural(state.drafts.length, "draft order")} waiting for you.`;
  if (planDay !== today) summary += ` No more work is planned today; the plan continues ${longDate(planDay)}.`;
  summary += absent ? ` ${plural(absent, "worker")} absent ${dayWord}.` : ` Everyone is in ${dayWord}.`;
  $("summary").innerHTML = summary;

  renderFlow(open);
  renderAlerts();
  renderDrafts();
  $("overviewOrders").innerHTML = ordersTable(open);
  renderWorkerBoard();
}

/** Latest entry per worker today (events arrive newest first). */
function latestByWorker() {
  const latest = new Map();
  for (const e of state.events) if (!latest.has(e.worker_id)) latest.set(e.worker_id, e);
  return latest;
}

function renderFlow(open) {
  const working = [...latestByWorker().values()].filter((e) => e.event_type === "start");
  const stages = STAGES.map((stage) => ({
    stage,
    ready: open.reduce((n, o) => n + readyUnits(o, stage), 0),
    left: open.reduce((n, o) => n + o.quantity - (o.stages[stage] || 0), 0),
    working: working.filter((e) => e.stage === stage).length,
  }));
  const most = Math.max(...stages.map((s) => s.ready));
  $("flow").innerHTML = stages.map((s) => `<li class="${s.ready && s.ready === most ? "pile" : ""}">
      <span class="flow-stage">${escapeHtml(STAGE_SHORT[s.stage])}</span>
      <span class="flow-ready">${s.ready}</span>
      <span class="flow-bar"><i style="width:${most ? (s.ready / most) * 100 : 0}%"></i></span>
      <span class="flow-note">${s.left ? `${s.left} still to do` : "Nothing left"}${s.working ? `, ${s.working} working` : ""}</span>
    </li>`).join("");
}

/** Alerts of one kind about three or more orders become one line listing the orders. */
function groupedAlerts() {
  const byKind = new Map();
  for (const a of state.alerts) byKind.set(a.kind, [...(byKind.get(a.kind) || []), a]);
  const rows = [];
  for (const [kind, list] of byKind) {
    const orders = list.filter((a) => a.order_id);
    if (orders.length < 3) { rows.push(...list); continue; }
    rows.push({
      kind, severity: orders[0].severity, orderIds: orders.map((a) => a.order_id),
      message: (GROUP_MESSAGE[kind] || "{n} orders need a look.").replace("{n}", orders.length),
    });
    rows.push(...list.filter((a) => !a.order_id));
  }
  return rows;
}

function renderAlerts() {
  const all = groupedAlerts();
  const shown = state.showAllAlerts ? all : all.slice(0, ALERTS_SHOWN);
  $("alerts").innerHTML = shown.map((a) => `<li>
      <span class="tag ${SEVERITY_CLASS[a.severity]}">${ALERT_LABEL[a.kind] || a.kind}</span>
      ${a.orderIds
        ? `<span>${escapeHtml(a.message)}<span class="order-links">${a.orderIds.map((id) => `<a href="#order/${id}">Order ${id}</a>`).join("")}</span></span><span></span>`
        : `<span>${escapeHtml(a.message)}</span>${a.order_id ? `<a href="#order/${a.order_id}">Open</a>` : "<span></span>"}`}
    </li>`).join("");
  const hidden = all.length - shown.length;
  $("alertsMore").innerHTML = !state.alerts.length
    ? `<p class="ok-line" style="padding:0">Nothing needs attention. Every order is on plan.</p>`
    : hidden > 0 ? `<button type="button" class="btn btn-quiet" data-show-alerts>Show ${hidden} more</button>` : "";
}

function renderDrafts() {
  $("draftsPanel").hidden = !state.drafts.length;
  $("attention").classList.toggle("single", !state.drafts.length);
  $("drafts").innerHTML = state.drafts.map((d) => {
    if (state.editingDraft === d.id) return draftEditor(d);
    return `<div class="draft">
      <div class="draft-line">
        <strong>Draft ${d.id}</strong>
        <span>${escapeHtml(d.customer_name)}</span>
        <span>${plural(d.quantity, "unit")}, ${escapeHtml(d.cabinet_type)}</span>
        <span>${colorLabel(d.color)}</span>
        <span>Due ${shortDate(d.completion_date)}</span>
        <span class="muted">from ${escapeHtml(d.source || "unknown")}</span>
      </div>
      <div class="draft-actions">
        <button type="button" class="btn btn-primary btn-small" data-draft="confirm" data-id="${d.id}">Confirm</button>
        <button type="button" class="btn btn-small" data-draft="edit" data-id="${d.id}">Edit</button>
        <button type="button" class="btn btn-small btn-danger" data-draft="reject" data-id="${d.id}">Reject</button>
      </div>
    </div>`;
  }).join("");
}

function draftEditor(d) {
  const option = (value, current) => `<option${value === current ? " selected" : ""}>${escapeHtml(value)}</option>`;
  return `<form class="draft" data-draft-form="${d.id}" novalidate>
    <strong>Draft ${d.id}</strong>
    <div class="form-row">
      <label class="field">Customer <input name="customer_name" value="${escapeHtml(d.customer_name)}" /></label>
      <label class="field">Cabinet type <select name="cabinet_type">
        ${["Tall Cabinet", "Hanging Cabinet", "Shelves"].map((t) => option(t, d.cabinet_type)).join("")}
      </select></label>
      <label class="field">Color <select name="color" style="${colorEdge(d.color)}">${colorOptions(d.color)}</select></label>
      <label class="field" style="width: 6rem">Quantity <input name="quantity" type="number" min="3" max="50" value="${d.quantity}" /></label>
      <label class="field">Due date <input name="completion_date" type="date" value="${escapeHtml(d.completion_date)}" /></label>
    </div>
    <p class="form-error" role="alert"></p>
    <div class="draft-actions">
      <button type="submit" class="btn btn-primary btn-small">Confirm order</button>
      <button type="button" class="btn btn-small" data-draft="cancel">Cancel</button>
    </div>
  </form>`;
}

function colorOptions(current = "") {
  return `<option value="">Choose</option>` + Object.entries(LAMINATE).map(([code, hex]) => {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
    const text = r * 0.299 + g * 0.587 + b * 0.114 < 140 ? "#fff" : "#000";  // readable on dark laminates
    return `<option style="background:${hex};color:${text}"${code === current ? " selected" : ""}>${code}</option>`;
  }).join("");
}

// The chosen laminate shows as a thick colored left edge on the select.
function colorEdge(code) {
  return LAMINATE[code] ? `border-left: 1.25rem solid ${LAMINATE[code]}` : "";
}

document.addEventListener("change", (event) => {
  if (event.target.matches('select[name="color"]')) event.target.setAttribute("style", colorEdge(event.target.value));
});

function renderWorkerBoard() {
  const today = localDateKey();
  const planToday = state.plan.plan_date === today;
  $("boardNote").textContent = planToday ? "What each worker is doing now" : `Next planned work: ${longDate(state.plan.plan_date)}`;

  const byRole = new Map();
  for (const w of state.resources) byRole.set(w.role, [...(byRole.get(w.role) || []), w]);
  const latest = latestByWorker();

  $("workerBoard").innerHTML = [...byRole].map(([role, workers]) => `<section>
      <h3>${escapeHtml(ROLE_PLURAL[role] || role)}</h3>
      <ul>${workers.map((w) => workerItem(w, today, latest.get(w.id))).join("")}</ul>
    </section>`).join("");
}

function workerItem(worker, today, latest) {
  const absence = state.attendance.find((a) => a.resource === worker.id && a.date === today);
  let now = `<span class="muted">Not started</span>`;
  if (absence) now = `<span class="now-absent">Absent${absence.reason ? `: ${escapeHtml(absence.reason)}` : ""}</span>`;
  else if (latest?.event_type === "start") {
    now = `<span class="now-working">Order ${latest.order_id}, ${escapeHtml(STAGE_SHORT[latest.stage])}</span> <span class="muted">since ${clockTime(latest.timestamp)}</span>`;
  } else if (latest) {
    now = `<span class="muted">Last entry ${clockTime(latest.timestamp)}</span>`;
  }

  const finished = new Map();
  for (const e of state.events) {
    if (e.worker_id !== worker.id || e.event_type !== "finish") continue;
    const k = `Order ${e.order_id} ${STAGE_SHORT[e.stage]}`;
    finished.set(k, (finished.get(k) || 0) + e.units);
  }
  const total = [...finished.values()].reduce((a, b) => a + b, 0);
  const done = total
    ? `<span class="done-today" title="${escapeHtml([...finished].map(([k, n]) => `${k}: ${n}`).join("\n"))}">${total} done today</span>`
    : "";

  const planned = state.plan.workers[worker.id] || { absent: false, tasks: [] };
  const next = planned.tasks[0];
  const nextText = planned.absent
    ? `Absent ${state.plan.plan_date === today ? "today" : shortDate(state.plan.plan_date)}`
    : next
      ? `Next: Order ${next.order_id}, ${escapeHtml(STAGE_SHORT[next.stage])} at ${clockTime(next.start)}${planned.tasks.length > 1 ? `, then ${planned.tasks.length - 1} more` : ""}`
      : "Nothing planned";

  return `<li${absence ? ' class="away"' : ""}>
    <strong>${escapeHtml(workerName(worker))}</strong>
    <div><div>${now}</div><div class="sub">${nextText}</div></div>
    ${done}
  </li>`;
}

// --- order detail ------------------------------------------------------------

async function renderOrderDetail(id) {
  const order = state.orders.find((o) => o.id === id);
  const back = `<a href="#orders" class="btn btn-quiet no-print" style="margin-left:-0.75rem">All orders</a>`;
  if (!order) {
    $("orderDetail").innerHTML = `${back}<p class="empty">Order ${id || ""} was not found. It may have been deleted.</p>`;
    return;
  }
  const [label, cls] = orderStatus(order);
  $("orderDetail").innerHTML = `
    ${back}
    <div class="detail-head">
      <div>
        <h1>Order ${order.id}</h1>
        <div class="detail-facts">
          <span>${escapeHtml(order.customer_name)}</span>
          <span>${plural(order.quantity, "unit")}, ${escapeHtml(order.cabinet_type)}</span>
          <span>${colorLabel(order.color)}</span>
        </div>
      </div>
      <div class="detail-actions no-print">
        <button type="button" class="btn btn-small" data-print>Print</button>
        <button type="button" class="btn btn-small btn-danger" data-delete-order="${order.id}">Delete order</button>
      </div>
    </div>

    <dl class="panel dates" style="margin-top:1.25rem">
      <div><dt>Status</dt><dd class="${cls}">${label}</dd></div>
      <div><dt>Due</dt><dd>${shortDate(order.completion_date)}</dd></div>
      <div><dt>${order.status === "Completed" ? "Finished" : "Projected finish"}</dt><dd>${order.projected_finish ? `${shortDate(order.projected_finish)} ${clockTime(order.projected_finish)}` : "No plan"}</dd></div>
      <div><dt>Work started</dt><dd>${order.started ? shortDate(order.start_date) : "Not yet"}</dd></div>
      <div class="progress-cell"><dt>Progress</dt><dd>${order.progress}%</dd>${stageStrip(order)}</div>
    </dl>

    <div class="panel" style="margin-top:1.5rem">
      <div class="panel-head"><h2>Stages</h2>
        <div class="legend">
          <span style="--c: var(--unit-done)">Done</span>
          <span style="--c: var(--unit-ready)">Ready</span>
          <span style="--c: var(--unit-wait)">Not reached yet</span>
        </div>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Stage</th><th>Units</th><th class="num">Done</th><th>Planned</th><th>Workers</th></tr></thead>
        <tbody>${STAGES.map((stage) => {
          const w = order.schedule[stage];
          return `<tr${w ? "" : ' class="finished"'}>
            <td class="nowrap">${escapeHtml(stage)}</td>
            <td>${unitTrack(order, stage)}</td>
            <td class="num">${order.stages[stage] || 0}/${order.quantity}</td>
            <td class="nowrap">${w ? planWindow(w) : "Done"}</td>
            <td>${w ? escapeHtml(w.workers.join(", ")) : ""}</td>
          </tr>`;
        }).join("")}</tbody>
      </table></div>
    </div>

    ${timeline(order)}

    <div class="panel" style="margin-top:1.5rem">
      <div class="panel-head"><h2>Recorded work</h2></div>
      <div class="table-wrap" id="orderEvents"><p class="empty" style="margin:0 1.25rem 1.25rem">Loading…</p></div>
    </div>`;

  try {
    const { events } = await api(`/events?order_id=${id}`);
    const target = $("orderEvents");
    if (!target) return;
    let day = "";
    const rows = events.map((e) => {
      const header = e.timestamp.slice(0, 10) !== day
        ? `<tr class="group"><td colspan="3">${longDate((day = e.timestamp.slice(0, 10)))}</td></tr>` : "";
      return `${header}<tr>
        <td class="nowrap time-col">${clockTime(e.timestamp)}</td>
        <td class="nowrap">${e.worker_id === "SYSTEM" ? `<span class="muted">Imported from the old system</span>` : escapeHtml(e.worker_id)}</td>
        <td>${e.event_type === "start" ? `Started ${escapeHtml(e.stage)}` : `Finished ${plural(e.units, "unit")} of ${escapeHtml(e.stage)}`}</td>
      </tr>`;
    }).join("");
    target.innerHTML = events.length ? `<table class="data events">
      <thead><tr><th>Time</th><th>Worker</th><th>Entry</th></tr></thead>
      <tbody>${rows}</tbody></table>`
      : `<p class="empty" style="margin:0 1.25rem 1.25rem">Nothing recorded yet. Work is recorded at the work station.</p>`;
  } catch (error) {
    showToast(error.message, true);
  }
}

/** "Tue, Dec 8 08:00 to 08:40", or with the end date when it is another day. */
function planWindow(w) {
  const sameDay = w.start.slice(0, 10) === w.end.slice(0, 10);
  return `${shortDate(w.start)} ${clockTime(w.start)} to ${sameDay ? "" : `${shortDate(w.end)} `}${clockTime(w.end)}`;
}

/** Planned stage windows on a day grid; each working day is drawn as 08:00 to 16:00. */
function timeline(order) {
  const windows = Object.values(order.schedule);
  if (!windows.length) return "";
  const first = windows.map((w) => w.start).sort()[0].slice(0, 10);
  const last = windows.map((w) => w.end).sort().at(-1).slice(0, 10);
  const days = [];
  for (let k = first; k <= last;) {
    const [y, m, d] = k.split("-").map(Number);
    const date = new Date(y, m - 1, d);
    if (date.getDay() !== 0) days.push(k);
    date.setDate(date.getDate() + 1);
    k = localDateKey(date);
  }
  const pos = (iso) => {
    const index = days.indexOf(iso.slice(0, 10));
    const hours = Number(iso.slice(11, 13)) + Number(iso.slice(14, 16)) / 60;
    return ((index + Math.min(Math.max((hours - 8) / 8, 0), 1)) / days.length) * 100;
  };
  const labelEvery = days.length <= 14 ? 1 : 7;
  const grid = `<div class="tl-days">${days.map(() => "<i></i>").join("")}</div>`;
  return `<div class="panel" style="margin-top:1.5rem">
    <div class="panel-head"><h2>Plan for the remaining stages</h2><p class="muted">Each column is one working day</p></div>
    <div class="timeline">
      <div class="tl-row tl-head"><span></span><div class="tl-track"><div class="tl-days">${days.map((k, i) =>
        `<i>${i % labelEvery === 0 ? shortDate(k) : ""}</i>`).join("")}</div></div></div>
      ${STAGES.filter((stage) => order.schedule[stage]).map((stage) => {
        const w = order.schedule[stage];
        const bar = `<div class="tl-bar" style="left:${pos(w.start)}%;width:${pos(w.end) - pos(w.start)}%" title="${escapeHtml(stage)}: ${planWindow(w)}"></div>`;
        return `<div class="tl-row"><span>${escapeHtml(STAGE_SHORT[stage])}</span><div class="tl-track">${grid}${bar}</div></div>`;
      }).join("")}
    </div>
  </div>`;
}

// --- attendance --------------------------------------------------------------

function renderAttendance() {
  const select = $("workerSelect");
  if (!select.options.length) {
    const byRole = new Map();
    for (const w of state.resources) byRole.set(w.role, [...(byRole.get(w.role) || []), w]);
    select.innerHTML = `<option value="">Choose</option>` + [...byRole].map(([role, workers]) =>
      `<optgroup label="${escapeHtml(ROLE_PLURAL[role] || role)}">${workers.map((w) =>
        `<option value="${escapeHtml(w.id)}">${escapeHtml(workerName(w))}</option>`).join("")}</optgroup>`).join("");
  }
  const dateInput = $("attendanceForm").elements.date;
  if (!dateInput.value) dateInput.value = localDateKey();

  const today = localDateKey();
  const byDate = (list, newestFirst) => {
    const days = new Map();
    for (const r of list) days.set(r.date, [...(days.get(r.date) || []), r]);
    return [...days].sort(([a], [b]) => (newestFirst ? b.localeCompare(a) : a.localeCompare(b)));
  };
  const table = (groups) => `<table class="data absences">
    <thead><tr><th>Worker</th><th>Role</th><th>Reason</th><th></th></tr></thead>
    <tbody>${groups.map(([date, list]) => `
      <tr class="group"><td colspan="4">${longDate(date)}${date === today ? " (today)" : ""}<span class="muted">, ${plural(list.length, "worker")}</span></td></tr>
      ${list.sort((a, b) => a.resource.localeCompare(b.resource)).map((r) => `<tr>
        <td class="nowrap"><strong>${escapeHtml(r.resource)}</strong></td>
        <td>${escapeHtml(r.role)}</td>
        <td>${r.reason ? escapeHtml(r.reason) : `<span class="muted">No reason given</span>`}</td>
        <td class="num"><button type="button" class="btn btn-small btn-quiet btn-danger" data-remove-absence="${r.id}">Remove</button></td>
      </tr>`).join("")}`).join("")}</tbody></table>`;

  const upcoming = byDate(state.attendance.filter((r) => r.date >= today), false);
  const past = byDate(state.attendance.filter((r) => r.date < today), true);
  const pastCount = past.reduce((n, [, list]) => n + list.length, 0);
  $("attendanceTable").innerHTML =
    (upcoming.length ? table(upcoming) : `<p class="empty">No absences today or coming up.</p>`) +
    (past.length ? `<details class="past"><summary>Earlier absences (${pastCount})</summary>${table(past)}</details>` : "");
}

// --- history -----------------------------------------------------------------

function renderHistory() {
  const done = state.orders.filter((o) => o.status === "Completed")
    .sort((a, b) => (b.completed_at || "").localeCompare(a.completed_at || ""));
  const lateCount = done.filter((o) => o.completed_at && dayDiff(o.completion_date, o.completed_at) > 0).length;
  $("historySummary").innerHTML = done.length
    ? `<strong>${plural(done.length, "order")}</strong> completed, ${lateCount ? `<strong class="late">${lateCount} late</strong>` : "all on time"}.`
    : "";
  $("historyTable").innerHTML = done.length ? `<table class="data">
    <thead><tr><th>Order</th><th>Cabinet</th><th class="num">Qty</th><th>Started</th><th>Finished</th><th class="num">Days taken</th><th>Due</th><th>Result</th><th></th></tr></thead>
    <tbody>${done.map((o) => {
      const late = o.completed_at ? dayDiff(o.completion_date, o.completed_at) : 0;
      const took = o.start_date && o.completed_at ? dayDiff(o.start_date, o.completed_at) + 1 : "";
      return `<tr class="link" data-href="#order/${o.id}">
        <td class="nowrap"><a href="#order/${o.id}">Order ${o.id}</a><div class="sub">${escapeHtml(o.customer_name)}</div></td>
        <td class="nowrap">${escapeHtml(o.cabinet_type)}<div class="sub">${colorLabel(o.color)}</div></td>
        <td class="num">${o.quantity}</td>
        <td class="nowrap">${shortDate(o.start_date)}</td>
        <td class="nowrap">${shortDate(o.completed_at)}</td>
        <td class="num">${took}</td>
        <td class="nowrap">${shortDate(o.completion_date)}</td>
        <td class="nowrap">${late > 0 ? `<span class="status tag-late">${plural(late, "day")} late</span>` : `<span class="status tag-ok">On time</span>`}</td>
        <td class="num"><button type="button" class="btn btn-small btn-quiet btn-danger" data-delete-order="${o.id}">Delete</button></td>
      </tr>`;
    }).join("")}</tbody></table>`
    : `<p class="empty" style="margin:1.25rem">No completed orders yet.</p>`;
}

// --- events ------------------------------------------------------------------

document.addEventListener("click", async (event) => {
  const t = event.target;

  const draftButton = t.closest("[data-draft]");
  if (draftButton) {
    const id = Number(draftButton.dataset.id);
    const action = draftButton.dataset.draft;
    if (action === "edit") { state.editingDraft = id; renderDrafts(); return; }
    if (action === "cancel") { state.editingDraft = null; renderDrafts(); return; }
    if (action === "confirm") {
      act(() => api(`/orders/${id}/confirm`, { method: "POST", body: "{}" }), `Draft ${id} confirmed. It is now in production.`);
    }
    if (action === "reject" && confirmTwice(draftButton, "Tap again to reject")) {
      act(() => api(`/orders/${id}/reject`, { method: "POST" }), `Draft ${id} rejected.`);
    }
    return;
  }

  const deleteOrder = t.closest("[data-delete-order]");
  if (deleteOrder) {
    event.stopPropagation();
    if (!confirmTwice(deleteOrder, "Tap again to delete")) return;
    const id = deleteOrder.dataset.deleteOrder;
    const wasDetail = route().view === "order";
    if (await act(() => api(`/orders/${id}`, { method: "DELETE" }), `Order ${id} deleted.`) && wasDetail) {
      location.hash = "#orders";
    }
    return;
  }

  const removeAbsence = t.closest("[data-remove-absence]");
  if (removeAbsence) {
    if (!confirmTwice(removeAbsence, "Tap again")) return;
    act(() => api(`/attendance/${removeAbsence.dataset.removeAbsence}`, { method: "DELETE" }), "Absence removed. The plan is updated.");
    return;
  }

  if (t.closest("[data-show-alerts]")) { state.showAllAlerts = true; renderAlerts(); return; }
  if (t.closest("[data-print]")) { window.print(); return; }

  const zoom = t.closest("[data-zoom]");
  if (zoom) {
    $("zoom").innerHTML = `<img src="${escapeHtml(zoom.dataset.zoom)}" alt="${escapeHtml(zoom.querySelector("img").alt)}" />`;
    $("zoom").showModal();
    return;
  }
  if (t === $("zoom")) { $("zoom").close(); return; }

  const row = t.closest("tr.link");
  if (row && !t.closest("a, button")) location.hash = row.dataset.href;
});

function formValues(form) {
  return Object.fromEntries(new FormData(form).entries());
}

document.addEventListener("submit", async (event) => {
  const form = event.target;
  event.preventDefault();

  if (form.id === "orderForm") {
    const values = formValues(form);
    const error = $("orderFormError");
    if (Object.values(values).some((v) => !String(v).trim())) { error.textContent = "Fill in every field."; return; }
    error.textContent = "";
    try {
      const order = await api("/orders", { method: "POST", body: JSON.stringify(values) });
      form.reset();
      $("colorSelect").removeAttribute("style");
      showToast(`Order ${order.id} added. The plan is updated.`);
      await loadAll();
    } catch (e) {
      error.textContent = e.message;
    }
  }

  if (form.id === "attendanceForm") {
    const values = formValues(form);
    const error = $("attendanceError");
    if (!values.date || !values.resource) { error.textContent = "Choose a date and a worker."; return; }
    error.textContent = "";
    try {
      await api("/attendance", { method: "POST", body: JSON.stringify(values) });
      form.elements.reason.value = "";
      showToast(`${values.resource} marked absent on ${shortDate(values.date)}. The plan is updated.`);
      await loadAll();
    } catch (e) {
      error.textContent = e.message;
    }
  }

  if (form.dataset.draftForm) {
    const id = Number(form.dataset.draftForm);
    try {
      await api(`/orders/${id}/confirm`, { method: "POST", body: JSON.stringify(formValues(form)) });
      state.editingDraft = null;
      showToast(`Draft ${id} confirmed with your changes.`);
      await loadAll();
    } catch (e) {
      form.querySelector(".form-error").textContent = e.message;
    }
  }
});

// --- start -------------------------------------------------------------------

function setupForms() {
  $("colorSelect").innerHTML = colorOptions();
  const earliest = new Date();
  earliest.setDate(earliest.getDate() + 7);
  $("dueInput").min = localDateKey(earliest);
  $("swatches").innerHTML = Object.entries(LAMINATE).map(([code, hex]) =>
    `<div><span style="background:${hex}"></span><p>${code}</p></div>`).join("");
}

function tickClock() {
  $("clock").textContent = new Date().toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

function busy() {
  // Don't redraw under the owner's hands.
  return document.hidden || state.editingDraft !== null || document.activeElement?.closest("form");
}

window.addEventListener("hashchange", () => { render(); window.scrollTo(0, 0); });
setupForms();
tickClock();
setInterval(tickClock, 15_000);
setInterval(() => { if (!busy()) loadAll().catch(() => {}); }, REFRESH_MS);
render();
loadAll().catch((error) => showToast(error.message, true));
