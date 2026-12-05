"""Production monitoring backend: Flask + SQLite.

People record facts (orders, absences, work events). Everything else is derived here.
"""

import os
import sqlite3
from datetime import date, datetime, time

from flask import Flask, g, jsonify, request
from flask_cors import CORS

import scheduler
from scheduler import PROCESS_NAMES, STAGE_HOURS, STAGE_ROLE

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, "..", "frontend")

app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")
app.config["DB_PATH"] = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "production.db"))
CORS(app)

TOTAL_STAGE_HOURS = sum(STAGE_HOURS.values())
MIN_LEAD_DAYS = 7
MIN_QUANTITY, MAX_QUANTITY = 3, 50

RESOURCE_CATALOG = [
    {"id": "MO1", "role": "Machine Operator"},
    {"id": "MO2", "role": "Machine Operator"},
    {"id": "MO3", "role": "Machine Operator"},
    {"id": "C1", "role": "Carpenter"},
    {"id": "C2", "role": "Carpenter"},
    {"id": "C3", "role": "Carpenter"},
    {"id": "C4", "role": "Carpenter"},
    {"id": "C5", "role": "Carpenter"},
    {"id": "C6", "role": "Carpenter"},
    {"id": "NSH1", "role": "Non-Skilled Helper"},
    {"id": "NSH2", "role": "Non-Skilled Helper"},
    {"id": "NSH3", "role": "Non-Skilled Helper"},
    {"id": "NSH4", "role": "Non-Skilled Helper"},
    {"id": "NSH5", "role": "Non-Skilled Helper"},
    {"id": "NSH6", "role": "Non-Skilled Helper"},
    {"id": "NSH7", "role": "Non-Skilled Helper"},
    {"id": "NSH8", "role": "Non-Skilled Helper"},
]
# Inactive pseudo-worker that owns events created by the JSON migration.
SYSTEM_WORKER = "SYSTEM"

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_name TEXT NOT NULL,
    cabinet_type TEXT NOT NULL,
    color TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    completion_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('draft', 'active', 'rejected')),
    source TEXT NOT NULL DEFAULT 'form',
    created_at TEXT NOT NULL,
    confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS workers (
    id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    display_name TEXT,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    worker_id TEXT NOT NULL REFERENCES workers(id),
    reason TEXT NOT NULL DEFAULT '',
    UNIQUE (date, worker_id)
);
CREATE TABLE IF NOT EXISTS work_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    worker_id TEXT NOT NULL REFERENCES workers(id),
    event_type TEXT NOT NULL CHECK (event_type IN ('start', 'finish')),
    units INTEGER NOT NULL DEFAULT 0 CHECK (units >= 0),
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_order ON work_events(order_id);
CREATE INDEX IF NOT EXISTS idx_events_time ON work_events(timestamp);
"""

_initialized_paths = set()


def connect_db(path):
    """Open a connection; create the schema the first time a path is used."""
    # Autocommit mode: multi-statement writes use explicit BEGIN IMMEDIATE.
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if path not in _initialized_paths:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT OR IGNORE INTO workers (id, role, active) VALUES (?, ?, ?)",
            [(w["id"], w["role"], 1) for w in RESOURCE_CATALOG] + [(SYSTEM_WORKER, "System", 0)],
        )
        _initialized_paths.add(path)
    return conn


def get_db():
    if "db" not in g:
        g.db = connect_db(app.config["DB_PATH"])
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Derived progress
# ---------------------------------------------------------------------------

def stage_totals(conn, order_id):
    """Finished units per stage for one order."""
    rows = conn.execute(
        "SELECT stage, SUM(units) AS units FROM work_events "
        "WHERE order_id = ? AND event_type = 'finish' GROUP BY stage",
        (order_id,),
    )
    return {row["stage"]: row["units"] for row in rows}


def available_units(quantity, done, stage):
    """Units that can still be finished in a stage: what the previous stage released minus what is done."""
    index = PROCESS_NAMES.index(stage)
    upstream = quantity if index == 0 else done.get(PROCESS_NAMES[index - 1], 0)
    return upstream - done.get(stage, 0)


def derive_progress(quantity, done):
    """Return (units per stage, progress %, current stage or None when complete)."""
    units = {stage: min(done.get(stage, 0), quantity) for stage in PROCESS_NAMES}
    worked = sum(STAGE_HOURS[stage] * units[stage] for stage in PROCESS_NAMES)
    progress = round(worked / (TOTAL_STAGE_HOURS * quantity) * 100, 1)
    current = next((stage for stage in PROCESS_NAMES if units[stage] < quantity), None)
    return units, progress, current


def load_orders(conn, statuses=("active",), order_id=None):
    """Orders with every derived field attached."""
    sql = f"SELECT * FROM orders WHERE status IN ({','.join('?' * len(statuses))})"
    params = list(statuses)
    if order_id is not None:
        sql += " AND id = ?"
        params.append(order_id)
    rows = conn.execute(sql + " ORDER BY id", params).fetchall()

    done = {}
    for row in conn.execute(
        "SELECT order_id, stage, SUM(units) AS units FROM work_events "
        "WHERE event_type = 'finish' GROUP BY order_id, stage"
    ):
        done.setdefault(row["order_id"], {})[row["stage"]] = row["units"]
    spans = {
        row["order_id"]: (row["first_ts"], row["last_packing_ts"])
        for row in conn.execute(
            "SELECT order_id, MIN(timestamp) AS first_ts, "
            "MAX(CASE WHEN stage = 'Packing' AND event_type = 'finish' THEN timestamp END) AS last_packing_ts "
            "FROM work_events GROUP BY order_id"
        )
    }

    orders = []
    for row in rows:
        units, progress, current = derive_progress(row["quantity"], done.get(row["id"], {}))
        first_ts, last_packing_ts = spans.get(row["id"], (None, None))
        if row["status"] == "draft":
            status = "Draft"
        elif row["status"] == "rejected":
            status = "Rejected"
        else:
            status = "Completed" if current is None else "In Progress"
        orders.append({
            "id": row["id"],
            "customer_name": row["customer_name"],
            "cabinet_type": row["cabinet_type"],
            "color": row["color"],
            "quantity": row["quantity"],
            "completion_date": row["completion_date"],
            "created_at": row["created_at"],
            "source": row["source"],
            # Derived: first recorded work, or the entry date while nothing has started.
            "start_date": (first_ts or row["created_at"])[:10],
            "started": first_ts is not None,
            "stages": units,
            "progress": progress,
            "current_stage": current,
            "status": status,
            "completed_at": last_packing_ts if current is None else None,
        })
    return orders


# ---------------------------------------------------------------------------
# Facts: work events
# ---------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def parse_whole_number(value, label):
    try:
        return int(str(value).strip())
    except ValueError:
        raise ApiError(f"{label} must be a whole number.", 400) from None


def record_event(conn, order_id, stage, worker_id, event_type, units=0, timestamp=None):
    """Validate and store one start/finish event atomically. Returns the event id."""
    if stage not in STAGE_HOURS:
        raise ApiError("Invalid stage.", 400)
    if event_type not in ("start", "finish"):
        raise ApiError("event_type must be 'start' or 'finish'.", 400)
    order_id = parse_whole_number(order_id, "order_id")
    worker_id = str(worker_id or "").strip().upper()
    if event_type == "finish":
        units = parse_whole_number(units, "Units")
        if units < 1:
            raise ApiError("Units must be at least 1.", 400)
    else:
        units = 0

    # BEGIN IMMEDIATE takes the write lock before the check, so two tablets
    # cannot both pass the "units available" test.
    conn.execute("BEGIN IMMEDIATE")
    try:
        order = conn.execute("SELECT quantity, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise ApiError("Order not found.", 404)
        if order["status"] != "active":
            raise ApiError("Order is not active.")
        worker = conn.execute("SELECT role FROM workers WHERE id = ? AND active = 1", (worker_id,)).fetchone()
        if worker is None:
            raise ApiError("Unknown worker.", 400)
        if worker["role"] != STAGE_ROLE[stage]:
            raise ApiError(f"{stage} is done by a {STAGE_ROLE[stage]}, not a {worker['role']}.", 400)

        available = available_units(order["quantity"], stage_totals(conn, order_id), stage)
        if event_type == "finish" and units > available:
            raise ApiError(f"Only {available} unit(s) of {stage} can be finished now.")
        if event_type == "start" and available <= 0:
            raise ApiError(f"No units are ready for {stage}.")

        cursor = conn.execute(
            "INSERT INTO work_events (order_id, stage, worker_id, event_type, units, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (order_id, stage, worker_id, event_type, units, timestamp or now_iso()),
        )
        conn.execute("COMMIT")
        return cursor.lastrowid
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def delete_event(conn, event_id):
    """Remove a mistaken event, unless a later stage already used its units."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        event = conn.execute("SELECT order_id FROM work_events WHERE id = ?", (event_id,)).fetchone()
        if event is None:
            raise ApiError("Event not found.", 404)
        conn.execute("DELETE FROM work_events WHERE id = ?", (event_id,))
        done = stage_totals(conn, event["order_id"])
        if any(done.get(later, 0) > done.get(earlier, 0)
               for earlier, later in zip(PROCESS_NAMES, PROCESS_NAMES[1:])):
            raise ApiError("A later stage already used these units. Delete that entry first.")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


@app.errorhandler(ApiError)
def handle_api_error(error):
    return jsonify({"error": str(error)}), error.status


# ---------------------------------------------------------------------------
# Facts: orders
# ---------------------------------------------------------------------------

def validate_order_payload(payload, today):
    """Return (clean order fields, None) or (None, error message). Shared by form and drafts."""
    required = ["customer_name", "cabinet_type", "color", "quantity", "completion_date"]
    if not all(str(payload.get(key) or "").strip() for key in required):
        return None, "Missing required fields"
    try:
        quantity = int(str(payload["quantity"]).strip())
    except ValueError:
        return None, "Quantity must be a whole number."
    if not MIN_QUANTITY <= quantity <= MAX_QUANTITY:
        return None, f"Quantity must be between {MIN_QUANTITY} and {MAX_QUANTITY}"
    try:
        due = date.fromisoformat(str(payload["completion_date"]).strip())
    except ValueError:
        return None, "Invalid date format. Use YYYY-MM-DD."
    if (due - today).days < MIN_LEAD_DAYS:
        return None, f"Completion date must be at least {MIN_LEAD_DAYS} days from today."
    return {
        "customer_name": str(payload["customer_name"]).strip(),
        "cabinet_type": str(payload["cabinet_type"]).strip(),
        "color": str(payload["color"]).strip(),
        "quantity": quantity,
        "completion_date": due.isoformat(),
    }, None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return app.send_static_file("index.html")


@app.route("/station")
def station():
    return app.send_static_file("station.html")


def request_now():
    """Reference time: ?now=ISO datetime, ?date=YYYY-MM-DD (08:00 that day), else the clock."""
    try:
        if request.args.get("now"):
            return datetime.fromisoformat(request.args["now"])
        if request.args.get("date"):
            return datetime.combine(date.fromisoformat(request.args["date"]), time(8))
    except ValueError:
        raise ApiError("Invalid date. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM.", 400) from None
    return datetime.now()


def build_schedule(conn, now):
    """Orders with plan fields merged in, plus the full plan."""
    orders = load_orders(conn)
    open_orders = [o for o in orders if o["status"] == "In Progress"]
    workers = [dict(row) for row in conn.execute("SELECT id, role FROM workers WHERE active = 1 ORDER BY rowid")]
    absences = {(row["worker_id"], row["date"]) for row in conn.execute("SELECT worker_id, date FROM attendance")}
    plan = scheduler.plan(
        [{"id": o["id"], "quantity": o["quantity"], "completion_date": o["completion_date"], "done": o["stages"]}
         for o in open_orders],
        workers, absences, now,
    )
    for order in orders:
        order_plan = plan["orders"].get(order["id"])
        if order_plan is None:  # completed
            order.update(projected_finish=order["completed_at"], at_risk=False, slack_days=None,
                         priority="LOW", schedule={})
        else:
            order.update(projected_finish=order_plan["projected_finish"], at_risk=order_plan["at_risk"],
                         slack_days=order_plan["slack_days"], priority=order_plan["priority"],
                         schedule=order_plan["stages"])
    orders.sort(key=lambda o: (o["completion_date"], o["id"]))
    return orders, plan


@app.route("/orders", methods=["GET"])
def get_orders():
    """Orders with derived progress and plan, sorted by due date, plus drafts waiting for the owner."""
    conn = get_db()
    orders, _plan = build_schedule(conn, request_now())
    return jsonify({"orders": orders, "drafts": load_orders(conn, statuses=("draft",))})


def collect_alerts(orders, plan, drafts, today):
    """Derived alerts, most urgent first. `key` is stable while the condition lasts."""
    alerts = []
    for order in orders:
        if order["status"] != "In Progress":
            continue
        label = f"Order {order['id']} ({order['customer_name']})"
        due = date.fromisoformat(order["completion_date"])
        if order["projected_finish"] is None:
            alerts.append({"key": f"unplanned:{order['id']}", "severity": "high", "kind": "unplanned",
                           "order_id": order["id"],
                           "message": f"{label} cannot be fully planned: no worker is available for some of its stages."})
        elif order["at_risk"]:
            projected = date.fromisoformat(order["projected_finish"][:10])
            if due < today:
                message = f"{label} was due {due.isoformat()} and is not finished. Projected finish {projected.isoformat()}."
            else:
                days = (projected - due).days
                message = f"{label} is projected to finish {projected.isoformat()}, {days} day{'s' if days != 1 else ''} after its due date."
            alerts.append({"key": f"late:{order['id']}", "severity": "high", "kind": "late",
                           "order_id": order["id"], "message": message})
        elif order["priority"] == "MEDIUM":
            alerts.append({"key": f"tight:{order['id']}", "severity": "medium", "kind": "tight",
                           "order_id": order["id"],
                           "message": f"{label} has less than {scheduler.MEDIUM_SLACK_DAYS} days of slack before its due date."})

    waiting = {}
    for item in plan["unassigned"]:
        waiting[item["stage"]] = waiting.get(item["stage"], 0) + item["units"]
    for stage, units in waiting.items():
        alerts.append({"key": f"unassigned:{stage}", "severity": "high", "kind": "unassigned", "order_id": None,
                       "message": f"No {STAGE_ROLE[stage]} is available for {stage}: {units} unit(s) are waiting."})

    absent = [worker_id for worker_id, w in plan["workers"].items() if w["absent"]]
    if absent:
        alerts.append({"key": f"absent:{plan['plan_date']}", "severity": "info", "kind": "absent", "order_id": None,
                       "message": f"Absent on {plan['plan_date']}: {', '.join(absent)}. Their work is planned for others where possible."})
    if drafts:
        alerts.append({"key": "drafts", "severity": "info", "kind": "drafts", "order_id": None,
                       "message": f"{len(drafts)} draft order{'s' if len(drafts) != 1 else ''} waiting for confirmation."})
    rank = {"high": 0, "medium": 1, "info": 2}
    return sorted(alerts, key=lambda a: rank[a["severity"]])


@app.route("/alerts", methods=["GET"])
def get_alerts():
    conn = get_db()
    now = request_now()
    orders, plan = build_schedule(conn, now)
    return jsonify({"alerts": collect_alerts(orders, plan, load_orders(conn, statuses=("draft",)), now.date())})


@app.route("/schedule", methods=["GET"])
def get_schedule():
    """Full plan: per-worker tasks for the plan day, per-order projections, unassigned work."""
    _orders, plan = build_schedule(get_db(), request_now())
    return jsonify(plan)


@app.route("/orders", methods=["POST"])
def create_order():
    clean, error = validate_order_payload(request.get_json(silent=True) or {}, date.today())
    if error:
        return jsonify({"error": error}), 400
    conn = get_db()
    cursor = conn.execute(
        "INSERT INTO orders (customer_name, cabinet_type, color, quantity, completion_date, status, source, created_at) "
        "VALUES (:customer_name, :cabinet_type, :color, :quantity, :completion_date, 'active', 'form', :created_at)",
        {**clean, "created_at": now_iso()},
    )
    return jsonify(load_orders(conn, order_id=cursor.lastrowid)[0]), 201


def draft_or_error(conn, order_id):
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        raise ApiError("Order not found.", 404)
    if row["status"] != "draft":
        raise ApiError("Only draft orders can be confirmed or rejected.")
    return row


@app.route("/orders/<int:order_id>/confirm", methods=["POST"])
def confirm_draft(order_id):
    """Owner confirms a draft, optionally with corrected fields; it is validated like the order form."""
    conn = get_db()
    row = draft_or_error(conn, order_id)
    clean, error = validate_order_payload({**dict(row), **(request.get_json(silent=True) or {})}, date.today())
    if error:
        return jsonify({"error": error}), 400
    conn.execute(
        "UPDATE orders SET customer_name = :customer_name, cabinet_type = :cabinet_type, color = :color, "
        "quantity = :quantity, completion_date = :completion_date, status = 'active', confirmed_at = :now "
        "WHERE id = :id AND status = 'draft'",
        {**clean, "now": now_iso(), "id": order_id},
    )
    return jsonify(load_orders(conn, order_id=order_id)[0])


@app.route("/orders/<int:order_id>/reject", methods=["POST"])
def reject_draft(order_id):
    conn = get_db()
    draft_or_error(conn, order_id)
    conn.execute("UPDATE orders SET status = 'rejected' WHERE id = ? AND status = 'draft'", (order_id,))
    return jsonify({"success": True})


@app.route("/orders/<int:order_id>", methods=["DELETE"])
def delete_order(order_id):
    deleted = get_db().execute("DELETE FROM orders WHERE id = ?", (order_id,)).rowcount
    if not deleted:
        return jsonify({"error": "Order not found."}), 404
    return jsonify({"success": True})


@app.route("/events", methods=["POST"])
def create_event():
    payload = request.get_json(silent=True) or {}
    conn = get_db()
    event_id = record_event(
        conn,
        payload.get("order_id"),
        payload.get("stage"),
        payload.get("worker_id"),
        payload.get("event_type"),
        payload.get("units", 0),
    )
    order = load_orders(conn, order_id=int(payload["order_id"]))[0]
    return jsonify({"event_id": event_id, "order": order}), 201


@app.route("/events", methods=["GET"])
def list_events():
    """Recent events, optionally filtered by order, worker and/or day (YYYY-MM-DD)."""
    sql, params = "SELECT * FROM work_events WHERE 1 = 1", []
    for field in ("order_id", "worker_id"):
        if request.args.get(field):
            sql += f" AND {field} = ?"
            params.append(request.args[field])
    if request.args.get("date"):
        sql += " AND timestamp LIKE ?"
        params.append(request.args["date"] + "%")
    rows = get_db().execute(sql + " ORDER BY id DESC LIMIT 500", params)
    return jsonify({"events": [dict(row) for row in rows]})


@app.route("/events/<int:event_id>", methods=["DELETE"])
def remove_event(event_id):
    delete_event(get_db(), event_id)
    return jsonify({"success": True})


@app.route("/workers", methods=["GET"])
def list_workers():
    rows = get_db().execute("SELECT id, role, display_name FROM workers WHERE active = 1 ORDER BY rowid")
    return jsonify({"workers": [dict(row) for row in rows]})


@app.route("/attendance", methods=["GET"])
def get_attendance():
    """Absence records and available resources."""
    conn = get_db()
    records = conn.execute(
        "SELECT a.id, a.date, a.worker_id AS resource, w.role, a.reason "
        "FROM attendance a JOIN workers w ON w.id = a.worker_id ORDER BY a.date, a.worker_id"
    )
    resources = conn.execute("SELECT id, role FROM workers WHERE active = 1 ORDER BY rowid")
    return jsonify({
        "attendance": [dict(row) for row in records],
        "resources": [dict(row) for row in resources],
    })


@app.route("/attendance", methods=["POST"])
def create_attendance():
    """Mark a worker absent for a specific day."""
    payload = request.get_json(silent=True) or {}
    date_str = str(payload.get("date", "")).strip()
    resource = str(payload.get("resource", "")).strip().upper()
    reason = str(payload.get("reason", "")).strip()

    if not date_str or not resource:
        return jsonify({"error": "Both date and resource are required."}), 400
    try:
        date.fromisoformat(date_str)
    except ValueError:
        return jsonify({"error": "Invalid date format. Use YYYY-MM-DD."}), 400

    conn = get_db()
    worker = conn.execute("SELECT role FROM workers WHERE id = ? AND active = 1", (resource,)).fetchone()
    if worker is None:
        return jsonify({"error": "Invalid resource ID."}), 400
    try:
        cursor = conn.execute(
            "INSERT INTO attendance (date, worker_id, reason) VALUES (?, ?, ?)", (date_str, resource, reason)
        )
    except sqlite3.IntegrityError:
        return jsonify({"error": "This resource is already marked absent on that date."}), 409
    return jsonify({
        "id": cursor.lastrowid, "date": date_str, "resource": resource, "role": worker["role"], "reason": reason,
    }), 201


@app.route("/attendance/<int:record_id>", methods=["DELETE"])
def delete_attendance(record_id):
    deleted = get_db().execute("DELETE FROM attendance WHERE id = ?", (record_id,)).rowcount
    if not deleted:
        return jsonify({"error": "Attendance record not found."}), 404
    return jsonify({"success": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
