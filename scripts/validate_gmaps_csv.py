#!/usr/bin/env python3
"""Validate a CSV file for Google My Maps compatibility.

Checks encoding, RFC 4180 structure, Google My Maps size/cell limits,
header safety, WGS84 coordinate validity, Tokyo/Yokohama regional bounds,
duplicate stacked coordinates, required fields, and website URL syntax.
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

# Greater Tokyo 23-ku & Yokohama WGS84 bounding box
REGION_LAT_MIN = 35.30
REGION_LAT_MAX = 35.85
REGION_LON_MIN = 139.45
REGION_LON_MAX = 139.95
DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")


@dataclass
class ValidationResult:
    """Aggregated validation outcome for a CSV file."""

    path: Path
    row_count: int = 0
    column_count: int = 0
    total_cells: int = 0
    file_bytes: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _has_control_chars(value: str) -> bool:
    """Return True if value contains embedded newlines or ASCII control characters."""
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _is_valid_http_url(url: str) -> bool:
    """Return True if url is a syntactically valid http(s) URL with no whitespace."""
    if any(ch.isspace() for ch in url):
        return False
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not host:
        return False
    labels = host.split(".")
    return len(labels) >= 2 and all(labels)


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


def validate_csv(path: Path, *, check_region_bounds: bool = True) -> ValidationResult:
    """Validate a CSV file against Google My Maps compatibility rules."""
    result = ValidationResult(path=path)

    if not path.is_file():
        result.errors.append(f"File not found or not a regular file: {path}")
        return result

    raw_bytes = path.read_bytes()
    result.file_bytes = len(raw_bytes)

    if result.file_bytes == 0:
        result.errors.append("File is empty (0 bytes).")
        return result

    if result.file_bytes > MAX_FILE_BYTES:
        result.errors.append(
            f"File size {result.file_bytes:,} bytes exceeds Google My Maps 40 MB limit."
        )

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

    col_index = {name: idx for idx, name in enumerate(headers)}
    coord_map: dict[tuple[float, float], list[tuple[int, str]]] = defaultdict(list)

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

        if lat is not None and lon is not None:
            if not (-90.0 <= lat <= 90.0):
                result.errors.append(f"Row {row_num} ({name}): Latitude {lat} out of WGS84 range [-90, 90].")
            if not (-180.0 <= lon <= 180.0):
                result.errors.append(f"Row {row_num} ({name}): Longitude {lon} out of WGS84 range [-180, 180].")

            if check_region_bounds:
                if not (REGION_LAT_MIN <= lat <= REGION_LAT_MAX and REGION_LON_MIN <= lon <= REGION_LON_MAX):
                    result.errors.append(
                        f"Row {row_num} ({name}): ({lat:.6f}, {lon:.6f}) outside Tokyo/Yokohama bounds "
                        f"[{REGION_LAT_MIN}-{REGION_LAT_MAX}, {REGION_LON_MIN}-{REGION_LON_MAX}]."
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

            coord_key = (round(lat, 6), round(lon, 6))
            coord_map[coord_key].append((row_num, name))

        if "Website" in col_index:
            website = row[col_index["Website"]]
            if website and not _is_valid_http_url(website):
                result.errors.append(
                    f"Row {row_num} ({name}): invalid Website URL ({website!r})."
                )

    # Detect exact duplicate coordinates (stacked pins in Google My Maps)
    for (lat_val, lon_val), entries in sorted(coord_map.items()):
        if len(entries) > 1:
            joined = ", ".join(f"row {r} ({n})" for r, n in entries)
            result.errors.append(
                f"Duplicate stacked coordinates ({lat_val:.6f}, {lon_val:.6f}): {joined}."
            )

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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    result = validate_csv(args.csv_file, check_region_bounds=not args.global_bounds)

    if result.ok:
        print(
            f"PASS: {result.path} — {result.row_count} rows, {result.column_count} columns, "
            f"{result.total_cells} cells, {result.file_bytes:,} bytes, 0 errors."
        )
        for warning in result.warnings:
            print(f"WARNING: {warning}", file=sys.stderr)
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
