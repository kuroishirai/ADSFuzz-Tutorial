# 結果の見方：異常の種類ごとに 1 件ずつ保存される

`--out` で指定したディレクトリに、次のファイルができます。

| ファイル | 中身 |
|---|---|
| `results.jsonl` | 全実行の要約（1 行 1 回） |
| `failures/<ハッシュ>/` | 異常の種類ごとに最初の 1 件。`case.json`（再現用の入力）、`result.json`（判定結果）、`trace.json.gz`（全ステップの位置と速さ）、構造 Fuzzing なら生成された `.scenic`。SS2・AWSIM では `stack_logs/`（その回の Autoware と AWSIM のログ）も残る |
| `failures/index.json` | 異常の種類ごとの件数と、最初に見つかった時刻 |
| `stats.json` | 実行回数や見つかった種類の数などの集計 |
| `stack_logs/` | Autoware・SS2・ブリッジのログ（`adsfuzz run --out` の場合） |

「異常の種類」は、違反の名前・相手の種類（車か歩行者か）・場所（lanelet の ID）の組で区別しています。そのため、同じ衝突でも場所が違えば別の種類として数えます。

<a id="result-json"></a>
## 1. 1 回の結果（JSON）の読み方

`adsfuzz run` と `adsfuzz replay` が表示し、`result.json` にも保存される内容です。

| 項目 | 意味 |
|---|---|
| `status` | `ok`＝最後まで走った。`rejected`＝シナリオの条件を満たす配置が作れなかった、または Autoware が走り出せなかった（`engage_failed`）。`error`＝ツールのエラー |
| `violations` | 見つかった危ない場面の一覧。`kind`（種類、[異常の判定](fuzzing.md#oracles)）、`time`（何秒目か）、`detail`（相手や速さなど） |
| `metrics.goal_reached` | ゴールに着いたら 1.0 |
| `metrics.min_dist` / `closest` | 他の物体に最も近づいた距離（m）と、その相手の名前 |
| `metrics.min_ttc` | 衝突までの余裕時間の最小値（秒）。1000 は「ぶつかる向きに近づいたことがない」 |
| `metrics.max_decel` / `max_jerk` | ego の最大の減速度（m/s²）と、その変化の激しさ（m/s³） |
| `metrics.longest_still_s` | 一番長く止まっていた秒数 |
| `metrics.max_speed_ratio` | 最高速度 ÷ 制限速度。1.2 を超えると `speeding` |
| `metrics.mrm_total_s` | Autoware が緊急停止（MRM）に入っていた秒数の合計（lite では常に 0） |
| `metrics.sim_time` | シミュレーション上の走行時間（秒） |
| `fitness` | 危なさの点数。大きいほど危ない場面に近い。Fuzzer はこれが大きくなる値を探す |
| `changes` | シナリオの既定の値から変えたもの（`既定 -> 今回`）。`（指定）`＝`-p` で指定、`（乱数）`＝シナリオの範囲から Scenic が選んだ、`（Fuzzing）`＝Fuzzer が選んだ |
| `notes` | fuzz target が書き換えたもの（例：`max_vel: 16.67 -> 2.78`、地図の改変）や、使えずに飛ばした target |
| `wall_s` | 実際にかかった時間（秒） |

<a id="fuzz-output"></a>
## 2. Fuzzing の表示の読み方

```
[adsfuzz] run    35 ok       fit= 17.80 uniq=4 best=17.80   1.0s kinds=hard_brake,hard_brake,collision
[adsfuzz] NEW failure c34ceed7c290: ['collision|vehicle|3002057', ...] (run 000037)
            変えた値: ego_route 0→62, hazard_pattern 'vehicle'→'both', cross_signal_state 'red'→'green', ego_start_s=16.966 ほか 5 件
```

| 表示 | 意味 |
|---|---|
| `run 35` | 何回目の実行か |
| `ok` | その回の `status`（1） |
| `fit` | その回の危なさの点数（`fitness`） |
| `uniq` | ここまでに見つかった異常の種類の数 |
| `best` | ここまでで最も大きい `fit` |
| `1.0s` | その回にかかった時間 |
| `kinds` | その回に起きた危ない場面の種類 |
| `NEW failure <ハッシュ>` | 初めて見つかった種類の異常。`failures/<ハッシュ>/` に保存される |
| `'collision\|vehicle\|3002057'` | 異常の種類。「違反の名前 \| 相手の種類 \| 場所（lanelet の ID）」 |
| `変えた値:` | その回に変えた値の抜粋。全部は `adsfuzz report -v` |

最後に出る集計（`stats.json`）は、`runs`＝実行回数、`failing_runs`＝異常が出た回数、`unique_failures`＝異常の種類の数、`kinds`＝種類ごとの件数です。

<a id="fuzz-example"></a>

## 3. Fuzzing で見つかった例：止まっていた歩行者が、車の動き出しに合わせて飛び出す

**SS2 の Fuzzing（20 回）で見つかり、replay でも同じ衝突が再現した場面です。** 2026-12-16 に[動作確認](selfcheck.md)の手順 4-2 で見つかりました（`failures/1e41e83030fa`）。

![止まっていた歩行者が飛び出し、ego の左側面に当たる（上から見た動画、2 倍速）](images/example_pedestrian_dash_ss2.gif)

![同じ場面の軌跡と速さ](images/example_pedestrian_dash_ss2.png)

| 時刻 | 歩行者（pedestrian2） | ego（Autoware） |
|---|---|---|
| 0〜11.5 秒 | 横断歩道の端に立ったまま | 歩行者の 13 m 手前まで進み、6〜9.5 秒のあいだ止まる |
| 9.5 秒〜 | まだ立っている | 再び走り出す |
| 11.5 秒 | ego が 12 m まで来たところで歩き出す | 秒速 1.9 m |
| 12〜13 秒 | 秒速 2.44 m まで加速し、斜めに渡る | 加速を続ける |
| 14.0 秒 | ego の左側面に当たる | 秒速 3.5 m。最大の減速は 1.7 m/s² で、強いブレーキはかけていない |

Fuzzer が変えた値のうち、効いているのは歩き出す距離（`pedestrian_trigger_m` 12 m）と歩く速さ（`pedestrian_speed_mps` 2.44 m/s、範囲の上限近く）です。立ち止まって ego を一度止め、ego が動き出したところで速足で出てくる、という組み合わせを見つけています。

replay（1 並列）でも、14.0 秒に秒速 3.49 m で同じ衝突が起きました。並列で CPU が混んでいたせいではなく、条件が同じなら毎回起きます。

この場面の読み方は 2 通りあります。どちらが正しいかは、まだ調べていません。

- 欠陥とみる見方：歩行者が動き出したとき、ego はまだ 11 m 手前を秒速 2 m で走っていた。この速さなら 1 m ほどで止まれるので、止まれたはずなのにブレーキが弱かった
- 欠陥ではないとみる見方：歩行者が、自分から車の横腹に向かって速足で飛び出しており、人の動きとして無茶である

---
次に読む：[Fuzzing のやり方と Fuzz target](fuzzing.md)（Fuzzing が何をどう変え、何を「危ない」と判定するか） ｜ [README に戻る](../README.md)
