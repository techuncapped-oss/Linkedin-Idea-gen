"""
Optional Google Sheets log of every run (Ideas and Inspiration tabs).

Needs a Google Cloud service account (no personal password): set GOOGLE_SERVICE_ACCOUNT_FILE to its JSON key and
GOOGLE_SHEET_ID to a spreadsheet shared with the service account's email as Editor.
"""
import os
from datetime import date
from typing import Any, Dict, List

from linkedin_idea_generator.config import ROOT

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
API = "https://sheets.googleapis.com/v4/spreadsheets"
TABS = {
    "Ideas": ["Date", "Profile", "Title", "Pillar", "Format", "Hook", "Post", "Screenshot", "Sources"],
    "Inspiration": ["Date", "Profile", "Platform", "Author", "Post", "URL", "Outlier", "Engagement", "Why it worked"],
}


def configured() -> bool:
    return bool(os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") and os.getenv("GOOGLE_SHEET_ID"))


def _session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account
    path = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "")
    if not os.path.isabs(path):
        path = str(ROOT / path)
    return AuthorizedSession(service_account.Credentials.from_service_account_file(path, scopes=SCOPES))


def _ensure_tabs(s, sheet_id: str) -> None:
    meta = s.get(f"{API}/{sheet_id}", params={"fields": "sheets.properties.title"}).json()
    have = {t["properties"]["title"] for t in meta.get("sheets", [])}
    missing = [t for t in TABS if t not in have]
    if missing:
        s.post(f"{API}/{sheet_id}:batchUpdate", json={"requests": [{"addSheet": {"properties": {"title": t}}} for t in missing]}).raise_for_status()
        for t in missing:
            s.post(f"{API}/{sheet_id}/values/{t}!A1:append", params={"valueInputOption": "RAW"}, json={"values": [TABS[t]]}).raise_for_status()


def write_run(slug: str, result: Dict[str, Any], today: date) -> int:
    sheet_id = os.environ["GOOGLE_SHEET_ID"]
    s = _session()
    _ensure_tabs(s, sheet_id)
    d = today.isoformat()
    ideas: List[list] = [[d, slug, i["title"], i["pillar"], i["format"], i["hooks"][0] if i["hooks"] else "",
                          i["post"][:45000], (i.get("screenshot") or {}).get("url", ""), "\n".join(x["url"] for x in i["sources"])] for i in result["ideas"]]
    insp: List[list] = [[d, slug, p["platform"], p["author"] or p["handle"], (p["title"] or p["text"])[:500], p["url"], p["outlier_score"],
                         p["engagement"], p.get("why_it_worked", "")] for p in result["candidates"] if p.get("relevant")]
    for tab, rows in (("Ideas", ideas), ("Inspiration", insp)):
        if rows:
            s.post(f"{API}/{sheet_id}/values/{tab}!A1:append", params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                   json={"values": rows}).raise_for_status()
    return len(ideas) + len(insp)
