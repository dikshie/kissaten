#!/usr/bin/env python3
"""Validate a CSV file for Google My Maps compatibility.

Checks encoding, RFC 4180 structure, Google My Maps size/cell limits,
header safety, WGS84 coordinate validity, Tokyo/Yokohama regional bounds,
stacked/overlapping pin distance, required fields, and website URL syntax.
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

MAX_FILE_BYTES = 40 * 1024 * 1024  # 40 MB Google My Maps upload limit
MAX_ROWS = 2_000  # Google My Maps per-layer feature limit
MAX_COLUMNS = 50  # Google My Maps column limit
MAX_CELLS = 20_000  # Safe total cell ceiling for My Maps imports
MAX_HEADER_LEN = 64
FORBIDDEN_HEADER_CHARS = set("<>|\\{}/")
REQUIRED_COLUMNS = ("Name", "Address", "Latitude", "Longitude")
DEFAULT_MIN_PIN_DISTANCE_M = 1.0  # Pins closer than 1 m overlap visually in My Maps
EARTH_RADIUS_M = 6_371_000.0

# Greater Tokyo 23-ku & Yokohama WGS84 bounding box
REGION_LAT_MIN = 35.30
REGION_LAT_MAX = 35.85
REGION_LON_MIN = 139.45
REGION_LON_MAX = 139.95

DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
HOSTNAME_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
TLD_RE = re.compile(r"^(?:[a-z]{2,}|xn--[a-z0-9-]{2,})$")
EXTRA_CONTROL_CHARS = frozenset({"\u0085", "\u2028", "\u2029", "\ufeff"})


@dataclass
class ValidationResult:
    """Aggregated validation outcome for a CSV file."""

    path: Path
    row_count: int = 0
    column_count: int = 0
    total_cells: int = 0
    file_bytes: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _has_control_chars(value: str) -> bool:
    """Return True if value contains embedded newlines, control chars, or stray BOM."""
    for ch in value:
        code = ord(ch)
        if code < 0x20 or 0x7F <= code <= 0x9F or ch in EXTRA_CONTROL_CHARS:
            return True
    return False


def _is_valid_http_url(url: str) -> bool:
    """Return True if url is a syntactically valid public http(s) URL."""
    if any(ch.isspace() for ch in url) or _has_control_chars(url):
        return False
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not host:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if ":" in parsed.netloc:
        _, _, port_part = parsed.netloc.rpartition(":")
        if not port_part.isdigit():
            return False
    if port is not None and not (1 <= port <= 65535):
        return False
    if len(host) > 253:
        return False
    labels = host.split(".")
    if len(labels) < 2:
        return False
    if not all(HOSTNAME_LABEL_RE.match(label) for label in labels):
        return False
    return bool(TLD_RE.match(labels[-1]))


def _parse_coordinate(raw: str, label: str, row_num: int, errors: list[str]) -> float | None:
    """Parse a finite decimal coordinate string (strict standard decimal syntax)."""
    if not raw or raw != raw.strip() or not DECIMAL_RE.match(raw):
        errors.append(f"Row {row_num}: {label} is not a valid decimal number ({raw!r}).")
        return None
    value = float(raw)
    if not math.isfinite(value):
        errors.append(f"Row {row_num}: {label} must be finite ({raw!r}).")
        return None
    return value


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


def _detect_overlapping_pins(
    points: list[tuple[int, str, float, float]],
    min_distance_m: float,
    errors: list[str],
) -> None:
    """Flag exact duplicate coordinates or pairs closer than min_distance_m."""
    exact_map: dict[tuple[float, float], list[tuple[int, str]]] = defaultdict(list)
    for row_num, name, lat, lon in points:
        exact_map[(lat, lon)].append((row_num, name))

    for (lat_val, lon_val), entries in sorted(exact_map.items()):
        if len(entries) > 1:
            joined = ", ".join(f"row {r} ({n})" for r, n in entries)
            errors.append(
                f"Duplicate stacked coordinates ({lat_val:.6f}, {lon_val:.6f}): {joined}."
            )

    if min_distance_m <= 0.0 or len(points) < 2:
        return

    # 3D ECEF spatial hash: chord distance <= great-circle distance, so any pair
    # within min_distance_m is guaranteed to fall within a 3x3x3 neighbor cell
    # anywhere on Earth (including poles and the antimeridian).
    cell_m = max(min_distance_m, 1e-6)
    grid: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for idx, (_, _, lat, lon) in enumerate(points):
        phi = math.radians(lat)
        lam = math.radians(lon)
        cos_phi = math.cos(phi)
        x = EARTH_RADIUS_M * cos_phi * math.cos(lam)
        y = EARTH_RADIUS_M * cos_phi * math.sin(lam)
        z = EARTH_RADIUS_M * math.sin(phi)
        grid[(math.floor(x / cell_m), math.floor(y / cell_m), math.floor(z / cell_m))].append(idx)

    close_pairs: dict[tuple[int, int], tuple[int, str, int, str, float]] = {}
    for (gx, gy, gz), bucket in grid.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    neighbors = grid.get((gx + dx, gy + dy, gz + dz))
                    if not neighbors:
                        continue
                    for i in bucket:
                        for j in neighbors:
                            if j <= i:
                                continue
                            pair = (i, j)
                            if pair in close_pairs:
                                continue
                            r1, n1, lat1, lon1 = points[i]
                            r2, n2, lat2, lon2 = points[j]
                            if lat1 == lat2 and lon1 == lon2:
                                continue  # Already reported as exact duplicate
                            dist = _haversine_m(lat1, lon1, lat2, lon2)
                            if dist < min_distance_m:
                                close_pairs[pair] = (r1, n1, r2, n2, dist)

    for r1, n1, r2, n2, dist in sorted(close_pairs.values(), key=lambda item: (item[0], item[2])):
        errors.append(
            f"Overlapping pins too close ({dist:.2f} m < {min_distance_m:.2f} m): "
            f"row {r1} ({n1}) and row {r2} ({n2})."
        )


def validate_csv(
    path: Path,
    *,
    check_region_bounds: bool = True,
    min_pin_distance_m: float = DEFAULT_MIN_PIN_DISTANCE_M,
) -> ValidationResult:
    """Validate a CSV file against Google My Maps compatibility rules."""
    result = ValidationResult(path=path)

    if not math.isfinite(min_pin_distance_m) or min_pin_distance_m < 0.0:
        result.errors.append(
            f"min_pin_distance_m must be a finite non-negative number (got {min_pin_distance_m!r})."
        )
        return result

    if not path.is_file():
        result.errors.append(f"File not found or not a regular file: {path}")
        return result

    try:
        result.file_bytes = path.stat().st_size
    except OSError as exc:
        result.errors.append(f"Cannot stat file {path}: {exc}")
        return result

    if result.file_bytes == 0:
        result.errors.append("File is empty (0 bytes).")
        return result

    if result.file_bytes > MAX_FILE_BYTES:
        result.errors.append(
            f"File size {result.file_bytes:,} bytes exceeds Google My Maps 40 MB limit."
        )
        return result

    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        result.errors.append(f"Cannot read file {path}: {exc}")
        return result
    result.file_bytes = len(raw_bytes)

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        result.errors.append("File starts with a UTF-8 BOM (\\xef\\xbb\\xbf); use UTF-8 without BOM.")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        result.errors.append(f"File is not valid UTF-8: {exc}")
        return result

    try:
        all_rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        result.errors.append(f"RFC 4180 CSV parse error: {exc}")
        return result

    if not all_rows:
        result.errors.append("CSV contains no rows.")
        return result

    headers = all_rows[0]
    data_rows = all_rows[1:]
    result.column_count = len(headers)
    result.row_count = len(data_rows)
    result.total_cells = sum(len(row) for row in all_rows)

    if result.column_count == 0:
        result.errors.append("Header row is empty.")
        return result

    if result.column_count > MAX_COLUMNS:
        result.errors.append(
            f"Column count ({result.column_count}) exceeds Google My Maps limit ({MAX_COLUMNS})."
        )

    if result.row_count == 0:
        result.errors.append("CSV contains a header row but no data rows.")
        return result

    if result.row_count > MAX_ROWS:
        result.errors.append(
            f"Data row count ({result.row_count:,}) exceeds Google My Maps limit ({MAX_ROWS:,})."
        )

    if result.total_cells > MAX_CELLS:
        result.errors.append(
            f"Total cell count ({result.total_cells:,}) exceeds safe limit ({MAX_CELLS:,})."
        )

    # Validate headers
    seen_headers: set[str] = set()
    seen_headers_ci: set[str] = set()
    for col_idx, header in enumerate(headers, start=1):
        if not header or header != header.strip():
            result.errors.append(
                f"Header column {col_idx} is empty or has surrounding whitespace ({header!r})."
            )
        if len(header) > MAX_HEADER_LEN:
            result.errors.append(
                f"Header {header!r} length ({len(header)}) exceeds {MAX_HEADER_LEN} characters."
            )
        bad_chars = sorted(FORBIDDEN_HEADER_CHARS.intersection(header))
        if bad_chars:
            result.errors.append(
                f"Header {header!r} contains unsafe characters: {''.join(bad_chars)!r}."
            )
        if _has_control_chars(header):
            result.errors.append(f"Header {header!r} contains control characters or newlines.")
        if header in seen_headers:
            result.errors.append(f"Duplicate header name: {header!r}.")
        elif header.lower() in seen_headers_ci:
            result.errors.append(f"Case-insensitive duplicate header name: {header!r}.")
        seen_headers.add(header)
        seen_headers_ci.add(header.lower())

    missing_required = [col for col in REQUIRED_COLUMNS if col not in seen_headers]
    if missing_required:
        result.errors.append(f"Missing required column(s): {', '.join(missing_required)}.")
        return result

    col_index: dict[str, int] = {}
    for idx, name in enumerate(headers):
        col_index.setdefault(name, idx)

    valid_points: list[tuple[int, str, float, float]] = []

    for row_num, row in enumerate(data_rows, start=2):
        if len(row) != result.column_count:
            result.errors.append(
                f"Row {row_num}: expected {result.column_count} columns, found {len(row)}."
            )
            continue

        for col_idx, cell in enumerate(row):
            if _has_control_chars(cell):
                result.errors.append(
                    f"Row {row_num}, column {headers[col_idx]!r}: contains embedded newline or control character."
                )

        name = row[col_index["Name"]]
        address = row[col_index["Address"]]
        if not name.strip():
            result.errors.append(f"Row {row_num}: Name is empty.")
        if not address.strip():
            result.errors.append(f"Row {row_num}: Address is empty.")

        lat = _parse_coordinate(row[col_index["Latitude"]], "Latitude", row_num, result.errors)
        lon = _parse_coordinate(row[col_index["Longitude"]], "Longitude", row_num, result.errors)

        lat_valid = False
        lon_valid = False
        if lat is not None:
            if not (-90.0 <= lat <= 90.0):
                result.errors.append(
                    f"Row {row_num} ({name}): Latitude {lat} out of WGS84 range [-90, 90]."
                )
            else:
                lat_valid = True
                if check_region_bounds:
                    if not (REGION_LAT_MIN <= lat <= REGION_LAT_MAX):
                        result.errors.append(
                            f"Row {row_num} ({name}): Latitude {lat:.6f} outside Tokyo/Yokohama "
                            f"bounds [{REGION_LAT_MIN}-{REGION_LAT_MAX}]."
                        )
                    if "City" in col_index:
                        city = row[col_index["City"]].lower()
                        if "tokyo" in city and lat < 35.50:
                            result.errors.append(
                                f"Row {row_num} ({name}): Tokyo venue latitude {lat:.6f} looks too far south."
                            )
                        elif "yokohama" in city and lat > 35.60:
                            result.errors.append(
                                f"Row {row_num} ({name}): Yokohama venue latitude {lat:.6f} looks too far north."
                            )

        if lon is not None:
            if not (-180.0 <= lon <= 180.0):
                result.errors.append(
                    f"Row {row_num} ({name}): Longitude {lon} out of WGS84 range [-180, 180]."
                )
            else:
                lon_valid = True
                if check_region_bounds and not (REGION_LON_MIN <= lon <= REGION_LON_MAX):
                    result.errors.append(
                        f"Row {row_num} ({name}): Longitude {lon:.6f} outside Tokyo/Yokohama "
                        f"bounds [{REGION_LON_MIN}-{REGION_LON_MAX}]."
                    )

        if lat_valid and lon_valid and lat is not None and lon is not None:
            valid_points.append((row_num, name, lat, lon))

        for url_col in ("Website", "Google_Maps_URL"):
            if url_col in col_index:
                url_val = row[col_index[url_col]]
                if url_val and not _is_valid_http_url(url_val):
                    result.errors.append(
                        f"Row {row_num} ({name}): invalid {url_col} URL ({url_val!r})."
                    )

    _detect_overlapping_pins(valid_points, min_pin_distance_m, result.errors)

    return result


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate a CSV file for Google My Maps import compatibility."
    )
    parser.add_argument("csv_file", type=Path, help="Path to the CSV file to validate.")
    parser.add_argument(
        "--global-bounds",
        action="store_true",
        help="Check global WGS84 bounds only (skip Tokyo/Yokohama regional bounding box check).",
    )
    parser.add_argument(
        "--min-pin-distance",
        type=float,
        default=DEFAULT_MIN_PIN_DISTANCE_M,
        metavar="METERS",
        help=(
            f"Minimum allowed distance in meters between distinct pins "
            f"(default: {DEFAULT_MIN_PIN_DISTANCE_M}; use 0 for exact duplicates only)."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    result = validate_csv(
        args.csv_file,
        check_region_bounds=not args.global_bounds,
        min_pin_distance_m=args.min_pin_distance,
    )

    if result.ok:
        print(
            f"PASS: {result.path} — {result.row_count} rows, {result.column_count} columns, "
            f"{result.total_cells} cells, {result.file_bytes:,} bytes, 0 errors."
        )
        return 0

    print(
        f"FAIL: {result.path} — {len(result.errors)} error(s) found "
        f"({result.row_count} rows, {result.column_count} columns):",
        file=sys.stderr,
    )
    for error in result.errors:
        print(f"  - {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
