# ADSFuzz：Autoware を相手に、危ない場面を自動で探す

ADSFuzz は、自動運転システム Autoware をシミュレータで何百回も走らせ、衝突・ニアミス・信号無視などの危ない場面を自動で集めるツールです。
1 回ごとに、周りの車や歩行者の動き、信号、地図などを少しずつ変えます（これを Fuzzing と呼びます）。走行の状況（シナリオ）は Scenic という言語で書きます。

初めての人は、この README を最後まで読んでから、[チュートリアル](docs/tutorial.md)を上から順に進めてください。

## 1. 最初に知っておく言葉

| 言葉 | 意味 |
|---|---|
| ego（自車） | Autoware が運転する車。危ない場面で正しく振る舞えるかを試す対象 |
| シナリオ | 「どの道を走り、周りの車や歩行者がどう動くか」の設定。`scenarios/*.scenic` に Scenic で書く |
| Fuzzing | テストの手法の 1 つ。プログラムに少しずつ変えた入力を大量に与え、落ちたりおかしな動きをしたりする入力を自動で探す。<br>自動運転の Fuzzing では、走らせる条件の全体が入力になる。シナリオ（経路、周りの車や歩行者の動き、信号など）に加えて、地図・センサ・天気・Autoware の設定なども変えながら何度も走らせ、衝突などの危ない場面を探す。ADSFuzz で変えられるものは [Fuzz target](docs/fuzzing.md#targets) にある |
| SS2 | scenario_simulator_v2。Autoware 用の軽いシミュレータ。周りの物体の位置を Autoware にそのまま渡す |
| AWSIM | Unity で作られた重いシミュレータ。カメラや LiDAR の映像を作り、Autoware に本物の認識をさせる |
| 認識 | 自動運転ソフトが、カメラや LiDAR（レーザーで周りの距離を測るセンサ）の映像から、周りの車・歩行者・信号を見つけ、位置や動きをつかむこと。人間でいう「目で見て気づく」部分。SS2 ではこれを飛ばし、正しい位置を Autoware に直接渡す |
| lite | Autoware を使わない練習用のモード。ego は簡単な自前の運転ロジックで、1 回が数秒で終わる |

## 2. 走らせ方は 3 通り。まず lite、次に SS2

| モード | ego を運転するもの | 1 回の時間 | 使いどころ |
|---|---|---|---|
| lite | 自前の簡単なロジック | 数秒 | シナリオや設定の動作確認。**結果を研究の結論に使わない**。運転しているのは Autoware でなく、ADSFuzz に入っている簡単なロジックなので、ぶつかっても Autoware の弱点とは言えない |
| SS2 | Autoware | 約 2 分 | 通常の Fuzzing |
| AWSIM | Autoware（カメラ・LiDAR で認識） | 約 3〜4 分 | 認識（カメラや LiDAR の映像から周りの物を見つけること）まで含めて試したいとき。準備は [AWSIM の準備](docs/AWSIM.md) |

どのモードも、コマンドの `--config` で切り替えるだけです（`configs/lite.yaml`、`ss2.yaml`、`awsim.yaml`）。

同じシナリオを、3 つのモードで 1 回ずつ走らせる例です（コンテナの中で打ちます）。

```bash
S=scenarios/intersection_signal_violation.scenic
adsfuzz run $S --config configs/lite.yaml  --out /data/runs/try_lite    # lite（数秒）。--config を省いても lite になる
adsfuzz run $S --config configs/ss2.yaml   --out /data/runs/try_ss2     # SS2（約 2 分）
adsfuzz run $S --config configs/awsim.yaml --out /data/runs/try_awsim
```

Fuzzing（`adsfuzz fuzz`）も、同じように `--config` を替えるだけです。

## 3. 必要なもの

- Linux（Ubuntu で確認）と Docker
- NVIDIA の GPU と NVIDIA Container Toolkit（コンテナは GPU 付きで起動します）。rootless Docker なら、[GPU の準備](docs/notes.md)が 1 行要ります
- ディスク：Docker イメージに約 26 GB。AWSIM を使うなら、さらに AWSIM 本体と Autoware の学習済みモデルの分

Autoware や Scenic はすべて Docker イメージの中に入るので、手元に入れる必要はありません。

<a id="first-steps"></a>
## 4. はじめての手順（イメージ作成に約 15 分、そのあと 1 分）

```bash
# ここはホストで（コンテナの中では不要。/workspace がこのリポジトリ）
cd ADSFuzz                                  # このリポジトリのフォルダ（名前は置いた場所による）
export ADSFUZZ_DATA=$HOME/adsfuzz-data      # 実行結果を置く場所（大きくなるので空きのあるディスクに）
scripts/build.sh                            # Docker イメージを作る（初回だけ、約 15 分）
scripts/run.sh                              # コンテナに入る

# ここからコンテナの中
adsfuzz run scenarios/intersection_signal_violation.scenic --out /data/runs/try_lite   # lite で 1 回
adsfuzz fuzz --config configs/lite.yaml --scenario scenarios/intersection_signal_violation.scenic \
    --runs 200 --out /data/runs/fuzz_lite   # lite で Fuzzing 200 回（約 30 秒）
adsfuzz report /data/runs/fuzz_lite         # 見つかった危ない場面の一覧
```

コンテナの中では、このリポジトリが `/workspace`、`ADSFUZZ_DATA` のフォルダが `/data` に見えます。
Autoware（SS2）で走らせる手順と、結果の読み方は[チュートリアル](docs/tutorial.md)にあります。

## 5. 確認できていること（2026-12-18 時点）

### 土台が動いている：Scenic で動かした歩行者に、Autoware が反応する

歩行者が横断歩道を渡るシナリオを SS2 で 2 回走らせ、次のことを確かめました（事故の例ではありません）。

- Scenic に書いた歩行者が、シミュレータを通して Autoware に届く
- 歩行者が前を渡っていれば、手前で止まって待つ（2026-12-09）
- 先に通れるなら、止まらずに通り抜ける（2026-12-16）

![ego の速さ（赤）と歩行者との距離（点線）。水色は歩行者が歩いている時間](docs/images/compare_pedestrian_ss2.png)

2 回で動きが違うのは、間に ego の最高速度を 4.2 m/s から 11.1 m/s に上げ、横断歩道に着く時刻が変わったためと見ています。出発位置や歩行者の速さは 2 回とも同じでした。ただし、最高速度だけを変えて走らせ直す確認はまだしていません。

---

### SS2 での Fuzzing で、Autoware の衝突が実際に見つかった

交差点で、赤信号を無視して入ってくる車に ego がぶつかるかを試しました。

- **既定値のまま**：ぶつからない。相手は ego が通り過ぎた後に交差点に入る
- **Fuzzing（16 回）**：1 回ぶつかった。相手が ego より約 1 秒早く入ってきて、ego は 11 m/s のまま減速せずにぶつかる

主な条件を並べます。上の 5 行は固定し、Fuzzing では下の 3 行（相手の車の動き）だけを変えました。太字が 2 回で違う値です。

| 条件 | 上：既定値 | 下：Fuzzing | 意味 |
|---|---|---|---|
| シミュレータ | SS2 | SS2 | 認識は通さない（映像を作らない） |
| 天気・時刻 | なし | なし | SS2 は映像を作らないので、天気は関係しない（AWSIM のときだけ変えられる） |
| 交差点・経路 | 経路 0（直進） | 経路 0（直進） | `ego_route` |
| 信号 | ego 青 / 相手 赤 | ego 青 / 相手 赤 | 相手は赤信号を無視する。現実にありうる組み合わせ |
| 相手 | 車 1 台 | 車 1 台 | `hazard_pattern` |
| 相手が着く時刻 | -0.35 秒 | **1.09 秒** | ぶつかる地点に、相手が ego より何秒先に着くか（負なら後）。`violator_ttc_margin_s` |
| 相手の速さ | 9.7 m/s | **8.4 m/s** | `violator_speed_mps` |
| 相手が走り出す位置 | 46.5 m | **21.0 m** | 交差点までの距離。`violator_runup_m` |

「既定値」の回も、範囲で決まっている値はシナリオがランダムに選びます。上の値はその 1 回で選ばれたものです。動画は 2 倍速、ego が赤です。上の図のオレンジの枠は、下の図と同じ範囲です。

<table class="fig" width="100%">
<colgroup><col width="32%"><col width="68%"></colgroup>
<tr><td colspan="2"><b>既定値</b>：相手は ego が通った後に交差点に入る（最も近いときで 12.8 m）</td></tr>
<tr>
<td width="32%"><img src="docs/images/example_default_ss2.gif" width="100%" alt="既定値の回（上から見た動画、2 倍速）"></td>
<td width="68%"><img src="docs/images/example_default_ss2.png" width="100%" alt="既定値の回の走った跡と速さ"></td>
</tr>
<tr><td colspan="2"><b>Fuzzing で見つけた回</b>：相手が約 1 秒先に入り、ego は減速せずにぶつかる</td></tr>
<tr>
<td width="32%"><img src="docs/images/example_fuzzcollision_ss2.gif" width="100%" alt="Fuzzing の回（上から見た動画、2 倍速）"></td>
<td width="68%"><img src="docs/images/example_fuzzcollision_ss2.png" width="100%" alt="Fuzzing の回の走った跡と速さ"></td>
</tr>
</table>

### 止まっていた歩行者が、ego の動き出しに合わせて飛び出す場面も見つかった（2026-12-16）

SS2 で 20 回走らせたところ、衝突 3 件などが見つかりました。そのうち 1 件は、横断歩道で 11 秒立っていた歩行者が、ego が近づいた瞬間に速足で渡り始め、ego の左側面に当たるものです。同じ条件で走らせ直しても再現しました。詳しくは[結果の見方](docs/results.md#fuzz-example)にあります。

![止まっていた歩行者が飛び出し、ego に当たる（上から見た動画、2 倍速）](docs/images/example_pedestrian_dash_ss2.gif)

### AWSIM でも通しで動く

Autoware はカメラで信号の色を読み、歩行者を待ってからゴールまで走りました。

### AWSIM で 25 時間、949 回の Fuzzing を回し切った（2026-12-16〜17）

並列 2 で、重複を除いて 83 種類の異常を記録しました。ego が走行中の衝突は 3 回で、Autoware のバグと言い切れるものはありませんでした。ただ、歩行者が急に渡り始めると、Autoware が横断歩道で止まるのをやめ、強いブレーキが衝突の約 1 秒前までかからない、という共通の弱点が見えました。詳しくは[25 時間の Fuzzing の結果](docs/long_run.md)にあり、データは [`data/long_run_awsim_1216/`](data/long_run_awsim_1216/) にあります。

![AWSIM で見つかった歩行者との衝突（左：上から見た軌跡、右：速さ）](docs/images/long_run_pedestrian_collision_awsim.png)

## 6. ドキュメント

[チュートリアル](docs/tutorial.md)から始め、各ページの最後にある「次に読む」をたどると、全部のページを順に読めます。目的が決まっているときは、次の表から選んでください。

| こんなとき | ページ |
|---|---|
| 初めて使う | [チュートリアル](docs/tutorial.md) |
| lite・SS2・AWSIM が一通り動くかを、手順と合格の目安つきで確かめたい | [動作確認](docs/selfcheck.md) |
| 結果のファイルや表示を読みたい | [結果の見方](docs/results.md) |
| 長時間 Fuzzing で何が見つかったか、データを見たい | [25 時間の Fuzzing の結果](docs/long_run.md) |
| 特定のもの（車の動き、信号、地図、Autoware の設定など）を Fuzzing したい | [「ここを Fuzzing したい」ときのやり方](docs/tutorial.md#howto-focus) |
| Fuzzing が何をどう変えているか、何を「危ない」と判定するかを知りたい | [Fuzzing のやり方と Fuzz target](docs/fuzzing.md) |
| 全体の構成を知りたい | [仕組み](docs/architecture.md) |
| 設定ファイルを変えたい | [設定ファイル](docs/configuration.md) |
| AWSIM を使いたい | [AWSIM の準備](docs/AWSIM.md) |
| シナリオや判定を足したい、関連研究との対応を知りたい | [拡張する・既存研究との対応](docs/extend.md) |
| うまく動かない、言葉が分からない | [注意点・用語・困ったとき](docs/notes.md) |
