"""Run Apify actors and return their dataset items."""
import time
from typing import Any, Dict, List

import httpx

from linkedin_idea_generator.config import settings

ACTORS = {
    "linkedin_profile": "harvestapi/linkedin-profile-scraper",
    "linkedin_profile_posts": "harvestapi/linkedin-profile-posts",
    "linkedin_post_search": "harvestapi/linkedin-post-search",
    "x_search": "kaitoeasyapi/twitter-x-data-tweet-scraper-pay-per-result-cheapest",
    "reddit_search": "fatihtahta/reddit-scraper-search-fast",
    "google_news": "data_xplorer/google-news-scraper-fast",
}
API = "https://api.apify.com/v2"


class ApifyError(RuntimeError):
    pass


def start(key: str, run_input: Dict[str, Any], timeout_s: int = 600) -> Dict[str, Any]:
    """Start the actor and return its run (it stops itself after timeout_s)."""
    if not settings.apify_token:
        raise ApifyError("APIFY_TOKEN is not set in .env")
    r = httpx.post(f"{API}/acts/{ACTORS[key].replace('/', '~')}/runs", params={"token": settings.apify_token, "timeout": timeout_s},
                   json=run_input, timeout=90)
    if r.status_code >= 400:
        raise ApifyError(f"{ACTORS[key]} could not start ({r.status_code}): {r.text[:300]}")
    return r.json()["data"]


def check(run_id: str, wait_s: int = 0) -> Dict[str, Any]:
    """The run's current state, waiting up to wait_s seconds for it to finish."""
    return httpx.get(f"{API}/actor-runs/{run_id}", params={"token": settings.apify_token, "waitForFinish": wait_s},
                     timeout=wait_s + 60).json()["data"]


def finished(run: Dict[str, Any]) -> bool:
    return run["status"] not in ("READY", "RUNNING")


def abort(run_id: str) -> None:
    """Stop a run (it keeps what it scraped so far)."""
    httpx.post(f"{API}/actor-runs/{run_id}/abort", params={"token": settings.apify_token}, timeout=30)


def items(key: str, run: Dict[str, Any], max_items: int = 500, partial: bool = False) -> List[Dict[str, Any]]:
    """A finished run's dataset items. partial=True also reads a run that is still going or was aborted."""
    if not partial and run["status"] not in ("SUCCEEDED", "TIMED-OUT"):
        raise ApifyError(f"{ACTORS[key]} run {run['id']} ended with status {run['status']}")
    # A timed-out run still keeps what it scraped; use it.
    out = httpx.get(f"{API}/datasets/{run['defaultDatasetId']}/items", params={"token": settings.apify_token, "clean": "true", "limit": max_items},
                    timeout=90).json()
    return out if isinstance(out, list) else []


def run_actor(key: str, run_input: Dict[str, Any], timeout_s: int = 600, max_items: int = 500) -> List[Dict[str, Any]]:
    """Start the actor, wait for it to finish (up to timeout_s), return up to max_items dataset items."""
    run = start(key, run_input, timeout_s)
    deadline = time.time() + timeout_s + 60
    while not finished(run) and time.time() < deadline:
        run = check(run["id"], wait_s=60)
    return items(key, run, max_items)
