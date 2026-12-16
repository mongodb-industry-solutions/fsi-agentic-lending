import csv

import pytest

from scripts.import_flood_events import _document_from_row, import_flood_events


def _row(event_id="109309", year="2016"):
    return {
        "_id": "source-object-id",
        "ID": event_id,
        "DATE_BEGIN": "201608020715",
        "year": year,
        "COORD.type": "Point",
        "COORD.coordinates[0]": "-73.9016",
        "COORD.coordinates[1]": "42.8306",
        "LON": "-73.9016",
        "LAT": "42.8306",
        "DAMAGE": "2000",
        "DEPTH": "",
        "CAUSE": "heavy rain",
        "SOURCE_ID": "645735",
    }


def test_document_from_row_builds_typed_geojson():
    document = _document_from_row(_row())

    assert document["ID"] == 109309
    assert document["year"] == 2016
    assert document["COORD"] == {
        "type": "Point",
        "coordinates": [-73.9016, 42.8306],
    }
    assert document["DAMAGE"] == 2000.0
    assert document["DEPTH"] is None
    assert document["SOURCE_ID"] == "645735"
    assert "_id" not in document
    assert "COORD.coordinates[0]" not in document


@pytest.mark.parametrize(
    "field,value",
    [
        ("ID", "not-an-id"),
        ("year", "not-a-year"),
        ("COORD.type", "Polygon"),
        ("COORD.coordinates[0]", "-181"),
        ("DAMAGE", "unknown"),
    ],
)
def test_document_from_row_rejects_invalid_data(field, value):
    row = _row()
    row[field] = value
    with pytest.raises(ValueError):
        _document_from_row(row)


def test_dry_run_validates_without_mongodb(tmp_path):
    path = tmp_path / "floods.csv"
    rows = [_row(), _row(event_id="109310", year="2020")]
    with path.open("w", newline="", encoding="utf-8") as target:
        writer = csv.DictWriter(target, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    stats = import_flood_events(path, dry_run=True)

    assert stats["valid"] == 2
    assert stats["invalid"] == []
    assert stats["years"] == {2016: 1, 2020: 1}
    assert stats["collection_total"] is None
    assert stats["dry_run"] is True
