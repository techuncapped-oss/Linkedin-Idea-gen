"""Capture a person's content niche from their LinkedIn profile and recent posts.
Saved to data/profiles/<slug>/niche.json, which you can edit to steer what the generator watches."""
import json
from datetime import datetime, timezone
from typing import Any, Dict, List

from linkedin_idea_generator import brand, llm, pillars, profiles, skills
from linkedin_idea_generator.apify import run_actor

SCHEMA = {
    "type": "object",
    "required": ["founder", "niche_summary", "audience", "pillars", "keywords", "linkedin_queries", "x_queries", "subreddits", "reddit_queries", "voice", "avoid"],
    "properties": {
        "founder": {"type": "object", "required": ["name", "headline", "company", "positioning"], "description": "The person this niche belongs to", "properties": {
            "name": {"type": "string"}, "headline": {"type": "string"}, "company": {"type": "string"}, "positioning": {"type": "string"}}},
        "niche_summary": {"type": "string", "description": "2-3 sentences: who the founder helps, with what, and the point of view they own."},
        "audience": {"type": "string", "description": "The ideal follower: roles, company stage, problems."},
        "pillars": {"type": "array", "minItems": 3, "maxItems": 5, "items": {"type": "object", "required": ["name", "promise", "topics"], "properties": {
            "name": {"type": "string", "description": "Short label, e.g. 'Growth Content'"}, "promise": {"type": "string"}, "topics": {"type": "array", "items": {"type": "string"}}}}},
        "keywords": {"type": "array", "items": {"type": "string"}, "description": "8-15 niche terms people actually use."},
        "linkedin_queries": {"type": "array", "minItems": 4, "maxItems": 6, "items": {"type": "string"}, "description": "LinkedIn post-search queries (2-4 words each) that surface high-engagement posts in this niche."},
        "x_queries": {"type": "array", "minItems": 3, "maxItems": 5, "items": {"type": "string"}, "description": "X search terms (plain words, no operators)."},
        "subreddits": {"type": "array", "minItems": 4, "maxItems": 6, "items": {"type": "string"}, "description": "5 subreddit names without r/ where this audience discusses these topics. At least 3 should be specific to the niche (e.g. salesops, coldemail, b2b_sales, revops, GrowthHacking), at most 2 general ones (e.g. SaaS, startups). Only real, active subreddits."},
        "reddit_queries": {"type": "array", "minItems": 2, "maxItems": 4, "items": {"type": "string"}},
        "voice": {"type": "array", "items": {"type": "string"}, "description": "Observed voice and format traits from the founder's own posts."},
        "avoid": {"type": "array", "items": {"type": "string"}, "description": "Topics or tones that would be off-brand."},
    },
}

# Where to look for each content pillar. Nothing is posted to X or Reddit; they are only read for ideas.
SOURCES_SCHEMA = {
    "type": "object",
    "required": ["pillar_sources"],
    "properties": {"pillar_sources": {"type": "array", "description": "One entry per content pillar.", "items": {
        "type": "object",
        "required": ["pillar", "linkedin_queries", "x_queries", "x_accounts", "subreddits", "news_queries"],
        "properties": {
            "pillar": {"type": "string", "description": "The content pillar name, exactly as given."},
            "linkedin_queries": {"type": "array", "items": {"type": "string"}, "description": "0-3 LinkedIn post searches (2-4 words) that surface high-engagement posts of this kind in the niche."},
            "x_queries": {"type": "array", "items": {"type": "string"}, "description": "0-3 X searches (plain words, no operators)."},
            "x_accounts": {"type": "array", "items": {"type": "string"}, "description": "Newsjacking only (else empty): 8-15 real X handles without @ that break news this audience cares about first: AI labs, the niche's key tools and companies, investors, well-known operators."},
            "subreddits": {"type": "array", "items": {"type": "string"}, "description": "0-3 real, active subreddit names without r/ where these conversations happen."},
            "news_queries": {"type": "array", "items": {"type": "string"}, "description": "Newsjacking only (else empty): 3-5 Google News searches for launches, funding, layoffs and data in the niche (OR allowed)."},
        }}}},
}


def _post_text(p: Dict[str, Any]) -> str:
    eng = p.get("engagement") or {}
    when = (p.get("postedAt") or {}).get("date", "") if isinstance(p.get("postedAt"), dict) else p.get("postedAt", "")
    return f"[{str(when)[:10]} · {eng.get('likes', 0)} reactions · {eng.get('comments', 0)} comments]\n{(p.get('content') or '').strip()[:1500]}"


PROFILE_INPUT = {"profileScraperMode": "Profile details no email ($4 per 1k)"}


def scrape_inputs(profile: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The two Apify inputs: profile details and the 20 most recent original posts."""
    url = profile["linkedin_url"]
    return {"linkedin_profile": {"queries": [url], **PROFILE_INPUT},
            "linkedin_profile_posts": {"targetUrls": [url], "maxPosts": 20, "includeReposts": False}}


def save_raw(profile: Dict[str, Any], prof: List[Dict[str, Any]], posts: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not prof:
        raise RuntimeError(f"Could not read the LinkedIn profile {profile['linkedin_url']}. Check that it is public.")
    raw = profiles.folder(profile["slug"]) / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "linkedin_profile.json").write_text(json.dumps(prof, indent=1))
    (raw / "linkedin_posts.json").write_text(json.dumps(posts, indent=1))
    return {"profile": prof[0], "posts": posts}


def scrape(profile: Dict[str, Any]) -> Dict[str, Any]:
    """LinkedIn profile details and the 20 most recent original posts."""
    inputs = scrape_inputs(profile)
    return save_raw(profile, run_actor("linkedin_profile", inputs["linkedin_profile"]), run_actor("linkedin_profile_posts", inputs["linkedin_profile_posts"]))


def analyse(profile: Dict[str, Any], posts: List[Dict[str, Any]], brand_docs: str = "") -> Dict[str, Any]:
    exp = "; ".join(f"{e.get('position')} at {e.get('companyName')}" for e in (profile.get("experience") or [])[:6])
    docs = f"\n\nTHEIR BRAND AND STRATEGY DOCUMENTS (these outrank what the posts suggest)\n{brand_docs}\n" if brand_docs else ""
    prompt = f"""Capture this person's content niche so an agent can find trending posts in it on LinkedIn, X and Reddit.
In this output "pillars" means topic areas (what they talk about), not content types.{docs}

PROFILE
Name: {profile.get('firstName', '')} {profile.get('lastName', '')}
Headline: {profile.get('headline', '')}
About: {(profile.get('about') or '')[:3000]}
Experience: {exp}
Skills: {', '.join(s.get('name', '') if isinstance(s, dict) else str(s) for s in (profile.get('topSkills') or []))}
Followers: {profile.get('followerCount', '')}

RECENT POSTS (newest first)
""" + ("\n\n---\n\n".join(_post_text(p) for p in posts[:20]) or "(no recent posts; rely on the profile)") + """

Use only what the profile and posts show; do not invent clients, numbers or experience. Queries must be what the
audience would actually search or post about (e.g. "GTM engineering", "outbound automation"), not slogans."""
    system = "You are a content strategist capturing a creator's niche from primary evidence.\n\n" + skills.load(skills.NICHE_SKILLS)
    return llm.structured(system, prompt, SCHEMA, max_tokens=16000)


def niche_path(slug: str):
    return profiles.folder(slug) / "niche.json"


def capture(profile: Dict[str, Any], refresh_scrape: bool = True) -> Dict[str, Any]:
    """Scrape (or reuse) the profile and posts, have Claude describe the niche, save niche.json."""
    raw = profiles.folder(profile["slug"]) / "raw"
    if refresh_scrape or not (raw / "linkedin_profile.json").exists():
        scrape(profile)
    niche = describe(profile)
    niche["pillar_sources"] = plan_sources(profile, niche)
    save(profile["slug"], niche)
    return niche


def describe(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Claude's niche from the scraped profile and posts in raw/, saved without pillar sources (load() adds them)."""
    raw = profiles.folder(profile["slug"]) / "raw"
    li_profile = (json.loads((raw / "linkedin_profile.json").read_text()) or [{}])[0]
    posts = json.loads((raw / "linkedin_posts.json").read_text())
    niche = analyse(li_profile, posts, brand.docs(profile["slug"]))
    niche["linkedin_url"] = profile["linkedin_url"]
    niche["followers"] = li_profile.get("followerCount")
    niche["captured_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    niche["voice_samples"] = [(p.get("content") or "").strip()[:1200] for p in posts[:4] if p.get("content")]
    save(profile["slug"], niche)
    if not profile.get("name"):
        profile["name"] = niche["founder"]["name"]
        profiles.save(profile)
    return niche


def plan_sources(profile: Dict[str, Any], niche: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Decide where to look for each content pillar (LinkedIn, X searches and accounts, Reddit, Google News)."""
    pills = "\n".join(f"- {p['name']} ({round(p['share'] * 100)}%): {p['job']} {p['how']}" for p in pillars.for_niche(niche))
    topics = "\n".join(f"- {p['name']}: {', '.join(p['topics'][:6])}" for p in niche["pillars"])
    docs = brand.docs(profile["slug"])
    prompt = f"""Plan where an agent should look each week for content ideas for {niche['founder']['name']} ({niche['founder']['headline']}).
Everything found is only read for ideas; all content is written for LinkedIn.

NICHE: {niche['niche_summary']}
AUDIENCE: {niche['audience']}
TOPIC AREAS:
{topics}

CONTENT PILLARS (each needs its own sources)
{pills}
{f"BRAND AND STRATEGY DOCUMENTS{chr(10)}{docs}" if docs else ""}

For each content pillar give the searches that would surface the best raw material for that kind of post this week:
Newsjacking needs fresh news and viral threads (tracked X accounts, Google News, X and Reddit threads people are
arguing about); Authority needs high-engagement framework and how-to posts and real practitioner questions;
Conversion needs posts where a lead magnet, checklist or diagnostic offer got lots of comments; Personal needs
founder and operator story posts that resonated in this niche. Keep it tight: at most 12 LinkedIn searches,
5 X searches and 6 subreddits in total. Use real terms the audience uses, not slogans."""
    out = llm.structured("You are a content researcher planning weekly trend research for a LinkedIn creator.", prompt,
                         SOURCES_SCHEMA, max_tokens=12000, effort="medium")
    wanted = set(pillars.names(niche))
    return [s for s in out["pillar_sources"] if s["pillar"] in wanted]


def save(slug: str, niche: Dict[str, Any]) -> None:
    niche_path(slug).write_text(json.dumps(niche, indent=2, ensure_ascii=False))


def load(profile: Dict[str, Any], plan: bool = True) -> Dict[str, Any]:
    """plan=False skips planning per-pillar sources when they are missing (the collector then searches the niche's
    general queries for every pillar), which saves a Claude call."""
    path = niche_path(profile["slug"])
    if not path.exists():
        return capture(profile)
    niche = json.loads(path.read_text())
    if plan and not niche.get("pillar_sources"):  # niches captured before content pillars existed
        niche["pillar_sources"] = plan_sources(profile, niche)
        save(profile["slug"], niche)
    return niche
