"""
Keeps data/ in Upstash Redis when the app runs on Vercel, whose disk is temporary (only /tmp, wiped between starts).

Every file under data/ is one Redis key; a hash maps each path to a version, so an instance only downloads what
another instance changed. pull() before a request, push() after it. Pictures, raw scrapes and run posts are only
downloaded when something asks for them (ensure). Also a lock so only one instance does slow work at a time.

Without the Redis settings (on your computer) the files just stay on disk and the lock is an in-process one.

Upload your computer's data/ once with:  python -m linkedin_idea_generator.store upload
"""
import base64
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import httpx

from linkedin_idea_generator.config import DATA

URL = (os.getenv("KV_REST_API_URL") or os.getenv("UPSTASH_REDIS_REST_URL", "")).rstrip("/")
TOKEN = os.getenv("KV_REST_API_TOKEN") or os.getenv("UPSTASH_REDIS_REST_TOKEN", "")
MANIFEST = "lig:manifest"
PREFIX = "lig:file:"
MAX_BYTES = 7_000_000  # Upstash takes at most 10 MB per request, and base64 adds a third
PAYLOAD = 6_000_000  # per pipeline call

_lock = threading.RLock()
_versions: Dict[str, str] = {}  # path -> version of the copy on this disk
_stats: Dict[str, Tuple[int, int]] = {}  # path -> (mtime_ns, size) when last pulled or pushed
_remote: Dict[str, str] = {}
_pulled_at = 0.0
_local_locks: Dict[str, Tuple[str, float]] = {}


def enabled() -> bool:
    return bool(URL and TOKEN)


def _call(*commands: List[str]) -> list:
    r = httpx.post(f"{URL}/pipeline", json=[list(c) for c in commands], headers={"Authorization": f"Bearer {TOKEN}"}, timeout=60)
    if r.status_code >= 400:
        raise RuntimeError(f"Redis storage failed ({r.status_code}): {r.text[:200]}")
    out = r.json()
    for x in out:
        if x.get("error"):
            raise RuntimeError(f"Redis storage failed: {x['error'][:200]}")
    return [x.get("result") for x in out]


def _rel(path: Path) -> str:
    return Path(path).resolve().relative_to(DATA.resolve()).as_posix()


def _lazy(rel: str) -> bool:
    parts = rel.split("/")
    return ("visuals" in parts and rel.endswith((".png", ".gif", ".html"))) or "raw" in parts or parts[-1] == "posts.json"


def _write(rel: str, b64: str, version: str) -> None:
    path = DATA / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.b64decode(b64))
    st = path.stat()
    _versions[rel], _stats[rel] = version, (st.st_mtime_ns, st.st_size)


def pull(max_age: float = 3.0) -> None:
    """Download what other instances changed (at most every max_age seconds)."""
    global _pulled_at, _remote
    if not enabled():
        return
    with _lock:
        if time.time() - _pulled_at < max_age:
            return
        flat = _call(["HGETALL", MANIFEST])[0] or []
        remote = dict(zip(flat[::2], flat[1::2]))
        want = [p for p, v in remote.items() if _versions.get(p) != v and not _lazy(p)]
        for i in range(0, len(want), 10):
            batch = want[i:i + 10]
            for rel, val in zip(batch, _call(*[["GET", PREFIX + p] for p in batch])):
                if val is not None:
                    _write(rel, val, remote[rel])
        _remote, _pulled_at = remote, time.time()


def ensure(path: Path) -> bool:
    """Make sure a lazily stored file is on this disk. Returns whether it exists."""
    if not enabled():
        return path.exists()
    pull()
    with _lock:
        rel = _rel(path)
        version = _remote.get(rel)
        if version and (_versions.get(rel) != version or not path.exists()):
            val = _call(["GET", PREFIX + rel])[0]
            if val is not None:
                _write(rel, val, version)
    return path.exists()


def push() -> None:
    """Upload every file under data/ that changed on this disk since it was last pulled or pushed."""
    if not enabled() or not DATA.exists():
        return
    with _lock:
        commands: List[List[str]] = []
        done: List[Tuple[str, str, Tuple[int, int]]] = []
        size = 0

        def flush() -> None:
            nonlocal commands, done, size
            if commands:
                _call(*commands)
                for rel, version, stat in done:
                    _versions[rel], _stats[rel], _remote[rel] = version, stat, version
            commands, done, size = [], [], 0

        for f in DATA.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(DATA).as_posix()
            st = f.stat()
            stat = (st.st_mtime_ns, st.st_size)
            if _stats.get(rel) == stat:
                continue
            if st.st_size > MAX_BYTES:
                print(f"store: {rel} is too big to keep ({st.st_size // 1_000_000} MB)", file=sys.stderr)
                _stats[rel] = stat
                continue
            b64 = base64.b64encode(f.read_bytes()).decode()
            if size + len(b64) > PAYLOAD:
                flush()
            version = uuid.uuid4().hex
            commands += [["SET", PREFIX + rel, b64], ["HSET", MANIFEST, rel, version]]
            done.append((rel, version, stat))
            size += len(b64)
        flush()


def remove(path: Path) -> None:
    """Delete a file here and in storage."""
    path.unlink(missing_ok=True)
    if not enabled():
        return
    with _lock:
        rel = _rel(path)
        _call(["DEL", PREFIX + rel], ["HDEL", MANIFEST, rel])
        for d in (_versions, _stats, _remote):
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
    return token if _call(["SET", f"lig:lock:{name}", token, "NX", "EX", str(ttl_s)])[0] == "OK" else None


def release(name: str, token: str) -> None:
    if not enabled():
        with _lock:
            if _local_locks.get(name, ("",))[0] == token:
                _local_locks.pop(name, None)
        return
    _call(["EVAL", "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
           "1", f"lig:lock:{name}", token])


if __name__ == "__main__":
    if sys.argv[1:] != ["upload"]:
        sys.exit("Usage: python -m linkedin_idea_generator.store upload")
    if not enabled():
        sys.exit("Set KV_REST_API_URL and KV_REST_API_TOKEN (from the Upstash storage in Vercel) first")
    push()
    print(f"Uploaded {len(_versions)} files from {DATA}")
