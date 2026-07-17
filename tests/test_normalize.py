"""Owner normalization + fingerprinting (handoff §3, steps 1 & 2)."""

from __future__ import annotations

from mecklenburg_housing.config import AppConfig
from mecklenburg_housing.resolve import normalize
from mecklenburg_housing.resolve.classify import classify_entity
from mecklenburg_housing.types import EntityType

SUFFIXES = ["JR", "SR", "II", "III", "IV", "V"]


def test_normalize_token_sort_makes_order_irrelevant() -> None:
    # Surname-first vs first-name-first fingerprint the same.
    assert normalize.normalize_name("SMITH JOHN", SUFFIXES) == normalize.normalize_name(
        "JOHN SMITH", SUFFIXES
    )


def test_normalize_strips_suffix_and_punctuation() -> None:
    assert normalize.normalize_name("SMITH, JOHN JR.", SUFFIXES) == "JOHN SMITH"


def test_split_multi_owner_carries_surname() -> None:
    assert normalize.split_multi_owner("SMITH JOHN & JANE") == ["SMITH JOHN", "SMITH JANE"]


def test_split_multi_owner_distinct_surnames() -> None:
    assert normalize.split_multi_owner("SMITH JOHN & DOE JANE") == [
        "SMITH JOHN",
        "DOE JANE",
    ]


def test_split_multi_owner_and_keyword() -> None:
    assert normalize.split_multi_owner("SMITH JOHN AND JANE") == ["SMITH JOHN", "SMITH JANE"]


def test_split_single_owner_passthrough() -> None:
    assert normalize.split_multi_owner("MU JOSHUA") == ["MU JOSHUA"]


def test_normalize_mailing_standardizes_suffix_and_zip() -> None:
    a = normalize.normalize_mailing("1118 SHADOWBROOK STREET", "CHARLOTTE", "NC", "28211-1234")
    b = normalize.normalize_mailing("1118 SHADOWBROOK ST", "CHARLOTTE", "NC", "28211")
    assert a == b


def test_normalize_mailing_tolerates_missing_parts() -> None:
    out = normalize.normalize_mailing(None, "CHARLOTTE", None, None)
    assert out == "|CHARLOTTE||"


def test_fingerprint_groups_same_owner_across_parcels(config: AppConfig) -> None:
    # Same person + same mailing address across two parcels -> one fingerprint.
    def classify(s: str) -> EntityType:
        return classify_entity(s, config.entity_filter.entity_keywords)

    p1 = normalize.resolve_owner(
        "SMITH JOHN", "1 MAIN ST", "CHARLOTTE", "NC", "28202", config.identity, classify
    )
    p2 = normalize.resolve_owner(
        "JOHN SMITH", "1 MAIN STREET", "CHARLOTTE", "NC", "28202-9", config.identity, classify
    )
    assert p1[0].fingerprint == p2[0].fingerprint
    assert p1[0].entity_type == EntityType.INDIVIDUAL


def test_resolve_owner_splits_and_tags_entity(config: AppConfig) -> None:
    def classify(s: str) -> EntityType:
        return classify_entity(s, config.entity_filter.entity_keywords)

    out = normalize.resolve_owner(
        "SMITH JOHN & JANE", "1 MAIN ST", "CHARLOTTE", "NC", "28202", config.identity, classify
    )
    names = sorted(o.normalized_name for o in out)
    assert names == ["JANE SMITH", "JOHN SMITH"]


def test_resolve_owner_entity_string(config: AppConfig) -> None:
    def classify(s: str) -> EntityType:
        return classify_entity(s, config.entity_filter.entity_keywords)

    out = normalize.resolve_owner(
        "ACME PROPERTIES LLC", "1 MAIN ST", "CHARLOTTE", "NC", "28202", config.identity, classify
    )
    assert len(out) == 1
    assert out[0].entity_type == EntityType.ENTITY


def test_fuzzy_off_by_default_returns_empty(config: AppConfig) -> None:
    assert normalize.fuzzy_match([], config.identity) == {}


def test_bug5_resolve_owner_classifies_on_raw_string_before_reorder(config: AppConfig) -> None:
    """BUG #5: resolve_owner must classify on the RAW owner string before split/reorder.

    These government/company strings leaked into the INDIVIDUAL views on the live run. The full
    resolve path (which uppercases, splits on '&', and can carry surnames forward / token-sort the
    display name) must still tag them ENTITY so they never reach the multi-home "individuals".
    """

    def classify(s: str) -> EntityType:
        return classify_entity(s, config.entity_filter.entity_keywords)

    for owner in (
        "COUNTY MECKLENBURG",
        "COMPANY MANUFACTURING POWER PRODUCTS",
        "MECKLENBURG COUNTY",
    ):
        out = normalize.resolve_owner(
            owner, "1 MAIN ST", "CHARLOTTE", "NC", "28202", config.identity, classify
        )
        assert out, f"expected a resolved fingerprint for {owner!r}"
        assert all(o.entity_type == EntityType.ENTITY for o in out), (
            f"{owner!r} leaked as INDIVIDUAL"
        )
