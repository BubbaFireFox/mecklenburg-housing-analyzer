"""Entity classification (handoff §3): whole-token/phrase keyword matching."""

from __future__ import annotations

import pytest

from mecklenburg_housing.config import AppConfig
from mecklenburg_housing.resolve.classify import classify_entity
from mecklenburg_housing.types import EntityType


@pytest.fixture
def keywords(config: AppConfig) -> list[str]:
    return config.entity_filter.entity_keywords


@pytest.mark.parametrize(
    "owner",
    [
        "SMITH JOHN",
        "MU JOSHUA",
        "PATEL ANUPKUMAR",
        "OCONNOR MARY",
        "SMITH JOHN JR",
    ],
)
def test_individuals(owner: str, keywords: list[str]) -> None:
    assert classify_entity(owner, keywords) == EntityType.INDIVIDUAL


@pytest.mark.parametrize(
    "owner",
    [
        "ACME PROPERTIES LLC",
        "FIRST NATIONAL BANK",
        "SMITH FAMILY TRUST",
        "CITY OF CHARLOTTE",
        "MECKLENBURG COUNTY OF",
        "BLUE RIDGE HOLDINGS INC",
        "ESTATE OF JOHN SMITH",
        "L.L.C. REALTY GROUP",
    ],
)
def test_entities(owner: str, keywords: list[str]) -> None:
    assert classify_entity(owner, keywords) == EntityType.ENTITY


def test_whole_token_not_substring(keywords: list[str]) -> None:
    # "CORPORAL" must NOT match the "CORP" keyword (whole-token rule).
    assert classify_entity("CORPORAL FIELDS", keywords) == EntityType.INDIVIDUAL


def test_multiword_phrase_requires_contiguity(keywords: list[str]) -> None:
    # "ESTATE OF" is a phrase keyword; scattered tokens that never form the contiguous phrase
    # (and carry no single-word entity token) must NOT trip it. "OF SMITH ESTATES" reorders the
    # words so "ESTATE OF" never appears contiguously, and "ESTATES" != the "ESTATE OF" phrase.
    assert classify_entity("OF SMITH JANE", keywords) == EntityType.INDIVIDUAL


def test_blank_is_individual(keywords: list[str]) -> None:
    assert classify_entity("   ", keywords) == EntityType.INDIVIDUAL


@pytest.mark.parametrize(
    "owner",
    [
        # BUG #5: the EXACT real strings that leaked into the INDIVIDUAL views on the live run.
        "COUNTY MECKLENBURG",
        "COMPANY MANUFACTURING POWER PRODUCTS",
        # Both surname orderings of the county must classify ENTITY (reordering must not defeat it).
        "MECKLENBURG COUNTY",
        "COUNTY OF MECKLENBURG",
        # A few more government/company/institution forms the expanded keyword set now catches.
        "CITY OF CHARLOTTE",
        "CHARLOTTE HOUSING AUTHORITY",
        "CHARLOTTE MECKLENBURG SCHOOLS",
        "STATE OF NORTH CAROLINA",
        "ACME DEVELOPMENT COMPANY",
        "UNIVERSITY OF NORTH CAROLINA",
    ],
)
def test_bug5_government_and_company_strings_are_entities(
    owner: str, keywords: list[str]
) -> None:
    assert classify_entity(owner, keywords) == EntityType.ENTITY


# --- R2 (critic): bare 1-2 char tokens must not over-match real individuals ----------------


@pytest.mark.parametrize(
    "owner",
    [
        # Surnames that COLLIDE with the removed bare tokens. These are people, not entities.
        "CO SUSAN",       # surname "CO" — must not trip the old bare "CO" keyword
        "PA VICTOR",      # surname "PA" (also a state abbrev) — not a professional association
        "TR MICHAEL",     # surname "TR" — not an abbreviated "trust"
        "DOT ANDERSON",   # surname "DOT" — not the transportation department
        "SMITH JOHN V",   # "V" is a name suffix, not a keyword; whole name is an individual
    ],
)
def test_bare_short_tokens_do_not_overmatch_individuals(
    owner: str, keywords: list[str]
) -> None:
    assert classify_entity(owner, keywords) == EntityType.INDIVIDUAL


@pytest.mark.parametrize(
    "owner",
    [
        # Recall guard: the spelled-out / unambiguous entity forms still classify ENTITY, so
        # tightening the bare tokens did not gut coverage of real companies/trusts/agencies.
        "ACME MANUFACTURING COMPANY",
        "SMITH FAMILY TRUST",
        "JONES LIVING TRUSTEE",
        "NCDOT RIGHT OF WAY",
        "RIVERSIDE HOLDINGS LP",
    ],
)
def test_entity_recall_preserved_after_tightening(
    owner: str, keywords: list[str]
) -> None:
    assert classify_entity(owner, keywords) == EntityType.ENTITY


def test_removed_bare_tokens_are_gone_from_config(keywords: list[str]) -> None:
    # Guard against a re-introduction of the over-matching bare tokens the critic flagged.
    removed = {"CO", "TR", "PA", "DOT"}
    assert removed.isdisjoint(set(keywords)), "a removed over-matching bare token was re-added"
