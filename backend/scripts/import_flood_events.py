#!/usr/bin/env python3
"""Import historical flood reports from the ESG_demo CSV into MongoDB.

The import is idempotent: the source ``ID`` is unique and is used for upserts.
No collections are dropped and the source CSV is never modified.

Usage:
    uv run python -m scripts.import_flood_events --csv /path/to/Flood_geospatial.csv --dry-run
    uv run python -m scripts.import_flood_events --csv /path/to/Flood_geospatial.csv

Create the indexes defined in models/collections.py with scripts.create_indexes
before serving geospatial queries.
"""
import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

load_dotenv()

from pymongo import UpdateOne

from db.mdb import coll

_NUMERIC_FIELDS = {
    "DURATION",
    "LON",
    "LAT",
    "AREA",
    "DAMAGE",
    "slope",
    "dem",
    "LULC",
    "DISTANT_RIVER",
    "CONT_AREA",
    "DEPTH",
    "FATALITY",
    "SEVERITY",
}
_EXCLUDED_FIELDS = {
    "_id",
    "COORD.type",
    "COORD.coordinates[0]",
    "COORD.coordinates[1]",
}


def _optional_number(value: str, field: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{field} is not numeric: {value!r}") from exc


def _document_from_row(row: dict) -> dict:
    """Convert one flattened CSV row to a typed GeoJSON document."""
    try:
        event_id = int(row["ID"])
        year = int(row["year"])
        longitude = float(row["COORD.coordinates[0]"])
        latitude = float(row["COORD.coordinates[1]"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("ID, year, and COORD coordinates are required") from exc

    if row.get("COORD.type") != "Point":
        raise ValueError("COORD.type must be Point")
    if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
        raise ValueError("COORD coordinates are outside valid bounds")

    document = {}
    for field, raw_value in row.items():
        if field in _EXCLUDED_FIELDS:
            continue
        value = (raw_value or "").strip()
        if field in ("ID", "year"):
            document[field] = event_id if field == "ID" else year
        elif field in _NUMERIC_FIELDS:
            document[field] = _optional_number(value, field)
        else:
            document[field] = value or None
    document["COORD"] = {
        "type": "Point",
        "coordinates": [longitude, latitude],
    }
    return document


def import_flood_events(path: Path, dry_run: bool = False, batch_size: int = 1000) -> dict:
    """Validate and optionally upsert every CSV record, returning import stats."""
    years = Counter()
    invalid = []
    seen_ids = set()
    operations = []
    valid = upserted = modified = matched = 0
    collection = None if dry_run else coll("flood_events")

    def flush():
        nonlocal upserted, modified, matched
        if not operations:
            return
        result = collection.bulk_write(operations, ordered=False)
        upserted += result.upserted_count
        modified += result.modified_count
        matched += result.matched_count
        operations.clear()

    with path.open(newline="", encoding="utf-8-sig") as source:
        for line_number, row in enumerate(csv.DictReader(source), start=2):
            try:
                document = _document_from_row(row)
                if document["ID"] in seen_ids:
                    raise ValueError(f"duplicate ID {document['ID']}")
                seen_ids.add(document["ID"])
            except ValueError as exc:
                invalid.append((line_number, str(exc)))
                continue

            valid += 1
            years[document["year"]] += 1
            if not dry_run:
                operations.append(
                    UpdateOne({"ID": document["ID"]}, {"$set": document}, upsert=True)
                )
                if len(operations) >= batch_size:
                    flush()
                    print(f"  Processed {valid:,} valid records...", flush=True)
    flush()

    return {
        "valid": valid,
        "invalid": invalid,
        "years": dict(sorted(years.items())),
        "upserted": upserted,
        "modified": modified,
        "matched": matched,
        "collection_total": None if dry_run else collection.count_documents({}),
        "dry_run": dry_run,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", required=True, type=Path, help="Source flood CSV")
    parser.add_argument("--dry-run", action="store_true", help="Validate without MongoDB writes")
    parser.add_argument("--batch-size", type=int, default=1000)
    args = parser.parse_args()
    if args.batch_size < 1 or args.batch_size > 5000:
        parser.error("--batch-size must be between 1 and 5000")
    if not args.csv.is_file():
        parser.error(f"CSV not found: {args.csv}")

    stats = import_flood_events(args.csv, args.dry_run, args.batch_size)
    print(f"Valid records: {stats['valid']:,}")
    print(f"Invalid records: {len(stats['invalid']):,}")
    print("Years:", stats["years"])
    for line_number, error in stats["invalid"][:10]:
        print(f"  Line {line_number}: {error}")
    if args.dry_run:
        print("Dry run only — no MongoDB writes performed.")
    else:
        print(
            f"Upserted: {stats['upserted']:,}; modified: {stats['modified']:,}; "
            f"matched: {stats['matched']:,}"
        )
        print(f"Collection total: {stats['collection_total']:,}")
    if stats["invalid"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
