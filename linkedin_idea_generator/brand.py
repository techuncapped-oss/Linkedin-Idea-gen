"""
A person's brand folder: data/profiles/<slug>/brand/

  content-strategy.md, brand-questionnaire.md, newsjacking-rules.md   docs Claude reads before writing (any *.md)
  tone-examples.md        their real posts grouped by content pillar (voice reference)
  brand.json              design tokens: name, title, company, website, colors, font, style_notes
  avatar.jpg              round photo in the graphic footer
  references/*.jpg        their own graphics, shown to Claude as the style to match
  source/                 the original documents (not read by the app)

Everything is optional: a profile without a brand folder gets neutral defaults.
"""
import base64
import io
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from linkedin_idea_generator import profiles, store

DEFAULT = {
    "name": "", "first_name": "", "title": "", "company": "", "website": "", "handle": "",
    "colors": {"ink": "#111110", "cream": "#F0EDE6", "accent": "#2563EB", "paper": "#FFFFFF"},
    "font": "Space Grotesk",
    "style_notes": ["Clean, premium LinkedIn graphic: one bold headline, a clear diagram, generous spacing, nothing busy."],
}
DOC_ORDER = ["content-strategy.md", "brand-questionnaire.md", "newsjacking-rules.md"]


def folder(slug: str) -> Path:
    return profiles.folder(slug) / "brand"


def tokens(slug: str, niche: Dict[str, Any] = None) -> Dict[str, Any]:
    path = folder(slug) / "brand.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    out = {**DEFAULT, **data, "colors": {**DEFAULT["colors"], **data.get("colors", {})}}
    if niche and not out["name"]:
        out["name"] = niche["founder"]["name"]
        out["first_name"] = out["name"].split(" ")[0]
        out["company"] = niche["founder"].get("company", "").split(" (")[0]
    return out


def docs(slug: str) -> str:
    """The brand documents, in a stable order, ready to place in a prompt."""
    base = folder(slug)
    if not base.exists():
        return ""
    names = [n for n in DOC_ORDER if (base / n).exists()]
    names += sorted(p.name for p in base.glob("*.md") if p.name not in names and p.name != "tone-examples.md")
    return "\n\n".join(f"<brand_doc name=\"{n}\">\n{(base / n).read_text(encoding='utf-8').strip()}\n</brand_doc>" for n in names)


def tone_examples(slug: str) -> str:
    path = folder(slug) / "tone-examples.md"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def avatar(slug: str) -> Path:
    path = folder(slug) / "avatar.jpg"
    return path if store.ensure(path) else None


def references(slug: str, limit: int = 4) -> List[Tuple[str, str]]:
    """Up to `limit` of their own graphics as (media_type, base64) for Claude to match. Animated GIFs (whatever their
    file extension) contribute their last, complete frame; everything is shrunk to a light JPEG."""
    from PIL import Image
    out = []
    store.ensure_folder(folder(slug) / "references")
    files = [p for p in sorted((folder(slug) / "references").glob("*")) if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".gif")]
    for p in files[:limit]:
        im = Image.open(p)
        if getattr(im, "n_frames", 1) > 1:
            im.seek(im.n_frames - 1)
        im = im.convert("RGB")
        im.thumbnail((1100, 1400))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        out.append(("image/jpeg", base64.b64encode(buf.getvalue()).decode()))
    return out
