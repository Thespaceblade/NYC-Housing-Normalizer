"""The open-data API formats values differently from the old CSV exports."""

import pandas as pd
import pytest

from nyc_housing import config, features, ingest

SALES_API = '''"borough","neighborhood","building_class_category","tax_class_at_present","block","lot","ease_ment","building_class_at_present","address","apartment_number","zip_code","residential_units","commercial_units","total_units","land_square_feet","gross_square_feet","year_built","tax_class_at_time_of_sale","building_class_at_time_of","sale_price","sale_date"
"4","GLEN OAKS","01 ONE FAMILY DWELLINGS","1","8779","57",,"A1","83-28 268 STREET",,"11004","1","0","1","4,000","1,836","1950","1","A1","900000","2026-10-20T00:00:00.000"
'''
PLUTO_API = '''"bbl","borough","latitude","longitude","numfloors"
"4087790057.00000000","QN","40.7398727","-73.7016504","2.0000000"
'''


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    for name in ("RAW_DIR", "PROCESSED_DIR", "OUTPUT_DIR"):
        d = tmp_path / name
        d.mkdir()
        monkeypatch.setattr(config, name, d)
    (config.RAW_DIR / config.SALES.raw_filename).write_text(SALES_API)
    (config.RAW_DIR / config.PLUTO.raw_filename).write_text(PLUTO_API)


def test_api_sales_parse(dirs):
    row = ingest.load_sales().iloc[0]
    assert row["gross_sqft"] == 1836
    assert row["land_sqft"] == 4000
    assert row["building_class_at_sale"] == "A1"
    assert row["sale_date"] == pd.Timestamp("2026-10-20")


def test_api_sales_match_pluto_lots(dirs):
    joined = features.join_sales_pluto(ingest.load_sales(), ingest.load_pluto())
    assert joined["bbl"].tolist() == ["4087790057"]


def test_missing_size_falls_back_to_lot_average(dirs):
    df = features.join_sales_pluto(ingest.load_sales(), ingest.load_pluto())
    df = pd.concat([df, df], ignore_index=True)
    df.loc[1, "gross_sqft"] = float("nan")
    df["pluto_bldg_area"] = 2501.0
    df["pluto_units_res"] = 2.0
    out = features.derive_modeling_columns(df)
    assert out["effective_sqft"].tolist() == [1836.0, 1250.5]


def test_no_retired_export_links():
    for spec in config.ALL_DATASETS:
        assert "rows.csv" not in spec.url


def test_failed_download_leaves_no_cache(dirs, monkeypatch):
    class Broken:
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): pass
        def iter_content(self, chunk_size):
            yield b"half"
            raise ConnectionError("dropped")
    monkeypatch.setattr(ingest.requests, "get", lambda *a, **k: Broken())
    with pytest.raises(ConnectionError):
        ingest.download_dataset(config.NTAS)
    assert not (config.RAW_DIR / config.NTAS.raw_filename).exists()
