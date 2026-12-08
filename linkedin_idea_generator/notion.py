"""
Notion output. For each profile, under NOTION_PARENT_PAGE_ID:

  <Name> · Content Engine (page)
    ├─ Niche profile (blocks on the page itself)
    ├─ Drafts (database: Posts board by Status, Calendar, Table; cards show Date, Pillar, Format and Visual)
    ├─ Inspiration (database of captured outlier posts and news, linked to the drafts they inspired)
    └─ Week of <date> (one brief page per run with the trends)

Every draft is one LinkedIn post: Pillar (Newsjacking, Authority, Conversion, Personal), Format (Text Only, Graphic,
GIF). The board columns drive the app (see approvals.py). Views use the Notion views API (Notion-Version 2026-03-11).
"""
import os
import re
import time
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import httpx

from linkedin_idea_generator import pillars, profiles
from linkedin_idea_generator.config import settings
from linkedin_idea_generator.ideas import FORMATS, source_label

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"
VIEWS_VERSION = "2026-03-11"
REVIEWER = os.getenv("REVIEWER_NAME", "Zoya")
IN_PROGRESS, REDESIGN, REVIEW, APPROVED = "In Progress", "Re-design", f"Review ({REVIEWER})", "Approved"
STATUSES = [("Idea", "default"), (IN_PROGRESS, "gray"), ("Needs Changes", "purple"), (REDESIGN, "pink"), (REVIEW, "red"),
            (APPROVED, "blue"), ("Scheduled", "yellow"), ("Published", "green")]
VISUAL = [("Not needed", "gray"), ("Making", "yellow"), ("Ready", "green"), ("Failed", "red")]
SOURCE_PLATFORMS = [("LinkedIn", "blue"), ("X", "gray"), ("Reddit", "orange"), ("News", "brown")]
ON_CARD = ["Date", "Pillar", "Format", "Visual"]
COLORS = ["blue", "green", "orange", "pink", "purple", "yellow", "red", "brown", "gray"]


class NotionError(RuntimeError):
    pass


def configured() -> bool:
    return bool(settings.notion_token and settings.notion_parent_page_id)


def _page_id(raw: str) -> str:
    """Accept a page URL or id; return the 32-hex id."""
    m = re.findall(r"[0-9a-f]{32}", raw.replace("-", "").lower())
    if not m:
        raise NotionError("NOTION_PARENT_PAGE_ID must be a Notion page URL or id")
    return m[-1]


def _req(method: str, path: str, body: Optional[dict] = None, version: str = VERSION, params: Optional[dict] = None) -> dict:
    r = httpx.request(method, f"{API}{path}", json=body, params=params, timeout=60, headers={
        "Authorization": f"Bearer {settings.notion_token}", "Notion-Version": version, "Content-Type": "application/json"})
    if r.status_code >= 400:
        hint = ""
        if r.status_code == 404:
            hint = " (share the parent page with your Notion integration: page menu > Connections)"
        raise NotionError(f"Notion {method} {path} failed ({r.status_code}): {r.text[:300]}{hint}")
    return r.json()


# ---------- block helpers ----------

def _text(s: str, link: Optional[str] = None, bold: bool = False) -> List[dict]:
    s = s or ""
    chunks = [s[i:i + 1900] for i in range(0, len(s), 1900)] or [""]
    return [{"type": "text", "text": {"content": c, **({"link": {"url": link}} if link else {})}, "annotations": {"bold": bold}} for c in chunks]


def _block(kind: str, text: str = "", **extra) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": _text(text), **extra}}


def _paragraphs(text: str) -> List[dict]:
    return [_block("paragraph", part.strip()) for part in re.split(r"\n\s*\n", text or "") if part.strip()]


def _heading(text: str, level: int = 2) -> dict:
    return _block(f"heading_{level}", text)


def _bullets(items: List[str]) -> List[dict]:
    return [_block("bulleted_list_item", i) for i in items if i]


def _link_bullet(label: str, url: str) -> dict:
    return {"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": _text(label, link=url)}}


def _append(block_id: str, children: List[dict]) -> None:
    for i in range(0, len(children), 90):
        _req("PATCH", f"/blocks/{block_id}/children", {"children": children[i:i + 90]})


def _opt(name: str) -> str:
    return name.replace(",", "")[:100]  # Notion select options can't contain commas


def _rt(s: str) -> dict:
    return {"rich_text": _text(str(s or "")[:1990])}


# ---------- workspace setup ----------

def _niche_blocks(niche: Dict[str, Any]) -> List[dict]:
    blocks = [_heading("Niche profile"), *_paragraphs(niche["niche_summary"]), _heading("Audience", 3), *_paragraphs(niche["audience"]),
              _heading("Content pillars", 3)]
    for p in pillars.for_niche(niche):
        blocks.append(_block("bulleted_list_item", f"{p['name']} ({round(p['share'] * 100)}%): {p['job']}"))
    blocks.append(_heading("What the generator watches (for ideas only; everything is written for LinkedIn)", 3))
    for s in niche.get("pillar_sources", []):
        bits = [("LinkedIn", s.get("linkedin_queries")), ("X", s.get("x_queries")), ("X accounts", ["@" + h.lstrip("@") for h in s.get("x_accounts", [])]),
                ("Reddit", ["r/" + r for r in s.get("subreddits", [])]), ("News", s.get("news_queries"))]
        blocks.append(_block("bulleted_list_item", f"{s['pillar']}: " + " · ".join(f"{k}: {', '.join(v[:6])}" for k, v in bits if v)))
    blocks.append(_block("paragraph", "Edit data/profiles/<slug>/niche.json to change these."))
    return blocks


def ensure_workspace(profile: Dict[str, Any], niche: Dict[str, Any]) -> Dict[str, str]:
    ids = profile.get("notion") or {}
    if ids.get("page_id") and ids.get("drafts_db") and ids.get("inspiration_db"):
        if ids.get("views_created") is False:  # the board was made but adding its views failed last time
            create_views(ids["drafts_db"])
            ids["views_created"] = True
            profiles.save(profile)
        return ids
    name = niche["founder"]["name"]
    page = _req("POST", "/pages", {
        "parent": {"type": "page_id", "page_id": _page_id(settings.notion_parent_page_id)},
        "icon": {"type": "emoji", "emoji": "✍️"},
        "properties": {"title": {"title": _text(f"{name} · Content Engine")}},
        "children": _niche_blocks(niche)[:90],
    })
    drafts = _req("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": page["id"]},
        "icon": {"type": "emoji", "emoji": "🖋️"},
        "title": _text("Drafts"),
        "properties": {
            "Name": {"title": {}},
            "Status": {"select": {"options": [{"name": n, "color": c} for n, c in STATUSES]}},
            "Date": {"date": {}},
            "Pillar": {"select": {"options": pillar_options(niche)}},
            "Format": {"select": {"options": [{"name": f, "color": pillars.FORMAT_COLORS.get(f, "default")} for f in FORMATS]}},
            "Visual": {"select": {"options": [{"name": n, "color": c} for n, c in VISUAL]}},
            "Design Notes": {"rich_text": {}},
            "Hook": {"rich_text": {}},
            "Screenshot": {"url": {}},
            "Source": {"url": {}},
            "Source Platforms": {"multi_select": {"options": [{"name": n, "color": c} for n, c in SOURCE_PLATFORMS]}},
            "Top Outlier": {"number": {"format": "number"}},
            "Generated": {"date": {}},
        },
    })
    inspiration = _req("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": page["id"]},
        "icon": {"type": "emoji", "emoji": "📈"},
        "title": _text("Inspiration"),
        "properties": {
            "Post": {"title": {}},
            "Platform": {"select": {"options": [{"name": n, "color": c} for n, c in SOURCE_PLATFORMS]}},
            "Pillar": {"select": {"options": pillar_options(niche)}},
            "Author": {"rich_text": {}},
            "URL": {"url": {}},
            "Posted": {"date": {}},
            "Outlier": {"number": {"format": "number"}},
            "Engagement": {"number": {"format": "number"}},
            "Likes": {"number": {"format": "number"}},
            "Comments": {"number": {"format": "number"}},
            "Shares": {"number": {"format": "number"}},
            "Views": {"number": {"format": "number"}},
            "Format": {"select": {"options": [{"name": m} for m in ("text", "image", "document", "video", "article")]}},
            "Query": {"rich_text": {}},
            "Why it worked": {"rich_text": {}},
            "Used in": {"relation": {"database_id": drafts["id"], "single_property": {}}},
            "Collected": {"date": {}},
        },
    })
    from linkedin_idea_generator.approvals import SCHEMA_VERSION  # new boards already have the latest schema
    ids = {"page_id": page["id"], "page_url": page.get("url", ""), "drafts_db": drafts["id"], "inspiration_db": inspiration["id"],
           "schema_version": SCHEMA_VERSION, "views_created": False}
    profile["notion"] = ids
    profiles.save(profile)  # saved before the views, so a failure there can't lead to a second workspace
    create_views(drafts["id"])
    ids["views_created"] = True
    profiles.save(profile)
    return ids


def pillar_options(niche: Dict[str, Any]) -> List[dict]:
    return [{"name": p["name"], "color": p.get("color") or COLORS[i % len(COLORS)]} for i, p in enumerate(pillars.for_niche(niche))]


# ---------- views (Posts board, Calendar, Table) ----------

def create_views(drafts_db: str) -> None:
    """Replace the default view with the team's three views. Cards show Date, Pillar, Format and Visual."""
    db = _req("GET", f"/databases/{drafts_db}", version=VIEWS_VERSION)
    ds_id = db["data_sources"][0]["id"]
    props = _req("GET", f"/data_sources/{ds_id}", version=VIEWS_VERSION)["properties"]
    pid = {name: p["id"] for name, p in props.items()}
    on_card = ON_CARD
    card_props = [{"property_id": pid[n], "visible": True} for n in on_card] + \
                 [{"property_id": pid[n], "visible": False} for n in pid if n not in on_card and n != "Name"]
    default_views = [v["id"] for v in _req("GET", "/views", version=VIEWS_VERSION, params={"database_id": drafts_db}).get("results", [])]
    base = {"database_id": drafts_db, "data_source_id": ds_id}
    _req("POST", "/views", {**base, "name": "Posts", "type": "board", "configuration": {
        "type": "board", "group_by": {"type": "select", "property_id": pid["Status"], "sort": {"type": "manual"}, "hide_empty_groups": False},
        "properties": card_props}}, version=VIEWS_VERSION)
    _req("POST", "/views", {**base, "name": "Calendar", "type": "calendar", "configuration": {
        "type": "calendar", "date_property_id": pid["Date"], "view_range": "month", "show_weekends": True,
        "properties": [{"property_id": pid["Pillar"], "visible": True}, {"property_id": pid["Format"], "visible": True}]}}, version=VIEWS_VERSION)
    _req("POST", "/views", {**base, "name": "Table", "type": "table", "sorts": [{"property": "Date", "direction": "ascending"}]}, version=VIEWS_VERSION)
    for vid in default_views:
        try:
            _req("DELETE", f"/views/{vid}", version=VIEWS_VERSION)
        except NotionError:
            pass  # keeping the default view is harmless


# ---------- writing a run ----------

FORMAT_NOTE = {
    "Text Only": "Text only: no picture is made for this post.",
    "Graphic": "A branded picture is made automatically when you move this card to In Progress. It appears right here.",
    "GIF": "An animated GIF (the picture with subtle motion) is made automatically when you move this card to In Progress. It appears right here.",
}


def _rich(parts: List[tuple]) -> List[dict]:
    """[(text, link or None, bold)] → rich text."""
    out = []
    for text, link, bold in parts:
        out += _text(text, link=link, bold=bold)
    return out


def idea_blocks(idea: Dict[str, Any]) -> List[dict]:
    fmt = idea["format"]
    top = f"{idea['pillar']} · {fmt} · LinkedIn" + (f" · North star: {idea['north_star']}" if idea.get("north_star") else "")
    blocks = [_block("callout", top, icon={"type": "emoji", "emoji": "💡"})]
    shot = idea.get("screenshot") or {}
    if shot.get("url"):
        parts = [("Screenshot this for the post: ", None, True), (shot["url"], shot["url"], False)]
        if shot.get("what"):
            parts.append((f"\nCapture: {shot['what']}", None, False))
        if shot.get("highlight"):
            parts.append((f"\nPut a red box around: \"{shot['highlight']}\" (and a red arrow pointing at it).", None, False))
        blocks.append({"object": "block", "type": "callout", "callout": {"rich_text": _rich(parts), "icon": {"type": "emoji", "emoji": "📸"}, "color": "yellow_background"}})
    blocks += [_heading("Post"), *_paragraphs(idea["post"]),
               _heading("Visual"), _block("paragraph", FORMAT_NOTE.get(fmt, ""))]
    if idea.get("visual_brief"):
        blocks += [_heading("Visual brief", 3), *_paragraphs(idea["visual_brief"])]
    blocks += [_heading("Other hooks"), *_bullets(idea["hooks"][1:] if len(idea["hooks"]) > 1 else idea["hooks"]),
               _heading("Angle"), *_paragraphs(idea["angle"]), _heading("Why now"), *_paragraphs(idea["why_now"]),
               _heading("Call to action"), *_paragraphs(idea["cta"]), _heading("Sources")]
    blocks += [_link_bullet(source_label(s), s["url"]) for s in idea["sources"]]
    blocks += [_heading("How this card moves", 3), _block("paragraph",
               "Idea → In Progress: the picture or GIF is made and the card moves to Review. Picture not right? Write what to "
               "change in Design Notes and move the card to Re-design. Happy with it? Move it to Approved and it gets the next "
               "posting slot.")]
    return blocks


WORKSPACE_SUFFIX = " · Content Engine"


def _workspace_ids(page_id: str, page_url: str = "") -> Dict[str, Any]:
    """The Drafts and Inspiration databases on a person's board page, or {} if it doesn't have both."""
    dbs = {}
    for b in _req("GET", f"/blocks/{page_id}/children", params={"page_size": 100}).get("results", []):
        if b["type"] == "child_database":
            dbs[b["child_database"]["title"]] = b["id"]
    if not (dbs.get("Drafts") and dbs.get("Inspiration")):
        return {}
    return {"page_id": page_id, "page_url": page_url or f"https://www.notion.so/{page_id.replace('-', '')}",
            "drafts_db": dbs["Drafts"], "inspiration_db": dbs["Inspiration"]}


def all_workspaces() -> List[tuple]:
    """(name, ids) for every "<name> · Content Engine" board under the parent page."""
    parent, out, cursor = _page_id(settings.notion_parent_page_id), [], None
    while True:
        params = {"page_size": 100, **({"start_cursor": cursor} if cursor else {})}
        r = _req("GET", f"/blocks/{parent}/children", params=params)
        for b in r.get("results", []):
            title = b.get("child_page", {}).get("title", "") if b["type"] == "child_page" else ""
            if title.endswith(WORKSPACE_SUFFIX):
                ids = _workspace_ids(b["id"])
                if ids:
                    out.append((title[:-len(WORKSPACE_SUFFIX)], ids))
        if not r.get("has_more"):
            return out
        cursor = r["next_cursor"]


def trash_workspace(page_id: str) -> None:
    """Move a person's board page (and its Drafts, Inspiration and weekly briefs) to Notion's trash."""
    _req("PATCH", f"/pages/{page_id}", {"archived": True})


def find_workspace(name: str) -> Dict[str, Any]:
    """The ids of an existing "<name> · Content Engine" board under the parent page, found through Notion search,
    or {} if there is none. Lets the app work without keeping anything itself."""
    title = f"{name}{WORKSPACE_SUFFIX}"
    parent = _page_id(settings.notion_parent_page_id)
    found = _req("POST", "/search", {"query": title, "filter": {"property": "object", "value": "page"}, "page_size": 20})
    for page in found.get("results", []):
        texts = (page.get("properties", {}).get("title") or {}).get("title") or []
        if "".join(t.get("plain_text", "") for t in texts).strip() != title:
            continue
        if (page.get("parent") or {}).get("page_id", "").replace("-", "") != parent or page.get("archived") or page.get("in_trash"):
            continue
        ids = _workspace_ids(page["id"], page.get("url", ""))
        if ids:
            return ids
    return {}


def write_run(profile: Dict[str, Any], niche: Dict[str, Any], result: Dict[str, Any], today: date,
              deadline: Optional[float] = None) -> Dict[str, Any]:
    """Drafts first, then the weekly brief, then the inspiration rows (only while time allows, if a deadline is given)."""
    ids = ensure_workspace(profile, niche)
    from linkedin_idea_generator import approvals  # older boards get the new columns and fields first
    approvals.ensure_schema(profile, niche)

    # the week's drafts (no date yet: approving one gives it the next posting slot)
    draft_urls = []
    used_in: Dict[str, List[str]] = {}
    icons = {"Newsjacking": "📰", "Authority": "🧠", "Conversion": "🎯", "Personal": "🙋"}
    for idea in result["ideas"]:
        top = max(idea["sources"], key=lambda s: s["outlier_score"] or 0) if idea["sources"] else None
        props = {
            "Name": {"title": _text(idea["title"][:200])},
            "Status": {"select": {"name": "Idea"}},
            "Pillar": {"select": {"name": idea["pillar"]}},
            "Format": {"select": {"name": idea["format"]}},
            "Visual": {"select": {"name": "Not needed"} if idea["format"] == "Text Only" else None},
            "Hook": _rt(idea["hooks"][0] if idea["hooks"] else ""),
            "Source": {"url": top["url"] if top else None},
            "Screenshot": {"url": (idea.get("screenshot") or {}).get("url") or None},
            "Source Platforms": {"multi_select": [{"name": n} for n in sorted({s["platform"] for s in idea["sources"]})]},
            "Top Outlier": {"number": (top["outlier_score"] or None) if top else None},
            "Generated": {"date": {"start": today.isoformat()}},
        }
        blocks = idea_blocks(idea)
        page = _req("POST", "/pages", {"parent": {"database_id": ids["drafts_db"]}, "icon": {"type": "emoji", "emoji": icons.get(idea["pillar"], "✔️")},
                                       "properties": props, "children": blocks[:90]})
        _append(page["id"], blocks[90:])
        draft_urls.append(page.get("url", ""))
        for s in idea["sources"]:
            used_in.setdefault(s["id"], []).append(page["id"])

    # weekly brief
    brief = [_heading("Trends this week")]
    for t in result["trends"]:
        brief += [_block("bulleted_list_item", f"{t['theme']}: {t['summary']}")]
    brief += [_heading("Drafts added this week")] + [_link_bullet(f"{i['pillar']} · {i['format']} · {i['title']}", u)
                                                      for i, u in zip(result["ideas"], draft_urls) if u]
    week = _req("POST", "/pages", {"parent": {"type": "page_id", "page_id": ids["page_id"]}, "icon": {"type": "emoji", "emoji": "🗓️"},
                                   "properties": {"title": {"title": _text(f"Week of {today.strftime('%d %b %Y')}")}}, "children": brief[:90]})

    # inspiration rows for relevant candidates, linked to the drafts they inspired
    insp_has_pillar = "Pillar" in _req("GET", f"/databases/{ids['inspiration_db']}")["properties"]
    rows = 0
    for p in sorted((c for c in result["candidates"] if c.get("relevant")), key=lambda c: c["id"] not in used_in):
        if deadline and time.time() > deadline:
            break
        title = (p["title"] or p["text"] or p["url"]).strip().split("\n")[0][:120]
        props = {
            "Post": {"title": _text(title)}, "Platform": {"select": {"name": p["platform"]}}, "Author": _rt(p["author"] or p["handle"]),
            "URL": {"url": p["url"]}, "Outlier": {"number": p["outlier_score"] or None}, "Engagement": {"number": p["engagement"]},
            "Likes": {"number": p["likes"]}, "Comments": {"number": p["comments"]}, "Shares": {"number": p["shares"]},
            "Views": {"number": p.get("views")}, "Format": {"select": {"name": p["media"]}}, "Query": _rt(p["query"]),
            "Why it worked": _rt(p.get("why_it_worked", "")), "Collected": {"date": {"start": today.isoformat()}},
        }
        if p["id"] in used_in:
            props["Used in"] = {"relation": [{"id": d} for d in used_in[p["id"]]]}
        if insp_has_pillar and p.get("pillar"):
            props["Pillar"] = {"select": {"name": p["pillar"]}}
        if p.get("posted_at") and re.match(r"\d{4}-\d{2}-\d{2}", str(p["posted_at"])):
            props["Posted"] = {"date": {"start": str(p["posted_at"])[:10]}}
        body = [_paragraphs(p["title"])[0]] if p["title"] else []
        body += _paragraphs((p["text"] or "")[:6000])[:40]
        _req("POST", "/pages", {"parent": {"database_id": ids["inspiration_db"]}, "properties": props, "children": body[:90]})
        rows += 1
    return {"workspace": ids.get("page_url"), "brief": week.get("url"), "drafts": draft_urls, "inspiration_rows": rows}
