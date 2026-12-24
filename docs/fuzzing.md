# Fuzzing のやり方：値を変えるか、シナリオ自体を変えるか

## 1. パラメータ Fuzzing：シナリオは固定し、値だけを変える

Scenic ファイルの中の `param x = Range(a, b)`・`Options([...])`・`DiscreteRange(a, b)` を、Fuzzer が自動で探索の対象にします。`adsfuzz space シナリオ` で、どの値が対象になったかを確認できます。

ただし、使う経路の番号や危険のパターン（車か歩行者か）のように、置く物そのものを左右する値には注意が必要です。スライド 13 にあるとおり、Scenic では乱数の値で `if` 分岐できません。そこでこれらの値はシナリオ側では具体値で宣言しておき、探索範囲を別ファイル `<シナリオ名>.space.yaml` に書きます。Fuzzer は毎回すべての値を具体値にして渡すので、分岐の制約には当たりません。
Scenic 公式の検証ツール VerifAI と同じ考え方です。

## 2. 構造 Fuzzing：Scenic プログラムそのものを生成し、変異させる

`--structural` を付けると、Fuzzer は「シナリオの設計図」（genome、JSON）から Scenic プログラムを生成します。変異のたびに、次のような変更が加わります。

- 車・歩行者・障害物を足す、減らす、別の種類に替える
- 置き場所（どの交差車線・横断歩道・隣の車線か）を替える
- 速さや発進のタイミングを少しずらす
- 信号の色、車種、ego の出発位置、経路を替える

生成したコードには具体値しか入らないので、台数や種類も自由に変えられます。DriveFuzz や ScenarioFuzz がシナリオの種（seed）を変異させるのと同じ発想を、Scenic プログラムの上で行っています。生成されるコードは `adsfuzz gen --seed 3` で確認できます。

## 3. 変えられる要素

| 要素 | 具体例 | 変える場所 |
|---|---|---|
| ego の経路・出発位置・ゴール | 経路の番号、出発位置 | 経路の一覧（必ず信号交差点を通る 64 本） |
| 周りの車 | 車種（乗用車・トラック・バス・二輪）、速さ、信号無視・割り込み・急ブレーキ・追従 | behavior |
| 歩行者 | どの横断歩道か、歩く速さ、渡り始めるタイミング、向き | behavior |
| 障害物 | 経路上の位置、横へのずれ | シナリオ |
| 信号 | 各信号の色、色の切り替え | `TrafficSignal` |
| 認識の不具合 | 見落とし確率、位置のずれ、遅れ、見える距離 | ブリッジの検出センサ設定 |
| Autoware の設定 | 任意のパラメータ | `configs/*.yaml` の `stack.autoware_params` |

## 4. 次に試す値の選び方（戦略）

| 名前 | 動き | 近い既存研究 |
|---|---|---|
| `random` | 毎回ランダムに選ぶ。比較用 | Scenic 自体のサンプリング |
| `ga`（既定） | 危なさの点数が高い候補を親にして交配・突然変異させる。新しい種類の異常を見つけた候補には点数を上乗せする | AV-Fuzzer、scenoRITA |
| `mutation` | 面白かった入力を貯めておき、そこから変異を重ねる | DriveFuzz（AFL 風） |

<a id="oracles"></a>
## 5. 異常の判定（オラクル）

| 名前 | 判定の内容 |
|---|---|
| `collision` | ego が他の物体と重なった |
| `near_miss` | 最小距離が 0.3 m 未満（衝突はなし） |
| `hard_brake` | ego の減速度が 6 m/s² を超えた |
| `red_light` | 赤信号のまま交差点に入った |
| `off_road` | ego の中心が 1 秒以上、道路の外にあった |
| `speeding` | 制限速度の 1.2 倍を超えた |
| `stuck` | ゴールに着かないまま 30 秒以上止まっていた |
| `goal_not_reached` | 制限時間内にゴールに着かなかった |
| `mrm` | Autoware が緊急停止など（MRM）に入った |

閾値は設定ファイルの `oracle:` で変えられます。違反がまだ見つかっていない段階でも、最小距離・最小 TTC（衝突までの余裕時間）・最大減速度から「危なさの点数」を計算し、それを手がかりに探索を進めます。

<a id="targets"></a>
## 6. Fuzz target：スライドの項目ごとに「何を変えるか」を選ぶ

`--targets` で、変える対象（fuzz target）を組み合わせて指定します。1 件の入力は `{"targets": {名前: 値}}` の形になり、各 target がその値を 1 回分の実行計画（`RunPlan`）に書き込みます。一覧は `adsfuzz targets -v` で見られます。

| target | 変えるもの | スライド | lite | SS2 | AWSIM |
|---|---|---|:-:|:-:|:-:|
| `ego` | 経路・出発位置・ゴール・終了条件（時間/到達） | 5–6 | ✓ | ✓ | ✓ |
| `actors` | 車・歩行者・障害物の数と種類、置き場所、Action の列（スライド 7 の 11 種）、出現・消滅の時刻 | 7–10, 13 | ✓ | ✓ | ✓ |
| `signals` | 信号の色の切り替え（色と長さの列、開始のずれ） | 11 | ✓ | ✓ | ✓ |
| `seed` | Scenic の乱数の種 | — | ✓ | ✓ | ✓ |
| `params` | 既存シナリオの `param`（1 と同じ。`--scenario` が必要） | 11 | ✓ | ✓ | ✓ |
| `perception` | 見落とし確率・位置のずれ・遅れ・見える距離 | 12（認識） | ✓ | ✓ | — |
| `sensors` | センサの取り付け位置/角度のずれ（キャリブレーション）、LiDAR の本数・分解能、IMU のノイズ | 12（センサ構成） | — | ✓ | ✓ |
| `autoware` | Autoware のパラメータ（`configs/autoware_params.yaml` の 18 個から 1–3 個） | 12（内部設定） | — | ✓ | ✓ |
| `map` | **Autoware だけに渡す**地図の改変：制限速度、信号の削除、停止線の移動、道路形状の歪み、点群のずれ・欠け | 12（道路・信号） | — | ✓ | ✓ |
| `environment` | 太陽の高さ・向き・明るさ、霧、露出、雨 | 12（天気・時間帯） | — | — | ✓※ |

まとめ名：`scenario`（= ego, actors, signals, seed）、`slide-12`（= perception, sensors, autoware, map, environment）、`all-ss2`、`all-awsim`。使えない backend では、その target は飛ばされ、結果の `notes` に理由が残ります。

`seed`・`perception`・`sensors`・`autoware`・`map`・`environment` は、既にあるシナリオを変える target です。これらだけを指定するときは `--scenario S.scenic` を付けるか、シナリオを作る target（`ego`・`actors`・`signals`）と組み合わせてください。どちらもないと、最初にエラーで止まります。

```bash
adsfuzz targets -v                                            # 一覧（数秒）
adsfuzz sample --targets scenario --show-scenic               # 生成される Scenic を見る（数秒）
adsfuzz fuzz --backend lite --targets scenario,perception --runs 200 --out /data/runs/t1   # 約 1 分
adsfuzz fuzz --config configs/ss2.yaml --targets all-ss2 --runs 20 --workers 2 --out /data/runs/t2   # 約 20 分
adsfuzz fuzz --config configs/ss2.yaml --targets autoware --scenario scenarios/intersection_signal_violation.scenic --runs 20 --out /data/runs/t3   # 約 40 分（1 並列）
python3 tools/verify_targets.py static each-lite ss2 each-ss2 awsim each-awsim   # 全 target の動作確認（約 4 時間）
```

`verify_targets.py` の段ごとの目安：`static` 約 1 分、`each-lite` 約 2 分、`ss2` 約 1 時間、`each-ss2` 約 1 時間、`awsim` 約 1 時間、`each-awsim` 約 1 時間。必要な段だけを並べて指定できます（例：`each-awsim=environment,map`）。

仕組みのメモ：

- `autoware` と `sensors` のキャリブレーションは、Autoware の設定パッケージを実行ごとにコピーして YAML を書き換え、`AMENT_PREFIX_PATH` の先頭に置くことで反映します（`adsfuzz/overlay.py`）。書き換えた値は `notes` に `max_vel: 16.67 -> 2.78` の形で残ります。
- `map` は、SS2 と AWSIM には元の地図を、Autoware にだけ改変した地図を渡します（`ros2_ws/src/adsfuzz_bridge/launch/autoware_wrapper.launch.py`）。3D の街並みは実行ごとに作り直せないため、「Autoware の地図と現実がずれている」状況として扱います。オラクルも元の地図で判定します。
- `actors` の出現・消滅は、スライド 13 の方法そのものです。最初は 300 m 以上離れた所に置き、指定時刻に所定の位置へ移す、または消します。
- ※ `environment` は AWSIM に `scripts/awsim_patches/AdsfuzzEnvironment.cs` を組み込んで再ビルドすると有効になります（`scripts/build_awsim.sh` が組み込みます。ビルドは約 15〜30 分。2026-12-11 に組み込み済み）。夜は太陽を消すだけでは空の光で明るいままなので、太陽の高さに応じて画面全体を暗くします（高さ 6 度で 0 EV、-6 度以下で -3 EV＝1/8 の明るさ）。露出（`exposure_bias`）も同じ方法で効かせます。街灯や信号の灯火だけを明るく残すことはできません。
- 雨（`rain` と `rain_mmh`＝1 時間あたりの雨量 0.5〜50 mm）は近似です。AWSIM の LiDAR 部品（RGL）にある物理的な雨のモデルは有償の拡張が必要で使えないため、次のように作っています。
  - カメラ：カメラの前に落ちる雨粒、濡れて光る路面、暗い空、見通しの低下（4000 × 雨量^-0.7 m。10 mm/h で約 800 m）
  - LiDAR：0.1 秒ごとに、雨量に応じた割合（0.015 × 雨量^0.7。10 mm/h で 7.5 %、50 mm/h で 23 %）の光線を返らないようにし、距離の誤差を雨量 1 mm/h あたり 3 mm 増やす
  - 雨粒が LiDAR に映る点（近くに出る偽の点）は再現していません。
- 地図の点群（`pointcloud_map.pcd`）は、道路地図の一部しかカバーしていません。全区間に点群がある経路は 64 本中 50 本です（`adsfuzz/map/coverage.py` が計算し、`~/.cache/adsfuzz/` に保存）。点群のない所では LiDAR による位置合わせ（NDT）ができず、MRM が続いたり、自己位置の初期化が通らなかったりします。そのため `configs/awsim.yaml` では `ego: {routes: pcd}` で、点群のある経路だけを使います。ego を変えないときの既定の経路も 0 番（点群 100 %）にしました（以前の 3 番は 11 %）。
- サーバの負荷が高いと（load average 70 前後）、AWSIM の走行で MRM が 0.05〜0.5 秒ずつ何十回も出入りし、急ブレーキ（`hard_brake`）も記録されやすくなります。走行は最後まで続き、ゴールにも着きます。結果を見るときは、負荷の低いときに回すか、この 2 つを割り引いてください。
- それでも自己位置の初期化（`/api/localization/initialize`）が通らず、Autoware が走り出せないときがあります（例：点群のない経路 21 番。手書きのシナリオで経路を指定した場合など）。その実行は `rejected`（`error` が `engage_failed: ...`）として記録され、Fuzzing はその入力を避けます。ツールのエラー（`error`）とは数えません。

## 7. Fuzzing できている根拠：target ごとに「値が変わり、それが届き、走りが変わった」ことを確かめた

`python3 tools/verify_targets.py static each-lite ss2 each-ss2 awsim each-awsim` で確かめた結果です（2026-12-12）。各 target について、次の 3 点を見ています。

1. **値が変わる**：実行ごとに、その target の値（結果の `x`）がすべて異なる。
2. **値が届く**：シミュレータや Autoware のログ、書き換えた設定ファイル、地図、TF に、その値が現れる。
3. **走りが変わる**：わざと極端な値を与えると、ego の速さ・止まる位置・違反などが、値を変えないときと比べて変わる。

結果の数値は、ふだんの Fuzzing（3 回ずつなど）と、極端な値を 1 つずつ与えた確認の走行の両方から取っています。

| target | 変えた値の例（`x`） | 値が届いた証拠 | 走りの変化 |
|---|---|---|---|
| `ego` | 経路 49 / 51 / 17 番、出発位置 9〜23 m、ゴールの手前 15〜26 m | 経路ごとに出発位置とゴールが変わる（lite 20 回、SS2 3 回、AWSIM 2 回で値はすべて異なる） | 経路 17 番ではゴールに届かず（`goal_not_reached`）、49・51 番では到達 |
| `actors` | バスの並走、二輪の信号無視、割り込みなど。車種・速さ・出現/消滅の時刻 | SS2 にすべての指示（Action）が出て、すべて受け付けられた。歩行者が指定時刻に現れ、車は 30 秒で消えた | 最も近づいた距離が 77.9 m / 4.1 m / 0.8 m と変わる。lite では衝突も出た |
| `signals` | ego 側の信号の色と長さの列（例：赤 24.6 秒→赤、緑 18 秒→緑） | 信号を赤にすると ego が停止線で止まる | 赤：11 m で停止。緑：166 m 走って交差点を通過 |
| `seed` | Scenic の乱数の種（173879092 など） | 同じシナリオから、置き場所の違う場面が作られる | lite 20 回中 6 回で衝突、SS2 ではニアミス（最も近づいた距離 0.1 m）が 1 回 |
| `params` | 既存シナリオの `param`（信号無視の車の速さ 8.4〜11.0 m/s、助走 26〜43 m など） | シナリオの `param` が実行ごとに変わる | 最も近づいた距離が 3.1〜9.5 m と変わる |
| `perception` | 見落とし確率 0.15〜0.55、位置のずれ 0.2〜0.7 m、遅れ 0.2〜0.5 秒、見える距離 62〜146 m | SS2 の認識の設定に入る | 見落とし確率 1.0 で、障害物の前で止まらずに衝突（値を変えないときは手前で止まる）。lite では最も近づいた距離が 0.5〜13.4 m と変わる。AWSIM では認識を差し替えられないため飛ばす |
| `sensors` | 取り付け位置のずれ ±0.1 m、角度のずれ ±0.03 rad（GNSS・カメラ・LiDAR など） | Autoware の `sensor_kit_calibration.yaml` を書き換えた。AWSIM では Autoware の TF の LiDAR の向きが 1.575 → 1.635 rad に変わった | 走行は最後まで続く（ずれが小さいため、挙動は大きくは変わらない） |
| `autoware` | `max_vel`、`normal_max_acc`、NDT の閾値、AEB の反応時間、信号の停止の余裕など 18 個から 1〜3 個 | 設定ファイルの値が `max_vel: 16.67 -> 2.78` の形で書き換わる（結果の `notes`） | `max_vel` を 2.78 にすると、最高速度が 10.7 → 3.0 m/s になる |
| `map` | 制限速度 ×0.3、信号の削除、停止線の移動 ±3 m、道路形状の歪み、点群のずれ・欠け | Autoware が改変した地図を読み込んだ（起動ログ）。`notes` に「停止線を +1.53 m 動かした」「321 点を最大 0.97 m 曲げた」「77,187 点を消した」などが残る | 信号の削除で赤信号を無視（`red_light`）。制限速度 ×0.3 で最高速度 10.7 → 4.3 m/s。道路の歪みと停止線の移動で、その場から動かなくなった例もある |
| `environment` | 太陽の高さ 70〜82 度・明るさ ×0.7〜1.1、霧 690〜810 m、露出、雨 | AWSIM のログに「太陽の明るさ 0」「霧 30 m」「明るさ -3.75 EV」「雨 30 mm/h」などが出る | カメラ映像の明るさの平均：昼 約 80 → 夜と霧 約 5。雨で LiDAR の点が 23,235 → 19,455。夜と霧では 135 m で止まり、ゴールに届かない（昼は 219 m でゴール） |

確かめた範囲：

| 確認 | 結果 |
|---|---|
| lite で target ごとに 20 回 | 6 / 6 の target で、値がすべて異なり、すべて最後まで動いた |
| SS2 で target ごとに 3 回 | 9 / 9 |
| AWSIM で target ごとに 2 回 | 9 / 9（`perception` は飛ばされることを確認） |
| 極端な値を与えたときの走り（上の表の「走りの変化」） | SS2 20 / 20、AWSIM 11 / 11 |

---
次に読む：[設定ファイル](configuration.md)（backend・campaign・oracle の書き方） ｜ [README に戻る](../README.md)
