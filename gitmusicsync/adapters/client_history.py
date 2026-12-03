"""Store a client's library binding, tracked files, and last complete catalog."""

from contextlib import closing, contextmanager
import json
import sqlite3

from ..core.tracks import STATE
from .files import safe_path


@contextmanager
def open_history(root, source, *, dry_run):
    state_dir = safe_path(root, [STATE])
    state = safe_path(root, [STATE, "tracks.sqlite3"])
    if not dry_run:
        state_dir.mkdir(parents=True, exist_ok=True)
    # Preview can operate on a legacy or absent database without writing to disk.
    db_uri = state.as_uri() + "?mode=ro" if dry_run and state.exists() else ":memory:"
    with closing(sqlite3.connect(db_uri if dry_run else state, uri=dry_run, timeout=1)) as db, db:
        if not dry_run or db_uri == ":memory:":
            db.execute("BEGIN IMMEDIATE")
            _initialize(db, _track_table(source))
        yield ClientHistory(db, source)


def _track_table(source):
    # Keep the existing main-source history when upgrading.
    return "tracks" if source == "main" else "opus_tracks"


def _initialize(db, tracks):
    db.execute(f"CREATE TABLE IF NOT EXISTS {tracks} "
               "(key TEXT PRIMARY KEY, path TEXT, sha TEXT, signature TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS library (id TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS remote_catalog "
               "(source TEXT, mode TEXT, epoch TEXT, revision INTEGER, contents TEXT, "
               "PRIMARY KEY (source, mode))")


class ClientHistory:
    """Operate inside the transaction opened by the client command."""

    def __init__(self, db, source):
        self.db = db
        self.source = source
        self.tracks = _track_table(source)
        self.tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def load_catalog(self, mode):
        if "remote_catalog" in self.tables:
            return self.db.execute(
                "SELECT epoch, revision, contents FROM remote_catalog WHERE source = ? AND mode = ?",
                (self.source, mode),
            ).fetchone()
        return None

    def save_catalog(self, mode, epoch, revision, contents):
        self.db.execute("INSERT OR REPLACE INTO remote_catalog VALUES (?, ?, ?, ?, ?)", (
            self.source, mode, epoch, revision, json.dumps(contents, ensure_ascii=False),
        ))

    def bind(self, library_id, *, dry_run):
        bound = self.db.execute("SELECT id FROM library").fetchone() if "library" in self.tables else None
        if bound and bound[0] != library_id:
            raise ValueError("This destination belongs to a different music library")
        if not dry_run and not bound:
            self.db.execute("INSERT INTO library VALUES (?)", (library_id,))

    def tracked(self):
        rows = self.db.execute(f"SELECT key, path, sha, signature FROM {self.tracks}") \
            if self.tracks in self.tables else ()
        return {key: (name, sha, sig) for key, name, sha, sig in rows}

    def shared(self):
        other = "opus_tracks" if self.source == "main" else "tracks"
        return {key for key, in self.db.execute(f"SELECT key FROM {other}")} if other in self.tables else set()

    def remember(self, key, name, sha, signature):
        self.db.execute(f"INSERT OR REPLACE INTO {self.tracks} VALUES (?, ?, ?, ?)",
                        (key, name, sha, signature))

    def forget(self, key):
        self.db.execute(f"DELETE FROM {self.tracks} WHERE key = ?", (key,))
