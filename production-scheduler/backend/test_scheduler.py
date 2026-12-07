"""Phase 2 tests: deterministic scheduler with fixed dates (2026-03-02 is a Monday)."""

from datetime import datetime

import pytest

import app as app_module
from app import RESOURCE_CATALOG, connect_db
from scheduler import CNC_STAGES, PROCESS_NAMES, STAGE_HOURS, STUDY_HOURS, Calendar, plan, simulate, stage_minutes

MONDAY = datetime(2026, 3, 2, 8, 0)
ALL_WORKERS = [{"id": w["id"], "role": w["role"]} for w in RESOURCE_CATALOG]


def order(order_id=1, quantity=1, due="2026-03-20", done=None):
    return {"id": order_id, "quantity": quantity, "completion_date": due, "done": done or {}}


def workers(*ids):
    return [w for w in ALL_WORKERS if w["id"] in ids]


# --- calendar ---------------------------------------------------------------

def test_calendar_lunch_and_day_boundaries():
    cal = Calendar(MONDAY)
    assert cal.start == 0
    assert cal.to_datetime(240) == datetime(2026, 3, 2, 13, 0)
    assert cal.to_datetime(240, end=True) == datetime(2026, 3, 2, 12, 0)
    assert cal.to_datetime(420, end=True) == datetime(2026, 3, 2, 16, 0)
    assert cal.to_datetime(420) == datetime(2026, 3, 3, 8, 0)


@pytest.mark.parametrize("now, start, first_day", [
    (datetime(2026, 3, 2, 6, 0), 0, "2026-03-02"),       # before work
    (datetime(2026, 3, 2, 10, 30), 150, "2026-03-02"),   # morning
    (datetime(2026, 3, 2, 12, 30), 240, "2026-03-02"),   # lunch
    (datetime(2026, 3, 2, 14, 0), 300, "2026-03-02"),    # afternoon
    (datetime(2026, 3, 2, 17, 0), 420, "2026-03-02"),    # after hours -> next day
    (datetime(2026, 3, 8, 10, 0), 0, "2026-03-09"),      # Sunday -> Monday
])
def test_calendar_normalizes_now(now, start, first_day):
    cal = Calendar(now)
    assert cal.start == start
    assert cal.day_keys[0] == first_day


def test_saturday_work_continues_on_monday():
    result = plan([order()], ALL_WORKERS, set(), datetime(2026, 3, 7, 15, 0))
    cutting = result["orders"][1]["stages"]["CNC Cutting"]
    assert cutting["start"] == "2026-03-07T15:00"
    assert cutting["end"] == "2026-03-09T08:30"


# --- exact projections --------------------------------------------------------

def test_single_unit_exact_timeline():
    result = plan([order()], ALL_WORKERS, set(), MONDAY)
    stages = result["orders"][1]["stages"]
    assert stages["CNC Cutting"]["start"] == "2026-03-02T08:00"
    assert stages["CNC Routing"]["end"] == "2026-03-02T13:30"         # through lunch
    assert stages["Assembly"]["end"] == "2026-03-03T09:30"            # 4h across the day end
    assert stages["Packing"]["end"] == "2026-03-03T11:00"
    assert result["orders"][1]["projected_finish"] == "2026-03-03T11:00"
    assert stages["CNC Cutting"]["workers"] == ["MO1"]


def test_cabinet_type_uses_time_study_hours():
    for cabinet_type, hours in STUDY_HOURS.items():
        total = sum(stage_minutes(cabinet_type, s) for s in PROCESS_NAMES)
        assert abs(total - hours * 60) <= 3, cabinet_type  # per-stage rounding only
    tall = dict(order(), cabinet_type="Tall Cabinet")
    # 60+60+60 min CNC, 161 Assembly (11:00-12:00, 13:00-14:41), 20 QA, 40 Packing.
    assert plan([tall], ALL_WORKERS, set(), MONDAY)["orders"][1]["projected_finish"] == "2026-03-02T15:41"


def test_finished_units_are_not_rescheduled():
    result = plan([order(done={"CNC Cutting": 1})], ALL_WORKERS, set(), MONDAY)
    stages = result["orders"][1]["stages"]
    assert "CNC Cutting" not in stages
    assert stages["CNC Edging"]["start"] == "2026-03-02T08:00"


@pytest.mark.parametrize("due, at_risk, slack, priority", [
    ("2026-03-02", True, -1, "HIGH"),
    ("2026-03-03", False, 0, "HIGH"),
    ("2026-03-05", False, 2, "MEDIUM"),
    ("2026-03-20", False, 17, "LOW"),
])
def test_risk_and_priority_from_slack(due, at_risk, slack, priority):
    projection = plan([order(due=due)], ALL_WORKERS, set(), MONDAY)["orders"][1]
    assert (projection["at_risk"], projection["slack_days"], projection["priority"]) == (at_risk, slack, priority)


def test_earliest_due_date_goes_first():
    orders = [order(1, due="2026-03-30"), order(2, due="2026-03-10")]
    result = plan(orders, ALL_WORKERS, set(), MONDAY)
    assert result["orders"][2]["stages"]["CNC Cutting"]["start"] == "2026-03-02T08:00"
    assert result["orders"][1]["stages"]["CNC Cutting"]["start"] == "2026-03-02T09:30"


# --- absences ---------------------------------------------------------------

def test_absent_worker_tasks_move_to_another_worker():
    team = workers("MO1", "MO2", "MO3", "C1", "C2", "NSH1")
    result = plan([order()], team, {("C1", "2026-03-02")}, MONDAY)
    assert result["orders"][1]["stages"]["Assembly"]["workers"] == ["C2"]
    assert result["workers"]["C1"] == {"role": "Carpenter", "absent": True, "tasks": []}
    assert [t["stage"] for t in result["workers"]["C2"]["tasks"]] == ["Assembly"]


def test_only_carpenter_absent_delays_the_order():
    team = workers("MO1", "MO2", "MO3", "C1", "NSH1")
    result = plan([order()], team, {("C1", "2026-03-02")}, MONDAY)
    assert result["orders"][1]["stages"]["Assembly"]["start"] == "2026-03-03T08:00"
    assert result["orders"][1]["projected_finish"] == "2026-03-03T14:30"


def test_operator_covers_absent_operators_machine():
    team = workers("MO1", "MO2", "MO3", "C1", "NSH1")
    result = plan([order()], team, {("MO1", "2026-03-02")}, MONDAY)
    cutting = result["orders"][1]["stages"]["CNC Cutting"]
    assert cutting["start"] == "2026-03-02T08:00"
    assert cutting["workers"] != ["MO1"]


def test_missing_role_leaves_work_unassigned_and_at_risk():
    result = plan([order(quantity=2)], workers("MO1", "MO2", "MO3", "C1"), set(), MONDAY)
    assert result["unassigned"] == [{"order_id": 1, "stage": "Packing", "units": 2}]
    assert result["orders"][1]["projected_finish"] is None
    assert result["orders"][1]["at_risk"] is True


# --- worker task list -------------------------------------------------------

def test_today_tasks_merge_consecutive_units():
    result = plan([order(quantity=3)], ALL_WORKERS, set(), MONDAY)
    assert result["plan_date"] == "2026-03-02"
    assert result["workers"]["MO1"]["tasks"] == [{
        "order_id": 1, "stage": "CNC Cutting", "units": 3,
        "start": "2026-03-02T08:00", "end": "2026-03-02T13:30",
    }]


# --- invariants on a busy shop ------------------------------------------------

def test_plan_invariants_with_many_orders_and_absences():
    orders = [order(i, quantity=3 + (i * 7) % 20, due=f"2026-03-{10 + i:02d}",
                    done={"CNC Cutting": i % 3}) for i in range(1, 13)]
    absences = {("C1", "2026-03-02"), ("MO2", "2026-03-03"), ("NSH1", "2026-03-04"), ("C3", "2026-03-04")}
    cal, tasks = simulate(orders, ALL_WORKERS, absences, MONDAY)

    def overlaps(rows):
        rows = sorted(rows, key=lambda t: t["start"])
        return any(b["start"] < a["end"] for a, b in zip(rows, rows[1:]))

    for worker in ALL_WORKERS:
        own = [t for t in tasks if t["worker"] == worker["id"]]
        assert not overlaps(own), worker["id"]
        for task in own:
            day = cal.day_keys[task["start"] // 420]
            assert (worker["id"], day) not in absences
    for stage in CNC_STAGES:
        assert not overlaps([t for t in tasks if t["stage"] == stage])

    for o in orders:
        for prev, stage in zip(PROCESS_NAMES, PROCESS_NAMES[1:]):
            prev_ends = sorted(t["end"] for t in tasks if t["order_id"] == o["id"] and t["stage"] == prev)
            starts = sorted(t["start"] for t in tasks if t["order_id"] == o["id"] and t["stage"] == stage)
            already = o["done"].get(prev, 0) - o["done"].get(stage, 0)
            # The k-th unit of a stage cannot start before the k-th unit is released by the previous stage.
            for k, start in enumerate(starts):
                if k >= already:
                    assert start >= prev_ends[k - already]
        total = sum(STAGE_HOURS[t["stage"]] * 60 for t in tasks if t["order_id"] == o["id"])
        expected = sum(STAGE_HOURS[s] * 60 * (o["quantity"] - o["done"].get(s, 0)) for s in PROCESS_NAMES)
        assert total == expected


# --- API --------------------------------------------------------------------

def test_schedule_and_orders_api(tmp_path):
    app_module.app.config["DB_PATH"] = str(tmp_path / "api.db")
    client = app_module.app.test_client()
    conn = connect_db(app_module.app.config["DB_PATH"])
    conn.execute(
        "INSERT INTO orders (customer_name, cabinet_type, color, quantity, completion_date, created_at) "
        "VALUES ('CUST-001', 'Shelves', 'W', 3, '2026-03-04', '2026-02-20T08:00:00')")
    client.post("/attendance", json={"date": "2026-03-02", "resource": "MO1"})

    plan_data = client.get("/schedule?now=2026-03-02T08:00").get_json()
    assert plan_data["plan_date"] == "2026-03-02"
    assert plan_data["workers"]["MO1"]["absent"] is True
    assert plan_data["workers"]["MO1"]["tasks"] == []

    orders = client.get("/orders?date=2026-03-02").get_json()["orders"]
    assert orders[0]["projected_finish"] is not None
    assert orders[0]["priority"] in ("HIGH", "MEDIUM", "LOW")
    assert set(orders[0]["schedule"]) == set(PROCESS_NAMES)

    assert client.get("/schedule?now=yesterday").status_code == 400
