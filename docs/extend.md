# 拡張する

- **シナリオを足す**：`scenarios/` に `.scenic` を置き、先頭に `model adsfuzz.scenic_ss2.model` と書きます。`mapapi.ego_routes()`（経路の一覧）と `mapapi.hazards(経路)`（その経路と交わる車線・横断歩道・隣の車線）を使うと、どの経路を選んでも意味のある配置になります。`scenarios/cut_in_and_brake.scenic` が短い例です。
- **behavior を足す**：`model.scenic` に Scenic の言葉だけで書けます。既存の Action を組み合わせ、条件や待ちを書きます。
- **Action を足す**：スライド 14 と同じく 3 か所に手を入れます。Scenic 側（`actions.py`）、やり取りの形式（`adsfuzz/bridge/base.py`）、SS2 側（`bridge_node.cpp` の `applyCommand`）です。lite（`lite.py`）にも同じ動きを足しておくと、Autoware なしで試せます。
- **異常の判定を足す**：`adsfuzz/fuzz/oracles.py` の `evaluate` に追加し、`SEVERITY` に重みを付けます。
- **戦略を足す**：`Strategy` を継承して `ask`（次の候補を出す）と `tell`（結果を受け取る）を書き、`STRATEGIES` に登録します。
- **テスト**：`scripts/run.sh scripts/test.sh` で lite のテスト一式が走ります。


## 既存研究との対応

| 研究 | 中心のアイデア | ADSFuzz での対応 |
|---|---|---|
| Scenic / VerifAI（PLDI 2019、CAV 2019） | シナリオを確率プログラムとして書き、その空間で反例を探す | パラメータ Fuzzing、`random` 戦略 |
| AV-Fuzzer（ISSRE 2020） | GA で周りの車の動きを探し、安全距離を点数にする | `ga` 戦略、最小距離・TTC による点数 |
| DriveFuzz（CCS 2022） | シナリオの種を変異させ、運転の質の指標で探索を導く | 構造 Fuzzing、`mutation` 戦略 |
| ScenarioFuzz（ISSTA 2024） | 地図のつながりから種を作り、変異させる | 経路の一覧と、交差車線・横断歩道などの置き場所の一覧 |
| scenoRITA（TSE 2023） | 制約付きの GA と、違反の重複除去 | 異常の種類ごとの重複除去と点数の上乗せ |
| ScenicNL など（LLM で Scenic を生成） | 自然言語から Scenic プログラムを作る | 構造 Fuzzing の生成部分を差し替えれば取り込める |

---
次に読む：[注意点・用語・困ったとき](notes.md)（つまずきやすい所と用語集） ｜ [README に戻る](../README.md)
