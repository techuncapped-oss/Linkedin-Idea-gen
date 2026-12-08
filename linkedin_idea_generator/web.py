"""
Point-and-click app: one card per person with an Auto (weekly) switch and a "Make drafts now" button, a plain guide to
the Notion board, and every picture the app made.

Start it with the "Start LinkedIn Idea Generator.command" file (double-click), or:
    ./.venv/bin/python -m linkedin_idea_generator.web
then open http://localhost:8765. It only listens on this computer.
"""
import json
import re
import threading
import time
import traceback
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from linkedin_idea_generator import approvals, niche, notion, pillars, pipeline, profiles
from linkedin_idea_generator.config import settings

PORT = 8765
app = FastAPI(title="LinkedIn Idea Generator")

_jobs: Dict[str, Dict[str, Any]] = {}
_lock = threading.Lock()
_sync_lock = threading.Lock()
SYNC_EVERY_S = 120
_sync_state: Dict[str, Any] = {"last": None, "running": False, "log": [], "current": ""}


# ---------- Notion board sync ----------

def run_sync() -> None:
    """Make pictures for cards moved to In Progress or Re-design and schedule cards moved to Approved, for every profile."""
    if not notion.configured() or not _sync_lock.acquire(blocking=False):
        return
    try:
        _sync_state["running"] = True
        for p in profiles.all_profiles():
            lines: list = []

            def note(line: str, _lines=lines) -> None:
                _lines.append(line)
                _sync_state["current"] = f"{p.get('name') or p['slug']}: {line}"

            stamp = datetime.now().strftime("%d %b %H:%M")
            try:
                res = approvals.sync(p["slug"], log=note)
                if any(res.values()):
                    _sync_state["log"] = ([f"{stamp} · {p.get('name') or p['slug']}"] + lines + _sync_state["log"])[:80]
            except Exception as e:  # keep checking the other profiles
                traceback.print_exc()
                _sync_state["log"] = [f"{stamp} · {p.get('name') or p['slug']}: {_friendly(e)}"] + _sync_state["log"][:79]
        _sync_state["last"] = datetime.now().isoformat(timespec="seconds")
    finally:
        _sync_state["running"] = False
        _sync_state["current"] = ""
        _sync_lock.release()


def _start_due_auto_runs() -> None:
    for p in profiles.all_profiles():
        if not _active() and pipeline.auto_due(p):
            pipeline.mark_auto_attempt(p["slug"])
            _start_job(p["linkedin_url"], 7, trigger="auto")


def _loop() -> None:
    while True:
        time.sleep(SYNC_EVERY_S)
        try:
            _start_due_auto_runs()
        except Exception:
            traceback.print_exc()
        if not _active():  # don't compete with a drafts run for credit and time
            run_sync()


# ---------- draft runs ----------

class JobIn(BaseModel):
    url: str
    days: int = 7


class AutoIn(BaseModel):
    enabled: bool
    weekday: Optional[int] = None


def _active() -> Optional[Dict[str, Any]]:
    return next((j for j in _jobs.values() if j["status"] == "running"), None)


def _friendly(e: Exception) -> str:
    msg = str(e)
    if "Monthly usage hard limit exceeded" in msg or "platform-feature-disabled" in msg or "usage" in msg.lower() and "limit" in msg.lower():
        return "Your Apify credit for this month is used up. Upgrade the Apify plan or wait for next month."
    if "credit balance is too low" in msg.lower():
        return "The Anthropic (Claude) account is out of credit. Add credit at console.anthropic.com."
    return msg or e.__class__.__name__


def _work(job: Dict[str, Any], url: str, days: int) -> None:
    def log(line: str) -> None:
        job["log"].append(line.strip())

    try:
        handle = profiles.handle_from_url(url)
        existing = next((p for p in profiles.all_profiles() if profiles.handle_from_url(p["linkedin_url"]) == handle), None)
        if existing:
            profile = existing
        else:
            profile = profiles.create(url)
            log("New person: reading their LinkedIn profile and recent posts…")
            n = niche.capture(profile)
            log(f"Their niche: {n['niche_summary']}")
        job["profile"] = profile["slug"]
        job["name"] = profile.get("name") or profiles.get(profile["slug"]).get("name") or profile["slug"]
        summary = pipeline.run(profile["slug"], days=days, log=log)
        result = json.loads(open(f"{summary['folder']}/ideas.json").read())
        job["ideas"] = [{"title": i["title"], "format": i["format"], "pillar": i["pillar"], "hook": (i["hooks"] or [""])[0]} for i in result["ideas"]]
        job["notion"] = summary.get("notion")
        job["status"] = "done"
        log("Done.")
    except Exception as e:  # report every failure to the page
        traceback.print_exc()
        job["error"] = _friendly(e)
        job["status"] = "failed"
        if job.get("trigger") == "auto" and job.get("profile"):
            pipeline.mark_auto_attempt(job["profile"], error=job["error"])
    finally:
        job["finished_at"] = datetime.now().isoformat(timespec="seconds")


def _start_job(url: str, days: int, trigger: str = "manual") -> Dict[str, Any]:
    with _lock:
        if _active():
            raise HTTPException(409, "Drafts are already being made for someone. Wait for that to finish.")
        job = {"id": uuid.uuid4().hex[:10], "status": "running", "url": url, "log": [], "ideas": [], "notion": None, "trigger": trigger,
               "error": None, "profile": None, "name": "", "started_at": datetime.now().isoformat(timespec="seconds")}
        try:
            existing = next((p for p in profiles.all_profiles() if profiles.handle_from_url(p["linkedin_url"]) == profiles.handle_from_url(url)), None)
            if existing:
                job["profile"], job["name"] = existing["slug"], existing.get("name") or existing["slug"]
        except ValueError:
            pass
        _jobs[job["id"]] = job
    threading.Thread(target=_work, args=(job, url, max(1, min(days, 30))), daemon=True).start()
    return job


@app.post("/api/jobs")
def start_job(body: JobIn):
    try:
        profiles.handle_from_url(body.url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _start_job(body.url, body.days)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    if job_id not in _jobs:
        raise HTTPException(404, "Unknown job")
    return _jobs[job_id]


@app.post("/api/profiles/{slug}/auto")
def set_auto(slug: str, body: AutoIn):
    try:
        pipeline.set_auto(slug, body.enabled, body.weekday)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


def _next_mix(p: Dict[str, Any]) -> Dict[str, int]:
    path = niche.niche_path(p["slug"])
    if not path.exists():
        return {}
    n = json.loads(path.read_text())
    return pillars.plan(p["slug"], n, p.get("ideas_per_run", pillars.IDEAS_PER_RUN))


@app.get("/api/status")
def status():
    credit = None
    try:
        d = httpx.get("https://api.apify.com/v2/users/me/limits", params={"token": settings.apify_token}, timeout=15).json()["data"]
        used, limit = d["current"]["monthlyUsageUsd"], d["limits"]["maxMonthlyUsageUsd"]
        credit = {"used": round(used, 2), "limit": limit, "left": round(max(0, limit - used), 2)}
    except Exception:
        pass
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
                       "posting": {"days": [pipeline.WEEKDAYS[d][:3] for d in cfg["days"]], "time": cfg["linkedin_times"][0], "timezone": cfg["timezone"]}})
    active = _active()
    return {"credit": credit, "notion": notion.configured(), "profiles": people, "active_job": active["id"] if active else None,
            "pillars": [{"name": x["name"], "share": round(x["share"] * 100)} for x in pillars.PILLARS]}


@app.post("/api/sync")
def sync_now():
    if _sync_state["running"]:
        raise HTTPException(409, "Already checking Notion.")
    threading.Thread(target=run_sync, daemon=True).start()
    return {"ok": True}


@app.get("/api/sync")
def sync_status():
    return {**_sync_state, "every_minutes": SYNC_EVERY_S // 60}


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
                    "image": f"/visuals/{slug}/{folder.name}/{file}" if file and (folder / file).exists() else None,
                    "notion": meta.get("notion_url", ""), "when": meta.get("ready_at") or meta.get("started_at") or ""})
    return sorted(out, key=lambda g: g["when"], reverse=True)


@app.get("/visuals/{slug}/{folder}/{name}")
def visual_file(slug: str, folder: str, name: str, download: int = 0):
    if not re.fullmatch(r"[a-z0-9-]{1,40}", slug) or not re.fullmatch(r"[0-9a-f]{32}", folder) or not re.fullmatch(r"v\d{1,3}\.(png|gif)", name):
        raise HTTPException(404, "Not found")
    path = profiles.PROFILES / slug / "visuals" / folder / name
    if not path.exists():
        raise HTTPException(404, "Not found")
    return FileResponse(path, media_type="image/gif" if name.endswith(".gif") else "image/png",
                        filename=f"{slug}-{folder[:6]}-{name}" if download else None)


@app.on_event("startup")
def _start_loop() -> None:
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
        <p>It gets the next free posting day and moves to Scheduled (see the Calendar tab). On that day post it on LinkedIn, then drag it to Published.</p></div></div>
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
let polling = null, busy = false;
function el(tag, attrs, text) { const e = document.createElement(tag); Object.assign(e, attrs || {}); if (text != null) e.textContent = text; return e; }
function chip(pillar, n) { return el('span', {className: 'chip ' + pillar}, (n != null ? n + ' ' : '') + pillar); }

async function loadStatus() {
  const s = await fetch('/api/status').then(r => r.json());
  busy = !!s.active_job;
  if (s.pillars) $('splittext').textContent = s.pillars.map(p => p.share + '% ' + p.name).join(' · ');
  const box = $('people'); box.innerHTML = '';
  if (!s.profiles.length) box.append(el('p', {className: 'muted'}, 'No one added yet. Use "Add a new person" below.'));
  for (const p of s.profiles) box.append(personCard(p));
  $('add').open = !s.profiles.length;
  $('addbtn').disabled = busy;
  let c = s.credit ? `Apify credit left this month: $${s.credit.left.toFixed(2)} of $${Number(s.credit.limit).toFixed(2)}.` + (s.credit.left < 0.6 ? ' Not enough for another run.' : '') : '';
  if (!s.notion) c += ' Notion is not connected, so drafts are only saved on this computer.';
  $('credit').textContent = c;
  if (s.active_job && !polling) follow(s.active_job);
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
  const now = el('button', {className: 'btn accent', type: 'button', disabled: busy}, 'Make drafts now');
  now.onclick = () => start(p.url);
  ctl.append(left, now); card.append(ctl);

  const line = el('div', {className: 'status-line muted'});
  if (p.auto.error) line.append(el('span', {className: 'err'}, 'Last automatic run failed: ' + p.auto.error + ' '));
  if (p.auto.enabled) line.append(el('span', {className: 'ok'}, 'Auto is on. '), document.createTextNode('Next drafts: ' + p.auto.next + '. The app must be open (if it was closed at that time, it runs as soon as you open it).'));
  else line.append(document.createTextNode('Auto is off. Drafts are only made when you click "Make drafts now".'));
  card.append(line);
  return card;
}

async function start(url) {
  $('adderr').hidden = true;
  const r = await fetch('/api/jobs', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({url, days: 7})});
  const j = await r.json();
  if (!r.ok) { $('adderr').textContent = j.detail || 'Could not start.'; $('adderr').hidden = false; $('add').open = true; return; }
  follow(j.id); loadStatus();
}

function follow(id) {
  $('running').hidden = false; $('r-err').hidden = true; $('r-result').innerHTML = '';
  polling = setInterval(async () => {
    const j = await fetch('/api/jobs/' + id).then(r => r.json());
    $('r-title').innerHTML = '<span class="spinner"></span>';
    $('r-title').append(document.createTextNode('Making drafts' + (j.name ? ' for ' + j.name : '') + (j.trigger === 'auto' ? ' (weekly auto run)' : '') + '…'));
    const log = $('r-log'); log.innerHTML = ''; for (const line of j.log) log.append(el('li', null, line));
    if (j.status === 'running') return;
    clearInterval(polling); polling = null;
    if (j.status === 'failed') { $('r-title').textContent = 'Something went wrong'; $('r-err').textContent = j.error; $('r-err').hidden = false; loadStatus(); return; }
    $('r-title').textContent = `${j.ideas.length} drafts are in Notion` + (j.name ? ' for ' + j.name : '');
    const box = $('r-result');
    for (const i of j.ideas) { const d = el('div', {className: 'result-idea'}); const c = el('div', {className: 'chips'}); c.append(chip(i.pillar), el('span', {className: 'chip'}, i.format)); d.append(c, el('div', null, i.title)); box.append(d); }
    if (j.notion && j.notion.workspace) box.append(el('a', {className: 'btn accent', href: j.notion.workspace, target: '_blank', rel: 'noopener', style: 'margin-top:12px'}, 'Open in Notion ↗'));
    loadStatus();
  }, 3000);
}

async function loadSync() {
  const s = await fetch('/api/sync').then(r => r.json());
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
$('syncbtn').onclick = async () => { await fetch('/api/sync', {method: 'POST'}); setTimeout(loadSync, 300); };
setInterval(loadSync, 5000); loadSync();
setInterval(loadGallery, 10000); loadGallery();
setInterval(() => { if (!polling) loadStatus(); }, 30000); loadStatus();
</script>
</body></html>"""


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
