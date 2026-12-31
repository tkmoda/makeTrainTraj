"""時刻表CSVと線路データ(geodata.gpkg)から、列車ごとのCZMLを生成する。

Python標準ライブラリだけで動く。

    python3 make_czml.py                          全列車を ../train-viewer/traindata に出力
    python3 make_czml.py time_hayabusa_down_19781003   指定した列車だけ出力
    python3 make_czml.py --out DIR --tolerance 20 出力先と、間引きで許容する位置のずれ(m)を指定
"""
import argparse
import copy
import csv
import datetime
import json
import math
import sqlite3
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JST = datetime.timezone(datetime.timedelta(hours=9))
STANDARD_TIME = datetime.datetime(1980, 4, 1, 12, 0, 0, tzinfo=JST)  # 24時間ループの開始時刻
DAY = 86400
EARTH_RADIUS = 6371008.8
JOIN_LIMIT = 100  # 線路をつなぐとき、端どうしの離れをどこまで許すか(m)
STATION_LIMIT = 1000  # 駅と線路がこれ以上(m)離れていたらエラーにする


# ---------- GISデータの読み込み ----------
def parse_geometry(blob):
    """GeoPackageのジオメトリを座標のリストに変換する(Point / LineString / Multi*)。"""
    envelope = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}[(blob[3] >> 1) & 7]
    pos = 8 + envelope

    def read():
        nonlocal pos
        endian = "<" if blob[pos] else ">"
        code = struct.unpack_from(endian + "I", blob, pos + 1)[0]
        pos += 5
        dim = {0: 2, 1: 3, 2: 3, 3: 4}[code // 1000]
        kind = code % 1000

        def points(n):
            nonlocal pos
            v = struct.unpack_from("%s%dd" % (endian, n * dim), blob, pos)
            pos += 8 * n * dim
            return [v[i:i + 2] for i in range(0, len(v), dim)]

        if kind == 1:
            return points(1)[0]
        count = struct.unpack_from(endian + "I", blob, pos)[0]
        pos += 4
        return points(count) if kind == 2 else [read() for _ in range(count)]

    return read()


def meters(a, b):
    """2点(経度, 緯度)間の距離(m)。"""
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * EARTH_RADIUS * math.asin(math.sqrt(h))


class GeoData:
    def __init__(self, path):
        self.db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        self.tracks = {}
        self.stations = {}

    def line(self, layer, name):
        """軌跡1本の座標を返す。"""
        rows = self.db.execute('SELECT geom FROM "%s" WHERE name = ?' % layer, (name,)).fetchall()
        if len(rows) != 1:
            raise ValueError("軌跡 %s が%d件あります（1件だけ必要）" % (name, len(rows)))
        lines = parse_geometry(rows[0][0])
        if len(lines) != 1:
            raise ValueError("軌跡 %s が複数の線に分かれています" % name)
        return lines[0]

    def track(self, layer, names):
        """軌跡の座標と、始点からの累積距離(m)を返す。名前がリストなら、端どうしをつないで1本にする。"""
        names = (names,) if isinstance(names, str) else tuple(names)
        if (layer, names) not in self.tracks:
            coords = self.line(layer, names[0])
            for name in names[1:]:
                other = self.line(layer, name)
                gap, coords, other = min(
                    ((meters(a[-1], b[0]), a, b) for a in (coords, coords[::-1]) for b in (other, other[::-1])),
                    key=lambda x: x[0])
                if gap > JOIN_LIMIT:
                    raise ValueError("軌跡 %s の端が%.0fm離れていてつながりません" % (name, gap))
                coords = coords + (other[1:] if gap == 0 else other)
            dist = [0.0]
            for a, b in zip(coords, coords[1:]):
                dist.append(dist[-1] + meters(a, b))
            self.tracks[layer, names] = coords, dist
        return self.tracks[layer, names]

    def station(self, layer, name):
        """駅の候補座標を返す。"""
        if layer not in self.stations:
            found = {}
            query = 'SELECT "旧駅名", geom FROM "%s" WHERE "夜行列車停車駅" = 1' % layer
            for station, geom in self.db.execute(query):
                found.setdefault(station, []).append(parse_geometry(geom))
            self.stations[layer] = found
        return self.stations[layer].get(name, [])


# ---------- 時刻表 ----------
def read_timetable(path):
    """[(駅名, 基準時刻からの秒数)] を返す。始発が最初の24時間に入るように日付をずらす。"""
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = [(r["駅名"], datetime.datetime.strptime(r["時刻"], "%Y/%m/%d %H:%M").replace(tzinfo=JST))
                for r in csv.DictReader(f) if r["駅名"]]
    shift = min((t - STANDARD_TIME).days for _, t in rows) * DAY
    stops = [(name, (t - STANDARD_TIME).total_seconds() - shift) for name, t in rows]
    for (a, ta), (b, tb) in zip(stops, stops[1:]):
        if tb < ta:
            raise ValueError("時刻が前後しています: %s → %s" % (a, b))
        if a == b and tb - ta > 3 * 3600:
            print("  注意: %s に%.1f時間停車しています" % (a, (tb - ta) / 3600))
    return stops


def summarize_stops(stops):
    """画面に出す時刻表 [[駅名, 着(秒), 発(秒)]] を作る。同じ駅が続く行は着と発にまとめる。

    時刻が1つだけの駅は、終着なら着、それ以外は発とする。
    """
    groups = []
    for name, t in stops:
        if groups and groups[-1][0] == name:
            groups[-1][1].append(int(t))
        else:
            groups.append((name, [int(t)]))
    result = []
    for i, (name, times) in enumerate(groups):
        if len(times) > 1:
            result.append([name, times[0], times[-1]])
        elif i == len(groups) - 1:
            result.append([name, times[0], None])
        else:
            result.append([name, None, times[0]])
    return result


# ---------- 列車の位置 ----------
def nearest_node(coords, candidates):
    """駅の候補に最も近い軌跡の点番号と、その距離(m)を返す。"""
    best = None
    for lon, lat in candidates:
        k = math.cos(math.radians(lat))
        i = min(range(len(coords)),
                key=lambda n: ((coords[n][0] - lon) * k) ** 2 + (coords[n][1] - lat) ** 2)
        d = meters(coords[i], (lon, lat))
        if best is None or d < best[1]:
            best = i, d
    return best


def simplify(samples, tolerance):
    """同じ時刻での位置のずれが tolerance(m) 以内に収まるように点を間引く。両端は必ず残す。"""
    if tolerance <= 0 or len(samples) < 3:
        return samples
    ky = math.radians(1) * EARTH_RADIUS
    kx = ky * math.cos(math.radians(samples[0][2]))
    keep, stack = {0, len(samples) - 1}, [(0, len(samples) - 1)]
    while stack:
        a, b = stack.pop()
        (ta, xa, ya), (tb, xb, yb) = samples[a], samples[b]
        worst, at = tolerance, None
        for i in range(a + 1, b):
            t, x, y = samples[i]
            f = (t - ta) / (tb - ta)
            e = math.hypot((x - xa - (xb - xa) * f) * kx, (y - ya - (yb - ya) * f) * ky)
            if e > worst:
                worst, at = e, i
        if at is not None:
            keep.add(at)
            stack += [(a, at), (at, b)]
    return [samples[i] for i in sorted(keep)]


def make_samples(stops, coords, dist, find_station, tolerance):
    """[(秒数, 経度, 緯度)] を時刻順に返す。駅間は一定の速さで走るものとする。"""
    nodes = []
    for name, _ in stops:
        candidates = find_station(name)
        if not candidates:
            raise ValueError("駅一覧に %s がありません" % name)
        node, off = nearest_node(coords, candidates)
        if off > STATION_LIMIT:
            raise ValueError("%s が線路から%.0fm離れています" % (name, off))
        nodes.append(node)

    moves = [b - a for a, b in zip(nodes, nodes[1:]) if a != b]
    if min(moves) < 0 < max(moves):
        raise ValueError("駅の順番が線路の順番と合っていません")

    result = []
    for (a, ta), (b, tb) in zip(zip(nodes, (t for _, t in stops)), zip(nodes[1:], (t for _, t in stops[1:]))):
        if ta == tb:
            if a != b:
                raise ValueError("移動時間が0分の区間があります")
            continue
        if a == b:
            leg = [(ta, *coords[a]), (tb, *coords[b])]
        else:
            step = 1 if b > a else -1
            leg = [(ta + (tb - ta) * (dist[i] - dist[a]) / (dist[b] - dist[a]), *coords[i])
                   for i in range(a, b + step, step)]
        leg = simplify(leg, tolerance)
        result += leg if not result else leg[1:]
    return result


# ---------- CZML ----------
def pack(samples):
    """CZML用に丸めて並べる。丸めた結果、時刻が進まない点は除く(停車駅の点は秒単位なので残る)。"""
    out, last = [], None
    for i, (t, lon, lat) in enumerate(samples):
        t = round(t, 1)
        if last is not None and t <= last:
            continue
        if i < len(samples) - 1 and not float(t).is_integer() and t >= samples[i + 1][0]:
            continue
        out += [int(t) if float(t).is_integer() else t, round(lon, 5), round(lat, 5), 0]
        last = t
    return out


def make_czml(train_id, name, positions, base):
    """24時間でループさせるため、日をまたぐ列車は1日ずつ早めた複製も作る。"""
    window = "%s/%s" % (STANDARD_TIME.isoformat(), (STANDARD_TIME + datetime.timedelta(days=1)).isoformat())
    result = [{"id": "document", "name": "name", "version": "1.0"}]
    for i in range(int(positions[-4] // DAY) + 1):
        entity = copy.deepcopy(base)
        entity.update(id=train_id + str(i), name=name, description="", availability=window)
        entity["position"] = {
            "epoch": (STANDARD_TIME - datetime.timedelta(days=i)).isoformat(),
            "cartographicDegrees": positions,
        }
        result.append(entity)
    return result


def main():
    parser = argparse.ArgumentParser(description="時刻表と線路データからCZMLを生成する")
    parser.add_argument("trains", nargs="*", help="列車ID（省略すると全列車）")
    parser.add_argument("--out", type=Path, default=ROOT.parent / "train-viewer" / "traindata")
    parser.add_argument("--tolerance", type=float, default=2, help="間引きで許容する位置のずれ(m)。0で間引かない")
    args = parser.parse_args()

    settings = {Path(t["timetable_filename"]).stem: t
                for t in json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))}
    unknown = [t for t in args.trains if t not in settings]
    if unknown:
        parser.error("settings.json にない列車です: " + ", ".join(unknown))
    base = json.loads((ROOT / "czml_base.json").read_text(encoding="utf-8"))
    args.out.mkdir(parents=True, exist_ok=True)

    geodata, failed = {}, []
    for train_id in args.trains or settings:
        t = settings[train_id]
        print("%s（%s）" % (t["name"], train_id))
        try:
            geo = geodata.setdefault(t["geodata_filename"], GeoData(ROOT / t["geodata_filename"]))
            coords, dist = geo.track(t["trajectory_layername"], t["trajectory_name"])
            stops = read_timetable(ROOT / "timetable" / t["timetable_filename"])
            samples = make_samples(stops, coords, dist,
                                   lambda name: geo.station(t["station_layername"], name), args.tolerance)
            czml = make_czml(train_id, t["name"], pack(samples), base)
        except (ValueError, OSError, sqlite3.Error) as error:
            print("  エラー: %s" % error)
            failed.append(train_id)
            continue
        text = json.dumps(czml, ensure_ascii=False, separators=(",", ":"))
        (args.out / (train_id + ".czml")).write_text(text, encoding="utf-8")

    # 停車駅と時刻の一覧は、指定した列車にかかわらず全列車分を書き出す
    timetables = {train_id: summarize_stops(read_timetable(ROOT / "timetable" / t["timetable_filename"]))
                  for train_id, t in settings.items()}
    (args.out / "timetables.json").write_text(
        json.dumps(timetables, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    if failed:
        sys.exit("%d件を生成できませんでした: %s" % (len(failed), ", ".join(failed)))
    print("完了")


if __name__ == "__main__":
    main()
