"""Production monitoring backend: Flask + SQLite.

People record facts (orders, absences, work events). Everything else is derived here.
"""

import os
import sqlite3
from datetime import date, datetime, timedelta

from flask import Flask, g, jsonify, request
from flask_cors import CORS

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, "..", "frontend")

app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")
app.config["DB_PATH"] = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "production.db"))
CORS(app)

# Standard hours per cabinet for each stage, in process order. Single source for
# progress weighting and scheduling.
STAGE_HOURS = {
    "CNC Cutting": 1.5,
    "CNC Edging": 1.5,
    "CNC Routing": 1.5,
    "Assembly": 4,
    "Quality Assurance": 0.5,
    "Packing": 1,
}
PROCESS_NAMES = list(STAGE_HOURS)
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

class EventError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def parse_whole_number(value, label):
    try:
        return int(str(value).strip())
    except ValueError:
        raise EventError(f"{label} must be a whole number.", 400) from None


def record_event(conn, order_id, stage, worker_id, event_type, units=0, timestamp=None):
    """Validate and store one start/finish event atomically. Returns the event id."""
    if stage not in STAGE_HOURS:
        raise EventError("Invalid stage.", 400)
    if event_type not in ("start", "finish"):
        raise EventError("event_type must be 'start' or 'finish'.", 400)
    order_id = parse_whole_number(order_id, "order_id")
    worker_id = str(worker_id or "").strip().upper()
    if event_type == "finish":
        units = parse_whole_number(units, "Units")
        if units < 1:
            raise EventError("Units must be at least 1.", 400)
    else:
        units = 0

    # BEGIN IMMEDIATE takes the write lock before the check, so two tablets
    # cannot both pass the "units available" test.
    conn.execute("BEGIN IMMEDIATE")
    try:
        order = conn.execute("SELECT quantity, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise EventError("Order not found.", 404)
        if order["status"] != "active":
            raise EventError("Order is not active.")
        if not conn.execute("SELECT 1 FROM workers WHERE id = ? AND active = 1", (worker_id,)).fetchone():
            raise EventError("Unknown worker.", 400)

        available = available_units(order["quantity"], stage_totals(conn, order_id), stage)
        if event_type == "finish" and units > available:
            raise EventError(f"Only {available} unit(s) of {stage} can be finished now.")
        if event_type == "start" and available <= 0:
            raise EventError(f"No units are ready for {stage}.")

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
            raise EventError("Event not found.", 404)
        conn.execute("DELETE FROM work_events WHERE id = ?", (event_id,))
        done = stage_totals(conn, event["order_id"])
        if any(done.get(later, 0) > done.get(earlier, 0)
               for earlier, later in zip(PROCESS_NAMES, PROCESS_NAMES[1:])):
            raise EventError("A later stage already used these units. Delete that entry first.")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


@app.errorhandler(EventError)
def handle_event_error(error):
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
# Legacy scheduler (replaced in phase 2)
# ---------------------------------------------------------------------------

def build_absence_index(attendance_records):
    """Build date -> set(resource_id) index for absent resources."""
    absence = {}
    for record in attendance_records or []:
        date_str = str(record.get("date", "")).strip()
        resource = str(record.get("resource", "")).strip().upper()
        if not date_str or not resource:
            continue
        absence.setdefault(date_str, set()).add(resource)
    return absence


def is_absent_on(absence_index, resource_id, on_date):
    """Check if a resource is absent on the given date."""
    date_key = on_date.strftime("%Y-%m-%d")
    return resource_id in absence_index.get(date_key, set())


def next_available_day(resource_id, start_date, absence_index):
    """Move forward until a non-absence day for this resource."""
    day = start_date
    while is_absent_on(absence_index, resource_id, day):
        day = day + timedelta(days=1)
    return day


def has_absence_during_stage(resource_id, start_date, days_needed, absence_index):
    """Check whether resource is absent on any day in the stage window."""
    span = max(1, int(days_needed))
    for offset in range(span):
        day = start_date + timedelta(days=offset)
        if is_absent_on(absence_index, resource_id, day):
            return True
    return False


def apply_priority_settings(order, today):
    """Update priority and machine allocation based on due date and completion state."""
    end = datetime.strptime(order["completion_date"], "%Y-%m-%d").date()
    if order["status"] == "Completed":
        order["priority"] = "LOW"
        order["machines"] = 0
        return

    days_remaining = (end - today).days
    if days_remaining <= 7:
        order["priority"] = "HIGH"
        order["machines"] = 6
    elif days_remaining <= 21:
        order["priority"] = "MEDIUM"
        order["machines"] = 3
    else:
        order["priority"] = "LOW"
        order["machines"] = 1


def calculate_machine_schedule(orders, attendance_records=None):
    """Calculate resource allocation (workers and machines) for each order."""
    absence_index = build_absence_index(attendance_records or [])

    # Resource pools initialized as available today.
    machines = {
        "MO1": {"name": "MO1 CNC Cutting", "process": "CNC Cutting", "available_until": datetime.now().date()},
        "MO2": {"name": "MO2 CNC Edging", "process": "CNC Edging", "available_until": datetime.now().date()},
        "MO3": {"name": "MO3 CNC Routing", "process": "CNC Routing", "available_until": datetime.now().date()}
    }

    workers = {
        # Dedicated machine operators.
        "MO1": {"name": "MO1", "type": "MO1 Operator", "available_until": datetime.now().date()},
        "MO2": {"name": "MO2", "type": "MO2 Operator", "available_until": datetime.now().date()},
        "MO3": {"name": "MO3", "type": "MO3 Operator", "available_until": datetime.now().date()},
        # Carpenters.
        "C1": {"name": "C1", "type": "Carpenter", "available_until": datetime.now().date()},
        "C2": {"name": "C2", "type": "Carpenter", "available_until": datetime.now().date()},
        "C3": {"name": "C3", "type": "Carpenter", "available_until": datetime.now().date()},
        "C4": {"name": "C4", "type": "Carpenter", "available_until": datetime.now().date()},
        "C5": {"name": "C5", "type": "Carpenter", "available_until": datetime.now().date()},
        "C6": {"name": "C6", "type": "Carpenter", "available_until": datetime.now().date()},
        # Non-skilled helpers.
        "NSH1": {"name": "NSH1", "type": "Helper", "available_until": datetime.now().date()},
        "NSH2": {"name": "NSH2", "type": "Helper", "available_until": datetime.now().date()},
        "NSH3": {"name": "NSH3", "type": "Helper", "available_until": datetime.now().date()},
        "NSH4": {"name": "NSH4", "type": "Helper", "available_until": datetime.now().date()},
        "NSH5": {"name": "NSH5", "type": "Helper", "available_until": datetime.now().date()},
        "NSH6": {"name": "NSH6", "type": "Helper", "available_until": datetime.now().date()},
        "NSH7": {"name": "NSH7", "type": "Helper", "available_until": datetime.now().date()},
        "NSH8": {"name": "NSH8", "type": "Helper", "available_until": datetime.now().date()},
    }

    # Process template: machine binding, labor type, and per-cabinet hours.
    processes = [
        {"name": "CNC Cutting", "machine": "MO1", "worker_type": "MO1 Operator"},
        {"name": "CNC Edging", "machine": "MO2", "worker_type": "MO2 Operator"},
        {"name": "CNC Routing", "machine": "MO3", "worker_type": "MO3 Operator"},
        {"name": "Assembly", "machine": None, "worker_type": "Carpenter"},
        {"name": "Quality Assurance", "machine": None, "worker_type": "Carpenter"},
        {"name": "Packing", "machine": None, "worker_type": "Helper"}
    ]

    work_hours_per_day = 7

    # Dispatch rule: priority first, then earliest due date.
    sorted_orders = sorted(orders, key=lambda x: (
        {"HIGH": 0, "MEDIUM": 1, "LOW": 2}.get(x.get("priority", "LOW"), 2),
        x.get("completion_date", "")
    ))

    schedule = {}
    assignments = []

    def find_worker_start(worker_id, earliest_start, machine_id, days_needed):
        """Return the earliest valid start for a worker, honoring machine lock and absences."""
        worker = workers[worker_id]
        candidate_start = max(earliest_start, worker["available_until"])
        if machine_id:
            machine = machines[machine_id]
            candidate_start = max(candidate_start, machine["available_until"])
        candidate_start = next_available_day(worker_id, candidate_start, absence_index)
        while has_absence_during_stage(worker_id, candidate_start, days_needed, absence_index):
            candidate_start = next_available_day(
                worker_id,
                candidate_start + timedelta(days=1),
                absence_index
            )
        return candidate_start

    for order in sorted_orders:
        order_id = order["id"]
        order_name = f"O-{order_id}"
        quantity = order.get("quantity", 1)
        order_start = datetime.strptime(order["start_date"], "%Y-%m-%d").date()

        order_schedule = {}

        # Enforce fixed process sequence for each order.
        for process in processes:
            process_name = process["name"]
            machine_id = process["machine"]
            worker_type = process["worker_type"]
            hours_needed = STAGE_HOURS[process_name] * quantity
            days_needed = max(1, int(hours_needed / work_hours_per_day))

            available_workers = []
            if process_name == "Assembly":
                # Assembly needs a team: 2 carpenters + 1 helper (duration unchanged).
                role_requirements = [("Carpenter", 2), ("Helper", 1)]
                selected_workers = []
                team_start = order_start

                for role_name, required_count in role_requirements:
                    role_candidates = []
                    for worker_id, worker in workers.items():
                        if worker["type"] != role_name or worker_id in selected_workers:
                            continue
                        candidate_start = find_worker_start(worker_id, order_start, None, days_needed)
                        role_candidates.append((candidate_start, worker_id))

                    role_candidates.sort(key=lambda item: (item[0], item[1]))
                    chosen = role_candidates[:required_count]
                    if len(chosen) < required_count:
                        selected_workers = []
                        break

                    selected_workers.extend(worker_id for _, worker_id in chosen)
                    latest_role_start = max(start_date for start_date, _ in chosen)
                    if latest_role_start > team_start:
                        team_start = latest_role_start

                if not selected_workers:
                    continue

                # Align the team start so every selected worker is available for the full stage span.
                while True:
                    adjusted = False
                    for worker_id in selected_workers:
                        candidate_start = find_worker_start(worker_id, team_start, None, days_needed)
                        if candidate_start > team_start:
                            team_start = candidate_start
                            adjusted = True
                    if not adjusted:
                        break

                available_workers = selected_workers
                start_date = team_start
            else:
                # Select the earliest-available worker for the required role.
                available_worker = None
                best_start_date = None
                for worker_id, worker in workers.items():
                    if worker["type"] == worker_type:
                        if machine_id and worker_id != machine_id:
                            continue

                        candidate_start = find_worker_start(worker_id, order_start, machine_id, days_needed)
                        if best_start_date is None or candidate_start < best_start_date:
                            best_start_date = candidate_start
                            available_worker = worker_id

                if available_worker is None:
                    continue

                available_workers = [available_worker]
                start_date = best_start_date

            end_date = start_date + timedelta(days=days_needed)

            # Store stage dates for schedule visualization.
            order_schedule[process_name] = {
                "start": start_date.strftime("%Y-%m-%d"),
                "end": end_date.strftime("%Y-%m-%d"),
                "days": days_needed,
                "worker": ", ".join(available_workers),
                "machine": machine_id if machine_id else "N/A"
            }

            # Store flattened rows for frontend assignment table.
            assignments.append({
                "order": order_name,
                "process": process_name,
                "worker": ", ".join(available_workers),
                "machine": machine_id if machine_id else "N/A"
            })

            # Reserve resources until this stage completes.
            for worker_id in available_workers:
                workers[worker_id]["available_until"] = end_date
            if machine_id:
                machines[machine_id]["available_until"] = end_date

        schedule[str(order_id)] = order_schedule

    return {"schedule": schedule, "assignments": assignments}


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return app.send_static_file("index.html")


@app.route("/orders", methods=["GET"])
def get_orders():
    """Active and completed orders with derived progress, sorted by due date."""
    date_override = request.args.get("date")
    if date_override:
        try:
            today = date.fromisoformat(date_override)
        except ValueError:
            return jsonify({"error": "Invalid date override format. Use YYYY-MM-DD."}), 400
    else:
        today = date.today()

    conn = get_db()
    orders = load_orders(conn)
    for order in orders:
        apply_priority_settings(order, today)
    orders.sort(key=lambda o: o["completion_date"])

    attendance = [dict(row) for row in conn.execute("SELECT date, worker_id AS resource FROM attendance")]
    result = calculate_machine_schedule([o for o in orders if o["status"] != "Completed"], attendance)
    return jsonify({
        "orders": orders,
        "machine_schedule": result["schedule"],
        "assignments": result["assignments"],
    })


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
    """Recent events, optionally filtered by order and/or day (YYYY-MM-DD)."""
    sql, params = "SELECT * FROM work_events WHERE 1 = 1", []
    if request.args.get("order_id"):
        sql += " AND order_id = ?"
        params.append(request.args["order_id"])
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
