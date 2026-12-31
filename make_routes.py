"""地図に赤い線で出す路線(trajectory2.geojson)を、geodata.gpkg の trajectory レイヤーから作る。
複数の路線が同じ線路を通る区間は、一度だけ出力する。

    python3 make_routes.py                 ../train-viewer/trajectory2.geojson に出力
    python3 make_routes.py --tolerance 5   間引きで許容するずれ(m)を指定
"""
import argparse
import json
from pathlib import Path

from make_czml import ROOT, GeoData, meters, parse_geometry, simplify


def simplify_line(coords, tolerance):
    samples = []
    for point in coords:
        if not samples:
            samples.append((0.0, *point))
        elif point != samples[-1][1:]:
            samples.append((samples[-1][0] + meters(samples[-1][1:], point), *point))
    return [[round(lon, 5), round(lat, 5)] for _, lon, lat in simplify(samples, tolerance)]


def new_parts(coords, drawn):
    """線のうち、まだ出力していない部分だけを返す。drawn には出力した線分を記録する。
    東海道本線などは複数の路線に含まれるので、そのまま重ねると地図の表示が重くなる。"""
    parts = []
    joined = False
    for a, b in zip(coords, coords[1:]):
        if a == b:
            continue
        key = (min(a, b), max(a, b))
        if key in drawn:
            joined = False
            continue
        drawn.add(key)
        if joined:
            parts[-1].append(b)
        else:
            parts.append([a, b])
        joined = True
    return parts


def main():
    parser = argparse.ArgumentParser(description="地図に出す路線のGeoJSONを作る")
    parser.add_argument("--out", type=Path, default=ROOT.parent / "train-viewer" / "trajectory2.geojson")
    parser.add_argument("--tolerance", type=float, default=2, help="間引きで許容するずれ(m)")
    args = parser.parse_args()

    features = []
    drawn = set()
    for name, geom in GeoData(ROOT / "geodata.gpkg").db.execute("SELECT name, geom FROM trajectory"):
        geometry = parse_geometry(geom)
        lines = geometry if isinstance(geometry[0], list) else [geometry]
        parts = [part for line in lines for part in new_parts([tuple(p) for p in line], drawn)]
        if not parts:
            continue  # 全区間が他の路線と重なっている
        features.append({
            "type": "Feature",
            "properties": {"name": name},
            "geometry": {"type": "MultiLineString",
                         "coordinates": [simplify_line(line, args.tolerance) for line in parts]},
        })
    text = json.dumps({"type": "FeatureCollection", "features": features},
                      ensure_ascii=False, separators=(",", ":"))
    args.out.write_text(text, encoding="utf-8")
    print("%d本の路線を %s に出力しました" % (len(features), args.out.name))


if __name__ == "__main__":
    main()
