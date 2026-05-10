"""Command-line entrypoint for the full pipeline.

Typical usage:
    py -3 -m nyc_housing.cli all                # run the whole pipeline
    py -3 -m nyc_housing.cli download           # only fetch raw data
    py -3 -m nyc_housing.cli build              # assume raw data is on disk
    py -3 -m nyc_housing.cli all --boroughs MN  # restrict to one borough for fast iteration
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import pandas as pd

from . import (
    apify_ingest,
    config,
    features,
    ingest,
    listings as listings_mod,
    listings_score,
    model,
    neighborhood_profiles,
    serve as serve_mod,
    unified_export,
    viz_export,
    zillow_search,
)


def _log(msg: str) -> None:
    print(f"[nyc-housing] {msg}", flush=True)


def _load_dotenv() -> None:
    """Load ``REPO_ROOT/.env`` into the process env (does not override existing vars)."""
    path = config.REPO_ROOT / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def cmd_download(args: argparse.Namespace) -> None:
    _log("Downloading datasets (skips ones already present)...")
    paths = ingest.download_all(force=args.force)
    for name, p in paths.items():
        _log(f"  - {name}: {p}")


def cmd_build(args: argparse.Namespace) -> None:
    config.ensure_dirs()
    t0 = time.time()

    _log("Loading sales...")
    sales = ingest.load_sales(force_reload=args.force)
    _log(f"  sales rows raw: {len(sales):,}")

    _log("Loading PLUTO (this is the heaviest dataset on first run)...")
    pluto = ingest.load_pluto(force_reload=args.force)
    _log(f"  pluto lots: {len(pluto):,}")

    _log("Loading subway entrances...")
    entrances = ingest.load_subway_entrances(force_reload=args.force)
    _log(f"  entrances: {len(entrances):,}")

    _log("Loading NTAs...")
    try:
        ntas = ingest.load_ntas(force_reload=args.force)
    except Exception as e:  # NTA file is non-essential; degrade gracefully.
        _log(f"  NTA load failed ({e}); continuing without NTA tags.")
        ntas = None

    if args.boroughs:
        wanted = {b.upper() for b in args.boroughs}
        sales = sales[sales["borough_code"].isin(wanted)].copy()
        _log(f"  borough filter {sorted(wanted)}: sales rows -> {len(sales):,}")

    _log("Building modeling frame (filter + join + transit + NTA + derive)...")
    df = features.prepare_modeling_frame(sales, pluto, entrances, ntas)
    _log(f"  modeling rows: {len(df):,}")

    if len(df) < 200:
        _log("ERROR: Too few rows for a stable model. Aborting.")
        sys.exit(2)

    _log("Fitting hedonic model...")
    result = model.fit_hedonic(df)
    _log(f"  R^2 (train): {result.metrics.get('r2_train'):.3f}, "
         f"MAE log: {result.metrics.get('mae_log_train'):.3f}, "
         f"n: {result.metrics.get('n_train_rows'):,}")

    df_with_resid = model.attach_residuals(df, result.residuals)

    out = config.OUTPUT_DIR
    _log(f"Writing outputs into {out} ...")
    viz_export.export_properties_geojson(df_with_resid, out / "properties.geojson")

    _log("  exporting subway lines from GTFS shapes...")
    gtfs = ingest.load_gtfs_subway()
    viz_export.export_subway_lines_geojson(gtfs, out / "subway_lines.geojson")
    viz_export.export_entrances_geojson(entrances, out / "subway_entrances.geojson")

    if ntas is not None:
        viz_export.export_ntas_geojson(ntas, out / "ntas.geojson")

    viz_export.export_manifest(
        result.metrics,
        result.coefficients,
        n_properties=int(df_with_resid["residual"].notna().sum()),
        dest=out / "manifest.json",
    )
    _log("  building per-NTA neighborhood metrics sidecar...")
    nta_metrics = neighborhood_profiles.build_nta_metrics(df_with_resid)
    if nta_metrics:
        neighborhood_profiles.write_nta_metrics(nta_metrics, out / "nta_neighborhood_metrics.json")
        _log(f"    {len(nta_metrics)} NTAs profiled.")
    else:
        _log("    skipped (no NTA assignments in training frame).")
    _log("  building unified.geojson (combined view)...")
    manifest = unified_export.build_unified(output_dir=out)
    _log(
        f"  unified: {manifest['total_features']:,} features "
        f"(dof_sale={manifest['by_record_type']['dof_sale']['count']:,}, "
        f"listing_sale={manifest['by_record_type']['listing_sale']['count']:,}, "
        f"listing_rent={manifest['by_record_type']['listing_rent']['count']:,})"
    )
    viz_export.copy_web_assets(out)
    _log(f"Done in {time.time() - t0:.1f}s. Open {out / 'index.html'} in a browser.")


def cmd_all(args: argparse.Namespace) -> None:
    cmd_download(args)
    cmd_build(args)


# ---------------------------------------------------------------------------
# Apify / Zillow live listings
# ---------------------------------------------------------------------------


def _parse_sections(values: list[str] | None) -> list[zillow_search.Section]:
    if not values:
        return ["for_sale", "for_rent"]
    out: list[zillow_search.Section] = []
    for v in values:
        v = v.lower()
        if v in ("sale", "for_sale", "for-sale"):
            out.append("for_sale")
        elif v in ("rent", "for_rent", "for-rent"):
            out.append("for_rent")
        else:
            raise SystemExit(f"Unknown --section value: {v}")
    return out


def cmd_apify_download(args: argparse.Namespace) -> None:
    config.ensure_dirs()
    sections = _parse_sections(args.section)
    boroughs = args.boroughs if args.boroughs else None
    urls = zillow_search.borough_search_urls(
        boroughs, sections,
        tile_cols=args.tile_cols, tile_rows=args.tile_rows,
    )
    _log(
        f"Generated {len(urls)} Zillow search URLs "
        f"(boroughs={boroughs or 'ALL'}, sections={sections}, "
        f"tiles={args.tile_cols}x{args.tile_rows})"
    )
    _log(
        f"Cost caps: maxItems={args.max_items}, "
        f"maxTotalChargeUsd={args.max_cost}"
    )
    info, listings = apify_ingest.run_zillow_scraper(
        urls,
        extraction_method=args.extraction_method,
        max_items=args.max_items,
        max_total_charge_usd=args.max_cost,
        on_status=lambda s, _d: _log(f"  Apify status -> {s}"),
    )
    _log(
        f"Run {info.run_id} {info.status}: {len(listings)} normalized listings "
        f"(usage ${info.usage_total_usd or 0:.4f})"
    )
    by_kind = listings_mod.split_by_kind(listings)
    _log(
        f"  rentals: {len(by_kind['rentals'])}, sales: {len(by_kind['sales'])}"
    )


def _load_or_train_sales_model() -> model.HedonicResult | None:
    """Return a fitted sales hedonic model, training it if no cache exists.

    Used by ``apify-build`` so the listings can be scored against the same model
    the open-data viewer uses. If the open-data pipeline has never been run we
    silently skip residual scoring for sale listings.
    """
    if not (config.OUTPUT_DIR / "properties.geojson").exists():
        return None
    try:
        sales = ingest.load_sales()
        pluto = ingest.load_pluto()
        entrances = ingest.load_subway_entrances()
        try:
            ntas = ingest.load_ntas()
        except Exception:
            ntas = None
    except Exception as e:
        _log(f"  Could not load open-data inputs for scoring listings: {e}")
        return None
    df = features.prepare_modeling_frame(sales, pluto, entrances, ntas)
    if len(df) < 200:
        return None
    return model.fit_hedonic(df)


def cmd_apify_build(args: argparse.Namespace) -> None:
    config.ensure_dirs()
    t0 = time.time()
    listings = apify_ingest.load_master_listings()
    _log(f"Loaded {len(listings)} cached listings from {apify_ingest.LISTINGS_PATH}")
    if listings.empty:
        _log("No cached listings; run `apify-download` first.")
        sys.exit(2)

    _log("Loading subway entrances + NTAs for feature enrichment...")
    entrances = ingest.load_subway_entrances()
    try:
        ntas = ingest.load_ntas()
    except Exception as e:
        _log(f"  NTA load failed ({e}); continuing without NTA tags.")
        ntas = None

    enriched = listings_mod.enrich_listings(listings, entrances, ntas)
    by_kind = listings_mod.split_by_kind(enriched)
    _log(
        f"  enriched: rentals={len(by_kind['rentals'])}, "
        f"sales={len(by_kind['sales'])}"
    )

    sale_result = _load_or_train_sales_model()
    if sale_result is not None:
        _log("  Scoring Apify sale listings against open-data hedonic model...")
        by_kind["sales"] = listings_score.score_sale_listings(
            by_kind["sales"], sale_result
        )
    else:
        _log("  Open-data sales model not available; skipping sale-listing scoring.")
        by_kind["sales"] = by_kind["sales"].assign(
            expected_price=pd.NA, expected_log_price=pd.NA,
            residual=pd.NA, price_ratio=pd.NA,
        )

    rent_result, by_kind["rentals"] = listings_score.fit_rental_model(by_kind["rentals"])
    if rent_result is not None:
        _log(
            f"  Rental model fit: n={rent_result.metrics.get('n_train_rows')}, "
            f"R^2={rent_result.metrics.get('r2_train'):.3f}"
        )

    out = config.OUTPUT_DIR
    runs = apify_ingest.load_runs_index()
    last_run = (
        runs.sort_values("fetched_at", ascending=False).iloc[0].to_dict()
        if not runs.empty else {}
    )
    viz_export.export_listings_geojson(
        by_kind["sales"], out / "apify_sales.geojson", kind="sales"
    )
    viz_export.export_listings_geojson(
        by_kind["rentals"], out / "apify_rentals.geojson", kind="rentals"
    )
    viz_export.export_listings_manifest(
        sales=by_kind["sales"],
        rentals=by_kind["rentals"],
        last_run=last_run,
        sales_model=sale_result,
        rent_model=rent_result,
        dest=out / "apify_manifest.json",
    )

    _log("  rebuilding unified.geojson with refreshed listings...")
    manifest = unified_export.build_unified(output_dir=out)
    _log(
        f"  unified: {manifest['total_features']:,} features "
        f"(dof_sale={manifest['by_record_type']['dof_sale']['count']:,}, "
        f"listing_sale={manifest['by_record_type']['listing_sale']['count']:,}, "
        f"listing_rent={manifest['by_record_type']['listing_rent']['count']:,})"
    )
    viz_export.copy_web_assets(out)
    _log(f"Done in {time.time() - t0:.1f}s. Outputs in {out}")


def cmd_pyzill_download(args: argparse.Namespace) -> None:
    from . import pyzill_ingest

    config.ensure_dirs()
    sections = _parse_sections(args.section)
    boroughs = args.boroughs if args.boroughs else None
    _log(
        f"pyzill download: boroughs={boroughs or 'ALL'}, sections={sections}, "
        f"tiles={args.tile_cols}x{args.tile_rows}, max_items={args.max_items}"
    )
    if not os.environ.get("PYZILL_PROXY_URL"):
        _log(
            "  PYZILL_PROXY_URL is not set. Calling Zillow from your IP. "
            "Set a residential proxy in .env to reduce the block rate."
        )
    df = pyzill_ingest.run_pyzill_scraper(
        boroughs=boroughs,
        sections=sections,
        tile_cols=args.tile_cols,
        tile_rows=args.tile_rows,
        max_items=args.max_items,
        sleep_seconds=args.sleep,
        on_status=lambda s, d: _log(f"  pyzill {s}: {d}"),
    )
    _log(f"  cached {len(df)} unique listings into {apify_ingest.LISTINGS_PATH}")


def cmd_unified(_args: argparse.Namespace) -> None:
    config.ensure_dirs()
    manifest = unified_export.build_unified(output_dir=config.OUTPUT_DIR)
    _log(
        f"unified.geojson: {manifest['total_features']:,} features "
        f"(dof_sale={manifest['by_record_type']['dof_sale']['count']:,}, "
        f"listing_sale={manifest['by_record_type']['listing_sale']['count']:,}, "
        f"listing_rent={manifest['by_record_type']['listing_rent']['count']:,}, "
        f"dropped_duplicates={manifest['dropped_duplicates']})"
    )


def cmd_serve(args: argparse.Namespace) -> None:
    """Serve ``outputs/`` plus the commute-routing API on a single port."""

    serve_mod.run_server(host=args.host, port=args.port)


def cmd_rentcast_enrich(args: argparse.Namespace) -> None:
    from . import rentcast

    listings = apify_ingest.load_master_listings()
    if listings.empty:
        _log("No cached Apify listings; run `apify-download` first.")
        sys.exit(2)

    budget = rentcast.RequestBudget(max_requests=args.max_requests)
    client = rentcast.RentCastClient(budget=budget)
    _log(f"RentCast enrichment, request budget {args.max_requests}")

    by_kind = listings_mod.split_by_kind(listings)
    enriched_sales = rentcast.enrich_listings(by_kind["sales"], client, kind="sales")
    enriched_rentals = rentcast.enrich_listings(by_kind["rentals"], client, kind="rentals")
    combined = pd.concat([enriched_sales, enriched_rentals], ignore_index=True)

    config.PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    dest = config.PROCESSED_DIR / "rentcast_enriched.parquet"
    combined.to_parquet(dest, index=False)
    _log(
        f"  Used {client.budget.used}/{client.budget.max_requests} requests; "
        f"wrote {dest}"
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser("nyc-housing")
    sub = p.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--force", action="store_true",
                        help="Re-download / re-parse even if caches exist.")
    common.add_argument("--boroughs", nargs="*", default=None,
                        choices=["MN", "BX", "BK", "QN", "SI"],
                        help="Restrict modeling to these borough codes (faster).")

    p_dl = sub.add_parser("download", parents=[common], help="Download all open datasets.")
    p_dl.set_defaults(fn=cmd_download)

    p_bd = sub.add_parser("build", parents=[common],
                          help="Build features, fit model, write outputs.")
    p_bd.set_defaults(fn=cmd_build)

    p_all = sub.add_parser("all", parents=[common], help="Download then build.")
    p_all.set_defaults(fn=cmd_all)

    p_apdl = sub.add_parser(
        "apify-download",
        parents=[common],
        help="Run the Apify Zillow Search Scraper and cache normalized listings.",
    )
    p_apdl.add_argument(
        "--section", nargs="*", default=None,
        help="One or more of: sale, rent (default: both).",
    )
    p_apdl.add_argument(
        "--extraction-method", default="PAGINATION_WITH_ZOOM_IN",
        choices=["PAGINATION_WITH_ZOOM_IN", "PAGINATION", "MAP_MARKERS"],
        help="Scraper extraction mode.",
    )
    p_apdl.add_argument(
        "--max-items", type=int, default=1000,
        help="Hard cap on total dataset items across all search URLs.",
    )
    p_apdl.add_argument(
        "--max-cost", type=float, default=5.0,
        help="Hard cap on Apify platform charge for this run, in USD.",
    )
    p_apdl.add_argument(
        "--tile-cols", type=int, default=1,
        help="Split each borough bbox into this many longitude tiles.",
    )
    p_apdl.add_argument(
        "--tile-rows", type=int, default=1,
        help="Split each borough bbox into this many latitude tiles.",
    )
    p_apdl.set_defaults(fn=cmd_apify_download)

    p_apbd = sub.add_parser(
        "apify-build",
        parents=[common],
        help="Enrich + score cached Apify listings and write GeoJSON for the web UI.",
    )
    p_apbd.set_defaults(fn=cmd_apify_build)

    p_rc = sub.add_parser(
        "rentcast-enrich",
        parents=[common],
        help="Optional: enrich cached listings with RentCast AVMs / records.",
    )
    p_rc.add_argument(
        "--max-requests", type=int, default=50,
        help="Hard cap on RentCast HTTP requests for this invocation.",
    )
    p_rc.set_defaults(fn=cmd_rentcast_enrich)

    p_uni = sub.add_parser(
        "unified",
        help="Merge sales + listings into outputs/unified.geojson + manifest.",
    )
    p_uni.set_defaults(fn=cmd_unified)

    p_pz = sub.add_parser(
        "pyzill-download",
        parents=[common],
        help=(
            "Optional: pull Zillow listings via pyzill instead of Apify "
            "(set PYZILL_PROXY_URL for a residential proxy)."
        ),
    )
    p_pz.add_argument(
        "--section", nargs="*", default=None,
        help="One or more of: sale, rent (default: both).",
    )
    p_pz.add_argument("--tile-cols", type=int, default=2)
    p_pz.add_argument("--tile-rows", type=int, default=2)
    p_pz.add_argument(
        "--max-items", type=int, default=1500,
        help="Soft cap on total flattened listings across all tile queries.",
    )
    p_pz.add_argument(
        "--sleep", type=float, default=1.0,
        help="Seconds to sleep between bbox queries (pacing).",
    )
    p_pz.set_defaults(fn=cmd_pyzill_download)

    p_srv = sub.add_parser(
        "serve",
        help=(
            "Serve outputs/ over HTTP and expose /api/commute-matrix for the "
            "viewer's commute feature."
        ),
    )
    p_srv.add_argument(
        "--host", default="127.0.0.1",
        help="Bind host. Use 0.0.0.0 for LAN / container deployments.",
    )
    p_srv.add_argument(
        "--port", type=int, default=8000,
        help="TCP port (default 8000).",
    )
    p_srv.set_defaults(fn=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> None:
    _load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
