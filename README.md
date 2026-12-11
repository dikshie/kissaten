# Tokyo & Yokohama Jazz Kissa Map Dataset

Curated directory of **47 jazz kissa (ジャズ喫茶)** listening cafes, bars, and historic jazz landmarks across **Tokyo (23-ku)** and **Yokohama**, formatted with verified WGS84 coordinates for clean, zero-error import into **Google My Maps**.

## Dataset Overview

- **File**: [`tokyo_yokohama_jazz_kissa-v3.csv`](tokyo_yokohama_jazz_kissa-v3.csv)
- **Encoding**: UTF-8 (no BOM), LF line endings, RFC 4180 CSV
- **Coverage**: 47 venues total — **31 in Tokyo (23-ku)** across 11 wards and **16 in Yokohama** across 5 wards
- **Coordinates**: Verified WGS84 decimal `Latitude` and `Longitude` (6 decimal places, ~0.11 m precision) geocoded via Japan's official Geospatial Information Authority (GSI) Address Search API (`msearch.gsi.go.jp`)

### Category Breakdown

| Category | Count | Notes |
| --- | ---: | --- |
| `Tokyo 23-ku Jazz Kissa` | 26 | Listening cafes and bars across Tokyo's 23 wards |
| `Yokohama Jazz Kissa` | 13 | Listening cafes and bars across Yokohama |
| `Featured in Japanology Plus` | 6 | 5 in Tokyo + 1 in Yokohama (temporary Chigusa listening room) |
| `Historic / Closed (Rebuilding)` | 1 | Jazz Kissa Chigusa (Noge site, est. 1933; rebuilding postponed) |
| `Historic Landmark` | 1 | Original 1933 Chigusa memorial plaque in Noge |
| **Total** | **47** | |

## CSV Schema

The CSV contains 13 columns (624 total cells including header — well within Google My Maps limits of 2,000 rows, 50 columns, and 40 MB):

| Column | Description |
| --- | --- |
| `Name` | Venue name (English and/or Japanese) |
| `City` | `Tokyo (23-ku)` or `Yokohama` |
| `Ward` | Ward name (e.g., `Shinjuku-ku`, `Setagaya-ku`, `Naka-ku`) |
| `Category` | Grouping category suitable for pin styling in Google My Maps |
| `Status` | Operating status (`Open`, `Open (Verify Hours)`, `Open (Scheduled Days)`, `Closed (Rebuilding)`, `Landmark (Outdoor)`) |
| `Address` | Street address in English/romaji with postal code |
| `Building_Floor` | Building name and floor/unit details (when applicable) |
| `Latitude` | Verified WGS84 latitude (decimal degrees, 6 decimal places) |
| `Longitude` | Verified WGS84 longitude (decimal degrees, 6 decimal places) |
| `Hours` | Regular business hours and closed days |
| `Phone` | Local telephone number (when available) |
| `Website` | Official website, Instagram, or listing URL (`http://` / `https://`) |
| `Notes` | Historical context, sound system highlights, LP count, and etiquette notes |

> **Co-located venue note**: `Gate One` (1F) and `Takadanobaba Bar Stereo` (2F) share the same building (`2 Chome-8-3 Takadanobaba`, Sasaki Bldg East). A `+0.00003°` (~2.7 m east) longitude offset is applied to `Takadanobaba Bar Stereo` so both pins remain individually clickable in Google My Maps while staying on the same building footprint.

## Import into Google My Maps

1. Open [Google My Maps](https://www.google.com/maps/d/) and click **Create a new map**.
2. In the default layer, click **Import** and upload `tokyo_yokohama_jazz_kissa-v3.csv`.
3. Under **Choose columns to position your placemarks**, check **Latitude** and **Longitude** (confirm `Latitude` is mapped to Latitude and `Longitude` to Longitude), then click **Continue**.
4. Under **Choose a column to title your markers**, select **Name**, then click **Finish**.
5. *(Recommended)* Style pins by category: click **Uniform style** → **Group places by** → **Category**.
6. View the map anytime in Google Maps (web or mobile) under **You → Maps**.

## Validating the CSV

Run the included stdlib-only validator script to verify encoding, RFC 4180 compliance, Google My Maps limits, coordinate bounds, duplicate pin detection, and URL syntax:

```bash
.venv/bin/python scripts/validate_gmaps_csv.py tokyo_yokohama_jazz_kissa-v3.csv
```

Or with any Python 3.10+ interpreter:

```bash
python3 scripts/validate_gmaps_csv.py tokyo_yokohama_jazz_kissa-v3.csv
```

Use `--global-bounds` to reuse the validator on CSV files outside Tokyo/Yokohama, and `--min-pin-distance METERS` (default `1.0`) to adjust the minimum separation threshold for overlapping pins.
