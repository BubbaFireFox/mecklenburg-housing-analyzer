"""Owner entity-type classification (handoff §3).

Classify each owner string as INDIVIDUAL vs ENTITY using keyword rules (LLC, INC, CORP,
TRUST, LP, HOA, BANK, HOLDINGS, PROPERTIES, ...). Keywords come from
config.entity_filter.entity_keywords so the rule set is auditable and tunable.

Default views filter to INDIVIDUAL, but entity_type is stored on EVERY owner so the filter
is reversible and inspectable (handoff §3: keep entities queryable).
"""

from __future__ import annotations

import re

from mecklenburg_housing.types import EntityType

# Split on anything that isn't a letter or digit so "SMITH-JONES LLC" -> tokens incl. "LLC",
# and punctuation like "L.L.C." collapses (see _normalize_for_match). Whole-token matching
# avoids "CORPORAL" matching "CORP".
_TOKEN_SPLIT = re.compile(r"[^A-Z0-9]+")


def _normalize_for_match(owner_string: str) -> str:
    """Uppercase and drop internal punctuation so 'L.L.C.' matches 'LLC'.

    We collapse '.' inside the string before tokenizing so period-separated abbreviations
    ("L.L.C", "P.A.") read as a single token. Everything else is left for the tokenizer.
    """
    return owner_string.upper().replace(".", "")


def classify_entity(owner_string: str, entity_keywords: list[str]) -> EntityType:
    """Return ENTITY if any keyword appears as a whole token/phrase, else INDIVIDUAL.

    Matching is case-insensitive and whole-token: single-word keywords ("LLC", "INC") match
    a token exactly; multi-word keywords ("CITY OF", "ESTATE OF") match as a contiguous phrase
    on the token sequence. This prevents "CORPORAL" from matching "CORP" while still catching
    "CITY OF CHARLOTTE".

    Multi-owner strings are split upstream in normalize.py, so this sees one owner at a time.
    An empty/blank string classifies as INDIVIDUAL (no keyword hit) — callers filter blanks.
    """
    normalized = _normalize_for_match(owner_string)
    tokens = [t for t in _TOKEN_SPLIT.split(normalized) if t]
    if not tokens:
        return EntityType.INDIVIDUAL

    token_set = set(tokens)
    for keyword in entity_keywords:
        kw_tokens = [t for t in _TOKEN_SPLIT.split(keyword.upper().replace(".", "")) if t]
        if not kw_tokens:
            continue
        if len(kw_tokens) == 1:
            if kw_tokens[0] in token_set:
                return EntityType.ENTITY
        elif _contains_subsequence(tokens, kw_tokens):
            return EntityType.ENTITY
    return EntityType.INDIVIDUAL


def _contains_subsequence(tokens: list[str], phrase: list[str]) -> bool:
    """True if `phrase` appears as a contiguous run inside `tokens`."""
    n, m = len(tokens), len(phrase)
    if m > n:
        return False
    return any(tokens[i : i + m] == phrase for i in range(n - m + 1))
