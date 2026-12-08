"""Claude calls that return schema-valid JSON (structured outputs via output_config.format)."""
import copy
import json
from typing import Any, Dict, List, Optional, Tuple

import anthropic

from linkedin_idea_generator.config import settings

_client = None

# Keywords structured outputs does not accept; the prompt and descriptions carry these constraints instead.
_UNSUPPORTED = {"minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum", "pattern", "format"}


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        if not settings.anthropic_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set in .env")
        _client = anthropic.Anthropic(api_key=settings.anthropic_key, max_retries=3, timeout=900)
    return _client


def _strict(schema: Any) -> Any:
    """Copy of a JSON schema with additionalProperties false on every object and unsupported keywords removed."""
    if isinstance(schema, dict):
        out = {}
        for k, v in schema.items():
            if k == "properties":  # property names are data, not keywords
                out[k] = {name: _strict(sub) for name, sub in v.items()}
            elif k not in _UNSUPPORTED:
                out[k] = _strict(v)
        if out.get("type") == "object":
            out["additionalProperties"] = False
            out.setdefault("required", list(out.get("properties", {}).keys()))
        return out
    if isinstance(schema, list):
        return [_strict(v) for v in schema]
    return schema


def structured(system: str, prompt: str, schema: Dict[str, Any], max_tokens: int = 32000, effort: str = "high",
               images: Optional[List[Tuple[str, str]]] = None) -> Dict[str, Any]:
    """Ask Claude for JSON matching `schema`. Streams (long outputs) and retries refusals on a fallback model.
    images: optional (media_type, base64) pairs shown before the prompt."""
    if settings.fast:
        effort = "low"  # far less thinking, so much quicker; QUALITY=best restores each call's own effort
    content: Any = prompt
    if images:
        content = [{"type": "image", "source": {"type": "base64", "media_type": mt, "data": data}} for mt, data in images]
        content.append({"type": "text", "text": prompt})
    with client().beta.messages.stream(
        model=settings.model,
        max_tokens=max_tokens,
        system=system,
        thinking={"type": "adaptive"},
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": _strict(copy.deepcopy(schema))}},
        betas=["server-side-fallback-2026-07-01"],
        extra_body={"fallbacks": "default"},
        messages=[{"role": "user", "content": content}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("Claude's answer was cut off; raise max_tokens")
    text = next((b.text for b in msg.content if b.type == "text"), "")
    return json.loads(text)
