# 仕組み：Scenic の指示を「ブリッジ」が SS2 に伝え、ego は Autoware が運転する

```
 Fuzzer ── 次に試す値・シナリオを決める（GA など）
   │
   ▼
 Scenic（シナリオを読み、値を決めて場面を作る）
   │  毎ステップの指示（速さを変える、車線を変える、信号を赤にする…）
   ▼
 ブリッジ adsfuzz_bridge（C++ の ROS 2 ノード）── ZeroMQ で Scenic とつながる
   │  SS2 の API（traffic_simulator::API）を呼ぶ
   ▼
 SS2 ──┬── simple_sensor_simulator（既定。描画なし）または AWSIM
       └── Autoware 2.1.1（SS2 が自動で起動し、ego を運転する）
   │
   ▼
 走行記録（trace）→ 異常の判定（オラクル）→ 危なさの点数 → Fuzzer に返す
```

1 回の実行（run）の流れは、スライドの「①読み込む → ②値を決定する → ③置く → ④動かす → ⑤終える」と同じです。違いは 2 点あります。
1 点目は、②の値を Fuzzer が決めることです。
2 点目は、⑤の後に異常の判定を挟み、その結果で次に試す値を選ぶことです。

lite モードでは、ブリッジ・SS2・Autoware の部分が Python の簡易シミュレータ（`adsfuzz/bridge/lite.py`）に置き換わります。Scenic とのやり取りは同じ形式なので、同じシナリオがそのまま動きます。

主なファイルの場所は次のとおりです。

| 役割 | 場所 |
|---|---|
| シナリオ | `scenarios/*.scenic` |
| Scenic の部品（物体・behavior・Action） | `adsfuzz/scenic_ss2/model.scenic`、`actions.py` |
| 地図（Lanelet2 → Scenic） | `adsfuzz/map/lanelet2.py`、`adsfuzz/scenic_ss2/mapapi.py` |
| ブリッジ | `ros2_ws/src/adsfuzz_bridge/` |
| Fuzzer（探索空間・戦略・異常判定） | `adsfuzz/fuzz/` |
| 1 回の実行、スタックの起動と停止 | `adsfuzz/runner.py`、`adsfuzz/bridge/stack.py` |

---

---
次に読む：[拡張する](extend.md)（シナリオや判定の足し方、既存研究との対応） ｜ [README に戻る](../README.md)
