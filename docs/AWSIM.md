# AWSIM を使う：GPU で描画したセンサ映像から、Autoware に周りを認識させる

既定の構成（simple_sensor_simulator）では、Autoware の認識部には物体の正解値がそのまま渡ります。
AWSIM を使うと、AWSIM が新宿の街を GPU で描画し、カメラ画像と LiDAR 点群を作ります。Autoware はそれを AI モデル（TensorRT）で認識してから運転するので、見落としや誤認識まで含めたテストになります。

この章の手順は、2026-12-09 に画面のない Linux サーバ（RTX 4090）で上から順に実行して確認しました。

## 1. 準備は 3 つ。どれも最初の 1 回だけ

### 1-1. Unity のライセンスを用意する

配布されている AWSIM-Demo には、SS2 とつなぐ画面（シーン）が入っていません。そのため、AWSIM を Unity でビルドし直す必要があります。ビルドは Docker の中で行うので、Unity をインストールする必要はありません。必要なのは Unity のライセンスだけです。

1. [Unity ID](https://id.unity.com) を作る（Personal または Student。どちらも無料）
2. 画面のある PC（手元の Mac など）に Unity Hub を入れてログインし、設定 → ライセンス → 追加 →「無料の Personal ライセンスを取得」を選ぶ
3. できたライセンスファイル `Unity_lic.ulf` を、サーバの `~/.config/adsfuzz/Unity_lic.ulf` に置く
   - 場所：Mac は `/Library/Application Support/Unity/Unity_lic.ulf`、Windows は `C:\ProgramData\Unity\Unity_lic.ulf`
   - scp が通らなければ、Mac で `cat "/Library/Application Support/Unity/Unity_lic.ulf" | pbcopy` を実行し、サーバで `cat > ~/.config/adsfuzz/Unity_lic.ulf` に貼り付けて Ctrl+D を押す
4. サーバで `scripts/setup_unity_env.sh` を実行し、メールアドレスとパスワードを入れる
   - シリアル番号は空欄で構いません。ビルドスクリプトがライセンスファイルから本物のシリアルを取り出します。ファイルに見える `SerialMasked`（末尾が `XXXX`）は表示用の値で、ライセンスの有効化には使えません。

### 1-2. AWSIM をビルドする（約 15〜30 分。サーバの負荷による）

```bash
scripts/build_awsim.sh
```

Unity 入りのコンテナ（GameCI の `unityci/editor:ubuntu-6000.3.29f1-linux-il2cpp-4`）が、次の処理を順に行います。

1. ライセンスの有効化
2. 新宿の 3D モデル（`Shinjuku.unitypackage`）の取り込み
3. SS2 とつなぐ画面での HDRP ビルド
4. ライセンスの返却

できあがりは `$ADSFUZZ_DATA/awsim_build/out/AWSIM-Demo/AWSIM-Demo.x86_64`（3.5 GB）です。

ビルド前に、AWSIM のソースへ 2 か所だけ手を入れています。

- ビルドする画面を `IntegrateScenarioSimulatorDemo.unity` に変える
- SS2 との通信ポートを環境変数 `AWSIM_SS2_ADDRESS` で変えられるようにする（元は 8080 に固定。並列実行のため）

### 1-3. Autoware の AI モデルを入れる（約 2 GB）

```bash
scripts/get_autoware_models.sh
```

Autoware 2.1.1 の認識モデル（LiDAR の物体検出、信号の認識など）を Hugging Face から `$ADSFUZZ_DATA/autoware_data` にダウンロードします。
初回の実行時に、Autoware がこれを GPU 用に変換します（TensorRT エンジンの作成、数分）。変換結果は同じ場所に保存されるので、2 回目からは不要です。

## 2. 走らせる

`scripts/run.sh` は、AWSIM とモデルがあれば自動でコンテナにマウントします。あとは設定ファイルを `configs/awsim.yaml` にするだけです。

```bash
adsfuzz run scenarios/intersection_signal_violation.scenic --config configs/awsim.yaml \
    -p hazard_pattern=pedestrian -p ego_route=3 -p pedestrian_trigger_m=40.0 -p domain_timeout_s=90.0 \
    --out /data/runs/try_awsim
adsfuzz plot /data/runs/try_awsim
```

画面のないサーバでも、AWSIM は仮想画面（Xvfb）の上で起動し、描画には RTX 4090 を Vulkan で使います。確認したときは、GPU メモリ約 4.4 GB、使用率は約 50% でした。1 回の実行は約 3 分です（初回は TensorRT の変換が入るので約 4 分）。

## 3. 動作確認の結果

### 歩行者のシナリオは最後まで正しく走った

AWSIM の構成で、歩行者が横断するシナリオを走らせた結果です（2026-12-09）。

![AWSIM での歩行者シナリオ](images/example_pedestrian_awsim.png)

- 歩行者の約 3 m 手前で止まり、渡り終えたら再発進した
- 交差点の信号を、カメラ映像から「青」と認識して通過した
- ゴールに到着し、走行中に Autoware が MRM（緊急停止の状態）に入ることは一度もなかった

### ここまでに直した不具合

どれも Autoware 側の問題ではなく、シミュレーション環境の問題でした。AWSIM 側の修正は `scripts/build_awsim.sh` がビルド時に自動で当てます。

| 症状 | 原因 | 対処 |
|---|---|---|
| 信号の前で止まったまま動かない | 地図にあって 3D の街に無い信号が混じると、AWSIM が例外（`KeyNotFoundException`）を出して信号の更新を打ち切る。信号が消灯したままになり、Autoware には色が「不明」に見える | AWSIM に、知らない信号を読み飛ばす修正を入れた |
| 走行中ずっと MRM に入ったり抜けたりする（走行時間の約 25%） | AWSIM の自車の IMU と車速が 30 Hz でしか配信されず、50 Hz で動く Autoware の自己位置推定（EKF）に「速度の観測が無い周期」ができ、そのたびに警告が出ていた | SS2 用シーンの自車の配信周期を、IMU 100 Hz・車速 60 Hz に上げた（実車並み） |
| サーバが混んでいるときだけ、MRM に何十回も出入りする（1 回の走行で合計 5〜18 秒） | LiDAR による位置合わせ（NDT）の結果は 0.1 秒ごとに届き、EKF は 1 つの結果を 0.1 秒（5 周期）だけ使う。結果が少しでも遅れると「位置が届いていない」周期ができ、EKF の診断が警告（`pose topic is delay`）を出して自動運転を不可と判定する | Docker イメージの中で、EKF の `pose_smoothing_steps` を 5 から 10 に変更（1 つの結果を 0.2 秒使う）。負荷の高い状態（load average 45）でも MRM は 0 回になった |
| 他の人が GPU を使い切っているときだけ、MRM に何百回も出入りする（走行時間の最大 8 割） | GPU の取り合いで AWSIM の描画が遅れ、IMU と車速が 0.1 秒おきにまとめて届く。EKF は 1 つの値を 0.04 秒（2 周期）しか使わないので、「速度が届いていない」周期ができ、警告（`twist topic is delay`）が出る | EKF の `twist_smoothing_steps` を 2 から 6 に（0.12 秒）、`max_twist_queue_size` を 2 から 10 に変更。GPU 使用率 98% の状態でも MRM は 0 回になった |
| 歩行者が渡り終えても発進しない | 歩行者の行き先が横断歩道の端で、渡り終えた後も横断歩道の上に立っていた | 行き先を、横断歩道を抜けた 3 m 先（歩道）に変えた |
| シミュレーション時刻が実時間から少しずつ遅れる | ブリッジが「前のフレームから 0.05 秒」でペースを取っていて、処理時間の分だけ遅れが積み重なった | 開始時刻からの絶対的な予定でペースを取るようにした（ずれは ±6 ms 以内） |

MRM の原因は、Autoware の診断（`ekf_localizer` の `twist_queue_size: 0`、`twist_no_update_count: 1`）と、AWSIM のシーン設定（`_outputHz: 30`）を突き合わせて特定しました。調査に使ったスクリプトは `tools/ekf_diag_probe.py` です。

2 つめの MRM（サーバが混んでいるとき）は、`tools/mrm_trigger_probe.py` で特定しました。このスクリプトは、Autoware が自動運転を不可と判定した瞬間ごとに、その直前 1 秒間に出ていた警告を集計します。61 回すべてで、直前に同じ EKF の警告が出ていました。

これらの対処のあとも、走行中に 0.1〜0.3 秒だけ MRM が出ることがあります（2026-12-10〜16 の AWSIM の走行で、数回に 1 回）。そのときの記録では、直前に自己位置推定の診断（`/autoware/localization/sensor_fusion_status`）が 1 回だけ WARN になり、0.1 秒後に元に戻っています。上の 2 つめ・3 つめと同じく、EKF への入力が一瞬遅れたものとみています。ただし、そのときの EKF の警告文は記録に残っておらず、`tools/mrm_trigger_probe.py` での確認はしていません。MRM の判定は「1 回 0.5 秒以上、または合計 1 秒以上」なので、この長さでは違反になりません。並列数を増やしてサーバが混むと、この短い MRM が増える可能性があります。

### コンテナが GPU を見失うことがある

サーバ側で `systemctl daemon-reload` などが実行されると、動いているコンテナから GPU が見えなくなることがあります（Docker の既知の現象）。この状態になると、次のように失敗します。

- コンテナの中の `nvidia-smi` が `Failed to initialize NVML: Unknown Error` を出す
- AWSIM は `No supported renderers found` と記録して終了する

対策として、次の 2 つを入れています。

- `scripts/run.sh` は、GPU を見失ったコンテナを見つけると、自動で作り直します。ファイルはすべてホスト側にあるので、作り直しても何も失われません。
- `adsfuzz run` は、AWSIM を起動する前に GPU を確認します。使えない場合は、作り直し方を表示してすぐに止まります。

## 4. 補足

- `configs/awsim.yaml` では、SS2 の疑似センサを切っています（`attach_sensors: "false"`）。センサは AWSIM が出すためです。信号の疑似検出器は残しています。
- 並列で走らせると、AWSIM もワーカーの数だけ起動します。GPU メモリは 1 台あたり約 4.4 GB 使うので、RTX 4090（24 GB）なら 2〜3 並列が目安です（未検証）。
- 自車の最高速度は、設定ファイルの `backend.ego_max_speed`（m/s）で決まります。既定は 11.11（40 km/h）です。Autoware 2.1.1 の初期設定は 4.17（15 km/h）なので、Docker イメージで Autoware 側の上限を 60 km/h に引き上げたうえで、この値を速度制限として渡しています。
- AWSIM の構成は GPU を多く使います。他の人の学習などで GPU の計算が埋まっていると、センサの配信や認識が遅れ、MRM が増えます。速度が高いほど遅れの影響は大きく出ます。大量に回す探索は SS2 の構成（GPU をほぼ使わない）で行い、見つかったケースを GPU が空いているときに AWSIM で確かめる使い方を勧めます。
- 新宿の 3D モデルは CC BY-NC 4.0 です。研究などの非商用利用に限ります。

---
次に読む：[25 時間の Fuzzing の結果](long_run.md)（AWSIM で長時間回すと何が見つかるか） ｜ [README に戻る](../README.md)
