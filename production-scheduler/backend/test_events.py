"""Phase 1 tests: SQLite storage, work events, derived progress, JSON migration."""

import threading
from datetime import date

import pytest

import app as app_module
from app import ApiError, PROCESS_NAMES, connect_db, load_orders, record_event, validate_order_payload
from migrate_json import legacy_stage_units, migrate

TODAY = date(2026, 3, 2)


@pytest.fixture
def db_path(tmp_path):
    path = str(tmp_path / "test.db")
    app_module.app.config["DB_PATH"] = path
    return path


@pytest.fixture
def conn(db_path):
    connection = connect_db(db_path)
    yield connection
    connection.close()


@pytest.fixture
def client(db_path):
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def add_order(conn, quantity=5, status="active"):
    return conn.execute(
        "INSERT INTO orders (customer_name, cabinet_type, color, quantity, completion_date, status, created_at) "
        "VALUES ('CUST-001', 'Tall Cabinet', 'AG-62', ?, '2026-04-01', ?, '2026-03-02T08:00:00')",
        (quantity, status),
    ).lastrowid


STAGE_WORKER = {"CNC Cutting": "MO1", "CNC Edging": "MO2", "CNC Routing": "MO3",
                "Assembly": "C1", "Quality Assurance": "C2", "Packing": "NSH1"}


def finish(conn, order_id, stage, units, worker=None):
    worker = worker or STAGE_WORKER.get(stage, "C1")
    return record_event(conn, order_id, stage, worker, "finish", units, "2026-03-02T10:00:00")


# --- order validation -------------------------------------------------------

@pytest.mark.parametrize("payload, error", [
    ({"customer_name": "A", "cabinet_type": "Shelves", "color": "W", "quantity": 2,
      "completion_date": "2026-04-01"}, "Quantity must be between 3 and 50"),
    ({"customer_name": "A", "cabinet_type": "Shelves", "color": "W", "quantity": 51,
      "completion_date": "2026-04-01"}, "Quantity must be between 3 and 50"),
    ({"customer_name": "A", "cabinet_type": "Shelves", "color": "W", "quantity": 5,
      "completion_date": "2026-03-08"}, "Completion date must be at least 7 days from today."),
    ({"customer_name": "A", "cabinet_type": "Shelves", "color": "W", "quantity": "5.5",
      "completion_date": "2026-04-01"}, "Quantity must be a whole number."),
    ({"customer_name": "", "cabinet_type": "Shelves", "color": "W", "quantity": 5,
      "completion_date": "2026-04-01"}, "Missing required fields"),
    ({"customer_name": "A", "cabinet_type": "Shelves", "color": "W", "quantity": 5,
      "completion_date": "01/04/2026"}, "Invalid date format. Use YYYY-MM-DD."),
])
def test_order_validation_rejects(payload, error):
    assert validate_order_payload(payload, TODAY) == (None, error)


def test_order_validation_accepts_exactly_seven_days():
    clean, error = validate_order_payload(
        {"customer_name": " A ", "cabinet_type": "Shelves", "color": "W", "quantity": "5",
         "completion_date": "2026-03-09"}, TODAY)
    assert error is None
    assert clean["quantity"] == 5 and clean["customer_name"] == "A"


# --- derived progress -------------------------------------------------------

def test_new_order_has_zero_progress(conn):
    order_id = add_order(conn)
    order = load_orders(conn, order_id=order_id)[0]
    assert order["progress"] == 0
    assert order["current_stage"] == "CNC Cutting"
    assert order["status"] == "In Progress"
    assert order["started"] is False


def test_progress_is_weighted_by_stage_hours(conn):
    order_id = add_order(conn, quantity=5)
    finish(conn, order_id, "CNC Cutting", 5)          # 1.5h * 5 of 10h * 5 = 15%
    finish(conn, order_id, "CNC Edging", 2)           # + 1.5h * 2 / 50h = 6%
    order = load_orders(conn, order_id=order_id)[0]
    assert order["progress"] == 21.0
    assert order["stages"]["CNC Cutting"] == 5
    assert order["stages"]["CNC Edging"] == 2
    assert order["current_stage"] == "CNC Edging"
    assert order["start_date"] == "2026-03-02"


def test_finish_events_accumulate(conn):
    order_id = add_order(conn, quantity=5)
    finish(conn, order_id, "CNC Cutting", 2)
    finish(conn, order_id, "CNC Cutting", 3)
    assert load_orders(conn, order_id=order_id)[0]["stages"]["CNC Cutting"] == 5


def test_completed_when_packing_reaches_quantity(conn):
    order_id = add_order(conn, quantity=3)
    for stage in PROCESS_NAMES[:-1]:
        finish(conn, order_id, stage, 3)
    finish(conn, order_id, "Packing", 2)
    assert load_orders(conn, order_id=order_id)[0]["status"] == "In Progress"
    finish(conn, order_id, "Packing", 1)
    order = load_orders(conn, order_id=order_id)[0]
    assert order["status"] == "Completed"
    assert order["progress"] == 100
    assert order["current_stage"] is None
    assert order["completed_at"] == "2026-03-02T10:00:00"


# --- event validation -------------------------------------------------------

def test_stage_cannot_exceed_previous_stage(conn):
    order_id = add_order(conn, quantity=5)
    finish(conn, order_id, "CNC Cutting", 2)
    with pytest.raises(ApiError, match="Only 2 unit"):
        finish(conn, order_id, "CNC Edging", 3)
    with pytest.raises(ApiError, match="Only 0 unit"):
        finish(conn, order_id, "Assembly", 1)


def test_first_stage_cannot_exceed_quantity(conn):
    order_id = add_order(conn, quantity=5)
    finish(conn, order_id, "CNC Cutting", 4)
    with pytest.raises(ApiError, match="Only 1 unit"):
        finish(conn, order_id, "CNC Cutting", 2)


@pytest.mark.parametrize("units", [0, -1, "abc", "1.5"])
def test_finish_requires_positive_whole_units(conn, units):
    order_id = add_order(conn)
    with pytest.raises(ApiError) as exc:
        finish(conn, order_id, "CNC Cutting", units)
    assert exc.value.status == 400


def test_start_needs_units_ready(conn):
    order_id = add_order(conn)
    with pytest.raises(ApiError, match="No units are ready for CNC Edging"):
        record_event(conn, order_id, "CNC Edging", "MO2", "start")
    assert record_event(conn, order_id, "CNC Cutting", "MO1", "start") > 0


def test_rejects_unknown_worker_stage_and_inactive_order(conn):
    order_id = add_order(conn)
    with pytest.raises(ApiError, match="Unknown worker"):
        record_event(conn, order_id, "CNC Cutting", "ZZ9", "finish", 1)
    with pytest.raises(ApiError, match="Unknown worker"):
        record_event(conn, order_id, "CNC Cutting", "SYSTEM", "finish", 1)
    with pytest.raises(ApiError, match="done by a Machine Operator"):
        record_event(conn, order_id, "CNC Cutting", "C1", "finish", 1)
    with pytest.raises(ApiError, match="Invalid stage"):
        record_event(conn, order_id, "Painting", "C1", "finish", 1)
    draft_id = add_order(conn, status="draft")
    with pytest.raises(ApiError, match="not active"):
        finish(conn, draft_id, "CNC Cutting", 1)


def test_concurrent_finishes_never_exceed_quantity(db_path, conn):
    order_id = add_order(conn, quantity=5)
    results = []

    def worker():
        own = connect_db(db_path)
        try:
            finish(own, order_id, "CNC Cutting", 1)
            results.append("ok")
        except ApiError:
            results.append("rejected")
        finally:
            own.close()

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("ok") == 5
    assert load_orders(conn, order_id=order_id)[0]["stages"]["CNC Cutting"] == 5


# --- HTTP API ---------------------------------------------------------------

def test_event_api_flow(client):
    created = client.post("/orders", json={
        "customer_name": "CUST-009", "cabinet_type": "Shelves", "color": "W",
        "quantity": 3, "completion_date": "2099-01-01"})
    assert created.status_code == 201
    order_id = created.get_json()["id"]

    response = client.post("/events", json={
        "order_id": order_id, "stage": "CNC Cutting", "worker_id": "mo1", "event_type": "finish", "units": 3})
    assert response.status_code == 201
    assert response.get_json()["order"]["stages"]["CNC Cutting"] == 3

    blocked = client.post("/events", json={
        "order_id": order_id, "stage": "Assembly", "worker_id": "C1", "event_type": "finish", "units": 1})
    assert blocked.status_code == 409

    events = client.get(f"/events?order_id={order_id}").get_json()["events"]
    assert len(events) == 1 and events[0]["worker_id"] == "MO1"
    assert len(client.get("/events?worker_id=MO1").get_json()["events"]) == 1
    assert client.get("/events?worker_id=C1").get_json()["events"] == []

    orders = client.get("/orders").get_json()["orders"]
    assert [o["progress"] for o in orders if o["id"] == order_id] == [15.0]


def test_delete_event_blocked_when_later_stage_used_units(client, conn):
    order_id = add_order(conn, quantity=3)
    cut = finish(conn, order_id, "CNC Cutting", 3)
    edge = finish(conn, order_id, "CNC Edging", 1)
    assert client.delete(f"/events/{cut}").status_code == 409
    assert client.delete(f"/events/{edge}").status_code == 200
    assert client.delete(f"/events/{cut}").status_code == 200
    assert client.delete("/events/9999").status_code == 404


def test_delete_order_removes_its_events(client, conn):
    order_id = add_order(conn)
    finish(conn, order_id, "CNC Cutting", 1)
    assert client.delete(f"/orders/{order_id}").status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM work_events").fetchone()[0] == 0
    assert client.delete(f"/orders/{order_id}").status_code == 404


def test_removed_manual_progress_endpoints(client, conn):
    order_id = add_order(conn)
    for path in ("process-status", "update-process-progress", "complete-process"):
        assert client.post(f"/orders/{order_id}/{path}", json={}).status_code in (404, 405)


def test_attendance_api(client):
    created = client.post("/attendance", json={"date": "2026-03-02", "resource": "c3", "reason": "sick"})
    assert created.status_code == 201
    assert created.get_json()["role"] == "Carpenter"
    duplicate = client.post("/attendance", json={"date": "2026-03-02", "resource": "C3"})
    assert duplicate.status_code == 409
    assert client.post("/attendance", json={"date": "2026-03-02", "resource": "SYSTEM"}).status_code == 400
    data = client.get("/attendance").get_json()
    assert data["attendance"][0]["resource"] == "C3"
    assert "SYSTEM" not in [r["id"] for r in data["resources"]]


# --- migration --------------------------------------------------------------

def test_legacy_units_from_completed_processes_and_active_percent():
    units = legacy_stage_units({
        "quantity": 5, "status": "In Progress",
        "completed_processes": ["CNC Cutting", "CNC Edging", "CNC Routing"], "active_process_progress": 30})
    assert units == {"CNC Cutting": 5, "CNC Edging": 5, "CNC Routing": 5,
                     "Assembly": 1, "Quality Assurance": 0, "Packing": 0}


def test_legacy_units_from_overrides_are_capped_by_previous_stage():
    units = legacy_stage_units({
        "quantity": 4, "status": "In Progress",
        "process_status_overrides": {"CNC Cutting": "Completed", "CNC Edging": "Ongoing", "Packing": "Completed"}})
    assert units == {"CNC Cutting": 4, "CNC Edging": 2, "CNC Routing": 0,
                     "Assembly": 0, "Quality Assurance": 0, "Packing": 0}


def test_migration_end_to_end(conn):
    orders = [
        {"id": 6, "customer_name": "CUST-002", "cabinet_type": "Shelves", "color": "W", "quantity": 3,
         "start_date": "2026-02-16", "completion_date": "2026-02-21", "status": "Completed", "progress": 100},
        {"id": 10, "customer_name": "CUST-003", "cabinet_type": "Tall Cabinet", "color": "B", "quantity": 10,
         "start_date": "2026-02-17", "completion_date": "2026-03-28", "status": "In Progress",
         "completed_processes": ["CNC Cutting", "CNC Edging"], "active_process_progress": 0},
    ]
    migrate(conn, orders, [{"date": "2026-02-28", "resource": "NSH1", "reason": ""}])
    by_id = {o["id"]: o for o in load_orders(conn)}
    assert by_id[6]["status"] == "Completed"
    assert by_id[10]["progress"] == 30.0 and by_id[10]["current_stage"] == "CNC Routing"
    assert conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0] == 1
    # New orders continue after the highest migrated id.
    assert add_order(conn) == 11
    with pytest.raises(SystemExit):
        migrate(conn, orders, [])
