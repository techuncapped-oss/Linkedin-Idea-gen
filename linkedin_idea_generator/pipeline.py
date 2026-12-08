"""One full run for a profile: niche → this run's pillar split → collect per pillar → LinkedIn drafts → Notion (+ Sheets)
→ local copy. Also the weekly Auto schedule: when a profile's Auto is on, a run starts once a week by itself."""
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from zoneinfo import ZoneInfo

from linkedin_idea_generator import collect, ideas, niche, notion, pillars, profiles, sheets
from linkedin_idea_generator.config import settings

AUTO_DEFAULT = {"enabled": False, "weekday": 0, "time": "08:00"}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def publish(slug: str, run_folder: str = "", log: Callable[[str], None] = print) -> Dict[str, Any]:
    """Send an existing run's drafts to Notion (and Sheets) without scraping again. Defaults to the latest run."""
    profile = profiles.get(slug)
    n = niche.load(profile)
    runs = sorted(p for p in (profiles.folder(slug) / "runs").glob("*") if (p / "ideas.json").exists())
    folder = (profiles.folder(slug) / "runs" / run_folder) if run_folder else (runs[-1] if runs else None)
    if not folder or not (folder / "ideas.json").exists():
        raise RuntimeError("No finished run to publish. Run: python -m linkedin_idea_generator run " + slug)
    result = json.loads((folder / "ideas.json").read_text())
    if not notion.configured():
        raise RuntimeError("Set NOTION_TOKEN and NOTION_PARENT_PAGE_ID in .env first")
    run_day = date.fromisoformat(folder.name[:10])
    log(f"Publishing {folder.name} to Notion…")
    out: Dict[str, Any] = {"notion": notion.write_run(profile, n, result, run_day)}
    if sheets.configured():
        out["sheet_rows"] = sheets.write_run(slug, result, run_day)
    return out


def run(slug: str, days: int = 7, write_notion: bool = True, log: Callable[[str], None] = print) -> Dict[str, Any]:
    profile, n, mix = begin(slug, days, log)
    posts = collect.collect(n, days=days, log=log, only=only(mix))
    folder = save_posts(slug, posts, log)
    summary = write_drafts(slug, n, folder, mix, log)
    return send(slug, n, folder, summary, write_notion, log)


# The stages of a run, also used one per request by the worker on Vercel.

def begin(slug: str, days: int, log: Callable[[str], None] = print):
    profile = profiles.get(slug)
    n = niche.load(profile)
    mix = pillars.plan(slug, n, profile.get("ideas_per_run", pillars.IDEAS_PER_RUN))
    log(f"{n['founder']['name']}: this week's drafts will be " + ", ".join(f"{v} {k}" for k, v in mix.items() if v) + ".")
    log(f"Looking for the best posts and news from the last {days} days (LinkedIn, X, Reddit, Google News)…")
    return profile, n, mix


def only(mix: Dict[str, int]) -> set:
    return {k for k, v in mix.items() if v}


def save_posts(slug: str, posts: list, log: Callable[[str], None] = print) -> Path:
    log(f"  {len(posts)} posts and articles after removing duplicates")
    folder = profiles.folder(slug) / "runs" / datetime.now().strftime("%Y-%m-%d_%H%M")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "posts.json").write_text(json.dumps(posts, indent=1, ensure_ascii=False))  # saved first: scraping costs credit
    return folder


def write_drafts(slug: str, n: Dict[str, Any], folder: Path, mix: Dict[str, int], log: Callable[[str], None] = print) -> Dict[str, Any]:
    posts = json.loads((folder / "posts.json").read_text())
    candidates = ideas.pick_candidates(posts, mix)
    if not any(candidates.values()):
        raise RuntimeError("No posts found. Check the searches in niche.json or try a longer time window.")
    log(f"Writing {sum(mix.values())} LinkedIn drafts in {n['founder']['name'].split(' ')[0]}'s voice (about {'1 to 2' if settings.fast else '3'} minutes)…")
    result = ideas.generate(slug, n, candidates, mix)
    (folder / "ideas.json").write_text(ideas.dump(result))
    (folder / "ideas.md").write_text(ideas.to_markdown(n, result))
    summary: Dict[str, Any] = {"folder": str(folder), "ideas": [i["title"] for i in result["ideas"]], "mix": mix,
                               "relevant_sources": sum(1 for c in result["candidates"] if c.get("relevant"))}
    (folder / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def send(slug: str, n: Dict[str, Any], folder: Path, summary: Dict[str, Any], write_notion: bool = True,
         log: Callable[[str], None] = print, deadline: Optional[float] = None) -> Dict[str, Any]:
    """Drafts to Notion (and Sheets)."""
    result = json.loads((folder / "ideas.json").read_text())
    today = date.today()
    if write_notion and notion.configured():
        log("Adding the drafts to Notion…")
        summary["notion"] = notion.write_run(profiles.get(slug), n, result, today, deadline)
    elif write_notion:
        log("Notion is not set up yet (NOTION_TOKEN / NOTION_PARENT_PAGE_ID); saved on this computer only.")
    if sheets.configured():
        log("Logging to Google Sheets…")
        summary["sheet_rows"] = sheets.write_run(slug, result, today)
    (folder / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


# ---------- weekly Auto ----------

def auto_settings(profile: Dict[str, Any]) -> Dict[str, Any]:
    return {**AUTO_DEFAULT, **(profile.get("auto") or {})}


def _tz(profile: Dict[str, Any]):
    """Auto runs on this computer's clock (the app runs here), whatever timezone the posting schedule uses. On Vercel
    the clock is UTC, so it uses the posting schedule's timezone instead."""
    if os.getenv("VERCEL"):
        from linkedin_idea_generator.approvals import schedule_config
        return ZoneInfo(schedule_config(profile)["timezone"])
    return datetime.now().astimezone().tzinfo


def _slot(profile: Dict[str, Any], now: datetime, weeks_ahead: int = 0) -> datetime:
    a = auto_settings(profile)
    hh, mm = map(int, a["time"].split(":"))
    monday = (now - timedelta(days=now.weekday())).date()
    return datetime(monday.year, monday.month, monday.day, hh, mm, tzinfo=now.tzinfo) + timedelta(days=a["weekday"] + 7 * weeks_ahead)


def last_run_at(profile: Dict[str, Any]) -> Optional[datetime]:
    runs = sorted(p.name for p in (profiles.folder(profile["slug"]) / "runs").glob("*") if (p / "ideas.json").exists())
    if not runs:
        return None
    return datetime.strptime(runs[-1], "%Y-%m-%d_%H%M").astimezone()


def next_auto(profile: Dict[str, Any], now: Optional[datetime] = None) -> Optional[datetime]:
    if not auto_settings(profile)["enabled"]:
        return None
    now = now or datetime.now(_tz(profile))
    slot = _slot(profile, now)
    return slot if slot > now or auto_due(profile, now) else _slot(profile, now, 1)


def auto_due(profile: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Auto is on, this week's time has passed, and nothing ran (or was attempted) since then. If the app was closed at
    that time, the run happens as soon as it is open again."""
    a = auto_settings(profile)
    if not a["enabled"]:
        return False
    now = now or datetime.now(_tz(profile))
    slot = _slot(profile, now)
    if slot > now:
        return False
    seen = [datetime.fromisoformat(a[k]) for k in ("last_attempt", "enabled_at") if a.get(k)]
    if last_run_at(profile):
        seen.append(last_run_at(profile))
    return not any(s >= slot for s in seen)


def set_auto(slug: str, enabled: bool, weekday: Optional[int] = None) -> Dict[str, Any]:
    profile = profiles.get(slug)
    a = auto_settings(profile)
    if weekday is not None:
        a["weekday"] = max(0, min(6, int(weekday)))
    if enabled and (not a["enabled"] or weekday is not None):  # the first automatic run is the next weekly time, not right now
        a["enabled_at"] = datetime.now(_tz(profile)).isoformat(timespec="seconds")
    a["enabled"] = enabled
    profile["auto"] = a
    profiles.save(profile)
    return profile


def mark_auto_attempt(slug: str, error: str = "") -> None:
    profile = profiles.get(slug)
    a = auto_settings(profile)
    if error:
        a["last_error"] = error[:300]
    else:
        a["last_attempt"] = datetime.now(_tz(profile)).isoformat(timespec="seconds")
        a["last_error"] = ""
    profile["auto"] = a
    profiles.save(profile)
