"""Owner-name masking (handoff §6). Mask-by-default is enforced HERE, server-side.

Masking lives at the API boundary, not the UI, so a frontend bug cannot leak unmasked names.
Every list/aggregate route calls `mask_owner_name`. The ONLY unmasked name comes from the
dedicated single-row reveal route (`POST /api/owners/{ownerId}/reveal` in api/app.py), which
returns exactly one name per request — never a bulk unmask.

`apply_mask` is a convenience wrapper (masked unless `reveal=True`) kept for callers that want
the reveal decision inline; the reveal route itself returns the raw name directly.
"""

from __future__ import annotations

_BLOCK = "█"


def mask_owner_name(name: str) -> str:
    """Mask a full owner name to initials + blocks, e.g. "SMITH JOHN" -> "S█████ J███".

    Keeps the first character of each whitespace-separated name part and replaces the rest of
    that part with block characters (preserving length so short vs long names stay visually
    distinct). Deterministic: same input -> same mask, so the UI can group masked rows without
    revealing anything. Blank input -> "—".
    """
    if not name or not name.strip():
        return "—"
    parts = name.strip().split()
    masked_parts: list[str] = []
    for part in parts:
        if len(part) <= 1:
            masked_parts.append(part.upper())
        else:
            masked_parts.append(part[0].upper() + _BLOCK * (len(part) - 1))
    return " ".join(masked_parts)


def apply_mask(name: str | None, *, reveal: bool) -> str:
    """Return the masked name unless an explicit per-row reveal was requested and allowed.

    Callers pass reveal=True only for a single-row, opt-in reveal (handoff §6). This function
    is the ONLY place a raw name may pass through, so the policy is auditable in one spot.
    """
    if name is None:
        return "—"
    if reveal:
        return name
    return mask_owner_name(name)
