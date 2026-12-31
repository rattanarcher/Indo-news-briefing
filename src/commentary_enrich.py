"""
Commentary enrichment.

Problem this solves: the daily summary only sees headline + URL. A news
headline carries the event itself ("Bareskrim names 18 suspects..."), but
a commentary headline only names a topic ("The test of Prabowo's power
stability in 2027"). With nothing but the topic, the model could only write
"Kompas commentary examined X".

Steps (all best-effort; any failure leaves headlines untouched):
  1. One Claude call flags which of today's headlines are commentary
     (columns, op-eds, analysis, explainers, year-end reviews, outlooks).
  2. For up to MAX_PIECES flagged items, fetch the opening body
     paragraphs (about 1,300 characters). Non-Kompas URLs try plain requests first; Kompas (which
     blocks requests) and any request failures go through one shared
     Playwright session.
  3. Mark each flagged Headline with kind="commentary" and, if fetched,
     lede="<opening paragraphs>". headlines_to_text() passes both on.
"""

import json
import logging
import os
import re

import anthropic
import requests
from bs4 import BeautifulSoup

from src.claude_config import DEFAULT_MODEL, response_text
from src.scraper import HEADERS, REQUEST_TIMEOUT

logger = logging.getLogger(__name__)

MAX_PIECES = int(os.environ.get("COMMENTARY_MAX_PIECES", "15"))
# Sites that block or stall plain requests: go straight to the browser.
BROWSER_FIRST_HOSTS = ("kompas.com", "detik.com")
# Fetched in this order when the cap bites. Kompas first: its columns are
# the main reason this step exists, and it is scraped last, so without
# this it lost every slot to earlier sources.
PRIORITY_HOSTS = ("kompas.com",)
LEDE_REQUEST_TIMEOUT = 8
# Collect opening paragraphs until TARGET_CHARS is reached (or MAX_PARAGRAPHS).
# A fixed count of 3 is too little: Kompas columns use one-sentence
# paragraphs, so 3 paragraphs (~600 chars) is only the scene-setting and
# stops before the argument.
TARGET_CHARS = 1300
MAX_PARAGRAPHS = 8
LEDE_MAX_CHARS = 1800

CLASSIFY_PROMPT = """Below are today's headlines from Indonesian news outlets, numbered.

Identify the ones that are COMMENTARY rather than NEWS.

COMMENTARY = opinion columns, op-eds, editorials, analysis pieces, explainers, features that interpret rather than report, year-end reviews, retrospectives, and outlooks/predictions. Typical signs: the headline names a topic, theme or question instead of reporting an event; it is phrased as a question ("Akankah...?", "Mengapa...?", "Ke Mana Arah...?"); it is an essay-style title ("Republik dalam Cengkeraman Feodalisme Kekuasaan", "Papua dan Politik yang Kehilangan Hati"); or it frames a test, lesson, paradox, legacy, or the year ahead or behind ("Ujian...", "Menakar...", "Membaca...", "Kilas Balik...", "Tahun 2027...").

NEWS = a report of something that happened or was said: an arrest, a ruling, a statement, a meeting, a decision, a disaster, a figure released. A news headline quoting an analyst's reaction to an event ("Pengamat: ...") is still NEWS. A headline reporting that a named person asked, questioned or wondered something is NEWS even if it contains a question word ("Dino Patti Djalal Bertanya-tanya Mengapa ..."). An organisation announcing its own programme or results is NEWS (a press release), not commentary.

When unsure, choose NEWS.

Return ONLY a JSON array of the numbers of the commentary headlines, e.g. [3, 17, 42]. Return [] if there are none. No other text.

Headlines:
{headlines}"""


# ─── Step 1: classify ─────────────────────────────────────────────────

def _flatten(all_headlines: dict) -> list:
    return [h for hs in all_headlines.values() for h in hs]


def classify_commentary(flat: list, api_key: str, model: str = DEFAULT_MODEL) -> list[int]:
    """Return indices into `flat` that Claude judges to be commentary."""
    if not flat:
        return []
    listing = "\n".join(f"{i}. [{h.source}] {h.title}" for i, h in enumerate(flat))
    try:
        client = anthropic.Anthropic(api_key=api_key)
        resp = client.messages.create(
            model=model,
            max_tokens=1500,
            # Simple sorting job: lowest thinking, low effort.
            thinking={"type": "between_tools"},
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": CLASSIFY_PROMPT.format(headlines=listing)}],
        )
        raw = response_text(resp).strip()
        m = re.search(r"\[[\d,\s]*\]", raw)
        idx = json.loads(m.group(0)) if m else []
        return [i for i in idx if isinstance(i, int) and 0 <= i < len(flat)]
    except Exception as e:
        logger.warning(f"Commentary classification failed: {e}")
        return []


# ─── Step 2: extract opening paragraphs ──────────────────────────────

# Boilerplate paragraphs to skip (Indonesian outlets).
_SKIP_PARA = re.compile(
    r"^(baca juga|related news|read also|also read|baca selengkapnya|baca berita|simak|dengarkan|halaman\s*\d|"
    r"pilihan untukmu|ikuti|gabung|download|unduh|lihat juga|tonton|"
    r"artikel ini|scroll to|advertisement|iklan|copyright|©|kompas\.com\s*-?\s*$|"
    r"penulis\s*:|editor\s*:|sumber\s*:)",
    re.I,
)
# "JAKARTA, KOMPAS.com - " / "Jakarta (ANTARA) - " / "REPUBLIKA.CO.ID, JAKARTA -- "
_DATELINE = re.compile(
    r"^\s*(?:[A-Z][A-Za-z.'/-]+(?:\s[A-Z][A-Za-z.'/-]+){0,3}(?:,\s*|\s+(?=\()))?"
    r"(?:\(?[A-Za-z]+(?:\.[A-Za-z]+)*\)?)"
    r"(?:\s*,\s*[A-Z][A-Za-z .'-]{1,30})?\s*[-\u2013\u2014]{1,2}\s+"
)
_DATELINE_HINT = re.compile(r"KOMPAS\.com|ANTARA|REPUBLIKA|detik|CNN Indonesia|Media Indonesia|TEMPO", re.I)

# Most specific first; generic fallbacks last.
_BODY_SELECTORS = [
    ".read__content",          # Kompas.com articles and columns
    ".detail__body-text",      # Detik
    ".post-content",           # Antara English
    ".wrap__article-detail-content",  # Antara Indonesian
    ".article-content",
    ".detail-text",            # CNN Indonesia
    "article",
    "main",
]


def extract_opening(html: str, target: int = TARGET_CHARS, max_chars: int = LEDE_MAX_CHARS) -> str:
    """Opening body paragraphs (about `target` chars) as one string, or ''."""
    try:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "aside", "form",
                         "iframe", "figure", "figcaption", "noscript"]):
            tag.decompose()
        container = None
        for sel in _BODY_SELECTORS:
            container = soup.select_one(sel)
            if container and container.find("p"):
                break
            container = None
        if container is None:
            container = soup.body or soup

        paras = []
        for p in container.find_all("p"):
            t = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            if len(t) < 40 or _SKIP_PARA.match(t):
                continue
            # Skip leading author-bio lines ("Dosen Informatika FTI UII"):
            # real body paragraphs end in sentence punctuation.
            if not paras and not re.search(r'[.?!"\u201d]$', t):
                continue
            if not paras and _DATELINE_HINT.search(t[:60]):
                t = _DATELINE.sub("", t, count=1).strip()
            paras.append(t)
            if sum(len(x) for x in paras) >= target or len(paras) >= MAX_PARAGRAPHS:
                break
        text = " ".join(paras)
        if len(text) > max_chars:
            text = text[:max_chars].rsplit(" ", 1)[0] + "..."
        return text
    except Exception as e:
        logger.info(f"Opening extraction failed: {e}")
        return ""


def _fetch_requests(url: str) -> str:
    try:
        r = requests.get(url, headers=HEADERS, timeout=LEDE_REQUEST_TIMEOUT)
        r.raise_for_status()
        return extract_opening(r.text)
    except Exception as e:
        logger.info(f"Commentary fetch (requests) failed for {url}: {e}")
        return ""


def _fetch_browser(urls: list[str]) -> dict[str, str]:
    """Fetch several URLs in one Playwright session. Returns url -> opening."""
    out = {}
    if not urls:
        return out
    try:
        from src.scraper_browser import _launch_browser
    except ImportError as e:
        logger.warning(f"Playwright unavailable for commentary fetch: {e}")
        return out
    p = browser = context = None
    try:
        p, browser, context = _launch_browser()
        page = context.new_page()
        for url in urls:
            try:
                page.goto(url, timeout=30000, wait_until="domcontentloaded")
                page.wait_for_timeout(1500)
                out[url] = extract_opening(page.content())
            except Exception as e:
                logger.info(f"Commentary fetch (browser) failed for {url}: {e}")
                out[url] = ""
    except Exception as e:
        logger.warning(f"Commentary browser session failed: {e}")
    finally:
        for closer in (context, browser):
            try:
                if closer:
                    closer.close()
            except Exception:
                pass
        try:
            if p:
                p.stop()
        except Exception:
            pass
    return out


def fetch_openings(urls: list[str]) -> dict[str, str]:
    """url -> opening paragraphs ('' if unavailable)."""
    results = {}
    browser_queue = []
    for url in urls:
        if any(host in url for host in BROWSER_FIRST_HOSTS):
            browser_queue.append(url)
            continue
        text = _fetch_requests(url)
        if text:
            results[url] = text
        else:
            browser_queue.append(url)
    results.update(_fetch_browser(browser_queue))
    return results


# ─── Orchestration ────────────────────────────────────────────────────

def enrich_commentary(all_headlines: dict, api_key: str, model: str = DEFAULT_MODEL) -> int:
    """Mark commentary headlines in place and attach their openings.
    Returns the number of headlines marked as commentary."""
    try:
        flat = _flatten(all_headlines)
        idx = classify_commentary(flat, api_key, model=model)
        if not idx:
            logger.info("Commentary enrichment: no commentary pieces identified")
            return 0

        flagged = [flat[i] for i in idx]
        flagged.sort(key=lambda h: 0 if any(x in h.url for x in PRIORITY_HOSTS) else 1)
        for h in flagged:
            h.kind = "commentary"

        to_fetch = flagged[:MAX_PIECES]
        if len(flagged) > MAX_PIECES:
            logger.info(f"Commentary enrichment: {len(flagged)} flagged, fetching first {MAX_PIECES}")
        openings = fetch_openings([h.url for h in to_fetch])

        got = 0
        for h in to_fetch:
            h.lede = openings.get(h.url, "")
            got += bool(h.lede)
            # Logged so test runs show what the summariser actually received.
            logger.info(f"Commentary [{h.source}] {h.title[:80]} | "
                        f"{'lede: ' + h.lede[:160] if h.lede else 'NO TEXT (headline only)'}")
        logger.info(f"Commentary enrichment: {len(flagged)} flagged, "
                    f"{got}/{len(to_fetch)} openings fetched")
        return len(flagged)
    except Exception as e:
        logger.warning(f"Commentary enrichment failed, continuing without it: {e}")
        return 0
