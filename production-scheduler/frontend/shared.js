// Helpers shared by the station page and (Phase 4) the owner screens.

// Mirror of scheduler.py PROCESS_NAMES / STAGE_ROLE; the backend still validates every event.
const STAGES = ["CNC Cutting", "CNC Edging", "CNC Routing", "Assembly", "Quality Assurance", "Packing"];
const STAGE_ROLE = {
  "CNC Cutting": "Machine Operator",
  "CNC Edging": "Machine Operator",
  "CNC Routing": "Machine Operator",
  "Assembly": "Carpenter",
  "Quality Assurance": "Carpenter",
  "Packing": "Non-Skilled Helper",
};
const ROLE_PLURAL = {
  "Machine Operator": "Machine operators",
  "Carpenter": "Carpenters",
  "Non-Skilled Helper": "Helpers",
};
const LAMINATE = {
  "AG-62": "#473220", "AG-63": "#c5ac80", "AG-65": "#bbcbb7", "AG-66": "#afb0ab",
  "AG-67": "#d8cd9c", "AG-68": "#c9c5bb", "AG-69": "#dacdb4", "AG-70": "#d1d8da",
  "AG-71": "#9ba2a4", "AG-73": "#92856d", "AG-75": "#755e8b", "AG-76": "#5b4032",
  "AG-77": "#9c8064", "AG-78": "#bfc1b5", "AG-79": "#3f4452", "AG-80": "#d3ebf3",
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `Request failed (${response.status}).`);
  return body;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

/** Units a stage can work on now: released by the previous stage, minus already done. */
function readyUnits(order, stage) {
  const i = STAGES.indexOf(stage);
  const upstream = i === 0 ? order.quantity : order.stages[STAGES[i - 1]] || 0;
  return upstream - (order.stages[stage] || 0);
}

/** One cell per unit: done in this stage, ready for it, or still upstream. */
function unitTrack(order, stage) {
  const done = order.stages[stage] || 0;
  const ready = readyUnits(order, stage);
  const cells = Array.from({ length: order.quantity }, (_, i) =>
    `<i class="${i < done ? "done" : i < done + ready ? "ready" : ""}"></i>`).join("");
  const label = `${done} of ${order.quantity} done, ${ready} ready`;
  return `<div class="units" style="--n:${order.quantity}" role="img" aria-label="${label}">${cells}</div>`;
}

function colorLabel(code) {
  const hex = LAMINATE[code];
  return hex ? `<span class="swatch" style="background:${hex}"></span>${escapeHtml(code)}` : escapeHtml(code);
}

function workerName(worker) {
  return worker.display_name || worker.id;
}

/** "2026-03-02T09:30" -> "09:30" */
function clockTime(iso) {
  return iso ? iso.slice(11, 16) : "";
}

/** Time, with a short weekday when it falls on another day than `dayKey`. */
function planTime(iso, dayKey) {
  if (!iso || iso.slice(0, 10) === dayKey) return clockTime(iso);
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return `${new Date(y, m - 1, d).toLocaleDateString(undefined, { weekday: "short" })} ${clockTime(iso)}`;
}

function localDateKey(d = new Date()) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function longDate(key) {
  const [y, m, d] = key.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
}

let toastTimer;
function showToast(message, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.classList.toggle("error", isError);
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, isError ? 6000 : 3500);
}

/** "2026-12-08" -> "Tue 8 Dec" (year added when it is not this year). */
function shortDate(key) {
  if (!key) return "";
  const [y, m, d] = key.slice(0, 10).split("-").map(Number);
  const options = { weekday: "short", day: "numeric", month: "short" };
  if (y !== new Date().getFullYear()) options.year = "numeric";
  return new Date(y, m - 1, d).toLocaleDateString(undefined, options);
}

/** Whole days from date key a to date key b. */
function dayDiff(a, b) {
  const utc = (k) => Date.UTC(...k.slice(0, 10).split("-").map((n, i) => Number(n) - (i === 1 ? 1 : 0)));
  return Math.round((utc(b) - utc(a)) / 86_400_000);
}

function plural(n, word) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}
