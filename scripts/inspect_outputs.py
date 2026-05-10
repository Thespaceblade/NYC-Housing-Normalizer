"""Quick sanity-check on the exported properties.geojson."""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "outputs"


def main() -> None:
    fc = json.loads((OUT / "properties.geojson").read_text(encoding="utf-8"))
    feats = fc["features"]
    resids = sorted(
        f["properties"]["residual"]
        for f in feats
        if f["properties"].get("residual") is not None
    )
    n = len(resids)
    print(f"n features: {n}")
    pct = lambda p: resids[int(p * n)]
    print(
        f"residual percentiles: "
        f"1%={pct(0.01):.2f} 5%={pct(0.05):.2f} 50%={pct(0.50):.2f} "
        f"95%={pct(0.95):.2f} 99%={pct(0.99):.2f}"
    )
    print("\nTop 5 best deals (most negative residual):")
    ranked = sorted(feats, key=lambda f: f["properties"].get("residual", 0))[:5]
    for f in ranked:
        p = f["properties"]
        addr = (p.get("address") or "?")[:40]
        sp = p["sale_price"]
        ep = p["expected_price"]
        print(
            f"  {addr:40s} | {p.get('borough_code')} | sale=${sp:>12,.0f} "
            f"expected=${ep:>12,.0f} resid={p['residual']:.2f}"
        )

    print("\nTop 5 most overpriced (most positive residual):")
    for f in sorted(feats, key=lambda f: f["properties"].get("residual", 0))[-5:]:
        p = f["properties"]
        addr = (p.get("address") or "?")[:40]
        print(
            f"  {addr:40s} | {p.get('borough_code')} | sale=${p['sale_price']:>12,.0f} "
            f"expected=${p['expected_price']:>12,.0f} resid={p['residual']:.2f}"
        )


if __name__ == "__main__":
    main()
