# Offline geocoding dataset

`cities.json.gz` is generated from **GeoNames**:

- https://www.geonames.org/
- `cities15000.zip` — populated places with population above 15,000
- `countryInfo.txt` — country names and capitals

GeoNames data is licensed under the **Creative Commons Attribution 4.0
License (CC BY 4.0)**: https://creativecommons.org/licenses/by/4.0/

The dataset is bundled locally so that weather questions do not send the
user's city or country name to a third-party geocoding service. Only the
rounded latitude/longitude is sent to Open-Meteo to fetch the forecast.

To refresh it, run:

```
py scripts/build_geo_dataset.py
```

The build script downloads the source files, regenerates the compressed
JSON, and does not require an API key.
