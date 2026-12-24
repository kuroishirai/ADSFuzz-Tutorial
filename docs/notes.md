# 注意点・用語・困ったとき

## 注意点とつまずきやすい所

- **Docker は `scripts/` 経由で使う。** `scripts/env.sh` の `dk` コマンドは、自分の rootless Docker が動いていればそれを、無ければ system Docker（`/var/run/docker.sock`）を使います。rootless なら、イメージは自分の置き場に入り、共有の `/var/lib/docker` を使いません。別の Docker を使いたいときは、環境変数 `ADSFUZZ_DOCKER_HOST` で変えられます。ADSFuzz のイメージとコンテナにはすべて `project=adsfuzz` ラベルが付いているので、片付けるときは `--filter label=project=adsfuzz` を付けてください。フィルタなしの `docker system prune -a` を打つと、他のイメージまで消えます。
- **rootless Docker で GPU を使うには、`sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml` を一度だけ実行します。** `scripts/run.sh` は、まず `--device nvidia.com/gpu=all` で GPU を渡します。Docker を起動したあとにこのファイルを作った場合、Docker を再起動するまではこの名前が通じません。そのときは、同じファイルに書かれた装置とライブラリを `scripts/cdi_args.py` で 1 つずつ渡します（他のコンテナを止めずに済みます）。
- **Autoware の ego は約 4 m/s とゆっくり走る。** 制限時間（`domain_timeout_s`）が 60 秒程度だとゴール前に時間切れになり、`goal_not_reached` が増えます。90 秒以上を目安にしてください。
- **SS2 の周りの車は、普段は信号を守る。** そのため信号無視の車と横断する歩行者は、点列をたどる指示（`FollowTrajectoryAction`）で動かしています。新しい behavior で信号を無視させたいときも、同じ方法を使ってください。
- **lite の結果を研究の結論にしない。** lite の ego は Autoware ではありません。
- **赤信号の判定は近似。** Lanelet2 上で、信号の付いた lanelet から次の lanelet に移った瞬間の信号の色で判定しています。
- **天候・時間帯は AWSIM の再ビルドが必要。** [Fuzz target](fuzzing.md#targets) の `environment` を参照してください。
- **SS2 の信号は、2026-12-11 より前は Autoware に届いていなかった。** Autoware 2.x の `dummy_traffic_light_publisher` は `/simulator/input/traffic_signals` しか受け取らず、そこに誰も送っていなかったため、Autoware は常に「信号の情報なし」で走っていました。また信号の色を替えるたびに前の色が消えず、赤と青が同時に点いていました。どちらもブリッジで直しました。それより前に SS2 で出た `red_light` は信用しないでください。

## 用語

| 用語 | 意味 |
|---|---|
| ego | 自車。Autoware が運転する |
| run | シナリオの 1 回の実行 |
| SS2 | scenario_simulator_v2。周りの車・歩行者・信号を動かし、Autoware を起動するシミュレータ |
| ブリッジ | Scenic と SS2 の間で指示と状態をやり取りする、ADSFuzz の C++ ノード |
| lite | Autoware なしで動く Python の簡易シミュレータ |
| オラクル | 走行記録から異常かどうかを判定する部品 |
| genome | 構造 Fuzzing で使う、シナリオの設計図（JSON） |
| engage | Autoware が自動運転を開始すること |
| TTC | Time To Collision。今の速さのままだと何秒後にぶつかるか |

## 困ったとき

まず `stack_logs/` の中のログを見てください。ブリッジのエラーは `request failed:` で始まる行に出ます。それでも分からないときは白井まで聞いてください。

---
ドキュメントはこのページで最後です。[README に戻る](../README.md) ｜ 最初から読むなら [チュートリアル](tutorial.md)
