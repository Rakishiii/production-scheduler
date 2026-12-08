"""The demo seed gives a consistent shop, and running it again resets it."""

from datetime import datetime

import app as app_module
from app import connect_db, load_orders
from scheduler import PROCESS_NAMES, STAGE_ROLE
from seed_demo import seed


def test_seed_is_consistent_and_resets(tmp_path):
    conn = connect_db(str(tmp_path / "demo.db"))
    for now in (datetime(2026, 12, 8, 10, 0), datetime(2026, 12, 13, 9, 0)):  # a Tuesday and a Sunday
        conn.execute("INSERT INTO orders (customer_name, cabinet_type, color, quantity, completion_date, "
                     "created_at) VALUES ('VISITOR', 'Shelves', 'X', 3, '2099-01-01', '2026-01-01')")
        seed(conn, now)

        orders = load_orders(conn, statuses=("active", "draft"))
        assert "VISITOR" not in [o["customer_name"] for o in orders]
        assert sum(o["status"] == "Completed" for o in orders) == 3
        assert sum(o["status"] == "Draft" for o in orders) == 1
        for order in orders:  # no stage has more finished units than the stage before it
            counts = [order["stages"][s] for s in PROCESS_NAMES]
            assert counts == sorted(counts, reverse=True)
        roles = dict(conn.execute("SELECT id, role FROM workers"))
        for stage, worker, ts in conn.execute("SELECT stage, worker_id, timestamp FROM work_events"):
            assert roles[worker] == STAGE_ROLE[stage]
            assert ts < now.isoformat()
        # Some workers show as working today (the screens only load today's events), each on one job only.
        starts = conn.execute("SELECT worker_id, timestamp FROM work_events WHERE event_type = 'start'").fetchall()
        assert starts and all(ts.startswith(now.date().isoformat()) for _, ts in starts)
        assert len({worker for worker, _ in starts}) == len(starts)


def test_demo_pages_load(tmp_path):
    app_module.app.config["DB_PATH"] = str(tmp_path / "demo.db")
    conn = connect_db(app_module.app.config["DB_PATH"])
    seed(conn, datetime(2026, 12, 8, 10, 0))
    client = app_module.app.test_client()
    for url in ("/orders", "/schedule?now=2026-12-08T10:00", "/alerts?now=2026-12-08T10:00", "/attendance"):
        assert client.get(url).status_code == 200, url
