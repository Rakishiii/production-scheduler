"""Copy production.db to BACKUP_DIR as production-YYYY-MM-DD.db and keep the newest BACKUP_KEEP copies.

Uses SQLite's backup API, so it is safe while the app is running (plain file copies of a
WAL database can miss recent writes). Run daily by the "BACabinet Backup" scheduled task.
"""

import glob
import os
import sqlite3
import sys
from datetime import date

from app import BASE_DIR, app

backup_dir = os.path.normpath(os.environ.get("BACKUP_DIR") or os.path.join(BASE_DIR, "..", "backups"))
keep = int(os.environ.get("BACKUP_KEEP", 30))
source_path = app.config["DB_PATH"]

if not os.path.exists(source_path):
    sys.exit(f"No database at {source_path}")
os.makedirs(backup_dir, exist_ok=True)
target_path = os.path.join(backup_dir, f"production-{date.today().isoformat()}.db")
partial_path = target_path + ".partial"

source = sqlite3.connect(source_path)
target = sqlite3.connect(partial_path)
with target:
    source.backup(target)
check = target.execute("PRAGMA integrity_check").fetchone()[0]
target.close()
source.close()
if check != "ok":
    os.remove(partial_path)
    sys.exit(f"Backup failed the integrity check: {check}")
os.replace(partial_path, target_path)  # only a verified copy ever gets the final name

# Names sort by date, so the oldest come first.
for old in sorted(glob.glob(os.path.join(backup_dir, "production-*.db")))[:-keep]:
    os.remove(old)
print(f"Backed up to {target_path}")
