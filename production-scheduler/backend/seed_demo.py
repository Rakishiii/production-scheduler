"""Fill the database with made-up demo orders, dated around today. FOR THE PUBLIC DEMO ONLY.

It deletes every order, event, absence and alert first, so it refuses to run unless DEMO=1.
Run it once after deploying; the demo's WSGI file then calls seed() on the first visit of each day
(README section 8) to undo visitors' changes.
Usage:  DEMO=1 python backend/seed_demo.py
"""

import os
import sys
from datetime import datetime, time, timedelta

from scheduler import PROCESS_NAMES, WORK_WEEKDAYS

# Who records each stage in the demo.
STAGE_WORKERS = {
    "CNC Cutting": ["MO1"], "CNC Edging": ["MO2"], "CNC Routing": ["MO3"],
    "Assembly": ["C1", "C2", "C3", "C4", "C5", "C6"], "Quality Assurance": ["C5", "C6"],
    "Packing": ["NSH1", "NSH2", "NSH3"],
}
# (customer, type, color, quantity, due in days, started working days ago, finished units per stage)
ORDERS = [
    # Packed and done: these fill History (the last one finished a day late).
    ("CUST-101", "Tall Cabinet", "AG-62", 4, -6, 12, [4, 4, 4, 4, 4, 4]),
    ("CUST-102", "Shelves", "AG-70", 6, -3, 10, [6, 6, 6, 6, 6, 6]),
    ("CUST-103", "Hanging Cabinet", "AG-63", 3, -2, 9, [3, 3, 3, 3, 3, 3]),
    # In progress.
    ("CUST-104", "Hanging Cabinet", "AG-62", 8, 2, 6, [8, 8, 6, 3, 1, 0]),   # tight: likely late
    ("CUST-105", "Tall Cabinet", "AG-71", 5, 5, 4, [5, 5, 5, 2, 0, 0]),
    ("CUST-106", "Shelves", "AG-70", 10, 9, 3, [10, 6, 4, 0, 0, 0]),
    ("CUST-107", "Tall Cabinet", "AG-63", 6, 14, 1, [3, 0, 0, 0, 0, 0]),
    ("CUST-108", "Hanging Cabinet", "AG-65", 12, 21, 0, [0, 0, 0, 0, 0, 0]),
    ("CUST-109", "Shelves", "AG-62", 5, 4, 5, [5, 5, 5, 5, 4, 2]),
]
# One order sent by Telegram that the owner has not confirmed yet.
DRAFT = ("CUST-110", "Tall Cabinet", "AG-70", 6, 18)
# (worker, working days from today, reason)
ABSENCES = [("C2", 0, "Sick leave"), ("MO2", 3, "Family event"), ("NSH3", 6, "")]


def working_day(today, offset):
    """The working day `offset` working days from today (negative = before)."""
    day, step = today, (1 if offset >= 0 else -1)
    while day.weekday() not in WORK_WEEKDAYS:
        day += timedelta(days=step)
    for _ in range(abs(offset)):
        day += timedelta(days=step)
        while day.weekday() not in WORK_WEEKDAYS:
            day += timedelta(days=step)
    return day


def seed(conn, now):
    """Replace all orders, events, absences and alerts with the demo set."""
    today = now.date()
    stamp = lambda day, hour: datetime.combine(day, time(hour)).isoformat(timespec="seconds")
    conn.execute("BEGIN IMMEDIATE")
    for table in ("work_events", "attendance", "alerts", "orders"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM sqlite_sequence")

    # Workers already shown as busy: one running job each, and nobody absent today.
    busy = {worker for worker, days, _ in ABSENCES if days == 0}
    for customer, kind, color, quantity, due_days, ago, done in ORDERS:
        start = working_day(today, -ago) if ago else today
        order_id = conn.execute(
            "INSERT INTO orders (customer_name, cabinet_type, color, quantity, completion_date, status, "
            "source, created_at) VALUES (?, ?, ?, ?, ?, 'active', 'form', ?)",
            (customer, kind, color, quantity, (today + timedelta(days=due_days)).isoformat(),
             stamp(working_day(start, -2), 9)),
        ).lastrowid
        for index, (stage, units) in enumerate(zip(PROCESS_NAMES, done)):
            workers = STAGE_WORKERS[stage]
            # Each stage finishes about a day after the one before; never later than yesterday.
            day = working_day(start, min(index, max(ago - 1, 0)))
            day = min(day, working_day(today, -1))
            for part, chunk in enumerate((units - units // 2, units // 2)):
                if chunk:
                    conn.execute(
                        "INSERT INTO work_events (order_id, stage, worker_id, event_type, units, timestamp) "
                        "VALUES (?, ?, ?, 'finish', ?, ?)",
                        (order_id, stage, workers[(order_id + part) % len(workers)], chunk,
                         stamp(day, 10 + 2 * part + index % 2)),
                    )
            # Work already picked up on the next stage shows as running on the shop floor.
            # Dated today 08:00: the owner screen and the station only load today's events.
            following = index + 1
            if units and following < len(PROCESS_NAMES) and done[following] < units and ago:
                stage_next = PROCESS_NAMES[following]
                crew = STAGE_WORKERS[stage_next]
                first = order_id % len(crew)
                free = [w for w in crew[first:] + crew[:first] if w not in busy]
                if free:
                    busy.add(free[0])
                    conn.execute(
                        "INSERT INTO work_events (order_id, stage, worker_id, event_type, units, timestamp) "
                        "VALUES (?, ?, ?, 'start', 0, ?)",
                        (order_id, stage_next, free[0], stamp(today, 8)),
                    )

    customer, kind, color, quantity, due_days = DRAFT
    conn.execute(
        "INSERT INTO orders (customer_name, cabinet_type, color, quantity, completion_date, status, source, "
        "created_at) VALUES (?, ?, ?, ?, ?, 'draft', 'telegram', ?)",
        (customer, kind, color, quantity, (today + timedelta(days=due_days)).isoformat(),
         now.isoformat(timespec="seconds")),
    )
    conn.executemany(
        "INSERT INTO attendance (date, worker_id, reason) VALUES (?, ?, ?)",
        [(working_day(today, days).isoformat(), worker, reason) for worker, days, reason in ABSENCES],
    )
    conn.execute("COMMIT")


if __name__ == "__main__":
    if os.environ.get("DEMO") != "1":
        sys.exit("Refusing to run: this deletes every order. Set DEMO=1, and only on the demo server.")
    from app import app, connect_db
    connection = connect_db(app.config["DB_PATH"])
    seed(connection, datetime.now())
    connection.close()
    print(f"Demo data written to {app.config['DB_PATH']}")
