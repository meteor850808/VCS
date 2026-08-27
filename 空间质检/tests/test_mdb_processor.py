# -*- coding: utf-8 -*-
"""MDB processor unit tests."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_mdb_processor_import():
    """Test that mdb_processor module can be imported."""
    from app.services.mdb_processor import extract_mdb_features, extract_mdb_to_stored_files
    assert callable(extract_mdb_features)
    assert callable(extract_mdb_to_stored_files)


def test_mdb_processor_extract_nonexistent_file():
    """extract_mdb_features raises on nonexistent file."""
    from app.services.mdb_processor import extract_mdb_features
    import pyodbc
    import pytest
    with pytest.raises(pyodbc.Error):
        extract_mdb_features("/tmp/nonexistent.mdb")


def test_convert_shape_to_geojson_none():
    """_convert_shape_to_geojson returns None for invalid data."""
    from app.services.mdb_processor import _convert_shape_to_geojson
    assert _convert_shape_to_geojson(None) is None
    assert _convert_shape_to_geojson(b"invalid") is None


def test_convert_shape_to_geojson_wkt():
    """_convert_shape_to_geojson converts WKT string to GeoJSON."""
    from app.services.mdb_processor import _convert_shape_to_geojson
    result = _convert_shape_to_geojson("POINT (1.0 2.0)")
    assert result is not None
    assert result["type"] == "Point"
    assert result["coordinates"] == [1.0, 2.0]


def test_convert_shape_to_geojson_wkb():
    """_convert_shape_to_geojson converts WKB bytes to GeoJSON."""
    from shapely import wkb
    from app.services.mdb_processor import _convert_shape_to_geojson
    geom = wkb.loads(bytes.fromhex("0101000000000000000000F03F0000000000000040"))
    result = _convert_shape_to_geojson(geom.wkb)
    assert result is not None
    assert result["type"] == "Point"
    assert result["coordinates"] == [1.0, 2.0]


def test_detect_geometry_type():
    """_detect_geometry_type returns most common geometry type."""
    from app.services.mdb_processor import _detect_geometry_type
    features = [
        {"geometry": {"type": "Point"}},
        {"geometry": {"type": "Point"}},
        {"geometry": {"type": "LineString"}},
    ]
    assert _detect_geometry_type(features) == "Point"


def test_detect_geometry_type_empty():
    """_detect_geometry_type returns 'Unknown' for empty list."""
    from app.services.mdb_processor import _detect_geometry_type
    assert _detect_geometry_type([]) == "Unknown"
