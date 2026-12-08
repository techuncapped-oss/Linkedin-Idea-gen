"""
Collect recent posts and news in a niche, per content pillar, from LinkedIn, X, Reddit and Google News (via Apify),
and flag the outliers. X, Reddit and the news are only read for ideas; nothing is posted there.

Every post is normalised to one shape (see _post) and tagged with the pillar whose search found it. Outlier score =
the post's engagement divided by the median engagement of posts from the same platform and search, so "8.0" means
eight times the typical post for that topic. News articles have no engagement; they are kept newest first.
"""
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from linkedin_idea_generator import apify
from linkedin_idea_generator.apify import ApifyError, run_actor
from linkedin_idea_generator.config import settings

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


# ---------- the scrapes ----------
# Each search is one Apify run, described by a "call" (so a run can be started now and read later) and turned into
# posts by parse().

def _call(group: str, key: str, run_input: Dict[str, Any], kind: str, label: str = "", timeout_s: int = 600, optional: bool = False) -> Dict[str, Any]:
    if settings.fast:
        timeout_s = min(timeout_s, 150)  # a run that times out still keeps what it scraped
    return {"group": group, "key": key, "input": run_input, "kind": kind, "label": label, "timeout_s": timeout_s, "optional": optional}


def linkedin_call(queries: List[str], per_query: int = 10, days: int = 7) -> Dict[str, Any]:
    limit = "24h" if days <= 1 else "week" if days <= 7 else "month"
    return _call("LinkedIn", "linkedin_post_search", {"searchQueries": queries, "maxPosts": per_query, "postedLimit": limit, "sortBy": "relevance"}, "linkedin")


def _linkedin_posts(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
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


def _x_date(s: str) -> Optional[str]:
    try:
        return datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y").astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


def _x_since(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d_00:00:00_UTC")


def _x_call(group: str, content: str, label: str, per_query: int, since: str, min_likes: int) -> Dict[str, Any]:
    return _call(group, "x_search", {"twitterContent": content, "queryType": "Top", "lang": "en", "maxItems": per_query,
                                     "min_faves": min_likes, "since": since, "until": "", "from": ""}, "x", label, timeout_s=240)


def _x_posts(items: List[Dict[str, Any]], label: str) -> List[Dict[str, Any]]:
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


def x_calls(queries: List[str], per_query: int = 20, days: int = 7, min_likes: int = 20) -> List[Dict[str, Any]]:
    since = _x_since(days)
    return [_x_call("X", q, q, per_query, since, min_likes) for q in queries]


def x_account_calls(handles: List[str], days: int = 7, per_batch: int = 30, min_likes: int = 20) -> List[Dict[str, Any]]:
    """Recent original posts from accounts that break news first (searched in batches of 8 handles)."""
    since = _x_since(days)
    handles = [h.lstrip("@").strip() for h in handles if h.strip()]
    return [_x_call("X tracked accounts", "(" + " OR ".join(f"from:{h}" for h in handles[i:i + 8]) + ") -filter:replies",
                    "tracked accounts", per_batch, since, min_likes) for i in range(0, len(handles), 8)]


# ---------- Google News ----------

def news_call(queries: List[str], days: int = 7, per_query: int = 8) -> Dict[str, Any]:
    timeframe = "1d" if days <= 1 else "7d" if days <= 7 else "30d"
    return _call("Google News", "google_news", {"keywords": queries, "maxArticles": per_query, "timeframe": timeframe, "region_language": "US:en",
                                                "decodeUrls": True, "extractDescriptions": False, "extractImages": False}, "news", timeout_s=300)


def _news_posts(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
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


def reddit_calls(subreddits: List[str], per_sub: int = 15, days: int = 7) -> List[Dict[str, Any]]:
    """Top posts of the period in each niche subreddit. One subreddit failing shouldn't sink the run (optional)."""
    timeframe = "day" if days <= 1 else "week" if days <= 7 else "month"
    return [_call("Reddit", "reddit_search", {"subredditName": sub.removeprefix("r/"), "subredditSort": "top", "subredditTimeframe": timeframe,
                                              "maxPosts": per_sub, "scrapeComments": False, "includeNsfw": False},
                  "reddit", sub.removeprefix("r/"), timeout_s=240, optional=True) for sub in subreddits]


def _reddit_posts(items: List[Dict[str, Any]], name: str) -> List[Dict[str, Any]]:
    """Only posts from the subreddit asked for are kept."""
    out = []
    for it in items:
        if it.get("kind") not in (None, "post") or it.get("over_18") or it.get("pinned"):
            continue
        if str(it.get("subreddit") or "").lower() != name.lower():
            continue  # the scraper occasionally returns posts from elsewhere
        media = "video" if it.get("is_video") else "image" if it.get("post_hint") == "image" or it.get("is_gallery") else "text"
        out.append(_post(
            "Reddit", str(it.get("id")), it.get("url") or it.get("permalink") or "", it.get("author") or "", it.get("subreddit") or "",
            it.get("subreddit_subscribers"), it.get("body") or "", it.get("title") or "", it.get("created_utc"),
            _int(it.get("score")), _int(it.get("num_comments")), 0, None, f"r/{it.get('subreddit') or name}", media,
        ))
    return out


def parse(call: Dict[str, Any], items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Turn one scrape's dataset items into posts."""
    kind = call["kind"]
    if kind == "linkedin":
        return _linkedin_posts(items)
    if kind == "x":
        return _x_posts(items, call["label"])
    if kind == "reddit":
        return _reddit_posts(items, call["label"])
    return _news_posts(items)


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


def plan(niche: Dict[str, Any], days: int = 7, only: Optional[set] = None) -> Dict[str, Any]:
    """Every scrape for the pillars' sources (only the pillars in `only`, when given), plus what finish() needs to tag
    each post with the pillar whose search found it."""
    srcs = [s for s in sources(niche) if not only or not s["pillar"] or s["pillar"] in only]
    fast = settings.fast  # fewer searches: quicker and cheaper
    li = _first_seen(srcs, "linkedin_queries", 6 if fast else 12)  # LinkedIn search is the costly scraper
    xq = _first_seen(srcs, "x_queries", 3 if fast else 5)
    subs = _first_seen(srcs, "subreddits", 3 if fast else 6)
    nq = _first_seen(srcs, "news_queries", 3 if fast else 5)
    handles = [h for s in srcs for h in s.get("x_accounts", [])][:8 if fast else 24]
    calls = [linkedin_call(list(li), days=days)] + x_calls(list(xq), days=days) + x_account_calls(handles, days=days) + reddit_calls(list(subs), days=days)
    if nq:
        calls.append(news_call(list(nq), days=days))
    lookup = {**{q.lower(): p for q, p in li.items()}, **{q.lower(): p for q, p in xq.items()},
              **{f"r/{s.removeprefix('r/')}".lower(): p for s, p in subs.items()}, **{q.lower(): p for q, p in nq.items()}}
    return {"calls": calls, "lookup": lookup, "days": days,
            "tracked_pillar": next((s["pillar"] for s in srcs if s.get("x_accounts")), ""),
            "news_pillar": next((s["pillar"] for s in srcs if s.get("news_queries")), "")}


def finish(plan_: Dict[str, Any], results: List[Any], log: Callable[[str], None] = print) -> List[Dict[str, Any]]:
    """results[i] is the posts from plan_["calls"][i], or the ApifyError it raised. Returns every post, scored, best
    outliers first, news last."""
    posts: List[Dict[str, Any]] = []
    groups: Dict[str, List[Any]] = {}
    for call, res in zip(plan_["calls"], results):
        groups.setdefault(call["group"], []).append((call, res))
    for name, got in groups.items():
        ok = [res for call, res in got if not isinstance(res, Exception)]
        errors = [res for call, res in got if isinstance(res, Exception) and not call["optional"]]
        if not ok and errors:
            log(f"  {name}: skipped ({errors[0]})")
            continue
        n = sum(len(r) for r in ok)
        log(f"  {name}: {n} {'articles' if name == 'Google News' else 'posts'}")
        for r in ok:
            posts += r
    lookup = plan_["lookup"]
    for p in posts:
        if p["query"] == "tracked accounts":
            p["pillar"] = plan_["tracked_pillar"]
        else:  # the news scraper doesn't always say which search found an article
            p["pillar"] = lookup.get(p["query"].lower(), "") or (plan_["news_pillar"] if p["platform"] == "News" else "")
    return score_outliers(posts, plan_["days"])


MAX_RUNNING = 5  # Apify's free plan runs at most 5 scrapes at once


def collect_until(plan_: Dict[str, Any], deadline: float, log: Callable[[str], None] = print) -> List[Dict[str, Any]]:
    """Start every scrape at once and take what they found by the deadline; scrapes still going then are stopped
    and their posts so far are used."""
    calls = plan_["calls"]
    results: List[Any] = [None] * len(calls)
    runs: Dict[int, Dict[str, Any]] = {}
    pending = list(range(len(calls)))

    def start(i: int) -> None:
        try:
            runs[i] = apify.start(calls[i]["key"], calls[i]["input"], calls[i]["timeout_s"])
        except ApifyError as e:
            if "concurrent" in str(e):
                pending.append(i)  # Apify's limit on runs at once: start it when one finishes
            else:
                results[i] = e

    def start_more() -> None:
        free = MAX_RUNNING - sum(1 for i in runs if results[i] is None)
        batch, pending[:] = pending[:max(0, free)], pending[max(0, free):]
        with ThreadPoolExecutor(max_workers=MAX_RUNNING) as pool:
            list(pool.map(start, batch))

    start_more()

    def read(i: int, partial: bool) -> None:
        try:
            results[i] = parse(calls[i], apify.items(calls[i]["key"], runs[i], partial=partial))
        except Exception as e:  # one scrape failing shouldn't sink the run
            results[i] = ApifyError(str(e))

    while True:
        waiting = [i for i in runs if results[i] is None]
        for i in waiting:
            try:
                runs[i] = apify.check(runs[i]["id"])
            except Exception:
                continue  # Apify unreachable for a moment: ask again
            if apify.finished(runs[i]):
                read(i, partial=False)
        if pending:
            start_more()
        waiting = [i for i in runs if results[i] is None]
        if not waiting and not pending:
            break
        if time.time() >= deadline:
            for i in pending:
                results[i] = ApifyError("not started in time")
            log(f"  {len(waiting)} slow search(es) stopped early to keep this quick")
            for i in waiting:
                try:
                    apify.abort(runs[i]["id"])
                except Exception:
                    pass
                read(i, partial=True)
            break
        time.sleep(3)
    return finish(plan_, results, log)


def collect(niche: Dict[str, Any], days: int = 7, log: Callable[[str], None] = print, only: Optional[set] = None) -> List[Dict[str, Any]]:
    """Run every scrape (five at a time) and return the scored posts."""
    p = plan(niche, days, only)

    def run(call: Dict[str, Any]) -> Any:
        try:
            return parse(call, run_actor(call["key"], call["input"], timeout_s=call["timeout_s"]))
        except ApifyError as e:
            return e

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(run, p["calls"]))
    return finish(p, results, log)
