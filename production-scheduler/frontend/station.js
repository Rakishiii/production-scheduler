// Work station (tablet) page: pick a worker, see today's planned tasks, record start / finished units.
// The selected worker lives in the URL hash (#C2) so each tablet can be bookmarked to one person.

const REFRESH_MS = 60_000;

const state = { workers: [], plan: null, orders: new Map(), events: [], amounts: new Map(), busy: false };

const $ = (id) => document.getElementById(id);
const key = (orderId, stage) => `${orderId}|${stage}`;
const currentWorkerId = () => decodeURIComponent(location.hash.slice(1));

async function load() {
  const workerId = currentWorkerId();
  const today = localDateKey();
  const [workers, plan, orders, events] = await Promise.all([
    api("/workers"),
    api("/schedule"),
    api("/orders"),
    workerId ? api(`/events?worker_id=${encodeURIComponent(workerId)}&date=${today}`) : { events: [] },
  ]);
  state.workers = workers.workers;
  state.plan = plan;
  state.orders = new Map(orders.orders.filter((o) => o.status === "In Progress").map((o) => [o.id, o]));
  state.events = events.events;
  render();
}

function render() {
  const worker = state.workers.find((w) => w.id === currentWorkerId());
  $("picker").hidden = Boolean(worker);
  $("workerView").hidden = !worker;
  $("switchWorker").hidden = !worker;
  if (worker) renderWorker(worker);
  else renderPicker();
}

function renderPicker() {
  const byRole = new Map();  // not Map.groupBy: older shop tablets lack it
  for (const w of state.workers) byRole.set(w.role, [...(byRole.get(w.role) || []), w]);
  $("roleGroups").innerHTML = [...byRole].map(([role, workers]) => `
    <div class="role-group">
      <h2>${escapeHtml(ROLE_PLURAL[role] || role)}</h2>
      <div class="names">
        ${workers.map((w) => {
          const planned = state.plan.workers[w.id];
          const absent = planned?.absent;
          const count = planned?.tasks.length || 0;
          const note = absent ? "Absent today" : count ? `${count} task${count > 1 ? "s" : ""} planned` : "Nothing planned";
          return `<button type="button" class="name-btn${absent ? " absent" : ""}" data-worker="${escapeHtml(w.id)}">
            <strong>${escapeHtml(workerName(w))}</strong><small>${note}</small></button>`;
        }).join("")}
      </div>
    </div>`).join("");
}

function renderWorker(worker) {
  const planned = state.plan.workers[worker.id] || { absent: false, tasks: [] };
  $("workerName").textContent = workerName(worker);
  $("workerRole").textContent = worker.role;
  const planDay = state.plan.plan_date;
  $("tasksTitle").textContent = planDay === localDateKey() ? "Today's tasks" : `Tasks for ${longDate(planDay)}`;
  $("absentNotice").hidden = !planned.absent;

  // Merge planned slices of the same order and stage into one card.
  const plannedCards = new Map();
  for (const task of planned.tasks) {
    if (!state.orders.has(task.order_id)) continue;
    const k = key(task.order_id, task.stage);
    const card = plannedCards.get(k);
    if (card) {
      card.units += task.units;
      card.end = task.end;
    } else {
      plannedCards.set(k, { ...task });
    }
  }
  $("plannedTasks").innerHTML = plannedCards.size
    ? [...plannedCards.values()].map((t) => taskCard(state.orders.get(t.order_id), t.stage, t)).join("")
    : `<p class="empty">${planned.absent ? "No tasks while you are absent." : "Nothing is planned for you right now. Check other ready work below, or ask the office."}</p>`;

  const others = [];
  for (const order of state.orders.values()) {
    for (const stage of STAGES) {
      if (STAGE_ROLE[stage] === worker.role && !plannedCards.has(key(order.id, stage)) && readyUnits(order, stage) > 0) {
        others.push(taskCard(order, stage, null));
      }
    }
  }
  $("otherCount").textContent = others.length ? `${others.length} available` : "none available";
  $("otherTasks").innerHTML = others.join("") || `<p class="empty">No other work is ready for your role.</p>`;

  renderEntries();
}

function lastEvent(orderId, stage) {
  return state.events.find((e) => e.order_id === orderId && e.stage === stage);  // events arrive newest first
}

function taskCard(order, stage, planned) {
  const k = key(order.id, stage);
  const ready = readyUnits(order, stage);
  const amount = Math.min(Math.max(state.amounts.get(k) || 1, 1), Math.max(ready, 1));
  state.amounts.set(k, amount);
  const last = lastEvent(order.id, stage);
  const running = last?.event_type === "start";
  const due = order.at_risk ? `<span class="tag tag-late">Due ${escapeHtml(order.completion_date)}, behind plan</span>`
                            : `<span>Due ${escapeHtml(order.completion_date)}</span>`;
  return `
    <article class="task${running ? "" : " idle"}" data-order="${order.id}" data-stage="${escapeHtml(stage)}">
      <div class="task-top">
        <div class="task-order">
          <h3>Order ${order.id}</h3>
          <span>${escapeHtml(order.customer_name)}</span>
          <span>${escapeHtml(order.cabinet_type)}</span>
          <span>${colorLabel(order.color)}</span>
        </div>
        <div class="task-stage">${escapeHtml(stage)}</div>
      </div>
      <div class="task-meta">
        ${planned ? `<span>Planned ${planTime(planned.start, state.plan.plan_date)} to ${planTime(planned.end, state.plan.plan_date)}, ${planned.units} unit${planned.units > 1 ? "s" : ""}</span>` : `<span>Not in your plan</span>`}
        ${due}
        ${running ? `<span class="running">Working since ${clockTime(last.timestamp)}</span>` : ""}
      </div>
      <div class="task-track">
        ${unitTrack(order, stage)}
        <p>${order.stages[stage] || 0} of ${order.quantity} done, <strong>${ready} ready</strong></p>
      </div>
      <div class="task-actions">
        <button type="button" class="btn" data-action="start" ${ready > 0 && !running ? "" : "disabled"}>${running ? "Started" : "Start"}</button>
        <span class="spacer"></span>
        <div class="stepper" role="group" aria-label="Units finished">
          <button type="button" data-action="less" aria-label="One less" ${amount <= 1 ? "disabled" : ""}>&minus;</button>
          <output aria-live="polite">${amount}</output>
          <button type="button" data-action="more" aria-label="One more" ${amount >= ready ? "disabled" : ""}>+</button>
        </div>
        <button type="button" class="btn btn-primary" data-action="finish" ${ready > 0 ? "" : "disabled"}>
          Record ${amount} finished
        </button>
      </div>
    </article>`;
}

function renderEntries() {
  $("entries").innerHTML = state.events.length
    ? state.events.map((e) => {
        const what = e.event_type === "start"
          ? `Started ${escapeHtml(e.stage)}, order ${e.order_id}`
          : `Finished ${e.units} &times; ${escapeHtml(e.stage)}, order ${e.order_id}`;
        return `<li><time>${clockTime(e.timestamp)}</time><span>${what}</span>
          <button type="button" class="btn btn-quiet" data-undo="${e.id}">Undo</button></li>`;
      }).join("")
    : `<li><span></span><span class="muted">Nothing recorded yet today.</span><span></span></li>`;
}

async function act(fn, success) {
  if (state.busy) return;
  state.busy = true;
  try {
    await fn();
    showToast(success);
  } catch (error) {
    showToast(error.message, true);
  } finally {
    state.busy = false;
    await load().catch((error) => showToast(error.message, true));
  }
}

function recordEvent(orderId, stage, eventType, units = 0) {
  return api("/events", {
    method: "POST",
    body: JSON.stringify({ order_id: orderId, stage, worker_id: currentWorkerId(), event_type: eventType, units }),
  });
}

document.addEventListener("click", (event) => {
  const pick = event.target.closest("[data-worker]");
  if (pick) {
    location.hash = encodeURIComponent(pick.dataset.worker);
    return;
  }

  const undo = event.target.closest("[data-undo]");
  if (undo) {
    // Two taps: the first arms the button, the second deletes the entry.
    if (!undo.classList.contains("confirm")) {
      undo.classList.add("confirm");
      undo.textContent = "Tap again to undo";
      return;
    }
    act(() => api(`/events/${undo.dataset.undo}`, { method: "DELETE" }), "Entry removed.");
    return;
  }

  const button = event.target.closest("[data-action]");
  const card = button?.closest(".task");
  if (!card) return;
  const orderId = Number(card.dataset.order);
  const stage = card.dataset.stage;
  const k = key(orderId, stage);
  const amount = state.amounts.get(k) || 1;

  switch (button.dataset.action) {
    case "less":
    case "more":
      state.amounts.set(k, amount + (button.dataset.action === "more" ? 1 : -1));
      render();
      break;
    case "start":
      act(() => recordEvent(orderId, stage, "start"), `Started ${stage} on order ${orderId}.`);
      break;
    case "finish":
      act(async () => {
        await recordEvent(orderId, stage, "finish", amount);
        state.amounts.delete(k);
      }, `Recorded ${amount} finished for ${stage}, order ${orderId}.`);
      break;
  }
});

$("switchWorker").addEventListener("click", () => {
  history.pushState(null, "", location.pathname);
  state.amounts.clear();
  load().catch((error) => showToast(error.message, true));
});

window.addEventListener("hashchange", () => {
  state.amounts.clear();
  load().catch((error) => showToast(error.message, true));
});

function tickClock() {
  $("clock").textContent = new Date().toLocaleString(undefined, {
    weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  });
}

tickClock();
setInterval(tickClock, 15_000);
setInterval(() => { if (!state.busy) load().catch(() => {}); }, REFRESH_MS);
load().catch((error) => showToast(error.message, true));
