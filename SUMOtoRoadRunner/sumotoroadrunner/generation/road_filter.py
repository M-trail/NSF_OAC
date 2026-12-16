"""
File: generation/road_filter.py

Purpose:
- Road subsets: the named profiles, OSM highway classes, and the filter
  sent to Overpass. Only exact profiles and classes are accepted.
"""

from __future__ import annotations

import re


SAFE_HIGHWAYS = [
    "motorway", "motorway_link",
    "trunk", "trunk_link",
    "primary", "primary_link",
    "secondary", "secondary_link",
    "tertiary", "tertiary_link",
    "unclassified", "residential", "service", "living_street",
]
SAFE_HIGHWAY_SET = set(SAFE_HIGHWAYS)

# There is no implicit default road profile; unresolved road requests ask the
# user to choose one of the profiles below.
ROAD_PROFILES = {
    "all_roads": {
        "label": "motorway|motorway_link|trunk|trunk_link|primary|primary_link|secondary|secondary_link|tertiary|tertiary_link|unclassified|residential|service|living_street",
        "highways": list(SAFE_HIGHWAYS),
    },
    "default_roads": {
        "label": "motorway|motorway_link|trunk|trunk_link|primary|primary_link|secondary|secondary_link|tertiary|tertiary_link|residential|unclassified",
        "highways": [
            "motorway", "motorway_link",
            "trunk", "trunk_link",
            "primary", "primary_link",
            "secondary", "secondary_link",
            "tertiary", "tertiary_link",
            "residential", "unclassified",
        ],
    },
    "major_roads": {
        "label": "motorway|motorway_link|trunk|trunk_link|primary|primary_link|secondary|secondary_link|tertiary|tertiary_link",
        "highways": [
            "motorway", "motorway_link",
            "trunk", "trunk_link",
            "primary", "primary_link",
            "secondary", "secondary_link",
            "tertiary", "tertiary_link",
        ],
    },
    "highway_only": {
        "label": "motorway|motorway_link|trunk|trunk_link",
        "highways": ["motorway", "motorway_link", "trunk", "trunk_link"],
    },
    "local_roads": {
        "label": "residential|service|living_street|unclassified",
        "highways": ["residential", "service", "living_street", "unclassified"],
    },
}

ROAD_KEYWORDS = {
    # Controlled fallback for exact OSM highway class names.
    # Natural-language road meaning should come from request.py as road_profile/road_highways.
    "motorway": "motorway",
    "motorway_link": "motorway_link",
    "trunk": "trunk",
    "trunk_link": "trunk_link",
    "primary": "primary",
    "primary_link": "primary_link",
    "secondary": "secondary",
    "secondary_link": "secondary_link",
    "tertiary": "tertiary",
    "tertiary_link": "tertiary_link",
    "residential": "residential",
    "service": "service",
    "living_street": "living_street",
    "unclassified": "unclassified",
}


# =========================
# ROAD FILTER HELPERS
# =========================

def _normalize_road_text(text: str) -> str:
    text = (text or "").strip().lower()
    text = text.replace("-", " ")
    text = text.replace("_", " ")
    text = re.sub(r"\s+", " ", text)
    return text


def _sorted_keyword_items() -> list[tuple[str, str]]:
    return sorted(ROAD_KEYWORDS.items(), key=lambda item: len(item[0]), reverse=True)


def _extract_explicit_highway_types(text: str) -> list[str]:
    normalized = _normalize_road_text(text)
    found: list[str] = []
    for phrase, canonical in _sorted_keyword_items():
        if phrase in normalized and canonical not in found and canonical in SAFE_HIGHWAY_SET:
            found.append(canonical)
    return found


def _dedupe_keep_order(items: list[str]) -> list[str]:
    seen = set()
    out: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def with_link_classes(highway_types: list[str]) -> list[str]:
    """Bring each road class's slip roads along with it.

    A motorway with no ramps on it is not something anyone means to ask for.
    The link classes are how traffic gets on and off; without them the network
    is a set of carriageways with nothing joining them, and routing across it
    fails in ways that look like a bad conversion rather than a narrow request.

    The browser form has always sent the pair, hiding the link classes from the
    checkboxes and adding them on submit. Typing "motorway only" did not, so the
    same request produced different networks depending on where it was made.
    This is the one place both arrive at.

    Each link goes in next to the class it belongs to, so the label reads the
    way the presets already do. Asking for a link class on its own is left
    alone, and a class with no link class simply has none: of the classes this
    tool converts, only motorway, trunk, primary, secondary and tertiary do.

    One consequence worth stating: excluding a link class while asking for its
    parent no longer removes it. That combination describes a network that
    cannot work, and this rule is the tool declining to build one.
    """
    out: list[str] = []
    for highway in highway_types:
        out.append(highway)
        if not highway.endswith("_link") and f"{highway}_link" in SAFE_HIGHWAY_SET:
            out.append(f"{highway}_link")
    return _dedupe_keep_order(out)


def _make_custom_filter(highway_types: list[str]) -> str:
    safe_types = [h for h in _dedupe_keep_order(highway_types) if h in SAFE_HIGHWAY_SET]
    regex = "|".join(safe_types)
    return f'["highway"~"^({regex})$"]'


def _spec_from_key(key: str, status: str = "exact", source: str = "named preset") -> dict:
    spec = ROAD_PROFILES[key]
    highways = list(spec["highways"])
    return {
        "status": status,
        "key": key,
        "label": spec["label"],
        "highways": highways,
        "custom_filter": _make_custom_filter(highways),
        "source": source,
    }


def _build_filter_from_highway_types(highway_types: list[str]) -> dict:
    highways = [h for h in _dedupe_keep_order(highway_types) if h in SAFE_HIGHWAY_SET]
    label = "|".join(highways)
    return {
        "status": "exact",
        "key": None,
        "label": label,
        "highways": highways,
        "custom_filter": _make_custom_filter(highways),
        "source": "explicit highway types",
    }


def _coerce_highway_list(highways: list[str] | tuple[str, ...] | None) -> list[str]:
    if not highways:
        return []
    return _dedupe_keep_order([str(h).strip().lower() for h in highways if str(h).strip()])


def _canonical_spec_for_highways(highways: list[str]) -> dict | None:
    highway_set = set(highways)
    if highway_set == SAFE_HIGHWAY_SET:
        return _spec_from_key("all_roads")
    if highway_set == {"motorway", "motorway_link", "trunk", "trunk_link"}:
        return _spec_from_key("highway_only")
    major_set = {
        "motorway", "motorway_link", "trunk", "trunk_link",
        "primary", "primary_link", "secondary", "secondary_link",
        "tertiary", "tertiary_link",
    }
    if highway_set == major_set:
        return _spec_from_key("major_roads")
    return None


def resolve_road_request(
    road_request: str | None,
    road_profile: str | None = None,
    road_profile_options: list[str] | None = None,
    road_highways: list[str] | None = None,
) -> dict:
    """Resolve the road fields of a request (a preset, or OSM highway classes) into OSM filters."""
    profile = (road_profile or "").strip()
    if profile in ROAD_PROFILES:
        return _spec_from_key(profile, source="road preset")

    options = [key for key in (road_profile_options or []) if key in ROAD_PROFILES]
    if profile == "ambiguous" and options:
        return {
            "status": "ambiguous",
            "question": f'I found a road request: "{road_request or ""}". Did you mean one of these?',
            "options": options,
        }

    parsed_highways = with_link_classes(_coerce_highway_list(road_highways))
    if parsed_highways:
        canonical = _canonical_spec_for_highways(parsed_highways)
        if canonical is not None:
            canonical["source"] = "road classes"
            return canonical
        return _build_filter_from_highway_types(parsed_highways)

    text = _normalize_road_text(road_request or "")
    if not text:
        return {
            "status": "ambiguous",
            "question": "Which road type would you like?",
            "options": ["all_roads", "default_roads", "major_roads", "highway_only", "local_roads"],
        }

    # Fallback only for exact system keys/labels or explicit OSM highway class names.
    compact = text.replace(" ", "_")
    if compact in ROAD_PROFILES:
        return _spec_from_key(compact, source="exact profile key")
    for key, spec in ROAD_PROFILES.items():
        if text == _normalize_road_text(spec.get("label", "")):
            return _spec_from_key(key, source="exact profile label")

    explicit_types = with_link_classes(_extract_explicit_highway_types(text))
    if explicit_types:
        canonical = _canonical_spec_for_highways(explicit_types)
        return canonical or _build_filter_from_highway_types(explicit_types)

    return {
        "status": "ambiguous",
        "question": f'I found a road request: "{road_request}". Which road type would you like?',
        "options": ["all_roads", "default_roads", "major_roads", "highway_only", "local_roads"],
    }


def format_road_options(keys: list[str]) -> list[str]:
    lines = []
    for i, key in enumerate(keys, 1):
        spec = ROAD_PROFILES[key]
        base_types = []
        for h in spec["highways"]:
            if h.endswith("_link"):
                h = h.replace("_link", "")
            if h not in base_types:
                base_types.append(h)
        label = ", ".join(base_types)
        lines.append(f"  {i}) {key} -> {label}")
    return lines
