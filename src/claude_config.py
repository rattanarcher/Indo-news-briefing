"""
Single place for Claude model settings shared by every API call.

Why this exists: claude-sonnet-4-5 was retired on 2026-11-30 and the
default was hard-coded in six places, so the whole pipeline 404'd at
once. Change the model here (or via the CLAUDE_MODEL env var) and every
module picks it up.

Sonnet 5.5 behaviour that matters for this pipeline:
  - Adaptive thinking is ON by default. Thinking tokens count against
    max_tokens and a response can start with a `thinking` block, so
    `content[0].text` is no longer safe. Use `response_text()` below.
  - {"type": "disabled"} returns a 400 on Sonnet 5.5. The lowest setting
    is {"type": "between_tools"}, valid at low/medium/high effort.
  - temperature / top_p / top_k are rejected. Do not add them.
  - New tokenizer: the same text is ~30% more tokens than on Sonnet 4.5,
    so max_tokens values in the callers were raised accordingly.
"""

import os

DEFAULT_MODEL = "claude-sonnet-5-5"

# low | medium | high. (xhigh/max are not compatible with between_tools.)
EFFORT = os.environ.get("BRIEFING_CLAUDE_EFFORT", "high")


def model_name() -> str:
    """Model from the environment, falling back to DEFAULT_MODEL.
    An empty CLAUDE_MODEL secret/variable is treated as unset."""
    return os.environ.get("CLAUDE_MODEL", "").strip() or DEFAULT_MODEL


def call_kwargs() -> dict:
    """Extra keyword arguments for every messages.create call."""
    return {
        "thinking": {"type": "between_tools"},
        "output_config": {"effort": EFFORT},
    }


def response_text(response) -> str:
    """Concatenate text blocks only, skipping thinking/tool blocks."""
    return "".join(
        b.text for b in response.content
        if getattr(b, "type", None) == "text"
    )
