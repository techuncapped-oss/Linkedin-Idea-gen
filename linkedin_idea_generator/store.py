"""
Keeps data/ in Postgres (Supabase's free plan; any Postgres works) when the app runs on Vercel, whose disk is temporary (only /tmp, wiped between starts).

Every file under data/ is one row of app_files (see prisma/schema.prisma) with a version that changes on every
write, so a server only downloads what another server changed. pull() before a request, push() after it. Pictures,
raw scrapes and run posts are only downloaded when something asks for them (ensure). Also a lock (app_locks) so two
servers don't do the same slow work.

Used on Vercel when APP_DATABASE_URL (or DATABASE_URL) is set; APP_DATABASE_URL wins, so it can point somewhere new while
the Vercel Neon integration still sets DATABASE_URL. The tables are made on first connect. On your computer the files just stay on disk (set STORE_SYNC=1 to use the
database there too). Upload your computer's data/ once with:  python -m linkedin_idea_generator.store upload
"""
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from linkedin_idea_generator.config import DATA

DB_URL = os.getenv("APP_DATABASE_URL") or os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL", "")
TABLES = ("CREATE TABLE IF NOT EXISTS app_files (path text PRIMARY KEY, data bytea NOT NULL, version text NOT NULL, "
          "updated_at timestamp(3) NOT NULL DEFAULT now()); "
          "CREATE TABLE IF NOT EXISTS app_locks (name text PRIMARY KEY, token text NOT NULL, expires_at timestamp(3) NOT NULL); "
          # Supabase also serves public tables on its web API; with row security on and no policies, only the app's
          # own connection (the owner) can read them.
          "ALTER TABLE app_files ENABLE ROW LEVEL SECURITY; ALTER TABLE app_locks ENABLE ROW LEVEL SECURITY")
MAX_BYTES = 20_000_000

_lock = threading.RLock()
_versions: Dict[str, str] = {}  # path -> version of the copy on this disk
_stats: Dict[str, Tuple[int, int]] = {}  # path -> (mtime_ns, size) when last pulled or pushed
_remote: Dict[str, str] = {}
_pulled_at = 0.0
_local_locks: Dict[str, Tuple[str, float]] = {}
_conn = None


def enabled() -> bool:
    return bool(DB_URL) and (bool(os.getenv("VERCEL")) or os.getenv("STORE_SYNC") == "1")


def _sql(query: str, params: tuple = (), fetch: bool = True) -> list:
    """Run one statement on a connection kept open between requests (reopened if it dropped)."""
    global _conn
    import psycopg
    with _lock:
        for attempt in (1, 2):
            try:
                if _conn is None or _conn.closed:
                    _conn = psycopg.connect(DB_URL, autocommit=True, prepare_threshold=None, connect_timeout=15)
                    _conn.execute(TABLES)
                cur = _conn.execute(query, params)
                return cur.fetchall() if fetch and cur.description else []
            except psycopg.OperationalError:
                _conn = None
                if attempt == 2:
                    raise
    return []


def _rel(path: Path) -> str:
    return Path(path).resolve().relative_to(DATA.resolve()).as_posix()


def _lazy(rel: str) -> bool:
    parts = rel.split("/")
    image = rel.lower().endswith((".png", ".gif", ".html", ".jpg", ".jpeg"))
    return (image and ("visuals" in parts or "brand" in parts)) or "raw" in parts or parts[-1] == "posts.json"


def _keep(rel: str) -> bool:
    """Only what can't be got back: not a finished picture (it's on the Notion card; kept only while it's being made),
    the old pieces/ pictures, the original brand documents (brand/*.md holds what the app reads) or Finder files."""
    parts = rel.split("/")
    if parts[-1] == ".DS_Store" or parts[0] == "test" or "pieces" in parts or parts[-2:-1] == ["source"]:
        return False
    if "visuals" in parts and rel.endswith((".png", ".gif", ".html")):
        meta = (DATA / rel).parent / "meta.json"
        return not (meta.exists() and '"status": "ready"' in meta.read_text())
    return True


def _write(rel: str, data: bytes, version: str) -> None:
    path = DATA / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    st = path.stat()
    _versions[rel], _stats[rel] = version, (st.st_mtime_ns, st.st_size)


def pull(max_age: float = 3.0) -> None:
    """Download what other servers changed (at most every max_age seconds)."""
    global _pulled_at, _remote
    if not enabled():
        return
    with _lock:
        if time.time() - _pulled_at < max_age:
            return
        remote = dict(_sql("SELECT path, version FROM app_files"))
        want = [p for p, v in remote.items() if _versions.get(p) != v and not _lazy(p)]
        for i in range(0, len(want), 50):
            for rel, data, version in _sql("SELECT path, data, version FROM app_files WHERE path = ANY(%s)", (want[i:i + 50],)):
                _write(rel, bytes(data), version)
        _remote, _pulled_at = remote, time.time()


def ensure(path: Path) -> bool:
    """Make sure the newest copy of one file is on this disk (one small query, data only if it changed). Returns
    whether it exists."""
    if not enabled():
        return path.exists()
    with _lock:
        rel = _rel(path)
        if path.exists() and time.time() - _pulled_at < 3.0 and rel in _remote and _versions.get(rel) == _remote[rel]:
            return True
        have = _versions.get(rel) if path.exists() else None
        rows = _sql("SELECT data, version FROM app_files WHERE path = %s AND version IS DISTINCT FROM %s", (rel, have))
        if rows:
            _write(rel, bytes(rows[0][0]), rows[0][1])
            _remote[rel] = rows[0][1]
    return path.exists()


def pull_matching(regex: str) -> None:
    """Download only the files whose path matches regex and that changed since this server had them, in one query.
    The LinkedIn timer uses this instead of pull(): a tick with nothing due reads just the people's profile rows."""
    if not enabled():
        return
    with _lock:
        known = [(p, v) for p, v in _versions.items() if (DATA / p).exists()]
        rows = _sql("SELECT path, data, version FROM app_files WHERE path ~ %s AND (path, version) NOT IN "
                    "(SELECT * FROM unnest(%s::text[], %s::text[]))", (regex, [p for p, _ in known], [v for _, v in known]))
        for rel, data, version in rows:
            _write(rel, bytes(data), version)
            _remote[rel] = version


def ensure_folder(folder: Path) -> None:
    """Make sure every stored file under folder (e.g. brand/references) is on this disk."""
    if enabled():
        pull_matching("^" + re.escape(_rel(folder).rstrip("/") + "/"))


def push() -> None:
    """Upload every file under data/ that changed on this disk since it was last pulled or pushed."""
    if not enabled() or not DATA.exists():
        return
    with _lock:
        for f in DATA.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(DATA).as_posix()
            if rel.startswith("profiles/_") or not _keep(rel):
                continue  # profiles/_*: a board the Notion check only looked at, not a person to keep
            st = f.stat()
            stat = (st.st_mtime_ns, st.st_size)
            if _stats.get(rel) == stat:
                continue
            if st.st_size > MAX_BYTES:
                print(f"store: {rel} is too big to keep ({st.st_size // 1_000_000} MB)", file=sys.stderr)
                _stats[rel] = stat
                continue
            version = uuid.uuid4().hex
            _sql("INSERT INTO app_files (path, data, version, updated_at) VALUES (%s, %s, %s, now()) "
                 "ON CONFLICT (path) DO UPDATE SET data = EXCLUDED.data, version = EXCLUDED.version, updated_at = now()",
                 (rel, f.read_bytes(), version), fetch=False)
            _versions[rel], _stats[rel], _remote[rel] = version, stat, version


def remove(path: Path) -> None:
    """Delete a file here and in storage."""
    path.unlink(missing_ok=True)
    if not enabled():
        return
    with _lock:
        rel = _rel(path)
        _sql("DELETE FROM app_files WHERE path = %s", (rel,), fetch=False)
        for d in (_versions, _stats, _remote):
            d.pop(rel, None)


def forget(paths: List[Path]) -> None:
    """Stop keeping these files in storage (they stay on this disk)."""
    if not enabled():
        return
    with _lock:
        rels = [_rel(p) for p in paths]
        _sql("DELETE FROM app_files WHERE path = ANY(%s)", (rels,), fetch=False)
        for d in (_versions, _remote):
            for rel in rels:
                d.pop(rel, None)


def remove_folder(folder: Path) -> None:
    """Delete a folder here and every file under it in storage."""
    import shutil
    shutil.rmtree(folder, ignore_errors=True)
    if not enabled():
        return
    with _lock:
        prefix = _rel(folder).rstrip("/") + "/"
        _sql("DELETE FROM app_files WHERE left(path, length(%s)) = %s", (prefix, prefix), fetch=False)
        for d in (_versions, _stats, _remote):
            for rel in [r for r in d if r.startswith(prefix)]:
                d.pop(rel, None)


# ---------- lock ----------

def acquire(name: str, ttl_s: int) -> Optional[str]:
    """Take the named lock for ttl_s seconds (it frees itself if the holder dies). Returns a token, or None if taken."""
    token = uuid.uuid4().hex
    if not enabled():
        with _lock:
            held = _local_locks.get(name)
            if held and held[1] > time.time():
                return None
            _local_locks[name] = (token, time.time() + ttl_s)
            return token
    rows = _sql("INSERT INTO app_locks (name, token, expires_at) VALUES (%s, %s, now() + make_interval(secs => %s)) "
                "ON CONFLICT (name) DO UPDATE SET token = EXCLUDED.token, expires_at = EXCLUDED.expires_at "
                "WHERE app_locks.expires_at < now() RETURNING token", (name, token, ttl_s))
    return token if rows else None


def release(name: str, token: str) -> None:
    if not enabled():
        with _lock:
            if _local_locks.get(name, ("",))[0] == token:
                _local_locks.pop(name, None)
        return
    _sql("DELETE FROM app_locks WHERE name = %s AND token = %s", (name, token), fetch=False)


if __name__ == "__main__":
    if sys.argv[1:] != ["upload"]:
        sys.exit("Usage: python -m linkedin_idea_generator.store upload")
    if not DB_URL:
        sys.exit("Set APP_DATABASE_URL (the Postgres connection string) in .env first")
    os.environ["STORE_SYNC"] = "1"
    push()
    print(f"Uploaded {len(_versions)} files from {DATA}")
