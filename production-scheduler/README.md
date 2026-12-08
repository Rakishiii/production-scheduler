# BA Cabinet Concepts: production monitor

A small app for the shop PC that shows, at any moment, where every order is, what every worker is doing and which orders are at risk. It also sends the owner reports and alerts on Telegram, and answers questions about production.

## How it works

People record only facts:

1. **Orders**: customer, cabinet type, color, quantity, due date.
2. **Absences**: who is away on which day.
3. **Work**: a worker starts a stage of an order, or finishes some units of it (on the work station tablet).

Everything else is calculated from those facts by the Python backend: progress, current stage, the plan, who does what, projected finish, late and at-risk flags, priority and the dashboard numbers. Nothing is typed in by hand, so nothing can drift out of date.

- **Stages**: CNC Cutting, CNC Edging, CNC Routing, Assembly, Quality Assurance, Packing. Hours per cabinet come from the time study (Tall 6.70, Hanging 8.46, Shelves 5.84), split over the stages 15/15/15/40/5/10%. A stage can never have more units done than the stage before it.
- **Progress**: units done per stage, weighted by those hours. An order is complete when all its units are packed.
- **Plan**: recalculated on every request. Machine operators run the CNC machines (MO1 Cutting, MO2 Edging, MO3 Routing; another operator covers a machine only when its operator is absent), carpenters do Assembly and QA, helpers do Packing. Earliest due date first. Working time Monday to Saturday, 08:00–12:00 and 13:00–16:00. Absent workers get no work that day.
- **Priority** comes from slack (days between projected finish and due date): high under 1 day, medium under 3, low otherwise.

The rules live in `backend/scheduler.py`. The **Specifications** page in the app explains them in plain words.

### The AI's job is limited

The AI (a free model on OpenRouter, called from n8n) **never** calculates or changes the plan, progress, assignments or priority. It only:

- reads a summary from the API and writes text for the owner, and
- (optionally, later) proposes **draft** orders, which do nothing until the owner confirms them on the dashboard.

It never calls an endpoint that changes orders, work entries or attendance. Every AI step has a timeout and a plain-text fallback, and alerts are sent even when the AI is down.

## Screens

| Address | Who | What |
| --- | --- | --- |
| `http://<shop-pc>:5000/` | Owner | Overview (summary, alerts, draft orders, orders in production, shop floor), Orders, order detail with plan, Attendance, History, Specifications |
| `http://<shop-pc>:5000/station` | Workers | Tablet page: tap your name, see today's tasks, **Start**, **Record N finished**, undo a mistake |

Bookmark each tablet to its worker: `http://<shop-pc>:5000/station#C1`.

## Files

```
production-scheduler/
  backend/
    app.py            Flask app: storage, derived progress, API
    scheduler.py      the planner (pure Python, no database)
    migrate_json.py   one-time import of the old orders.json / attendance.json
    backup.py         daily database copy (run by the BACabinet Backup task)
    seed_demo.py      made-up demo data for the public demo only (wipes orders; needs DEMO=1)
    test_*.py         tests (pytest)
    production.db     SQLite database (created on first start, not in git)
  frontend/
    index.html, owner.js   owner screens
    station.html, station.js   work station tablet page
    shared.js, theme.css   shared helpers and styling
  n8n/
    docker-compose.yml     self-hosted n8n
    start-n8n.ps1          n8n without Docker
    .env.example           n8n settings
    workflows/             the four workflows to import
  setup-autostart.ps1 start on logon + daily backup (Windows scheduled tasks)
  .env.example        Flask settings (API_TOKEN)
```

## 1. Run the app on the shop PC

Needs Python 3.11 or newer.

```powershell
cd production-scheduler
python -m venv .venv
.venv\Scripts\pip install -r backend\requirements.txt
copy .env.example .env
```

Put a long random value in `.env` as `API_TOKEN` (n8n uses it to read the API):

```powershell
.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Start the app:

```powershell
.venv\Scripts\python backend\app.py
```

Open http://localhost:5000. Tablets on the shop Wi-Fi use the PC's address, for example `http://192.168.50.37:5000/station`.

**First time only, if you have the old JSON files:** `.venv\Scripts\python backend\migrate_json.py` imports `orders.json` and `attendance.json`. It refuses to run if the database already has orders.

> **Security:** the owner screens and the station page have no login. Anyone on the shop network can open them. Keep the PC on a private network and don't forward port 5000 on the router. Only the `/api/...` endpoints that n8n uses need the token.

## 2. Set up the Telegram bot

1. In Telegram, open **@BotFather**, send `/newbot` and follow the steps. Copy the **bot token**.
2. Send any message to your new bot from the owner's Telegram account.
3. Open `https://api.telegram.org/bot<token>/getUpdates` in a browser and find `"chat":{"id":...}`. That number is the **owner chat id**.

Only that chat receives reports and may ask questions. Messages from anyone else are ignored.

## 3. Get an OpenRouter key

1. Sign in at https://openrouter.ai and create an API key (**Keys** page).
2. Free models have ids ending in `:free`. Limits at the time of writing: 20 requests a minute, and 50 requests a day (1000 a day after buying at least 10 credits once). These workflows use about 2 requests for reports plus one per alert batch and per question.
3. Check the privacy settings on OpenRouter: free providers may handle prompts differently from paid ones. The app only sends order numbers, customer codes and worker ids, never customer names or phone numbers.

The key is entered **only** in an n8n credential (step 5). It is not in any file.

## 4. Start n8n (self-hosted, Community Edition)

```powershell
cd production-scheduler\n8n
copy .env.example .env
notepad .env
```

Fill in `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. `OPENROUTER_MODEL` is the one place to change the AI model.

**With Docker Desktop:**

```powershell
docker compose up -d
```

**Without Docker** (needs Node.js 24 or newer): in `n8n\.env` set `FLASK_URL=http://127.0.0.1:5000`. Use `127.0.0.1`, not `localhost`: n8n tries IPv6 for `localhost` and the app only listens on IPv4. Then:

```powershell
powershell -ExecutionPolicy Bypass -File start-n8n.ps1
```

Open http://localhost:5678 and create the owner account.

## 5. Add the two credentials in n8n

In n8n: **Credentials → Add credential → Header Auth**, twice. Use these exact names; the workflows look for them:

| Name | Header name | Header value |
| --- | --- | --- |
| `Flask API` | `Authorization` | `Bearer <API_TOKEN from production-scheduler\.env>` |
| `OpenRouter` | `Authorization` | `Bearer <your OpenRouter key>` |

## 6. Import and switch on the workflows

Create the two credentials first: the import links the workflows to them by name.

With Docker (from `production-scheduler\n8n`):

```powershell
docker compose exec n8n n8n import:workflow --separate --input=/workflows
```

Without Docker (from `production-scheduler\n8n`, in a second window while n8n runs):

```powershell
npx --yes n8n@2.50.7 import:workflow --separate --input=workflows
```

Refresh the n8n page. You can also use **Import from File** in the editor; then open each HTTP Request node that shows a credential warning and pick `Flask API` or `OpenRouter`.

| Workflow | When | What |
| --- | --- | --- |
| 1. Morning briefing | 07:30 Mon–Sat | State of the shop, late orders, absences, first tasks |
| 2. End-of-day report | 16:30 Mon–Sat | Units finished today, orders completed, late orders, tomorrow's start |
| 3. Real-time alerts | every 5 min, 07:00–17:55 Mon–Sat | New and resolved alerts. Sent as raw text if the AI fails or drops an order number |
| 4. Owner questions | every 10 s | Answers the owner's Telegram questions only from the production data, otherwise "I don't know" |

Test each one with **Execute workflow**, then switch it to **Active**. (Alerts and questions remember where they stopped only while active.)

If the app is not answering when a report is due, the owner gets a "production app is not answering" message instead.

## 7. Start on boot and back up daily

Run once on the shop PC (again after creating `n8n\.env`, so n8n is included):

```powershell
cd production-scheduler
powershell -ExecutionPolicy Bypass -File setup-autostart.ps1
```

It registers three Windows scheduled tasks for the signed-in user:

| Task | When | What |
| --- | --- | --- |
| `BACabinet App` | at logon | Starts the app, restarts it if it crashes |
| `BACabinet n8n` | at logon | Starts n8n (only if `n8n\.env` exists) |
| `BACabinet Backup` | daily 17:00, or at the next logon if the PC was off | Copies the database to `backups\production-<date>.db` and keeps the newest 30 |

The tasks start at **logon**, so set the shop PC to sign in automatically after a restart (for example with Sysinternals Autologon). Output goes to `production-scheduler\logs`.

**Put the backups on another disk.** A copy on the same disk is lost with it. Add this to `production-scheduler\.env`, pointing at a USB drive or a synced cloud folder:

```
BACKUP_DIR=D:\BACabinet-backups
# BACKUP_KEEP=30
```

To restore: stop the `BACabinet App` task, copy a backup over `backend\production.db`, delete `production.db-wal` and `production.db-shm` if present, then start the task again.

To remove the tasks: `Get-ScheduledTask -TaskName "BACabinet*" | Unregister-ScheduledTask -Confirm:$false`

## 8. Public demo (optional, PythonAnywhere free plan)

A separate copy with made-up orders, for showing the project. It never touches the shop PC, its
database or its tokens. n8n and Telegram are not part of the demo (they need an always-on server).
`backend/seed_demo.py` deletes all orders and writes the demo set dated around today; it refuses to
run unless `DEMO=1`. Never run it on the shop PC.

1. Sign up at pythonanywhere.com (Beginner, free). Your site will be `https://<username>.pythonanywhere.com`.
2. Open **Consoles > Bash** and run:
   ```
   git clone https://github.com/Rakishiii/production-scheduler.git
   mkvirtualenv --python=python3.11 demo
   pip install flask==3.0.3
   cd ~/production-scheduler/production-scheduler
   DEMO=1 DB_PATH=$HOME/demo.db TZ=Asia/Manila python backend/seed_demo.py
   ```
   (Use any Python 3.10+ that `mkvirtualenv` accepts.)
3. **Web > Add a new web app > Manual configuration**, same Python version.
4. On the Web tab, set **Virtualenv** to `/home/<username>/.virtualenvs/demo`.
5. Click the **WSGI configuration file** link, replace everything with this, put your username in (4 places), save.
   The free plan has no scheduled tasks, so the first visit of each day (Manila time) resets the demo data:
   ```python
   import os, sys, time
   from datetime import date, datetime
   os.environ["TZ"] = "Asia/Manila"; time.tzset()   # shop hours are local time
   os.environ["DB_PATH"] = "/home/<username>/demo.db"
   sys.path.insert(0, "/home/<username>/production-scheduler/production-scheduler/backend")
   from app import app, connect_db
   from seed_demo import seed

   MARK = "/home/<username>/demo-reset-day.txt"

   def application(environ, start_response):
       # Free plan has no scheduled tasks: the first visit of each day resets the demo data.
       today = date.today().isoformat()
       last = open(MARK).read() if os.path.exists(MARK) else ""
       if last != today:
           with open(MARK, "w") as f:
               f.write(today)
           conn = connect_db(os.environ["DB_PATH"])
           seed(conn, datetime.now())
           conn.close()
       return app(environ, start_response)
   ```
6. Click **Reload**, open the site. The work station is at `/station`. To reset by hand, run the last line of step 2 again.
7. Free web apps switch off after 3 months unless you log in and click **Run until 3 months from today** on the Web tab.

Update the demo after pushing changes: in a Bash console `cd ~/production-scheduler && git pull`, then **Reload**.

## API

The owner screens use the open endpoints; n8n uses `/api/...`, which needs `Authorization: Bearer <API_TOKEN>`.

| Method | Path | |
| --- | --- | --- |
| GET | `/orders` | Orders with progress, plan and status; drafts |
| POST | `/orders` | New order (customer, cabinet_type, color, quantity, completion_date) |
| POST | `/orders/<id>/confirm`, `/orders/<id>/reject` | Owner decision on a draft (confirm can include corrected fields) |
| DELETE | `/orders/<id>` | Delete an order and its work entries |
| GET | `/schedule` | Full plan: tasks per worker, projections, unassigned work |
| GET | `/alerts` | Current alerts |
| POST / GET / DELETE | `/events`, `/events/<id>` | Work entries (start / finish units) |
| GET | `/workers` | Workers |
| GET / POST / DELETE | `/attendance`, `/attendance/<id>` | Absences |
| GET | `/api/summary/today` | Compact summary for the AI (customer codes only) |
| GET | `/api/alerts?since=<time>` | Alerts that started or ended since the last poll |
| POST | `/api/orders/draft` | Proposed order, saved as a draft for the owner to confirm |

`/orders`, `/schedule` and `/alerts` accept `?now=2026-03-02T08:00` to see the plan as of another time.

## Tests

```powershell
.venv\Scripts\pip install -r backend\requirements-dev.txt
cd backend
..\.venv\Scripts\python -m pytest
```

## Troubleshooting

- **n8n says the API answered 401**: the `Flask API` credential value must be `Bearer ` followed by the exact `API_TOKEN`.
- **503 "API_TOKEN is not set"**: add `API_TOKEN` to `production-scheduler\.env` and restart the app.
- **n8n in Docker can't reach the app**: `FLASK_URL` must be `http://host.docker.internal:5000`, and Windows Firewall must allow Python on private networks.
- **Reports arrive without the AI summary**: the free model was slow, rate-limited or removed. Try another `:free` model in `OPENROUTER_MODEL` and restart n8n.
- **Nobody answers on Telegram**: workflow 4 must be active, and `TELEGRAM_CHAT_ID` must be the owner's chat id.
