# ADSFuzz：Autoware を相手に、危ない場面を自動で探す

ADSFuzz は、自動運転システム Autoware をシミュレータで何百回も走らせ、衝突・ニアミス・信号無視などの危ない場面を自動で集めるツールです。
1 回ごとに、周りの車や歩行者の動き、信号、地図などを少しずつ変えます（これを Fuzzing と呼びます）。走行の状況（シナリオ）は Scenic という言語で書きます。

初めての人は、この README を最後まで読んでから、[チュートリアル](docs/tutorial.md)を上から順に進めてください。

## 1. 最初に知っておく言葉

| 言葉 | 意味 |
|---|---|
| ego（自車） | Autoware が運転する車。危ない目にあうかを調べる対象 |
| シナリオ | 「どの道を走り、周りの車や歩行者がどう動くか」の設定。`scenarios/*.scenic` に Scenic で書く |
| Fuzzing | シナリオの値（速さ・距離・経路など）や構成を変えながら何度も走らせ、危ない場面を探すこと |
| SS2 | scenario_simulator_v2。Autoware 用の軽いシミュレータ。周りの物体の位置を Autoware にそのまま渡す |
| AWSIM | Unity で作られた重いシミュレータ。カメラや LiDAR の映像を作り、Autoware に本物の認識をさせる |
| lite | Autoware を使わない練習用のモード。ego は簡単な自前の運転ロジックで、1 回が数秒で終わる |

## 2. 走らせ方は 3 通り。まず lite、次に SS2

| モード | ego を運転するもの | 1 回の時間 | 使いどころ |
|---|---|---|---|
| lite | 自前の簡単なロジック | 数秒 | シナリオや設定の動作確認。**結果を研究の結論に使わない** |
| SS2 | Autoware | 約 2 分 | 通常の Fuzzing |
| AWSIM | Autoware（カメラ・LiDAR で認識） | 約 3〜4 分 | 認識まで含めて試したいとき。準備は [AWSIM の準備](docs/AWSIM.md) |

どのモードも、コマンドの `--config` で切り替えるだけです（`configs/lite.yaml`、`ss2.yaml`、`awsim.yaml`）。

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

**Autoware 2.1.1 が、Scenic で動かした歩行者に合わせて減速した。**
歩行者が横断歩道を渡るシナリオで、Autoware は秒速 11 m から 3 m まで減速し、歩行者と 8.6 m 以上の間をあけて横断歩道を通り、ゴールまで走りました（2026-12-16、[動作確認](docs/selfcheck.md)の手順 2）。2026-12-09 の時点では、手前 3.7 m で止まって待ってから再発進していました。止まらなくなった理由は、まだ調べていません。

![歩行者の横断に合わせて Autoware が減速した例](docs/images/example_pedestrian_ss2.png)

**Fuzzing で、Autoware の衝突が実際に見つかった。**
SS2 で 6 回走らせたところ、衝突 1 件とニアミス 1 件が見つかりました。下の図では、黄信号を約 10 m/s で突っ切ってきた車に、右折中の ego（2.7 m/s）がほぼ減速せずにぶつかっています。

![Fuzzing で見つかった衝突の例](docs/images/example_collision_ss2.png)

**止まっていた歩行者が、ego の動き出しに合わせて飛び出す場面も見つかった（2026-12-16）。**
SS2 で 20 回走らせたところ、衝突 3 件などが見つかりました。そのうち 1 件は、横断歩道で 11 秒立っていた歩行者が、ego が近づいた瞬間に速足で渡り始め、ego の左側面に当たるものです。同じ条件で走らせ直しても再現しました。詳しくは[結果の見方](docs/results.md#fuzz-example)にあります。

![止まっていた歩行者が飛び出し、ego に当たる（上から見た動画、2 倍速）](docs/images/example_pedestrian_dash_ss2.gif)

**AWSIM でも通しで動く。**
Autoware はカメラで信号の色を読み、歩行者を待ってからゴールまで走りました。

**AWSIM で 25 時間、949 回の Fuzzing を回し切った（2026-12-16〜17）。**
並列 2 で、重複を除いて 83 種類の異常を記録しました。ego が走行中の衝突は 3 回で、Autoware のバグと言い切れるものはありませんでした。ただ、歩行者が急に渡り始めると、Autoware が横断歩道で止まるのをやめ、強いブレーキが衝突の約 1 秒前までかからない、という共通の弱点が見えました。詳しくは[25 時間の Fuzzing の結果](docs/long_run.md)にあり、データは [`data/long_run_awsim_1216/`](data/long_run_awsim_1216/) にあります。

![AWSIM で見つかった歩行者との衝突（左：上から見た軌跡、右：速さ）](docs/images/long_run_pedestrian_collision_awsim.png)

## 6. ドキュメント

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
