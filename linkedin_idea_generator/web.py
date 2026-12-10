"""
Point-and-click app: one card per person with an Auto (weekly) switch and a "Make drafts now" button, a plain guide to
the Notion board, and every picture the app made.

Start it with the "Start LinkedIn Idea Generator.command" file (double-click), or:
    ./.venv/bin/python -m linkedin_idea_generator.web
then open http://localhost:8765. It only listens on this computer.

On Vercel (app.py) the slow work runs in short steps (worker.py) that the open page asks for, data/ lives in Redis
(store.py), and APP_PASSWORD protects the page.
"""
import base64
import json
import os
import queue
import re
import secrets
import threading
import time
import traceback
from html import escape as html_escape
from typing import Any, Dict, Optional

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel

from linkedin_idea_generator import approvals, design, linkedin, niche, notion, pillars, pipeline, profiles, quick, skills, store, worker
from linkedin_idea_generator.config import settings

PORT = 8765
ON_VERCEL = bool(os.getenv("VERCEL"))
PASSWORD = os.getenv("APP_PASSWORD", "")
USERNAME = os.getenv("APP_USERNAME", "")  # empty: any user name
CRON_SECRET = os.getenv("CRON_SECRET", "")
# On Vercel a request can't leave work running in the background: a drafts run happens inside one request
# (quick.py), and so does the Notion check. The database (store.py), when set, remembers people and runs.
QUICK = ON_VERCEL
app = FastAPI(title="LinkedIn Idea Generator")


# ---------- password and storage ----------

def _password_ok(request: Request) -> bool:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("basic "):
        return False
    try:
        user, _, given = base64.b64decode(auth[6:]).decode().partition(":")
    except ValueError:
        return False
    user_ok = not USERNAME or secrets.compare_digest(user.encode(), USERNAME.encode())
    return secrets.compare_digest(given.encode(), PASSWORD.encode()) and user_ok


def _cron_ok(request: Request) -> bool:
    return bool(CRON_SECRET) and secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {CRON_SECRET}")


@app.middleware("http")
async def guard(request: Request, call_next):
    """Ask for APP_USERNAME (any, if not set) and APP_PASSWORD; the cron may call /api/tick with CRON_SECRET instead. On Vercel the
    password is required, since anyone with the link could otherwise spend the API credit. Keeps data/ in sync."""
    cron = request.url.path == "/api/tick" and _cron_ok(request)
    # Open without the password: the LinkedIn timer (only posts cards that are due) and the signed connect links.
    public = request.url.path == "/api/linkedin/tick" or request.url.path.startswith("/linkedin/")
    if not (cron or public):
        if ON_VERCEL and not PASSWORD:
            return HTMLResponse("Set APP_PASSWORD in the Vercel project's environment variables, then redeploy.", 503)
        if PASSWORD and not _password_ok(request):
            return Response("Password needed", 401, {"WWW-Authenticate": 'Basic realm="LinkedIn Idea Generator"'})
    # The LinkedIn timer reads only the few rows it needs (linkedin.tick), not everything.
    if store.enabled() and request.url.path != "/api/linkedin/tick":
        try:
            store.pull()
        except Exception:
            traceback.print_exc()
            return JSONResponse({"detail": "Could not reach the database. Try again in a moment."}, 503)
    response = await call_next(request)
    if store.enabled():
        try:
            store.push()
        except Exception:
            traceback.print_exc()
    return response


# ---------- the work (worker.py) ----------

@app.api_route("/api/tick", methods=["GET", "POST"])
def tick():
    """Do the next steps of a drafts run or the Notion sync. The page calls it while open; the cron once a day.
    Online: the daily cron makes drafts for a person whose weekly Auto is due."""
    return quick.auto_run() if QUICK else worker.tick()


_li_tick = {"at": 0.0, "out": None}


@app.api_route("/api/linkedin/tick", methods=["GET", "POST"])
def linkedin_tick():
    """The timer (every 10 minutes): schedule approved cards and post the due ones on LinkedIn, for connected people."""
    if time.time() - _li_tick["at"] < 60:  # called more often than this does nothing new
        return _li_tick["out"]
    _li_tick["at"] = time.time()
    try:
        _li_tick["out"] = linkedin.tick()
    except Exception as e:
        traceback.print_exc()
        _li_tick["out"] = {"error": worker.friendly(e)}
    return _li_tick["out"]


def _note(title: str, text: str, ok: bool = True) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><title>LinkedIn</title>
<body style="font:17px/1.5 -apple-system,sans-serif;max-width:520px;margin:12vh auto;padding:0 16px;background:#f6f5f2;color:#151514">
<h2 style="color:{'#0f7a55' if ok else '#b42318'}">{html_escape(title)}</h2><p>{html_escape(text)}</p></body>""", 200 if ok else 400)


@app.get("/linkedin/connect/{slug}")
def linkedin_connect(slug: str, sig: str = ""):
    """The link the person opens: it sends them to LinkedIn to allow posting."""
    if not linkedin.connect_ok(slug, sig) or not (profiles.folder(slug) / "profile.json").exists():
        return _note("This link doesn't work", "Ask for a new connect link from the LinkedIn Idea Generator.", ok=False)
    return RedirectResponse(linkedin.auth_url(slug))


@app.get("/linkedin/callback")
def linkedin_callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    if error:
        return _note("LinkedIn was not connected", error_description or error, ok=False)
    try:
        p = linkedin.finish_connect(code, state)
    except Exception as e:
        traceback.print_exc()
        return _note("LinkedIn was not connected", str(e), ok=False)
    who = p["linkedin"].get("name") or "your account"
    return _note("LinkedIn connected", f"Approved posts for {p.get('name') or p['slug']} will now go out on LinkedIn as {who} at their scheduled time. "
                 f"This sign-in lasts until {linkedin.status(p).get('expires')}. You can close this tab.")


def _loop() -> None:
    """On your computer: keep the work going in the background."""
    while True:
        try:
            if worker.tick().get("more"):
                continue
        except Exception:
            traceback.print_exc()
        time.sleep(5)


# ---------- one-request drafts run (quick.py) ----------

class RunIn(BaseModel):
    url: str
    days: int = 7
    niche: Optional[Dict[str, Any]] = None  # remembered by the browser from the last run
    history: Optional[Dict[str, int]] = None


@app.post("/api/run")
def quick_run(body: RunIn):
    """Make drafts in this one request, streaming progress as JSON lines: {"log"}, then {"done"} or {"error"}."""
    try:
        profiles.handle_from_url(body.url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    q: "queue.Queue" = queue.Queue()

    def work() -> None:
        try:
            q.put({"done": quick.run(body.url, max(1, min(body.days, 30)), body.niche, body.history, log=lambda line: q.put({"log": line.strip()}))})
        except Exception as e:
            traceback.print_exc()
            q.put({"error": worker.friendly(e)})
        q.put(None)

    threading.Thread(target=work, daemon=True).start()

    def stream():
        while True:
            try:
                item = q.get(timeout=10)
            except queue.Empty:
                yield "\n"  # keeps the connection open while a slow step runs
                continue
            if item is None:
                return
            yield json.dumps(item, ensure_ascii=False) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- draft runs ----------

class JobIn(BaseModel):
    url: str
    days: int = 7


class AutoIn(BaseModel):
    enabled: bool
    weekday: Optional[int] = None


@app.post("/api/jobs")
def start_job(body: JobIn):
    try:
        profiles.handle_from_url(body.url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    try:
        return worker.start_job(body.url, body.days)
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = worker.get_job(job_id) if re.fullmatch(r"[0-9a-f]{10}", job_id) else None
    if not job:
        raise HTTPException(404, "Unknown job")
    return job


@app.delete("/api/profiles/{slug}")
def delete_profile(slug: str, name: str = ""):
    """Move the person's Notion board to Notion's trash (restorable for 30 days) and remove them from the app."""
    if not re.fullmatch(r"[\w%.-]{1,100}", slug):
        raise HTTPException(404, "Unknown person")
    profile = next((p for p in profiles.all_profiles() if p["slug"] == slug), None)
    name = (profile or {}).get("name") or name
    board = ((profile or {}).get("notion") or {}).get("page_id")
    if not board and name and notion.configured():
        board = notion.find_workspace(name).get("page_id")
    if board:
        try:
            notion.trash_workspace(board)
        except notion.NotionError as e:
            if "404" not in str(e):  # already gone from Notion: still remove them here
                raise HTTPException(502, str(e))
    if profile:
        store.remove_folder(profiles.folder(slug))
    return {"ok": True, "notion_board_deleted": bool(board), "name": name}


@app.post("/api/profiles/{slug}/auto")
def set_auto(slug: str, body: AutoIn):
    try:
        pipeline.set_auto(slug, body.enabled, body.weekday)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


def _next_mix(p):
    path = niche.niche_path(p["slug"])
    if not path.exists():
        return {}
    n = json.loads(path.read_text())
    return pillars.plan(p["slug"], n, p.get("ideas_per_run", pillars.IDEAS_PER_RUN))


_credit_cache = {"at": 0.0, "value": None}


def _apify_credit():
    """This month's Apify credit, asked at most once a minute (Apify is a slow round trip)."""
    if time.time() - _credit_cache["at"] < 60:
        return _credit_cache["value"]
    credit = None
    try:
        d = httpx.get("https://api.apify.com/v2/users/me/limits", params={"token": settings.apify_token}, timeout=15).json()["data"]
        used, limit = d["current"]["monthlyUsageUsd"], d["limits"]["maxMonthlyUsageUsd"]
        credit = {"used": round(used, 2), "limit": limit, "left": round(max(0, limit - used), 2)}
    except Exception:
        pass
    _credit_cache.update(at=time.time(), value=credit)
    return credit


@app.get("/api/status")
def status():
    credit = _apify_credit()
    people = []
    for p in profiles.all_profiles():
        last = pipeline.last_run_at(p)
        a = pipeline.auto_settings(p)
        nxt = pipeline.next_auto(p)
        cfg = approvals.schedule_config(p)
        people.append({"slug": p["slug"], "name": p.get("name") or p["slug"], "url": p["linkedin_url"],
                       "notion": (p.get("notion") or {}).get("page_url"), "last_run": last.strftime("%a %d %b") if last else None,
                       "auto": {"enabled": a["enabled"], "weekday": a["weekday"], "time": a["time"], "error": a.get("last_error", ""),
                                "next": nxt.strftime("%a %d %b, %H:%M") if nxt else None},
                       "next_mix": _next_mix(p),
                       "posting": {"days": [pipeline.WEEKDAYS[d][:3] for d in cfg["days"]], "timezone": cfg["timezone"],
                                   "time": cfg["linkedin_times"][0] + (f"–{cfg['linkedin_times'][-1]}" if len(cfg["linkedin_times"]) > 1 else "")},
                       "linkedin": linkedin.status(p)})
    active = worker.active_job()
    return {"credit": credit, "notion": notion.configured(), "profiles": people, "active_job": active["id"] if active else None,
            "pillars": [{"name": x["name"], "share": round(x["share"] * 100)} for x in pillars.PILLARS], "drive": ON_VERCEL and not QUICK, "quick": QUICK, "remember": store.enabled(),
            "setup": {"storage": store.enabled() or not ON_VERCEL, "pictures": bool(design.REMOTE_BROWSER) or not ON_VERCEL,
                      "files": skills.BASE.exists() and design.FONT.exists()}}


@app.post("/api/sync")
def sync_now(manual: int = 0, slug: str = "", name: str = ""):
    """Check Notion now (every board, or one person's: slug or name)."""
    if QUICK:  # nothing runs in the background here: check Notion now, in this request
        try:
            return quick.sync(pictures_note=bool(manual), slug=slug, name=name)
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(502, worker.friendly(e))
    worker.request_sync()
    return {"ok": True}


@app.get("/api/sync")
def sync_status():
    st = worker.sync_state()
    return {"last": st["last"], "running": st["running"] or st["requested"], "log": st["log"], "current": st["current"],
            "every_minutes": worker.SYNC_EVERY_S // 60}


# ---------- pictures ----------

@app.get("/api/visuals")
def visuals():
    names = {p["slug"]: p.get("name") or p["slug"] for p in profiles.all_profiles()}
    out = []
    for meta_path in profiles.PROFILES.glob("*/visuals/*/meta.json"):
        meta, folder = json.loads(meta_path.read_text()), meta_path.parent
        slug = folder.parent.parent.name
        file = meta.get("file")
        out.append({"person": names.get(slug, slug), "idea": meta.get("idea_title", ""), "pillar": meta.get("pillar", ""), "format": meta.get("format", ""),
                    "status": meta.get("status", ""), "version": meta.get("version") or meta.get("making_version") or 1, "error": meta.get("error", ""),
                    "image": f"/visuals/{slug}/{folder.name}/{file}" if file else None,
                    "notion": meta.get("notion_url", ""), "when": meta.get("ready_at") or meta.get("started_at") or ""})
    return sorted(out, key=lambda g: g["when"], reverse=True)


@app.get("/visuals/{slug}/{folder}/{name}")
def visual_file(slug: str, folder: str, name: str, download: int = 0):
    if not re.fullmatch(r"[a-z0-9-]{1,40}", slug) or not re.fullmatch(r"[0-9a-f]{32}", folder) or not re.fullmatch(r"v\d{1,3}\.(png|gif)", name):
        raise HTTPException(404, "Not found")
    path = profiles.PROFILES / slug / "visuals" / folder / name
    try:
        found = approvals.ensure_picture(path)
    except Exception:
        found = False
    if not found:
        raise HTTPException(404, "Not found")
    return FileResponse(path, media_type="image/gif" if name.endswith(".gif") else "image/png",
                        filename=f"{slug}-{folder[:6]}-{name}" if download else None)


@app.on_event("startup")
def _start_loop() -> None:
    if not ON_VERCEL:  # Vercel freezes background threads; the page drives the work there
        threading.Thread(target=_loop, daemon=True).start()


@app.get("/", response_class=HTMLResponse)
def page():
    return PAGE


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>LinkedIn Idea Generator</title>
<style>
:root { --bg:#f6f5f2; --card:#fff; --ink:#151514; --muted:#6b6a66; --line:#e6e3dc; --accent:#c8466f; --accent-soft:#fbe9ef;
  --good:#0f7a55; --good-soft:#e3f4ec; --bad:#b42318; --chip:#f1efe9; }
@media (prefers-color-scheme: dark) { :root { --bg:#0f0f0e; --card:#191918; --ink:#f0ede6; --muted:#a3a09a; --line:#2c2b29;
  --accent:#e0709a; --accent-soft:#3a1d28; --good:#4cc79a; --good-soft:#143326; --bad:#f97066; --chip:#242322; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font:16px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
main { max-width: 860px; margin: 0 auto; padding: 36px 16px 72px; display: grid; gap: 20px; }
h1 { margin:0; font-size: 1.75rem; letter-spacing: -.015em; } h2 { margin: 0 0 4px; font-size: 1.15rem; }
.sub, .muted { color: var(--muted); } .sub { margin: 6px 0 0; } .small { font-size: .88rem; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 16px; padding: 22px; }
.section-head { display:flex; justify-content: space-between; align-items: baseline; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }
.btn { font: inherit; font-weight: 600; border: 0; border-radius: 10px; padding: 10px 16px; background: var(--ink); color: var(--card); cursor: pointer; text-decoration: none; display: inline-block; }
.btn.accent { background: var(--accent); color: #fff; }
.btn.ghost { background: transparent; color: var(--ink); border: 1px solid var(--line); }
.btn.danger { background: transparent; color: var(--bad); border: 1px solid var(--line); }
.btn[disabled] { opacity: .45; cursor: not-allowed; }
.chips { display:flex; gap: 6px; flex-wrap: wrap; }
.chip { font-size: .8rem; font-weight: 600; padding: 2px 10px; border-radius: 999px; background: var(--chip); white-space: nowrap; }
.chip.Newsjacking { background:#fdebd8; color:#8a4b0f; } .chip.Authority { background:#ece6fb; color:#4b2d9b; }
.chip.Conversion { background:#dff3e8; color:#0f6b45; } .chip.Personal { background:#fbe3ec; color:#9b1f4d; }
@media (prefers-color-scheme: dark) { .chip.Newsjacking { background:#3b2612; color:#f6c48f; } .chip.Authority { background:#28203f; color:#c7b6fb; }
  .chip.Conversion { background:#13301f; color:#8fe0b5; } .chip.Personal { background:#3a1828; color:#f4a5c3; } }
.person { border: 1px solid var(--line); border-radius: 14px; padding: 18px; display: grid; gap: 14px; }
.person + .person { margin-top: 12px; }
.p-top { display:flex; align-items:center; gap: 14px; flex-wrap: wrap; }
.avatar { width: 44px; height: 44px; border-radius: 50%; background: var(--accent-soft); color: var(--accent); display:grid; place-items:center; font-weight: 700; font-size: 1.1rem; flex: none; }
.p-name { font-weight: 700; font-size: 1.05rem; } .p-top .grow { flex: 1; min-width: 160px; }
.p-acts { display:flex; flex-direction:column; gap: 8px; }
.controls { display:flex; align-items:center; gap: 12px; flex-wrap: wrap; justify-content: space-between; padding: 12px 14px; background: var(--bg); border-radius: 12px; }
.switch { display:flex; align-items:center; gap: 10px; cursor: pointer; user-select: none; }
.switch input { position:absolute; opacity:0; width:1px; height:1px; }
.track { width: 46px; height: 26px; border-radius: 999px; background: var(--line); position: relative; flex: none; transition: background .15s; }
.track::after { content:""; position:absolute; top:3px; left:3px; width:20px; height:20px; border-radius:50%; background:#fff; box-shadow: 0 1px 2px rgba(0,0,0,.25); transition: left .15s; }
.switch input:checked + .track { background: var(--good); } .switch input:checked + .track::after { left: 23px; }
.switch input:focus-visible + .track { outline: 2px solid var(--accent); outline-offset: 2px; }
select { font: inherit; color: inherit; background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 4px 6px; }
.status-line { font-size: .9rem; }
.ok { color: var(--good); font-weight: 600; } .err { color: var(--bad); font-weight: 600; }
input[type=url] { font: inherit; color: inherit; background: var(--bg); border:1px solid var(--line); border-radius: 10px; padding: 10px 12px; flex: 1 1 300px; min-width: 0; }
.row { display:flex; gap: 10px; flex-wrap: wrap; align-items: center; }
details summary { cursor: pointer; font-weight: 600; color: var(--accent); margin-top: 14px; }
details[open] summary { margin-bottom: 10px; }
.steps { margin: 0; padding-left: 20px; display:grid; gap: 4px; font-size: .92rem; color: var(--muted); }
.steps li:last-child { color: var(--ink); }
.flow { display:flex; align-items:center; gap: 6px; flex-wrap: wrap; margin: 4px 0 18px; }
.col { font-size: .85rem; font-weight: 600; border-radius: 8px; padding: 4px 10px; white-space: nowrap; border: 1px solid var(--line); background: var(--bg); }
.col.app { border-color: var(--accent); color: var(--accent); background: var(--accent-soft); }
.arrow { color: var(--muted); }
.how { display:grid; gap: 12px; }
.how-step { display:grid; grid-template-columns: 34px 1fr; gap: 12px; }
.num { width: 34px; height: 34px; border-radius: 50%; background: var(--ink); color: var(--card); display:grid; place-items:center; font-weight: 700; }
.how-step p { margin: 2px 0 0; color: var(--muted); font-size: .93rem; }
.nowbox { padding: 12px 14px; border-radius: 10px; background: var(--accent-soft); font-weight: 500; }
.nowbox.idle { background: var(--bg); color: var(--muted); font-weight: 400; }
.gallery { display:grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 14px; }
.pic { border:1px solid var(--line); border-radius: 12px; overflow:hidden; display:flex; flex-direction:column; background: var(--bg); }
.pic img, .pic .ph { width:100%; aspect-ratio: 4 / 5; object-fit: cover; display:block; }
.pic .ph { display:grid; place-items:center; text-align:center; padding: 14px; color: var(--muted); font-size:.88rem; }
.pic .meta { padding: 10px 12px; display:grid; gap: 6px; font-size: .85rem; background: var(--card); flex: 1; }
.pic .acts { display:flex; gap: 12px; } .pic .acts a { font-weight: 600; color: var(--accent); text-decoration: none; font-size: .84rem; }
.result-idea { padding: 10px 0; border-top: 1px solid var(--line); } .result-idea:first-child { border-top: 0; }
.spinner { display:inline-block; width:14px; height:14px; border:2px solid var(--line); border-top-color: var(--accent); border-radius:50%; animation: spin 1s linear infinite; vertical-align: -2px; margin-right: 8px; }
@keyframes spin { to { transform: rotate(360deg); } } @media (prefers-reduced-motion: reduce) { .spinner { animation: none; } }
a { color: var(--accent); }
</style></head>
<body><main>
  <header>
    <h1>LinkedIn Idea Generator</h1>
    <p class="sub">Every week it reads what's working on LinkedIn, X, Reddit and in the news, then writes LinkedIn post drafts into Notion,
      split <span id="splittext">40% Newsjacking · 30% Authority · 20% Conversion · 10% Personal</span>.</p>
  </header>

  <section class="card" id="running" hidden>
    <h2 id="r-title"><span class="spinner"></span>Working…</h2>
    <ol class="steps" id="r-log"></ol>
    <p class="err" id="r-err" hidden></p>
    <div id="r-result"></div>
  </section>

  <section class="card">
    <div class="section-head"><h2>1. Get this week's drafts</h2>
      <span class="muted small">Auto makes them once a week by itself. <b>Make drafts now</b> does it right away.</span></div>
    <div id="people"><p class="muted">Loading…</p></div>
    <details id="add">
      <summary>+ Add a new person</summary>
      <div class="row">
        <input id="url" type="url" placeholder="https://www.linkedin.com/in/their-name/" autocomplete="off" aria-label="LinkedIn profile link">
        <button class="btn" id="addbtn" type="button">Add and make drafts</button>
      </div>
      <p class="muted small">Takes about 10 minutes the first time. Keep this window open.</p>
      <p class="err" id="adderr" hidden></p>
    </details>
  </section>

  <section class="card">
    <div class="section-head"><h2>2. Work on them in Notion</h2><span class="muted small">Drag cards between columns. Pink columns make the app do something.</span></div>
    <div class="flow" aria-label="Board columns in order">
      <span class="col">Idea</span><span class="arrow">→</span><span class="col app">In Progress</span><span class="arrow">→</span>
      <span class="col">Review</span><span class="arrow">→</span><span class="col app">Approved</span><span class="arrow">→</span>
      <span class="col">Scheduled</span><span class="arrow">→</span><span class="col">Published</span>
      <span class="muted small" style="margin-left:6px">· picture not right? → <span class="col app">Re-design</span></span>
    </div>
    <div class="how">
      <div class="how-step"><div class="num">1</div><div><b>Pick a draft:</b> drag it from Idea to <b>In Progress</b>.
        <p>If it is a <b>Graphic</b> or <b>GIF</b> post, the app makes the picture in the brand style (2 to 4 minutes), adds it to the card and moves the card to Review.
        <b>Text Only</b> posts go straight to Review. Newsjacking cards show the link to screenshot.</p></div></div>
      <div class="how-step"><div class="num">2</div><div><b>Check it in Review.</b> Edit the post text right in the card if you want.
        <p>Picture not right? Type what to change in the card's <b>Design Notes</b> field and drag it to <b>Re-design</b>. A new version comes back to Review.</p></div></div>
      <div class="how-step"><div class="num">3</div><div><b>Approve:</b> drag it to <b>Approved</b>.
        <p>It gets the next free posting day and moves to Scheduled (see the Calendar tab). On that day post it on LinkedIn, then drag it to Published. If the person's LinkedIn is connected, the app posts it at that time itself and moves it to Published.</p></div></div>
    </div>
  </section>

  <section class="card">
    <div class="section-head"><h2>What the app is doing</h2>
      <button id="syncbtn" type="button" class="btn ghost">Check Notion now</button></div>
    <div class="nowbox idle" id="nowbox">…</div>
    <details><summary>Recent activity</summary><ol class="steps" id="synclog"></ol></details>
  </section>

  <section class="card">
    <div class="section-head"><h2>Pictures</h2><span class="muted small">Newest first. Also on each card in Notion.</span></div>
    <div class="gallery" id="gallery"></div>
  </section>

  <p class="muted small" id="credit"></p>
</main>
<script>
const $ = id => document.getElementById(id);
const DAYS = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
let polling = null, busy = false, QUICK = false, running = false;
const STORE_KEY = 'lig-people';
function handleOf(url) { const m = /linkedin\.com\/in\/([^/?#]+)/i.exec(url || ''); return m ? m[1].toLowerCase() : url; }
function savedPeople() { try { return JSON.parse(localStorage.getItem(STORE_KEY)) || {}; } catch (e) { return {}; } }
function savePerson(r) {
  try {
    const all = savedPeople();
    all[handleOf(r.url)] = {name: r.name, url: r.url, niche: r.niche, history: r.history, notion: r.notion && r.notion.workspace, last_run: r.date};
    localStorage.setItem(STORE_KEY, JSON.stringify(all));
  } catch (e) {}
}
function el(tag, attrs, text) { const e = document.createElement(tag); Object.assign(e, attrs || {}); if (text != null) e.textContent = text; return e; }
function chip(pillar, n) { return el('span', {className: 'chip ' + pillar}, (n != null ? n + ' ' : '') + pillar); }

async function loadStatus() {
  const s = await fetch('/api/status').then(r => r.json());
  busy = !!s.active_job;
  if (s.pillars) $('splittext').textContent = s.pillars.map(p => p.share + '% ' + p.name).join(' · ');
  const box = $('people'); box.innerHTML = '';
  if (s.quick && !s.remember) {  // nothing is kept on the server: the people come from this browser
    s.profiles = Object.entries(savedPeople()).map(([h, p]) => ({slug: h, name: p.name, url: p.url, notion: p.notion, last_run: p.last_run,
      auto: {enabled: false, weekday: 0, time: '08:00', error: '', next: null}, next_mix: {},
      posting: {days: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'], time: '09:00', timezone: 'Asia/Kolkata'}}));
  }
  if (!s.profiles.length) box.append(el('p', {className: 'muted'}, 'No one added yet. Use "Add a new person" below.'));
  if (s.quick && !QUICK && !running) setTimeout(() => checkNotion(false), 500);  // first look when the page opens
  QUICK = !!s.quick;
  for (const p of s.profiles) box.append(personCard(p));
  $('add').open = !s.profiles.length;
  $('addbtn').disabled = busy || running;
  let c = s.credit ? `Apify credit left this month: $${s.credit.left.toFixed(2)} of $${Number(s.credit.limit).toFixed(2)}.` + (s.credit.left < 0.6 ? ' Not enough for another run.' : '') : '';
  if (!s.notion) c += ' Notion is not connected, so drafts are only saved on this computer.';
  const su = s.setup || {};
  if (!su.storage) c += ' Storage is not set up (add Upstash Redis in Vercel), so people and pictures are lost when the app restarts.';
  if (!su.pictures) c += ' Pictures cannot be made: set BROWSER_WS_ENDPOINT.';
  if (!su.files) c += ' The skills or font files are missing from the deployment.';
  $('credit').textContent = c;
  if (s.active_job && !polling) follow(s.active_job);
  if (s.drive) drive();
}

// On Vercel nothing runs in the background: while this page is open it asks the server to do the next step.
let driving = false, wake = null;
function kick() { if (wake) wake(); }
async function drive() {
  if (driving) return;
  driving = true;
  while (true) {
    let next = 60000;
    try {
      const t = await fetch('/api/tick', {method: 'POST'}).then(r => r.json());
      next = t.busy ? 5000 : t.more ? 1000 : 60000;
    } catch (e) { next = 20000; }
    await new Promise(r => { wake = r; setTimeout(r, next); });
    wake = null;
  }
}

async function deletePerson(p, btn) {
  if (!confirm(`Delete ${p.name}?\n\nTheir Notion board (all drafts, inspiration and weekly briefs) moves to Notion's trash, where you can restore it for 30 days. They are also removed from this app.`)) return;
  btn.disabled = true; btn.textContent = 'Deleting…';
  try {
    const r = await fetch(`/api/profiles/${encodeURIComponent(p.slug)}?name=${encodeURIComponent(p.name || '')}`, {method: 'DELETE'});
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || 'Could not delete (' + r.status + ')');
    try { const all = savedPeople(); delete all[p.slug]; delete all[handleOf(p.url)]; localStorage.setItem(STORE_KEY, JSON.stringify(all)); } catch (e) {}
  } catch (e) { alert(String(e.message || e)); btn.disabled = false; btn.textContent = 'Delete'; return; }
  loadStatus();
}

function showResult(j) {
  $('r-title').textContent = `${j.ideas.length} drafts are in Notion` + (j.name ? ' for ' + j.name : '');
  const box = $('r-result'); box.innerHTML = '';
  for (const i of j.ideas) { const d = el('div', {className: 'result-idea'}); const c = el('div', {className: 'chips'}); c.append(chip(i.pillar), el('span', {className: 'chip'}, i.format)); d.append(c, el('div', null, i.title)); box.append(d); }
  if (j.notion && j.notion.workspace) box.append(el('a', {className: 'btn accent', href: j.notion.workspace, target: '_blank', rel: 'noopener', style: 'margin-top:12px'}, 'Open in Notion ↗'));
}

// One request does the whole run and streams its progress; the browser remembers the person for next time.
async function runQuick(url) {
  if (running) return;
  running = true;
  const saved = savedPeople()[handleOf(url)] || {};
  $('adderr').hidden = true; $('running').hidden = false; $('r-err').hidden = true; $('r-result').innerHTML = '';
  $('r-title').innerHTML = '<span class="spinner"></span>';
  $('r-title').append(document.createTextNode('Making drafts' + (saved.name ? ' for ' + saved.name : '') + '… about 2 to 4 minutes, keep this tab open'));
  const log = $('r-log'); log.innerHTML = '';
  document.querySelectorAll('.btn.accent').forEach(b => b.disabled = true); $('addbtn').disabled = true;
  $('running').scrollIntoView({behavior: 'smooth', block: 'start'});
  let result = null, error = null;
  try {
    const r = await fetch('/api/run', {method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({url, days: 7, niche: saved.niche || null, history: saved.history || null})});
    if (!r.ok) { const j = await r.json().catch(() => ({})); throw new Error(j.detail || 'Could not start (' + r.status + ')'); }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = '';
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      let i;
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i).trim(); buf = buf.slice(i + 1);
        if (!line) continue;
        const m = JSON.parse(line);
        if (m.log) log.append(el('li', null, m.log));
        if (m.done) result = m.done;
        if (m.error) error = m.error;
      }
    }
  } catch (e) { error = error || String(e.message || e); }
  running = false;
  if (result) { savePerson(result); showResult(result); }
  else { $('r-title').textContent = 'Something went wrong'; $('r-err').textContent = error || 'The connection closed before the drafts were ready. Try again.'; $('r-err').hidden = false; }
  loadStatus();
}

function personCard(p) {
  const card = el('div', {className: 'person'});
  const top = el('div', {className: 'p-top'});
  top.append(el('div', {className: 'avatar', ariaHidden: 'true'}, (p.name || '?').charAt(0).toUpperCase()));
  const who = el('div', {className: 'grow'});
  who.append(el('div', {className: 'p-name'}, p.name));
  who.append(el('div', {className: 'muted small'}, (p.last_run ? 'Last drafts: ' + p.last_run : 'No drafts yet') +
    ` · posts go out ${p.posting.days.join(', ')} at ${p.posting.time} (${p.posting.timezone.split('/').pop().replace('_', ' ')} time)`));
  top.append(who);
  if (p.notion) top.append(el('a', {className: 'btn ghost', href: p.notion, target: '_blank', rel: 'noopener'}, 'Open Notion board ↗'));
  card.append(top);

  const mix = Object.entries(p.next_mix || {}).filter(([, n]) => n);
  if (mix.length) { const m = el('div', {className: 'chips'}); m.append(el('span', {className: 'muted small', style: 'margin-right:4px'}, 'Next drafts:')); for (const [k, n] of mix) m.append(chip(k, n)); card.append(m); }

  const ctl = el('div', {className: 'controls'});
  const left = el('div', {className: 'row'});
  const sw = el('label', {className: 'switch'});
  const cb = el('input', {type: 'checkbox', checked: p.auto.enabled}); cb.setAttribute('role', 'switch');
  sw.append(cb, el('span', {className: 'track'}), el('b', null, 'Auto'));
  const daySel = el('select', {ariaLabel: 'Day of the week for automatic drafts'}); DAYS.forEach((d, i) => daySel.append(el('option', {value: i, selected: i === p.auto.weekday}, d)));
  const when = el('span'); when.append(document.createTextNode('every '), daySel, document.createTextNode(' at ' + p.auto.time));
  left.append(sw, when);
  const save = async () => { await fetch(`/api/profiles/${p.slug}/auto`, {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({enabled: cb.checked, weekday: Number(daySel.value)})}); loadStatus(); };
  cb.onchange = save; daySel.onchange = save;
  const now = el('button', {className: 'btn accent', type: 'button', disabled: busy || running}, 'Make drafts now');
  now.onclick = () => start(p.url);
  const chk = el('button', {className: 'btn ghost', type: 'button'}, 'Check Notion now');
  chk.onclick = () => checkNotion(true, {slug: p.slug, name: p.name, btn: chk});
  const del = el('button', {className: 'btn danger', type: 'button', disabled: running}, 'Delete');
  del.onclick = () => deletePerson(p, del);
  const acts = el('div', {className: 'p-acts'}); acts.append(now, chk, del);
  ctl.append(left, acts); card.append(ctl);

  const line = el('div', {className: 'status-line muted'});
  if (p.auto.error) line.append(el('span', {className: 'err'}, 'Last automatic run failed: ' + p.auto.error + ' '));
  if (p.auto.enabled) line.append(el('span', {className: 'ok'}, 'Auto is on. '), document.createTextNode('Next drafts: ' + p.auto.next + '. The app must be open (if it was closed at that time, it runs as soon as you open it).'));
  else line.append(document.createTextNode('Auto is off. Drafts are only made when you click "Make drafts now".'));
  card.append(line);
  const li = p.linkedin || {};
  if (li.configured) {
    const lrow = el('div', {className: 'status-line muted row'});
    if (li.connected && !li.expired) lrow.append(el('span', {className: 'ok'}, 'LinkedIn connected' + (li.name ? ' as ' + li.name : '') + '. '),
      document.createTextNode('Scheduled posts go out on LinkedIn automatically at their time. Sign-in lasts until ' + li.expires + (li.days_left < 8 ? ': reconnect soon.' : '.')));
    else lrow.append(el('span', {className: li.expired ? 'err' : ''}, li.expired ? 'LinkedIn sign-in has expired: posts are not going out. ' : 'LinkedIn not connected: post Scheduled cards yourself. '));
    const full = location.origin + li.connect;
    const go = el('a', {className: 'btn ghost', href: full, target: '_blank', rel: 'noopener'}, li.connected ? 'Reconnect LinkedIn' : 'Connect LinkedIn');
    const copy = el('button', {className: 'btn ghost', type: 'button'}, 'Copy link for ' + (p.name || 'them').split(' ')[0]);
    copy.onclick = async () => { try { await navigator.clipboard.writeText(full); copy.textContent = 'Link copied'; } catch (e) { prompt('Send this link:', full); } };
    lrow.append(go, copy);
    card.append(lrow);
  }
  return card;
}

async function start(url) {
  if (QUICK) return runQuick(url);
  $('adderr').hidden = true;
  const r = await fetch('/api/jobs', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({url, days: 7})});
  const j = await r.json();
  if (!r.ok) { $('adderr').textContent = j.detail || 'Could not start.'; $('adderr').hidden = false; $('add').open = true; return; }
  follow(j.id); loadStatus(); kick();
}

function follow(id) {
  $('running').hidden = false; $('r-err').hidden = true; $('r-result').innerHTML = '';
  polling = setInterval(async () => {
    const r = await fetch('/api/jobs/' + id);
    if (!r.ok) { clearInterval(polling); polling = null; $('running').hidden = true; loadStatus(); return; }
    const j = await r.json();
    $('r-title').innerHTML = '<span class="spinner"></span>';
    $('r-title').append(document.createTextNode('Making drafts' + (j.name ? ' for ' + j.name : '') + (j.trigger === 'auto' ? ' (weekly auto run)' : '') + '…'));
    const log = $('r-log'); log.innerHTML = ''; for (const line of j.log) log.append(el('li', null, line));
    if (j.status === 'running') return;
    clearInterval(polling); polling = null;
    if (j.status === 'failed') { $('r-title').textContent = 'Something went wrong'; $('r-err').textContent = j.error; $('r-err').hidden = false; loadStatus(); return; }
    showResult(j);
    loadStatus();
  }, 3000);
}

// Online there is no background work: the page checks Notion itself (button, and every 2 minutes while open).
let syncing = false, quickSync = null;
try { quickSync = JSON.parse(localStorage.getItem('lig-sync')); } catch (e) {}
async function checkNotion(manual, who) {  // who: {slug, name, btn} to check one person's board
  if (syncing) return;
  syncing = true;
  const label = who && who.btn ? who.btn.textContent : '';
  if (who && who.btn) { who.btn.disabled = true; who.btn.textContent = 'Checking…'; }
  const done = () => { syncing = false; if (who && who.btn) { who.btn.disabled = false; who.btn.textContent = label; } };
  const q = new URLSearchParams(manual ? {manual: 1} : {});
  if (who) { q.set('slug', who.slug || ''); q.set('name', who.name || ''); }
  if (!QUICK) { await fetch('/api/sync?' + q, {method: 'POST'}); setTimeout(loadSync, 300); kick(); done(); return; }
  renderSync({running: true, current: who ? 'Looking at ' + who.name + "'s Notion board…" : 'Looking at the Notion boards…', log: (quickSync || {}).log || [], every_minutes: 2});
  try {
    const r = await fetch('/api/sync?' + q, {method: 'POST'});
    const s = await r.json();
    if (r.ok) quickSync = {...s, log: s.log.concat((quickSync || {}).log || []).slice(0, 80)};
    else quickSync = {...(quickSync || {log: []}), log: [new Date().toLocaleTimeString() + ' · ' + (s.detail || 'Could not reach Notion')].concat((quickSync || {}).log || []).slice(0, 80)};
    try { localStorage.setItem('lig-sync', JSON.stringify(quickSync)); } catch (e) {}
  } catch (e) {}
  done();
  loadSync();
  if (who) $('nowbox').scrollIntoView({behavior: 'smooth', block: 'center'});
}

async function loadSync() {
  if (QUICK) { if (!syncing) renderSync(quickSync || {last: null, running: false, log: [], current: '', every_minutes: 2}); return; }
  renderSync(await fetch('/api/sync').then(r => r.json()));
}

function renderSync(s) {
  const box = $('nowbox');
  if (s.running) { box.className = 'nowbox'; box.innerHTML = '<span class="spinner"></span>'; box.append(document.createTextNode(s.current || 'Looking at the Notion boards…')); }
  else { box.className = 'nowbox idle'; box.textContent = 'Waiting. It looks at Notion every ' + s.every_minutes + ' minutes' + (s.last ? ' (last look ' + s.last.slice(11, 16) + ')' : '') + '. Moved a card just now? Click "Check Notion now".'; }
  $('syncbtn').disabled = s.running;
  const log = $('synclog'); log.innerHTML = '';
  if (!s.log.length) log.append(el('li', null, 'Nothing yet. Activity shows here after you move a card in Notion.'));
  for (const line of s.log.slice(0, 30)) log.append(el('li', null, line));
}

async function loadGallery() {
  const items = await fetch('/api/visuals').then(r => r.json());
  const g = $('gallery'); g.innerHTML = '';
  if (!items.length) { g.append(el('p', {className: 'muted', style: 'grid-column: 1 / -1; margin: 0'}, 'No pictures yet. Drag a Graphic or GIF draft to In Progress in Notion.')); return; }
  for (const it of items) {
    const card = el('div', {className: 'pic'});
    if (it.image && it.status !== 'making') { const a = el('a', {href: it.image, target: '_blank', rel: 'noopener', title: 'Open full size'}); a.append(el('img', {src: it.image, alt: it.idea || 'Picture', loading: 'lazy'})); card.append(a); }
    else card.append(el('div', {className: 'ph'}, it.status === 'failed' ? 'Could not be made: ' + (it.error || 'unknown error') + '. Move the card again to retry.' : 'Being made… (2 to 4 minutes)'));
    const meta = el('div', {className: 'meta'});
    const c = el('div', {className: 'chips'}); if (it.pillar) c.append(chip(it.pillar)); c.append(el('span', {className: 'chip'}, (it.format || 'Graphic') + ' · v' + it.version)); meta.append(c);
    meta.append(el('span', null, it.idea)); meta.append(el('span', {className: 'muted small'}, it.person));
    const acts = el('div', {className: 'acts'});
    if (it.image) acts.append(el('a', {href: it.image + '?download=1'}, 'Download'));
    if (it.notion) acts.append(el('a', {href: it.notion, target: '_blank', rel: 'noopener'}, 'Open card ↗'));
    meta.append(acts); card.append(meta); g.append(card);
  }
}

$('addbtn').onclick = () => { const url = $('url').value.trim();
  if (!/linkedin\.com\/in\//i.test(url)) { $('adderr').textContent = 'Paste a LinkedIn profile link, like https://www.linkedin.com/in/their-name/'; $('adderr').hidden = false; return; }
  start(url); };
$('url').addEventListener('keydown', e => { if (e.key === 'Enter') $('addbtn').click(); });
$('syncbtn').onclick = () => checkNotion(true);
setInterval(() => { if (QUICK && !running) checkNotion(false); }, 120000);
setInterval(loadSync, 10000); loadSync();
setInterval(loadGallery, 30000); loadGallery();
setInterval(() => { if (!polling) loadStatus(); }, 30000); loadStatus();
</script>
</body></html>"""


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
