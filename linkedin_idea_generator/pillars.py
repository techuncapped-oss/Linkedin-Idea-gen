"""
Content pillars and the split between them.

Every idea belongs to one pillar. Each run picks how many ideas of each pillar to write so that the running total
across all runs stays on the shares below (40/30/20/10): with 5 ideas a week that is 2 Newsjacking, 2 Authority and
1 Conversion one week, then 2 Newsjacking, 1 Authority, 1 Conversion and 1 Personal the next.

A profile can override the pillars with "content_pillars" in its niche.json (same shape as PILLARS).
"""
import json
from typing import Any, Dict, List

from linkedin_idea_generator import profiles

PILLARS: List[Dict[str, Any]] = [
    {"name": "Newsjacking", "share": 0.40, "color": "orange",
     "job": "Reach: get in front of people who have never heard of you.",
     "how": "React to this week's news and viral posts in the niche: launches, funding, layoffs, data, viral Reddit or X "
            "threads, trend formats ('X is dead'), brandjacking, namejacking and hot takes. Always link the exact post or "
            "article it reacts to; the picture is usually a screenshot of it."},
    {"name": "Authority", "share": 0.30, "color": "purple",
     "job": "Proof: convince the people who already found you.",
     "how": "Frameworks, whiteboards, teardowns, how-tos, case studies and proof from the person's own work. "
            "Usually a branded framework graphic."},
    {"name": "Conversion", "share": 0.20, "color": "green",
     "job": "Capture: move readers off LinkedIn into something the person owns.",
     "how": "A lead magnet or self-check offered against one specific pain, a newsletter teaser, an event or offer, "
            "with one clear comment or DM call to action."},
    {"name": "Personal", "share": 0.10, "color": "pink",
     "job": "Preference: the reason people pick this person over the other option.",
     "how": "Clever, not confessional: operator decisions, behind the scenes, humour, a photo of the person. "
            "Never invent a story; leave [your story: ...] placeholders."},
]
FORMATS = ["Text Only", "Graphic", "GIF"]
FORMAT_COLORS = {"Text Only": "gray", "Graphic": "pink", "GIF": "purple"}
IDEAS_PER_RUN = 5


def for_niche(niche: Dict[str, Any]) -> List[Dict[str, Any]]:
    return niche.get("content_pillars") or PILLARS


def names(niche: Dict[str, Any]) -> List[str]:
    return [p["name"] for p in for_niche(niche)]


def history(slug: str, pillar_names: List[str]) -> Dict[str, int]:
    """How many ideas of each pillar earlier runs produced."""
    counts = {n: 0 for n in pillar_names}
    for f in (profiles.folder(slug) / "runs").glob("*/ideas.json"):
        try:
            for idea in json.loads(f.read_text()).get("ideas", []):
                if idea.get("pillar") in counts:
                    counts[idea["pillar"]] += 1
        except (ValueError, OSError):
            continue
    return counts


def mix(pillars: List[Dict[str, Any]], past: Dict[str, int], n: int) -> Dict[str, int]:
    """Ideas per pillar for this run: one at a time to whichever pillar is furthest below its share."""
    total = sum(past.get(p["name"], 0) for p in pillars) + n
    gap = {p["name"]: p["share"] * total - past.get(p["name"], 0) for p in pillars}
    out = {p["name"]: 0 for p in pillars}
    for _ in range(n):
        best = max(pillars, key=lambda p: gap[p["name"]] - out[p["name"]])["name"]  # ties go to the earlier pillar
        out[best] += 1
    return out


def plan(slug: str, niche: Dict[str, Any], n: int = IDEAS_PER_RUN) -> Dict[str, int]:
    pillars = for_niche(niche)
    return mix(pillars, history(slug, [p["name"] for p in pillars]), n)
