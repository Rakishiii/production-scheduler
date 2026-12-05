"""One-time migration: orders.json + attendance.json -> SQLite.

Typed progress from the old system becomes synthetic 'finish' events owned by the
SYSTEM worker, so derived progress matches what was on screen before.

Usage: python backend/migrate_json.py [orders.json] [attendance.json]
"""

import json
import os
import sys

from app import BASE_DIR, PROCESS_NAMES, SYSTEM_WORKER, app, connect_db


def legacy_stage_units(order):
    """Finished units per stage implied by an old order's typed state."""
    qty = int(order.get("quantity") or 0)
    if str(order.get("status", "")).lower() == "completed" or float(order.get("progress") or 0) >= 100:
        return {stage: qty for stage in PROCESS_NAMES}

    overrides = order.get("process_status_overrides") or {}
    if overrides:
        portion = {"Completed": qty, "Ongoing": qty // 2}
        units = {stage: portion.get(str(overrides.get(stage, "")).title(), 0) for stage in PROCESS_NAMES}
    else:
        done = set(order.get("completed_processes") or [])
        units = {stage: qty if stage in done else 0 for stage in PROCESS_NAMES}
        active = next((stage for stage in PROCESS_NAMES if stage not in done), None)
        if active:
            units[active] = int(qty * float(order.get("active_process_progress") or 0) / 100)

    # A stage can never be ahead of the one before it.
    previous = qty
    for stage in PROCESS_NAMES:
        units[stage] = min(units[stage], previous)
        previous = units[stage]
    return units


def migrate(conn, orders, attendance):
    if conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]:
        raise SystemExit("Database already has orders; migration skipped.")
    conn.execute("BEGIN IMMEDIATE")
    try:
        for order in orders:
            timestamp = f"{order['start_date']}T08:00:00"
            conn.execute(
                "INSERT INTO orders (id, customer_name, cabinet_type, color, quantity, completion_date, "
                "status, source, created_at) VALUES (?, ?, ?, ?, ?, ?, 'active', 'migration', ?)",
                (order["id"], order["customer_name"], order["cabinet_type"], order["color"],
                 int(order["quantity"]), order["completion_date"], timestamp),
            )
            for stage, units in legacy_stage_units(order).items():
                if units:
                    conn.execute(
                        "INSERT INTO work_events (order_id, stage, worker_id, event_type, units, timestamp) "
                        "VALUES (?, ?, ?, 'finish', ?, ?)",
                        (order["id"], stage, SYSTEM_WORKER, units, timestamp),
                    )
        for record in attendance:
            conn.execute(
                "INSERT OR IGNORE INTO attendance (date, worker_id, reason) VALUES (?, ?, ?)",
                (record["date"], str(record["resource"]).upper(), record.get("reason", "")),
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def read_json(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


if __name__ == "__main__":
    orders_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(BASE_DIR, "orders.json")
    attendance_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(BASE_DIR, "attendance.json")
    orders, attendance = read_json(orders_path), read_json(attendance_path)
    conn = connect_db(app.config["DB_PATH"])
    migrate(conn, orders, attendance)
    print(f"Migrated {len(orders)} orders and {len(attendance)} absences into {app.config['DB_PATH']}")
