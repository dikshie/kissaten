# Tokyo & Yokohama Jazz Kissa Map Dataset

Curated directory of **47 jazz kissa (ジャズ喫茶)** listening cafes, bars, and historic jazz landmarks across **Tokyo (23-ku)** and **Yokohama**, formatted with verified WGS84 coordinates for clean, zero-error import into **Google My Maps**.

## Dataset Overview

- **CSV Dataset**: [`tokyo_yokohama_jazz_kissa-v3.csv`](tokyo_yokohama_jazz_kissa-v3.csv) (Google My Maps–ready WGS84 CSV)
- **Markdown Directory**: [`tokyo_yokohama_jazz_kissa.md`](tokyo_yokohama_jazz_kissa.md) (human-readable categorized tables with clickable website links, Google Maps coordinate pins, and etiquette notes)
- **Anomaly Report**: [`anomaly.csv`](anomaly.csv) (19 pins flagged for manual visual check)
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

## Anomaly Report for Manual Visual Check

[`anomaly.csv`](anomaly.csv) records **19 venues** from the 47-venue dataset that warrant manual visual verification on Google Maps (the remaining 28 venues have exact building-level `号` GSI matches, unique coordinates, and regular `Open` status):

| Severity | Count | What Is Flagged |
| --- | ---: | --- |
| `High` | 5 | Source address format override (`Jazz Bar VENUS`: `2 Chome-2-27 Otamachi` → canonical `太田町2-27`), GSI block-centroid fallback (`MOON JAZZ CAFE`), and block-only (`番`) source addresses (`Jazz BIGBOY`, `Jazz Olympus!`, `Chigusa (Temporary)`) |
| `Medium` | 8 | Co-located Takadanobaba building pair (`Gate One` + `Takadanobaba Bar Stereo` with `+0.00003°` east pin offset) and 6 venues where GSI dropped the sub-lot (`-N`) to parent lot (`番地`) precision |
| `Low` | 6 | Yokohama lot-only (`番地`) addresses without sub-lot numbers and `Time Out` (`Open (Verify Hours)`) |

Each row in `anomaly.csv` includes `Row`, `Name`, `City`, `Ward`, `Severity`, `Anomaly_Type`, `Address`, `JP_Query`, `GSI_Match_Title`, `GSI_Precision`, `Latitude`, `Longitude`, a direct clickable `Google_Maps_URL`, and `Details`. Because `anomaly.csv` is also Google My Maps–compatible, you can either inspect rows in a spreadsheet via `Google_Maps_URL` or import `anomaly.csv` as a dedicated review layer in Google My Maps.

## Local Utility Scripts

The Python 3 (stdlib-only) scripts used to produce and verify this dataset are archived locally under `scripts/` (ignored by git via `.gitignore`):

### 1. GSI Geocoder & Anomaly Detector (`scripts/geocode_gsi.py`)

Reproducibly geocodes `tokyo_yokohama_jazz_kissa-v3.csv` against Japan's official GSI Address Search API (`msearch.gsi.go.jp`), applies the co-located longitude offset for `Takadanobaba Bar Stereo`, updates the CSV atomically, and generates `anomaly.csv`:

```bash
# Live re-geocode and regenerate anomaly.csv
.venv/bin/python scripts/geocode_gsi.py

# Dry-run without modifying files
.venv/bin/python scripts/geocode_gsi.py --dry-run

# Save raw GSI responses once, then re-run offline from cache
.venv/bin/python scripts/geocode_gsi.py --save-cache-json /tmp/gsi_cache.json
.venv/bin/python scripts/geocode_gsi.py --from-cache-json /tmp/gsi_cache.json --anomaly-only
```

### 2. Google My Maps CSV Validator (`scripts/validate_gmaps_csv.py`)

Verifies UTF-8 encoding (no BOM), RFC 4180 structure, Google My Maps row/column/cell/size limits, header safety, coordinate bounds, overlapping pin separation, required fields, and URL syntax:

```bash
.venv/bin/python scripts/validate_gmaps_csv.py tokyo_yokohama_jazz_kissa-v3.csv
.venv/bin/python scripts/validate_gmaps_csv.py anomaly.csv
```

Or with any Python 3.10+ interpreter:

```bash
python3 scripts/validate_gmaps_csv.py tokyo_yokohama_jazz_kissa-v3.csv
```

Use `--global-bounds` to reuse the validator on CSV files outside Tokyo/Yokohama, and `--min-pin-distance METERS` (default `1.0`) to adjust the minimum separation threshold for overlapping pins.

### 3. Markdown Directory Generator (`scripts/generate_markdown.py`)

Generates [`tokyo_yokohama_jazz_kissa.md`](tokyo_yokohama_jazz_kissa.md) deterministically from `tokyo_yokohama_jazz_kissa-v3.csv` with a Table of Contents, clickable website links, Google Maps coordinate pins, and dynamic summary counts:

```bash
# Regenerate tokyo_yokohama_jazz_kissa.md
.venv/bin/python scripts/generate_markdown.py

# Verify tokyo_yokohama_jazz_kissa.md matches the CSV byte-for-byte
.venv/bin/python scripts/generate_markdown.py --check
```
