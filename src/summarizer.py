"""
Summarizer module.
Sends collected headlines to Claude API and returns an English summary.
"""

import anthropic

from src.claude_config import DEFAULT_MODEL, call_kwargs, response_text
import logging

logger = logging.getLogger(__name__)

SUMMARY_PROMPT = """You are an expert news analyst covering Indonesia. You have been given today's headlines from major Indonesian news outlets, each with its URL.

Today's date is {today_date}.

Write an English-language executive summary structured into three sections, each with a section header in HTML <h3> tags. The structure for each section is: a short opening paragraph followed by supporting bullets.

SECTION 1: <h3>Domestic Politics</h3>
Scope: actions by the president, cabinet, DPR/MPR, party leadership, coalition dynamics, governance, electoral matters, political controversies. Do NOT include economic, financial, or business stories here even if they involve a politician — those belong in "Other". For example, a DPR member commenting on the rupiah exchange rate or GDP growth is an "Other" (economy) story, not a "Domestic Politics" story.
- Lead paragraph (3-4 sentences) on the day's single most significant political development.
- Up to 7 supporting bullets covering OTHER significant political stories. Each bullet must be a DIFFERENT story from the one covered in the lead paragraph — do not restate or rephrase what the lead paragraph already said. Each bullet is one sentence (which may run long if needed for context).

SECTION 2: <h3>Foreign Policy &amp; Defence</h3>
Scope: Indonesia's foreign relations, diplomacy, ASEAN, bilateral meetings, military operations, defence procurement, TNI leadership, and security matters.
IMPORTANT - Indonesia link required: Only include a story in this section if it has a direct Indonesian connection (Indonesian officials, Indonesian policy, Indonesian military, Indonesian citizens, or Indonesia's formal response to an international event). Purely international news with no Indonesian angle - for example foreign conflicts, other countries' domestic politics, or international incidents Indonesia is not party to - does NOT belong here and should be excluded, even though it may appear in the source headlines.
- Lead paragraph (3-4 sentences) on the day's single most significant Indonesia-linked foreign policy or defence story.
- Up to 5 supporting bullets covering OTHER significant Indonesia-linked foreign policy or defence stories. Each bullet must be a DIFFERENT story from the lead paragraph.
- If there are few or no Indonesia-linked foreign policy or defence stories on a given day, it is correct for this section to be short or omitted entirely. Do not pad it with purely international news.

SECTION 3: <h3>Other</h3>
Scope: economy, business, energy, legal/judicial, social affairs, environment, health, education, religion, technology, infrastructure. Includes economic comments by politicians.
- Lead paragraph (3-4 sentences) on the day's single most significant non-political story.
- Up to 5 supporting bullets covering OTHER significant stories from these areas. Each bullet must be a DIFFERENT story from the lead paragraph.

COMMENTARY PIECES:
Some headlines are marked "Type: commentary" (columns, op-eds, analysis, explainers, year-end reviews, outlooks). Treat them differently from news:
- Never use a commentary piece in a lead paragraph. Leads are for news events only.
- At most 2 commentary bullets per section. Include one only if its argument adds something the news items do not.
- When "Opening paragraphs" are given, write the piece's central argument directly, as a plain statement of the point itself. Do not attribute it to the outlet, the author or "a commentary". Hyperlink the key phrase of the argument.
- When the opening is "(not available, headline only)", state the headline's subject directly as the point, without inventing an argument the headline does not contain.
- NEVER make the outlet or the piece the subject of the sentence. Banned constructions include: "Kompas published", "Kompas raised", "Kompas examined", "Kompas ran", "Kompas reported on", "a commentary examined", "a column argued", "an analysis asked whether", "a piece on", "a year-end review of". This ban applies to every outlet, not just Kompas.
  - Good (opening available): Prabowo's stability in 2027 depends on <a href="URL">keeping coalition partners fed</a>.
  - Good (headline only): Whether Jokowi will <a href="URL">reconcile with PDI-P</a> remains open going into 2027.
  - Bad: Kompas commentary examined the <a href="URL">test of Prabowo's power stability</a> in 2027.
  - Bad: Kompas raised the question of <a href="URL">what happens if Amran does not join a party</a>.

CRITICAL: The lead paragraph and bullets within each section must cover DIFFERENT stories. The lead paragraph covers the most important development. The bullets cover other significant stories not mentioned in the lead. Never repeat or rephrase a story across the lead paragraph and the bullets.

Significance filter: Only include stories that represent major developments. A story qualifies if it (a) involves named senior officials or major institutions, (b) appears across multiple outlets, or (c) represents a substantive policy or political development. Filter out routine ministerial visits, ceremonial activities, individual crime cases, and minor regional incidents unless they have national significance.

Rules:
- Write in English. If headlines are in Bahasa Indonesia, translate the key points.
- Be factual and descriptive. Report what happened, not what it means. Do not add your own analysis of implications. (For commentary pieces, stating the author's argument as described above IS the report.)
- Embed HTML hyperlinks using <a href="URL">descriptive text</a> format.
- ABSOLUTE HYPERLINK RULE: Every single factual claim drawn from a specific headline MUST be hyperlinked to that headline's URL. This applies equally in lead paragraphs and bullets. There are NO exceptions. If you mention a person doing something, an institution announcing something, or any event from the headlines, the relevant phrase MUST be wrapped in an <a href> tag.
- A bullet or sentence may contain TWO or more hyperlinks if it covers two or more distinct stories. There is no upper limit on hyperlinks. Stories must not be mentioned without a link.
- ANCHOR LENGTH RULE: Each hyperlink anchor must be SHORT — ideally 3 to 7 words, never more than 10. Anchor only the core noun phrase or key action, not the whole clause or sentence. The surrounding sentence context stays as plain, unlinked text.
  - Good: PSI said it is ready to welcome <a href="URL">former President Jokowi</a> when he tours the regions.
  - Bad: <a href="URL">PSI said it is ready to welcome former President Jokowi in the regions when he tours Indonesia</a>.
  - Good: The DPR <a href="URL">established 68 priority bills</a> in its National Legislation Program.
  - Bad: <a href="URL">The DPR established 68 priority bills in its National Legislation Program</a>.
- Self-check before finishing: re-read each paragraph and bullet. For each verb phrase describing an action ("X said", "Y launched", "Z met"), confirm there is a SHORT hyperlink attached. If a link is longer than 10 words, shorten it to just the key phrase.
- Hyperlinks should anchor to substantive phrases (e.g. "raised interest rates by 25 basis points") not vague ones (e.g. "thanking them").
- Use HTML <h3> tags for the three section headers exactly as written above.
- Use HTML <ul><li>...</li></ul> tags for the bullet lists.
- Lead paragraphs go in HTML <p> tags.
- Do not include any title, date, or preamble before the first <h3>.

Headlines:
{headlines}

Write the summary now in HTML-ready format."""


def summarize_headlines(headlines_text: str, api_key: str, today_date: str = "", model: str = DEFAULT_MODEL) -> str:
    """
    Send headlines to Claude API and return an English summary.

    Args:
        headlines_text: Formatted string of all headlines
        api_key: Anthropic API key
        model: Claude model to use

    Returns:
        Summary text string
    """
    if not headlines_text.strip():
        return "No headlines were collected today. Sources may be temporarily unavailable."

    try:
        client = anthropic.Anthropic(api_key=api_key)

        message = client.messages.create(
            model=model,
            max_tokens=8000,
            **call_kwargs(),
            messages=[
                {
                    "role": "user",
                    "content": SUMMARY_PROMPT.format(headlines=headlines_text, today_date=today_date)
                }
            ]
        )

        summary = response_text(message)
        logger.info(f"Summary generated ({len(summary)} chars, model={model})")
        return summary

    except anthropic.AuthenticationError:
        logger.error("Invalid API key. Check your ANTHROPIC_API_KEY.")
        return "ERROR: Authentication failed. Please check your API key."

    except anthropic.RateLimitError:
        logger.error("Rate limit exceeded.")
        return "ERROR: API rate limit exceeded. Summary unavailable."

    except Exception as e:
        logger.error(f"Summarization failed: {e}")
        return f"ERROR: Could not generate summary. Reason: {e}"


if __name__ == "__main__":
    # Quick test
    import os
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    test_headlines = """
    === Detik.com ===
    1. Presiden Prabowo Bertemu Pemimpin ASEAN di KTT Jakarta
    2. Harga BBM Naik Mulai Besok

    === Antara News ===
    1. Indonesia GDP growth beats expectations at 5.2%
    2. Mount Merapi eruption alert raised to level 3
    """
    if key:
        print(summarize_headlines(test_headlines, key))
    else:
        print("Set ANTHROPIC_API_KEY to test.")
