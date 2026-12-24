# AWSIM で 25 時間 Fuzzing したときのデータ（2026-12-16〜17）

949 回の実行の要約と、重複を除いた 83 種類の異常の入力・判定・走行記録です。結果の読み方と見つかったものは [25 時間の Fuzzing の結果](../../docs/long_run.md) にあります。

| ファイル | 中身 |
|---|---|
| `campaign.json` | 実行したときの設定 |
| `stats.json` | 集計（実行回数、異常の種類の数、かかった時間） |
| `results.jsonl.gz` | 949 回すべての要約（1 行 1 回。変えた値、判定、指標） |
| `fuzz.log` | 実行中の表示 |
| `failures/index.json` | 異常の種類ごとの件数と、最初に見つかった時刻 |
| `failures/<ハッシュ>/` | `case.json`（再現用の入力）、`result.json`（判定）、`trace.json.gz`（0.05 秒ごとの位置と速さ）、`scenario.scenic` |

Autoware と AWSIM のログ（`failures/<ハッシュ>/stack_logs/`）は大きいので、ここには入れていません。ログを含む全体は GitHub の [Release](https://github.com/kuroishirai/ADSFuzz-Tutorial/releases/tag/data-long-run-awsim-1216) にある `long_run_awsim_1216_full.tar.gz` にあります。ログの中のサーバ名は伏せてあります。
