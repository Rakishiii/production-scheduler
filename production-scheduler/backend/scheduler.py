"""Deterministic production scheduler.

Pure functions: no database, no clock. The caller passes orders (with finished
units per stage), workers, absences and "now"; the same inputs always give the
same plan. Re-run it after every recorded fact.

Model:
- Work happens one unit at a time. A unit of a stage can start once that unit
  finished the previous stage (units flow through stages; stages overlap).
- Each CNC stage is one machine: at most one unit on it at any moment. Its own
  operator runs it; another operator covers only on days the owner is absent.
- A worker does one unit at a time, only on stages their role allows, never on
  a day they are absent. Absent workers' work goes to whoever is free.
- Dispatch: a free worker takes the unit they can start soonest; ties go to the
  earliest due date, then the most downstream stage (finish orders first).
"""

import bisect
from datetime import datetime, time, timedelta

# Standard hours per cabinet for each stage, in process order.
STAGE_HOURS = {
    "CNC Cutting": 1.5,
    "CNC Edging": 1.5,
    "CNC Routing": 1.5,
    "Assembly": 4,
    "Quality Assurance": 0.5,
    "Packing": 1,
}
PROCESS_NAMES = list(STAGE_HOURS)
BASE_TOTAL_HOURS = sum(STAGE_HOURS.values())
# Time and motion study, standard hours per cabinet (30% allowance, Appendix C). The study gives
# only totals, so each type keeps the STAGE_HOURS split, scaled to its measured total.
STUDY_HOURS = {"Tall Cabinet": 6.70, "Hanging Cabinet": 8.46, "Shelves": 5.84}


def stage_minutes(cabinet_type, stage):
    """Working minutes for one cabinet of this type in this stage. Unknown types use STAGE_HOURS."""
    scale = STUDY_HOURS.get(cabinet_type, BASE_TOTAL_HOURS) / BASE_TOTAL_HOURS
    return round(STAGE_HOURS[stage] * 60 * scale)

# Role allowed to work each stage.
STAGE_ROLE = {
    "CNC Cutting": "Machine Operator",
    "CNC Edging": "Machine Operator",
    "CNC Routing": "Machine Operator",
    "Assembly": "Carpenter",
    "Quality Assurance": "Carpenter",
    "Packing": "Non-Skilled Helper",
}
CNC_STAGES = {"CNC Cutting", "CNC Edging", "CNC Routing"}
# Each operator runs their own machine; another operator covers it only on days its owner is absent.
HOME_STAGE = {"MO1": "CNC Cutting", "MO2": "CNC Edging", "MO3": "CNC Routing"}
STAGE_OWNER = {stage: worker for worker, stage in HOME_STAGE.items()}

DAY_START, LUNCH_START, LUNCH_END, DAY_END = 8 * 60, 12 * 60, 13 * 60, 16 * 60
MORNING_MINUTES = LUNCH_START - DAY_START                       # 240
DAY_MINUTES = MORNING_MINUTES + (DAY_END - LUNCH_END)           # 420
WORK_WEEKDAYS = {0, 1, 2, 3, 4, 5}                              # Mon-Sat
HORIZON_DAYS = 400                                              # working days simulated at most
HIGH_SLACK_DAYS, MEDIUM_SLACK_DAYS = 1, 3


class Calendar:
    """Maps working minutes (0 = 08:00 of the first working day) to datetimes."""

    def __init__(self, now):
        self.days = []
        day = now.date()
        while len(self.days) < HORIZON_DAYS:
            if day.weekday() in WORK_WEEKDAYS:
                self.days.append(day)
            day += timedelta(days=1)
        self.day_keys = [d.isoformat() for d in self.days]
        self.limit = HORIZON_DAYS * DAY_MINUTES

        minute = now.hour * 60 + now.minute
        if self.days[0] != now.date() or minute < DAY_START:
            self.start = 0
        elif minute < LUNCH_START:
            self.start = minute - DAY_START
        elif minute < LUNCH_END:
            self.start = MORNING_MINUTES
        elif minute < DAY_END:
            self.start = minute - DAY_START - (LUNCH_END - LUNCH_START)
        else:
            self.start = DAY_MINUTES  # after hours: plan starts next working day

    def to_datetime(self, m, end=False):
        """Clock time of working minute m. end=True shows boundaries as 12:00/16:00, not 13:00/08:00."""
        day, offset = divmod(m, DAY_MINUTES)
        if end and offset == 0 and day > 0:
            day, offset = day - 1, DAY_MINUTES
        if offset < MORNING_MINUTES or (end and offset == MORNING_MINUTES):
            clock = DAY_START + offset
        else:
            clock = LUNCH_END + offset - MORNING_MINUTES
        return datetime.combine(self.days[day], time()) + timedelta(minutes=clock)

    def skip_absent(self, worker, m, absences):
        """First minute >= m on a day the worker is present."""
        while m < self.limit and (worker, self.day_keys[m // DAY_MINUTES]) in absences:
            m = (m // DAY_MINUTES + 1) * DAY_MINUTES
        return m

    def advance(self, worker, start, minutes, absences):
        """End minute of `minutes` of work starting at `start`, skipping absent days."""
        m, remaining = start, minutes
        while remaining > 0:
            m = self.skip_absent(worker, m, absences)
            if m >= self.limit:
                return self.limit + 1
            chunk = min(remaining, (m // DAY_MINUTES + 1) * DAY_MINUTES - m)
            m += chunk
            remaining -= chunk
        return m


def slack_priority(slack_days):
    if slack_days is None or slack_days < HIGH_SLACK_DAYS:
        return "HIGH"
    return "MEDIUM" if slack_days < MEDIUM_SLACK_DAYS else "LOW"


def plan(orders, workers, absences, now):
    """Schedule all remaining units and summarize per order and per worker.

    orders:   [{"id", "quantity", "completion_date": "YYYY-MM-DD", "done": {stage: finished units},
                "cabinet_type" (optional; sets the hours, see stage_minutes)}]
    workers:  [{"id", "role"}]
    absences: {(worker_id, "YYYY-MM-DD")}
    now:      datetime
    """
    cal, tasks = simulate(orders, workers, absences, now)
    return _summarize(cal, orders, {w["id"]: w["role"] for w in workers}, absences, tasks)


def simulate(orders, workers, absences, now):
    """Return (calendar, unit tasks) with start/end in working minutes."""
    cal = Calendar(now)
    due_key = {o["id"]: (o["completion_date"], o["id"]) for o in orders}
    type_of = {o["id"]: o.get("cabinet_type") for o in orders}

    # Ready times of units waiting at each (order, stage).
    ready = {}
    for order in orders:
        upstream = order["quantity"]
        for stage in PROCESS_NAMES:
            done = min(order["done"].get(stage, 0), upstream)
            ready[(order["id"], stage)] = [cal.start] * (upstream - done)
            upstream = done

    present = {w["id"] for w in workers}
    stages_for = {
        w["id"]: [s for s in PROCESS_NAMES if STAGE_ROLE[s] == w["role"]] for w in workers
    }
    free = {w["id"]: cal.start for w in workers if stages_for[w["id"]]}
    machine_free = {stage: cal.start for stage in CNC_STAGES}
    waiting, tasks = set(), []

    while True:
        candidates = [w for w in free if w not in waiting]
        if not candidates:
            break
        # Earliest *present* worker first, so an absent worker never claims work others can do now.
        # shortcut: a worker commits to its best unit even if it must wait for it; a better unit
        # released meanwhile is not reconsidered. Fine for projections; revisit if plans look idle.
        t, worker = min((cal.skip_absent(w, free[w], absences), w) for w in candidates)

        best = None
        for stage in stages_for[worker]:
            stage_index = PROCESS_NAMES.index(stage)
            for order in orders:
                queue = ready[(order["id"], stage)]
                if not queue:
                    continue
                start = max(t, queue[0], machine_free.get(stage, 0))
                start = cal.skip_absent(worker, start, absences)
                if start >= cal.limit:
                    continue
                owner = STAGE_OWNER.get(stage)
                if owner and owner != worker and owner in present                         and (owner, cal.day_keys[start // DAY_MINUTES]) not in absences:
                    continue  # the machine's own operator is in that day
                key = (start, due_key[order["id"]], -stage_index)
                if best is None or key < best[0]:
                    best = (key, order["id"], stage, start)

        if best is None:
            waiting.add(worker)  # nothing ready for this worker until someone else finishes a unit
            continue
        _, order_id, stage, start = best
        end = cal.advance(worker, start, stage_minutes(type_of[order_id], stage), absences)
        if end > cal.limit:
            del free[worker]  # cannot finish within the horizon
            continue

        ready[(order_id, stage)].pop(0)
        free[worker] = end
        if stage in CNC_STAGES:
            machine_free[stage] = end
        next_index = PROCESS_NAMES.index(stage) + 1
        if next_index < len(PROCESS_NAMES):
            bisect.insort(ready[(order_id, PROCESS_NAMES[next_index])], end)
        tasks.append({"worker": worker, "order_id": order_id, "stage": stage, "start": start, "end": end})
        waiting.clear()

    return cal, tasks


def _summarize(cal, orders, role_of, absences, tasks):
    scheduled = {}
    for task in tasks:
        scheduled[(task["order_id"], task["stage"])] = scheduled.get((task["order_id"], task["stage"]), 0) + 1

    unassigned, order_plans = [], {}
    for order in orders:
        missing = 0
        for stage in PROCESS_NAMES:
            left = order["quantity"] - order["done"].get(stage, 0) - scheduled.get((order["id"], stage), 0)
            if left > 0:
                unassigned.append({"order_id": order["id"], "stage": stage, "units": left})
                missing += left

        own = [t for t in tasks if t["order_id"] == order["id"]]
        stages = {}
        for task in own:
            window = stages.setdefault(task["stage"], {"start": task["start"], "end": task["end"],
                                                       "workers": set(), "units": 0})
            window["start"] = min(window["start"], task["start"])
            window["end"] = max(window["end"], task["end"])
            window["workers"].add(task["worker"])
            window["units"] += 1

        projected = None
        if not missing and own:
            projected = cal.to_datetime(max(t["end"] for t in own), end=True)
        due = datetime.strptime(order["completion_date"], "%Y-%m-%d").date()
        slack = (due - projected.date()).days if projected else None
        order_plans[order["id"]] = {
            "projected_finish": projected.isoformat(timespec="minutes") if projected else None,
            "at_risk": projected is None or projected.date() > due,
            "slack_days": slack,
            "priority": slack_priority(slack),
            "stages": {
                stage: {
                    "start": cal.to_datetime(w["start"]).isoformat(timespec="minutes"),
                    "end": cal.to_datetime(w["end"], end=True).isoformat(timespec="minutes"),
                    "workers": sorted(w["workers"]),
                    "units": w["units"],
                }
                for stage, w in ((s, stages[s]) for s in PROCESS_NAMES if s in stages)
            },
        }

    # Per-worker task list for the plan day (today, or the next working day after hours).
    plan_day = cal.start // DAY_MINUTES
    day_lo, day_hi = plan_day * DAY_MINUTES, (plan_day + 1) * DAY_MINUTES
    worker_plans = {
        w: {"role": role, "absent": (w, cal.day_keys[plan_day]) in absences, "tasks": []}
        for w, role in role_of.items()
    }
    for task in sorted(tasks, key=lambda t: (t["worker"], t["start"])):
        if not day_lo <= task["start"] < day_hi:
            continue
        rows = worker_plans[task["worker"]]["tasks"]
        last = rows[-1] if rows else None
        if last and last["order_id"] == task["order_id"] and last["stage"] == task["stage"] \
                and last["_end"] == task["start"]:
            last["units"] += 1
            last["_end"] = task["end"]
        else:
            rows.append({"order_id": task["order_id"], "stage": task["stage"], "units": 1,
                         "_start": task["start"], "_end": task["end"]})
    for info in worker_plans.values():
        for row in info["tasks"]:
            row["start"] = cal.to_datetime(row.pop("_start")).isoformat(timespec="minutes")
            row["end"] = cal.to_datetime(row.pop("_end"), end=True).isoformat(timespec="minutes")

    return {
        "plan_date": cal.day_keys[plan_day],
        "orders": order_plans,
        "workers": worker_plans,
        "unassigned": unassigned,
    }
