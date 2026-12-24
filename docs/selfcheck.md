# 動作確認：上から順に打てば、lite → SS2 → AWSIM → Fuzzing まで約 1 時間で確かめられる

ADSFuzz が一通り動くかを、自分の手で確かめるためのページです。各手順に「合格の目安」を付けてあるので、結果がそれと合っていれば次へ進みます。
コマンドと時間は、2026-12-16 に RTX 4090 の Ubuntu サーバで確かめたものです。サーバが混んでいると、SS2 と AWSIM は 1.5〜3 倍かかります。

| 手順 | やること | GPU | 時間 |
|---|---|---|---|
| 0 | GPU とディスクの空きを見る | — | 1 分 |
| 1 | テストと lite 1 回 | 不要 | 1 分 |
| 2 | SS2（Autoware）で 1 回 | ほぼ不要 | 約 2 分 |
| 3 | AWSIM で 1 回（カメラ映像つき） | **使う** | 約 4 分 |
| 4 | Fuzzing：lite 200 回、SS2 20 回、AWSIM 2 回 | AWSIM だけ使う | 約 40 分 |
| 5 | 見つかった場面を図・動画・再実行で確かめる | — | 数分 |
| 6 | （任意）全 target の確認スクリプト | AWSIM の段だけ使う | 約 70 分 |

前提：[README の「はじめての手順」](../README.md#first-steps)で Docker イメージを作ってあること。AWSIM を使う手順 3 以降は、[AWSIM の準備](AWSIM.md)の 1-1〜1-3（ライセンス・ビルド・モデル）も済んでいること。

結果は `/data/runs/check/` の下にまとめて置きます。消すときはこのフォルダごと消せば済みます。

**どこで打つか**：手順 0 と `scripts/` で始まるコマンドはホスト（リポジトリのフォルダ）で、`adsfuzz` で始まるコマンドはコンテナの中で打ちます。コンテナには `scripts/run.sh` で入り、`exit` で出ます。中ではユーザーが root と表示されますが、rootless Docker ではそれで正常です。

## 0. GPU とディスクの空きを見る（ホストで）

AWSIM は GPU の取り合いに弱いので、先に空きを見ます。

```bash
nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv
df -h "$ADSFUZZ_DATA" /
```

合格の目安：

- [ ] GPU の使用率が低い（目安 30% 未満）、メモリに 5 GB 以上の空きがある。他の人の学習で GPU が埋まっていると、AWSIM で MRM（緊急停止）が増え、Autoware の欠陥と区別できなくなります
- [ ] 結果の置き場と、Docker のイメージの置き場（rootless なら自分の data-root、system Docker ならルート）に、それぞれ 50 GB 以上の空きがある

## 1. テストと lite 1 回（約 1 分）

**何をしているか**：まず単体テストで、コードが壊れていないかを見ます。次に lite で 1 回だけ走らせます。lite では Autoware の代わりに自前の簡単な運転ロジックが ego を運転するので、シミュレータも GPU も要らず、約 10 秒で終わります。「Scenic のシナリオを読み、車を動かし、危ない場面を判定する」流れが通るかの確認です。

lite の 1 回で走らせる場面（シナリオ `scenarios/intersection_signal_violation.scenic`）：

- **ego**：新宿の地図の 3 番の経路を走り、交差点を青信号で通ってゴールを目指す（`-p ego_route=3`）
- **信号無視の車**：交わる車線（信号は赤）から、ego とぶつかるタイミングを狙って交差点に入ってくる
- **信号無視の歩行者**：ego が近づくと、交差点の横断歩道を渡り始める
- 車と歩行者の両方を出すのは `-p hazard_pattern=both` の指定。既定では車だけ
- 指定していない値（ego の出発位置、車の速さ、歩行者が渡り始める距離など）は乱数で決まる。乱数の種は既定で 0 なので、毎回同じ値になる
- **結果の `changes` で `（乱数）` と付いた値は、Fuzzing で変えた値ではない。** Scenic が範囲から選んだだけの値。Fuzzing は手順 4 の `adsfuzz fuzz` からで、Fuzzer が変えた値には `（Fuzzing）` と付く
- 確かめること：ego がぶつからず、ゴールに着くか

`-p 名前=値` は、シナリオの設定値を上書きするオプションです。どんな設定値があるかは[チュートリアルの付録](tutorial.md#scenario-params)にあります。

```bash
scripts/run.sh scripts/test.sh     # ホストで：単体テスト（約 20 秒）。コンテナの中なら scripts/test.sh だけ
scripts/run.sh                     # ホストで：コンテナに入る。以降はコンテナの中
adsfuzz run scenarios/intersection_signal_violation.scenic \
    -p hazard_pattern=both -p ego_route=3 --out /data/runs/check/lite
```

合格の目安：

- [ ] テストが `17 passed`
- [ ] lite の結果が `"violations": []`（危ない場面なし）、`goal_reached` が `1.0`（ゴールに着いた）、`min_dist` が約 10.7（周りに一番近づいた距離、m）

結果の JSON のほかの項目は[結果の見方](results.md#result-json)にあります。

## 2. SS2（Autoware）で 1 回（約 2 分）

**何をしているか**：同じシナリオを、今度は本物の Autoware に運転させます。`--config configs/ss2.yaml` を付けると、シミュレータ SS2 と Autoware が起動します。SS2 は周りの物体の位置を正解のまま Autoware に渡すので、認識の誤りは入りません。最初の約 20 秒は Autoware の起動待ちです。

設定値は、歩行者だけを出し（`hazard_pattern=pedestrian`）、ego が 40 m まで近づいたら渡り始める（`pedestrian_trigger_m=40.0`）ようにしています。Autoware が歩行者の前で止まり、渡り終えたら再発進するかを見ます。`adsfuzz plot` は、走った跡と速度の図 `trajectory.png` を作ります。

```bash
adsfuzz run scenarios/intersection_signal_violation.scenic --config configs/ss2.yaml \
    -p hazard_pattern=pedestrian -p ego_route=3 -p pedestrian_trigger_m=40.0 --out /data/runs/check/ss2
adsfuzz plot /data/runs/check/ss2
```

合格の目安：

- [ ] `trajectory.png`（`/data/runs/check/ss2/` の中）の速度のグラフで、歩行者が渡っているあいだ（青い線が 0 でないあいだ）に ego（赤）が減速している。歩行者が ego の前に残っていれば止まって待ち、先に渡り終えればゆっくり通り抜けます。どちらでも合格です
- [ ] `goal_reached` が `1.0`、`"violations": []`
- [ ] `mrm_total_s` が 0

2026-12-16 の確認では、ego は歩行者が車線に入る前に横断歩道を通り抜けました（結果の `min_dist` は 8.6 m）。2026-12-09 には、手前で止まって待ってから再発進しました。違いの理由は [README の 5 節](../README.md)にあります。Autoware の動きは毎回少し揺れるので、数値は多少ずれても構いません。
`changes` に並ぶ `violator_...`（信号無視の車）の値は、`hazard_pattern=pedestrian` で車を出していないので、この回では使われていません。

## 3. AWSIM で 1 回（約 4 分、GPU を使う）

**何をしているか**：手順 2 と同じ場面を、AWSIM で走らせます。AWSIM は新宿の街を GPU で描画し、カメラ画像と LiDAR の点群を作ります。Autoware はそれを AI モデルで認識してから運転するので、認識の見落としや誤りまで含めたテストになります。`--video` を付けると、ego のカメラ映像 `camera.mp4` も残ります。仕組みと準備は [AWSIM を使う](AWSIM.md)にあります。

```bash
adsfuzz run scenarios/intersection_signal_violation.scenic --config configs/awsim.yaml \
    -p hazard_pattern=pedestrian -p ego_route=3 -p pedestrian_trigger_m=40.0 -p domain_timeout_s=90.0 \
    --video --out /data/runs/check/awsim
adsfuzz plot /data/runs/check/awsim
```

走っている間に、ホストの別の端末で `nvidia-smi` を打つと、AWSIM が GPU を使っている様子が見えます。

合格の目安：

- [ ] 走行中、`nvidia-smi` に約 4.4 GB の GPU メモリ使用が見える
- [ ] 歩行者の約 3 m 手前で止まり、再発進してゴールに着く（`goal_reached` が `1.0`）
- [ ] `mrm_total_s` が 0。0.1〜0.2 秒程度なら問題ありません（2026-12-16 の確認では 0.1 秒。自己位置推定の警告が一瞬出ただけ）。何秒も出るなら、手順 0 の GPU の空きをもう一度見る
- [ ] `/data/runs/check/awsim/camera.mp4` に、ego のカメラから見た新宿の街と信号が映っている

`camera.mp4` の前半（約 40 秒）は画面が止まったままです。Autoware の起動を待っているあいだで、ego はまだ動いていません。左上の数字（時刻）が進んでいれば正常です。

初回だけ、Autoware が AI モデルを GPU 用に変換するので 1 分ほど長くかかります。

## 4. Fuzzing を回す（約 40 分）

**何をしているか**：ここからが本番です。`adsfuzz fuzz` は、シナリオの設定値（速さ・距離・経路など）を Fuzzer に選ばせながら、指定した回数だけ走らせます。新しい種類の危ない場面が見つかると `NEW failure` と表示し、`failures/` に保存します。`--targets environment` は、設定値の代わりに天気と時間帯を変える指定です（AWSIM のみ）。何を変えられるかは [Fuzzing のやり方](fuzzing.md)にあります。

lite → SS2 → AWSIM の順に回します。時間のかかる SS2 は 2 並列で回します。AWSIM の並列はまだ試していないので、1 台で回します。

### 出力の読み方

1 回走るごとに 1 行、新しい種類の危ない場面が見つかると 2 行が出ます。

```
[adsfuzz] NEW failure 57e89cc17e3b: ['hard_brake||517'] (run 000015)
            変えた値: ego_route 0→39, crossing_index 0→2, crosswalk_index 0→3, hazard_pattern 'vehicle'→'both' ほか 7 件
[adsfuzz] run    15 ok       fit=  4.07 uniq=1 best=4.07  13.4s kinds=hard_brake
```

| 部分 | 意味 |
|---|---|
| `run 15 ok` | 15 回目が最後まで走った（`ok`）。失敗すると `error` |
| `fit=4.07` | その回の危なさの点数。大きいほど危ない場面に近い。Fuzzer はこれが大きくなる値を探す |
| `uniq=1` / `best=4.07` | ここまでに見つかった危ない場面の種類の数 / ここまでの `fit` の最高点 |
| `13.4s` | その回にかかった時間 |
| `kinds=hard_brake` | その回に起きた危ない場面。空なら何も起きていない |
| `NEW failure 57e89cc17e3b` | 初めて見る種類の危ない場面。`failures/57e89cc17e3b/` に保存される（手順 5 で使う） |
| `['hard_brake\|\|517']` | 種類の中身。`違反の名前\|相手の種類\|場所（地図上の車線の番号）`。急ブレーキのように相手がいなければ真ん中は空 |
| `変えた値: ego_route 0→39, ...` | **Fuzzer が変えた値**の抜粋（既定→今回）。手順 1〜3 の `（乱数）` と違い、こちらが Fuzzing で変えた値。全部は `adsfuzz report -v` で見られる |

危ない場面の種類は、`collision`（衝突）、`near_miss`（ニアミス）、`hard_brake`（急ブレーキ）、`speeding`（速度超過）、`red_light`（信号無視）、`mrm`（Autoware の緊急停止が長く続いた）、`stuck`（動けなくなった）、`goal_not_reached`（ゴールに着かない）などです。一覧は [異常の判定](fuzzing.md#oracles)にあります。

最後に集計が JSON で出ます。`runs`＝実行回数、`ok` / `error`＝最後まで走った回数 / 失敗した回数、`failing_runs`＝危ない場面が出た回数、`unique_failures`＝その種類の数、`kinds`＝種類ごとの件数、`elapsed_s`＝全体の時間（秒）です。

気にしなくてよいこと：

- 最初の数回だけ 10 秒以上かかる：並列で走らせる準備の時間です。lite なら途中から 1 回 1 秒前後になります
- `NEW failure` の `(run 000014)` と、その下の行の回数がずれる：並列で走らせているので、終わった順に表示されるだけです

### 4-1. lite で 200 回（約 30 秒）

```bash
adsfuzz fuzz --config configs/lite.yaml --scenario scenarios/intersection_signal_violation.scenic \
    --runs 200 --out /data/runs/check/fuzz_lite
adsfuzz report /data/runs/check/fuzz_lite     # 見つかった危ない場面の一覧
```

合格の目安：

- [ ] 集計が `"ok": 200`、`"error": 0`
- [ ] 危ない場面が 1 種類以上見つかる（`unique_failures` が 1 以上）

2026-12-16 の確認では、29 秒で 200 回を走り切り、36 種類が見つかりました（衝突 30 件、急ブレーキ 37 件、ニアミス 10 件、速度超過 3 件）。**lite の ego は単純な自前のロジックなので、よくぶつかります。これは Autoware の欠陥ではないので、研究の結果には使いません。** lite で見つかった場面は、手順 5 で Autoware（SS2）に走らせ直して確かめます。

### 4-2. SS2 で 20 回、4 並列（約 10 分）

```bash
adsfuzz fuzz --config configs/ss2.yaml --scenario scenarios/intersection_signal_violation.scenic \
    --runs 20 --workers 4 --out /data/runs/check/fuzz_ss2
adsfuzz report /data/runs/check/fuzz_ss2
```

並列数は CPU の空きで決めます。1 並列ごとに Autoware が 1 つ動き、数コアを使います。ほかのジョブで CPU が混んでいるときに増やしすぎると、Autoware の計算が遅れて、欠陥でない `stuck`・`mrm`・時間切れが出ます。4 で `error` や `stuck` が目立つなら 2 に下げてください。

合格の目安：

- [ ] 集計が `"ok": 20`、`"error": 0`。1 回あたり 1〜2 分
- [ ] 回ごとに `変えた値` が違う
- [ ] 危ない場面は見つからなくても構いません。Autoware は lite よりずっとうまく避けるので、20 回では運しだいです

2026-12-16 の結果（4 並列）：513 秒、ok 20・error 0、危ない場面 6 種類（collision 3、stuck 4、mrm 3、goal_not_reached 5）。衝突は歩行者 1 件と信号無視の車 2 件。lite と違い、これは Autoware 自身が避けきれなかった場面なので、手順 5 で中身を見る価値があります。

### 4-3. AWSIM で天気・時間帯を変えて 2 回（約 5 分、GPU を使う）

```bash
adsfuzz fuzz --config configs/awsim.yaml --targets environment \
    --scenario scenarios/intersection_signal_violation.scenic \
    --runs 2 --out /data/runs/check/fuzz_awsim
adsfuzz report -a /data/runs/check/fuzz_awsim    # -a：危ない場面が出なかった回も表示
```

合格の目安：

- [ ] 集計が `"ok": 2`、`"error": 0`
- [ ] `report -a` で、2 回の `変えた値` に、太陽の明るさや霧などの値が出ていて、2 回で違う
- [ ] 夜や濃い霧になると、カメラや LiDAR がほとんど見えず、Autoware が止まって `mrm` や `stuck` になることがあります。これは意図した動きです
- [ ] 最初の数回は、Fuzzer がまだ値を変えておらず、探す範囲からランダムに選んだ値で走ります（結果の `origin` が `sample`）。2 回だけでは、たまたま昼の晴れが続いて何も起きないこともあります

2026-12-16 の結果：290 秒、ok 2・error 0、危ない場面なし。2 回とも昼（太陽の高さ 70° と 82°）、霧は見通し 700〜800 m と薄く、2 回ともゴールに着いた（min_dist 8.2 m と 10.1 m）。1 回目に MRM が 0.3 秒出たが、判定の基準（合計 1 秒）より短い。

表示の細かい読み方は[結果の見方](results.md#fuzz-output)にもあります。

## 5. 見つかった場面を確かめる（数分）

**何をしているか**：手順 4 で見つかった危ない場面を、図（`plot`）、上から見た動画（`animate`）、同じ条件での再実行（`replay`）で確かめます。Autoware の動きは毎回少し揺れるので、本当に再現するかを replay で見ます。

```bash
adsfuzz plot    /data/runs/check/fuzz_ss2/failures/*/      # 全部の図 trajectory.png（数秒）
adsfuzz animate /data/runs/check/fuzz_ss2/failures/1e41e83030fa/   # 上から見た動画 topdown.mp4（1 つ 20〜50 秒）
```

`animate` は 1 つの場面に 20〜50 秒かかります。`failures/*/` で全部を作ると数分かかるので、まず気になる 1 つだけにしてください。途中で Ctrl-C すると `Segmentation fault` と出ることがありますが、動画の書き出しを止めただけで害はありません。

replay する場面は、`failures/` の下のフォルダ名（場面ごとのハッシュ）で選びます。下の例は 2026-12-16 に見つかった、歩行者への衝突です。

```bash
adsfuzz replay  /data/runs/check/fuzz_ss2/failures/1e41e83030fa/case.json --config configs/ss2.yaml
```

SS2 で何も見つからなかったときは、`fuzz_lite` の場面を `--config configs/ss2.yaml` で replay します。lite で見つかった場面を Autoware が避けられるかを確かめる、という使い方の練習になります。

合格の目安：

- [ ] 図と動画ができ、ego（赤）と相手（色は図の凡例のとおり）の動きが `report` の内容と合っている
- [ ] replay で、元と同じ種類の場面が再び起きる。Autoware の動きは揺れるので、起きないこともあります。その場合は 2〜3 回試す

## 6. （任意）全 target の確認スクリプト（約 70 分）

`--targets` で選べる 9 つの target が、それぞれ「値が変わり、それが届き、走りが変わる」かを自動で確かめます。[Fuzzing の根拠](fuzzing.md)の表は、このスクリプトの結果です。

```bash
python3 tools/verify_targets.py static    # Autoware なし（約 1 分）
python3 tools/verify_targets.py ss2       # SS2（約 40 分）
python3 tools/verify_targets.py awsim     # AWSIM（約 25 分、GPU を使う）
```

合格の目安：

- [ ] 最後の行の FAIL が 0（終了コードが FAIL の数）。各項目は `[PASS]` / `[FAIL]` とその証拠つきで表示され、結果は `/data/runs/verify/` に残ります

2026-12-16 の結果：static 52、ss2 20、awsim 11 の計 83 項目がすべて PASS。`ss2/signals` の赤信号の回などで `stuck`・`goal_not_reached` が出ますが、「赤で止まる」ことを確かめる項目なので、これで合格です。

## うまくいかないとき

| 症状 | 原因と対処 |
|---|---|
| `Failed to initialize NVML` や、AWSIM が `No supported renderers found` で止まる | コンテナが GPU を見失った。コンテナを出て `scripts/run.sh` で入り直せば、自動で作り直す（[詳しく](AWSIM.md)） |
| AWSIM で `mrm_total_s` が何秒も出る | 多くは GPU の取り合い。`nvidia-smi` で他のプロセスを見て、空いているときにやり直す |
| SS2 の最初の 20 秒を過ぎても進まない、タイムアウトする | `/data/runs/check/<名前>/stack_logs/` の Autoware と SS2 のログを見る |
| `No space left on device` | 手順 0 のディスクの空きを見る。古い結果は `/data/runs/` から消してよい |

ほかの症状は[注意点・困ったとき](notes.md)にあります。

---
次に読む：[チュートリアル](tutorial.md)（同じ手順を、結果の読み方と一緒に進める） ｜ [README に戻る](../README.md)
