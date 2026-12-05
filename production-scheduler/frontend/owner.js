// Owner screens: overview, orders, order detail, attendance, history, specifications.
// Everything shown is derived by the backend; this file only renders it and sends the owner's facts.

const REFRESH_MS = 60_000;
const ALERTS_SHOWN = 6;
const STAGE_SHORT = {
  "CNC Cutting": "Cutting", "CNC Edging": "Edging", "CNC Routing": "Routing",
  "Assembly": "Assembly", "Quality Assurance": "QA", "Packing": "Packing",
};
const ALERT_LABEL = {
  late: "Late", unplanned: "No plan", unassigned: "No worker", tight: "Tight", absent: "Absent", drafts: "Drafts",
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
  document.querySelectorAll(".topbar nav a").forEach((a) => {
    if (a.getAttribute("href") === `#${navTarget}`) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  if (!state.loaded) return;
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

// --- shared pieces -----------------------------------------------------------

function orderStatus(order) {
  if (order.status === "Completed") return ["Done", "tag-ok"];
  if (order.projected_finish === null) return ["Cannot be planned", "tag-late"];
  if (order.at_risk) return [order.completion_date < localDateKey() ? "Overdue" : "Behind plan", "tag-late"];
  if (order.priority === "MEDIUM") return ["Tight", "tag-warn"];
  return ["On track", "tag-ok"];
}

function projectedCell(order) {
  if (!order.projected_finish) return `<span class="muted">No plan</span>`;
  const late = dayDiff(order.completion_date, order.projected_finish);
  const delta = late > 0 ? ` <span class="tag-late">+${plural(late, "day")}</span>` : "";
  return `${shortDate(order.projected_finish)}${delta}`;
}

function stageCell(order, stage) {
  const done = order.stages[stage] || 0;
  const ready = readyUnits(order, stage);
  const pct = (n) => (n / order.quantity) * 100;
  return `<td class="stage-cell${done === order.quantity ? " complete" : ""}">
    <b>${done}/${order.quantity}</b>
    <div class="stage-bar" title="${done} done, ${ready} ready"><span style="width:${pct(done)}%"></span><span style="width:${pct(ready)}%"></span></div>
  </td>`;
}

function ordersTable(orders) {
  if (!orders.length) {
    return `<p class="empty" style="margin: 0 1.25rem 1.25rem">No orders in production. Add one on the Orders page.</p>`;
  }
  return `<table class="data">
    <thead><tr>
      <th>Order</th><th>Customer</th><th>Cabinet</th><th class="num">Qty</th>
      ${STAGES.map((s) => `<th>${STAGE_SHORT[s]}</th>`).join("")}
      <th>Due</th><th>Projected finish</th><th>Status</th>
    </tr></thead>
    <tbody>${orders.map((o) => {
      const [label, cls] = orderStatus(o);
      return `<tr class="link" data-href="#order/${o.id}">
        <td class="nowrap"><a href="#order/${o.id}" class="row-link">Order ${o.id}</a></td>
        <td class="nowrap">${escapeHtml(o.customer_name)}</td>
        <td class="nowrap">${escapeHtml(o.cabinet_type)}<br><span class="muted">${colorLabel(o.color)}</span></td>
        <td class="num">${o.quantity}</td>
        ${STAGES.map((s) => stageCell(o, s)).join("")}
        <td class="nowrap">${shortDate(o.completion_date)}</td>
        <td class="nowrap">${projectedCell(o)}</td>
        <td class="nowrap"><span class="tag ${cls}">${label}</span></td>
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

  renderAlerts();
  renderDrafts();
  $("overviewOrders").innerHTML = ordersTable(open);
  renderWorkerBoard();
}

function renderAlerts() {
  const shown = state.showAllAlerts ? state.alerts : state.alerts.slice(0, ALERTS_SHOWN);
  $("alerts").innerHTML = shown.map((a) => `<li>
      <span class="tag ${SEVERITY_CLASS[a.severity]}">${ALERT_LABEL[a.kind] || a.kind}</span>
      <span>${escapeHtml(a.message)}</span>
      ${a.order_id ? `<a href="#order/${a.order_id}">Open</a>` : "<span></span>"}
    </li>`).join("");
  const hidden = state.alerts.length - shown.length;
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
      <label class="field">Color <select name="color">${colorOptions(d.color)}</select></label>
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
  return `<option value="">Choose</option>` + Object.keys(LAMINATE)
    .map((code) => `<option${code === current ? " selected" : ""}>${code}</option>`).join("");
}

function renderWorkerBoard() {
  const today = localDateKey();
  const planToday = state.plan.plan_date === today;
  $("boardNote").textContent = planToday ? "What each worker is doing now" : `Next planned work: ${longDate(state.plan.plan_date)}`;

  const byRole = new Map();
  for (const w of state.resources) byRole.set(w.role, [...(byRole.get(w.role) || []), w]);

  const rows = [...byRole].map(([role, workers]) => `
    <tr class="group"><td colspan="4">${escapeHtml(ROLE_PLURAL[role] || role)}</td></tr>
    ${workers.map((w) => workerRow(w, today)).join("")}`).join("");

  $("workerBoard").innerHTML = `<table class="data">
    <thead><tr><th>Worker</th><th>Now</th><th>Finished today</th><th>${planToday ? "Next planned" : "First planned"}</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function workerRow(worker, today) {
  const events = state.events.filter((e) => e.worker_id === worker.id);  // newest first
  const absence = state.attendance.find((a) => a.resource === worker.id && a.date === today);
  const latest = events[0];

  let now = `<span class="muted">No task started</span>`;
  if (absence) now = `<span class="now-absent">Absent${absence.reason ? `: ${escapeHtml(absence.reason)}` : ""}</span>`;
  else if (latest?.event_type === "start") {
    now = `<span class="now-working">Order ${latest.order_id}, ${escapeHtml(STAGE_SHORT[latest.stage])}</span> since ${clockTime(latest.timestamp)}`;
  } else if (latest) {
    now = `<span class="muted">Last entry ${clockTime(latest.timestamp)}</span>`;
  }

  const finished = new Map();
  for (const e of events) {
    if (e.event_type !== "finish") continue;
    const k = `Order ${e.order_id} ${STAGE_SHORT[e.stage]}`;
    finished.set(k, (finished.get(k) || 0) + e.units);
  }
  const total = [...finished.values()].reduce((a, b) => a + b, 0);
  const finishedText = total
    ? `${plural(total, "unit")} <span class="muted">(${[...finished].map(([k, n]) => `${k}: ${n}`).join(", ")})</span>`
    : `<span class="muted">None</span>`;

  const planned = state.plan.workers[worker.id] || { absent: false, tasks: [] };
  const tasks = planned.tasks;
  const next = tasks[0];
  const nextText = planned.absent ? `<span class="now-absent">Absent ${state.plan.plan_date === today ? "today" : shortDate(state.plan.plan_date)}</span>` : next
    ? `Order ${next.order_id}, ${escapeHtml(STAGE_SHORT[next.stage])} at ${clockTime(next.start)}${tasks.length > 1 ? ` <span class="muted">and ${tasks.length - 1} more</span>` : ""}`
    : `<span class="muted">Nothing planned</span>`;

  return `<tr>
    <td class="nowrap"><strong>${escapeHtml(workerName(worker))}</strong></td>
    <td>${now}</td>
    <td>${finishedText}</td>
    <td>${nextText}</td>
  </tr>`;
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
      <div><dt>Progress</dt><dd>${order.progress}%</dd></div>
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
        <thead><tr><th>Stage</th><th>Units</th><th class="num">Done</th><th>Planned start</th><th>Planned end</th><th>Workers</th></tr></thead>
        <tbody>${STAGES.map((stage) => {
          const w = order.schedule[stage];
          return `<tr>
            <td class="nowrap">${escapeHtml(stage)}</td>
            <td>${unitTrack(order, stage)}</td>
            <td class="num">${order.stages[stage] || 0}/${order.quantity}</td>
            <td class="nowrap">${w ? `${shortDate(w.start)} ${clockTime(w.start)}` : `<span class="muted">Done</span>`}</td>
            <td class="nowrap">${w ? `${shortDate(w.end)} ${clockTime(w.end)}` : ""}</td>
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
    target.innerHTML = events.length ? `<table class="data">
      <thead><tr><th>When</th><th>Worker</th><th>Entry</th></tr></thead>
      <tbody>${events.map((e) => `<tr>
        <td class="nowrap">${shortDate(e.timestamp)} ${clockTime(e.timestamp)}</td>
        <td>${e.worker_id === "SYSTEM" ? `<span class="muted">Imported from the old system</span>` : escapeHtml(e.worker_id)}</td>
        <td>${e.event_type === "start" ? `Started ${escapeHtml(e.stage)}` : `Finished ${e.units} &times; ${escapeHtml(e.stage)}`}</td>
      </tr>`).join("")}</tbody></table>`
      : `<p class="empty" style="margin:0 1.25rem 1.25rem">Nothing recorded yet. Work is recorded at the work station.</p>`;
  } catch (error) {
    showToast(error.message, true);
  }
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
    <div class="panel-head"><h2>Plan</h2><p class="muted">Each column is one working day</p></div>
    <div class="timeline">
      <div class="tl-row tl-head"><span></span><div class="tl-track"><div class="tl-days">${days.map((k, i) =>
        `<i>${i % labelEvery === 0 ? shortDate(k) : ""}</i>`).join("")}</div></div></div>
      ${STAGES.map((stage) => {
        const w = order.schedule[stage];
        const bar = w
          ? `<div class="tl-bar" style="left:${pos(w.start)}%;width:${pos(w.end) - pos(w.start)}%" title="${escapeHtml(stage)}: ${shortDate(w.start)} ${clockTime(w.start)} to ${shortDate(w.end)} ${clockTime(w.end)}"></div>`
          : `<span class="tl-done" style="position:absolute;top:7px">Done</span>`;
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
  const records = [...state.attendance].sort((a, b) => b.date.localeCompare(a.date) || a.resource.localeCompare(b.resource));
  $("attendanceTable").innerHTML = records.length ? `<table class="data">
    <thead><tr><th>Date</th><th>Worker</th><th>Role</th><th>Reason</th><th></th></tr></thead>
    <tbody>${records.map((r) => `<tr${r.date < today ? ' class="muted"' : ""}>
      <td class="nowrap">${shortDate(r.date)}${r.date === today ? " <strong>(today)</strong>" : ""}</td>
      <td>${escapeHtml(r.resource)}</td>
      <td>${escapeHtml(r.role)}</td>
      <td>${escapeHtml(r.reason || "")}</td>
      <td class="num"><button type="button" class="btn btn-small btn-quiet btn-danger" data-remove-absence="${r.id}">Remove</button></td>
    </tr>`).join("")}</tbody></table>`
    : `<p class="empty" style="margin:0 1.25rem 1.25rem">No absences recorded.</p>`;
}

// --- history -----------------------------------------------------------------

function renderHistory() {
  const done = state.orders.filter((o) => o.status === "Completed")
    .sort((a, b) => (b.completed_at || "").localeCompare(a.completed_at || ""));
  $("historyTable").innerHTML = done.length ? `<table class="data">
    <thead><tr><th>Order</th><th>Customer</th><th>Cabinet</th><th class="num">Qty</th><th>Started</th><th>Finished</th><th>Due</th><th>Result</th><th></th></tr></thead>
    <tbody>${done.map((o) => {
      const late = o.completed_at ? dayDiff(o.completion_date, o.completed_at) : 0;
      return `<tr class="link" data-href="#order/${o.id}">
        <td class="nowrap"><a href="#order/${o.id}">Order ${o.id}</a></td>
        <td>${escapeHtml(o.customer_name)}</td>
        <td class="nowrap">${escapeHtml(o.cabinet_type)}<br><span class="muted">${colorLabel(o.color)}</span></td>
        <td class="num">${o.quantity}</td>
        <td class="nowrap">${shortDate(o.start_date)}</td>
        <td class="nowrap">${shortDate(o.completed_at)}</td>
        <td class="nowrap">${shortDate(o.completion_date)}</td>
        <td class="nowrap">${late > 0 ? `<span class="tag tag-late">${plural(late, "day")} late</span>` : `<span class="tag tag-ok">On time</span>`}</td>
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
