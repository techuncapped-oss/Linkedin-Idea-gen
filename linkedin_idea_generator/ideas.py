"""Turn the week's outlier posts and news into LinkedIn drafts (one per idea), split across the content pillars,
in the person's voice. Formats: Text Only, Graphic or GIF. Everything is for LinkedIn; X, Reddit and news are sources."""
import json
from typing import Any, Dict, List

from linkedin_idea_generator import brand, llm, pillars, skills

FORMATS = pillars.FORMATS
IDEA_SKILLS = [
    "skills/researcher/SKILL.md",
    "skills/content-strategy/SKILL.md",
    "skills/linkedin-hook-writer/SKILL.md",
    "skills/linkedin-copywriter/SKILL.md",
    "skills/graphics-designer/SKILL.md",
    "context/voice/formats.md",
]


def schema(pillar_names: List[str]) -> Dict[str, Any]:
    return {
        "type": "object",
        "required": ["trends", "inspiration", "ideas"],
        "properties": {
            "trends": {"type": "array", "description": "3 to 5 themes getting outsized engagement or coverage this week in this niche.", "items": {
                "type": "object", "required": ["theme", "summary", "refs"], "properties": {
                    "theme": {"type": "string"}, "summary": {"type": "string"}, "refs": {"type": "array", "items": {"type": "string"}}}}},
            "inspiration": {"type": "array", "description": "One entry per candidate you reviewed.", "items": {
                "type": "object", "required": ["ref", "relevant", "why_it_worked"], "properties": {
                    "ref": {"type": "string", "description": "The candidate's ref, e.g. P7"},
                    "relevant": {"type": "boolean", "description": "True only if it is genuinely about this niche and audience."},
                    "why_it_worked": {"type": "string", "description": "The hook, format, news value or insight that earned attention, in one or two sentences."}}}},
            "ideas": {"type": "array", "description": "Exactly the number of ideas per pillar asked for.", "items": {
                "type": "object",
                "required": ["title", "pillar", "format", "north_star", "angle", "why_now", "hooks", "post", "visual_brief", "screenshot", "cta", "source_refs"],
                "properties": {
                    "title": {"type": "string", "description": "Working title, under 90 characters."},
                    "pillar": {"type": "string", "enum": pillar_names},
                    "format": {"type": "string", "enum": FORMATS},
                    "north_star": {"type": "string", "description": "The north star or core belief from the strategy this post points at, in a few words. Empty if the person has none."},
                    "angle": {"type": "string", "description": "The person's specific point of view, not a summary of the source."},
                    "why_now": {"type": "string", "description": "The evidence: what is getting engagement or making news this week and how this idea builds on it."},
                    "hooks": {"type": "array", "description": "3 alternative opening hooks (line 1 + line 2).", "items": {"type": "string"}},
                    "post": {"type": "string", "description": "The full LinkedIn post, paste-ready, real line breaks, using the first hook. For Graphic and GIF it is the caption that goes with the image."},
                    "visual_brief": {"type": "string", "description": "Graphic or GIF only (empty for Text Only): the diagram type, the headline (key words marked with *asterisks* for the accent colour), every line of on-image text in order, and for a GIF the order things appear in. Short labels, no placeholders."},
                    "screenshot": {"type": "object", "required": ["url", "what", "highlight"], "description": "Newsjacking: the exact post, thread or article to screenshot for the post. Other pillars: empty strings.", "properties": {
                        "url": {"type": "string", "description": "The source link, copied exactly from the candidate."},
                        "what": {"type": "string", "description": "What to capture, e.g. 'the Reddit thread title and first paragraph'."},
                        "highlight": {"type": "string", "description": "The exact line to put the red box around."}}},
                    "cta": {"type": "string"},
                    "source_refs": {"type": "array", "description": "Refs of the posts or articles this idea came from.", "items": {"type": "string"}},
                }}},
        },
    }


FORMAT_RULES = """Formats (LinkedIn only):
- Text Only: the post is the whole thing. For Newsjacking the team adds the screenshot of the source, so the post
  should read well next to it. For Personal, suggest a photo of the person in visual_brief only if it truly helps
  (else leave it empty).
- Graphic: one branded image plus the post as its caption. Use it when the idea is a framework, steps, layers, a
  comparison, a stack map, a checklist, a matrix or a stat. visual_brief gives the exact on-image text: a headline of
  at most 9 words (accent words in *asterisks*), an optional subtitle, then each label in order (2 to 8 words each,
  at most about 30 labels). Nothing that needs filling in later.
- GIF: the same as Graphic, with subtle motion in the person's GIF style: the whole picture stays on screen while
  glowing pulses travel along the connectors, cards float a few pixels or a light orbits a ring. Best for flows,
  pipelines, stacks and layered diagrams. Say in visual_brief what moves. Ask for a step-by-step build only when the
  order of reveal itself teaches something.
Aim for a mix: across the run use at least two formats, and make one Authority idea a GIF when its diagram has
connectors or layers that motion would bring to life."""


def _candidate_line(ref: str, p: Dict[str, Any]) -> str:
    body = (p["title"] + "\n" if p["title"] else "") + (p["text"] or "")
    if p["platform"] == "News":
        head = f"[{ref}] News · {p['author'] or 'unknown outlet'} · {str(p.get('posted_at') or '')[:10]} · search \"{p['query']}\" · {p['url']}"
    else:
        stats = f"{p['likes']} likes/upvotes, {p['comments']} comments, {p['shares']} shares" + (f", {p['views']} views" if p.get("views") else "")
        head = (f"[{ref}] {p['platform']} · {p['author'] or p['handle']} · {p['media']} · {stats} · outlier {p['outlier_score']}x"
                f" · search \"{p['query']}\" · {p['url']}")
    return f"{head}\n{body.strip()[:1200]}"


PER_PILLAR = {"Newsjacking": 24, "Authority": 12, "Conversion": 8, "Personal": 8}


def pick_candidates(posts: List[Dict[str, Any]], mix: Dict[str, int]) -> Dict[str, List[Dict[str, Any]]]:
    """Strongest material per pillar for the pillars this run writes. Newsjacking gets news plus the best threads."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    used = set()
    for pillar, n in mix.items():
        if not n:
            continue
        cap = PER_PILLAR.get(pillar, 10)
        mine = [p for p in posts if p.get("pillar") == pillar]
        if pillar == "Newsjacking":
            picked = [p for p in mine if p["platform"] == "News"][:10] + [p for p in mine if p["platform"] != "News"][:cap - 10]
        else:
            picked = mine[:cap]
        if len(picked) < 4:  # thin results: borrow the best untagged posts
            picked += [p for p in posts if not p.get("pillar") and p["platform"] != "News" and p not in picked][:cap - len(picked)]
        out[pillar] = [p for p in picked if p["id"] not in used]
        used.update(p["id"] for p in picked)
    return out


def generate(slug: str, niche: Dict[str, Any], candidates: Dict[str, List[Dict[str, Any]]], mix: Dict[str, int]) -> Dict[str, Any]:
    refs: Dict[str, Dict[str, Any]] = {}
    sections = []
    for pillar, posts in candidates.items():
        lines = []
        for p in posts:
            ref = f"P{len(refs) + 1}"
            refs[ref] = p
            lines.append(_candidate_line(ref, p))
        sections.append(f"--- For {pillar} ---\n" + ("\n\n".join(lines) or "(nothing found this week; use the strongest relevant material from the other sections)"))
    pills = "\n".join(f"- {p['name']} ({round(p['share'] * 100)}% of all posts): {p['job']} {p['how']}" for p in pillars.for_niche(niche))
    wanted = ", ".join(f"{n} {name}" for name, n in mix.items() if n)
    total = sum(mix.values())
    topics = "\n".join(f"- {p['name']}: {p['promise']}" for p in niche["pillars"])
    voice = "\n".join(f"- {v}" for v in niche.get("voice", []))
    docs = brand.docs(slug)
    tone = brand.tone_examples(slug) or "\n\n---\n\n".join(niche.get("voice_samples", [])[:3])
    name = niche["founder"]["name"]
    prompt = f"""You are writing this week's LinkedIn drafts for {name} ({niche['founder']['headline']}).

NICHE
{niche['niche_summary']}

AUDIENCE
{niche['audience']}

TOPIC AREAS SHE OR HE OWNS
{topics}

CONTENT PILLARS (every idea has exactly one)
{pills}

VOICE (observed)
{voice}

AVOID
{chr(10).join('- ' + a for a in niche.get('avoid', []))}
{f"{chr(10)}BRAND AND STRATEGY DOCUMENTS (these are the rules; they outrank everything else here){chr(10)}{docs}{chr(10)}" if docs else ""}
THEIR REAL POSTS (voice reference only; never reuse sentences)
{tone}

CANDIDATES FROM THIS WEEK, grouped by the pillar they were found for (social posts strongest first, then news)
""" + "\n\n".join(sections) + f"""

TASK
1. Review every candidate. Mark it relevant only if it is genuinely about this niche and would interest this audience;
   say what made it work.
2. Name 3 to 5 trends visible across the relevant candidates, citing refs.
3. Write exactly {total} ideas: {wanted}. Each idea is a complete LinkedIn post ready for review, not a note.
   - Build on the candidates (cite their refs in source_refs) but take {name}'s own angle; never copy or paraphrase.
   - Newsjacking: react to a specific story or thread from this week. Put its exact link in screenshot.url (copied
     from the candidate line), say what to capture and the exact line to box in red. The post explains what it means
     for the audience, not what happened.
   - Authority: a framework, teardown or how-to the audience can use. Prefer Graphic or GIF.
   - Conversion: one specific pain, one owned asset or offer, one clear comment or DM call to action.
   - Personal: clever, not confessional. Never invent a story, client, number or credential; use placeholders like
     [your story: ...] where only the person can fill in. Brand rules on what personal topics are allowed apply.
   - Point each post at the strategy's north stars when they exist.
   - Never invent numbers, clients or results. Placeholders like [your example: ...] are fine in the post (never on images).
{FORMAT_RULES}
Write in their voice, plainly, with no em dashes and no hype words.
Refs like P3 are only for the refs/source_refs fields. In any text a person reads, name the source instead
(e.g. "a Reddit thread in r/sales"), never "P3"."""
    system = ("You are a content strategist and ghostwriter for a LinkedIn creator. You use outlier posts and fresh news as "
              "evidence of what the audience wants right now, then write original posts in the creator's voice.\n\n"
              + skills.load(IDEA_SKILLS))
    out = llm.structured(system, prompt, schema(pillars.names(niche)), max_tokens=64000, effort="high")
    out["ideas"] = out["ideas"][:total]
    for idea in out["ideas"]:
        idea["sources"] = [refs[r] for r in idea.get("source_refs", []) if r in refs]
        if idea["format"] == "Text Only":
            idea["visual_brief"] = idea.get("visual_brief", "") if idea["pillar"] == "Personal" else ""
        shot = idea.get("screenshot") or {}
        if not shot.get("url") and idea["pillar"] == "Newsjacking" and idea["sources"]:
            shot["url"] = idea["sources"][0]["url"]
        idea["screenshot"] = {"url": shot.get("url", ""), "what": shot.get("what", ""), "highlight": shot.get("highlight", "")}
    why = {i["ref"]: i for i in out.get("inspiration", [])}
    for ref, p in refs.items():
        p["ref"] = ref
        p["relevant"] = why.get(ref, {}).get("relevant", False)
        p["why_it_worked"] = why.get(ref, {}).get("why_it_worked", "")
    out["candidates"] = list(refs.values())
    out["mix"] = mix
    return out


def source_label(s: Dict[str, Any]) -> str:
    if s["platform"] == "News":
        return f"News · {s['author'] or 'article'} · {s['title'][:80]}"
    return f"{s['platform']} · {s['author'] or s['handle']} · {s['outlier_score']}x the usual engagement"


def to_markdown(niche: Dict[str, Any], result: Dict[str, Any]) -> str:
    lines = [f"# LinkedIn drafts for {niche['founder']['name']}", ""]
    lines += ["## Trends this week", ""] + [f"- **{t['theme']}**: {t['summary']} ({', '.join(t['refs'])})" for t in result["trends"]] + [""]
    for n, idea in enumerate(result["ideas"], 1):
        lines += [f"## {n}. {idea['title']}", f"*{idea['pillar']} · {idea['format']}" + (f" · {idea['north_star']}" if idea.get("north_star") else "") + "*", ""]
        if idea.get("screenshot", {}).get("url"):
            s = idea["screenshot"]
            lines += [f"**Screenshot:** {s['url']}", f"Capture {s['what']}; red box around: \"{s['highlight']}\"", ""]
        lines += [f"**Angle:** {idea['angle']}", "", f"**Why now:** {idea['why_now']}", "", "**Hooks**"]
        lines += [f"- {h}" for h in idea["hooks"]] + ["", "**Post**", "", idea["post"], ""]
        if idea.get("visual_brief"):
            lines += ["**Visual brief**", "", idea["visual_brief"], ""]
        lines += [f"**CTA:** {idea['cta']}", "", "**Sources**"]
        lines += [f"- [{source_label(s)}]({s['url']})" for s in idea["sources"]] + [""]
    return "\n".join(lines)


def dump(result: Dict[str, Any]) -> str:
    return json.dumps(result, indent=2, ensure_ascii=False)
