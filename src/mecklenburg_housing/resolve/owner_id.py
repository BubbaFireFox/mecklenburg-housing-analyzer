"""Opaque owner-id derivation (BUG #6 / ARCHITECTURE "Cross-cutting rules").

`ownerId` on every API payload MUST be an OPAQUE, stable identifier — NEVER the raw owner
fingerprint. The raw fingerprint is ``normalized_name|street|city|state|zip`` (see
resolve/normalize.py), so exposing it directly would leak the unmasked name AND the mailing
address in every list response. That defeats mask-by-default.

This module derives a stable SHA-256 hash of the fingerprint. The hash:
  - is deterministic (same fingerprint -> same ownerId across runs), so the client can echo it
    back to the single-row reveal route and so masked rows group correctly;
  - is one-way: the raw name/address cannot be recovered from it;
  - is truncated to a collision-safe length (128 bits / 32 hex chars). At Mecklenburg's ~430k
    owners the birthday-bound collision probability at 128 bits is ~1e-27 — negligible, while
    keeping the id short enough to be a comfortable URL/path component.

The reveal route resolves an ownerId hash back to a name via a server-side lookup keyed on this
hash (the `owner.owner_id` column), so the raw fingerprint never has to travel to the client.
"""

from __future__ import annotations

import hashlib

# 32 hex chars = 128 bits. Collision-safe for hundreds of thousands of owners; see module docstring.
_HEX_LEN = 32


def owner_id_for_fingerprint(fingerprint: str) -> str:
    """Return the stable, opaque owner id (SHA-256 hex, truncated) for a raw fingerprint.

    Deterministic and one-way. The input is the raw ``name|street|city|state|zip`` fingerprint;
    the output is safe to expose because the name/address cannot be recovered from it.
    """
    digest = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
    return digest[:_HEX_LEN]
