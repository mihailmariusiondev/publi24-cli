"""Local-only observation storage."""
from contextlib import closing
import json
import sqlite3

from .http import stamp, xdg
from .schema import validate


def database():
    return xdg("XDG_DATA_HOME", ".local/share") / "history.sqlite3"


def record(scope, result, path=None):
    path = path or database()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY, scope TEXT NOT NULL, observed_at TEXT NOT NULL, source_url TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS observations (
            snapshot_id INTEGER NOT NULL REFERENCES snapshots(id), listing_id TEXT NOT NULL,
            row_json TEXT NOT NULL, PRIMARY KEY (snapshot_id, listing_id)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS scope_idx ON snapshots(scope, id)")
        db.execute("CREATE INDEX IF NOT EXISTS listing_idx ON observations(listing_id, snapshot_id)")
        db.execute("BEGIN IMMEDIATE")
        now = stamp()
        snapshot = db.execute("INSERT INTO snapshots(scope, observed_at, source_url) VALUES (?, ?, ?)",
                              (scope, now, result["source_url"])).lastrowid
        db.executemany("INSERT INTO observations VALUES (?, ?, ?)",
                       ((snapshot, row["id"], json.dumps(row, ensure_ascii=False)) for row in result["rows"]))
    return {"snapshot_id": snapshot, "observed_at": now}


def compare(scope, path=None, *, warnings=None):
    path = path or database()
    result = {"snapshots": [], "rows": []}
    if not path.exists():
        return result
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        snapshots = db.execute("""SELECT id, observed_at FROM snapshots WHERE scope = ?
                               ORDER BY id DESC LIMIT 2""", (scope,)).fetchall()
        result["snapshots"] = [{"snapshot_id": ident, "observed_at": date} for ident, date in snapshots]
        if len(snapshots) < 2:
            return result
        current, previous = (
            {ident: validate(json.loads(row), "search", warnings) for ident, row in db.execute(
                "SELECT listing_id, row_json FROM observations WHERE snapshot_id = ?", (snap[0],))}
            for snap in snapshots
        )
    for ident in sorted(current.keys() | previous.keys()):
        before, after = previous.get(ident), current.get(ident)
        if before and after:
            if None in (before.get("price"), after.get("price"), before.get("currency"), after.get("currency")):
                continue
            if (before["price"], before["currency"]) == (after["price"], after["currency"]):
                continue
            change = "repriced"
        else:
            change = "new" if after else "removed"
        last = after or before
        result["rows"].append({"id": ident, "change": change, "before": before, "after": after,
                               "source_url": last["source_url"], "retrieved_utc": last["retrieved_utc"]})
    return result


def lookup(ident, path=None):
    path = path or database()
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return [{"snapshot_id": snapshot, "observed_at": observed_at, **json.loads(row)}
                for snapshot, observed_at, row in db.execute("""
                    SELECT snapshots.id, observed_at, row_json FROM observations
                    JOIN snapshots ON observations.snapshot_id = snapshots.id
                    WHERE listing_id = ? ORDER BY snapshots.id
                """, (ident,))]
