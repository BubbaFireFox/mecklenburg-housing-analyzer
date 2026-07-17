"""Owner identity normalization + fingerprinting (handoff §3, steps 1 & 2).

v1 ships:
  1. Normalize name: uppercase, strip punctuation, collapse whitespace, normalize suffixes
     (JR/SR/III), split multi-owner strings ("SMITH JOHN & JANE") into individuals, sort
     tokens so "SMITH JOHN" == "JOHN SMITH".
  2. Fingerprint = normalized name + normalized mailing address. Same fingerprint across
     parcels => same owner (high precision).

Step 3 (fuzzy near-duplicate matching) is an EXTENSION gated behind config.identity.fuzzy_match
(off by default). See fuzzy_match() stub.

Mecklenburg CAMA owner strings are SURNAME-FIRST single strings, e.g. "MU JOSHUA",
"PATEL ANUPKUMAR". Token-sorting the name makes ordering irrelevant so a surname-first record
and a first-name-first mailing variant fingerprint the same.

Known precision/recall tradeoffs (documented in README, handoff §3 caveats):
  - Two different "JOHN SMITH" at different addresses stay separate (good).
  - Same name + same address that are actually different people: rare, accepted.
  - A mailing-address change over time can split one true owner into two fingerprints.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from mecklenburg_housing.config import IdentityConfig
from mecklenburg_housing.types import EntityType, OwnerFingerprint

# Keep letters, digits, spaces, and '&' (owner-string join) — drop other punctuation.
_PUNCT = re.compile(r"[^A-Z0-9&\s]+")
_WS = re.compile(r"\s+")

# Common USPS street-suffix abbreviations, normalized to a canonical short form so
# "123 MAIN STREET" and "123 MAIN ST" fingerprint identically.
_STREET_ABBR: dict[str, str] = {
    "STREET": "ST",
    "AVENUE": "AVE",
    "DRIVE": "DR",
    "ROAD": "RD",
    "LANE": "LN",
    "COURT": "CT",
    "PLACE": "PL",
    "BOULEVARD": "BLVD",
    "CIRCLE": "CIR",
    "TERRACE": "TER",
    "PARKWAY": "PKWY",
    "HIGHWAY": "HWY",
    "TRAIL": "TRL",
    "NORTH": "N",
    "SOUTH": "S",
    "EAST": "E",
    "WEST": "W",
}


def _clean_tokens(raw: str) -> list[str]:
    """Uppercase, strip punctuation, collapse whitespace -> token list."""
    upper = raw.upper()
    stripped = _PUNCT.sub(" ", upper)
    collapsed = _WS.sub(" ", stripped).strip()
    return collapsed.split(" ") if collapsed else []


def split_multi_owner(raw: str) -> list[str]:
    """Split a multi-owner string into individual owner strings.

    Handles the '&' / ' AND ' join used in county owner strings. When the right-hand side has
    only a given name (no surname of its own), the left-hand surname carries forward:

        "SMITH JOHN & JANE"     -> ["SMITH JOHN", "SMITH JANE"]
        "SMITH JOHN & DOE JANE" -> ["SMITH JOHN", "DOE JANE"]
        "MU JOSHUA"             -> ["MU JOSHUA"]

    Surname carry-forward heuristic: names are surname-first (county convention). If a
    right-hand part is a single token, we prepend the left-hand part's surname (first token).
    This is a heuristic and can mis-handle unusual strings; the fingerprint's mailing-address
    component keeps false merges local to a single address.
    """
    if not raw or not raw.strip():
        return []

    # Normalize the join tokens: treat " AND " like "&".
    joined = re.sub(r"\bAND\b", "&", raw.upper())
    parts = [p.strip() for p in joined.split("&") if p.strip()]
    if len(parts) <= 1:
        return [raw.strip().upper()] if raw.strip() else []

    result: list[str] = []
    lead_surname: str | None = None
    for i, part in enumerate(parts):
        tokens = part.split()
        if i == 0:
            lead_surname = tokens[0] if tokens else None
            result.append(part)
        elif len(tokens) == 1 and lead_surname:
            # Bare given name -> carry the lead surname forward (surname-first ordering).
            result.append(f"{lead_surname} {tokens[0]}")
        else:
            result.append(part)
    return result


def normalize_name(raw: str, suffixes: list[str]) -> str:
    """Uppercase, strip punctuation, collapse whitespace, drop suffixes, sort tokens.

    Token-sort makes name order irrelevant ("SMITH JOHN" == "JOHN SMITH"). Suffixes come from
    config.identity.suffixes so "SMITH JOHN JR" == "SMITH JOHN". Returns "" for blank input.
    """
    tokens = _clean_tokens(raw)
    suffix_set = {s.upper() for s in suffixes}
    kept = [t for t in tokens if t not in suffix_set]
    kept.sort()
    return " ".join(kept)


def normalize_mailing(
    street: str | None,
    city: str | None,
    state: str | None,
    zip_: str | None,
) -> str:
    """Normalize a mailing address into a stable fingerprint component.

    Uppercases, standardizes street-suffix/direction abbreviations, collapses whitespace, and
    joins the parts with '|'. Missing parts contribute an empty segment (tolerated). ZIP is
    truncated to its 5-digit base so ZIP+4 variants don't split one owner.
    """
    street_norm = _normalize_street(street)
    city_norm = _WS.sub(" ", (city or "").upper()).strip()
    state_norm = (state or "").upper().strip()
    zip_norm = _base_zip(zip_)
    return "|".join([street_norm, city_norm, state_norm, zip_norm])


def _normalize_street(street: str | None) -> str:
    if not street:
        return ""
    tokens = _clean_tokens(street)
    return " ".join(_STREET_ABBR.get(t, t) for t in tokens)


def _base_zip(zip_: str | None) -> str:
    if not zip_:
        return ""
    digits = re.sub(r"[^0-9]", "", zip_)
    return digits[:5]


def fingerprint(name: str, mailing: str) -> str:
    """Combine normalized name + normalized mailing into the owner fingerprint key."""
    return f"{name}|{mailing}"


def resolve_owner(
    owner_string: str,
    mail_street: str | None,
    mail_city: str | None,
    mail_state: str | None,
    mail_zip: str | None,
    cfg: IdentityConfig,
    classify: Callable[[str], EntityType],
) -> list[OwnerFingerprint]:
    """Full pipeline for one owner string -> one OwnerFingerprint per split individual.

    Splits multi-owner strings, normalizes each name, builds the shared mailing fingerprint,
    and tags entity_type via the injected classifier. Returns one fingerprint per resolved
    person/entity. De-duplicates within a single owner string (e.g. "SMITH JOHN & JOHN"
    collapsing to the same normalized name yields one row).
    """
    mailing = normalize_mailing(mail_street, mail_city, mail_state, mail_zip)
    # BUG #5: classify on the RAW owner string BEFORE any splitting / surname-reordering /
    # token-sorting. Splitting on '&' and the surname carry-forward heuristic can rearrange tokens
    # and break contiguous entity phrases ("COUNTY OF", "MECKLENBURG COUNTY"), which was letting
    # governments/companies fall through to INDIVIDUAL. Classifying the untouched raw string keeps
    # those phrases intact. If the raw string is an ENTITY, EVERY resolved fingerprint from it is an
    # ENTITY — being conservative (false-positive ENTITY) is safer than leaking one into the
    # INDIVIDUAL views. We still OR in the per-split classification so a real multi-owner string
    # ("SMITH JOHN & ACME LLC") still flags the entity side.
    raw_is_entity = classify(owner_string) == EntityType.ENTITY
    seen: set[str] = set()
    out: list[OwnerFingerprint] = []
    for individual in split_multi_owner(owner_string):
        norm_name = normalize_name(individual, cfg.suffixes)
        if not norm_name:
            continue
        fp = fingerprint(norm_name, mailing)
        if fp in seen:
            continue
        seen.add(fp)
        et = (
            EntityType.ENTITY
            if (raw_is_entity or classify(individual) == EntityType.ENTITY)
            else EntityType.INDIVIDUAL
        )
        out.append(
            OwnerFingerprint(
                fingerprint=fp,
                normalized_name=norm_name,
                normalized_mailing=mailing,
                entity_type=et,
            )
        )
    return out


def fuzzy_match(fingerprints: list[OwnerFingerprint], cfg: IdentityConfig) -> dict[str, str]:
    """EXTENSION (handoff §3.3): merge near-duplicate names sharing a mailing address.

    Off by default (cfg.fuzzy_match.enabled). Returns a remap of fingerprint -> canonical
    fingerprint for merged clusters. Trades precision for recall; needs review before use.

    v1 leaves this unimplemented BEYOND the disabled fast-path: when it is turned on it must
    raise loudly rather than silently no-op, so nobody assumes recall they aren't getting.
    """
    if not cfg.fuzzy_match.enabled:
        return {}
    raise NotImplementedError(
        "Fuzzy identity matching (handoff §3.3) is a v2 extension. Enable only after building "
        "the token-set-ratio clustering + human review step."
    )
