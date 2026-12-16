# チュートリアル：lite で 1 回 → Autoware で 1 回 → Fuzzing の順に進める

このページでは、次の順に手を動かします。1〜2 は 1 分、3〜5 は Autoware を使うので 30 分ほどかかります。

| 手順 | やること | 時間 |
|---|---|---|
| 1 | コンテナに入る | 数秒 |
| 2 | lite で 1 回走らせ、結果を読む | 約 10 秒 |
| 3 | Autoware（SS2）で 1 回走らせる | 約 2 分 |
| 4 | Fuzzing を回す | lite 200 回で約 30 秒、SS2 20 回・2 並列で約 20 分 |
| 5 | 見つかった危ない場面を図・動画・再実行で確かめる | 数秒〜2 分 |
| 6 | 特定のものだけを Fuzzing する | — |

時間は 64 コア・RTX 4090 の Ubuntu サーバで 2026-12-09 に測った値です。サーバが混んでいると、Autoware と AWSIM は 1.5〜3 倍かかります。

前提：[README の「はじめての手順」](../README.md#first-steps)で、Docker イメージを作ってあること。

コマンドだけを上から打って、動くかどうかを確かめたいときは、[動作確認](selfcheck.md)のページが短く済みます。

## 1. コンテナに入る

```bash
export ADSFUZZ_DATA=$HOME/adsfuzz-data   # README で決めた結果の置き場
scripts/run.sh                           # GPU 付きのコンテナが起動し、中のシェルに入る
```

以降のコマンドは、すべてコンテナの中で打ちます。コンテナの中では、このリポジトリが `/workspace`、結果の置き場が `/data` です。
コンテナに入らずに 1 コマンドだけ打つときは、`scripts/run.sh adsfuzz ...` のように前に付けます。

## 2. lite で 1 回走らせ、結果を読む（約 10 秒）

使うシナリオは `scenarios/intersection_signal_violation.scenic` です。ego が交差点を通るとき、信号無視の車や歩行者が飛び出してきます。

```bash
adsfuzz run scenarios/intersection_signal_violation.scenic \
    -p hazard_pattern=both -p ego_route=3 --out /data/runs/try_lite
adsfuzz plot /data/runs/try_lite         # 走った跡と速度の図 trajectory.png を作る
```

`-p 名前=値` は、シナリオの設定値（`param`）を上書きします。ここでは「車と歩行者の両方を出す」「3 番の経路を走る」を指定しました。どんな `param` があるかは、このページ末尾の[シナリオの param 一覧](#scenario-params)にあります。

実行が終わると、結果が JSON で表示されます。まず次の 3 つを見てください。

| 項目 | 分かること | 例 |
|---|---|---|
| `"violations"` | 危ない場面が起きたか。空（`[]`）なら何も起きていない | `collision`（衝突）、`near_miss`（ニアミス） |
| `"metrics"` の `goal_reached` と `min_dist` | ゴールに着いたか（1.0 なら着いた）、他の物体に一番近づいた距離（m） | `1.0`、`10.66` |
| `"changes"` | シナリオの既定値から何を変えたか（`既定 -> 今回`） | `hazard_pattern: 'vehicle' -> 'both'（指定）` |

ほかの項目は[結果の見方](results.md#result-json)に、危ない場面の種類は[異常の判定](fuzzing.md#oracles)にあります。

## 3. Autoware（SS2）で 1 回走らせる（約 2 分）

2 と同じコマンドに `--config configs/ss2.yaml` を付けるだけで、ego を Autoware が運転します。

```bash
adsfuzz run scenarios/intersection_signal_violation.scenic --config configs/ss2.yaml \
    -p hazard_pattern=pedestrian -p ego_route=3 -p pedestrian_trigger_m=40.0 --out /data/runs/try_ss2
adsfuzz plot /data/runs/try_ss2
```

最初の約 20 秒は、Autoware の起動を待っています。うまくいけば、README の 1 枚目の図とほぼ同じ結果（歩行者の前で止まり、再発進する）になります。Autoware の動きは毎回少し揺れます。

結果の読み方は 2 と同じです。Autoware のときは、緊急停止（MRM）に入った秒数 `"metrics"` の `mrm_total_s` も見ます。
Autoware と SS2 のログは `/data/runs/try_ss2/stack_logs/` に残ります。

## 4. Fuzzing を回す

まず lite で動きを確かめ、次に SS2 で本番を回します。

```bash
# lite で 200 回（約 30 秒）
adsfuzz fuzz --config configs/lite.yaml --scenario scenarios/intersection_signal_violation.scenic \
    --runs 200 --out /data/runs/fuzz_lite

# Autoware（SS2）で 20 回、2 並列（約 20 分）
adsfuzz fuzz --config configs/ss2.yaml --scenario scenarios/intersection_signal_violation.scenic \
    --runs 20 --workers 2 --out /data/runs/fuzz_ss2
```

時間はおおよそ「1 回の時間 × 回数 ÷ 並列数（`--workers`）」です。

新しい種類の危ない場面が見つかると、その場で次のように表示されます。2 行目は、その回に既定値から変えた値の抜粋です。

```
[adsfuzz] NEW failure 3f2a...: ['collision'] (run 17)
            変えた値: ego_route: 0 -> 13, cross_signal_state: 'red' -> 'green', ほか 6 件
```

終わったら、`adsfuzz report` で一覧を見ます。

| コマンド | 出るもの |
|---|---|
| `adsfuzz report /data/runs/fuzz_ss2` | 見つかった危ない場面の種類と件数、それぞれで変えた値の抜粋 |
| `adsfuzz report -v ...` | 変えた値をすべて |
| `adsfuzz report -a ...` | 危ない場面が出なかった回も含め、全部の回 |

表示の細かい読み方は[結果の見方](results.md#fuzz-output)にあります。

知っておくと困らないこと：

- **同じ `--out` で流し直すと**、前の結果は `old_<日時>/` に移ります。混ざりません。
- **乱数の種は既定で 0** です。同じコマンドなら同じ値から試します。変えるときは `--seed 7` のように指定します。
- **危ない場面は、種類ごとに最初の 1 件**が `failures/<ハッシュ>/` に保存されます。次の 5 で使います。

## 5. 見つかった危ない場面を確かめる

```bash
adsfuzz plot    /data/runs/fuzz_ss2/failures/*        # 図（数秒）
adsfuzz animate /data/runs/fuzz_ss2/failures/*        # 上から見た動画 topdown.mp4（10〜30 秒）
adsfuzz replay  /data/runs/fuzz_ss2/failures/<ハッシュ>/case.json --config configs/ss2.yaml   # 同じ条件で再実行
```

動画では、ego が赤、歩行者が緑、ほかの車が青です。停止線はそのときの信号の色で塗っています。

**lite で見つかった場面は、`--config configs/ss2.yaml` で再実行して確かめてください。** lite の運転ロジックは単純なので、Autoware なら避けられる場面でもぶつかることがよくあります。

AWSIM を準備済みなら、`--config configs/awsim.yaml --video` で走らせると、ego のカメラ映像 `camera.mp4` も残ります（1 回約 3〜4 分）。

<a id="howto-focus"></a>
## 6. 特定のものだけを Fuzzing する

3 段階あり、上ほど手軽です。

### 6-1. 変える対象を `--targets` で選ぶ

| 変えたいもの | 付けるオプション |
|---|---|
| 既存シナリオの値（速さ・距離・経路の番号など） | `--scenario <シナリオ>` だけ（4 でやったもの） |
| 周りの車・歩行者の種類と動き | `--targets actors` |
| ego の経路・出発位置・ゴール | `--targets ego` |
| 信号の色の切り替え | `--targets signals` |
| Autoware の設定値 | `--targets autoware --scenario <シナリオ>` |
| Autoware に渡す地図 | `--targets map --scenario <シナリオ>` |
| 認識の誤り（見落とし・位置のずれ・遅れ） | `--targets perception --scenario <シナリオ>`（lite と SS2 のみ） |
| センサの取り付け位置のずれ | `--targets sensors --scenario <シナリオ>` |
| 天気・時間帯 | `--config configs/awsim.yaml --targets environment --scenario <シナリオ>`（AWSIM のみ） |
| 組み合わせ | `--targets ego,actors,autoware` のようにカンマでつなぐ |

`--scenario` を付けると、そのシナリオを土台にして、選んだ対象だけを変えます。対象の一覧は `adsfuzz targets -v` でも見られます。詳しくは [Fuzz target](fuzzing.md#targets) にあります。

### 6-2. 対象の中で、変える範囲を絞る

設定ファイルの `campaign.target_options` に書きます。例えば「経路 4・5 番だけで、割り込みと前の車の急ブレーキだけを試す」なら次のとおりです。

```yaml
backend: {kind: ss2}            # configs/ss2.yaml の backend をそのまま写してもよい
campaign:
  targets: [ego, actors]
  target_options:
    ego: {routes: [4, 5]}
    actors: {types: [cut_in, lead_brake], max_actors: 2}
  budget_runs: 20
  out_dir: /data/runs/focus
```

`adsfuzz fuzz --config <この YAML>` で流します。書ける項目は次のとおりです。

| 対象 | 書ける項目 |
|---|---|
| `ego` | `routes`：使う経路の番号の一覧。`pcd` と書くと、点群地図のある経路だけを使う |
| `actors` | `types`：動き方の型。`violator`（信号無視）、`ped_cross`（横断歩行者）、`lead_brake`（前の車の急ブレーキ）、`cut_in`（割り込み）、`static_obstacle`（止まっている障害物）、`cruise`（並走）、`scripted_vehicle` / `scripted_pedestrian`（動作を順に並べて動かす）。`max_actors`：最大の数 |
| `map` | `ops`：地図の改変の種類。`speed_limit`、`drop_signal`、`move_stop_line`、`warp`、`pcd_shift`、`pcd_drop`。`max_ops`：1 回に使う改変の数 |
| `autoware` | `max_changed`：1 回に書き換える設定値の数 |

### 6-3. 変える値や範囲そのものを変える

| したいこと | 編集するファイル |
|---|---|
| 既存シナリオの値の範囲を変える、値を固定する | `scenarios/<名前>.space.yaml`（`params:` に範囲、`fixed:` に固定する値）。シナリオ側に `Range(a, b)` で書いた値は、`.scenic` の範囲を直す |
| Fuzzing する Autoware の設定値を増やす | `configs/autoware_params.yaml` に、パッケージ名・ファイル・キー・範囲を 1 行足す |
| 新しい状況を試す | `scenarios/` に `.scenic` を足す（[拡張のしかた](extend.md)） |

<a id="scenario-params"></a>
## 付録：`intersection_signal_violation.scenic` の param 一覧

`-p` で上書きでき、Fuzzing では Fuzzer が選ぶ値です。範囲で書いた値（5〜25 m など）は、指定しなければ乱数で決まります。
番号で選ぶ値は候補の数で割った余りを使うので、どんな整数を入れても候補のどれかになります。

| param | 既定 | 意味 |
|---|---|---|
| `ego_route` | 0 | ego の経路。交差する車線がある 50 本の経路から選ぶ番号（50 以上は 50 で割った余り） |
| `crossing_index` | 0 | その経路と交わる車線のうち、どれから信号無視の車を出すか（経路により 1〜17 本） |
| `crosswalk_index` | 0 | その経路が横切る横断歩道のうち、どこで歩行者を渡らせるか（経路により 0〜3 か所。0 なら歩行者は出ない） |
| `hazard_pattern` | `vehicle` | 何を出すか。`vehicle`＝信号無視の車、`pedestrian`＝信号無視の歩行者、`both`＝両方 |
| `ego_signal_state` | `green` | ego 側の信号の色 |
| `cross_signal_state` | `red` | 交わる車線の信号の色。`green` なら、相手は信号無視ではなく普通に交差点に入ってくる |
| `ego_start_s` | 5〜25 m | ego の出発位置（経路の始まりから何 m 先か） |
| `violator_speed_mps` | 8〜12 m/s | 信号無視の車の速さ |
| `violator_runup_m` | 20〜55 m | 信号無視の車が、ぶつかる地点の何 m 手前から走り出すか |
| `violator_ttc_margin_s` | -1.0〜1.5 秒 | ぶつかる地点に、信号無視の車が ego より何秒先に着くか（負なら ego より後） |
| `pedestrian_speed_mps` | 0.8〜2.5 m/s | 歩行者の歩く速さ |
| `pedestrian_trigger_m` | 10〜45 m | ego がこの距離まで近づくと、歩行者が渡り始める |
| `domain_timeout_s` | 75 秒 | 1 回の走行の制限時間 |

---
[README に戻る](../README.md)
