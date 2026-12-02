# obsops 仕様

obsops は、衛星観測データの解析研究を AI エージェントと進めるためのプロジェクトハーネスです。
「どの解析が、どのデータを、どの設定で読み、何を出し、何が分かったか」を、実行するだけで残る記録にします。

この文書は v0 の設計です。実装はまだありません。未決の点は末尾にまとめます。

## 1. 位置づけ

| 道具 | 役割 |
|---|---|
| [sopran](https://github.com/Nkzono99/sopran) などの解析ライブラリ | データの取得・保存・解析・可視化。Store と variant ID でデータの同一性を保証する |
| **obsops** | 解析の実行記録、入力の系譜、結果の数値、知見の記録、エージェント向け規則 |
| [runops](https://github.com/Nkzono99/runops) | シミュレーション run の管理（obsops と対になる） |
| [paperops](https://github.com/Nkzono99/paperops) | 論文。obsops project を source として結果を読む |
| [runops-hub](https://github.com/Nkzono99/runops-hub) | 複数の project と論文を 1 か所から扱う入口 |

obsops はデータを持ちません。大きなデータは解析ライブラリの Store に置き、obsops は参照と fingerprint だけを記録します。

## 2. 設計の原則

1. **実行すれば記録が残る。** run を事前に作る手順を置かず、`obso run` の 1 コマンドで manifest まで書く。
2. **入力は名前で引く。** スクリプトに絶対パスを書かず、別名から Store 経由で解決する。読んだ入力は自動で manifest に入る。
3. **結果は数値として残す。** 図や本文へ運ぶ値は `results.json` に単位付きで書き、run ID とキーで引く。
4. **古くなった結果が分かる。** 入力の差し替えで影響を受ける run を機械的に列挙できる。
5. **手数を増やさない。** 数分の解析に対して設定ファイルや状態管理を要求しない。
6. **runops と揃えるのは外から見える形だけ。** run ID の形式、`manifest.toml` という名前、`LOG.md` と board の書式、一覧系コマンドの JSON を揃え、hub と paperops から同じように扱えるようにする。内部の概念（case、survey、状態遷移、launcher）は引き継がない。

## 3. 単位

| 単位 | 場所 | 中身 |
|---|---|---|
| project | `obsops.toml` のある directory | 1 つの研究テーマ |
| topic | `analysis/<topic>/` | 1 つの問い。スクリプトと、いまの答えを書く `README.md` |
| run | `results/<topic>/<run_id>/` | 1 回の実行。`manifest.toml`、`out/`、`log/` |

- run ID は `R{YYYYMMDD}-{NNNN}`（project 内で一意、不変）。
- topic 名は小文字の英数字とハイフン。
- 置き場所の名前は `results/` とする。「run」は 1 回の実行を指す語として CLI と ID に使い、directory は中身（解析の結果）で名付ける。解析ライブラリ側の全期間 fit run（Store の variant）や、runops project の `runs/`（シミュレーション）と区別するため。
- 条件違いの比較は、別の run を作って `obso diff` で比べる。パラメータの直積展開（survey）は持たない。

## 4. ディレクトリ構成

```text
<project>/
  obsops.toml              # project の設定と入力の別名
  AGENTS.md  CLAUDE.md     # エージェント向け規則（obsops が生成・更新）
  LOG.md                   # 日付見出しの作業記録（追記）
  analysis/
    README.md              # board ブロック（hub が集約）
    <topic>/
      README.md            # 問い、いまの答え、根拠の run ID
      *.py                 # 解析スクリプト
  results/
    <topic>/<run_id>/
      manifest.toml
      out/                 # 軽い出力（csv, json, png）と results.json
      log/                 # stdout, stderr, Slurm の job ログ
    _scratch/<topic>/      # 記録しない素の実行の出力（上書き）
  notes/                   # 日付付きのメモ、レポート
  .obsops/
    local.toml             # 計算機ごとの設定（git 管理外）
```

git に入れるのは、設定、スクリプト、README、LOG、notes、および `results/**/manifest.toml` と `results/**/out/results.json` です。
それ以外の `results/` の中身と `.obsops/local.toml` は `.gitignore` で外します。

## 5. `obsops.toml`

```toml
[project]
name = "kaguya-er"
description = "KAGUYA 電子反射計による月面磁場強度の解析"

# 入力の別名。スクリプトは obsops.data("fits") で引く。
[data.fits]
provider = "sopran"
dataset = "models.experimental.kaguya.er.finite_bin_fits"
variant = "bb-default-kyoto-pr-v1-01169edc"

# 別の run の出力も入力にできる（標本の定義など）。
[data.dayside_sample]
provider = "run"
run = "R20261203-0004"
file = "sample.csv"

# Store を通らないファイル。場所は .obsops/local.toml の roots で解決する。
[data.svm]
provider = "file"
root = "external"
path = "tsunakawa2015/svm3d.nc"
```

別名の指す先を書き換える操作が「採用する入力の切り替え」です。切り替えると、古い入力で作った run が `obso stale` に現れます。

### provider

| provider | 解決 | fingerprint |
|---|---|---|
| `sopran` | sopran の config が決める Store root と dataset ID・variant ID | variant ID と `catalog.parquet` の sha256 |
| `run` | project 内の run の `out/<file>` | run ID とファイルの sha256 |
| `file` | `.obsops/local.toml` の `[roots]` と相対パス | ファイルの sha256 |

provider は差し替え可能な境界です。obsops の中核は sopran を import せず、`sopran` provider を使う経路だけが読み込みます。

### `.obsops/local.toml`（計算機ごと）

```toml
[roots]
external = "/work/<group>/<user>/external"

[slurm]
partition = "<partition>"
options = ["--rsc", "p=1:t=8:c=8:m=32G"]
setup = ["source /work/<group>/<user>/env/analysis/bin/activate"]
```

絶対パスとキュー名はこのファイルだけに置きます。

## 6. `manifest.toml`

```toml
[run]
id = "R20261203-0007"
topic = "drivers"
why = "emin を 70 eV に上げても強度依存の傾きが保たれるかを確かめる"
scope = "full"                  # quick | full
status = "completed"            # submitted | running | completed | failed | cancelled
created_at = "2026-12-03T10:12:04+09:00"
parent = "R20261203-0005"       # rerun の元（無ければ省略）
keep = false

[command]
script = "analysis/drivers/gain.py"
argv = []

[params]
emin = 70.0

[code]
git_commit = "f14bb8b"
git_dirty = true
diff_sha256 = "…"
script_sha256 = "…"
python = "3.12.4"
[code.packages]
sopran = "0.9.1"
numpy = "2.1.0"

[[inputs]]
alias = "fits"
provider = "sopran"
dataset = "models.experimental.kaguya.er.finite_bin_fits"
variant = "bb-default-kyoto-pr-v1-01169edc"
fingerprint = "sha256:…"

[[outputs]]
kind = "file"
path = "out/summary.csv"
sha256 = "…"

[[outputs]]
kind = "store"                  # 重い出力は参照だけ
provider = "sopran"
dataset = "models.experimental.kaguya.er.window_context"
variant = "…"

[job]
backend = "slurm"               # local | slurm
[[job.attempts]]
job_id = "1234567"
started_at = "…"
finished_at = "…"
exit_code = 0

[[notes]]
at = "…"
by = "user"
text = "…"
```

- `why` は必須。
- `[[inputs]]` はスクリプトが実際に `obsops.data()` で引いたものを実行時に記録する。
- `[code.packages]` は `obsops.toml` の `[project] track_packages` に挙げたものを記録する。
- `job.attempts[].finished_at` と `notes[].at` は runops と同じ名前にする（hub が同じキーで読む）。

### scope

`quick` は部分集合での確認（例: 2,000 窓）、`full` は対象全体です。
board、`README.md` の結論、論文へ渡す数値は `full` の run から取ります。`quick` の run は `obso list` で区別して表示します。

## 7. スクリプトから使う API

```python
import obsops

emin = obsops.param("emin", 60.0, unit="eV")      # --set emin=70 で上書き
fits = obsops.data("fits")                         # DataRef（.path、provider 固有の読み出し）
quick = obsops.scope() == "quick"

# ... 解析 ...

table.to_csv(obsops.out("summary.csv"))            # out/ 内の Path
fig.savefig(obsops.out("gain.png"))
obsops.result("slope", 0.31, unit="nT/eV")         # out/results.json
obsops.result("n_windows", 18234)
```

- `obso run` の下では run の directory に書き、manifest に入力・出力・パラメータを記録する。
- `python analysis/<topic>/x.py` と直接実行した場合は `results/_scratch/<topic>/` に書き、manifest は作らない。書きかけの確認に使う。
- `results.json` は `{ "<key>": { "value": …, "unit": "…" } }` の形。

## 8. CLI

配布名とコマンドは `obsops`、短縮形は `obso`。

| コマンド | 働き |
|---|---|
| `obso init [PATH]` | project を作る |
| `obso run SCRIPT [--set k=v]… --why TEXT [--scope quick\|full] [--slurm]` | 実行して記録する |
| `obso rerun RUN [--set k=v]… [--why TEXT]` | 同じスクリプトを現在の別名とコードで再実行する（`parent` を記録） |
| `obso list [--topic T] [--status S] [--brief] [--json]` | run の一覧 |
| `obso show RUN` | manifest、results、出力の要約 |
| `obso diff RUN_A RUN_B` | 入力、params、コード、results の差 |
| `obso stale [--json]` | 古くなった run の一覧（下記） |
| `obso data [list\|pin ALIAS …]` | 別名の一覧と切り替え |
| `obso note RUN TEXT [--by NAME]` | run に note を足す |
| `obso keep RUN` / `obso clean [--older-than DAYS]` | 残す印と、引用されていない run の掃除 |
| `obso sync` | Slurm の状態を manifest に反映する |
| `obso context [--json]` | エージェント向けの現状要約 |
| `obso doctor` | 設定、別名の解決、manifest の整合を検査する |

### stale の定義

run は次のどちらかで stale です。

- 記録した入力の fingerprint が、同じ別名の現在の fingerprint と違う。
- `provider = "run"` の入力元が stale である。

スクリプトが記録後に変わった run は「コード変更あり」として別に表示します。

### 引用と掃除

`analysis/**/README.md`、`LOG.md`、`notes/` に run ID が現れる run、`keep = true` の run、他の run や別名の入力元になっている run は「引用されている」とみなします。
`obso clean` はそれ以外で指定日数より古い run を、一覧を見せてから削除します。

## 9. 重い処理（全期間 fit など）

重い処理も `obso run … --slurm` で起動します。出力は Store の variant になり、manifest には `kind = "store"` の参照、目的、job ID が入ります。

入力と設定の固定、日別の進捗、再開条件は解析ライブラリ側の記録（sopran の `run.json` など）が正本です。obsops はそれを上書きせず、`obso show` と `obso context` で読んで表示します。
できた variant を解析で使うときは、`obso data pin` で別名に結び付けます。

## 10. hub・paperops との契約

obsops project は次を満たします。

- root に `obsops.toml` がある。
- run は `manifest.toml` を持つ directory で、ID は `R\d{8}-\d{4}`。
- `obso list --brief --json` は run ごとに `id`、`status`、`run_dir`、`label`（topic と why）、`job_id`、`elapsed` を返す。
- `obso context --json` は `status_counts` を含む。
- `LOG.md` は `## YYYY-MM-DD` 見出しで追記する。
- `analysis/README.md` の `<!-- board -->` ブロックは runops project と同じ書式で、`対象 run` に run ID を書く。
- 論文側は `results/<topic>/<run_id>/out/` のファイルと `results.json` を読む。

hub 側では、member の判定に `obsops.toml` を加え、一括実行で `runo` と `obso` を呼び分ける変更が要ります。`hub auto` への対応は後の段階で扱います。

## 11. エージェント向けハーネス

`obso init` は `AGENTS.md`（Claude Code 向けに `CLAUDE.md`）と skill を生成します。v0 の規則は次に絞ります。

- 解析は `obso run` で実行し、`why` に目的を書く。
- 入力は `obsops.data()` で引き、絶対パスを書かない。
- まず `--scope quick` で確かめ、結論と数値は `full` の run から取る。
- 分かったことは topic の `README.md` に run ID と一緒に書き、経緯は `LOG.md` に追記する。
- 実行中の重い処理の入力・コードを差し替えない。設定を変えた結果は別の variant に出す。

生成物の更新（lock とハッシュによる上書き判定）と HarnessOps 連携は runops と同じ方式を後の段階で入れます。

## 12. パッケージ

- 配布名 `obsops`、Apache-2.0、Python 3.11 以上。
- 依存は CLI と TOML の読み書きに必要な最小限。sopran は extras（`obsops[sopran]`）。
- runops には依存しない。共通部分の切り出しは、2 つの実装が並んでから判断する。

## 13. 段階

1. 最小実装: `init`、`run`（local）、`list`、`show`、`note`、`data`、Python API、`sopran`・`run`・`file` provider。
2. 試金石: KAGUYA ER 解析の一部を新しい project に**コピー**して動かす。元の `kaguya_er` と sopran の `working/` は変更しない。データは複製せず、Store を読み取り参照する。
3. `rerun`、`diff`、`stale`、`clean`、`--slurm`、`sync`。
4. runops-hub と paperops の対応。
5. ハーネスの更新機構、HarnessOps 連携、`hub auto`。

## 14. 未決の点

- `manifest.toml` と `results.json` を git に入れる範囲（全 run か、引用された run だけか）。
- イベント・標本の定義を `provider = "run"` の入力で足りるとするか、専用の単位を置くか。
- sopran 側に必要な API（dataset ID と variant ID から場所と fingerprint を引く安定した入口）の形。
