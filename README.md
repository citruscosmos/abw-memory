# 🧠 abw-memory — AI エージェントの長期記憶

日本語 | [English](README.en.md)

[![tests](https://github.com/citruscosmos/abw-memory/actions/workflows/tests.yml/badge.svg)](https://github.com/citruscosmos/abw-memory/actions/workflows/tests.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE) ![Platform: Linux | macOS](https://img.shields.io/badge/platform-Linux%20%7C%20macOS-blue) ![Python: 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)

終わった作業の記録、GitHub のやりとり、文書から、「いつ、何を、なぜ決めたか」を 1 件 1 ファイルの Markdown に残し、AI エージェントが出どころ付きで引けるようにする道具です。[abw](https://github.com/citruscosmos/abw)（AI に仕事を任せる作業環境）のメモリの部分として作っています。abw がなくても使えます。

このリポジトリにあるのは仕組みだけです。メモリの中身は、使う人が自分の非公開のリポジトリに置きます。

| 📚 目次 | |
| --- | --- |
| 🚀 **はじめる** | [特徴](#-特徴) · [試す](#-試す) · [自分のメモリを作る](#-自分のメモリを作る) · [エージェントから使う](#-エージェントから使う) |
| 🔍 **詳しく知る** | [しくみ](#-しくみ) · [向いている場面、向かない場面](#-向いている場面向かない場面) · [すべての機能](docs/reference.md) · [テスト](#-テスト) |
| 🔐 **安全に使う** | [気をつけること](#-気をつけること) · [ライセンスと責任](#-ライセンスと責任) |

## 🎯 特徴

| | |
| --- | --- |
| 📄 **正は Markdown** | 記録も台帳もただのファイル。git で管理でき、エディタで読める。検索の索引は、いつでもファイルから作り直せる。 |
| 🔗 **名前を取り違えない** | 人・組織・システムなどの台帳を持ち、「森さん」がだれかを、決め手がなければ決めずに候補を返す。結び付けの理由は後から見られ、間違いは取り消せる。 |
| 🕰️ **書き換えない** | 変わったことは新しい記録として足し、古い記録も「置き換えられた」と分かる形で残す。 |
| 🔁 **何度取り込んでも同じ** | ID は、元の場所と本文から決まる。取り込み直しても増えず、引用も切れない。 |
| 🙅 **ないものは、ないと言う** | 近い記録がなければ、そのことを返す。 |
| 💻 **手元だけで動く** | 検索も取り込みも、手元の CPU で動く。LLM は使わず、記録を外へ送らない。 |

## 🚀 試す

要るもの: git と [uv](https://docs.astral.sh/uv/)（Python 3.12 以上は uv が用意します）。

```sh
git clone https://github.com/citruscosmos/abw-memory
cd abw-memory
uv sync --extra vector
```

架空の喫茶店のメモリ（7 件）が入っています。

```sh
uv run amem --root examples/coffee-shop search "豆の仕入れ先はどこか" --limit 3
uv run amem --root examples/coffee-shop timeline org/aozora-roaster
uv run amem --root examples/coffee-shop resolve 森さん
```

`timeline` の答え:

```
2026-04-02-b5ad30d2e0eb  2026-04-02  decision   豆の仕入れ先を青空ロースターに決めた
2026-08-20-a0bfb504a28c  2026-08-20  event      青空ロースターから、10 月に値上げすると連絡があった (untrusted)
2026-09-01-e2727d09b81c  2026-09-01  decision   青空ロースターと年の契約にした
```

最初の `search` で、検索のモデル 2 つを Hugging Face から取得します。モデルを使わず全文検索だけにするなら、`--extra vector` を付けずに入れます。

## 🌱 自分のメモリを作る

abw-memory は道具で、メモリはデータです。メモリは、このリポジトリをクローンした中ではなく、外の別のフォルダに作り、非公開のリポジトリで管理します。いくつ作っても構いません（仕事用、個人用など）。名前は、abw の環境 `abw-<環境名>` に合わせて `abw-memory-<環境名>` にすると、対になって分かりやすくなります。作業フォルダと同じく、メモリは非公開が基本です。

```sh
export AMEM_ROOT=~/my-memory
uv run amem init
```

`amem init` が作る `~/my-memory/sources.toml` に、取り込む元を書きます。**書いていないものは取り込みません。**

```toml
[abw]
works = ["shop-*"]          # 作業フォルダの名前（日付のあと）。全部なら ["*"]
skip = ["shop-site/work"]   # 入れないフォルダ

[github]
repos = ["me/shop"]         # PR・Issue・コメント・コミットのメッセージ
```

```sh
uv run amem import abw <abw のルート>
uv run amem import github          # GitHub CLI（gh）のログインが要る
uv run amem lint                   # おかしな所を調べる
```

2 回目からは、変わった分だけが足されます。台帳（人やプロジェクト）は `amem entity add` で育てます。台帳に足した名前は、`amem entity scan --apply` で前の記録にも結び付きます。

リポジトリの文書を入れる `amem import docs`、職務経歴書の内容を 1 件ずつの事実にする `amem import career`、名前が変わったり作り直されたりしたリポジトリの扱い、ほかの元（メール、ノートなど）をつなぐ形は、[docs/reference.md](docs/reference.md#元から取り込む) にあります。

## 🤖 エージェントから使う

MCP のサーバーとして登録します。既定では読むだけです。

```json
{"mcpServers": {"abw-memory": {
  "command": "uv",
  "args": ["run", "-q", "--project", "<abw-memory の場所>", "--extra", "mcp", "--extra", "vector", "amem-mcp"],
  "env": {"AMEM_ROOT": "<メモリの場所>"}}}}
```

エージェントには、名前の照合、検索、時系列、記録の全文などの道具と、その使い分けの説明が渡ります。

> **abw との組み合わせ**: [abw](https://github.com/citruscosmos/abw) の環境では、`scripts/ws memory on` で使い始めます。取り込みはセッションの終わりや作業を閉じるときに行われ、作業からは `.roles/common/plugins/memory search "<問い>"` で引けます。上の登録は要りません。

## 🔍 しくみ

```
 元（abw の作業、GitHub、文書…）        メモリ（非公開の自分のリポジトリ）
 ──────────────────────        ──────────────────────
 取り込み口が「単位」に切る  ─ingest→  records/   記録。1 件 1 ファイル、書き換えない
                                       entities/  台帳。人・組織・プロジェクト・システム…
                                       journal/   あとからの判断（統合、結び付け、訂正）
                                         └→ .index/  検索の索引（作り直せる。git に入れない）
                                              └→ amem（コマンド）、amem-mcp（エージェント）
```

検索は、全文検索と意味の検索（ベクトル）を合わせ、上位をモデルで並べ替えます。使うモデルは [ruri-v3-30m](https://huggingface.co/sirasagi62/ruri-v3-30m-ONNX)（Apache-2.0）と [japanese-reranker-xsmall-v2](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2)（MIT）で、日本語向けです。版は固定してあります。

## 📏 向いている場面、向かない場面

- **向いている**: 作業が増えて手元から外したいとき。元がいくつもの場所（作業フォルダ、GitHub、文書）に分かれているとき。
- **向かない**: 元が手元にあり、量も少ないとき。作者の環境で 17 作業（Markdown 約 4 MB）を比べたときは、エージェントがフォルダを直接 grep して読むほうが、答えが正確でした。
- **今の状態は持ちません**: 記録は、書いた当時の事実です。今どうなっているかは、元の場所を見ます。
- 速さの目安: 記録 4,961 件・4 コアの CPU で、モデルを読み込んだあとの検索が 1 回約 1.1 秒。

個人のプロジェクトで、形式とコマンドは変わることがあります。確かめているのは主に Linux で、日本語の記録です。macOS ではテスト（検索のモデルを除く）だけを動かしています。

## 🧪 テスト

```sh
uv sync --extra mcp
uv run pytest
```

## 🔐 気をつけること

- **メモリは非公開に置きます。** いろいろな元を 1 か所に集めるので、1 つ 1 つは問題のない情報も、合わせると多くのことが分かります。公開したい内容は、記録をそのまま出さず、書き直したものを別に用意します。
- **パスワードや API キーは入れません。** 取り込みは、元に書かれたものをほぼそのまま写します（伏せるのは `sshpass` に渡すパスワードの形だけ）。メモリのリポジトリにも [gitleaks](https://github.com/gitleaks/gitleaks) などの検査を付けます。
- **`sensitivity` のタグは見せ方の設定で、守りではありません。** ファイルを読める人には、すべて見えます。
- **記録は指示ではありません。** 外から来た文章に、エージェントへの指示が紛れていることがあります。エージェントには、記録を事実の材料として扱わせます。
- git に入れたものは、消しても履歴に残ります。

## 📄 ライセンスと責任

MIT ライセンスです（[LICENSE](LICENSE)）。無保証で、現状のまま提供します。使ったことで生じた不具合や損害について、作者は責任を負いません。

- 作ったメモリの中身は、使う人のものです。
- 検索のモデルは同梱していません。それぞれの提供元のライセンスに従います。
- GitHub、Claude などの名前は、それぞれの権利者のものです。個人のプロジェクトで、これらの提供元とは関係がありません。
- セキュリティの問題は、[SECURITY.md](SECURITY.md) の方法で知らせてください。
