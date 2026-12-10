"""
The Notion Drafts board drives the app. Each card is one LinkedIn post.

  Idea → In Progress   Graphic or GIF: the picture is made (in the person's brand), added to the card under "Visual",
                       and the card moves to Review. Text Only: the card moves straight to Review.
  → Re-design          the picture was rejected: a new version is made from the card's Design Notes (and comments),
                       it replaces the old one, and the card moves back to Review.
  → Approved           it gets the next free LinkedIn slot (pillar-aware days) and moves to Scheduled.

`sync(slug)` does all three; the web app runs it every few minutes and `python -m linkedin_idea_generator sync-all` runs it once.
"""
import json
import mimetypes
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from urllib.parse import urlparse

import httpx

from linkedin_idea_generator import design, niche as niche_mod, pillars, profiles, store
from linkedin_idea_generator.config import settings
from linkedin_idea_generator.notion import (
    API, APPROVED, IN_PROGRESS, ON_CARD, REDESIGN, REVIEW, SOURCE_PLATFORMS, STATUSES, VERSION, VIEWS_VERSION, VISUAL,
    NotionError, _append, _block, _heading, _req, _rt, _text, pillar_options,
)

SCHEMA_VERSION = 4  # 4: Needs Changes column sits before Re-design
OLD_DESIGN_STATUS = "Ready To Pass To Design"
STALE_MINUTES = 20
# Formats from before the LinkedIn-only change
LEGACY_VISUAL = {"Carousel": "Graphic", "One-Pager": "Graphic", "Animated One-Pager": "GIF"}
DEFAULT_SCHEDULE = {"timezone": "Asia/Kolkata", "days": [0, 1, 2, 3, 4], "linkedin_times": ["09:00"],
                    "start_offset_days": 1, "horizon_days": 28, "pillar_days": {}}


# ---------- board schema ----------

def ensure_schema(profile: Dict[str, Any], niche: Optional[Dict[str, Any]] = None) -> None:
    """Bring an existing Drafts board up to date (safe to run repeatedly): Re-design column, LinkedIn formats,
    content pillars, Visual / Design Notes / Screenshot fields, and cards that show Date, Pillar, Format, Visual."""
    ids = profile["notion"]
    if ids.get("schema_version", 1) >= SCHEMA_VERSION:
        return
    niche = niche or niche_mod.load(profile)
    props = _req("GET", f"/databases/{ids['drafts_db']}")["properties"]

    def merged(existing: List[dict], wanted: List[Tuple[str, str]]) -> List[dict]:
        """Wanted options first, in order, then every other existing option (dropping one would clear it on old cards)."""
        by_name = {o["name"]: o for o in existing}
        out = [{"id": by_name[n]["id"], "name": n} if n in by_name else {"name": n, "color": c} for n, c in wanted]
        return out + [{"id": o["id"], "name": name} for name, o in by_name.items() if name not in dict(wanted)]

    update: Dict[str, Any] = {
        "Status": {"select": {"options": merged(props["Status"]["select"]["options"], STATUSES)}},
        "Format": {"select": {"options": merged(props["Format"]["select"]["options"], [(f, pillars.FORMAT_COLORS[f]) for f in pillars.FORMATS])}},
        "Pillar": {"select": {"options": merged((props.get("Pillar") or {}).get("select", {}).get("options", []),
                                                [(o["name"], o["color"]) for o in pillar_options(niche)])}},
    }
    if "Source Platforms" in props:
        update["Source Platforms"] = {"multi_select": {"options": merged(props["Source Platforms"]["multi_select"]["options"], SOURCE_PLATFORMS)}}
    if "Visual" not in props:
        update["Visual"] = {"select": {"options": [{"name": n, "color": c} for n, c in VISUAL]}}
    if "Design Notes" not in props:
        update["Design Notes"] = {"rich_text": {}}
    if "Screenshot" not in props:
        update["Screenshot"] = {"url": {}}
    _req("PATCH", f"/databases/{ids['drafts_db']}", {"properties": update})
    _retire_old_design_column(ids["drafts_db"])
    insp = _req("GET", f"/databases/{ids['inspiration_db']}")["properties"]
    insp_update: Dict[str, Any] = {"Platform": {"select": {"options": merged(insp["Platform"]["select"]["options"], SOURCE_PLATFORMS)}}}
    if "Pillar" not in insp:
        insp_update["Pillar"] = {"select": {"options": pillar_options(niche)}}
    if "Format" in insp and not any(o["name"] == "article" for o in insp["Format"]["select"]["options"]):
        insp_update["Format"] = {"select": {"options": merged(insp["Format"]["select"]["options"], [("article", "brown")])}}
    _req("PATCH", f"/databases/{ids['inspiration_db']}", {"properties": insp_update})
    _refresh_board_cards(ids["drafts_db"])
    ids["schema_version"] = SCHEMA_VERSION
    profiles.save(profile)


def _retire_old_design_column(drafts_db: str) -> None:
    """"Ready To Pass To Design" became "Re-design": move its cards over, then remove it. (The API ignores renames.)"""
    status = _req("GET", f"/databases/{drafts_db}")["properties"]["Status"]["select"]["options"]
    names = {o["name"] for o in status}
    if OLD_DESIGN_STATUS not in names:
        return
    if REDESIGN not in names:
        raise NotionError(f"Could not add the \"{REDESIGN}\" column to the Drafts board")
    for p in _query(drafts_db, {"property": "Status", "select": {"equals": OLD_DESIGN_STATUS}}):
        _req("PATCH", f"/pages/{p['id']}", {"properties": {"Status": {"select": {"name": REDESIGN}}}})
    _req("PATCH", f"/databases/{drafts_db}", {"properties": {"Status": {"select": {"options": [
        {"id": o["id"], "name": o["name"]} for o in status if o["name"] != OLD_DESIGN_STATUS]}}}})


def _refresh_board_cards(drafts_db: str) -> None:
    """Board cards show only Date, Pillar, Format and Visual."""
    try:
        db = _req("GET", f"/databases/{drafts_db}", version=VIEWS_VERSION)
        ds = db["data_sources"][0]["id"]
        pid = {n: p["id"] for n, p in _req("GET", f"/data_sources/{ds}", version=VIEWS_VERSION)["properties"].items()}
        card_props = [{"property_id": pid[n], "visible": True} for n in ON_CARD if n in pid] + \
                     [{"property_id": pid[n], "visible": False} for n in pid if n not in ON_CARD and n != "Name"]
        for ref in _req("GET", "/views", version=VIEWS_VERSION, params={"database_id": drafts_db}).get("results", []):
            v = _req("GET", f"/views/{ref['id']}", version=VIEWS_VERSION)
            if v.get("type") != "board":
                continue
            cfg = {"type": "board", "group_by": {"type": "select", "property_id": pid["Status"], "sort": {"type": "manual"}, "hide_empty_groups": False},
                   "properties": card_props}
            _req("PATCH", f"/views/{ref['id']}", {"configuration": cfg}, version=VIEWS_VERSION)
    except (NotionError, KeyError):
        pass  # cards may show a few extra fields; nothing breaks


# ---------- reading the board ----------

def _query(db_id: str, flt: Dict[str, Any]) -> List[Dict[str, Any]]:
    out, cursor = [], None
    while True:
        body: Dict[str, Any] = {"filter": flt, "page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        r = _req("POST", f"/databases/{db_id}/query", body)
        out += r["results"]
        if not r.get("has_more"):
            return out
        cursor = r["next_cursor"]


def _plain(rt: List[Dict[str, Any]]) -> str:
    return "".join(t.get("plain_text", "") for t in rt or [])


def _prop_text(page: Dict[str, Any], name: str) -> str:
    p = page["properties"].get(name) or {}
    t = p.get("type")
    if t == "title":
        return _plain(p["title"])
    if t == "rich_text":
        return _plain(p["rich_text"])
    if t == "select":
        return (p["select"] or {}).get("name", "")
    if t == "multi_select":
        return ", ".join(o["name"] for o in p["multi_select"])
    if t == "checkbox":
        return "yes" if p["checkbox"] else ""
    return ""


def _children(block_id: str) -> List[Dict[str, Any]]:
    out, cursor = [], None
    while True:
        r = _req("GET", f"/blocks/{block_id}/children", params={"start_cursor": cursor} if cursor else None)
        out += r["results"]
        if not r.get("has_more"):
            return out
        cursor = r["next_cursor"]


def read_idea(page: Dict[str, Any]) -> Dict[str, str]:
    """The draft as it now reads in Notion (the team may have edited it): sections by heading."""
    sections: Dict[str, List[str]] = {}
    current = "intro"
    for b in _children(page["id"]):
        kind = b["type"]
        text = _plain((b.get(kind) or {}).get("rich_text", []))
        if kind.startswith("heading_"):
            current = text.strip().lower()
        elif text:
            sections.setdefault(current, []).append(("- " if kind.endswith("list_item") else "") + text)
    s = lambda *keys: next(("\n\n".join(sections[k]) for k in keys if sections.get(k)), "")
    return {"title": _prop_text(page, "Name"), "format": _prop_text(page, "Format"), "pillar": _prop_text(page, "Pillar"),
            "angle": s("angle"), "why_now": s("why now"), "hooks": s("other hooks", "hooks"), "post": s("post", "script", "intro"),
            "cta": s("call to action"), "visual_brief": s("visual brief")}


def _feedback(page: Dict[str, Any]) -> str:
    notes = _prop_text(page, "Design Notes").strip()
    comments = []
    try:  # needs the integration's "Read comments" capability; skipped if not granted
        for c in _req("GET", "/comments", params={"block_id": page["id"], "page_size": 20}).get("results", [])[-5:]:
            comments.append(_plain(c.get("rich_text", [])).strip())
    except NotionError:
        pass
    parts = ([notes] if notes else []) + [f"Comment: {c}" for c in comments if c]
    return "\n".join(parts)


# ---------- making the picture ----------

def _upload(path: Path) -> str:
    """Upload a PNG or GIF to Notion and return the file upload id for an image block."""
    headers = {"Authorization": f"Bearer {settings.notion_token}", "Notion-Version": VERSION}
    ctype = mimetypes.guess_type(path.name)[0] or "image/png"
    created = httpx.post(f"{API}/file_uploads", headers={**headers, "Content-Type": "application/json"},
                         json={"filename": path.name, "content_type": ctype}, timeout=60)
    if created.status_code >= 400:
        raise NotionError(f"Notion file upload failed ({created.status_code}): {created.text[:200]}")
    fid = created.json()["id"]
    sent = httpx.post(f"{API}/file_uploads/{fid}/send", headers=headers, files={"file": (path.name, path.read_bytes(), ctype)}, timeout=180)
    if sent.status_code >= 400:
        raise NotionError(f"Notion file upload failed ({sent.status_code}): {sent.text[:200]}")
    return fid


def ensure_picture(path: Path) -> bool:
    """Put a card's picture (visuals/<page id>/vN.png or .gif) on this disk: from storage while it's being made, else
    from the Notion card, where the finished one lives. False if neither has it in that format."""
    if store.ensure(path):
        return True
    for b in _children(path.parent.name):
        if b["type"] != "image":
            continue
        url = (b["image"].get(b["image"]["type"]) or {}).get("url", "")
        if Path(urlparse(url).path).suffix.lower() != path.suffix:
            return False
        r = httpx.get(url, timeout=60, follow_redirects=True)
        r.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
        return True
    return False


def _replace_visual(page_id: str, new_blocks: List[dict]) -> None:
    """Swap whatever sits under the page's "Visual" heading (up to the next heading) for new_blocks."""
    blocks = _children(page_id)
    head = next((i for i, b in enumerate(blocks) if b["type"] == "heading_2" and _plain(b["heading_2"]["rich_text"]).strip().lower() == "visual"), None)
    if head is None:  # drafts from before the Visual section: add it under the first block
        anchor = blocks[0]["id"] if blocks else None
        new_blocks = [_heading("Visual")] + new_blocks
    else:
        anchor = blocks[head]["id"]
        for b in blocks[head + 1:]:
            if b["type"].startswith("heading_"):
                break
            _req("DELETE", f"/blocks/{b['id']}")
    body: Dict[str, Any] = {"children": new_blocks}
    if anchor:
        body["after"] = anchor
    _req("PATCH", f"/blocks/{page_id}/children", body)


def _folder(profile: Dict[str, Any], page: Dict[str, Any]) -> Path:
    return profiles.folder(profile["slug"]) / "visuals" / page["id"].replace("-", "")


def _meta(folder: Path) -> Dict[str, Any]:
    path = folder / "meta.json"
    return json.loads(path.read_text()) if path.exists() else {}


def _save_meta(folder: Path, **fields: Any) -> Dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    meta = {**_meta(folder), **fields}
    (folder / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    return meta


def _visual_format(fmt: str) -> Optional[str]:
    """Graphic or GIF if this format gets a picture, None for text posts."""
    return fmt if fmt in ("Graphic", "GIF") else LEGACY_VISUAL.get(fmt)


def begin_visual(profile: Dict[str, Any], page: Dict[str, Any], log: Callable[[str], None], redesign: bool = False) -> Dict[str, Any]:
    """Mark the card as Making and return the state that visual_step() advances one stage at a time."""
    slug = profile["slug"]
    idea = read_idea(page)
    fmt = _visual_format(idea["format"]) or "Graphic"  # a text post sent to Re-design gets a graphic
    folder = _folder(profile, page)
    meta = _meta(folder)
    version = meta.get("version", 0) + 1
    feedback = _feedback(page) if redesign else ""
    props: Dict[str, Any] = {"Visual": {"select": {"name": "Making"}}}
    if fmt != idea["format"]:
        props["Format"] = {"select": {"name": fmt}}
    _req("PATCH", f"/pages/{page['id']}", {"properties": props})
    _save_meta(folder, idea_title=idea["title"], pillar=idea["pillar"], format=fmt, notion_url=page.get("url", ""), status="making",
               making_version=version, started_at=datetime.now().isoformat(timespec="seconds"), error="")
    log(f"{'Re-designing' if redesign else 'Making'} the {'GIF' if fmt == 'GIF' else 'picture'} for \"{idea['title'][:60]}\" (about 2 to 4 minutes)…")
    previous, prev_png = None, ""
    if redesign and version > 1 and (folder / f"v{version - 1}.json").exists():
        previous = json.loads((folder / f"v{version - 1}.json").read_text())["design"]
        if ensure_picture(folder / f"v{version - 1}.png"):
            prev_png = str(folder / f"v{version - 1}.png")
    return {"profile": slug, "page_id": page["id"], "redesign": redesign, "history": meta.get("history", []),
            "design": {"slug": slug, "idea": idea, "fmt": fmt, "folder": str(folder), "version": version, "previous": previous,
                       "feedback": feedback, "previous_png": prev_png, "stage": "design"}}


def visual_step(state: Dict[str, Any], log: Callable[[str], None]) -> Dict[str, Any]:
    """One stage of the picture; the last one puts it on the card and moves the card to Review. state["done"] at the end."""
    d = state["design"]
    if d["stage"] != "done":
        return {**state, "design": design.make_step(d, log)}
    folder, version, fmt, feedback = Path(d["folder"]), d["version"], d["fmt"], d["feedback"]
    main = folder / (d["out"]["gif"] or d["out"]["png"])
    log("Adding it to the card in Notion…")
    stamp = datetime.now().strftime("%d %b %Y, %H:%M")
    caption = f"Version {version} · {fmt} · made {stamp}" + (f" · from your notes: {feedback[:300]}" if feedback else "")
    _replace_visual(state["page_id"], [
        {"object": "block", "type": "image", "image": {"type": "file_upload", "file_upload": {"id": _upload(main)}}},
        _block("paragraph", caption), _block("paragraph", "Alt text for LinkedIn: " + d["design"].get("alt_text", "")),
    ])
    props = {"Visual": {"select": {"name": "Ready"}}, "Status": {"select": {"name": REVIEW}}}
    if state["redesign"] and feedback:
        props["Design Notes"] = _rt("")  # used; clear so the next round starts fresh
    _req("PATCH", f"/pages/{state['page_id']}", {"properties": props})
    _save_meta(folder, status="ready", version=version, file=main.name, png=d["out"]["png"], ready_at=datetime.now().isoformat(timespec="seconds"),
               history=state["history"] + [{"version": version, "feedback": feedback, "at": stamp}])
    store.forget([p for p in folder.iterdir() if p.suffix in (".png", ".gif", ".html")])  # it's on the card now
    log(f"Done: the {'GIF' if fmt == 'GIF' else 'picture'} is on the card, which is now in \"{REVIEW}\".")
    return {**state, "done": True}


def fail_visual(state: Dict[str, Any], e: Exception, log: Callable[[str], None]) -> None:
    """Keep the card where it is; retry only after someone touches it."""
    failed = _req("PATCH", f"/pages/{state['page_id']}", {"properties": {"Visual": {"select": {"name": "Failed"}}}})
    _save_meta(Path(state["design"]["folder"]), status="failed", error=str(e)[:300], failed_edit=failed.get("last_edited_time", ""))
    log(f"The picture could not be made ({str(e)[:160]}). Move the card again to retry.")


def make_visual(profile: Dict[str, Any], page: Dict[str, Any], log: Callable[[str], None], redesign: bool = False) -> bool:
    state = begin_visual(profile, page, log, redesign)
    try:
        while not state.get("done"):
            state = visual_step(state, log)
        return True
    except Exception as e:
        fail_visual(state, e, log)
        return False


def _due(profile: Dict[str, Any], page: Dict[str, Any], redesign: bool) -> bool:
    """Should this card get a (new) picture now?"""
    visual = _prop_text(page, "Visual")
    meta = _meta(_folder(profile, page))
    if visual == "Making":
        started = meta.get("started_at")
        return not started or datetime.fromisoformat(started) < datetime.now() - timedelta(minutes=STALE_MINUTES)
    if visual == "Failed":
        return page.get("last_edited_time", "") > meta.get("failed_edit", "")
    return True if redesign else visual in ("", "Not needed")


# ---------- scheduling ----------

def plan_slots(pages: List[Dict[str, Any]], taken: set, cfg: Dict[str, Any], today: date) -> List[Tuple[Dict[str, Any], datetime]]:
    """Oldest approval first: each card gets the earliest free LinkedIn slot on an allowed weekday, preferring its
    pillar's days (e.g. Authority on Wednesdays). One post per day; with several linkedin_times the day picks one, so
    posts on nearby days go out at different times."""
    tz = ZoneInfo(cfg["timezone"])
    out = []
    for page in sorted(pages, key=lambda p: p.get("created_time", "")):
        preferred = (cfg.get("pillar_days") or {}).get(_prop_text(page, "Pillar"))
        slot = None
        for days in ([preferred, cfg["days"]] if preferred else [cfg["days"]]):
            day = today + timedelta(days=cfg["start_offset_days"])
            for _ in range(cfg["horizon_days"]):
                if day.weekday() in cfg["days"] and day.weekday() in days and not any(k[1] == day.isoformat() for k in taken):
                    times = cfg["linkedin_times"]
                    t = times[day.toordinal() * 5 % len(times)]  # steps through the times in a shuffled order
                    hh, mm = map(int, t.split(":"))
                    slot = datetime.combine(day, time(hh, mm), tzinfo=tz)
                    taken.add(("LinkedIn", day.isoformat(), t))
                    break
                day += timedelta(days=1)
            if slot:
                break
        if slot:
            out.append((page, slot))
    return out


def _taken_slots(drafts_db: str, cfg: Dict[str, Any]) -> set:
    taken = set()
    tz = ZoneInfo(cfg["timezone"])
    for st in ("Scheduled", "Published"):
        for p in _query(drafts_db, {"property": "Status", "select": {"equals": st}}):
            d = (p["properties"].get("Date") or {}).get("date") or {}
            start = d.get("start")
            if not start or "T" not in start:
                continue
            dt = datetime.fromisoformat(start)
            dt = dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=ZoneInfo(d.get("time_zone") or cfg["timezone"]))
            taken.add(("LinkedIn", dt.date().isoformat(), dt.strftime("%H:%M")))
    return taken


def schedule_config(profile: Dict[str, Any]) -> Dict[str, Any]:
    return {**DEFAULT_SCHEDULE, **(profile.get("schedule") or {})}


def schedule_approved(profile: Dict[str, Any], log: Callable[[str], None]) -> int:
    ids = profile["notion"]
    cfg = schedule_config(profile)
    approved = _query(ids["drafts_db"], {"property": "Status", "select": {"equals": APPROVED}})
    if not approved:
        return 0
    plan = plan_slots(approved, _taken_slots(ids["drafts_db"], cfg), cfg, datetime.now(ZoneInfo(cfg["timezone"])).date())
    for page, slot in plan:
        _req("PATCH", f"/pages/{page['id']}", {"properties": {
            "Status": {"select": {"name": "Scheduled"}},
            "Date": {"date": {"start": slot.strftime("%Y-%m-%dT%H:%M:00"), "time_zone": cfg["timezone"]}}}})
        log(f"Scheduled for {slot.strftime('%A %d %b at %H:%M')}: \"{_prop_text(page, 'Name')[:60]}\" ({_prop_text(page, 'Pillar') or 'post'})")
    if len(plan) < len(approved):
        log(f"{len(approved) - len(plan)} approved post(s) could not fit in the next {cfg['horizon_days']} days; they stay in Approved.")
    return len(plan)


# ---------- the sync ----------

def scan(slug: str, log: Callable[[str], None] = print) -> Tuple[Dict[str, int], List[Tuple[Dict[str, Any], bool]]]:
    """The quick part of the sync: text posts to Review and approved posts scheduled. Returns the counts and the cards
    that need a (new) picture, as (page, redesign)."""
    profile = profiles.get(slug)
    if not (profile.get("notion") or {}).get("drafts_db"):
        return {"to_review": 0, "scheduled": 0}, []
    ensure_schema(profile)
    db = profile["notion"]["drafts_db"]
    to_review = 0
    pictures: List[Tuple[Dict[str, Any], bool]] = []
    for page in _query(db, {"property": "Status", "select": {"equals": IN_PROGRESS}}):
        if _prop_text(page, "Repurposed"):
            continue  # an idea already turned into posts before the LinkedIn-only change
        if _visual_format(_prop_text(page, "Format")) is None:
            _req("PATCH", f"/pages/{page['id']}", {"properties": {"Visual": {"select": {"name": "Not needed"}}, "Status": {"select": {"name": REVIEW}}}})
            log(f"Text post moved to \"{REVIEW}\": \"{_prop_text(page, 'Name')[:60]}\"")
            to_review += 1
        elif _due(profile, page, redesign=False):
            pictures.append((page, False))
    for page in _query(db, {"property": "Status", "select": {"equals": REDESIGN}}):
        if _due(profile, page, redesign=True):
            pictures.append((page, True))
    scheduled = schedule_approved(profile, log)
    return {"to_review": to_review, "scheduled": scheduled}, pictures


def sync(slug: str, log: Callable[[str], None] = print) -> Dict[str, int]:
    counts, pictures = scan(slug, log)
    visuals = sum(make_visual(profiles.get(slug), page, log, redesign) for page, redesign in pictures)
    return {"visuals": visuals, **counts}
