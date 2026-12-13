# $name

$description

<!-- obsops:begin -->
<!-- この範囲は obsops が管理します。project 固有の規則は範囲の外に書いてください。 -->

## obsops project の進め方

この project では、解析の実行と記録を [obsops](https://github.com/Nkzono99/obsops) で管理します。
データは解析ライブラリの Store（sopran など）にあり、obsops は参照と fingerprint だけを記録します。

### 置き場所

| 場所 | 中身 | git |
|---|---|---|
| `obsops.toml` | project の設定と入力の別名 `[data.<alias>]` | 入れる |
| `.obsops/local.toml` | 計算機ごとの絶対パス、解析用 Python、Slurm 設定。全 project に共通の値はユーザー設定（場所は `obso doctor` が表示）にあり、同じキーはここが優先する | 入れない |
| `analysis/<topic>/` | 1 つの問いのスクリプトと `README.md`（いまの答えと根拠の run ID） | 入れる |
| `analysis/README.md` | hub の board に載る要約（`<!-- board -->` ブロック） | 入れる |
| `results/<topic>/<run_id>/` | 1 回の実行。`manifest.toml`、`out/`、`log/` | `manifest.toml` と `out/results.json` |
| `results/_scratch/<topic>/` | `obso run` を通さない試し実行の出力（毎回上書き） | 入れない |
| `LOG.md` | `## YYYY-MM-DD` 見出しの作業記録（追記のみ） | 入れる |
| `notes/` | 日付付きのメモとレポート | 入れる |

### 規則

- 結論や図に使う解析は `obso run analysis/<topic>/<script>.py --why "<確かめたいこと>"` で実行する。
  `--why` には、結果を見て答えが決まる問いの形で目的を書く。
- 人が名前を付けて作り直す可能性のあるデータ（fit の variant、文脈表、採用した dataset など）は、
  `obso data pin` で別名にして `obsops.data("<alias>")` で引く。fingerprint が記録され、作り直されたら `obso stale` に出る。
- sopran などの通常の API で読んでよいのは、公開元の元データと、ライブラリが設定から自動で作る cache だけ。
  これらはライブラリの版の記録で再現できる。
- スクリプトに絶対パスや Store の `variants/` へのパスを書かない（`obso run` と `obso doctor` が警告する）。
- パラメータは `obsops.param()`、出力ファイルは `obsops.out()`、本文や図に引用する数値は
  `obsops.result(key, value, unit=...)` で書く。単位のある量には必ず `unit` を付ける。
- 新しいスクリプトや条件は、まず `--scope quick` で確かめる（スクリプトは `obsops.scope()` を見て部分集合に絞る）。
  結論と数値は `--scope full` の run から取る。
- 条件を変えて比べるときは `obso rerun <run_id> --set k=v --why "..."` で新しい run を作り、`obso diff` で差を確かめる。
  既存の run の出力を書き換えない。
- 入力の別名を切り替えたら `obso stale` を見て、影響を受ける結論を再実行するか、古いままである旨を書き添える。
- 分かったことは topic の `README.md` に run ID と一緒に書き、経緯と採らなかった案は `LOG.md` に追記する。
  hub に見せる結論は `analysis/README.md` の board ブロックに書く。
- 図や論文へ数値を運ぶときは `results/<topic>/<run_id>/out/results.json` を読み、値を手で写さない。
- 長い処理は `obso run ... --slurm` で投入し、`obso sync` で状態を反映する。実行中の run のスクリプトや入力を書き換えない。
- 重い出力は解析ライブラリの Store に書き、`obsops.store_output()` で参照を記録する。
  できた variant を解析に使うときは別名に pin する。
- 残す run は README・LOG・notes に run ID を書くか `obso keep` する。引用の無い古い run は `obso clean` で片付ける
  （既定は一覧の表示だけで、`--yes` で削除する）。

### コマンド

| コマンド | 働き |
|---|---|
| `obso run SCRIPT --why TEXT [--set k=v] [--scope quick\|full] [--slurm] [-- ARGS]` | 実行して記録する |
| `obso rerun RUN [--set k=v] [--why TEXT] [--slurm]` | 同じスクリプトを、いまの別名とコードで条件を変えて再実行する |
| `obso list [--topic T] [--status S] [--json]` / `obso show RUN` | run の一覧 / 1 件の詳細 |
| `obso diff RUN_A RUN_B` | 入力・パラメータ・コード・結果の差 |
| `obso stale` | 入力が変わって古くなった run |
| `obso data [list\|pin ALIAS k=v ...]` | 入力の別名の一覧と切り替え |
| `obso note RUN TEXT` / `obso keep RUN` | run への注記 / 残す印 |
| `obso sync` | Slurm の状態を manifest に反映する |
| `obso clean [--older-than DAYS] [--yes]` | 引用されていない古い run を片付ける |
| `obso context` / `obso doctor` | 現状の要約 / 設定と記録の検査 |

### スクリプトの形

```python
import obsops

emin = obsops.param("emin", 60.0, unit="eV")  # obso run --set emin=70 で上書き
fits = obsops.data("fits")  # 読んだ入力は manifest に記録される
quick = obsops.scope() == "quick"  # quick では部分集合だけを読む

table.to_csv(obsops.out("summary.csv"))
fig.savefig(obsops.out("gain.png"))
obsops.result("slope", slope, unit="nT/eV")
```

<!-- obsops:end -->
