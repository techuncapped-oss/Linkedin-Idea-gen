"""
Posts Scheduled cards on the person's own LinkedIn at their time.

LinkedIn's API can't make drafts or scheduled posts (a new post must be PUBLISHED), so the app keeps the schedule
itself: a timer calls /api/linkedin/tick every 10 minutes and every card whose time has come is posted, text plus
its picture or GIF, then moved to Published with the post's link.

Setup, once:
  1. LinkedIn developer app (LINKEDIN_CLIENT_ID / LINKEDIN_CLIENT_SECRET) with the products "Share on LinkedIn" and
     "Sign In with LinkedIn using OpenID Connect", and the redirect URL <app>/linkedin/callback.
  2. The person opens their connect link (on their card in the app) and allows posting. The sign-in lasts 60 days.
"""
import hashlib
import hmac
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from linkedin_idea_generator import approvals, profiles, store

CLIENT_ID = os.getenv("LINKEDIN_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("LINKEDIN_CLIENT_SECRET", "")
APP_URL = os.getenv("APP_URL") or ("https://linkedin-idea-gen.vercel.app" if os.getenv("VERCEL") else "http://localhost:8765")
REDIRECT = APP_URL.rstrip("/") + "/linkedin/callback"
SCOPES = "openid profile w_member_social"
API = "https://api.linkedin.com"
LATE_LIMIT = timedelta(hours=3)  # a card found later than this (timer was down) goes back to Approved for a new slot
POSTED_FILE = "linkedin_posts.json"
_version: Dict[str, str] = {}


def configured() -> bool:
    return bool(CLIENT_ID and CLIENT_SECRET)


# ---------- connecting a person ----------

def _sign(text: str) -> str:
    return hmac.new(CLIENT_SECRET.encode(), text.encode(), hashlib.sha256).hexdigest()[:32]


def connect_path(slug: str) -> str:
    """A link the person can open without the app's password: it only starts their LinkedIn sign-in."""
    return f"/linkedin/connect/{slug}?sig={_sign('connect:' + slug)}"


def connect_ok(slug: str, sig: str) -> bool:
    return configured() and hmac.compare_digest(sig, _sign("connect:" + slug))


def auth_url(slug: str) -> str:
    stamp = str(int(time.time()))
    state = f"{slug}.{stamp}.{_sign(slug + '.' + stamp)}"
    return "https://www.linkedin.com/oauth/v2/authorization?" + urlencode(
        {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT, "state": state, "scope": SCOPES})


def finish_connect(code: str, state: str) -> Dict[str, Any]:
    """The redirect back from LinkedIn: swap the code for a token and save it on the person."""
    slug, stamp, sig = (state.split(".") + ["", "", ""])[:3]
    if not hmac.compare_digest(sig, _sign(slug + "." + stamp)) or time.time() - int(stamp or 0) > 1800:
        raise ValueError("This sign-in link has expired. Open the connect link again.")
    r = httpx.post("https://www.linkedin.com/oauth/v2/accessToken", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}, timeout=30)
    if r.status_code >= 400:
        raise ValueError(f"LinkedIn did not accept the sign-in ({r.status_code}): {r.text[:200]}")
    tok = r.json()
    me = httpx.get(f"{API}/v2/userinfo", headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=30).json()
    profile = profiles.get(slug)
    now = datetime.now(timezone.utc)
    profile["linkedin"] = {
        "token": tok["access_token"], "expires_at": (now + timedelta(seconds=int(tok.get("expires_in", 5184000)))).isoformat(timespec="seconds"),
        "refresh_token": tok.get("refresh_token", ""),
        "refresh_expires_at": (now + timedelta(seconds=int(tok["refresh_token_expires_in"]))).isoformat(timespec="seconds") if tok.get("refresh_token_expires_in") else "",
        "urn": f"urn:li:person:{me['sub']}", "name": me.get("name", ""), "connected_at": now.isoformat(timespec="seconds")}
    profiles.save(profile)
    store.push()
    return profile


def status(profile: Dict[str, Any]) -> Dict[str, Any]:
    li = profile.get("linkedin") or {}
    out: Dict[str, Any] = {"configured": configured(), "connected": bool(li.get("token")), "connect": connect_path(profile["slug"]) if configured() else ""}
    if li.get("token"):
        exp = datetime.fromisoformat(li["expires_at"])
        out.update(name=li.get("name", ""), expires=exp.strftime("%d %b %Y"), expired=exp <= datetime.now(timezone.utc),
                   days_left=(exp - datetime.now(timezone.utc)).days)
    return out


def _token(profile: Dict[str, Any]) -> str:
    """The person's access token, renewed with the refresh token when LinkedIn gave one."""
    li = profile.get("linkedin") or {}
    if datetime.fromisoformat(li["expires_at"]) > datetime.now(timezone.utc) + timedelta(minutes=10):
        return li["token"]
    if li.get("refresh_token"):
        r = httpx.post("https://www.linkedin.com/oauth/v2/accessToken", data={
            "grant_type": "refresh_token", "refresh_token": li["refresh_token"], "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}, timeout=30)
        if r.status_code < 400:
            tok = r.json()
            li.update(token=tok["access_token"], expires_at=(datetime.now(timezone.utc) + timedelta(seconds=int(tok["expires_in"]))).isoformat(timespec="seconds"),
                      refresh_token=tok.get("refresh_token", li["refresh_token"]))
            profiles.save(profile)
            return li["token"]
    raise PermissionError("LinkedIn sign-in has expired: open the person's connect link again.")


# ---------- posting ----------

def _versions() -> List[str]:
    """LinkedIn-Version to send: LINKEDIN_VERSION, else recent months (each version lives about a year)."""
    if os.getenv("LINKEDIN_VERSION"):
        return [os.getenv("LINKEDIN_VERSION")]
    d = date.today().replace(day=1)
    out = []
    for _ in range(10):
        d = (d - timedelta(days=1)).replace(day=1)
        out.append(d.strftime("%Y%m"))
    return ([_version["ok"]] if _version.get("ok") else []) + out


def _rest(method: str, path: str, token: str, **kw: Any) -> httpx.Response:
    last = None
    for v in _versions():
        r = httpx.request(method, f"{API}/rest/{path}", headers={
            "Authorization": f"Bearer {token}", "LinkedIn-Version": v, "X-Restli-Protocol-Version": "2.0.0"}, timeout=60, **kw)
        if r.status_code in (400, 426) and "VERSION" in r.text.upper() and "version" in r.text.lower():
            last = r
            continue  # this month's version isn't out yet (or an old one retired): try the next
        _version["ok"] = v
        if r.status_code >= 400:
            raise RuntimeError(f"LinkedIn said {r.status_code}: {r.text[:300]}")
        return r
    raise RuntimeError(f"LinkedIn rejected every API version: {last.text[:200] if last is not None else ''}")


def _upload_image(token: str, owner: str, data: bytes) -> str:
    init = _rest("POST", "images?action=initializeUpload", token, json={"initializeUploadRequest": {"owner": owner}}).json()["value"]
    put = httpx.put(init["uploadUrl"], content=data, headers={"Authorization": f"Bearer {token}"}, timeout=120)
    if put.status_code >= 400:
        raise RuntimeError(f"LinkedIn picture upload failed ({put.status_code}): {put.text[:200]}")
    urn = init["image"]
    for _ in range(15):  # GIFs take a few seconds to process
        st = _rest("GET", f"images/{urn.replace(':', '%3A')}", token).json().get("status")
        if st == "AVAILABLE":
            break
        if st == "PROCESSING_FAILED":
            raise RuntimeError("LinkedIn could not process the picture")
        time.sleep(2)
    return urn


_RESERVED = re.compile(r"([\\|{}@\[\]()<>#*_~])")


def commentary(text: str) -> str:
    """LinkedIn's "little text": reserved characters escaped, #words kept as hashtags."""
    parts = re.split(r"(?<![\w&])#(\w+)", text.strip())
    out = []
    for i, part in enumerate(parts):
        out.append("{hashtag|\\#|" + part + "}" if i % 2 else _RESERVED.sub(r"\\\1", part))
    return "".join(out)


def post(profile: Dict[str, Any], text: str, picture: Optional[bytes] = None, alt: str = "") -> str:
    """Publish on the person's LinkedIn now. Returns the post's link."""
    token, owner = _token(profile), profile["linkedin"]["urn"]
    body: Dict[str, Any] = {"author": owner, "commentary": commentary(text), "visibility": "PUBLIC",
                            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
                            "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
    if picture:
        body["content"] = {"media": {"id": _upload_image(token, owner, picture), "altText": alt[:4000]}}
    r = _rest("POST", "posts", token, json=body)
    urn = r.headers.get("x-restli-id") or r.headers.get("x-linkedin-id", "")
    return f"https://www.linkedin.com/feed/update/{urn}/" if urn else "https://www.linkedin.com/in/me/recent-activity/all/"


# ---------- the timer ----------

def _when(page: Dict[str, Any]) -> Optional[datetime]:
    d = (page["properties"].get("Date") or {}).get("date") or {}
    start = d.get("start") or ""
    if "T" not in start:
        return None
    dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=ZoneInfo(d.get("time_zone") or "UTC"))


def _picture(profile: Dict[str, Any], page: Dict[str, Any]) -> Optional[tuple]:
    """(bytes, alt text) of the card's newest picture, or None."""
    folder = approvals._folder(profile, page)
    store.ensure(folder / "meta.json")
    meta = approvals._meta(folder)
    if meta.get("status") != "ready" or not meta.get("file") or not approvals.ensure_picture(folder / meta["file"]):
        return None
    alt = ""
    spec = folder / f"v{meta.get('version', 1)}.json"
    if store.ensure(spec):
        alt = (json.loads(spec.read_text()).get("design") or {}).get("alt_text", "")
    return (folder / meta["file"]).read_bytes(), alt


def _ensure_link_column(drafts_db: str) -> None:
    props = approvals._req("GET", f"/databases/{drafts_db}")["properties"]
    if "LinkedIn Post" not in props:
        approvals._req("PATCH", f"/databases/{drafts_db}", {"properties": {"LinkedIn Post": {"url": {}}}})


def publish_due(log: Callable[[str], None] = print, slug: str = "") -> int:
    """Post every Scheduled card whose time has come, for every connected person (or one). Returns how many."""
    if not configured():
        return 0
    # Ask Notion first: the database is only touched (lock, posted list, picture) when a card is due.
    now = datetime.now(timezone.utc)
    due = []
    for profile in profiles.all_profiles():
        ids = profile.get("notion") or {}
        if (slug and profile["slug"] != slug) or not (profile.get("linkedin") or {}).get("token") or not ids.get("drafts_db"):
            continue
        pages = [p for p in approvals._query(ids["drafts_db"], {"property": "Status", "select": {"equals": "Scheduled"}})
                 if _when(p) and _when(p) <= now]
        if pages:
            due.append((profile, pages))
    if not due:
        return 0
    lock = store.acquire("linkedin", 280)
    if not lock:
        return 0
    done = 0
    try:
        for profile, pages in due:
            ids = profile["notion"]
            name = profile.get("name") or profile["slug"]
            posted_path = profiles.folder(profile["slug"]) / POSTED_FILE
            store.ensure(posted_path)
            posted = json.loads(posted_path.read_text()) if posted_path.exists() else {}
            for page in pages:
                when = _when(page)
                title = approvals._prop_text(page, "Name")[:60]
                url = posted.get(page["id"])
                if not url:
                    if now - when > LATE_LIMIT:
                        approvals._req("PATCH", f"/pages/{page['id']}", {"properties": {"Status": {"select": {"name": approvals.APPROVED}}}})
                        log(f"{name}: \"{title}\" missed its time ({when.astimezone(ZoneInfo(approvals.schedule_config(profile)['timezone'])):%a %d %b %H:%M}); "
                            "moved back to Approved so it gets the next slot.")
                        continue
                    idea = approvals.read_idea(page)
                    if not idea["post"].strip():
                        log(f"{name}: \"{title}\" has no text under Post, so it was not posted.")
                        continue
                    pic = _picture(profile, page) if approvals._visual_format(idea["format"]) else None
                    if approvals._visual_format(idea["format"]) and not pic:
                        log(f"{name}: \"{title}\" is a {idea['format']} post but its picture isn't ready, so it was not posted.")
                        continue
                    try:
                        url = post(profile, idea["post"], *(pic or (None, "")))
                    except PermissionError as e:
                        log(f"{name}: {e}")
                        break
                    posted[page["id"]] = url
                    posted_path.write_text(json.dumps(posted, indent=2))
                    store.push()  # remember it at once: never post the same card twice
                    done += 1
                _ensure_link_column(ids["drafts_db"])
                approvals._req("PATCH", f"/pages/{page['id']}", {"properties": {
                    "Status": {"select": {"name": "Published"}}, "LinkedIn Post": {"url": url}}})
                log(f"{name}: posted on LinkedIn: \"{title}\" → {url}")
    finally:
        store.release("linkedin", lock)
    return done


def tick(log: Callable[[str], None] = print) -> Dict[str, Any]:
    """For the timer: schedule newly approved cards, then post what's due, for every connected person."""
    lines: List[str] = []
    out = lambda s: (lines.append(s), log(s))
    store.pull_matching(r"^profiles/[^/]+/profile\.json$")  # all it needs from the database unless a card is due
    for profile in profiles.all_profiles():
        if (profile.get("linkedin") or {}).get("token") and (profile.get("notion") or {}).get("drafts_db"):
            try:
                approvals.schedule_approved(profile, out)
            except Exception as e:
                out(f"{profile.get('name')}: could not schedule ({str(e)[:150]})")
    posted = publish_due(out)
    return {"posted": posted, "log": lines}
