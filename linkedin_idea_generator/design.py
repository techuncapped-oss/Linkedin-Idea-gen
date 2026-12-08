"""
Branded LinkedIn visuals, drawn as HTML in the person's design system and rendered with Chrome.

  Graphic → a 1080x1350 PNG (rendered at 2x)
  GIF     → the same design building up step by step (elements marked data-step="1..N"), 810x1012

Claude designs the graphic from the idea's visual brief while looking at the person's own graphics
(brand/references), then looks at the render and fixes overflow or overlap. The footer (photo, name, website)
is added by the template so it is always right. Re-design passes the previous version and the feedback.
"""
import base64
import io
import json
import mimetypes
import os
import re
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlparse
from typing import Any, Callable, Dict, List, Optional, Tuple

from linkedin_idea_generator import brand, llm
from linkedin_idea_generator.config import ROOT

W, H = 1080, 1350
FONT = ROOT / "assets" / "fonts" / "SpaceGrotesk.ttf"

CSS = """
@font-face { font-family: "Brand"; src: url("__FONT__") format("truetype"); font-weight: 300 700; }
:root { --ink:__INK__; --cream:__CREAM__; --accent:__ACCENT__; --paper:__PAPER__; }
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { width: 1080px; height: 1350px; overflow: hidden; background: var(--ink); }
body { font-family: "Brand", "Space Grotesk", "Helvetica Neue", Arial, sans-serif; -webkit-font-smoothing: antialiased; }
.canvas { position: relative; width: 1080px; height: 1350px; overflow: hidden; display: flex; flex-direction: column; }
.canvas.dark { background: var(--ink); color: var(--cream); --fg: var(--cream); --muted: rgba(240,237,230,.62);
  --line: rgba(240,237,230,.24); --card: rgba(240,237,230,.06); --card-line: rgba(240,237,230,.16); --chip: #E9E5DC; --chip-ink: var(--ink); }
.canvas.light { background: var(--paper); color: var(--ink); --fg: var(--ink); --muted: rgba(17,17,16,.58);
  --line: rgba(17,17,16,.24); --card: var(--cream); --card-line: rgba(17,17,16,.10); --chip: #fff; --chip-ink: var(--ink); }
.content { position: relative; flex: 1; min-height: 0; padding: 70px 72px 26px; display: flex; flex-direction: column; gap: 34px; }
.headline { font-size: 100px; font-weight: 700; line-height: .98; letter-spacing: -0.035em; text-align: center; }
.headline em, .accent { font-style: normal; color: var(--accent); }
.subtitle { font-size: 30px; line-height: 1.3; color: var(--muted); text-align: center; margin-top: -10px; }
.stage { position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; justify-content: center; gap: 22px; }
.card { position: relative; background: var(--card); border: 1.5px solid var(--card-line); border-radius: 22px; padding: 24px 28px; }
.card.hot { background: linear-gradient(135deg, color-mix(in srgb, var(--accent) 34%, transparent), color-mix(in srgb, var(--accent) 6%, transparent));
  border-color: color-mix(in srgb, var(--accent) 55%, transparent); }
.light .card.hot { background: color-mix(in srgb, var(--accent) 14%, white); }
.card.solid { background: var(--chip); color: var(--chip-ink); border-color: transparent; }
.card.dashed { background: transparent; border: 2px dashed var(--line); }
.pill { display: inline-flex; align-items: center; gap: 8px; padding: 8px 18px; border-radius: 999px; font-size: 22px; font-weight: 500;
  line-height: 1.2; background: var(--chip); color: var(--chip-ink); border: 1.5px solid var(--card-line); white-space: nowrap; }
.pill.hot { background: var(--accent); color: #fff; border-color: transparent; }
.pill.ghost { background: transparent; color: var(--fg); border: 1.5px dashed var(--line); }
.pill.soft { background: color-mix(in srgb, var(--accent) 18%, transparent); color: var(--fg); border-color: color-mix(in srgb, var(--accent) 40%, transparent); }
.badge { width: 54px; height: 54px; border-radius: 50%; background: var(--accent); color: #fff; display: grid; place-items: center;
  font-weight: 700; font-size: 26px; flex: none; }
.badge.ghost { background: transparent; border: 2px solid var(--line); color: var(--fg); }
.label { font-size: 32px; font-weight: 600; line-height: 1.15; letter-spacing: -0.01em; }
.big { font-size: 44px; font-weight: 700; line-height: 1.05; letter-spacing: -0.02em; }
.small { font-size: 22px; line-height: 1.35; color: var(--muted); }
.tiny { font-size: 20px; line-height: 1.3; color: var(--muted); }
.row { display: flex; gap: 18px; align-items: center; } .wrap { flex-wrap: wrap; } .center { justify-content: center; text-align: center; }
.col { display: flex; flex-direction: column; gap: 14px; }
.grid-2 { display: grid; grid-template-columns: repeat(2, 1fr); gap: 18px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }
.grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; }
.connector { width: 0; height: 34px; border-left: 2.5px dashed var(--line); margin: 0 auto; }
.dash-v { border-left: 2.5px dashed var(--line); } .dash-h { border-top: 2.5px dashed var(--line); }
.dot { width: 14px; height: 14px; border-radius: 50%; background: var(--accent); flex: none; }
.glow { position: absolute; width: 700px; height: 700px; left: 50%; top: 50%; translate: -50% -50%; border-radius: 50%; pointer-events: none;
  background: radial-gradient(circle, color-mix(in srgb, var(--accent) 42%, transparent) 0%, color-mix(in srgb, var(--accent) 12%, transparent) 38%, transparent 68%); }
.ring { position: absolute; left: 50%; top: 50%; translate: -50% -50%; border-radius: 50%; border: 2px dashed color-mix(in srgb, var(--accent) 55%, transparent); }
.logo { width: 60px; height: 60px; border-radius: 16px; background: #fff; padding: 9px; object-fit: contain; flex: none;
  box-shadow: 0 0 0 1.5px var(--card-line); }
.logo-fallback { display: grid; place-items: center; font-weight: 700; font-size: 26px; color: var(--ink); }
.footer { height: 104px; flex: none; padding: 0 72px; display: flex; align-items: center; justify-content: space-between; gap: 32px;
  border-top: 1.5px solid var(--line); font-size: 23px; color: var(--muted); }
.footer .who { display: flex; align-items: center; gap: 14px; color: var(--fg); white-space: nowrap; flex: none; }
.footer .site { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.footer .avatar { width: 54px; height: 54px; border-radius: 50%; object-fit: cover; }
.footer b { font-weight: 700; } .footer .sep { color: var(--muted); margin: 0 6px; }
[data-step] { transition: none; }
/* motion helpers for GIFs (every duration divides 4s so loops are seamless) */
@keyframes lig-float { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-9px); } }
.float { animation: lig-float 4s ease-in-out infinite; animation-delay: calc(var(--d, 0) * -1s); }
@keyframes lig-breathe { 0%, 100% { opacity: .6; scale: 1; } 50% { opacity: 1; scale: 1.06; } }
.breathe { animation: lig-breathe 4s ease-in-out infinite; animation-delay: calc(var(--d, 0) * -1s); }
@keyframes lig-flow { to { stroke-dashoffset: -28; } }
svg .flow { stroke-dasharray: 6 8; animation: lig-flow 1s linear infinite; }
@keyframes lig-orbit { to { rotate: 360deg; } }
.orbit { animation: lig-orbit 4s linear infinite; }
.spark { fill: var(--accent); filter: drop-shadow(0 0 6px var(--accent)) drop-shadow(0 0 14px var(--accent)); }
"""

SCRIPT = """
document.querySelectorAll('img.logo[data-domain]').forEach(img => {
  const d = img.dataset.domain.replace(/^https?:\\/\\//, '').split('/')[0];
  img.onerror = () => { const s = document.createElement('div'); s.className = img.className + ' logo-fallback';
    s.textContent = (img.alt || d).trim().charAt(0).toUpperCase(); img.replaceWith(s); };
  img.src = 'https://www.google.com/s2/favicons?sz=128&domain=' + encodeURIComponent(d);
});
window.__seek = ms => {  // freeze every CSS and SVG animation at the same moment
  document.getAnimations().forEach(a => { a.pause(); a.currentTime = ms; });
  document.querySelectorAll('svg').forEach(s => { if (s.pauseAnimations) { s.pauseAnimations(); s.setCurrentTime(ms / 1000); } });
};
window.__steps = () => Math.max(0, ...[...document.querySelectorAll('[data-step]')].map(e => +e.dataset.step || 0));
window.__frame = (step, t) => document.querySelectorAll('[data-step]').forEach(e => {
  const s = +e.dataset.step || 0;
  const v = s < step ? 1 : s === step ? t : 0;
  e.style.opacity = v;
  if (e.dataset.slide === undefined)  // only slide elements that aren't already positioned with translate
    e.dataset.slide = !(e instanceof SVGElement) && getComputedStyle(e).translate === 'none' && getComputedStyle(e).position !== 'absolute' ? '1' : '0';
  if (e.dataset.slide === '1') e.style.translate = v >= 1 ? '' : `0 ${Math.round((1 - v) * 18)}px`;
});
window.__problems = () => {
  const out = [], canvas = {w: 1080, h: 1350};
  const stage = document.querySelector('.content'), foot = document.querySelector('.footer').getBoundingClientRect();
  if (stage.scrollHeight > stage.clientHeight + 2) out.push(`content is ${stage.scrollHeight - stage.clientHeight}px taller than the space above the footer`);
  document.querySelectorAll('.content *').forEach(e => {
    const r = e.getBoundingClientRect(); if (!r.width || !r.height || getComputedStyle(e).position === 'absolute' && e.matches('.glow,.ring')) return;
    const own = (e.innerText || '').trim(), txt = (own || e.getAttribute('alt') || e.className || e.tagName).toString().slice(0, 40);
    if (r.left < -1 || r.right > canvas.w + 1) out.push(`"${txt}" runs off the side of the canvas`);
    else if (r.bottom > foot.top + 1 && r.top < foot.bottom) out.push(`"${txt}" overlaps the footer`);
    if (own && e.children.length === 0 && e.scrollWidth > e.clientWidth + 2 && getComputedStyle(e).overflow !== 'visible') out.push(`"${txt}" text is cut off`);
    const fs = parseFloat(getComputedStyle(e).fontSize); if (own && e.children.length === 0 && fs < 19) out.push(`"${txt}" font is ${fs}px, below the 20px minimum`);
  });
  return [...new Set(out)].slice(0, 12);
};
"""

GUIDE = """CANVAS: 1080 x 1350 px (LinkedIn portrait). You write only what goes inside <main class="content"> (padding 70px top,
72px sides, flex column, 34px gap). The footer (photo, name, title, company, website) is added below it automatically;
the content area is 1246px tall including padding, about 1150px of usable height. Never draw your own footer, name or logo.

STRUCTURE: start with <h1 class="headline">...</h1> (accent words wrapped in <em>), optionally <p class="subtitle">,
then one <div class="stage">...</div> that holds the diagram and fills the remaining height.

READY-MADE CLASSES (use them; add a <style> block only for layout specifics, scoped to class names you invent):
.card (.hot pink gradient, .solid cream, .dashed outline) · .pill (.hot pink, .ghost dashed, .soft tinted) ·
.badge (pink numbered circle, .ghost outline) · .label 32px semibold · .big 44px bold · .small 22px muted · .tiny 20px muted ·
.accent pink text · .row .col .wrap .center · .grid-2/.grid-3/.grid-4 · .connector (vertical dashed line) ·
.dash-v/.dash-h · .dot · .glow (soft pink radial glow, position it with left/top) · .ring (dashed circle, set width/height) ·
<img class="logo" data-domain="clay.com" alt="Clay"> shows a company's logo tile (only for real tools named in the brief).
CSS variables: --ink --cream --accent --paper --fg --muted --line --card --card-line. Inline SVG is welcome for arrows,
curves, rings, charts and connectors (use the variables for colour).

DESIGN RULES
- It must look like the person's own graphics shown above: same look, density, type scale and polish.
- One idea per graphic, and the diagram does the explaining: steps with numbered badges and dashed connectors, layers as
  concentric rings, before/after or "most founders vs operators" columns, a grid of cards, a stack map, a matrix.
- Use exactly the words from the brief (you may shorten labels, never add claims, numbers or names that are not there).
- Minimum font size 20px. Labels short. Generous spacing. Nothing touches the canvas edge. Nothing busy.
- Dark theme: pink glow behind the key element. Light theme: pink tinted rings or cards. Pink is the only accent colour.
- No emojis, no stock imagery, no placeholder brackets."""

GIF_GUIDE = """THIS IS A GIF. The person's own GIFs keep the whole graphic on screen and add subtle, premium motion. Default to
that ("ambient"): the picture is complete in every frame, and a few things move in a seamless loop:
- glowing pulses travelling along connectors: in an inline SVG, <circle class="spark" r="6"><animateMotion dur="2s"
  repeatCount="indefinite" path="M..."/></circle> on the same path as a dashed connector (stagger with begin="-1s");
- marching dashes on SVG connector paths: class="flow";
- cards, pills or bubbles drifting a few pixels: class="float" with style="--d: 1.3" to offset each one;
- the key element's glow or badge breathing: class="breathe"; a light circling a ring: wrap it in class="orbit".
Keep motion to the connectors and two or three accents; text never moves out of place. Every animation duration must
divide loop_ms exactly (helpers use 1s, 2s and 4s), so the loop is seamless.
Only if the brief explicitly asks for a step-by-step build, set animation to "build" and mark the order with
data-step="1", "2", ... (3 to 8 steps; headline and subtitle unmarked)."""

DESIGN_SCHEMA = {
    "type": "object",
    "required": ["theme", "html", "footer_note", "alt_text", "animation", "loop_ms"],
    "properties": {
        "theme": {"type": "string", "enum": ["dark", "light"]},
        "html": {"type": "string", "description": "Everything inside <main class=\"content\">: optional <style>, the headline, subtitle and .stage."},
        "animation": {"type": "string", "enum": ["none", "ambient", "build"], "description": "none for a Graphic; ambient (default) or build for a GIF."},
        "loop_ms": {"type": "integer", "description": "GIF loop length: 4000 normally, 8000 for slow orbits. 0 for a Graphic."},
        "footer_note": {"type": "string", "description": "At most 3 words before the website on the right of the footer, e.g. 'Full article at'. Usually empty."},
        "alt_text": {"type": "string", "description": "One or two sentences describing the graphic for screen readers (LinkedIn alt text)."},
    },
}
QA_SCHEMA = {
    "type": "object",
    "required": ["verdict", "problems", "html"],
    "properties": {
        "verdict": {"type": "string", "enum": ["ship", "fix"]},
        "problems": {"type": "array", "items": {"type": "string"}, "description": "What is wrong (overlap, overflow, cut-off or cramped text, misspelling, off-brand, weak hierarchy). Empty if shipping."},
        "html": {"type": "string", "description": "The corrected content HTML when verdict is fix; empty string when shipping."},
    },
}


def _tokens_css(tok: Dict[str, Any]) -> str:
    c = tok["colors"]
    return (CSS.replace("__FONT__", FONT.as_uri()).replace("__INK__", c["ink"]).replace("__CREAM__", c["cream"])
            .replace("__ACCENT__", c["accent"]).replace("__PAPER__", c["paper"]))


def _footer(slug: str, tok: Dict[str, Any], note: str) -> str:
    av = brand.avatar(slug)
    first, _, last = tok["name"].partition(" ")
    who = (f'<img class="avatar" src="{av.as_uri()}" alt="">' if av else "") + f"<span><b>{first}</b> {last}"
    if tok.get("title") or tok.get("company"):
        who += f'<span class="sep">|</span>{tok.get("title", "")}{", " if tok.get("title") and tok.get("company") else ""}<span class="accent">{tok.get("company", "")}</span>'
    who += "</span>"
    note = note.strip() if len(note.strip()) <= 22 else ""  # room for one short lead-in like "Full article at"
    site = f'{note + " " if note else ""}<span class="accent">{tok["website"]}</span>' if tok.get("website") else ""
    return f'<footer class="footer"><div class="who">{who}</div><div class="site">{site}</div></footer>'


def page_html(slug: str, design: Dict[str, Any]) -> str:
    tok = brand.tokens(slug)
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{_tokens_css(tok)}</style></head><body>'
            f'<div class="canvas {design["theme"]}"><main class="content">{design["html"]}</main>{_footer(slug, tok, design.get("footer_note", ""))}</div>'
            f'<script>{SCRIPT}</script></body></html>')


# ---------- rendering ----------

# A hosted browser (e.g. Browserless) for servers without Chrome, such as Vercel: its CDP websocket URL with the token.
REMOTE_BROWSER = os.getenv("BROWSER_WS_ENDPOINT", "")


def _inline_files(html: str) -> str:
    """file:// links (font, photo) as data: URIs, since a hosted browser can't read this server's disk."""
    def data_uri(m: "re.Match") -> str:
        path = Path(unquote(urlparse(m.group(0)).path))
        if not path.exists():
            return m.group(0)
        mime = mimetypes.guess_type(path.name)[0] or ("font/ttf" if path.suffix == ".ttf" else "application/octet-stream")
        return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"
    return re.sub(r"file://[^\"')\s]+", data_uri, html)


class _CdpPage:
    """A page in the hosted browser, driven over the Chrome DevTools Protocol directly. (Playwright needs its own
    driver program, which Vercel's Python servers can't run.)"""

    def __init__(self, html: str, scale: float):
        import ssl
        import certifi
        from websockets.sync.client import connect
        tls = ssl.create_default_context(cafile=certifi.where()) if REMOTE_BROWSER.startswith("wss:") else None
        self.ws = connect(REMOTE_BROWSER, max_size=None, open_timeout=60, close_timeout=5, ssl=tls)
        self.n, self.session = 0, None
        self.target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        self.session = self.call("Target.attachToTarget", {"targetId": self.target, "flatten": True})["sessionId"]
        self.call("Emulation.setDeviceMetricsOverride", {"width": W, "height": H, "deviceScaleFactor": scale, "mobile": False})
        self.call("Page.enable")
        frame = self.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
        self.call("Page.setDocumentContent", {"frameId": frame, "html": html})

    def call(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 60) -> Dict[str, Any]:
        self.n += 1
        msg: Dict[str, Any] = {"id": self.n, "method": method, "params": params or {}}
        if self.session:
            msg["sessionId"] = self.session
        self.ws.send(json.dumps(msg))
        while True:
            reply = json.loads(self.ws.recv(timeout=timeout))
            if reply.get("id") == self.n:
                if "error" in reply:
                    raise RuntimeError(f"Browser: {method} failed: {reply['error'].get('message', reply['error'])}")
                return reply.get("result", {})

    def evaluate(self, expression: str) -> Any:
        out = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        if out.get("exceptionDetails"):
            raise RuntimeError(f"Browser: {expression} failed: {out['exceptionDetails'].get('text', '')}")
        return out.get("result", {}).get("value")

    def shot(self) -> bytes:
        out = self.call("Page.captureScreenshot", {"format": "png", "clip": {"x": 0, "y": 0, "width": W, "height": H, "scale": 1}})
        return base64.b64decode(out["data"])

    def close(self) -> None:
        try:
            self.session = None
            self.call("Target.closeTarget", {"targetId": self.target}, timeout=10)
        except Exception:
            pass
        self.ws.close()


class _PlaywrightPage:
    """A page in Chrome on this computer, through Playwright."""

    def __init__(self, html_path: Path, scale: float):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch(channel="chrome")
        except Exception:  # no Chrome installed: Playwright's own Chromium (python -m playwright install chromium)
            self.browser = self.pw.chromium.launch()
        self.page = self.browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=scale)
        self.page.goto(html_path.as_uri())

    def evaluate(self, expression: str) -> Any:
        return self.page.evaluate(expression)

    def shot(self) -> bytes:
        return self.page.screenshot(clip={"x": 0, "y": 0, "width": W, "height": H})

    def close(self) -> None:
        self.browser.close()
        self.pw.stop()


@contextmanager
def _page(html_path: Path, scale: float):
    """The design open in a browser (the hosted one if set), fonts and images loaded."""
    page = _CdpPage(_inline_files(html_path.read_text()), scale) if REMOTE_BROWSER else _PlaywrightPage(html_path, scale)
    try:
        page.evaluate("document.fonts.ready")
        # wait up to 8 seconds for images; a slow logo is not worth failing for
        page.evaluate("Promise.race([Promise.all([...document.images].map(i => i.complete ? 0 : new Promise(r => { i.onload = i.onerror = r; }))),"
                      " new Promise(r => setTimeout(r, 8000))])")
        yield page
    finally:
        page.close()


def render_png(html_path: Path, out: Path) -> List[str]:
    """Render the page to a PNG and return any layout problems found."""
    with _page(html_path, 2) as page:
        page.evaluate("window.__seek(0)")
        problems = page.evaluate("window.__problems()")
        out.write_bytes(page.shot())
    return problems


FRAME_MS = 70  # about 14 frames a second


def render_gif(html_path: Path, out: Path, mode: str = "ambient", loop_ms: int = 4000) -> int:
    """Render a looping GIF: "ambient" (the whole picture with its motion, one seamless loop) or "build" (elements
    marked data-step appear one after another). Returns the number of frames."""
    from PIL import Image
    frames: List[Tuple[bytes, int]] = []
    with _page(html_path, 0.75) as page:
        shot = page.shot
        steps = int(page.evaluate("window.__steps()")) if mode == "build" else 0
        if steps:
            page.evaluate("window.__seek(0)")
            page.evaluate("window.__frame(1, 0)")
            frames.append((shot(), 700))
            for s in range(1, steps + 1):
                for t in (0.35, 0.7):
                    page.evaluate(f"window.__frame({s}, {t})")
                    frames.append((shot(), 60))
                page.evaluate(f"window.__frame({s}, 1)")
                frames.append((shot(), 650 if s < steps else 3200))
        else:
            loop_ms = max(2000, min(int(loop_ms or 4000), 10000))
            n = max(1, round(loop_ms / FRAME_MS))
            for i in range(n):
                page.evaluate(f"window.__seek({i * loop_ms / n})")
                frames.append((shot(), FRAME_MS))
    images = [Image.open(io.BytesIO(png)).convert("RGB") for png, _ in frames]
    # one shared palette from a strip of several frames keeps colours steady (no flicker) and the file small
    sample = Image.new("RGB", (images[0].width, images[0].height * 3))
    for k, im in enumerate([images[0], images[len(images) // 2], images[-1]]):
        sample.paste(im, (0, k * images[0].height))
    palette = sample.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    quant = [im.quantize(palette=palette, dither=Image.Dither.NONE) for im in images]
    quant[0].save(out, save_all=True, append_images=quant[1:], duration=[d for _, d in frames], loop=0, optimize=False, disposal=1)
    return len(frames)


# ---------- designing ----------

def _b64(path: Path) -> Tuple[str, str]:
    return ("image/png", base64.b64encode(path.read_bytes()).decode())


def _brief_text(idea: Dict[str, str], fmt: str) -> str:
    gif = ("\n" + GIF_GUIDE) if fmt == "GIF" else "\nThis is a still Graphic: animation \"none\", loop_ms 0, no motion classes."
    return f"""THE POST THIS GRAPHIC GOES WITH
Title: {idea.get('title', '')}
Pillar: {idea.get('pillar', '')}
Visual brief (the on-image text; *asterisks* mark accent words):
{idea.get('visual_brief', '') or '(no brief: design the clearest diagram of the post below, with a short headline)'}

Caption (for context only, do not put it on the image):
{idea.get('post', '')[:2500]}
{gif}"""


def design(slug: str, idea: Dict[str, str], fmt: str, previous: Optional[Dict[str, Any]] = None, feedback: str = "",
           previous_png: Optional[Path] = None) -> Dict[str, Any]:
    tok = brand.tokens(slug)
    refs = brand.references(slug)
    notes = "\n".join(f"- {n}" for n in tok.get("style_notes", []))
    redo = ""
    images = list(refs)
    if previous:
        redo = f"""

RE-DESIGN. The team rejected the previous version (the last image above, its HTML below). Make a new design that
fixes what they asked for. {"Their feedback: " + feedback if feedback.strip() else "They left no notes: make a clearly different, stronger design (different layout and, if it helps, the other theme)."}
Previous HTML:
{previous.get('html', '')[:12000]}"""
        if previous_png and previous_png.exists():
            images.append(_b64(previous_png))
    prompt = f"""{"The first " + str(len(refs)) + " images are " + tok['name'] + "'s own LinkedIn graphics: match their look." if refs else ""}

BRAND
Colours: ink {tok['colors']['ink']}, cream {tok['colors']['cream']}, accent {tok['colors']['accent']}, paper {tok['colors']['paper']}. Font: {tok['font']}.
{notes}

{GUIDE}

{_brief_text(idea, fmt)}{redo}"""
    system = "You are a senior brand designer who builds LinkedIn infographics in HTML and CSS, pixel-perfect and on-brand."
    return llm.structured(system, prompt, DESIGN_SCHEMA, max_tokens=32000, effort="high", images=images or None)


def review(slug: str, idea: Dict[str, str], fmt: str, d: Dict[str, Any], png: Path, problems: List[str]) -> Dict[str, Any]:
    found = ("\nAutomatic checks found:\n" + "\n".join(f"- {p}" for p in problems)) if problems else ""
    prompt = f"""This is the render of a LinkedIn graphic you designed (1080x1350). Check it like an art director before it ships:
text cut off or overlapping, anything off the canvas or touching the footer, cramped spacing, misspellings, words that
differ from the brief, weak hierarchy, an empty or crowded area, anything off-brand. Ship it only if it is clean.{found}

{GUIDE}

{_brief_text(idea, fmt)}

Its HTML:
{d['html']}"""
    return llm.structured("You are a meticulous art director reviewing a rendered graphic.", prompt, QA_SCHEMA,
                          max_tokens=32000, effort="high", images=[_b64(png)])


def make_step(state: Dict[str, Any], log: Callable[[str], None] = print) -> Dict[str, Any]:
    """One stage of making a picture (design, render, review, fix, animate), so each can run in its own short request.
    state: slug, idea, fmt, folder, version, previous, feedback, previous_png, stage ("design" to start, "done" at the end).
    Saves v<N>.html/.png (and .gif) and v<N>.json; state["out"] has their file names when done."""
    slug, idea, fmt, folder, version = state["slug"], state["idea"], state["fmt"], Path(state["folder"]), state["version"]
    html_path, png = folder / f"v{version}.html", folder / f"v{version}.png"
    stage = state["stage"]
    if stage == "design":
        folder.mkdir(parents=True, exist_ok=True)
        prev_png = Path(state["previous_png"]) if state.get("previous_png") else None
        d = design(slug, idea, fmt, state.get("previous"), state.get("feedback", ""), prev_png)
        html_path.write_text(page_html(slug, d))
        return {**state, "design": d, "stage": "render"}
    if stage == "render":
        return {**state, "problems": render_png(html_path, png), "stage": "review"}
    if stage == "review":
        log("Checking the picture…")
        qa = review(slug, idea, fmt, state["design"], png, state.get("problems", []))
        if qa["verdict"] == "fix" and qa["html"].strip():
            d = {**state["design"], "html": qa["html"]}
            html_path.write_text(page_html(slug, d))
            return {**state, "design": d, "qa": qa["problems"], "stage": "rerender"}
        return {**state, "qa": qa["problems"], "stage": "gif" if fmt == "GIF" else "save"}
    if stage == "rerender":
        render_png(html_path, png)
        return {**state, "stage": "gif" if fmt == "GIF" else "save"}
    if stage == "gif":
        log("Animating it into a GIF…")
        d = state["design"]
        render_gif(html_path, folder / f"v{version}.gif", "build" if d.get("animation") == "build" else "ambient", d.get("loop_ms") or 4000)
        return {**state, "stage": "save"}
    if stage == "save":
        d = state["design"]
        (folder / f"v{version}.json").write_text(json.dumps({"design": d, "qa": state.get("qa", []), "format": fmt}, indent=2, ensure_ascii=False))
        out = {"html": html_path.name, "png": png.name, "gif": f"v{version}.gif" if fmt == "GIF" else None}
        return {**state, "out": out, "stage": "done"}
    raise ValueError(f"Unknown picture stage {stage}")


def make(slug: str, idea: Dict[str, str], fmt: str, folder: Path, version: int, log: Callable[[str], None] = print,
         previous: Optional[Dict[str, Any]] = None, feedback: str = "", previous_png: Optional[Path] = None) -> Dict[str, Any]:
    """Design, render, review once, and save v<N>.html/.png (and .gif). Returns paths and the design."""
    state = {"slug": slug, "idea": idea, "fmt": fmt, "folder": str(folder), "version": version, "previous": previous,
             "feedback": feedback, "previous_png": str(previous_png) if previous_png else "", "stage": "design"}
    while state["stage"] != "done":
        state = make_step(state, log)
    o = state["out"]
    return {"design": state["design"], "html": folder / o["html"], "png": folder / o["png"], "gif": folder / o["gif"] if o["gif"] else None,
            "qa": state.get("qa", [])}
