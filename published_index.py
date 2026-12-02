"""Persist a current music catalog and a journal of changes published by push."""

from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3


class NotPublished(ValueError):
    pass


def view(record, mode):
    if record is None:
        return None
    if mode == "liked":
        if record["warning"] is not None:
            return record["warning"]
        if not record["liked"]:
            return None
    return {"size": record["stamp"][0], "sha256": record["sha256"]}


class PublishedIndex:
    def __init__(self, path):
        self.path = path

    def connect(self, readonly=False):
        if readonly:
            if not self.path.is_file():
                raise NotPublished("Run push on the host first")
            return sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=10)
        return sqlite3.connect(self.path, timeout=10)

    def head(self, db, source, root):
        initialized = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sources'").fetchone()
        row = db.execute("SELECT root, epoch, revision FROM sources WHERE name = ?", (source,)).fetchone() \
            if initialized else None
        if row is None or Path(row[0]) != root:
            raise NotPublished(f"Run push --source {source} on the host first")
        return row[1], row[2]

    def publish(self, source, root, scan):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS sources "
                       "(name TEXT PRIMARY KEY, root TEXT, epoch TEXT, revision INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS catalog "
                       "(source TEXT, name TEXT, record TEXT, PRIMARY KEY (source, name))")
            db.execute("CREATE TABLE IF NOT EXISTS journal "
                       "(source TEXT, revision INTEGER, delta TEXT, PRIMARY KEY (source, revision))")
            try:
                epoch, revision = self.head(db, source, root)
            except NotPublished:
                epoch, revision = secrets.token_hex(16), 0
                db.execute("DELETE FROM catalog WHERE source = ?", (source,))
                db.execute("DELETE FROM journal WHERE source = ?", (source,))
            previous = {name: json.loads(record) for name, record in db.execute(
                "SELECT name, record FROM catalog WHERE source = ?", (source,)
            )}
            current = scan(previous)
            delta = {}
            for name in sorted(previous.keys() | current.keys()):
                old, new = previous.get(name), current.get(name)
                if old == new:
                    continue
                if new is None:
                    db.execute("DELETE FROM catalog WHERE source = ? AND name = ?", (source, name))
                else:
                    db.execute("INSERT OR REPLACE INTO catalog VALUES (?, ?, ?)",
                               (source, name, json.dumps(new, ensure_ascii=False)))
                updates = {mode: view(new, mode) for mode in ("all", "liked")
                           if view(old, mode) != view(new, mode)}
                if updates:
                    delta[name] = updates
            if delta or revision == 0:
                initial = revision == 0
                revision += 1
                db.execute("INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?)",
                           (source, str(root), epoch, revision))
                if not initial:
                    db.execute("INSERT INTO journal VALUES (?, ?, ?)",
                               (source, revision, json.dumps(delta, ensure_ascii=False)))
            return revision, len(delta), len(current), sum(rec["warning"] is not None for rec in current.values())

    def manifest(self, source, root, mode, cursor):
        with closing(self.connect(readonly=True)) as db, db:
            db.execute("BEGIN")
            epoch, revision = self.head(db, source, root)
            changes_only = (cursor is not None and cursor[0] == epoch and 0 < cursor[1] <= revision)
            if changes_only:
                changes = {}
                for raw, in db.execute(
                    "SELECT delta FROM journal WHERE source = ? AND revision > ? ORDER BY revision",
                    (source, cursor[1]),
                ):
                    for name, modes in json.loads(raw).items():
                        if mode in modes:
                            changes[name] = modes[mode]
            else:
                changes = {}
                for name, raw in db.execute("SELECT name, record FROM catalog WHERE source = ?", (source,)):
                    item = view(json.loads(raw), mode)
                    if item is not None:
                        changes[name] = item
            return {"epoch": epoch, "revision": revision, "delta": changes_only, "changes": changes}

    def track(self, source, root, name):
        with closing(self.connect(readonly=True)) as db, db:
            db.execute("BEGIN")
            self.head(db, source, root)
            row = db.execute("SELECT record FROM catalog WHERE source = ? AND name = ?",
                             (source, name)).fetchone()
            return json.loads(row[0]) if row else None
