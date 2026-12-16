"""
File: generation/osm_precheck.py

Lightweight OSM pre-check that runs before every network build.

The pre-check inspects the downloaded OSM XML before SUMO netconvert runs. It
never changes the source file and never blocks network generation by itself.
It writes:

- ``<prefix>.osm_precheck.json``: concise summary, connectivity context, and
  all review-item records. This is the file build.py reports to the user.
- ``<prefix>.osm_precheck_issues.csv``: optional issue-level diagnostics,
  written only when a caller asks for them with write_issues_csv=True.

The result is informational. build.py prints the summary and then continues
to netconvert either way; netconvert itself remains the only build gate.
"""
from __future__ import annotations

import csv
import json
import math
import os
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any


DRIVABLE_HIGHWAYS = {
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link", "unclassified",
    "residential", "service", "living_street",
}

NON_VEHICLE_HIGHWAYS = {
    "path", "footway", "cycleway", "pedestrian", "steps", "bridleway",
    "corridor", "elevator", "escalator", "platform", "track",
}

KNOWN_HIGHWAYS = DRIVABLE_HIGHWAYS | NON_VEHICLE_HIGHWAYS
VALID_ONEWAY_VALUES = {
    "yes", "no", "-1", "true", "false", "1", "0", "reversible", "alternating",
}
VALID_ACCESS_VALUES = {
    "yes", "public", "unknown", "no", "private", "agricultural", "forestry",
    "customers", "delivery", "destination", "permissive", "permit", "official",
    "designated",
}
ACCESS_TAG_KEYS = ("access", "vehicle", "motor_vehicle")

ISSUE_FIELDNAMES = [
    "issue_type",
    "category",
    "element_type",
    "element_id",
    "tag_key",
    "original_value",
    "reason",
    "highway",
    "name",
    "related_node_id",
    "valid_node_count",
    "total_node_reference_count",
    "length_m",
]


def _read_way_tags(way: ET.Element) -> dict[str, str]:
    return {
        tag.get("k", ""): tag.get("v", "")
        for tag in way.findall("tag")
        if tag.get("k")
    }


def _parse_positive_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    radius_m = 6_371_000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    return 2.0 * radius_m * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _polyline_length_m(points: list[tuple[float, float]]) -> float:
    total = 0.0
    for (lon1, lat1), (lon2, lat2) in zip(points[:-1], points[1:]):
        total += _haversine_m(lon1, lat1, lon2, lat2)
    return total


def _issue(
    issue_type: str,
    *,
    category: str,
    element_type: str,
    element_id: str,
    reason: str,
    tag_key: str = "",
    original_value: str = "",
    highway: str = "",
    name: str = "",
    related_node_id: str = "",
    valid_node_count: int | str = "",
    total_node_reference_count: int | str = "",
    length_m: float | str = "",
) -> dict[str, Any]:
    return {
        "issue_type": issue_type,
        "category": category,
        "element_type": element_type,
        "element_id": element_id,
        "tag_key": tag_key,
        "original_value": original_value,
        "reason": reason,
        "highway": highway,
        "name": name,
        "related_node_id": related_node_id,
        "valid_node_count": valid_node_count,
        "total_node_reference_count": total_node_reference_count,
        "length_m": round(float(length_m), 3) if length_m != "" else "",
    }


def inspect_osm_basic(osm_path: str) -> dict[str, Any]:
    """Inspect raw OSM structure/tags and summarize drivable graph connectivity.

    The check is deliberately read-only. Review items indicate data that should
    be inspected; they do not automatically mean the source OSM is unusable.
    """
    tree = ET.parse(osm_path)
    root = tree.getroot()

    issues: list[dict[str, Any]] = []
    nodes: dict[str, tuple[float, float]] = {}

    for node_index, node in enumerate(root.findall("node"), start=1):
        node_id = node.get("id") or f"<missing-id-at-index-{node_index}>"
        lat_raw = node.get("lat")
        lon_raw = node.get("lon")
        if node.get("id") is None or lat_raw is None or lon_raw is None:
            issues.append(_issue(
                "invalid_node",
                category="structural",
                element_type="node",
                element_id=node_id,
                original_value=f"lat={lat_raw!r}; lon={lon_raw!r}",
                reason="Node is missing id, latitude, or longitude.",
            ))
            continue
        try:
            lat = float(lat_raw)
            lon = float(lon_raw)
        except (TypeError, ValueError):
            issues.append(_issue(
                "invalid_node",
                category="structural",
                element_type="node",
                element_id=node_id,
                original_value=f"lat={lat_raw!r}; lon={lon_raw!r}",
                reason="Node latitude or longitude is not numeric.",
            ))
            continue
        nodes[node_id] = (lon, lat)

    graph: dict[str, set[str]] = {}
    drivable_way_count = 0
    drivable_length_m = 0.0

    for way_index, way in enumerate(root.findall("way"), start=1):
        way_id = way.get("id") or f"<missing-id-at-index-{way_index}>"
        tags = _read_way_tags(way)
        highway = (tags.get("highway") or "").strip()
        if not highway:
            continue
        name = tags.get("name", "")
        refs = [nd.get("ref") for nd in way.findall("nd") if nd.get("ref")]
        missing_refs = [ref for ref in refs if ref not in nodes]
        valid_refs = [ref for ref in refs if ref in nodes]
        points = [nodes[ref] for ref in valid_refs]
        length_m = _polyline_length_m(points)

        for missing_ref in missing_refs:
            issues.append(_issue(
                "missing_node_reference",
                category="structural",
                element_type="way",
                element_id=way_id,
                related_node_id=missing_ref,
                highway=highway,
                name=name,
                reason="Way references a node ID that is not present in the OSM XML.",
                valid_node_count=len(valid_refs),
                total_node_reference_count=len(refs),
            ))

        if len(points) < 2:
            issues.append(_issue(
                "invalid_geometry_way",
                category="structural",
                element_type="way",
                element_id=way_id,
                highway=highway,
                name=name,
                reason="Way has fewer than two valid coordinate nodes.",
                valid_node_count=len(valid_refs),
                total_node_reference_count=len(refs),
                length_m=length_m,
            ))

        if length_m <= 0.01:
            issues.append(_issue(
                "zero_length_way",
                category="structural",
                element_type="way",
                element_id=way_id,
                highway=highway,
                name=name,
                reason="Calculated way length is zero or effectively zero.",
                valid_node_count=len(valid_refs),
                total_node_reference_count=len(refs),
                length_m=length_m,
            ))

        if highway not in KNOWN_HIGHWAYS:
            issues.append(_issue(
                "unrecognized_highway_tag",
                category="tag_review",
                element_type="way",
                element_id=way_id,
                tag_key="highway",
                original_value=highway,
                highway=highway,
                name=name,
                reason="Highway value is not recognized by the current validation rules.",
            ))

        lanes = tags.get("lanes")
        if lanes is not None and _parse_positive_int(lanes) is None:
            issues.append(_issue(
                "unrecognized_lane_tag",
                category="tag_review",
                element_type="way",
                element_id=way_id,
                tag_key="lanes",
                original_value=lanes,
                highway=highway,
                name=name,
                reason="lanes is not a positive integer under the current validation rule.",
            ))

        oneway = tags.get("oneway")
        if oneway is not None and oneway.strip().lower() not in VALID_ONEWAY_VALUES:
            issues.append(_issue(
                "unrecognized_oneway_tag",
                category="tag_review",
                element_type="way",
                element_id=way_id,
                tag_key="oneway",
                original_value=oneway,
                highway=highway,
                name=name,
                reason="oneway value is not recognized by the current validation rules.",
            ))

        for access_key in ACCESS_TAG_KEYS:
            access_value = tags.get(access_key)
            if access_value is None:
                continue
            if access_value.strip().lower() not in VALID_ACCESS_VALUES:
                issues.append(_issue(
                    "unrecognized_access_tag",
                    category="tag_review",
                    element_type="way",
                    element_id=way_id,
                    tag_key=access_key,
                    original_value=access_value,
                    highway=highway,
                    name=name,
                    reason=f"{access_key} value is not recognized by the current validation rules.",
                ))

        if highway in DRIVABLE_HIGHWAYS and len(valid_refs) >= 2:
            drivable_way_count += 1
            drivable_length_m += length_m
            for ref in valid_refs:
                graph.setdefault(ref, set())
            for node_a, node_b in zip(valid_refs[:-1], valid_refs[1:]):
                if node_a == node_b:
                    continue
                graph[node_a].add(node_b)
                graph[node_b].add(node_a)

    component_sizes: list[int] = []
    visited: set[str] = set()
    for node_id in graph:
        if node_id in visited:
            continue
        stack = [node_id]
        visited.add(node_id)
        size = 0
        while stack:
            current = stack.pop()
            size += 1
            for nxt in graph.get(current, set()):
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append(nxt)
        component_sizes.append(size)
    component_sizes.sort(reverse=True)

    graph_node_count = len(graph)
    largest_component_size = component_sizes[0] if component_sizes else 0
    largest_component_ratio = (
        largest_component_size / graph_node_count * 100.0 if graph_node_count else 0.0
    )
    disconnected_component_count = max(len(component_sizes) - 1, 0)

    issue_counts = dict(sorted(Counter(item["issue_type"] for item in issues).items()))
    category_counts = dict(sorted(Counter(item["category"] for item in issues).items()))
    status = "review_recommended" if issues else "completed"

    return {
        "validation_type": "osm_precheck",
        "validation_stage": "pre_conversion",
        "purpose": "Provide a lightweight, read-only OSM review before SUMO conversion.",
        "summary": {
            "status": status,
            "review_item_count": len(issues),
            "affected_element_count": len({(item["element_type"], item["element_id"]) for item in issues}),
            "structural_issue_count": category_counts.get("structural", 0),
            "tag_review_count": category_counts.get("tag_review", 0),
            "source_osm_modified": False,
            "generation_blocked": False,
        },
        "issue_counts": issue_counts,
        "connectivity": {
            "drivable_graph_node_count": graph_node_count,
            "drivable_way_count": drivable_way_count,
            "drivable_road_length_m": drivable_length_m,
            "largest_connected_component_ratio_percent": largest_component_ratio,
            "component_count": len(component_sizes),
            "number_of_disconnected_components": disconnected_component_count,
            "component_sizes_top10": component_sizes[:10],
            "interpretation": "Connectivity values describe the downloaded OSM network and do not automatically indicate an error, especially when retain_all=True.",
        },
        "issues": issues,
        "interpretation": (
            "Review items identify raw OSM structures or tag values that should be inspected. "
            "They are not automatically corrected, and SUMO network generation continues unless netconvert itself fails."
        ),
    }


def write_osm_precheck_outputs(
    report: dict[str, Any],
    *,
    output_dir: str,
    output_prefix: str,
    write_issues_csv: bool = True,
) -> tuple[str, str | None]:
    os.makedirs(output_dir, exist_ok=True)
    json_path = os.path.join(output_dir, f"{output_prefix}.osm_precheck.json")
    csv_path: str | None = None

    with open(json_path, "w", encoding="utf-8") as file_obj:
        json.dump(report, file_obj, ensure_ascii=False, indent=2)

    if write_issues_csv:
        csv_path = os.path.join(output_dir, f"{output_prefix}.osm_precheck_issues.csv")
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as file_obj:
            writer = csv.DictWriter(file_obj, fieldnames=ISSUE_FIELDNAMES, extrasaction="ignore")
            writer.writeheader()
            for item in report.get("issues", []):
                writer.writerow(item)

    return json_path, csv_path


def run_osm_precheck(
    *,
    osm_path: str,
    output_dir: str,
    output_prefix: str,
    write_issues_csv: bool = True,
) -> dict[str, Any]:
    report = inspect_osm_basic(osm_path)
    json_path, csv_path = write_osm_precheck_outputs(
        report,
        output_dir=output_dir,
        output_prefix=output_prefix,
        write_issues_csv=write_issues_csv,
    )
    report["output_files"] = {"json": json_path}
    if csv_path:
        report["output_files"]["issues_csv"] = csv_path
    # Rewrite JSON once so the file also records its own output paths.
    with open(json_path, "w", encoding="utf-8") as file_obj:
        json.dump(report, file_obj, ensure_ascii=False, indent=2)
    return report
