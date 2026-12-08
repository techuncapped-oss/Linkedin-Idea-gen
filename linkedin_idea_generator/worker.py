"""
The app's slow work, done in short steps: a drafts run, making pictures for Notion cards, and the rest of the Notion
sync. Vercel stops a request after 5 minutes and freezes the app between requests, so nothing can run in the
background there; instead every step saves where it got to in data/ (kept in Redis on Vercel) and the next call to
tick() carries on, on whichever instance it lands.

On Vercel the open page calls tick() (POST /api/tick) and a daily cron backs it up; on your computer the web app calls
it in a loop. Only one tick works at a time (a lock), and each does at most one slow step (one Claude call or render).
"""
import json
import os
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

from linkedin_idea_generator import apify, approvals, collect, niche, notion, pipeline, profiles, store
from linkedin_idea_generator.config import DATA, settings

JOBS = DATA / "jobs"
SYNC = DATA / "sync.json"
VISUAL = DATA / "visual_job.json"
SYNC_EVERY_S = 120
APIFY_PARALLEL = 8 if settings.fast else 5  # scrapes running at once (Apify's free plan has limited memory)
WAIT_IN_TICK_S = 45  # while scrapes run, keep checking inside one request instead of waiting for the next
LOCK_TTL_S = 330 if os.getenv("VERCEL") else 3600  # longer than a request may run, so a dead holder frees it
HEAVY_START_S = 20  # a slow step (up to ~4 minutes) only starts this early in a tick
LIGHT_BUDGET_S = 60


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False))


def friendly(e: Exception) -> str:
    msg = str(e)
    if "Monthly usage hard limit exceeded" in msg or "platform-feature-disabled" in msg or "usage" in msg.lower() and "limit" in msg.lower():
        return "Your Apify credit for this month is used up. Upgrade the Apify plan or wait for next month."
    if "credit balance is too low" in msg.lower():
        return "The Anthropic (Claude) account is out of credit. Add credit at console.anthropic.com."
    return msg or e.__class__.__name__


# ---------- drafts runs ----------

def all_jobs() -> List[Dict[str, Any]]:
    return sorted((j for j in (_read(p, None) for p in JOBS.glob("*.json")) if j), key=lambda j: j["started_at"])


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    return _read(JOBS / f"{job_id}.json", None)


def active_job() -> Optional[Dict[str, Any]]:
    return next((j for j in all_jobs() if j["status"] == "running"), None)


def _save_job(job: Dict[str, Any]) -> None:
    _write(JOBS / f"{job['id']}.json", job)
    store.push()  # the page polls the job from any instance


def _profile_for(url: str) -> Optional[Dict[str, Any]]:
    handle = profiles.handle_from_url(url)
    return next((p for p in profiles.all_profiles() if profiles.handle_from_url(p["linkedin_url"]) == handle), None)


def start_job(url: str, days: int = 7, trigger: str = "manual") -> Dict[str, Any]:
    """Queue a drafts run. Raises RuntimeError if one is already running."""
    store.pull(max_age=0)
    if active_job():
        raise RuntimeError("Drafts are already being made for someone. Wait for that to finish.")
    job = {"id": uuid.uuid4().hex[:10], "status": "running", "url": url, "days": max(1, min(days, 30)), "log": [], "ideas": [], "notion": None,
           "trigger": trigger, "error": None, "profile": None, "name": "", "started_at": datetime.now().isoformat(timespec="seconds"),
           "stage": "start", "data": {}}
    try:
        existing = _profile_for(url)
        if existing:
            job["profile"], job["name"] = existing["slug"], existing.get("name") or existing["slug"]
    except ValueError:
        pass
    _save_job(job)
    return job


def _job_log(job: Dict[str, Any]) -> Callable[[str], None]:
    def log(line: str) -> None:
        job["log"].append(line.strip())
        _save_job(job)
    return log


HEAVY_JOB_STAGES = {"niche_describe", "niche_sources", "drafts", "send"}


def _job_step(job: Dict[str, Any], allow_heavy: bool) -> str:
    stage = job["stage"]
    heavy = stage in HEAVY_JOB_STAGES
    if heavy and not allow_heavy:
        return "deferred"
    if job.get("step"):  # the last tick died during this stage (Vercel's 5 minutes ran out)
        if stage == "send":
            raise RuntimeError("Adding the drafts to Notion was cut off. Check the Notion board before trying again: some drafts may already be there.")
        if job["step"]["attempt"] >= 2:
            raise RuntimeError("This step took longer than Vercel allows (5 minutes), twice. Try again later.")
    job["step"] = {"stage": stage, "attempt": (job.get("step") or {}).get("attempt", 0) + 1}
    _save_job(job)
    log = _job_log(job)
    slug = job["profile"]
    data = job["data"]

    if stage == "start":
        profile = _profile_for(job["url"])
        if not profile:
            profile = profiles.create_unique(job["url"])
            log("New person: reading their LinkedIn profile and recent posts…")
        job["profile"], job["name"] = profile["slug"], profile.get("name") or profile["slug"]
        n = _read(niche.niche_path(profile["slug"]), None)
        job["stage"] = "scrape_profile" if not n else "niche_sources" if not n.get("pillar_sources") else "collect_start"

    elif stage == "scrape_profile":
        inputs = niche.scrape_inputs(profiles.get(slug))
        data["scrape"] = {key: apify.start(key, inp)["id"] for key, inp in inputs.items()}
        job["stage"] = "scrape_wait"

    elif stage == "scrape_wait":
        runs = {key: _check(run_id) for key, run_id in data["scrape"].items()}
        if not all(r and apify.finished(r) for r in runs.values()):
            job.pop("step")
            _save_job(job)
            return "wait"
        niche.save_raw(profiles.get(slug), apify.items("linkedin_profile", runs["linkedin_profile"]),
                       apify.items("linkedin_profile_posts", runs["linkedin_profile_posts"]))
        job["stage"] = "niche_describe"

    elif stage == "niche_describe":
        raw = profiles.folder(slug) / "raw"
        for name in ("linkedin_profile.json", "linkedin_posts.json"):
            store.ensure(raw / name)
        n = niche.describe(profiles.get(slug))
        log(f"Their niche: {n['niche_summary']}")
        job["name"] = profiles.get(slug).get("name") or job["name"]
        job["stage"] = "niche_sources"

    elif stage == "niche_sources":
        niche.load(profiles.get(slug))  # plans where to look for each pillar
        job["stage"] = "collect_start"

    elif stage == "collect_start":
        _, n, mix = pipeline.begin(slug, job["days"], log)
        data["mix"] = mix
        data["plan"] = collect.plan(n, job["days"], pipeline.only(mix))
        data["calls"] = [{"status": "pending"} for _ in data["plan"]["calls"]]
        job["stage"] = "collect_wait"

    elif stage == "collect_wait":
        if not _advance_scrapes(job):
            job.pop("step")
            _save_job(job)
            return "wait"
        results: List[Any] = []
        for i, (call, st) in enumerate(zip(data["plan"]["calls"], data["calls"])):
            path = JOBS / job["id"] / f"call_{i}.json"
            results.append(_read(path, []) if st["status"] == "done" else apify.ApifyError(st.get("error", "failed")))
        posts = collect.finish(data["plan"], results, log)
        data["folder"] = str(pipeline.save_posts(slug, posts, log))
        for i in range(len(data["calls"])):
            store.remove(JOBS / job["id"] / f"call_{i}.json")
        del data["plan"], data["calls"]
        job["stage"] = "drafts"

    elif stage == "drafts":
        folder = Path(data["folder"])
        store.ensure(folder / "posts.json")
        pipeline.write_drafts(slug, niche.load(profiles.get(slug)), folder, data["mix"], log)
        job["stage"] = "send"

    elif stage == "send":
        folder = Path(data["folder"])
        summary = pipeline.send(slug, niche.load(profiles.get(slug)), folder, _read(folder / "summary.json", {}), True, log)
        result = _read(folder / "ideas.json", {"ideas": []})
        job["ideas"] = [{"title": i["title"], "format": i["format"], "pillar": i["pillar"], "hook": (i["hooks"] or [""])[0]} for i in result["ideas"]]
        job["notion"] = summary.get("notion")
        job["status"] = "done"
        job["finished_at"] = datetime.now().isoformat(timespec="seconds")
        job["log"].append("Done.")

    job.pop("step", None)
    _save_job(job)
    return "heavy" if heavy else "light"


def _check(run_id: str) -> Optional[Dict[str, Any]]:
    """The Apify run, or None if Apify couldn't be reached just now (try again next tick)."""
    try:
        return apify.check(run_id)
    except (httpx.HTTPError, KeyError, ValueError):
        return None


def _advance_scrapes(job: Dict[str, Any]) -> bool:
    """Read finished scrapes and start waiting ones (a few at a time). True when every scrape is done or failed."""
    calls, states = job["data"]["plan"]["calls"], job["data"]["calls"]
    for i, (call, st) in enumerate(zip(calls, states)):
        if st["status"] != "running":
            continue
        run = _check(st["run"])
        if not run or not apify.finished(run):
            continue
        try:
            _write(JOBS / job["id"] / f"call_{i}.json", collect.parse(call, apify.items(call["key"], run)))
            st["status"] = "done"
        except apify.ApifyError as e:
            st.update(status="error", error=str(e))
    for call, st in zip(calls, states):
        if st["status"] == "pending" and sum(s["status"] == "running" for s in states) < APIFY_PARALLEL:
            try:
                st.update(status="running", run=apify.start(call["key"], call["input"], call["timeout_s"])["id"])
            except apify.ApifyError as e:
                st.update(status="error", error=str(e))
    _save_job(job)
    return all(s["status"] in ("done", "error") for s in states)


def _fail_job(job: Dict[str, Any], e: Exception) -> None:
    traceback.print_exc()
    job.pop("step", None)
    job.update(status="failed", error=friendly(e), finished_at=datetime.now().isoformat(timespec="seconds"))
    _save_job(job)
    if job.get("trigger") == "auto" and job.get("profile"):
        pipeline.mark_auto_attempt(job["profile"], error=job["error"])


def _start_due_auto_runs() -> bool:
    for p in profiles.all_profiles():
        if pipeline.auto_due(p):
            pipeline.mark_auto_attempt(p["slug"])
            start_job(p["linkedin_url"], 7, trigger="auto")
            return True
    return False


# ---------- Notion sync ----------

def sync_state() -> Dict[str, Any]:
    st = {"last": None, "log": [], "current": "", "requested": False, **_read(SYNC, {})}
    st["running"] = VISUAL.exists() or bool(st["current"])
    return st


def _save_sync(st: Dict[str, Any]) -> None:
    _write(SYNC, {k: st[k] for k in ("last", "log", "current", "requested")})
    store.push()


def request_sync() -> None:
    store.pull(max_age=0)
    st = sync_state()
    st["requested"] = True
    _save_sync(st)


def _sync_log(st: Dict[str, Any], who: str, lines: List[str]) -> None:
    if lines:
        st["log"] = ([f"{datetime.now().strftime('%d %b %H:%M')} · {who}"] + lines + st["log"])[:80]


def _scan() -> str:
    """The quick part of the sync for every profile; starts a picture for the first card that needs one."""
    st = sync_state()
    st["current"] = "Looking at the Notion boards…"
    _save_sync(st)
    started = False
    for p in profiles.all_profiles():
        who = p.get("name") or p["slug"]
        lines: List[str] = []
        try:
            _, pictures = approvals.scan(p["slug"], lines.append)
            if pictures and not started:
                page, redesign = pictures[0]
                _write(VISUAL, {**approvals.begin_visual(p, page, lines.append, redesign), "who": who})
                started = True
        except Exception as e:  # keep checking the other profiles
            traceback.print_exc()
            lines.append(friendly(e))
        _sync_log(st, who, lines)
    st.update(last=datetime.now().isoformat(timespec="seconds"), requested=False, current="")
    _save_sync(st)
    return "light" if started else "idle"


def _visual_step(allow_heavy: bool) -> str:
    if not allow_heavy:
        return "deferred"
    state = _read(VISUAL, None)
    if not state:
        return "idle"
    st = sync_state()
    lines: List[str] = []
    try:
        if state.get("step"):  # the last tick died during this stage
            if state["step"]["attempt"] >= 2:
                raise RuntimeError("Making the picture took longer than Vercel allows (5 minutes), twice")
        d = state["design"]
        state["step"] = {"stage": d["stage"], "attempt": (state.get("step") or {}).get("attempt", 0) + 1}
        _write(VISUAL, state)
        st["current"] = f"{state['who']}: making the picture for \"{d['idea']['title'][:60]}\" ({d['stage']})…"
        _save_sync(st)
        folder, v = Path(d["folder"]), d["version"]
        for name in (f"v{v}.html", f"v{v}.png", f"v{v}.gif", f"v{v - 1}.png"):
            store.ensure(folder / name)
        state = approvals.visual_step(state, lines.append)
        state.pop("step", None)
        if state.get("done"):
            store.remove(VISUAL)
        else:
            _write(VISUAL, state)
    except Exception as e:
        traceback.print_exc()
        try:
            approvals.fail_visual(state, e, lines.append)
        except Exception:
            traceback.print_exc()
            lines.append(f"The picture could not be made ({friendly(e)[:160]}).")
        store.remove(VISUAL)
    st["current"] = ""
    _sync_log(st, state.get("who", ""), lines)
    _save_sync(st)
    return "heavy"


def _sync_due() -> bool:
    if not notion.configured():
        return False
    st = sync_state()
    return st["requested"] or not st["last"] or (datetime.now() - datetime.fromisoformat(st["last"])).total_seconds() >= SYNC_EVERY_S


# ---------- the tick ----------

def _step(allow_heavy: bool) -> str:
    """Do the next piece of work: "light" or "heavy" (did something), "wait" (waiting on Apify), "deferred" (a slow
    step is next but this tick has no time left for it) or "idle" (nothing to do)."""
    job = active_job()
    if job:
        try:
            return _job_step(job, allow_heavy)
        except Exception as e:
            _fail_job(job, e)
            return "light"
    if _start_due_auto_runs():
        return "light"
    if VISUAL.exists():  # drafts runs go first; pictures don't compete with them for time
        return _visual_step(allow_heavy)
    if _sync_due():
        return _scan()
    return "idle"


def tick() -> Dict[str, Any]:
    """Do as much as fits in one request. "more": call again soon; "wait": waiting on scrapes."""
    token = store.acquire("worker", LOCK_TTL_S)
    if not token:
        return {"busy": True, "more": True}
    started = time.time()
    result = "idle"
    try:
        store.pull(max_age=0)
        while True:
            result = _step(allow_heavy=time.time() - started < HEAVY_START_S)
            store.push()
            if result == "wait" and time.time() - started < WAIT_IN_TICK_S:
                time.sleep(5)
                continue
            if result != "light" or time.time() - started > LIGHT_BUDGET_S:
                break
    finally:
        store.release("worker", token)
    return {"more": result in ("light", "heavy", "deferred", "wait"), "wait": result == "wait"}
