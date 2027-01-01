"""Build the offline city/country dataset used by Cybertob's weather tool.

Why this exists
---------------
The weather tool used to send the user's location text to Open-Meteo's
geocoding API. That leaks the place a user asks about (sometimes their
home) to a third party. This script produces a small local dataset so the
place name is resolved on this laptop. Only rounded coordinates are sent
to Open-Meteo for the actual forecast.

Source and licence
------------------
GeoNames, https://www.geonames.org/
  - cities15000.zip  (cities with population > 15,000)
  - countryInfo.txt  (country names and capitals)
GeoNames data is licensed under Creative Commons Attribution 4.0
(CC BY 4.0). Attribution is included in backend/data/geo/NOTICE.md.

Run
---
    py scripts/build_geo_dataset.py

The generated file is committed so a fresh clone works offline. Re-run
this only when you deliberately want to refresh the dataset.
"""

import argparse
import csv
import gzip
import io
import json
import os
import sys
import tempfile
import urllib.request
import zipfile

CITIES_URL = "https://download.geonames.org/export/dump/cities15000.zip"
COUNTRIES_URL = "https://download.geonames.org/export/dump/countryInfo.txt"

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_OUT_DIR = os.path.join(_ROOT, "backend", "data", "geo")
_OUT_FILE = os.path.join(_OUT_DIR, "cities.json.gz")


def _download(url: str, destination: str) -> None:
    if os.path.exists(destination) and os.path.getsize(destination) > 0:
        return
    print(f"Downloading {url} ...")
    urllib.request.urlretrieve(url, destination)


def _parse_countries(path: str) -> dict:
    countries = {}
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        reader = csv.reader(
            (line for line in handle if not line.startswith("#")),
            delimiter="\t",
        )
        for row in reader:
            if len(row) < 17:
                continue
            code = row[0].strip().upper()
            name = row[4].strip()
            capital = row[5].strip()
            geonameid = row[16].strip()
            if not code or not name:
                continue
            countries[code] = {
                "name": name,
                "capital": capital,
                "geonameid": geonameid,
            }
    return countries


def _parse_cities(zip_path: str) -> list:
    cities = []
    with zipfile.ZipFile(zip_path) as archive:
        with archive.open("cities15000.txt") as raw:
            for line in io.TextIOWrapper(raw, encoding="utf-8", errors="replace"):
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 15 or parts[6] != "P":
                    continue
                try:
                    population = int(parts[14] or 0)
                except ValueError:
                    population = 0
                cities.append(
                    {
                        "id": parts[0],
                        "name": parts[1].strip(),
                        "ascii": parts[2].strip(),
                        "country": parts[8].strip().upper(),
                        "admin1": parts[10].strip(),
                        "lat": round(float(parts[4]), 4),
                        "lon": round(float(parts[5]), 4),
                        "pop": population,
                        "code": parts[7].strip(),  # PPLC = capital
                    }
                )
    return cities


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cities-zip", help="Path to cities15000.zip")
    parser.add_argument("--country-info", help="Path to countryInfo.txt")
    args = parser.parse_args()

    workdir = tempfile.mkdtemp(prefix="cybertob_geo_")
    cities_zip = args.cities_zip or os.path.join(workdir, "cities15000.zip")
    country_info = args.country_info or os.path.join(workdir, "countryInfo.txt")
    _download(CITIES_URL, cities_zip)
    _download(COUNTRIES_URL, country_info)

    countries = _parse_countries(country_info)
    cities = _parse_cities(cities_zip)

    # Attach capital coordinates. Prefer the PPLC feature, then the city
    # whose geonameid matches countryInfo's capital id, then the largest
    # city in that country.
    by_id = {city["id"]: city for city in cities}
    by_country = {}
    for city in cities:
        by_country.setdefault(city["country"], []).append(city)

    for code, country in countries.items():
        candidates = by_country.get(code, [])
        capital = None
        for city in candidates:
            if city["code"] == "PPLC":
                capital = city
                break
        if capital is None and country.get("geonameid"):
            capital = by_id.get(country["geonameid"])
        if capital is None and candidates:
            capital = max(candidates, key=lambda item: item["pop"])
        if capital:
            country["lat"] = capital["lat"]
            country["lon"] = capital["lon"]
        country.pop("geonameid", None)

    payload = {
        "source": "GeoNames cities15000 + countryInfo",
        "license": "CC BY 4.0",
        "generated": "2026-11-02",
        "countries": countries,
        "cities": cities,
    }

    os.makedirs(_OUT_DIR, exist_ok=True)
    with gzip.open(_OUT_FILE, "wt", encoding="utf-8", compresslevel=9) as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))

    size_mb = os.path.getsize(_OUT_FILE) / (1024 * 1024)
    print(f"Wrote {_OUT_FILE} ({size_mb:.2f} MB, {len(cities)} cities, {len(countries)} countries)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
