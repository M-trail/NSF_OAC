"""
File: flow/common.py

Purpose:
- Small helpers the flow uses: comparing place names, the words a candidate can
  be matched on, and whether a request names an area.
"""

from __future__ import annotations

import re



# =========================
# COMMON HELPERS
# =========================

def common_normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.+\-]+", " ", (text or "").lower())).strip()


def common_name_words(name: str) -> set[str]:
    """The words of a place name, for matching a filter word against."""
    return set(common_normalize_text(name).split())


# Region names carried by the structured address rather than by the visible
# name. "state" and "country" are the words a person writes out in full; the
# ISO keys carry the code they abbreviate to.
_REGION_ADDRESS_KEYS = (
    "state", "province", "region", "state_district", "county",
    "country", "country_code",
)


def location_match_words(item: dict) -> set[str]:
    """Every word a filter is allowed to match this candidate on.

    The visible name, plus the structured region identifiers Nominatim returns
    when addressdetails is on.

    A person who writes "College Park, MD" is naming the state as surely as one
    who writes "College Park, Maryland", but "md" appears nowhere in the display
    name "College Park, Prince George's County, Maryland, United States". It
    appears in the address as ISO3166-2-lvl4 = "US-MD". Reading the code out of
    the response is what makes the abbreviation matchable, and it keeps working
    for every country OSM knows without a hand-written table of abbreviations
    here to fall out of date.

    The ISO code is added whole and as its suffix, because the suffix is the
    abbreviation people actually type: US-MD -> "md", AU-SA -> "sa".
    """
    words = common_name_words(item.get("display_name", ""))
    address = item.get("address") or {}
    if not isinstance(address, dict):
        return words
    for key, value in address.items():
        text = str(value or "").strip()
        if not text:
            continue
        if key.startswith("ISO3166-2"):
            words |= common_name_words(text)
            words |= common_name_words(text.rsplit("-", 1)[-1])
        elif key in _REGION_ADDRESS_KEYS:
            words |= common_name_words(text)
    # ISO says GB, everybody else says UK. It is the one abbreviation the codes
    # themselves do not supply, so it is the one that has to be said here.
    if str(address.get("country_code") or "").lower() == "gb":
        words.add("uk")
    return words


def common_filter_tokens(text: str, locations: list[dict]) -> list[str]:
    """Keep the words of a filter that some candidate could actually match.

    "Use the one located in Maryland" is mostly words that no place name
    contains. They have to be dropped, or requiring every word to appear leaves
    nothing matching. Two stop-word lists used to do that, one per caller, and
    they were incomplete in different ways: "same roads but for seoul" failed
    only because "but" was missing from one of them.

    The candidates decide instead. A word that names none of them cannot narrow
    anything down, whatever language it is in, so it is not a filter.

    Matched as whole words. Substring matching quietly kept function words that
    happen to sit inside a name - "in" lives inside "Prince" - and one spurious
    keep is enough to fail the every-word rule and lose the real candidate.
    """
    vocabulary = set()
    for item in locations:
        vocabulary |= location_match_words(item)
    return [token for token in common_normalize_text(text).split()
            if len(token) >= 2 and token in vocabulary]


def common_request_has_explicit_area(request: dict) -> bool:
    area_mode = (request.get("area_mode") or "unknown").strip()
    return bool(
        area_mode in {"place", "point_radius", "bbox", "multi_place"}
        and (
            request.get("place")
            or request.get("places")
            or request.get("center")
            or request.get("bbox")
        )
    )
