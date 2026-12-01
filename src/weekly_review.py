"""
Weekly review module.

Generates the "What Happened Last Week" section that appears at the top of
the Monday briefing. Reads the headlines archive for the past 7 days, asks
Claude to identify the 3 main threads, fetch the archive articles, run web
searches for the latest developments, and write a three-paragraph retrospective.

This module is only invoked on Mondays. If anything fails, the caller should
skip the weekly section and continue with the normal daily briefing.
"""

import logging
from datetime import datetime, timezone, timedelta

import anthropic

from src.claude_config import DEFAULT_MODEL, call_kwargs, response_text
import pandas as pd

logger = logging.getLogger(__name__)

ARCHIVE_FILE = "headlines_archive.xlsx"

# Topics included in the weekly review (researcher's focus areas).
# Only these three are scanned - other topics are excluded to keep the
# prompt small and within the API rate limit.
PRIORITY_TOPICS = ["Politics", "Foreign Affairs", "Defence/Security"]

# Maximum headlines kept per topic (most recent first). Capping the
# prompt size keeps the weekly request well under the API rate limit.
MAX_PER_TOPIC = 60


WEEKLY_PROMPT = """You are an expert news analyst covering Indonesia. Below are the headlines collected over the past week ({date_range}), grouped by topic, each with publication day and URL.

Your task: write a THREE-paragraph retrospective titled "What Happened Last Week" for the top of a Monday briefing.

Step 1 - From the headlines, identify the 3 most important threads of the week. Prefer threads that recurred across multiple days. If you cannot find 3 multi-day threads, select the 3 most consequential individual stories instead.

Step 2 - For each thread, fetch and read the most relevant archive article URLs listed below to understand the specific context of what was reported.

Step 3 - Then run a general web search on each thread to check for the latest developments, including anything that happened after the archived articles.

Step 4 - For each thread, in order of importance, produce two things: (a) a one-sentence takeaway, then (b) a paragraph of about 4-6 sentences telling the story of how the thread developed over the week. Be factual and descriptive; report what happened, not what it means. If you could only identify two substantive threads, write two threads rather than padding with a weak third.

Format each thread as a bold takeaway line followed by its paragraph, exactly like this:
<p class="thread-takeaway"><strong>One-sentence takeaway here.</strong></p>
<p>The detailed paragraph here, with its inline source hyperlinks as usual.</p>

The takeaway sentence must:
- be a SINGLE sentence, ideally under 25 words, that a reader can scan on its own to grasp what the thread is about.
- state the core development factually. Do not speculate on implications or what it means.
- contain NO hyperlinks. It is plain bold text inside the <p class="thread-takeaway"> tag. Every source link belongs in the detail paragraph beneath it, never in the takeaway.

CRITICAL OUTPUT RULE: Your final output must contain ONLY these thread blocks and nothing else. Each thread is exactly one bold takeaway line in <p class="thread-takeaway"><strong>...</strong></p> followed by one detail paragraph in <p>...</p>. Do NOT include any narration of your process, any preamble such as "I'll analyze..." or "Based on my research...", any step descriptions, or any heading. The very first characters of your final answer must be "<p class="thread-takeaway">". Anything you need to say about your process belongs in tool calls, never in the final text.

HYPERLINK RULES (these matter as much as the prose itself):
- Source your claims with inline hyperlinks: <a href="URL">anchor text</a>, anchors 3-7 words. These links are the core value of this section. A paragraph with no hyperlink is a failure, and most paragraphs should carry several.
- Hyperlink the key claim, name, statistic, or development to the article that reported it. This applies whether you quote OR paraphrase. You will mostly be paraphrasing (see LANGUAGE below), and paraphrasing must NEVER strip the link: wrap the paraphrased claim or its key noun phrase in the <a href> tag pointing to the source.
- Concretely, write: Golkar's <a href="URL">Sarmuji defended the appointment</a> as an effort to break patronage networks. NOT: Golkar's Sarmuji defended the appointment as an effort to break patronage networks (with no link).
- Every distinct story, named figure, statistic, and specific announcement must be linked to its source.
- Prefer the archive article URLs provided below; reputable URLs found via web search are also fine where the archive lacks a good source. If a thread came mainly from web search, link the most authoritative source you found.

LANGUAGE: The entire output must be in English. If a source spoke in Bahasa Indonesia, paraphrase the substance in English or translate the relevant phrase, and still hyperlink that paraphrased claim to its source per the rules above. Do NOT include verbatim Bahasa Indonesia sentences or quoted phrases in the paragraphs. Indonesian proper nouns and established terms of art (e.g. bebas aktif, Kartu Prakerja, hilirisasi, Pancasila) may remain in Indonesian where appropriate; the rule targets quoted speech and quoted document text, not these established terms.

Headlines for the week:
{headlines}

Produce the final output now. Start immediately with "<p class="thread-takeaway">" - no preamble, no narration. Remember: each thread is a bold one-sentence takeaway with NO links, then a detail paragraph that carries several inline source hyperlinks, and paraphrasing in English must not drop those links."""


def _load_week(archive_path: str, end_date: datetime):
    """Load archive, return the 7-day slice ending on end_date and the start date."""
    df = pd.read_excel(archive_path)
    df["Date_parsed"] = pd.to_datetime(df["Date"], format="%A, %d %B %Y", errors="coerce")

    # The archive dates are timezone-naive. end_date arrives timezone-aware
    # (Canberra time). Strip the tzinfo so pandas can compare them - we only
    # care about the calendar date, not the time or zone.
    if end_date.tzinfo is not None:
        end_date = end_date.replace(tzinfo=None)
    # Normalise to midnight so the whole end day is included
    end_date = end_date.replace(hour=23, minute=59, second=59, microsecond=0)

    start = end_date - timedelta(days=6)
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    mask = (df["Date_parsed"] >= start) & (df["Date_parsed"] <= end_date)
    return df[mask].copy(), start


def _build_headlines_block(week: pd.DataFrame) -> str:
    """
    Format the week's headlines for the prompt.

    Only the three priority topics are included. Each topic is capped at
    MAX_PER_TOPIC most-recent headlines to keep the prompt within the API
    rate limit. Topics with fewer headlines simply include all of them.
    """
    lines = []
    total_kept = 0
    for topic in PRIORITY_TOPICS:
        sub = week[week["Topic"] == topic].sort_values("Date_parsed")
        if len(sub) == 0:
            continue

        # Keep the most recent MAX_PER_TOPIC headlines for this topic
        full_count = len(sub)
        if full_count > MAX_PER_TOPIC:
            sub = sub.tail(MAX_PER_TOPIC)

        kept = len(sub)
        total_kept += kept
        note = f" (showing {kept} most recent of {full_count})" if full_count > kept else f" ({kept} headlines)"
        lines.append(f"\n=== {topic}{note} ===")

        for _, r in sub.iterrows():
            day = r["Date_parsed"].strftime("%a %d")
            headline = str(r["Headline"]).replace("\n", " ").strip()
            lines.append(f"[{day}] {headline} | {r['Link']}")

    logger.info(f"Weekly review: {total_kept} headlines included after per-topic cap")
    return "\n".join(lines)


def generate_weekly_review(api_key: str, end_date: datetime,
                           model: str = DEFAULT_MODEL) -> str:
    """
    Generate the three-paragraph weekly review.

    Returns the HTML string (two <p> paragraphs) on success, or an empty
    string on any failure - the caller then skips the weekly section.
    """
    try:
        week, start = _load_week(ARCHIVE_FILE, end_date)
    except Exception as e:
        logger.error(f"Weekly review: could not load archive: {e}")
        return ""

    if len(week) == 0:
        logger.warning("Weekly review: no headlines for the past week, skipping")
        return ""

    date_range = f"{start.strftime('%d %b')} - {end_date.strftime('%d %b %Y')}"
    headlines_block = _build_headlines_block(week)
    logger.info(f"Weekly review: {date_range}, {len(week)} headlines")

    try:
        client = anthropic.Anthropic(api_key=api_key)

        # Enable both web search and web fetch tools.
        # These are SERVER-SIDE tools - Anthropic runs them on their own
        # infrastructure and returns the results directly. We do not execute
        # anything ourselves. When many tool calls are needed, the API may
        # return stop_reason="pause_turn", meaning "not finished, call again
        # with the conversation so far to continue".
        tools = [
            {"type": "web_search_20250305", "name": "web_search", "max_uses": 8},
            # max_content_tokens caps how much of each fetched page enters
            # the context. Server-side web_fetch otherwise injects the full
            # page (article + nav + footer + related links), which then gets
            # re-read on every pause_turn iteration. 2000 tokens comfortably
            # holds a full 600-1000 word article, including the less
            # token-efficient Bahasa Indonesia sources and the page padding
            # that survives extraction, while trimming long features. Raise
            # to 2500 for zero clipping risk on the longest pieces.
            {"type": "web_fetch_20250910", "name": "web_fetch", "max_uses": 10,
             "max_content_tokens": 2000},
        ]

        # The initial prompt (instructions + a week of headlines) plus the
        # tool definitions are re-sent on every pause_turn iteration of the
        # loop below. Marking a cache_control breakpoint here caches that
        # static prefix (tools + this message) so each subsequent iteration
        # reads it back at ~10% of the input price instead of full price.
        # The 5-minute cache TTL easily covers a single run's iterations.
        messages = [{
            "role": "user",
            "content": [{
                "type": "text",
                "text": WEEKLY_PROMPT.format(headlines=headlines_block, date_range=date_range),
                "cache_control": {"type": "ephemeral"},
            }],
        }]

        # Loop while the API pauses for long-running server-side tools.
        # A generous cap prevents an infinite loop if something goes wrong.
        for _ in range(15):
            response = client.messages.create(
                model=model,
                max_tokens=10000,
                **call_kwargs(),
                tools=tools,
                messages=messages,
                # web_fetch is a beta feature and needs this header.
                # web_search is generally available and needs nothing.
                extra_headers={"anthropic-beta": "web-fetch-2025-09-10"},
            )

            # Log prefix-cache effectiveness so runs show it engaging.
            usage = getattr(response, "usage", None)
            if usage is not None:
                created = getattr(usage, "cache_creation_input_tokens", 0) or 0
                read = getattr(usage, "cache_read_input_tokens", 0) or 0
                if created or read:
                    logger.info(f"Weekly review cache: {read} read, {created} written (input tokens)")

            if response.stop_reason == "pause_turn":
                # Server is still working through tool calls. Append the
                # partial assistant turn and call again to continue.
                messages.append({"role": "assistant", "content": response.content})
                continue

            # Any other stop reason means generation finished.
            text = "".join(
                block.text for block in response.content
                if getattr(block, "type", None) == "text"
            )
            if not text.strip():
                logger.warning("Weekly review: empty text in final response, skipping")
                return ""

            # Safety net: strip any preamble/narration before the first
            # paragraph tag. During tool use Claude sometimes emits process
            # narration as text; the real roundup starts at the first <p,
            # which is now the takeaway line (<p class="thread-takeaway">).
            text = text.strip()
            p_start = text.find("<p")
            if p_start > 0:
                logger.info(f"Weekly review: stripped {p_start} chars of preamble before first <p")
                text = text[p_start:]
            # Also trim anything after the last closing </p>
            p_end = text.rfind("</p>")
            if p_end != -1:
                text = text[:p_end + 4]

            logger.info(f"Weekly review generated ({len(text)} chars)")
            return text.strip()

        logger.warning("Weekly review: tool loop did not converge, skipping")
        return ""

    except Exception as e:
        logger.error(f"Weekly review generation failed: {e}")
        return ""
