# train-traj-generator（makeTrainTraj）

時刻表と線路データから、`train-viewer` で使うデータを作るツールです。Python 3.8以降の標準ライブラリだけで動きます。

## 使い方

`train-viewer` を隣のフォルダに置いて実行すると、その中に直接出力します。

```bash
python3 make_czml.py                              # 全列車
python3 make_czml.py time_hayabusa_down_19781003  # 1本だけ
python3 make_routes.py                            # 地図の赤い路線
```

| 出力 | 作るもの |
|---|---|
| `traindata/time_*.czml` | `make_czml.py`：列車の位置 |
| `traindata/timetables.json` | `make_czml.py`：停車駅と時刻（毎回、全列車分を書き出します） |
| `trajectory2.geojson` | `make_routes.py`：赤い路線 |

どちらも `--out` で出力先、`--tolerance` で間引きのずれ（m、初期値は2）を変えられます。

## 列車を追加する

1. `timetable/` にCSVを作ります。ファイル名は `time_列車名_down_時期.csv` の形にします（上りは `up`）。拡張子を除いたものが列車のIDになります。

   ```csv
   駅名,時刻
   東京,1978/10/2 16:27
   東京,1978/10/2 16:45
   横浜,1978/10/2 17:11
   静岡,1978/10/2 19:13
   静岡,1978/10/2 19:15
   ```

   - 着と発がある駅は2行に分けます。1行だけの駅は発車時刻として扱います（終着駅は到着時刻）。
   - 日付は、日をまたぐ順番がわかれば実際と違っていても構いません。
2. `settings.json` に列車を追加します。

   ```json
   {
     "name": "はやぶさ",
     "geodata_filename": "geodata.gpkg",
     "station_layername": "station",
     "trajectory_layername": "trajectory",
     "trajectory_name": "hayabusa",
     "timetable_filename": "time_hayabusa_down_19781003.csv"
   }
   ```

   2つの線路を続けて走る列車は、`"trajectory_name": ["sakura", "sakura-nagasaki"]` のように並べます。
3. `python3 make_czml.py 列車のID` を実行します。
4. `train-viewer/traindata/trains.json` に列車を追加します。

## エラーが出たとき

| メッセージ | 確認すること |
|---|---|
| 駅一覧に ○○ がありません | `geodata.gpkg` の `station` で、「旧駅名」が一致し、「夜行列車停車駅」が有効になっているか |
| ○○ が線路から ○m離れています | `trajectory_name` の線路が、その駅を通っているか |
| 時刻が前後しています | CSVの日付と時刻 |
| 駅の順番が線路の順番と合っていません | CSVの駅の順番 |

## 計算のしかた

- 駅と駅の間は、一定の速さで走るものとしています。通過駅の時刻や加減速は考えていません。
- 線路の点は、位置のずれが許容値に収まる範囲で間引きます。停車駅の時刻は変わりません。
