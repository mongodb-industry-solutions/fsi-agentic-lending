# Historical Flood Geospatial Risk Evidence

The Business Loan Risk Assessor uses MongoDB `$geoNear` to supplement its LLM
assessment with historical flood reports near the selected business location.
The assessment remains stateless: loan applications and generated reports are
not persisted by this feature.

## Data

- **Source:** `ESG_demo.Flood_geospatial.csv`
- **Database:** `leafy_bank_bian`
- **Deployed collection:** `lendingFloodEvents`
- **Logical application name:** `flood_events`
- **Records:** 51,375 US flood reports covering 2015–2020
- **Default query window:** 2016–2020 (41,178 records)
- **Search radius:** 10 km, using straight-line spherical distance

Each source row becomes one document. Important fields include:

```javascript
{
  ID: 109309,                 // unique source identifier
  year: 2016,
  DATE_BEGIN: "201608020715", // retained as source text; timezone is unspecified
  COORD: {
    type: "Point",
    coordinates: [-73.9016, 42.8306] // GeoJSON: [longitude, latitude]
  },
  STATE: "NEW YORK",
  LOCATION: "SCHENECTADY",
  DAMAGE: 0,
  CAUSE: "heavy rain",
  SOURCE_DB: "NOAA Storm report",
  SOURCE_ID: "645735"
}
```

Required indexes:

```javascript
db.lendingFloodEvents.createIndex({ ID: 1 }, { unique: true })
db.lendingFloodEvents.createIndex({ COORD: "2dsphere" })
```

Their canonical definitions live in `backend/models/collections.py`.

## Configuration

Local development defaults to a collection named `flood_events`. Shared
staging/production databases use:

```dotenv
DATABASE_NAME=leafy_bank_bian
COLL_FLOOD_EVENTS=lendingFloodEvents
```

The makefile and both `environment/*-combined.yaml` files set the same mapping.

## Import

The importer validates coordinates and numeric fields, constructs GeoJSON, and
upserts by the unique source `ID`. It never drops the collection. Re-running it
does not create duplicates.

```bash
cd backend

# Validate only; no MongoDB connection or writes
uv run python -m scripts.import_flood_events \
  --csv /path/to/ESG_demo.Flood_geospatial.csv \
  --dry-run

# Import or update records
uv run python -m scripts.import_flood_events \
  --csv /path/to/ESG_demo.Flood_geospatial.csv
```

Create indexes through the normal index setup flow, or create only the two
indexes shown above. The CSV is not included in the backend image and is not
imported at application startup.

## Query and API

`backend/services/flood_service.py` runs an aggregation whose first stage is:

```python
{
    "$geoNear": {
        "near": {
            "type": "Point",
            "coordinates": [longitude, latitude],
        },
        "distanceField": "distance_m",
        "spherical": True,
        "maxDistance": 10_000,
        "query": {"year": {"$gte": 2016}},
    }
}
```

A `$facet` then calculates summary metrics across **all** matches and returns at
most the **200 nearest** map events. Consequently, `summary.count` remains
correct when `events` is truncated.

```text
GET /api/risk-assessment/flood-context?latitude=42.8306&longitude=-73.9016
```

The response contains the search center, radius, coverage years, summary,
nearest map events, and a `truncated` flag. Query failures return HTTP 503.

## Assessment flow

1. The user selects a location in the existing Leaflet/Nominatim map.
2. The frontend calls `flood-context` and draws one 10 km circle plus flood
   markers. Stale responses are ignored when the location changes quickly.
3. On assessment submission, the backend independently repeats the geospatial
   query rather than trusting browser-supplied evidence.
4. The LLM receives the summary and at most five nearest reports. Both the
   streaming and non-streaming paths use the same evidence.
5. The report displays the evidence and retains it in compact form for
   follow-up questions. The full 200-marker response is never sent to the LLM.

## Interpretation and failure behavior

- Historical point reports are **not** flood-zone polygons or a current FEMA
  flood-zone determination.
- The dataset ends in **2020**; the UI and prompts disclose this limitation.
- Zero matches means no matching records in this dataset, **not zero risk**.
- `unavailable` means the query failed and is explicitly different from zero
  matches. The LLM assessment can continue with that limitation disclosed.
- Distances are straight-line distances, not driving distances or flood extent.
- Damage values are shown per report and are not summed because reports may
  overlap and values may be missing.
- Official flood maps, insurance review, and property appraisal remain necessary.

## Verification

```bash
cd backend
uv run --extra dev pytest -q

cd ../frontend
npm run lint
npm run build
```

A known integration check is latitude `42.8306`, longitude `-73.9016`. It
returns source `ID` `109309` at zero distance, with additional historical
reports in the surrounding 10 km radius.
