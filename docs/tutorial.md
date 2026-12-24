# チュートリアル：lite で 1 回 → Autoware で 1 回 → Fuzzing の順に進める

このページでは、次の順に手を動かします。各手順の「目的」に、その手順で何を確かめるのかを書いています。

| 手順 | やること | 目的 | 時間 |
|---|---|---|---|
| 1 | コンテナに入る | Autoware などが入った環境を使えるようにする | 数秒 |
| 2 | lite で 1 回走らせ、結果を読む | シナリオが動くことと、結果の読み方を覚える | 約 10 秒 |
| 3 | Autoware（SS2）で 1 回走らせる | 本物の自動運転ソフト（Autoware）が同じシナリオを走れることを確かめる | 約 2 分 |
| 4 | Fuzzing を回す | 値を変えながら何度も走らせ、危ない場面を自動で探す | lite 200 回で約 20 秒、SS2 20 回・2 並列で約 20 分 |
| 5 | 見つかった危ない場面を確かめる | 本当に危ないのか、なぜ起きたのかを図・動画・再実行で見る | 数秒〜2 分 |
| 6 | 特定のものだけを Fuzzing する | 調べたいもの（車の動き、地図、Autoware の設定など）に絞って探す | — |

時間は 64 コア・RTX 4090 の Ubuntu サーバで測った値です。サーバが混んでいると、Autoware と AWSIM は 1.5〜3 倍かかります。このページのログと図は、2026-12-19 に lite で実際に打って出たものです。

前提：[README の「はじめての手順」](../README.md#first-steps)で、Docker イメージを作ってあること。

コマンドだけを上から打って、動くかどうかを確かめたいときは、[動作確認](selfcheck.md)のページが短く済みます。

## 1. コンテナに入る

**目的**：ADSFuzz・Autoware・シミュレータが入ったコンテナの中で作業できるようにします。

```bash
export ADSFUZZ_DATA=$HOME/adsfuzz-data   # README で決めた結果の置き場
scripts/run.sh                           # GPU 付きのコンテナが起動し、中のシェルに入る
```

以降のコマンドは、すべてコンテナの中で打ちます。コンテナの中では、このリポジトリが `/workspace`、結果の置き場が `/data` です。
コンテナに入らずに 1 コマンドだけ打つときは、`scripts/run.sh adsfuzz ...` のように前に付けます。

## 2. lite で 1 回走らせ、結果を読む（約 10 秒）

**目的**：シナリオが動くことを確かめ、結果の JSON と図の読み方を覚えます。lite は ADSFuzz に入っている簡単な運転ロジックで、Autoware を起動しないので数秒で終わります。手順 4 以降の結果も同じ形で出るので、ここで読み方を押さえておくと後が楽です。

使うシナリオは `scenarios/intersection_signal_violation.scenic` です。ego（自動運転の車）が交差点を通るとき、信号無視の車や歩行者が飛び出してきます。

```bash
adsfuzz run scenarios/intersection_signal_violation.scenic \
    -p hazard_pattern=both -p ego_route=3 --out /data/runs/try_lite
adsfuzz plot /data/runs/try_lite         # 走った跡と速度の図 trajectory.png を作る
```

`-p 名前=値` は、シナリオの設定値（`param`）を上書きします。ここでは「車と歩行者の両方を出す」「3 番の経路を走る」を指定しました。どんな `param` があるかは、このページ末尾の[シナリオの param 一覧](#scenario-params)にあります。

実行が終わると、結果が JSON で表示されます。実際に出たものを、一部省いて載せます。

```
{
  "status": "ok",
  "wall_s": 6.88,
  "failed": false,
  "metrics": {
    "min_dist": 10.663411860771989,
    "max_decel": 1.4846763471058466,
    "goal_reached": 1.0,
    "mrm_total_s": 0.0,
    "sim_time": 29.700000000000287,
    "closest": "pedestrian2"
  },
  "violations": [],
  "changes": [
    "hazard_pattern: 'vehicle' -> 'both'（指定）",
    "ego_route: 0 -> 3（指定）",
    "ego_start_s: Range(5.0, 25.0) -> 21.888（乱数）",
    "pedestrian_speed_mps: Range(0.8, 2.5) -> 1.669（乱数）",
    ...
  ]
}
```

まず次の 3 つを見てください。

| 項目 | 分かること | 上の例では |
|---|---|---|
| `"violations"` | 危ない場面が起きたか。空（`[]`）なら何も起きていない | `[]`：何も起きなかった |
| `"metrics"` の `goal_reached` と `min_dist` | ゴールに着いたか（1.0 なら着いた）、他の物体に一番近づいた距離（m） | ゴールに着き、歩行者（`pedestrian2`）に 10.7 m まで近づいた |
| `"changes"` | シナリオの既定値から何を変えたか（`既定 -> 今回`）。`（指定）` は `-p` で決めた値、`（乱数）` は範囲の中から乱数で決まった値 | 歩行者の速さは 1.669 m/s になった |

`adsfuzz plot` で作った図 `trajectory.png` は次のとおりです。左が上から見た走った跡、右が速さの変化です。ego（赤）は交差点の手前で少し減速し、そのままゴールまで走っています。

![lite で 1 回走らせた結果の図（左：上から見た軌跡、右：速さ）](images/tutorial_lite_run.png)

ほかの項目は[結果の見方](results.md#result-json)に、危ない場面の種類は[異常の判定](fuzzing.md#oracles)にあります。

## 3. Autoware（SS2）で 1 回走らせる（約 2 分）

**目的**：同じシナリオを、本物の自動運転ソフトの Autoware に運転させます。ADSFuzz が試したいのは Autoware なので、Fuzzing の前に、Autoware が起動してシナリオを最後まで走れることを確かめておきます。

2 と同じコマンドに `--config configs/ss2.yaml` を付けるだけで、ego を Autoware が運転します。

```bash
adsfuzz run scenarios/intersection_signal_violation.scenic --config configs/ss2.yaml \
    -p hazard_pattern=pedestrian -p ego_route=3 -p pedestrian_trigger_m=40.0 --out /data/runs/try_ss2
adsfuzz plot /data/runs/try_ss2
```

最初の約 20 秒は、Autoware の起動を待っています。うまくいけば、ゴールまで走ります。横断歩道に着いたときに歩行者が前を渡っていれば手前で止まって待ち、先に通れるならそのまま通り抜けます。どちらでも問題ありません。次の図は通り抜けたときのものです。

![Autoware が歩行者の横断歩道を通り抜けた例（2026-12-16）](images/example_pedestrian_ss2.png)

同じ走行を上から見た動画です（3 倍速）。ego が赤、歩行者が緑の丸です。

![Autoware が歩行者の横断歩道を通り抜けた例（上から見た動画、3 倍速）](images/example_pedestrian_ss2.gif)

結果の読み方は 2 と同じです。Autoware のときは、緊急停止（MRM）に入った秒数 `"metrics"` の `mrm_total_s` も見ます。0 でなければ、Autoware が途中で「このままでは走れない」と判断して止まったことを表します。
Autoware と SS2 のログは `/data/runs/try_ss2/stack_logs/` に残ります。

## 4. Fuzzing を回す

**目的**：シナリオの値（経路、出発位置、歩行者の速さ、信号の色など）を変えながら何百回も走らせ、ぶつかる・急ブレーキを踏むといった危ない場面を自動で探します。人が 1 つずつ条件を考えるかわりに、ADSFuzz が条件を選びます。

まず lite で動きを確かめ、次に SS2 で本番を回します。

```bash
# lite で 200 回（約 20 秒）
adsfuzz fuzz --config configs/lite.yaml --scenario scenarios/intersection_signal_violation.scenic \
    --runs 200 --out /data/runs/fuzz_lite

# Autoware（SS2）で 20 回、2 並列（約 20 分）
adsfuzz fuzz --config configs/ss2.yaml --scenario scenarios/intersection_signal_violation.scenic \
    --runs 20 --workers 2 --out /data/runs/fuzz_ss2
```

時間はおおよそ「1 回の時間 × 回数 ÷ 並列数（`--workers`）」です。

### 回っている間に出るログ

lite で 200 回流したときに、実際に出たログの最初の部分です。

```
[adsfuzz] run     1 ok       fit=  0.32 uniq=0 best=0.32   8.0s kinds=
[adsfuzz] run     2 ok       fit=  0.37 uniq=0 best=0.37   8.1s kinds=
...
[adsfuzz] NEW failure 6ca42a17ebd9: ['near_miss|pedestrian|'] (run 000014)
            変えた値: ego_route 0→20, crossing_index 0→1, crosswalk_index 0→2, hazard_pattern 'vehicle'→'both' ほか 7 件
[adsfuzz] run     8 ok       fit=  5.75 uniq=1 best=5.75   8.4s kinds=near_miss
...
[adsfuzz] NEW failure a091d40aeda2: ['collision|pedestrian|463', 'hard_brake||463'] (run 000032)
            変えた値: hazard_pattern 'vehicle'→'both', crosswalk_index 0→3, ego_route 0→10, ego_start_s=6.956 ほか 5 件
[adsfuzz] run    24 ok       fit= 15.77 uniq=3 best=15.77   0.4s kinds=hard_brake,collision
```

| 表示 | 意味 |
|---|---|
| `run 24 ok` | 24 回目が最後まで走れた（`rejected` は条件が作れなかった回、`error` は途中で落ちた回） |
| `fit=` | その回がどれだけ危なかったかの点数。大きいほど危ない。次に試す値を選ぶのに使う |
| `uniq=` | ここまでに見つかった、危ない場面の種類の数 |
| `kinds=` | その回に起きた危ない場面（`collision`＝衝突、`hard_brake`＝急ブレーキ、`near_miss`＝ニアミスなど） |
| `NEW failure <ハッシュ>` | 新しい種類の危ない場面が見つかった。2 行目は、その回に既定値から変えた値の抜粋 |

`collision|pedestrian|463` は「車線 463 で、歩行者と衝突」と読みます。種類・相手・場所を `|` でつないだものです。

最後に、全体のまとめが出ます。

```
{
  "runs": 200,
  "ok": 200,
  "failing_runs": 41,
  "unique_failures": 33,
  "kinds": {"near_miss": 8, "hard_brake": 29, "collision": 18, "speeding": 3},
  "elapsed_s": 18.1
}
```

200 回のうち 41 回で何かが起き、重複を除くと 33 種類だった、という意味です。

### 終わったら一覧を見る

```bash
adsfuzz report /data/runs/fuzz_lite
```

```
signature hash count  found@s  violations
6ca42a17ebd9       4      9.2  near_miss|pedestrian|
                                ego_route 0→20, crossing_index 0→1, crosswalk_index 0→2, hazard_pattern 'vehicle'→'both' ほか 7 件
a091d40aeda2       1      9.9  collision|pedestrian|463; hard_brake||463
                                hazard_pattern 'vehicle'→'both', crosswalk_index 0→3, ego_route 0→10, ego_start_s=6.956 ほか 5 件
...
```

`count` は同じ種類が何回起きたか、`found@s` は Fuzzing を始めてから何秒後に最初に見つかったかです。

| コマンド | 出るもの |
|---|---|
| `adsfuzz report /data/runs/fuzz_lite` | 見つかった危ない場面の種類と件数、それぞれで変えた値の抜粋 |
| `adsfuzz report -v ...` | 変えた値をすべて |
| `adsfuzz report -a ...` | 危ない場面が出なかった回も含め、全部の回 |

表示の細かい読み方は[結果の見方](results.md#fuzz-output)にあります。

### 知っておくと困らないこと

**同じ `--out` で流し直すと、前の結果は `old_<日時>/` に移ります。** 日時は前回の結果を最後に書いた時刻で、秒まで入ります（例：`old_20261219-114922/`）。同じ日に何度流し直しても名前は被らず、前の結果が上書きされることもありません。実際には次のように表示されます。

```
[adsfuzz] /data/runs/fuzz_lite に前回の結果があったので /data/runs/fuzz_lite/old_20261219-114922 に移しました
```

**乱数の種は既定で 0 です。** 同じコマンドなら同じ値から試します。変えるときは `--seed 7` のように指定します。

**危ない場面は、種類ごとに最初の 1 回だけが `failures/<ハッシュ>/` に丸ごと保存されます。** ここでいう「種類」は、異常の種類だけでなく、相手と場所も含めた組み合わせです。例えば `collision|pedestrian|463`（車線 463 で歩行者と衝突）と `collision|pedestrian|503`（車線 503 で歩行者と衝突）は別の種類として、別々に保存されます。逆に、同じ組み合わせが 2 回目以降に起きても、同じ問題をもう一度踏んだとみなし、保存は増やしません。同じ場面が何百回も並ぶと、新しい種類を見落としやすくなるためです。例えば AWSIM で 25 時間回したときは、何かが起きた 670 回のうち、254 回が「MRM に入って動けなくなった」という同じ組み合わせでした。保存したのは 83 種類で、1 種類あたり約 0.3 MB です。

2 回目以降の回も、記録が消えるわけではありません。

| 残る場所 | 中身 |
|---|---|
| `failures/<ハッシュ>/` | 最初の 1 回の条件（`case.json`）、結果、走行の記録。手順 5 の図・動画・再実行に使う |
| `failures/index.json` | 種類ごとの回数（`count`）と、最初に見つかった回の番号 |
| `results.jsonl` | 全部の回の結果と、選んだ値。`adsfuzz report -a` で一覧できる |

## 5. 見つかった危ない場面を確かめる

**目的**：Fuzzing が「危ない」と判定した場面が、本当に危ないのかを確かめます。判定は距離や減速度などの数値で機械的に行うので、相手が ego に突っ込んできただけの場面も混ざります。図と動画で何が起きたかを見て、同じ条件で再実行して毎回起きるかを確かめます。

```bash
adsfuzz plot    /data/runs/fuzz_lite/failures/*        # 図（数秒）
adsfuzz animate /data/runs/fuzz_lite/failures/*        # 上から見た動画 topdown.mp4（10〜30 秒）
adsfuzz replay  /data/runs/fuzz_lite/failures/<ハッシュ>/case.json --config configs/lite.yaml   # 同じ条件で再実行
```

`failures/*` と書くと、見つかった場面すべての図と動画を作ります。1 つだけ見たいときは `failures/a091d40aeda2` のようにハッシュを書きます。

### 例：歩行者との衝突（lite、`a091d40aeda2`）

手順 4 の lite で見つかった衝突を、図にしたものです。

![lite で見つかった歩行者との衝突（左：上から見た軌跡、右：速さ）](images/tutorial_lite_collision.png)

左の図の × が衝突した場所です。右の図を見ると、ego（赤）は 10 m/s 近くまで加速し、10 秒すぎに歩行者（緑）が歩き出してから急ブレーキをかけています。しかし間に合わず、6.5 m/s でぶつかっています。

同じ場面を `adsfuzz animate` で動画にしたものです。ego が赤、歩行者が緑の丸、ほかの車が青です。停止線は、そのときの信号の色で塗っています。

![lite で見つかった歩行者との衝突（上から見た動画）](images/tutorial_lite_collision.gif)

`adsfuzz replay` で同じ条件で走らせ直すと、次のように同じ衝突が出ました。

```
  "failed": true,
  "violations": [
    {"kind": "hard_brake", "time": 10.15, "detail": {"decel": 8.0, "lanelet": 463}},
    {"kind": "collision",  "time": 10.6,
     "detail": {"other": "pedestrian2", "other_kind": "pedestrian", "ego_speed": 6.45, "lanelet": 463}}
  ]
```

**lite で見つかった場面は、`--config configs/ss2.yaml` で再実行して確かめてください。** lite の運転ロジックは単純なので、Autoware なら避けられる場面でもぶつかることがよくあります。この例も、Autoware で走らせたら避けられるかもしれません。

Autoware で見つかった例は、README の[試した結果](../README.md)と[結果の見方](results.md#fuzz-example)に、25 時間回した結果は[25 時間の Fuzzing の結果](long_run.md)にあります。

AWSIM を準備済みなら、`--config configs/awsim.yaml --video` で走らせると、ego のカメラ映像 `camera.mp4` も残ります（1 回約 3〜4 分）。

<a id="howto-focus"></a>
## 6. 特定のものだけを Fuzzing する

**目的**：手順 4 では、シナリオの値すべてを変えました。この手順では、変えるものを選んで探します。例えば「Autoware の設定が悪いと危なくなるか」を知りたいなら、Autoware の設定だけを変えれば、危ない場面が出たときに原因を設定に絞れます。

Fuzzing で決めることは、次の 2 つです。

| 決めること | 例 | 決めないと |
|---|---|---|
| 何を変えるか（対象） | 周りの車、信号、地図、Autoware の設定 | `--scenario` で渡したシナリオの値だけを変える（手順 4） |
| どの範囲で変えるか | 経路は 4・5 番だけ、周りの車は割り込みだけ | 対象の中の、すべての候補から選ぶ |

絞り方は 3 段階あり、上ほど手軽です。

| 段階 | できること | 書く場所 |
|---|---|---|
| 6-1 | 対象を選ぶ | コマンドの `--targets` |
| 6-2 | 対象の中で範囲を絞る | 設定ファイル（YAML） |
| 6-3 | 範囲そのものを変える、新しい値を足す | シナリオや設定の定義ファイル |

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

`--scenario` を付けると、そのシナリオを土台にして、選んだ対象だけを変えます。付けない `actors`・`ego`・`signals` は、ADSFuzz が道路と車を一から組み立てます。

コマンドの例です。

```bash
# 周りの車・歩行者だけを変えて、lite で 20 回
adsfuzz fuzz --config configs/lite.yaml --targets actors --runs 20 --out /data/runs/fuzz_actors

# 交差点のシナリオを土台に、Autoware の設定だけを変えて、SS2 で 20 回
adsfuzz fuzz --config configs/ss2.yaml --targets autoware \
    --scenario scenarios/intersection_signal_violation.scenic --runs 20 --workers 2 --out /data/runs/fuzz_aw

# 地図と Autoware の設定を一緒に変える
adsfuzz fuzz --config configs/ss2.yaml --targets map,autoware \
    --scenario scenarios/intersection_signal_violation.scenic --runs 20 --workers 2 --out /data/runs/fuzz_map_aw
```

1 つ目を実際に流したときのログです。`--targets` を使うと、2 行目は「選んだもの」になり、その回に出した車や歩行者が分かります。

```
[adsfuzz] NEW failure 3e5b2f3786d9: ['collision|vehicle|199', 'hard_brake||199'] (run 000003)
            選んだもの: actors: Bus cruise, Bus cut_in
[adsfuzz] NEW failure ddf29f65eb20: ['hard_brake||415'] (run 000012)
            選んだもの: actors: Pedestrian ped_cross, Motorcycle cruise
[adsfuzz] NEW failure 0cf4cc640567: ['stuck||'] (run 000007)
            選んだもの: actors: Pedestrian[stop]
```

範囲を絞っていないので、バス・歩行者・バイクと、いろいろな種類が出ています。対象の一覧は `adsfuzz targets -v` でも見られます。詳しくは [Fuzz target](fuzzing.md#targets) にあります。

### 6-2. 対象の中で、変える範囲を絞る

6-1 だけだと、対象の中のすべての候補から選びます。例えば `--targets ego` なら、地図にある 64 本の経路すべてから選びます。「この経路だけ」「割り込みだけ」のように絞りたいときに、この節の書き方を使います。絞らなくても Fuzzing はできるので、必要になるまで飛ばしてかまいません。

範囲の指定は項目が多いので、設定ファイルに書きます（コマンドのオプションでは指定できません）。設定ファイルは YAML という形式で、`名前: 値` を字下げで入れ子にして書きます。字下げは半角スペースで揃えます。

例えば「経路 4・5 番だけで、割り込みと前の車の急ブレーキだけを試す」なら、次の内容を `/data/focus.yaml` のような名前で保存します。

```yaml
backend: {kind: lite}           # どのシミュレータで走らせるか。SS2 なら configs/ss2.yaml の backend を写す
campaign:                       # Fuzzing の設定
  targets: [ego, actors]        # 変える対象（--targets ego,actors と同じ）
  target_options:               # 対象ごとに、範囲を絞る
    ego: {routes: [4, 5]}       #   ego は経路 4 番と 5 番だけ
    actors: {types: [cut_in, lead_brake], max_actors: 2}   # 周りの車は割り込みと急ブレーキだけ、最大 2 台
  budget_runs: 20               # 走らせる回数（--runs と同じ）
  out_dir: /data/runs/focus     # 結果の置き場（--out と同じ）
```

`{a: 1, b: 2}` は 1 行で書いた入れ子、`[4, 5]` は一覧です。`adsfuzz fuzz --config /data/focus.yaml` で流します。

実際に流したときのログです。経路は 4 か 5、車は `cut_in`（割り込み）か `lead_brake`（前の車の急ブレーキ）だけになっています。6-1 の絞っていないログと比べてください。

```
[adsfuzz] NEW failure 8f51b6a4ca4e: ['collision|vehicle|114', 'hard_brake||114'] (run 000008)
            選んだもの: ego: route 5, start 20.977 m | actors: Truck cut_in
[adsfuzz] NEW failure 8ed43bc6a89f: ['collision|vehicle|360', 'hard_brake||360'] (run 000016)
            選んだもの: ego: route 4, start 9.044 m | actors: Bus cut_in
[adsfuzz] NEW failure 0cf4cc640567: ['stuck||'] (run 000018)
            選んだもの: ego: route 5, start 20.147 m | actors: Bus lead_brake
```

`target_options` に書ける項目は次のとおりです。書かなかった対象と項目は、絞らずにすべての候補から選びます。

| 対象 | 書ける項目 |
|---|---|
| `ego` | `routes`：使う経路の番号の一覧。`pcd` と書くと、点群地図のある経路だけを使う |
| `actors` | `types`：動き方の型。`violator`（信号無視）、`ped_cross`（横断歩行者）、`lead_brake`（前の車の急ブレーキ）、`cut_in`（割り込み）、`static_obstacle`（止まっている障害物）、`cruise`（並走）、`scripted_vehicle` / `scripted_pedestrian`（動作を順に並べて動かす）。`max_actors`：最大の数 |
| `map` | `ops`：地図の改変の種類。`speed_limit`、`drop_signal`、`move_stop_line`、`warp`、`pcd_shift`、`pcd_drop`。`max_ops`：1 回に使う改変の数 |
| `autoware` | `max_changed`：1 回に書き換える設定値の数 |

設定ファイルのほかの項目は[設定ファイル](configuration.md)にあります。

### 6-3. 変える値や範囲そのものを変える

いま Fuzzing でどの値をどの範囲で変えているかは、`adsfuzz space <シナリオ>` で見られます。交差点のシナリオなら、次のように出ます（一部）。

```
params:
  ego_start_s:          {type: float, low: 5.0, high: 25.0}
  pedestrian_speed_mps: {type: float, low: 0.8, high: 2.5}
  hazard_pattern:       {type: choice, values: [vehicle, pedestrian, both]}
  ...
fixed:
  ego_signal_state: green
  domain_timeout_s: 75.0
```

`params` が Fuzzing で変える値と範囲、`fixed` が変えずに固定する値です。これを変えたいときは、次のファイルを編集します。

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

## 次に読むもの

チュートリアルはここまでです。続けて読むなら、次の順がおすすめです。各ページの最後にも、次に読むページへのリンクがあります。

| 順 | ページ | 分かること |
|---|---|---|
| 1 | [結果の見方](results.md) | 結果のファイルと表示の、すべての項目の意味。Autoware で見つかった衝突の例 |
| 2 | [Fuzzing のやり方と Fuzz target](fuzzing.md) | Fuzzing が何をどう変えているか、何を「危ない」と判定するか |
| 3 | [設定ファイル](configuration.md) | 6-2 で書いた YAML の、ほかの項目 |
| 4 | [AWSIM の準備](AWSIM.md) | カメラ・LiDAR の映像から Autoware に認識させる構成の準備 |
| 5 | [25 時間の Fuzzing の結果](long_run.md) | AWSIM で長時間回すと何が見つかるか |
| 6 | [仕組み](architecture.md) | ADSFuzz・シミュレータ・Autoware のつながり |
| 7 | [拡張する](extend.md) | シナリオや判定を足すやり方、既存研究との対応 |
| 8 | [注意点・用語・困ったとき](notes.md) | つまずきやすい所と用語集 |

---
次に読む：[結果の見方](results.md) ｜ [README に戻る](../README.md)
