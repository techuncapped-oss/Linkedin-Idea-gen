"""Loads linkedin-funnel skills (skills/linkedin-funnel, MIT) to place in Claude system prompts."""
from pathlib import Path
from typing import Iterable

from linkedin_idea_generator.config import ROOT

BASE = ROOT / "skills" / "linkedin-funnel"


def load(paths: Iterable[str]) -> str:
    parts = []
    for rel in paths:
        p = BASE / rel
        if p.exists():
            parts.append(f"<skill path=\"{rel}\">\n{p.read_text(encoding='utf-8').strip()}\n</skill>")
    return "\n\n".join(parts)


NICHE_SKILLS = ["skills/capture-context/SKILL.md", "skills/content-strategy/SKILL.md", "skills/researcher/SKILL.md"]
IDEA_SKILLS = [
    "skills/researcher/SKILL.md",
    "skills/content-strategy/SKILL.md",
    "skills/linkedin-hook-writer/SKILL.md",
    "skills/linkedin-copywriter/SKILL.md",
    "skills/x-planner/SKILL.md",
    "skills/youtube-title-outlier-packaging/SKILL.md",
    "skills/youtube-script/SKILL.md",
    "skills/graphics-designer/SKILL.md",
    "skills/repurpose-content/SKILL.md",
    "context/voice/formats.md",
]
