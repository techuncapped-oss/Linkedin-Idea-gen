"""
Collect recent posts and news in a niche, per content pillar, from LinkedIn, X, Reddit and Google News (via Apify),
and flag the outliers. X, Reddit and the news are only read for ideas; nothing is posted there.

Every post is normalised to one shape (see _post) and tagged with the pillar whose search found it. Outlier score =
the post's engagement divided by the median engagement of posts from the same platform and search, so "8.0" means
eight times the typical post for that topic. News articles have no engagement; they are kept newest first.
"""
import statistics
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from linkedin_idea_generator.apify import ApifyError, run_actor

# How much each interaction counts: comments and shares signal more than a like.
WEIGHTS = {"likes": 1, "comments": 3, "shares": 4}


def _post(platform: str, id_: str, url: str, author: str, handle: str, followers: Optional[int], text: str, title: str,
          posted_at: Optional[str], likes: int, comments: int, shares: int, views: Optional[int], query: str, media: str) -> Dict[str, Any]:
    engagement = likes * WEIGHTS["likes"] + comments * WEIGHTS["comments"] + shares * WEIGHTS["shares"]
    return {
        "id": f"{platform}:{id_}", "platform": platform, "url": url, "author": author, "handle": handle, "followers": followers,
        "title": title, "text": text, "posted_at": posted_at, "likes": likes, "comments": comments, "shares": shares,
        "views": views, "engagement": engagement, "query": query, "media": media,
    }


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


# ---------- LinkedIn ----------

def linkedin(queries: List[str], per_query: int = 10, days: int = 7) -> List[Dict[str, Any]]:
    limit = "24h" if days <= 1 else "week" if days <= 7 else "month"
    items = run_actor("linkedin_post_search", {"searchQueries": queries, "maxPosts": per_query, "postedLimit": limit, "sortBy": "relevance"})
    out = []
    for it in items:
        if it.get("type") not in (None, "post") or not it.get("content"):
            continue
        a, e = it.get("author") or {}, it.get("engagement") or {}
        media = "document" if it.get("document") else "image" if it.get("postImages") else "video" if (it.get("contentAttributes") and "video" in str(it.get("contentAttributes")).lower()) else "text"
        out.append(_post(
            "LinkedIn", str(it.get("id")), it.get("linkedinUrl") or "", a.get("name") or "", a.get("publicIdentifier") or "",
            a.get("followersCount"), it.get("content") or "", "", (it.get("postedAt") or {}).get("date"),
            _int(e.get("likes")), _int(e.get("comments")), _int(e.get("shares")), None, _query_text(it.get("query")), media,
        ))
    return out


# ---------- X ----------

def _x_date(s: str) -> Optional[str]:
    try:
        return datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y").astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


def _x_items(content: str, label: str, per_query: int, since: str, min_likes: int) -> List[Dict[str, Any]]:
    items = run_actor("x_search", {"twitterContent": content, "queryType": "Top", "lang": "en", "maxItems": per_query,
                                   "min_faves": min_likes, "since": since, "until": "", "from": ""}, timeout_s=240)
    out = []
    for it in items:
        if it.get("type") not in (None, "tweet") or it.get("isRetweet") or not it.get("text"):
            continue
        a = it.get("author") or {}
        media = "video" if it.get("videos") else "image" if it.get("media") else "text"
        out.append(_post(
            "X", str(it.get("id")), it.get("url") or "", a.get("name") or "", a.get("userName") or "", a.get("followers"),
            it.get("fullText") or it.get("text") or "", "", _x_date(it.get("createdAt")),
            _int(it.get("likeCount")), _int(it.get("replyCount")), _int(it.get("retweetCount")) + _int(it.get("quoteCount")),
            _int(it.get("viewCount")) or None, label, media,
        ))
    return out


def x(queries: List[str], per_query: int = 20, days: int = 7, min_likes: int = 20) -> List[Dict[str, Any]]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d_00:00:00_UTC")
    out = []
    for q in queries:
        out += _x_items(q, q, per_query, since, min_likes)
    return out


def x_accounts(handles: List[str], days: int = 7, per_batch: int = 30, min_likes: int = 20) -> List[Dict[str, Any]]:
    """Recent original posts from accounts that break news first (searched in batches of 8 handles)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d_00:00:00_UTC")
    handles = [h.lstrip("@").strip() for h in handles if h.strip()]
    out = []
    for i in range(0, len(handles), 8):
        batch = handles[i:i + 8]
        content = "(" + " OR ".join(f"from:{h}" for h in batch) + ") -filter:replies"
        out += _x_items(content, "tracked accounts", per_batch, since, min_likes)
    return out


# ---------- Google News ----------

def news(queries: List[str], days: int = 7, per_query: int = 8) -> List[Dict[str, Any]]:
    timeframe = "1d" if days <= 1 else "7d" if days <= 7 else "30d"
    items = run_actor("google_news", {"keywords": queries, "maxArticles": per_query, "timeframe": timeframe, "region_language": "US:en",
                                      "decodeUrls": True, "extractDescriptions": False, "extractImages": False}, timeout_s=300)
    out = []
    for it in items:
        url = it.get("url") or it.get("link") or ""
        title = it.get("title") or ""
        if not url or not title:
            continue
        source = it.get("source") if isinstance(it.get("source"), str) else (it.get("source") or {}).get("name", "")
        when = it.get("publishedAt") or it.get("date") or it.get("published") or None
        p = _post("News", url, url, source or "", source or "", None, it.get("description") or it.get("snippet") or "", title,
                  str(when) if when else None, 0, 0, 0, None, str(it.get("keyword") or it.get("query") or ""), "article")
        out.append(p)
    return out


# ---------- Reddit ----------

def _query_text(q: Any) -> str:
    """Scrapers report the query as text or as an object (LinkedIn: {"search": ...}); keep the text."""
    if isinstance(q, dict):
        return str(q.get("search") or q.get("query") or q.get("q") or q.get("text") or "")
    return str(q or "")


def reddit(subreddits: List[str], queries: List[str], per_sub: int = 15, days: int = 7) -> List[Dict[str, Any]]:
    """Top posts of the period in each niche subreddit. Only posts from those subreddits are kept."""
    timeframe = "day" if days <= 1 else "week" if days <= 7 else "month"
    wanted = {s.removeprefix("r/").lower() for s in subreddits}
    out = []
    for sub in subreddits:
        name = sub.removeprefix("r/")
        try:
            items = run_actor("reddit_search", {"subredditName": name, "subredditSort": "top", "subredditTimeframe": timeframe,
                                                "maxPosts": per_sub, "scrapeComments": False, "includeNsfw": False}, timeout_s=240)
        except ApifyError:
            continue  # one subreddit failing shouldn't sink the run
        for it in items:
            if it.get("kind") not in (None, "post") or it.get("over_18") or it.get("pinned"):
                continue
            if str(it.get("subreddit") or "").lower() not in wanted:
                continue  # the scraper occasionally returns posts from elsewhere
            media = "video" if it.get("is_video") else "image" if it.get("post_hint") == "image" or it.get("is_gallery") else "text"
            out.append(_post(
                "Reddit", str(it.get("id")), it.get("url") or it.get("permalink") or "", it.get("author") or "", it.get("subreddit") or "",
                it.get("subreddit_subscribers"), it.get("body") or "", it.get("title") or "", it.get("created_utc"),
                _int(it.get("score")), _int(it.get("num_comments")), 0, None, f"r/{it.get('subreddit') or name}", media,
            ))
    return out


# ---------- outliers ----------

def _when(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def score_outliers(posts: List[Dict[str, Any]], days: int) -> List[Dict[str, Any]]:
    """Dedupe, drop old posts, and set outlier_score = engagement / median engagement of its platform+query group."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days + 1)
    seen, fresh = set(), []
    for p in posts:
        if p["id"] in seen or not p["url"]:
            continue
        seen.add(p["id"])
        when = _when(p["posted_at"])
        if when and when < cutoff:
            continue
        fresh.append(p)
    social = [p for p in fresh if p["platform"] != "News"]
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for p in social:
        groups.setdefault(f"{p['platform']}|{p['query']}", []).append(p)
    platform_medians = {
        plat: statistics.median([p["engagement"] for p in social if p["platform"] == plat] or [1])
        for plat in {p["platform"] for p in social}
    }
    for group in groups.values():
        # small groups are noisy, so fall back to the platform-wide median
        base = statistics.median([p["engagement"] for p in group]) if len(group) >= 5 else platform_medians[group[0]["platform"]]
        for p in group:
            p["outlier_score"] = round(p["engagement"] / max(base, 1), 1)
    newest = datetime.min.replace(tzinfo=timezone.utc)
    articles = sorted((p for p in fresh if p["platform"] == "News"), key=lambda p: _when(p["posted_at"]) or newest, reverse=True)
    for p in articles:
        p["outlier_score"] = 0
    return sorted(social, key=lambda p: (p["outlier_score"], p["engagement"]), reverse=True) + articles


def sources(niche: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The niche's per-pillar sources; older niches without them search everything for every pillar."""
    if niche.get("pillar_sources"):
        return niche["pillar_sources"]
    return [{"pillar": "", "linkedin_queries": niche["linkedin_queries"][:4], "x_queries": niche["x_queries"][:4], "x_accounts": [],
             "subreddits": niche["subreddits"][:5], "news_queries": []}]


def _first_seen(srcs: List[Dict[str, Any]], key: str, cap: int) -> Dict[str, str]:
    """query -> pillar, in pillar order, without duplicates, at most `cap` queries."""
    out: Dict[str, str] = {}
    for s in srcs:
        for q in s.get(key, []):
            q = q.strip()
            if q and q.lower() not in {k.lower() for k in out} and len(out) < cap:
                out[q] = s["pillar"]
    return out


def collect(niche: Dict[str, Any], days: int = 7, log: Callable[[str], None] = print, only: Optional[set] = None) -> List[Dict[str, Any]]:
    """Search the pillars' sources in parallel (only the pillars in `only`, when given) and return every post, scored,
    best outliers first, news last. Each post carries the pillar whose search found it."""
    srcs = [s for s in sources(niche) if not only or not s["pillar"] or s["pillar"] in only]
    li = _first_seen(srcs, "linkedin_queries", 12)  # LinkedIn search is the costly scraper
    xq = _first_seen(srcs, "x_queries", 5)
    subs = _first_seen(srcs, "subreddits", 6)
    nq = _first_seen(srcs, "news_queries", 5)
    handles = [h for s in srcs for h in s.get("x_accounts", [])][:24]
    tracked_pillar = next((s["pillar"] for s in srcs if s.get("x_accounts")), "")
    news_pillar = next((s["pillar"] for s in srcs if s.get("news_queries")), "")
    tasks = {
        "LinkedIn": lambda: linkedin(list(li), days=days),
        "X": lambda: x(list(xq), days=days),
        "X tracked accounts": lambda: x_accounts(handles, days=days),
        "Reddit": lambda: reddit(list(subs), [], days=days),
        "Google News": lambda: news(list(nq), days=days),
    }
    posts: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {name: pool.submit(fn) for name, fn in tasks.items() if (name != "X tracked accounts" or handles) and (name != "Google News" or nq)}
        for name, fut in futures.items():
            try:
                got = fut.result()
                log(f"  {name}: {len(got)} {'articles' if name == 'Google News' else 'posts'}")
                posts += got
            except ApifyError as e:
                log(f"  {name}: skipped ({e})")
    lookup = {**{q.lower(): p for q, p in li.items()}, **{q.lower(): p for q, p in xq.items()},
              **{f"r/{s.removeprefix('r/')}".lower(): p for s, p in subs.items()}, **{q.lower(): p for q, p in nq.items()}}
    for p in posts:
        if p["query"] == "tracked accounts":
            p["pillar"] = tracked_pillar
        else:  # the news scraper doesn't always say which search found an article
            p["pillar"] = lookup.get(p["query"].lower(), "") or (news_pillar if p["platform"] == "News" else "")
    return score_outliers(posts, days)
