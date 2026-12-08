"""Profiles: one per person whose niche the generator tracks. Stored in data/profiles/<slug>/profile.json."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from linkedin_idea_generator.config import DATA

PROFILES = DATA / "profiles"


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40] or "profile"


def handle_from_url(url: str) -> str:
    m = re.search(r"linkedin\.com/in/([^/?#]+)", url or "")
    if not m:
        raise ValueError("Give a LinkedIn profile URL like https://www.linkedin.com/in/<name>/")
    return m.group(1)


def normalise_url(url: str) -> str:
    return f"https://www.linkedin.com/in/{handle_from_url(url)}/"


def folder(slug: str) -> Path:
    return PROFILES / slug


def create(linkedin_url: str, slug: Optional[str] = None, name: str = "") -> Dict[str, Any]:
    url = normalise_url(linkedin_url)
    slug = _slug(slug or handle_from_url(url))
    path = folder(slug) / "profile.json"
    if path.exists():
        raise ValueError(f"Profile '{slug}' already exists")
    profile = {"slug": slug, "name": name, "linkedin_url": url, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "notion": {}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile, indent=2))
    return profile


def create_unique(linkedin_url: str) -> Dict[str, Any]:
    """create(), with "-2", "-3"… added to the short name if another person already has it."""
    base = _slug(handle_from_url(linkedin_url))
    slug, k = base, 2
    while (folder(slug) / "profile.json").exists():
        slug, k = f"{base}-{k}", k + 1
    return create(linkedin_url, slug=slug)


def get(slug: str) -> Dict[str, Any]:
    path = folder(slug) / "profile.json"
    if not path.exists():
        raise ValueError(f"No profile '{slug}'. Add one with: python -m linkedin_idea_generator add-profile <linkedin url>")
    return json.loads(path.read_text())


def save(profile: Dict[str, Any]) -> None:
    (folder(profile["slug"]) / "profile.json").write_text(json.dumps(profile, indent=2))


def all_profiles() -> List[Dict[str, Any]]:
    if not PROFILES.exists():
        return []
    return [json.loads(p.read_text()) for p in sorted(PROFILES.glob("*/profile.json")) if not p.parent.name.startswith("_")]
