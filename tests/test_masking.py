"""Owner-name masking (handoff §6, D7): mask-by-default, per-row reveal only."""

from __future__ import annotations

from mecklenburg_housing.api.masking import apply_mask, mask_owner_name


def test_mask_keeps_initials_and_length() -> None:
    masked = mask_owner_name("SMITH JOHN")
    assert masked.startswith("S")
    assert masked.split()[1].startswith("J")
    # Blocks preserve the remaining length so short vs long names look different.
    assert masked == "S████ J███"


def test_mask_is_deterministic() -> None:
    assert mask_owner_name("PATEL ANUPKUMAR") == mask_owner_name("PATEL ANUPKUMAR")


def test_mask_blank_to_dash() -> None:
    assert mask_owner_name("   ") == "—"


def test_apply_mask_masks_by_default() -> None:
    assert apply_mask("SMITH JOHN", reveal=False) == mask_owner_name("SMITH JOHN")


def test_apply_mask_reveals_only_when_asked() -> None:
    assert apply_mask("SMITH JOHN", reveal=True) == "SMITH JOHN"


def test_apply_mask_none_to_dash() -> None:
    assert apply_mask(None, reveal=True) == "—"
