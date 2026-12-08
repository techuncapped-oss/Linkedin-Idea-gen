"""
A whole drafts run inside one request, for Vercel: nothing is kept on the server between requests.

  LinkedIn URL → (new person: read their profile and posts, describe the niche) → search the week's posts and news
  → write the drafts → Notion

The person's niche and pillar history come from the browser (it remembers them for the next run), and their Notion
board is found by its name, so no database is needed. Everything has a time budget so the run finishes inside
Vercel's 5-minute limit: slow searches are stopped early and the inspiration rows are skipped if time runs out.
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any, Callable, Dict, Optional

from linkedin_idea_generator import collect, niche, notion, pillars, pipeline, profiles
from linkedin_idea_generator.apify import run_actor
from linkedin_idea_generator.config import settings

BUDGET_S = 270  # Vercel stops a request at 300 seconds
WRITE_S = 130  # kept back for writing the drafts and adding them to Notion


def run(url: str, days: int = 7, niche_in: Optional[Dict[str, Any]] = None, history: Optional[Dict[str, int]] = None,
        log: Callable[[str], None] = print) -> Dict[str, Any]:
    deadline = time.time() + BUDGET_S
    handle = profiles.handle_from_url(url)
    profile = next((p for p in profiles.all_profiles() if profiles.handle_from_url(p["linkedin_url"]) == handle), None) or profiles.create(url)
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

    mix = pillars.mix(pillars.for_niche(n), history or {}, profile.get("ideas_per_run", pillars.IDEAS_PER_RUN))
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
    new_history = dict(history or {})
    for k, v in mix.items():
        new_history[k] = new_history.get(k, 0) + v
    return {"name": name, "url": profiles.normalise_url(url), "niche": n, "history": new_history,
            "ideas": [{"title": i["title"], "format": i["format"], "pillar": i["pillar"], "hook": (i["hooks"] or [""])[0]} for i in result["ideas"]],
            "notion": summary.get("notion"), "date": date.today().isoformat()}
