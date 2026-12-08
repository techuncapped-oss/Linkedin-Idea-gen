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


def run_actor(key: str, run_input: Dict[str, Any], timeout_s: int = 600, max_items: int = 500) -> List[Dict[str, Any]]:
    """Start the actor, wait for it to finish (up to timeout_s), return up to max_items dataset items."""
    if not settings.apify_token:
        raise ApifyError("APIFY_TOKEN is not set in .env")
    actor = ACTORS[key].replace("/", "~")
    params = {"token": settings.apify_token}
    with httpx.Client(timeout=90) as http:
        r = http.post(f"{API}/acts/{actor}/runs", params={**params, "timeout": timeout_s}, json=run_input)
        if r.status_code >= 400:
            raise ApifyError(f"{ACTORS[key]} could not start ({r.status_code}): {r.text[:300]}")
        run = r.json()["data"]
        deadline = time.time() + timeout_s + 60
        while run["status"] in ("READY", "RUNNING") and time.time() < deadline:
            run = http.get(f"{API}/actor-runs/{run['id']}", params={**params, "waitForFinish": 60}).json()["data"]
        if run["status"] not in ("SUCCEEDED", "TIMED-OUT"):
            raise ApifyError(f"{ACTORS[key]} run {run['id']} ended with status {run['status']}")
        # A timed-out run still keeps what it scraped; use it.
        items = http.get(f"{API}/datasets/{run['defaultDatasetId']}/items", params={**params, "clean": "true", "limit": max_items}).json()
    return items if isinstance(items, list) else []
