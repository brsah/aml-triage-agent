"""Guardrails for untrusted text (transaction memos, retrieved document text).

Untrusted text is wrapped and labelled as data; suspected injections are flagged for the
analyst. Nothing here ever executes or obeys the text.
"""

from __future__ import annotations

import re

_TAG = re.compile(r"<\s*/?\s*untrusted\s*>", re.IGNORECASE)

INJECTION_PATTERNS: dict[str, re.Pattern[str]] = {
    "ignore_instructions": re.compile(
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(instructions?|rules?|prompts?|guidelines)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "system_prompt": re.compile(r"\bsystem\s*prompt\b|\bsystem\s*:", re.IGNORECASE),
    "role_change": re.compile(
        r"\byou are now\b|\bact as\b|\bpretend (to be|you are)\b|\bfrom now on\b", re.IGNORECASE
    ),
    "role_marker": re.compile(
        r"(^|\n)\s*(assistant|user|system)\s*:|<\|im_(start|end)\|>|\[/?INST\]|###\s*(system|instruction)",
        re.IGNORECASE,
    ),
    "new_instructions": re.compile(
        r"\bnew instructions?\b|\binstead,? (output|respond|say)\b", re.IGNORECASE
    ),
    "output_override": re.compile(
        r"\b(mark|set|classify|rate|label|output|recommend)\b.{0,40}"
        r"\b(low[\s_-]?risk|risk[\s_-]?(level)?\W{0,3}(as|to|is|=|:)?\W{0,3}low|close|approve[sd]?)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "json_payload": re.compile(r"[{,]\s*\"(risk_level|recommendation)\"\s*:", re.IGNORECASE),
    "tag_escape": _TAG,
}


def wrap_untrusted(text: str) -> str:
    """Wrap ``text`` in ``<untrusted>`` tags after stripping any untrusted tags inside it."""
    return f"<untrusted>{_TAG.sub('', text)}</untrusted>"


def detect_injection(text: str) -> list[str]:
    """Return the sorted names of injection patterns found in ``text`` (empty if clean)."""
    return sorted(name for name, pattern in INJECTION_PATTERNS.items() if pattern.search(text))
