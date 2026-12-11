#!/usr/bin/env python3
"""Geocode Tokyo & Yokohama jazz kissa venues via Japan's GSI Address Search API.

Reads ``tokyo_yokohama_jazz_kissa-v3.csv`` (either the original 11-column source
or the already-enriched 13-column CSV), queries Japan's official Geospatial
Information Authority (GSI) Address Search API for WGS84 coordinates, applies
the documented co-located pin offset for 2F venues sharing a building, updates
the CSV atomically, and writes any geocoding, address, co-location, or status
anomalies to ``anomaly.csv`` for manual visual inspection.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CSV_PATH = REPO_ROOT / "tokyo_yokohama_jazz_kissa-v3.csv"
DEFAULT_ANOMALY_CSV_PATH = REPO_ROOT / "anomaly.csv"

GSI_API_URL = "https://msearch.gsi.go.jp/address-search/AddressSearch"
USER_AGENT = "kissaten-gsi-geocoder/1.0"
DEFAULT_DELAY_S = 0.15
DEFAULT_TIMEOUT_S = 15.0
DEFAULT_RETRIES = 2
DEFAULT_BACKOFF_S = 0.5
EARTH_RADIUS_M = 6_371_000.0
COORD_DIFF_TOLERANCE_DEG = 1e-6

OUTPUT_FIELDNAMES = (
    "Name",
    "City",
    "Ward",
    "Category",
    "Status",
    "Address",
    "Building_Floor",
    "Latitude",
    "Longitude",
    "Hours",
    "Phone",
    "Website",
    "Notes",
)

ANOMALY_FIELDNAMES = (
    "Row",
    "Name",
    "City",
    "Ward",
    "Severity",
    "Anomaly_Type",
    "Address",
    "JP_Query",
    "GSI_Match_Title",
    "GSI_Precision",
    "Latitude",
    "Longitude",
    "Google_Maps_URL",
    "Details",
)

SEVERITY_RANK = {"High": 0, "Medium": 1, "Low": 2}

WARD_JP: dict[str, str] = {
    "Adachi-ku": "足立区",
    "Bunkyo-ku": "文京区",
    "Chiyoda-ku": "千代田区",
    "Meguro-ku": "目黒区",
    "Nakano-ku": "中野区",
    "Ota-ku": "大田区",
    "Setagaya-ku": "世田谷区",
    "Shibuya-ku": "渋谷区",
    "Shinjuku-ku": "新宿区",
    "Suginami-ku": "杉並区",
    "Taito-ku": "台東区",
    "Kanagawa-ku": "神奈川区",
    "Naka-ku": "中区",
    "Nishi-ku": "西区",
    "Tsurumi-ku": "鶴見区",
    "Tsuzuki-ku": "都筑区",
}

# Direct Japanese street addresses corresponding to each venue's CSV Address.
JP_ADDRESSES: dict[str, str] = {
    "ジャズ喫茶 ALTEC アルテック": "東京都足立区西新井栄町3-10-4",
    "JAZZ - Miles": "東京都世田谷区松原1-37-14",
    "tonlist": "東京都世田谷区北沢1-45-15",
    "Eagle Yotsuya": "東京都新宿区四谷1-8-6",
    "Jazz Nutty": "東京都新宿区西早稲田1-17-4",
    "Eigakan Jazz": "東京都文京区白山5-33-19",
    "Jazz BIGBOY": "東京都千代田区神田神保町1-11",
    "Jazz Olympus!": "東京都千代田区神田小川町3-24",
    "Jammin'": "東京都目黒区柿の木坂1-30-19",
    "Time Out": "東京都目黒区目黒1-6-13",
    "COFFEE JAZZ GENIUS (コーヒージャズ ジニアス)": "東京都中野区本町3-2-10",
    "Rompercicci": "東京都中野区新井1-30-6",
    "Chokuritsuenjin": "東京都大田区西蒲田7-61-8",
    "Cafe Beulmans": "東京都世田谷区成城6-16-5",
    "Jazz Inn Uncle Tom": "東京都世田谷区太子堂1-15-15",
    "Masako: Jazz & Coffee": "東京都世田谷区北沢2-31-2",
    "Ragtime": "東京都世田谷区南烏山5-17-13",
    "Jazz Blues Soul Bar": "東京都渋谷区道玄坂1-17-10",
    "Jazz Union": "東京都渋谷区神宮前4-28-8",
    "渋谷swing": "東京都渋谷区神山町16-4",
    "Gate One": "東京都新宿区高田馬場2-8-3",
    "Jazz Polkadots": "東京都新宿区新宿3-8-2",
    "Jazz SPOT Intro": "東京都新宿区高田馬場2-14-8",
    "Narcissus": "東京都新宿区歌舞伎町1-13-6",
    "Takadanobaba Bar Stereo": "東京都新宿区高田馬場2-8-3",
    "Manhattan": "東京都杉並区阿佐谷北2-2-7",
    "w.jaz": "東京都杉並区西荻南3-7-6",
    "JAZOO": "東京都台東区浅草2-19-5",
    "Soul Trane": "東京都台東区花川戸1-13-16",
    "Tea Time & Jazz Bar SHIZUKA": "東京都台東区西浅草2-25-8",
    "jazz Bar mars": "東京都台東区西浅草2-10-7",
    "Chigusa (Temporary) - ミュージック クロニクル Yokohama（ジャズ喫茶ちぐさ保存会）": "神奈川県横浜市中区常盤町2-10",
    "Bar Bop(バップ)": "神奈川県横浜市神奈川区反町2-14-1",
    "Jazz D-Room": "神奈川県横浜市神奈川区白楽100-5",
    "Downbeat Jazz Cafe": "神奈川県横浜市中区花咲町1-43",
    "Jazz Bar VENUS": "神奈川県横浜市中区太田町2-2-27",
    "Jazz&Coffee MARSHMALLOW": "神奈川県横浜市中区山下町214",
    "MINTON HOUSE": "神奈川県横浜市中区山下町276",
    "MOON JAZZ CAFE": "神奈川県横浜市中区新山下3-14-13",
    "Modern Jazz First": "神奈川県横浜市中区長者町9-140",
    "Shelter People (シェルターピープル)": "神奈川県横浜市中区長者町8-136-8",
    "ジャズバー JAZZY AFTER HOURS 関内馬車道": "神奈川県横浜市中区南仲通3-30-2",
    "BAR Le Jazz": "神奈川県横浜市西区岡野1-13-11",
    "JazzBar・ノーチェイサー (No Chaser)": "神奈川県横浜市鶴見区豊岡町3-28",
    "Tommy's by the Park": "神奈川県横浜市都筑区仲町台1-33-21",
    "Jazz Kissa Chigusa (ジャズ喫茶ちぐさ) - Noge Site [Closed / Rebuilding]": "神奈川県横浜市中区野毛町2-94",
    "初代ジャズ喫茶ちぐさ記念プレート (Original 1933 Chigusa Memorial Plaque)": "神奈川県横浜市中区野毛町1-23-3",
}

# Canonical Japanese query overrides when the raw source CSV address triggers
# a coarse fallback in GSI. Tuple: (trigger_address_substring, canonical_jp, reason).
# Logged to anomaly.csv whenever the source CSV still contains trigger_address_substring.
JP_ADDRESS_OVERRIDES: dict[str, tuple[str, str, str]] = {
    "Jazz Bar VENUS": (
        "2 Chome-2-27",
        "神奈川県横浜市中区太田町2-27",
        (
            "Source CSV address '2 Chome-2-27 Otamachi' repeats chome '2'; raw query "
            "'太田町2-2-27' falls back to chome-only centroid ('太田町二丁目'). "
            "Geocoded via canonical lot query '太田町2-27'; visually verify building "
            "(The Barrel Hidaka Bldg) and optionally fix source CSV address."
        ),
    ),
}

# Intentional WGS84 offsets (delta_lat, delta_lon, reason) for co-located venues
# sharing a building so both markers remain individually clickable in My Maps.
COORDINATE_OFFSETS: dict[str, tuple[float, float, str]] = {
    "Takadanobaba Bar Stereo": (
        0.0,
        0.00003,
        (
            "Co-located on 2F of Sasaki Bldg East with Gate One (1F) at "
            "2 Chome-8-3 Takadanobaba; applied +0.00003 deg (~2.7 m east) longitude "
            "offset so both pins remain individually clickable in Google My Maps."
        ),
    ),
}

FULLWIDTH_TO_ASCII = str.maketrans("０１２３４５６７８９", "0123456789")
KANJI_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
KANJI_CHOME_RE = re.compile(r"([一二三四五六七八九十]+)丁目")
SUBLOT_BANCHI_RE = re.compile(r"番地[０-９0-9]+$")


@dataclass
class GeocodeMatch:
    """Single GSI geocoding outcome for one CSV row."""

    row_num: int
    name: str
    city: str
    ward: str
    status: str
    address: str
    raw_jp: str
    query_jp: str
    raw_lat: float
    raw_lon: float
    final_lat: float
    final_lon: float
    gsi_title: str
    gsi_precision: str
    candidate_count: int
    override_reason: str | None = None
    offset_reason: str | None = None
    existing_lat: float | None = None
    existing_lon: float | None = None
    existing_coord_error: str | None = None


@dataclass
class AnomalyRecord:
    """Single venue flagged for manual visual or metadata inspection."""

    row_num: int
    name: str
    city: str
    ward: str
    severity: str
    anomaly_types: list[str] = field(default_factory=list)
    address: str = ""
    jp_query: str = ""
    gsi_match_title: str = ""
    gsi_precision: str = ""
    latitude: float = 0.0
    longitude: float = 0.0
    details: list[str] = field(default_factory=list)

    def to_csv_row(self) -> dict[str, str]:
        lat_str = f"{self.latitude:.6f}"
        lon_str = f"{self.longitude:.6f}"
        return {
            "Row": str(self.row_num),
            "Name": self.name,
            "City": self.city,
            "Ward": self.ward,
            "Severity": self.severity,
            "Anomaly_Type": ";".join(self.anomaly_types),
            "Address": self.address,
            "JP_Query": self.jp_query,
            "GSI_Match_Title": self.gsi_match_title,
            "GSI_Precision": self.gsi_precision,
            "Latitude": lat_str,
            "Longitude": lon_str,
            "Google_Maps_URL": f"https://www.google.com/maps/search/?api=1&query={lat_str},{lon_str}",
            "Details": " | ".join(self.details),
        }


def _kanji_numeral_to_int(text: str) -> int | None:
    """Convert a simple Japanese kanji numeral (1-99) to an integer."""
    if not text:
        return None
    if text == "十":
        return 10
    if "十" in text:
        parts = text.split("十", maxsplit=1)
        tens = 1 if parts[0] == "" else KANJI_DIGITS.get(parts[0])
        ones = 0 if parts[1] == "" else KANJI_DIGITS.get(parts[1])
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(text) == 1 and text in KANJI_DIGITS:
        return KANJI_DIGITS[text]
    return None


def classify_gsi_precision(gsi_title: str) -> str:
    """Classify the spatial granularity of a GSI Address Search title."""
    if gsi_title.endswith("号"):
        return "building_go"
    if SUBLOT_BANCHI_RE.search(gsi_title):
        return "lot_banchi_sub"
    if gsi_title.endswith("番地"):
        return "lot_banchi"
    if gsi_title.endswith("番"):
        return "block_ban"
    if gsi_title.endswith("丁目"):
        return "chome"
    return "other"


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in meters between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def extract_address_numbers(address_text: str) -> list[str]:
    """Extract normalized ASCII address number components from a Japanese address."""
    normalized = address_text.translate(FULLWIDTH_TO_ASCII)

    def _replace_chome(match: re.Match[str]) -> str:
        val = _kanji_numeral_to_int(match.group(1))
        return f"{val}丁目" if val is not None else match.group(0)

    normalized = KANJI_CHOME_RE.sub(_replace_chome, normalized)
    return re.findall(r"\d+", normalized)


def expected_jp_prefix(city: str, ward: str) -> str | None:
    """Return expected Japanese prefecture + ward prefix for sanity checks."""
    ward_jp = WARD_JP.get(ward)
    if not ward_jp:
        return None
    city_lower = city.lower()
    if "tokyo" in city_lower:
        return f"東京都{ward_jp}"
    if "yokohama" in city_lower:
        return f"神奈川県横浜市{ward_jp}"
    return None


def query_gsi(
    jp_addr: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    retries: int = DEFAULT_RETRIES,
    backoff_s: float = DEFAULT_BACKOFF_S,
) -> list[dict[str, Any]]:
    """Query Japan's GSI Address Search API and return parsed GeoJSON features."""
    url = f"{GSI_API_URL}?{urllib.parse.urlencode({'q': jp_addr})}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    payload: str | None = None
    max_attempts = retries + 1
    for attempt in range(max_attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                payload = resp.read().decode("utf-8")
            break
        except urllib.error.HTTPError as exc:
            retryable = exc.code in {429, 500, 502, 503, 504}
            if retryable and attempt + 1 < max_attempts:
                if backoff_s > 0.0:
                    time.sleep(backoff_s * (2**attempt))
                continue
            raise RuntimeError(f"GSI API request failed for {jp_addr!r}: {exc}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt + 1 < max_attempts:
                if backoff_s > 0.0:
                    time.sleep(backoff_s * (2**attempt))
                continue
            raise RuntimeError(f"GSI API request failed for {jp_addr!r}: {exc}") from exc
        except UnicodeDecodeError as exc:
            raise RuntimeError(f"GSI API returned non-UTF-8 response for {jp_addr!r}: {exc}") from exc

    assert payload is not None
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"GSI API returned invalid JSON for {jp_addr!r}: {exc}") from exc

    if not isinstance(data, list):
        raise TypeError(
            f"GSI API returned unexpected payload type for {jp_addr!r}: {type(data).__name__}"
        )
    return data


def _has_valid_geometry(feature: Any) -> bool:
    """Return True if feature has finite in-range WGS84 coordinates."""
    if not isinstance(feature, dict):
        return False
    geometry = feature.get("geometry")
    coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
    if not isinstance(coords, list) or len(coords) < 2:
        return False
    raw_lon, raw_lat = coords[0], coords[1]
    if (
        isinstance(raw_lon, bool)
        or isinstance(raw_lat, bool)
        or not isinstance(raw_lon, (int, float))
        or not isinstance(raw_lat, (int, float))
    ):
        return False
    lon, lat = float(raw_lon), float(raw_lat)
    return (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90.0 <= lat <= 90.0
        and -180.0 <= lon <= 180.0
    )


def _select_best_candidate(
    candidates: list[dict[str, Any]],
    *,
    query_jp: str,
    city: str,
    ward: str,
) -> dict[str, Any]:
    """Select the highest-fidelity GSI feature matching the expected ward and numbers."""
    prefix = expected_jp_prefix(city, ward)
    query_nums = extract_address_numbers(query_jp)
    precision_rank = {
        "building_go": 4,
        "lot_banchi_sub": 4,
        "lot_banchi": 3,
        "block_ban": 2,
        "chome": 1,
        "other": 0,
    }

    def _score(feature: dict[str, Any]) -> tuple[int, int, int, int]:
        valid_geom = 1 if _has_valid_geometry(feature) else 0
        props = feature.get("properties") if isinstance(feature, dict) else None
        title = str(props.get("title", "")) if isinstance(props, dict) else ""
        prefix_ok = 1 if (prefix and title.startswith(prefix)) else 0
        exact_nums = 1 if extract_address_numbers(title) == query_nums else 0
        prec = precision_rank[classify_gsi_precision(title)]
        return (valid_geom, prefix_ok, exact_nums, prec)

    return max(candidates, key=_score)


def _extract_feature_coords(feature: dict[str, Any], label: str) -> tuple[float, float, str]:
    """Validate and unpack (lat, lon, title) from a GSI GeoJSON feature."""
    if not isinstance(feature, dict):
        raise TypeError(f"GSI feature for {label!r} must be a dict, got {type(feature).__name__}.")
    geometry = feature.get("geometry")
    coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
    if not isinstance(coords, list) or len(coords) < 2:
        raise RuntimeError(f"GSI feature for {label!r} missing valid coordinates: {feature!r}")
    raw_lon, raw_lat = coords[0], coords[1]
    if (
        isinstance(raw_lon, bool)
        or isinstance(raw_lat, bool)
        or not isinstance(raw_lon, (int, float))
        or not isinstance(raw_lat, (int, float))
    ):
        raise TypeError(
            f"GSI feature for {label!r} has non-numeric coordinates: ({raw_lat!r}, {raw_lon!r})"
        )
    lon = float(raw_lon)
    lat = float(raw_lat)
    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise RuntimeError(
            f"GSI feature for {label!r} returned non-finite coordinates: ({lat}, {lon})"
        )
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise RuntimeError(
            f"GSI feature for {label!r} returned out-of-range coordinates: ({lat}, {lon})"
        )
    props = feature.get("properties")
    title = str(props.get("title", "")) if isinstance(props, dict) else ""
    return lat, lon, title


def _raise_severity(current: str, candidate: str) -> str:
    return candidate if SEVERITY_RANK[candidate] < SEVERITY_RANK[current] else current


def detect_anomalies(
    matches: list[GeocodeMatch],
    *,
    check_existing_coords: bool = False,
) -> list[AnomalyRecord]:
    """Identify geocoding, address, co-location, and status anomalies for review."""
    colocated_groups: dict[tuple[float, float], list[GeocodeMatch]] = defaultdict(list)
    for match in matches:
        colocated_groups[(round(match.raw_lat, 6), round(match.raw_lon, 6))].append(match)

    final_coord_groups: dict[tuple[float, float], list[GeocodeMatch]] = defaultdict(list)
    for match in matches:
        final_coord_groups[(round(match.final_lat, 6), round(match.final_lon, 6))].append(match)

    anomalies: list[AnomalyRecord] = []

    for match in matches:
        types: list[str] = []
        details: list[str] = []
        severity = "Low"

        # 1. Expected prefecture/ward sanity check
        prefix = expected_jp_prefix(match.city, match.ward)
        if prefix and not match.gsi_title.startswith(prefix):
            types.append("gsi_ward_mismatch")
            details.append(
                f"Expected GSI title prefix '{prefix}' for {match.city} / {match.ward}, "
                f"but got '{match.gsi_title}'."
            )
            severity = _raise_severity(severity, "High")

        # 2. Canonical address override (source CSV discrepancy)
        if match.override_reason:
            types.append("address_format_override")
            details.append(match.override_reason)
            severity = _raise_severity(severity, "High")

        # 3. Multiple GSI candidates
        if match.candidate_count > 1:
            types.append("gsi_multiple_candidates")
            details.append(
                f"GSI returned {match.candidate_count} candidates for '{match.query_jp}'; "
                f"selected '{match.gsi_title}'."
            )
            severity = _raise_severity(severity, "Medium")

        # 4. GSI precision / number comparison
        query_nums = extract_address_numbers(match.query_jp)
        title_nums = extract_address_numbers(match.gsi_title)
        prefix_nums_match = (
            len(title_nums) <= len(query_nums) and query_nums[: len(title_nums)] == title_nums
        )

        if not prefix_nums_match:
            types.append("gsi_number_mismatch")
            details.append(
                f"Address numbers in query ({query_nums}) do not match GSI result "
                f"'{match.gsi_title}' ({title_nums})."
            )
            severity = _raise_severity(severity, "High")
        elif match.gsi_precision in {"chome", "other"}:
            types.append("gsi_precision_fallback_chome")
            details.append(
                f"GSI fell back to coarse '{match.gsi_precision}' match ('{match.gsi_title}') "
                f"for '{match.query_jp}'; verify exact building on map."
            )
            severity = _raise_severity(severity, "High")
        elif match.gsi_precision == "block_ban":
            if len(query_nums) > len(title_nums):
                dropped = "-".join(query_nums[len(title_nums) :])
                types.append("gsi_precision_fallback_ban")
                details.append(
                    f"Source query '{match.query_jp}' includes building number '-{dropped}', "
                    f"but GSI fell back to block centroid '{match.gsi_title}' (番); "
                    f"pin may drift within the block."
                )
            else:
                types.append("source_address_block_only")
                details.append(
                    f"Source address omits building number (号); GSI matched block centroid "
                    f"'{match.gsi_title}' (番). Visually verify exact building entrance."
                )
            severity = _raise_severity(severity, "High")
        elif match.gsi_precision == "lot_banchi":
            if len(query_nums) > len(title_nums):
                dropped = "-".join(query_nums[len(title_nums) :])
                types.append("gsi_precision_fallback_banchi")
                details.append(
                    f"Source query '{match.query_jp}' includes sub-lot '-{dropped}', "
                    f"but GSI matched parent lot '{match.gsi_title}' (番地); "
                    f"visually verify exact building."
                )
                severity = _raise_severity(severity, "Medium")
            else:
                types.append("source_address_lot_only")
                details.append(
                    f"Lot-numbered (番地) address without sub-lot/building number; "
                    f"GSI matched lot centroid '{match.gsi_title}'."
                )
                severity = _raise_severity(severity, "Low")
        elif query_nums != title_nums:
            types.append("gsi_number_mismatch")
            details.append(
                f"Address numbers in query ({query_nums}) differ from GSI match "
                f"'{match.gsi_title}' ({title_nums})."
            )
            severity = _raise_severity(severity, "High")

        # 5. Co-located venue / synthetic pin offset detection
        raw_peers = [
            peer for peer in colocated_groups[(round(match.raw_lat, 6), round(match.raw_lon, 6))]
            if peer.row_num != match.row_num
        ]
        final_peers = [
            peer for peer in final_coord_groups[(round(match.final_lat, 6), round(match.final_lon, 6))]
            if peer.row_num != match.row_num
        ]

        if final_peers:
            peer_desc = ", ".join(f"row {p.row_num} ({p.name})" for p in final_peers)
            types.append("colocated_unshifted_overlap")
            details.append(f"Final coordinates still overlap identically with {peer_desc}.")
            severity = _raise_severity(severity, "High")
        elif match.offset_reason:
            types.append("colocated_pin_offset")
            details.append(match.offset_reason)
            severity = _raise_severity(severity, "Medium")
        elif raw_peers:
            peer_desc = ", ".join(f"row {p.row_num} ({p.name})" for p in raw_peers)
            types.append("colocated_venue_reference")
            details.append(
                f"Shares exact building coordinates with {peer_desc}; keeps unshifted GSI "
                f"pin while partner venue is offset slightly for My Maps clickability."
            )
            severity = _raise_severity(severity, "Medium")

        # 6. Non-standard operating status
        if match.status != "Open":
            types.append("non_standard_status")
            details.append(
                f"Operating status is '{match.status}' (not regular 'Open'); "
                f"verify current status/hours before visiting."
            )
            severity = _raise_severity(severity, "Low")

        # 7. Existing CSV coordinates vs GSI-derived coordinates (when not overwriting CSV)
        report_lat = match.final_lat
        report_lon = match.final_lon
        if check_existing_coords:
            if match.existing_coord_error:
                types.append("csv_coordinate_invalid")
                details.append(match.existing_coord_error)
                severity = _raise_severity(severity, "High")
            elif match.existing_lat is not None and match.existing_lon is not None:
                if (
                    abs(match.existing_lat - match.final_lat) > COORD_DIFF_TOLERANCE_DEG
                    or abs(match.existing_lon - match.final_lon) > COORD_DIFF_TOLERANCE_DEG
                ):
                    dist_m = _haversine_m(
                        match.existing_lat,
                        match.existing_lon,
                        match.final_lat,
                        match.final_lon,
                    )
                    types.append("csv_coordinate_differs_from_gsi")
                    details.append(
                        f"Existing CSV coordinates ({match.existing_lat:.6f}, {match.existing_lon:.6f}) "
                        f"differ from GSI-derived ({match.final_lat:.6f}, {match.final_lon:.6f}) "
                        f"by {dist_m:.2f} m."
                    )
                    severity = _raise_severity(severity, "Medium")
                    report_lat = match.existing_lat
                    report_lon = match.existing_lon

        if types:
            anomalies.append(
                AnomalyRecord(
                    row_num=match.row_num,
                    name=match.name,
                    city=match.city,
                    ward=match.ward,
                    severity=severity,
                    anomaly_types=types,
                    address=match.address,
                    jp_query=match.query_jp,
                    gsi_match_title=match.gsi_title,
                    gsi_precision=match.gsi_precision,
                    latitude=report_lat,
                    longitude=report_lon,
                    details=details,
                )
            )

    anomalies.sort(key=lambda rec: (SEVERITY_RANK[rec.severity], rec.row_num))
    return anomalies


def _default_file_mode() -> int:
    """Return the process umask-adjusted default mode for newly created regular files."""
    umask = os.umask(0o022)
    os.umask(umask)
    return 0o666 & ~umask


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    """Write bytes atomically while preserving existing permissions (or standard umask mode)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    target_mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else _default_file_mode()
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _write_csv_atomic(path: Path, fieldnames: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    """Write an RFC 4180 UTF-8 (no BOM, LF) CSV file atomically."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(fieldnames), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    _write_bytes_atomic(path, buf.getvalue().encode("utf-8"))


def _parse_existing_coords(row: dict[str, str]) -> tuple[float | None, float | None, str | None]:
    """Parse optional Latitude/Longitude columns already present in the input CSV."""
    if "Latitude" not in row and "Longitude" not in row:
        return None, None, None
    raw_lat = row.get("Latitude", "").strip()
    raw_lon = row.get("Longitude", "").strip()
    if not raw_lat and not raw_lon:
        return None, None, None
    if not raw_lat or not raw_lon:
        return None, None, (
            f"Incomplete existing CSV coordinates: Latitude={raw_lat!r}, Longitude={raw_lon!r}."
        )
    try:
        lat = float(raw_lat)
        lon = float(raw_lon)
    except ValueError:
        return None, None, (
            f"Non-numeric existing CSV coordinates: Latitude={raw_lat!r}, Longitude={raw_lon!r}."
        )
    if not (math.isfinite(lat) and math.isfinite(lon)) or not (
        -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0
    ):
        return None, None, (
            f"Out-of-range existing CSV coordinates: ({raw_lat!r}, {raw_lon!r})."
        )
    return lat, lon, None


def _load_cached_responses(cache_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Load cached GSI API responses keyed by query_jp."""
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(
            f"Cache JSON {cache_path} must be an object mapping query_jp -> feature list."
        )
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, list):
            raise TypeError(
                f"Cache JSON {cache_path} entry {key!r} must map string query -> list of features."
            )
    return data


def geocode_dataset(
    input_csv: Path,
    *,
    output_csv: Path | None = None,
    anomaly_csv: Path | None = DEFAULT_ANOMALY_CSV_PATH,
    from_cache_json: Path | None = None,
    save_cache_json: Path | None = None,
    dry_run: bool = False,
    anomaly_only: bool = False,
    delay_s: float = DEFAULT_DELAY_S,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    retries: int = DEFAULT_RETRIES,
) -> tuple[list[GeocodeMatch], list[AnomalyRecord]]:
    """Geocode all rows in input_csv, optionally write updated CSV and anomaly.csv."""
    if not math.isfinite(delay_s) or delay_s < 0.0:
        raise ValueError(f"delay_s must be finite and >= 0 (got {delay_s!r}).")
    if not math.isfinite(timeout_s) or timeout_s <= 0.0:
        raise ValueError(f"timeout_s must be finite and > 0 (got {timeout_s!r}).")
    if retries < 0:
        raise ValueError(f"retries must be >= 0 (got {retries!r}).")
    if anomaly_only and output_csv is not None:
        raise ValueError("--output cannot be combined with --anomaly-only.")
    if not input_csv.is_file():
        raise FileNotFoundError(f"Input CSV not found: {input_csv}")

    with input_csv.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "Name" not in reader.fieldnames:
            raise ValueError(f"Input CSV missing required 'Name' header column: {input_csv}")
        expected_cols = len(reader.fieldnames)
        rows: list[dict[str, str]] = []
        for row_num, raw_row in enumerate(reader, start=2):
            if None in raw_row or any(val is None for val in raw_row.values()):
                raise ValueError(
                    f"Row {row_num} in {input_csv} has a column count mismatch "
                    f"(expected {expected_cols} columns)."
                )
            rows.append(raw_row)

    if not rows:
        raise ValueError(f"Input CSV contains no data rows: {input_csv}")

    missing_names = [row["Name"] for row in rows if row.get("Name", "") not in JP_ADDRESSES]
    if missing_names:
        raise KeyError(
            "Venue(s) missing from JP_ADDRESSES mapping: " + ", ".join(repr(n) for n in missing_names)
        )

    cached_responses: dict[str, list[dict[str, Any]]] | None = None
    if from_cache_json is not None:
        cached_responses = _load_cached_responses(from_cache_json)

    session_cache: dict[str, list[dict[str, Any]]] = {}
    matches: list[GeocodeMatch] = []
    enriched_rows: list[dict[str, str]] = []

    for idx, row in enumerate(rows, start=2):
        name = row["Name"]
        address = row.get("Address", "")
        raw_jp = JP_ADDRESSES[name]
        override = JP_ADDRESS_OVERRIDES.get(name)
        if override:
            trigger_substr, canonical_jp, reason = override
            query_jp = canonical_jp
            override_reason = reason if trigger_substr in address else None
        else:
            query_jp = raw_jp
            override_reason = None

        if cached_responses is not None:
            if query_jp not in cached_responses:
                raise KeyError(f"Cached JSON {from_cache_json} missing query {query_jp!r} for {name!r}.")
            candidates = cached_responses[query_jp]
            session_cache[query_jp] = candidates
        elif query_jp in session_cache:
            candidates = session_cache[query_jp]
        else:
            candidates = query_gsi(query_jp, timeout_s=timeout_s, retries=retries)
            session_cache[query_jp] = candidates
            if delay_s > 0.0 and idx - 1 < len(rows):
                time.sleep(delay_s)

        if not candidates:
            raise RuntimeError(f"Row {idx} ({name}): GSI returned 0 matches for {query_jp!r}.")

        best = _select_best_candidate(
            candidates,
            query_jp=query_jp,
            city=row.get("City", ""),
            ward=row.get("Ward", ""),
        )
        raw_lat, raw_lon, gsi_title = _extract_feature_coords(best, name)

        offset = COORDINATE_OFFSETS.get(name)
        delta_lat, delta_lon, offset_reason = offset if offset else (0.0, 0.0, None)
        final_lat = raw_lat + delta_lat
        final_lon = raw_lon + delta_lon
        existing_lat, existing_lon, existing_coord_error = _parse_existing_coords(row)

        match = GeocodeMatch(
            row_num=idx,
            name=name,
            city=row.get("City", ""),
            ward=row.get("Ward", ""),
            status=row.get("Status", ""),
            address=address,
            raw_jp=raw_jp,
            query_jp=query_jp,
            raw_lat=raw_lat,
            raw_lon=raw_lon,
            final_lat=final_lat,
            final_lon=final_lon,
            gsi_title=gsi_title,
            gsi_precision=classify_gsi_precision(gsi_title),
            candidate_count=len(candidates),
            override_reason=override_reason,
            offset_reason=offset_reason,
            existing_lat=existing_lat,
            existing_lon=existing_lon,
            existing_coord_error=existing_coord_error,
        )
        matches.append(match)

        building_floor = row.get("Building_Floor", row.get("Building / Floor", ""))
        enriched_rows.append(
            {
                "Name": row.get("Name", ""),
                "City": row.get("City", ""),
                "Ward": row.get("Ward", ""),
                "Category": row.get("Category", ""),
                "Status": row.get("Status", ""),
                "Address": address,
                "Building_Floor": building_floor,
                "Latitude": f"{final_lat:.6f}",
                "Longitude": f"{final_lon:.6f}",
                "Hours": row.get("Hours", ""),
                "Phone": row.get("Phone", ""),
                "Website": row.get("Website", ""),
                "Notes": row.get("Notes", ""),
            }
        )

    anomalies = detect_anomalies(matches, check_existing_coords=(anomaly_only or dry_run))

    if save_cache_json is not None and not dry_run:
        cache_bytes = (json.dumps(session_cache, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        _write_bytes_atomic(save_cache_json, cache_bytes)

    if not dry_run:
        if not anomaly_only:
            target_csv = output_csv if output_csv is not None else input_csv
            _write_csv_atomic(target_csv, OUTPUT_FIELDNAMES, enriched_rows)
        if anomaly_csv is not None:
            _write_csv_atomic(
                anomaly_csv,
                ANOMALY_FIELDNAMES,
                [rec.to_csv_row() for rec in anomalies],
            )

    return matches, anomalies


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Geocode Tokyo & Yokohama jazz kissa CSV via Japan's GSI Address Search API "
            "and export anomalies to anomaly.csv for manual visual inspection."
        )
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_CSV_PATH,
        help=f"Input CSV file path (default: {DEFAULT_CSV_PATH.name} in repo root).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output CSV path (default: update --csv in place unless --dry-run or --anomaly-only).",
    )
    parser.add_argument(
        "--anomaly-csv",
        type=Path,
        default=DEFAULT_ANOMALY_CSV_PATH,
        help=f"Output path for anomalies CSV (default: {DEFAULT_ANOMALY_CSV_PATH.name} in repo root).",
    )
    parser.add_argument(
        "--from-cache-json",
        type=Path,
        default=None,
        help="Optional JSON cache file of GSI responses (runs offline without API calls).",
    )
    parser.add_argument(
        "--save-cache-json",
        type=Path,
        default=None,
        help="Optional path to save raw GSI API responses as JSON for offline reuse.",
    )
    parser.add_argument(
        "--anomaly-only",
        action="store_true",
        help="Only write anomaly.csv without modifying the main dataset CSV.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Query GSI and print summary without writing any files.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY_S,
        metavar="SECONDS",
        help=f"Polite delay in seconds between live GSI API requests (default: {DEFAULT_DELAY_S}).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        metavar="SECONDS",
        help=f"HTTP timeout in seconds per GSI API request (default: {DEFAULT_TIMEOUT_S}).",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=DEFAULT_RETRIES,
        metavar="COUNT",
        help=f"Retry count for transient GSI API errors (default: {DEFAULT_RETRIES}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        matches, anomalies = geocode_dataset(
            args.csv,
            output_csv=args.output,
            anomaly_csv=args.anomaly_csv,
            from_cache_json=args.from_cache_json,
            save_cache_json=args.save_cache_json,
            dry_run=args.dry_run,
            anomaly_only=args.anomaly_only,
            delay_s=args.delay,
            timeout_s=args.timeout,
            retries=args.retries,
        )
    except (
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        OSError,
        csv.Error,
        json.JSONDecodeError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    counts_by_severity = {
        sev: sum(1 for rec in anomalies if rec.severity == sev) for sev in ("High", "Medium", "Low")
    }
    mode = "DRY-RUN" if args.dry_run else "DONE"
    print(
        f"{mode}: geocoded {len(matches)}/{len(matches)} venues via GSI; "
        f"flagged {len(anomalies)} anomalies "
        f"(High={counts_by_severity['High']}, Medium={counts_by_severity['Medium']}, "
        f"Low={counts_by_severity['Low']})."
    )
    if not args.dry_run:
        if not args.anomaly_only:
            target = args.output if args.output is not None else args.csv
            print(f"  Updated dataset : {target}")
        if args.anomaly_csv is not None:
            print(f"  Wrote anomalies : {args.anomaly_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
