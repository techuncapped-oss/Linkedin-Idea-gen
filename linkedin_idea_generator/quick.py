"""
A whole drafts run inside one request, for Vercel (a request there can't leave work running in the background).

  LinkedIn URL → (new person: read their profile and posts, describe the niche) → search the week's posts and news
  → write the drafts → Notion

With the database (store.py) the person, their niche and their runs are saved; without it the browser remembers the
niche and pillar history for the next run. Their Notion board is found by its name if the app doesn't know it. Everything has a time budget so the run finishes inside
Vercel's 5-minute limit: slow searches are stopped early and the inspiration rows are skipped if time runs out.
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from linkedin_idea_generator import approvals, collect, design, linkedin, niche, notion, pillars, pipeline, profiles, store
from linkedin_idea_generator.apify import run_actor
from linkedin_idea_generator.config import settings

BUDGET_S = 270  # Vercel stops a request at 300 seconds
WRITE_S = 130  # kept back for writing the drafts and adding them to Notion


def run(url: str, days: int = 7, niche_in: Optional[Dict[str, Any]] = None, history: Optional[Dict[str, int]] = None,
        log: Callable[[str], None] = print) -> Dict[str, Any]:
    deadline = time.time() + BUDGET_S
    handle = profiles.handle_from_url(url)
    profile = next((p for p in profiles.all_profiles() if profiles.handle_from_url(p["linkedin_url"]) == handle), None) or profiles.create_unique(url)
    slug = profile["slug"]
    if niche_in and niche_in.get("founder"):
        niche.save(slug, niche_in)
    if not niche.niche_path(slug).exists():
        log("New person: reading their LinkedIn profile and recent posts…")
        inputs = niche.scrape_inputs(profile)
        with ThreadPoolExecutor(max_workers=2) as pool:
            got = {k: pool.submit(run_actor, k, inp, timeout_s=90) for k, inp in inputs.items()}
            niche.save_raw(profile, got["linkedin_profile"].result(), got["linkedin_profile_posts"].result())
        n = niche.describe(profile)
        log(f"Their niche: {n['niche_summary']}")
    profile = profiles.get(slug)
    n = niche.load(profile, plan=not settings.fast)
    name = n["founder"]["name"]
    if not profile.get("name"):  # e.g. a niche the browser remembered: the person was never named
        profile["name"] = name
        profiles.save(profile)

    names = pillars.names(n)
    past = pillars.history(slug, names)  # saved runs; the browser's count when nothing is saved
    past = {k: max(past.get(k, 0), (history or {}).get(k, 0)) for k in names}
    mix = pillars.mix(pillars.for_niche(n), past, profile.get("ideas_per_run", pillars.IDEAS_PER_RUN))
    log(f"{name}: this week's drafts will be " + ", ".join(f"{v} {k}" for k, v in mix.items() if v) + ".")
    log(f"Looking for the best posts and news from the last {days} days (LinkedIn, X, Reddit, Google News)…")
    plan_ = collect.plan(n, days, pipeline.only(mix))
    posts = collect.collect_until(plan_, max(time.time() + 45, deadline - WRITE_S), log)
    folder = pipeline.save_posts(slug, posts, log)
    summary = pipeline.write_drafts(slug, n, folder, mix, log)

    if notion.configured():
        if not (profile.get("notion") or {}).get("drafts_db"):
            found = notion.find_workspace(name)
            if found:
                profile["notion"] = found
                profiles.save(profile)
        summary = pipeline.send(slug, n, folder, summary, True, log, deadline=deadline)
    result = json.loads((folder / "ideas.json").read_text())
    store.push()  # save the person, niche and run now: a streamed request's middleware has already finished
    new_history = {k: past.get(k, 0) + mix.get(k, 0) for k in names}
    return {"name": name, "url": profiles.normalise_url(url), "niche": n, "history": new_history,
            "ideas": [{"title": i["title"], "format": i["format"], "pillar": i["pillar"], "hook": (i["hooks"] or [""])[0]} for i in result["ideas"]],
            "notion": summary.get("notion"), "date": date.today().isoformat()}


def sync(pictures_note: bool = False, slug: str = "", name: str = "") -> Dict[str, Any]:
    """The Notion check in one request, for every board under the parent page (or only one person's: slug or name):
    Text Only cards in In Progress move to Review, Approved cards get the next posting slot, and, when a hosted
    browser is set up (BROWSER_WS_ENDPOINT), one Graphic or GIF card gets its picture. Without one, cards waiting for a
    picture are only counted (pictures_note: say so in the log)."""
    tz = ZoneInfo(approvals.DEFAULT_SCHEDULE["timezone"])
    stamp = datetime.now(tz).strftime("%d %b %H:%M")
    log: List[str] = []
    people = profiles.all_profiles()
    known = {(p.get("notion") or {}).get("page_id", "").replace("-", ""): p["slug"] for p in people}
    one = next((p for p in people if slug and p["slug"] == slug and (p.get("notion") or {}).get("drafts_db")), None)
    if one:  # one saved person: their board is known, no need to list every board
        boards = [(one.get("name") or slug, one["notion"])]
    else:
        boards = [(n, ids) for n, ids in notion.all_workspaces() if not (slug or name) or n == name]
    only_one = bool(slug or name)
    made_picture = False
    slug_wanted = slug
    for name, ids in boards:
        slug = known.get(ids["page_id"].replace("-", ""))
        temporary = not slug  # a board the app has no person for: checked, but not saved as a person
        if temporary:
            slug = "_board-" + profiles._slug(name)
            profiles.folder(slug).mkdir(parents=True, exist_ok=True)
            profiles.save({"slug": slug, "name": name, "linkedin_url": "", "notion": {**ids, "schema_version": approvals.SCHEMA_VERSION}})
        lines: List[str] = []
        try:
            _, waiting = approvals.scan(slug, lines.append)
            if waiting and design.REMOTE_BROWSER and not made_picture:
                page, redesign = waiting[0]  # one picture per check keeps it inside Vercel's 5 minutes
                approvals.make_visual(profiles.get(slug), page, lines.append, redesign)
                made_picture = True
                if len(waiting) > 1:
                    lines.append(f"{len(waiting) - 1} more card(s) waiting for a picture: the next checks make them.")
            elif waiting and pictures_note and not design.REMOTE_BROWSER:
                lines.append(f"{len(waiting)} Graphic or GIF card(s) in In Progress or Re-design are waiting for a picture. "
                             "Pictures can't be made online until a hosted browser is set up (BROWSER_WS_ENDPOINT); "
                             "the app on your computer makes them.")
            if only_one and not lines:
                lines.append("Nothing to do: no Text Only cards in In Progress and nothing in Approved.")
        except Exception as e:  # keep checking the other boards
            from linkedin_idea_generator.worker import friendly
            lines.append(friendly(e))
        if temporary:
            import shutil
            shutil.rmtree(profiles.folder(slug), ignore_errors=True)
        if lines:
            log = [f"{stamp} · {name}"] + lines + log
    if linkedin.configured():  # cards whose time has come go out on LinkedIn (connected people only)
        posted: List[str] = []
        try:
            linkedin.publish_due(posted.append, slug=slug_wanted if one else "")
        except Exception as e:
            from linkedin_idea_generator.worker import friendly
            posted.append(f"LinkedIn: {friendly(e)}")
        if posted:
            log = [f"{stamp} · LinkedIn"] + posted + log
    if only_one and not boards:
        log = [f"{stamp} · {name or slug_wanted}", "No Notion board yet: click Make drafts now first."]
    return {"last": datetime.now(tz).isoformat(timespec="seconds"), "running": False, "log": log, "current": "", "every_minutes": 2}


def auto_run() -> Dict[str, Any]:
    """The daily cron: make drafts for one person whose weekly Auto is due (needs the database to know who)."""
    if not store.enabled():
        return {"idle": True}
    token = store.acquire("auto", 330)
    if not token:
        return {"busy": True}
    try:
        for p in profiles.all_profiles():
            if p.get("linkedin_url") and pipeline.auto_due(p):
                pipeline.mark_auto_attempt(p["slug"])
                try:
                    out = run(p["linkedin_url"])
                    return {"ran": p["slug"], "ideas": len(out["ideas"])}
                except Exception as e:
                    from linkedin_idea_generator.worker import friendly
                    pipeline.mark_auto_attempt(p["slug"], error=friendly(e))
                    return {"failed": p["slug"]}
                finally:
                    store.push()
        return {"idle": True}
    finally:
        store.release("auto", token)
