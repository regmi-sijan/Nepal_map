"""Build the public starter map from the project's bundled data."""
import argparse
import gzip
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ATTRIBUTION = {
    "districts": "National Geoportal of Nepal",
    "units": "National Geoportal of Nepal",
    "roads": "Natural Earth",
    "places": "GeoNames",
}


def feature(layer, row):
    properties = {key: value for key, value in row.items() if key not in {"geometry", "pt"}}
    if layer == "roads":
        geometry = {"type": "LineString", "coordinates": row["geometry"]}
    elif layer == "places":
        geometry = {"type": "Point", "coordinates": row["pt"]}
    else:
        geometry = row["geometry"]
        properties["center"] = row["pt"]
    return {"type": "Feature", "geometry": geometry, "properties": properties}


def build(output):
    output.mkdir(parents=True, exist_ok=True)
    for name in ("index.html", "map.js", "style.css"):
        shutil.copyfile(ROOT / "pages" / name, output / name)
    shutil.copytree(ROOT / "web" / "vendor", output / "vendor", dirs_exist_ok=True)
    for layer, credit in ATTRIBUTION.items():
        with gzip.open(ROOT / "data" / "starter" / f"{layer}.json.gz", "rt", encoding="utf-8") as source:
            features = [feature(layer, row) for row in json.load(source)]
        data = {"type": "FeatureCollection", "attribution": credit, "features": features}
        (output / f"{layer}.geojson").write_text(
            json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
