# obsops 仕様

obsops は、衛星観測データの解析研究を AI エージェントと進めるためのプロジェクトハーネスです。
「どの解析が、どのデータを、どの設定で読み、何を出し、何が分かったか」を、実行するだけで残る記録にします。

この文書は v0 の仕様です。段階 1〜3（§13）は実装済みで、未決の点は末尾にまとめます。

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
2. **中身が変わりうる入力は名前で引く。** 人が名前を付けて作り直す可能性のあるデータ（fit の variant、文脈表など）は、別名から Store 経由で解決し、fingerprint を manifest に残す。解析ライブラリの通常の API で読む元データと自動 cache は、ライブラリの版の記録で再現できるものとして扱う（§7）。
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

- run ID は `R{YYYYMMDD}-{NNNN}`。project 内で一意で、削除した run の ID も再利用しない（`.obsops/ids/` に予約の印を残す）。
- topic 名は小文字の英数字とハイフン。`analysis/` 直下でこの形に合わない directory（`_lib/` など）は topic として扱わない。
- 置き場所の名前は `results/` とする。「run」は 1 回の実行を指す語として CLI と ID に使い、directory は中身（解析の結果）で名付ける。解析ライブラリ側の全期間 fit run（Store の variant）や、runops project の `runs/`（シミュレーション）と区別するため。
- 条件違いの比較は、別の run を作って `obso diff` で比べる。パラメータの直積展開（survey）は持たない。

## 4. ディレクトリ構成

```text
<project>/
  obsops.toml              # project の設定と入力の別名
  AGENTS.md  CLAUDE.md     # エージェント向け規則（<!-- obsops:begin/end --> の範囲を obsops が管理）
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
      log/                 # stdout.log, stderr.log, Slurm の job.sh と job ログ
    _scratch/<topic>/      # obso run を通さない素の実行の出力（上書き）
  notes/                   # 日付付きのメモ、レポート
  .obsops/
    local.toml             # 計算機ごとの設定
    ids/                   # 発行済み run ID の印
    fingerprints.json      # provider = "file" の hash の cache（サイズと mtime が同じなら再計算しない）
```

git に入れるのは、設定、スクリプト、README、LOG、notes、`results/**/manifest.toml`、`results/**/out/results.json` です。
それ以外の `results/` の中身と `.obsops/` の計算機固有のファイルは、`obso init` が書く `.gitignore` の管理ブロックで外します。

## 5. 設定

### `obsops.toml`

```toml
[project]
name = "kaguya-er"
description = "KAGUYA 電子反射計による月面磁場強度の解析"
track_packages = ["sopran", "numpy", "polars"]   # 実行時に版を記録するパッケージ

# 入力の別名。スクリプトは obsops.data("fits") で引く。
[data.fits]
provider = "sopran"
dataset = "experimental.kaguya.er.finite_bin_fits"
variant = "bb-emin70-free-dout-kyoto"
# layer = "models"   # 省略時は sopran が全 layer から探す

# 別の run の出力も入力にできる（標本の定義など）。
[data.dayside_sample]
provider = "run"
run = "R20261203-0004"
file = "sample.csv"

# Store を通らないファイルや directory。場所は .obsops/local.toml の [roots] で解決する。
[data.svm]
provider = "file"
root = "external"
path = "tsunakawa2015/svm3d.nc"

[clean]
extra_paths = ["../papers/kaguya_er"]   # run ID の引用を探す追加の場所
```

別名の指す先を書き換える操作（`obso data pin`）が「採用する入力の切り替え」です。切り替えると、古い入力で作った run が `obso stale` に現れます。

### provider

| provider | 解決 | fingerprint |
|---|---|---|
| `sopran` | `sopran.core.store.Store` の dataset ID・variant ID（任意で layer） | `catalog.parquet`、`dataset.json`、`run.json` のうち最初にあるものの sha256（例: `catalog.parquet:sha256:…`） |
| `run` | project 内の run の `out/<file>` | ファイルの sha256 |
| `file` | `[roots]` の root（省略時は project root）と相対パス | ファイルは sha256、directory は中身の相対パスとサイズの一覧の sha256 |

provider は差し替え可能な境界です。obsops の中核は sopran を import せず、`sopran` provider を使うときだけ読み込みます。
CLI が別名を解決するとき（`doctor`、`data`、`stale`）も、解析ライブラリを使う provider は解析用 Python で解決します。CLI が別の Python で動いているときは、`python -m obsops._resolve` を子プロセスとしてまとめて呼びます。これで CLI もスクリプトと同じライブラリの版と Store を見ます。

### `.obsops/local.toml`（計算機ごと、git に入れない）

```toml
[python]
executable = "/work/<group>/<user>/env/analysis/bin/python"   # 解析スクリプトを動かす Python

[sopran]
data_root = "/work/<group>/<user>/sopran_data"   # 省略時は sopran の設定に従う

[roots]
external = "/work/<group>/<user>/external"

[slurm]
options = ["-p", "<partition>", "--rsc", "p=1:t=8:c=8:m=32G", "-t", "4:00:00"]
setup = ["source /work/<group>/<user>/env/analysis/bin/activate"]
python = "python"          # job の中で使う Python（省略時は [python] と同じ）
# sbatch / sacct / squeue のコマンド名も変えられる
```

- 同じ形式のユーザー設定に、その計算機のすべての project に共通の値を書ける。場所は `OBSOPS_CONFIG`、なければ Windows で `%APPDATA%\obsops\config.toml`、それ以外で `$XDG_CONFIG_HOME/obsops/config.toml`（既定 `~/.config/obsops/config.toml`）。表ごとにキー単位で合わせ、同じキーは `.obsops/local.toml` が優先する。
- 解析用 Python は、`.obsops/local.toml` の `[python] executable`、project の `.venv`、ユーザー設定の `[python] executable`、CLI 自身の Python の順に選ぶ。
- 解析用 Python には obsops が入っている必要がある（スクリプトが `import obsops` する）。解析ライブラリの venv へ直接 `pip install` するのを標準とする（追加されるのは obsops と tomlkit だけ）。`obso doctor` が確かめる。
- `[sopran] data_root` は provider の解決に使い、スクリプトにも `SOPRAN_DATA_ROOT` として渡す（環境変数が既にあればそちらを優先）。
- 絶対パスとキュー名はこのファイルだけに置く。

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
warnings = ["--set nope はスクリプトで使われませんでした"]   # 無ければ省略

[command]
script = "analysis/drivers/gain.py"
argv = []
[command.set]                   # --set で渡した値（rerun が引き継ぐ）
emin = 70

[params]                        # スクリプトが obsops.param() で読んだ値（既定値を含む）
emin = 70.0
bins = 12
[param_units]
emin = "eV"

[code]
script_sha256 = "…"
git_commit = "…"
git_dirty = true                # results/・notes/・LOG.md 以外の変更、または analysis/ の未追跡ファイル
diff_sha256 = "…"               # dirty のときだけ
untracked = ["analysis/drivers/helper.py"]
script_tracked = true
python = "3.12.4"
python_executable = "…"
[code.packages]                 # obsops と track_packages
obsops = "0.1.0"
sopran = "0.9.1"

[[inputs]]                      # スクリプトが実際に obsops.data() で引いたもの
alias = "fits"
provider = "sopran"
dataset = "experimental.kaguya.er.finite_bin_fits"
variant = "bb-emin70-free-dout-kyoto"
fingerprint = "catalog.parquet:sha256:…"

[[outputs]]
kind = "file"
path = "out/summary.csv"
sha256 = "…"

[[outputs]]
kind = "store"                  # 重い出力は参照だけ（obsops.store_output()）
provider = "sopran"
dataset = "experimental.kaguya.er.window_context"
variant = "…"

[job]
backend = "slurm"               # local | slurm
sbatch = ["sbatch", "-J", "obso-R20261203-0007", "…"]
[[job.attempts]]
job_id = "1234567"
submitted_at = "…"
host = "…"
pid = 12345
started_at = "…"
finished_at = "…"
exit_code = 0
slurm_state = "TIMEOUT"         # obso sync が反映したときだけ

[[notes]]
at = "…"
by = "user"
text = "…"
```

- `why` は必須。
- `job.attempts[].finished_at` と `notes[].at` は runops と同じ名前にする（hub が同じキーで読む）。
- manifest は obsops だけが書く。`note` と `keep` 以外で既存の run を書き換えない。

### scope

`quick` は部分集合での確認、`full` は対象全体です。スクリプトは `obsops.scope()` を見て読む範囲を絞ります。
`--scope quick` なのにスクリプトが `obsops.scope()` を呼ばなかった場合は、全体で実行された可能性として `warnings` に残します。
board、`README.md` の結論、論文へ渡す数値は `full` の run から取ります。

## 7. スクリプトから使う API

```python
import obsops

emin = obsops.param("emin", 60.0, unit="eV")      # --set emin=70 で上書き（既定値の型に合わせる）
fits = obsops.data("fits")                         # DataRef。os.fspath() でパスとして使える
quick = obsops.scope() == "quick"

table.to_csv(obsops.out("summary.csv"))            # out/ 内の Path
fig.savefig(obsops.out("gain.png"))
obsops.result("slope", 0.31, unit="nT/eV")         # out/results.json
obsops.result("n_windows", 18234)
obsops.store_output("experimental.kaguya.er.window_context", variant="…")   # Store に書いた出力の参照
obsops.run_id()                                    # 記録中の run ID（素の実行では None）
```

- `obso run` の下では run の directory に書き、`session.json` 経由で runner に入力とパラメータを渡す。終了後に runner が manifest へ移す。
- `python analysis/<topic>/x.py` と直接実行した場合は `results/_scratch/<topic>/` に書き、manifest は作らない。書きかけの確認に使う。
- `--set` の値は JSON として読める形なら JSON、それ以外は文字列として渡り、`param()` が既定値の型に合わせる。合わなければエラーにする。
- 入力の読み方は 2 通りに分ける。
  - 人が名前を付けて作り直す可能性のあるデータは `obsops.data()` で読む。fingerprint が残り、作り直されたら `obso stale` に出る。
  - 解析ライブラリの通常の API（sopran の `spn.kaguya` など）で読むのは、公開元の元データと、ライブラリが設定と入力の内容から ID を作る自動 cache だけにする。中身が変われば ID も変わるので、ライブラリの版（`[code.packages]`）とスクリプトの記録で再現できる。
  - `obso run` と `obso doctor` は、スクリプトと同じ directory のモジュールの文字列リテラル（コメントと docstring は除く）から、絶対パスと Store の `variants/` へのパスを探して警告する。run の `warnings` に残るが、実行は止めない。
- `results.json` は `{ "<key>": { "value": …, "unit": "…" } }` の形。NaN と無限大は `{"value": null, "nonfinite": "nan"}` として欠損と区別する。numpy の値は Python の値に直す。

## 8. CLI

配布名とコマンドは `obsops`、短縮形は `obso`。スクリプトへの引数は `--` の後に書きます。

| コマンド | 働き |
|---|---|
| `obso init [PATH] [--name N] [--description D] [--no-git]` | project を作る |
| `obso run SCRIPT --why TEXT [--set k=v]… [--scope quick\|full] [--topic T] [--slurm [--slurm-opt OPT]…] [-- ARGS]` | 実行して記録する。終了コードはスクリプトのもの |
| `obso rerun RUN [--why TEXT] [--set k=v]… [--scope S] [--slurm …]` | 同じスクリプトを、いまの別名とコードで再実行する。元の `--set` を引き継いで上書きし、`parent` を記録する |
| `obso list [--topic T] [--status S]… [--scope S] [--json [--brief]]` | run の一覧 |
| `obso show RUN [--json]` | manifest、results、出力の要約 |
| `obso diff RUN_A RUN_B [--json]` | run 情報、スクリプト、params、入力、コード、results、出力ファイルの差 |
| `obso stale [--cited] [--json]` | 古くなった run の一覧（下記） |
| `obso data [list] [--json]` / `obso data pin ALIAS k=v …` | 別名と解決結果の一覧 / 別名を作る・指す先を変える（`k=` で消す。コメントは保つ） |
| `obso note RUN TEXT [--by NAME]` | run に note を足す |
| `obso keep RUN [--unset]` | 残す印 |
| `obso clean [--older-than DAYS] [--yes] [--scratch]` | 引用されていない古い run を一覧し、`--yes` で削除する（既定 30 日） |
| `obso sync [--json]` | Slurm の状態を manifest に反映する |
| `obso context [--json]` | エージェント向けの現状要約（`status_counts`、topic、別名、実行中、最近の run） |
| `obso doctor` | 設定、解析用 Python の obsops、別名の解決、manifest の整合、`.gitignore` を検査する |

### stale

完了した run を次の 3 つに分けて示します。

- **入力が変わった**: 別名が消えた、別名の定義（provider・dataset・variant・path など）が変わった、同じ定義のまま内容の fingerprint が変わった、`provider = "run"` の入力元が stale である。
- **確かめられない**: この計算機で別名を解決できない（別の計算機の Store にある入力など）。stale とは数えない。
- **コードが変わった**: 記録後にスクリプトの sha256 が変わった、またはスクリプトが無くなった。

### 引用と掃除

次のどれかに当たる run を「引用されている」とみなし、`obso clean` の対象から外します。

- `README.md`、`LOG.md`、`analysis/**`、`notes/**`、`[clean] extra_paths` の文書（`.md` `.tex` `.txt` `.toml` `.py` `.bib` `.csv` `.json`）に run ID が現れる。
- `obsops.toml` の `provider = "run"` の別名が指す。他の run の入力になっている。
- `keep = true`。

`obso clean` は、それ以外で終了状態にあり、指定日数より古い run を対象にします。

## 9. 重い処理と Slurm

`obso run … --slurm` は run を作って `log/job.sh` を書き、sbatch に渡します。

- job.sh は project root へ移動し、`[slurm] setup` を実行してから `python -m obsops.job results/<topic>/<run_id>` を起動する。
- sbatch には `-J obso-<run_id> -D <root> -o log/slurm-%j.out -e log/slurm-%j.err`、`[slurm] options`、`--slurm-opt` を渡す。job ID は `Submitted batch job N` または `--parsable` 形式の出力から読む。
- job は開始時のコードを `[code]` に記録し直す（投入から開始までにコードが変わることがあるため）。SIGTERM（scancel、時間切れ）を受けたら `cancelled` として manifest を閉じる。
- `obso sync` は sacct（無ければ squeue）で状態を引き、Slurm が終了したのに manifest が閉じていない run だけを `failed` か `cancelled` にする（`slurm_state` と `warnings` に理由を残す）。実行中の run の manifest は書き換えない。

全期間 fit のように出力が Store の variant になる処理も同じ経路で起動し、`obsops.store_output()` で参照を残します。
入力と設定の固定、日別の進捗、再開条件は解析ライブラリ側の記録（sopran の `run.json` など）が正本です。obsops はそれを上書きしません。
できた variant を解析で使うときは、`obso data pin` で別名に結び付けます。

## 10. hub・paperops との契約

obsops project は次を満たします。

- root に `obsops.toml` がある。
- run は `manifest.toml` を持つ directory で、ID は `R\d{8}-\d{4}`。
- `obso list --brief --json` は run ごとに、`runo list --brief` と同じ意味のキーとして `id`、`status`、`run_dir`、`label`（why）、`case`（topic）、`job_id`、`elapsed`（Slurm と同じ `[D-]HH:MM:SS`）、`parent_run` を返す。秒は `elapsed_seconds`。
- hub は `--all` / `--scratch` を obsops project には渡さない（`obso list` は全 run を出し、scratch run は無い）。
- `obso context --json` は `status_counts` を含む。
- `LOG.md` は `## YYYY-MM-DD` 見出しで追記する。
- `analysis/README.md` の `<!-- board -->` ブロックは runops project と同じ書式で、`対象 run` に run ID を書く。図のパスは `analysis/` からの相対パス。
- 論文側は `results/<topic>/<run_id>/out/` のファイルと `results.json` を読む。

runops-hub は `obsops.toml` のある directory を member として扱い、`./hub list`・`context`・`sync`・`doctor` で `obso` を呼びます（`update` は runops project だけ）。
`./hub attach NAME PATH --desc ...` で加え、`./hub new NAME obsops --desc ...` で作ります。hub auto は runops project だけが対象です。

## 11. エージェント向けハーネス

`obso init` は `AGENTS.md`（Claude Code 向けに `@AGENTS.md` だけの `CLAUDE.md`）を生成します。
`<!-- obsops:begin -->` から `<!-- obsops:end -->` までを obsops が管理し、project 固有の規則はその外に書きます。v0 の規則は次のとおりです。

- 結論や図に使う解析は `obso run` で実行し、`--why` に目的を書く。
- 人が名前を付けて作り直す可能性のあるデータは `obsops.data()` で引く。ライブラリの API で読むのは元データと自動 cache だけにし、絶対パスや `variants/` へのパスを書かない。
- まず `--scope quick` で確かめ、結論と数値は `full` の run から取る。
- 条件を変えるときは `obso rerun` で新しい run を作り、`obso diff` で比べる。
- 分かったことは topic の `README.md` に run ID と一緒に書き、経緯は `LOG.md` に追記する。
- 実行中の run のスクリプトや入力を差し替えない。

生成物の更新（lock とハッシュによる上書き判定）と HarnessOps 連携は段階 5 で入れます。

## 12. パッケージ

- 配布名 `obsops`、Apache-2.0、Python 3.11 以上。
- 実行時の依存は `tomlkit`（manifest と `obsops.toml` をコメントを保って書くため）だけ。スクリプト側の API は標準ライブラリだけで動く。
- sopran は `sopran` provider を使うときだけ import する。
- runops には依存しない。共通部分の切り出しは、2 つの実装が並んでから判断する。

## 13. 段階

1. **最小実装（済）**: `init`、`run`（local）、`list`、`show`、`note`、`data`、`context`、`doctor`、Python API、`sopran`・`run`・`file` provider。
2. **試金石（済）**: sopran の `working/er-solar-wind-paper/scripts/rm_regimes.py` を別 project にコピーし、入出力だけを obsops に移した。
   全期間の run は 10/22 の出力の中央値・件数・点推定を再現し、`obso diff` が元スクリプト由来のブートストラップ区間の揺れを示した。
   kaguya_er の `scripts/` は京大にしかないデータを読むため、京大側での試行は残っている。
3. **比較と掃除（済）**: `rerun`、`diff`、`stale`、`clean`、`keep`、`--slurm`、`sync`。Slurm は偽の sbatch・sacct でテストしたのみで、実機では未確認。
4. runops-hub と paperops の対応。
5. ハーネスの更新機構、HarnessOps 連携、`hub auto`。

## 14. 未決の点

- topic をまたいで共有するコード（`analysis/_lib/` など）の置き場所と import の仕方。いまは topic 内に置くか、スクリプト側で `sys.path` を足す。
- 解析ライブラリの API で読んだ入力は記録しない（§7 の方針）。次のどちらかが起きたら、ライブラリ側が `OBSOPS_RUN_DIR` を見て、読んだ dataset・variant を run に報告する仕組みを作る。
  - 人が名前を付けた product を、エージェントがライブラリの API 経由で読むことが多くなった。
  - 古い入力に基づく結論が `obso stale` をすり抜けた。
- イベント・標本の定義を `provider = "run"` の入力で足りるとするか、専用の単位を置くか。
- sopran 側に置く API の形（dataset ID と variant ID から場所と fingerprint を引く安定した入口）。いまは `Store.dataset()` と `Store.dataset_path()` を使う。
- hub の `runo list --all` / `--scratch` に当たるオプションを obsops に置くか、hub 側で呼び分けるか。
