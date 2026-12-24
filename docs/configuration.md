# 設定ファイル：backend・campaign・oracle の 3 つを書く

`configs/` に 3 つの例があります。

| ファイル | 使う場面 |
|---|---|
| `lite.yaml` | Autoware なしで、シナリオや戦略を手早く試す |
| `ss2.yaml` | SS2 + Autoware（描画なし）。普段使う設定 |
| `awsim.yaml` | AWSIM を使う（[docs/AWSIM.md](AWSIM.md) の準備が必要） |

`backend:` には走らせる環境、`campaign:` には戦略・回数・並列数・出力先、`oracle:` には異常判定の閾値を書きます。コマンドラインの `--runs` や `--workers` は設定ファイルより優先されます。

並列数（`workers`）は、Autoware を同時に何個起動するかと同じ意味です。1 個あたり CPU を数コア使うので、64 コアのサーバなら 2〜4 が目安です。並列にしても、ROS のドメイン ID とポート番号はワーカーごとに分かれるので、互いに干渉しません。

---
次に読む：[AWSIM の準備](AWSIM.md)（カメラ・LiDAR の映像から Autoware に認識させる構成） ｜ [README に戻る](../README.md)
