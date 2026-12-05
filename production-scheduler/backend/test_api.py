"""Phase 5 tests: API_TOKEN protection and the n8n endpoints."""

import pytest

import app as app_module
from app import connect_db, customer_code

TOKEN = "test-token-123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
NOW = "?now=2026-03-02T08:00"


@pytest.fixture
def client(tmp_path):
    app_module.app.config["DB_PATH"] = str(tmp_path / "api.db")
    app_module.app.config["API_TOKEN"] = TOKEN
    yield app_module.app.test_client()
    app_module.app.config["API_TOKEN"] = ""


@pytest.fixture
def conn(client):
    connection = connect_db(app_module.app.config["DB_PATH"])
    yield connection
    connection.close()


def add_order(conn, name="CUST-001", due="2099-01-01", quantity=3, status="active"):
    return conn.execute(
        "INSERT INTO orders (customer_name, cabinet_type, color, quantity, completion_date, status, source, created_at) "
        "VALUES (?, 'Shelves', 'AG-62', ?, ?, ?, 'test', '2026-03-01T08:00:00')",
        (name, quantity, due, status),
    ).lastrowid


DRAFT = {"customer_name": "CUST-030", "cabinet_type": "Shelves", "color": "AG-63",
         "quantity": 4, "completion_date": "2099-01-01", "source": "telegram"}


# --- token ------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/api/summary/today", "/api/alerts"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}])
def test_api_rejects_missing_or_wrong_token(client, path, headers):
    assert client.get(path, headers=headers).status_code == 401


def test_api_is_closed_when_no_token_is_configured(client):
    app_module.app.config["API_TOKEN"] = ""
    assert client.get("/api/summary/today", headers={"Authorization": "Bearer "}).status_code == 503


def test_owner_pages_do_not_need_the_token(client):
    assert client.get("/orders").status_code == 200


# --- summary ----------------------------------------------------------------

def test_customer_code_keeps_codes_and_hides_names():
    assert customer_code("CUST-004") == "CUST-004"
    hidden = customer_code("Maria Santos 0917-555-1234")
    assert hidden.startswith("C-") and "Maria" not in hidden
    assert hidden == customer_code("maria santos 0917-555-1234")


def test_summary_uses_codes_and_derived_state(client, conn):
    add_order(conn, name="Juan Dela Cruz", due="2026-02-27")
    conn.execute("INSERT INTO work_events (order_id, stage, worker_id, event_type, units, timestamp) "
                 "VALUES (1, 'CNC Cutting', 'MO1', 'finish', 2, '2026-03-02T09:00:00')")
    client.post("/attendance", json={"date": "2026-03-02", "resource": "C1"})

    body = client.get("/api/summary/today" + NOW, headers=AUTH).get_json()
    assert "Juan" not in str(body)
    order = body["orders"][0]
    assert order["customer"].startswith("C-")
    assert order["state"] == "Overdue" and order["days_late"] >= 1
    assert body["finished_units_today"] == {"CNC Cutting": 2}
    workers = {w["id"]: w for w in body["workers"]}
    assert workers["MO1"]["finished_today"] == {"order 1 CNC Cutting": 2}
    assert workers["C1"]["absent_today"] is True
    assert body["counts"]["behind_plan"] == 1
    assert any("is not finished" in message for message in body["alerts"])


# --- alerts -----------------------------------------------------------------

def test_alerts_since_returns_only_changes(client, conn):
    order_id = add_order(conn, due="2026-03-02")
    first = client.get("/api/alerts" + NOW, headers=AUTH).get_json()
    assert [a["kind"] for a in first["new"]] == ["late"]

    again = client.get(f"/api/alerts{NOW}&since={first['now']}", headers=AUTH).get_json()
    assert again["new"] == [] and again["resolved"] == []

    conn.execute("UPDATE orders SET completion_date = '2099-01-01' WHERE id = ?", (order_id,))
    conn.execute("UPDATE alerts SET first_seen = '2000-01-01T00:00:00'")  # make the earlier poll strictly older
    later = client.get(f"/api/alerts{NOW}&since=2001-01-01T00:00:00", headers=AUTH).get_json()
    assert [a["kind"] for a in later["resolved"]] == ["late"]


def test_alerts_reject_bad_since(client):
    assert client.get("/api/alerts?since=yesterday", headers=AUTH).status_code == 400


# --- drafts -----------------------------------------------------------------

def test_draft_endpoint_creates_draft_only(client, conn):
    response = client.post("/api/orders/draft", json=DRAFT, headers=AUTH)
    assert response.status_code == 201
    assert response.get_json()["status"] == "Draft"
    row = conn.execute("SELECT status, source FROM orders").fetchone()
    assert (row["status"], row["source"]) == ("draft", "telegram")
    assert client.get("/orders").get_json()["orders"] == []


@pytest.mark.parametrize("change, error", [
    ({"quantity": 60}, "between 3 and 50"),
    ({"cabinet_type": "Wardrobe"}, "Cabinet type must be one of"),
    ({"completion_date": "2020-01-01"}, "at least 7 days"),
    ({"source": "drop table; --"}, "Source must be one short word"),
])
def test_draft_endpoint_validates(client, change, error):
    response = client.post("/api/orders/draft", json={**DRAFT, **change}, headers=AUTH)
    assert response.status_code == 400
    assert error in response.get_json()["error"]


def test_draft_endpoint_needs_token(client):
    assert client.post("/api/orders/draft", json=DRAFT).status_code == 401


def test_draft_endpoint_caps_open_drafts(client, conn, monkeypatch):
    monkeypatch.setattr(app_module, "MAX_OPEN_DRAFTS", 2)
    for _ in range(2):
        add_order(conn, status="draft")
    assert client.post("/api/orders/draft", json=DRAFT, headers=AUTH).status_code == 409
