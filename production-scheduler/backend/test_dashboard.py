"""Phase 4 tests: draft confirm/reject and derived alerts for the owner dashboard."""

import pytest

import app as app_module
from app import connect_db


@pytest.fixture
def client(tmp_path):
    app_module.app.config["DB_PATH"] = str(tmp_path / "dash.db")
    return app_module.app.test_client()


@pytest.fixture
def conn(client):
    connection = connect_db(app_module.app.config["DB_PATH"])
    yield connection
    connection.close()


def add_order(conn, status="active", due="2099-01-01", quantity=3):
    return conn.execute(
        "INSERT INTO orders (customer_name, cabinet_type, color, quantity, completion_date, status, source, created_at) "
        "VALUES ('CUST-001', 'Shelves', 'AG-62', ?, ?, ?, 'test', '2026-03-01T08:00:00')",
        (quantity, due, status),
    ).lastrowid


def test_drafts_are_listed_apart_from_orders(client, conn):
    add_order(conn)
    draft = add_order(conn, status="draft")
    body = client.get("/orders").get_json()
    assert [o["id"] for o in body["drafts"]] == [draft]
    assert draft not in [o["id"] for o in body["orders"]]


def test_confirm_draft_with_edits(client, conn):
    draft = add_order(conn, status="draft")
    response = client.post(f"/orders/{draft}/confirm", json={"quantity": 7})
    assert response.status_code == 200
    assert response.get_json()["quantity"] == 7
    row = conn.execute("SELECT status, confirmed_at FROM orders WHERE id = ?", (draft,)).fetchone()
    assert row["status"] == "active" and row["confirmed_at"]


def test_confirm_validates_like_the_form(client, conn):
    draft = add_order(conn, status="draft")
    response = client.post(f"/orders/{draft}/confirm", json={"quantity": 99})
    assert response.status_code == 400
    assert "between 3 and 50" in response.get_json()["error"]
    assert conn.execute("SELECT status FROM orders WHERE id = ?", (draft,)).fetchone()["status"] == "draft"


def test_reject_and_non_draft_rules(client, conn):
    draft = add_order(conn, status="draft")
    assert client.post(f"/orders/{draft}/reject").status_code == 200
    assert client.post(f"/orders/{draft}/confirm").status_code == 409   # already rejected
    assert client.post(f"/orders/{add_order(conn)}/reject").status_code == 409
    assert client.post("/orders/999/confirm").status_code == 404


def kinds(client, query="?now=2026-03-02T08:00"):
    return {a["kind"]: a for a in client.get("/alerts" + query).get_json()["alerts"]}


def test_alerts_for_late_orders_absence_and_drafts(client, conn):
    late = add_order(conn, due="2026-03-02")
    add_order(conn, status="draft")
    client.post("/attendance", json={"date": "2026-03-02", "resource": "C1"})
    alerts = kinds(client)
    assert alerts["late"]["order_id"] == late
    assert alerts["late"]["severity"] == "high"
    assert "C1" in alerts["absent"]["message"]
    assert "1 draft order waiting" in alerts["drafts"]["message"]


def test_alerts_when_a_role_is_missing(client, conn):
    order_id = add_order(conn)
    conn.execute("UPDATE workers SET active = 0 WHERE role = 'Non-Skilled Helper'")
    alerts = kinds(client)
    assert alerts["unplanned"]["order_id"] == order_id
    assert "Packing: 3 unit(s)" in alerts["unassigned"]["message"]


def test_no_alerts_when_on_track(client, conn):
    add_order(conn, due="2026-03-30")
    assert client.get("/alerts?now=2026-03-02T08:00").get_json()["alerts"] == []
