#!/usr/bin/env python3
# scripts/prepare_carbon_intensity.py
"""One-off: turn the OWID/Ember carbon-intensity CSV into the small committed lookup.

The app needs one row per country: ISO-2 code, human name, gCO2/kWh, and the year the
figure is from. OWID publishes ISO-3 codes and one row per country-year going back to
2000, so this script keeps the latest year per country, converts ISO-3 -> ISO-2 (to match
the `region` keys in the API contract, e.g. "TR"), and drops the OWID aggregate rows
(ASEAN, "World", etc.) that have no ISO code.

Re-running reproduces app/data/carbon_intensity.csv. Runtime never touches this script or
pycountry — it only reads the committed CSV.

Source: Our World in Data — "Carbon intensity of electricity" (mirrors Ember Yearly
Electricity Data). https://ourworldindata.org/grapher/carbon-intensity-electricity
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import pycountry

OWID_URL = "https://ourworldindata.org/grapher/carbon-intensity-electricity.csv"
VALUE_COL = "Carbon intensity of electricity per kWh"  # gCO2/kWh, per OWID header


def iso3_to_iso2(code3: str) -> str | None:
    """Map an ISO-3166-1 alpha-3 code to alpha-2, or None if it isn't a real country
    (OWID uses codes like OWID_WRL for aggregates — those simply don't resolve)."""
    country = pycountry.countries.get(alpha_3=code3)
    return country.alpha_2 if country else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=OWID_URL, help="source CSV URL")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("app/data/carbon_intensity.csv"),
        help="output CSV path",
    )
    args = parser.parse_args()

    print(f"Reading {args.url} ...")
    df = pd.read_csv(args.url).rename(columns={VALUE_COL: "gco2"})

    # Keep only real countries (non-empty ISO-3 code), then the most recent year each.
    df = df.dropna(subset=["Code"])
    latest = df.sort_values("Year").groupby("Code", as_index=False).tail(1)

    rows = []
    for row in latest.itertuples(index=False):
        code2 = iso3_to_iso2(row.Code)
        if code2 is None:
            continue  # OWID aggregate (World, regions) — not a country
        rows.append(
            {
                "code": code2,
                "name": row.Entity,
                "gco2_per_kwh": round(float(row.gco2), 1),
                "year": int(row.Year),
            }
        )

    out = pd.DataFrame(rows).sort_values("code").reset_index(drop=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(args.out, index=False)

    size_kb = args.out.stat().st_size / 1024
    print(f"Wrote {len(out)} countries -> {args.out} ({size_kb:.0f} KB)")
    # A couple of spot rows so a human can eyeball the result.
    for code in ("TR", "US", "FR"):
        hit = out[out["code"] == code]
        if not hit.empty:
            r = hit.iloc[0]
            print(f"  {r['code']}  {r['name']:<20} {r['gco2_per_kwh']} gCO2/kWh ({r['year']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
