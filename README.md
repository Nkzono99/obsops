# obsops

obsops は、衛星観測データの解析研究を AI エージェントと進めるためのプロジェクトハーネスです。
解析を `obso run` で実行するだけで、読んだデータ・設定・コード・出力・目的が記録に残り、
入力を差し替えたときに古くなった結果が分かります。

シミュレーション用の [runops](https://github.com/Nkzono99/runops)、論文用の [paperops](https://github.com/Nkzono99/paperops) と並べて、
[runops-hub](https://github.com/Nkzono99/runops-hub) から扱うことを想定しています。設計と仕様は [SPEC.md](SPEC.md) にあります。

> 開発初期（v0）です。CLI と記録の形式は変わることがあります。

## はじめる

obsops は、解析スクリプトを動かす Python（sopran などが入った venv）に入れます。スクリプトが `import obsops` するためです。
どこからでも `obso` を使いたい場合は、`uv tool` でも入れておきます。

```sh
/path/to/analysis-venv/bin/python -m pip install git+https://github.com/Nkzono99/obsops
uv tool install git+https://github.com/Nkzono99/obsops   # 任意: どこからでも obso を使う
```

計算機ごとの既定値は、ユーザー設定に一度だけ書きます。Windows は `%APPDATA%\obsops\config.toml`、それ以外は `~/.config/obsops/config.toml` です。

```toml
[python]
executable = "/path/to/analysis-venv/bin/python"   # 解析スクリプトを動かす Python

[sopran]
data_root = "/path/to/sopran_data"                  # provider = "sopran" の Store
```

```sh
obso init my-analysis
cd my-analysis
obso data pin fits provider=sopran dataset=experimental.kaguya.er.finite_bin_fits variant=bb-default-kyoto
obso doctor
```

project 固有の値は `.obsops/local.toml` に書きます。同じキーはユーザー設定より優先します。

## 解析を書いて実行する

```python
# analysis/gain/gain.py
import obsops

emin = obsops.param("emin", 60.0, unit="eV")
fits = obsops.data("fits")                 # obsops.toml の別名から Store の場所を引き、読んだことを記録する
quick = obsops.scope() == "quick"

# ... 解析 ...
table.to_csv(obsops.out("summary.csv"))
obsops.result("slope", slope, unit="nT/eV")
```

```sh
obso run analysis/gain/gain.py --scope quick --why "emin を上げても傾きが保たれるか（部分集合）"
obso run analysis/gain/gain.py --why "emin を上げても傾きが保たれるか"
obso rerun R20261203-0002 --set emin=70
obso diff R20261203-0002 R20261203-0003
obso run analysis/gain/gain.py --slurm --why "..."    # Slurm に投入し、obso sync で状態を反映
```

各 run は `results/<topic>/<run_id>/` に `manifest.toml`（入力の fingerprint、パラメータ、コードの版、出力の hash、目的）、
`out/`（出力と `results.json`）、`log/` を持ちます。git に入るのは `manifest.toml` と `results.json` だけです。

## 主なコマンド

| コマンド | 働き |
|---|---|
| `obso run` / `obso rerun` | 実行して記録する / 条件を変えて再実行する |
| `obso list` / `obso show` / `obso diff` | 一覧 / 詳細 / 2 つの run の差 |
| `obso data` / `obso stale` | 入力の別名の一覧と切り替え / 入力が変わって古くなった run |
| `obso note` / `obso keep` / `obso clean` | 注記 / 残す印 / 引用されていない古い run の片付け |
| `obso sync` | Slurm の状態を反映する |
| `obso context` / `obso doctor` | エージェント向けの要約 / 検査 |

## 開発

```sh
uv sync
uv run pytest
uv run ruff check src tests
uv run mypy
```

## 変更と fork

作者の研究基盤として開発しているため、Pull Request は受け付けていません。変えたいところがあれば fork して、自由に直して使ってください（Apache-2.0）。不具合の報告は issue で受け付けます。

## ライセンス

[Apache-2.0](LICENSE)
