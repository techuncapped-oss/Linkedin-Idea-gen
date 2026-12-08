"""Settings from .env (see .env.example)."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
# Vercel's filesystem is read-only except /tmp (wiped between cold starts); DATA_DIR overrides either default.
DATA = Path(os.getenv("DATA_DIR") or ("/tmp/data" if os.getenv("VERCEL") else ROOT / "data"))
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    apify_token: str = field(default_factory=lambda: os.getenv("APIFY_TOKEN", ""))
    anthropic_key: str = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    assemblyai_key: str = field(default_factory=lambda: os.getenv("ASSEMBLYAI_API_KEY", ""))
    notion_token: str = field(default_factory=lambda: os.getenv("NOTION_TOKEN", ""))
    notion_parent_page_id: str = field(default_factory=lambda: os.getenv("NOTION_PARENT_PAGE_ID", ""))
    model: str = field(default_factory=lambda: os.getenv("CLAUDE_MODEL", "claude-opus-5-5"))
    # QUALITY=fast (default): low Claude effort and fewer, shorter scrapes, so a run takes minutes and less credit.
    # QUALITY=best: the full research and high effort.
    fast: bool = field(default_factory=lambda: os.getenv("QUALITY", "fast").strip().lower() != "best")


settings = Settings()
