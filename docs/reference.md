# abw-memory の機能

はじめかたと注意は [README](../README.md) にある。ここは、すべての機能の説明。コマンドの引数は `amem <コマンド> --help` で出る（英語）。

## 使い方

```sh
uv sync
uv run amem --root ./memory init
uv run amem --root ./memory entity add system "lab-devvm" --alias devvm --short "作業用 VM" --description "作業用の VM"
uv run amem --root ./memory resolve devvm
uv run amem --root ./memory add --type fact --summary "lab-devvm には Docker がない" --subject devvm --scope abw --origin agent_observed
uv run amem --root ./memory search Docker
uv run amem --root ./memory lint
```

`--root` の代わりに、環境変数 `AMEM_ROOT` でも指定できる。質問文をそのまま検索に入れてもよい（語をすべて含む記録がなければ、2 文字ずつに切った断片のどれかを含む記録を並べる）。全コマンドに `--json` を付けられる（`amem --json search ...` のように、コマンドの前に置く）。

## 記録の ID

- ふつうに書いた記録: `YYYY-MM-DD-xxxxxxxxxxxx`（書いた日と、ランダムな 16 進 12 桁）。別々に書いたメモリをまとめても重ならない長さ。
- 鍵（`key`）のある記録: `YYYY-MM-DD-xxxxxxxxxxxx`。日付は出来事の日（分からなければ `0000-00-00`）、後ろは鍵と本文（空白をまとめたもの。`by_topics` の単位では `topics` も）のハッシュの 12 桁。同じ鍵と本文からは、いつ取り込んでも同じ ID になるので、メモリを作り直してもまとめのページなどからの引用が切れない。
- ID が同じで鍵が違う（ハッシュの偶然の一致）ときは、書かずに `id_collision` の誤りを返す（取り込みでは黙って飛ばさず、誤りとして数える）。
- 鍵は、その記録が元のどこから来たかを表す（`owner/repo/pull/12`、メールの Message-ID、ファイルの節）。同じ鍵で本文が変わった記録を足すと、新しい記録が古い記録を置き換える（古い記録は消えない）。`amem add --key ...`。
- `source`（元へのたどり方）は、ファイルなら `<パス>#L<行>`、それ以外は URI（`https://...`、`mailto:...`、`file:...`）で書く。取り込んだときの場所なので、元のファイルが直されたり、フォルダが手元からなくなったりすると、たどれなくなる。
- `pin`（記録の文があった、動かない場所）は、`repo`（`github.com/me/shop` の形）、`commit`、`path`（リポジトリの中のパス）、`line`（HTML など、行が分からないファイルにはない）。`amem import abw` と `amem import docs` が付ける。
  - 付けるのは、ほかの機器からもたどれるときだけ: リモート `origin` があり、HEAD から届く push 済みのコミットに、今と同じ内容のファイルがある。未コミットの変更があるファイル、push していない内容、git やリモートのない元には付けない（`source` だけで、今までどおり取り込む）。push 済みかは、手元のクローンが知っている範囲（`refs/remotes/origin`）で見て、通信はしない。
  - サブモジュールの中のファイルには、そのサブモジュールのリポジトリとコミットが付く。
  - リモートの URL のユーザー名やトークンは残さない。
  - 鍵と ID には入らない。コミットが進んでも、記録は増えず、付いている `pin` も変わらない。
  - 読み方: `git clone https://<repo>`、`git show <commit>:<path>`。GitHub なら `https://<repo>/blob/<commit>/<path>#L<line>`（`--full` はこの形で出す）。
  - 前からある記録（`pin` のなかった版で入れたもの、push の前に入れたもの）には、`--pin-existing` を付けて取り込むと付く。元に今も同じ文があり、上の条件を満たす記録だけで、コミットは取り込んだ当時のものではなく、その文があると今確かめたもの。記録のファイルは書き換えず、`journal/annotations.jsonl` に残す（1 件 1 行）。先に `--dry-run` で件数が分かる。
  - この項目を知らない前の版は、`pin` のある記録のファイルを誤りとして読み飛ばす。同じメモリを使う機器は、取り込む前にすべて新しくする。

## 元から取り込む

### 用意してある取り込み口

取り込む元は、メモリのいちばん上の `sources.toml` に書く。書いていないものは取り込まない。綴りの違う項目は誤りにする（黙って範囲が変わらないように）。どれも LLM は使わない。どれにも `--dry-run`（足すものの数だけ）と `--emit <ファイル>`（単位を書き出すだけ）がある。

| コマンド | 入れるもの | 入れないもの |
|---|---|---|
| `amem import abw <ルート>` | 作業の `AGENTS.md`、`.ai/decisions.md`、`.ai/log/`、`input/`・`work/`・`output/` の文書（.md・.html・.txt）、環境の `knowledge/` | 会話記録、`repos/`、`work/tmp/`、リンク、`status.md`（作業を手元から外すときだけ `--status`）。`--folder <フォルダ名>` で 1 つの作業だけ（`works` にない作業なら何も入れない。`knowledge/` は除く） |
| `amem import github [<owner/repo>…]` | PR、Issue、コメント、レビュー、既定のブランチのコミットのメッセージ | コードの中身、bot のコメント、PR とほぼ同じ文のコミット |
| `amem import docs <owner/repo> <手元のクローン>` | `paths` に書いた文書 | `refs/` の下、リンク、参考文献だけの節 |
| `amem import career <ファイル>` | 1 人の経歴（案件、実績、スキル、資格、個人の開発物）を書いた TOML（[下](#経歴)） | 会社名・顧客名の実名 |

```toml
[abw]
namespace = "me/abw-main"              # だれの作業か。なければ abw のルートの git の origin
works = ["shop-*", "home-network"]     # 作業フォルダの名前（日付のあと）。* が使える
skip = ["home-network/work"]           # 入れないフォルダ

[github]
repos = ["me/shop", "me/shop-old"]

[github.keys]                          # 名前が変わったリポジトリ、同じ名前で作り直したリポジトリ
"me/shop-old" = "me/shop"              # 改名: 記録にある前の名前のまま扱う
"me/shop" = "me/shop@2026-05"          # 作り直し: 前のリポジトリの記録と分ける

[docs."me/shop"]
paths = ['README\.md', 'docs/.*\.md']  # パス全体に当てる正規表現
canonical = "me/shop-new"              # 写しのリポジトリのとき、正とするほうにある内容は入れない
moved_paths = 'docs/[\w./-]*'          # 写しのあいだで違ってよい、本文の中のパス

[career]
people = ["person/sato-hanako"]        # 経歴を取り込んでよい人（台帳の ID）
```

- **同じ名前でリポジトリを作り直したときは、先に `[github.keys]` を書く。** 書かないと、新しい PR #1 が前のリポジトリの PR #1 を置き換える。ここに書いたリポジトリは、下の自動の結び付けをしない（どちらの PR のことか決められないため）。
- 文書は見出しの節で切り、600 字（`--limit`）までまとめる。`decisions.md` は箇条 1 つを 1 件にする。
- 文書の日付は、塊の先頭か見出しの日付 → ファイル名かフロントマターの日付 → 最後に変えたコミットの日（「その日にこう書いてあった」という意味で、制定日などではない）。
- GitHub の主体は、台帳の識別子 `github-repo:<owner>/<repo>`、書いた人は `github:<login>` で決まる（`amem entity identify`）。取り込んだあと、ほかの記録の「PR #n」を、その PR の記録に結び付ける。リポジトリ名が並んで書いてあるか、主体がそのリポジトリのエンティティのときだけ。

### 経歴

職務経歴書やスキルシートの内容を、案件・実績・スキル・資格・個人の開発物の 1 件ずつの記録にする。Word や PDF は読まない。[ひな形](../examples/career/template.toml) に書き直してから取り込む（[見本](../examples/career/sample.toml) は架空の人のもの）。

```sh
uv run amem entity add person "佐藤 花子" --id person/sato-hanako   # その人が台帳になければ
# sources.toml の [career] people に "person/sato-hanako" を書く
uv run amem import career career.toml --dry-run    # 足す・置き換える項目と、気をつけることを出す
uv run amem import career career.toml
```

**書き方**

- 要るのは `person` と、項目ごとの `slug` と `name`（実績は `slug` と `text`）だけ。ほかは省ける。空の文字列は、書いていないのと同じ。ひな形のうち使わない `[[…]]` のかたまりは消す。値は、数や年月も引用符で囲む。項目の名前の一覧はひな形にある。知らない名前は誤りになる。
- `slug` は、その人の同じ種類の中（実績は案件の中）で重ならない、変えない名前。
- 年月は `"2024-04"`（`"2024"`、`"2024-04-01"` も可）。続いているものは `end` を書かずに `ongoing = true`。どちらもなければ「終わりは不明」と書かれる。
- スキルの `level` には物差しが要る（その項目の `scale` か、全体の `skill_scale`）。

**記録の形**

- 本文の 1 行目に名前と期間が入る（「案件: 屋内の配送ロボット（2023-04〜現在）」）。実績の記録には、案件の名前と期間も入る。「現在」は、取り込んだ時点（`recorded_at`）のこと。
- 日付（`occurred_at`）は**始まった月**。案件が終わっても時系列の位置が動かず、進行中のものにも付けられるため。終わりは `occurred_until` と本文にある。実績は、`date` があればその月、なければ案件の始まり。資格は取得した月。ID の頭の日付は、日まで書いたときだけ入り、年月だけなら `0000-00-00` になる。
- 時系列と `--since` は始まりの月で見るので、ある時期に続いていた案件を探すときは、それより前から見る。
- 主体はその人。スキルや道具は台帳に足さない。台帳にすでにある名前が文にあれば結び付く。

**直したとき**

- 文を直した項目だけが、新しい記録に置き換わる。並べ替えでは何も変わらない。案件の名前か期間を変えると、それを含む実績の記録も置き換わる。
- `topics` だけの変更も反映される。前の内容に戻したときは、前の記録がもう一度今の記録になる（件数の `restored`）。
- ファイルから消した項目は、メモリでは**そのまま残り**、付けた印も残る。取り込むたびに `not in the file any more` と知らせ、印があれば `STILL MARKED` と出す（経歴書から省いただけで、事実は変わらないことが多いため）。誤りだったときや、付けた印ごと取り下げたいときは、項目を残して `withdrawn = true` にする。「取り下げ」と `slug` だけの記録に置き換わり、ふつうの検索に元の文は出なくなる。案件に付けると、その実績も取り下げる。`slug` を変えたときも、前の `slug` の項目を `withdrawn = true` で残す。
- 置き換えた記録も取り下げた記録も、ファイルと git の履歴には残る。

**外に出してよいかの印と、実名**

- 経歴のファイルには実名が入るので、非公開の場所に置く。
- 公開の印は、自動では付かない。`topics` に自分で書く。印はその項目の記録だけに付く（案件に付けても実績には付かない）。
- **項目の一部だけを外に出すとき**は、`public_text` に外へ出す文を、`public_topics` にその印を書く。その文だけの記録が別にでき（鍵の終わりが `/public`）、印はそちらだけに付く。元の記録には、規模や道具を含む全部が印なしで残る。同じ印を `topics` にも書くと、全部が外に出るので誤りになる。
- `public_text` を消すと、外向けの記録は取り下げになる。`withdrawn = true` にした項目も同じ。外向けの文は、元の項目を直しても変わらないので、自分で直す。
- 会社名・顧客名の実名は `company_real`・`client_real` に書く。記録には入らず、`company`・`client` の外向けの呼び方だけが入る。取り込むときに、実名が書いてある場所を知らせる（実名そのものは出さない）。
- 実名がほかの項目（文、`slug`、`topics`）に入っていたら、何も取り込まずに止まる。見つけるのは `*_real` に書いた名前（「株式会社」「Inc.」などを除いた形も）と、`real_aliases` に書いた別の書き方（略称、英語の表記など）だけ。止まったときの `real_aliases[2]` や `projects[1]` は、1 から数えて何番目かを表す。
- 住所・生年月日・電話・メール・最寄り駅・単価の項目はない。文の中に書いたものは見つけないので、書かない。

### ほかの元をつなぐ（ingest）

メール、ノートのフォルダなど、ほかの元も取り込める。元ごとの取り込み口（アダプター）は、元を「単位」（1 行 1 つの JSON）にするところまでを受け持つ。単位を記録にするのは共通の `amem ingest` が行う。

```sh
my-adapter | uv run amem ingest - --source my-mail --cursor 2026-12-17T10:00:00Z
uv run amem imports --source my-mail   # 前回どこまで入れたか（cursor）
```

- 単位の項目: `key`（元の中での一意な名前）か `group`（ファイルの節のように、それ自身の名前がない部分の置き場所）、`body`、`summary`（なければ本文の頭）、`type`、`occurred_at`、`scope`、`source`、`pin`、`topics`、`entities`、`mentions`、`subject`、`sensitivity`、`related`（ほかの単位の `ref`）など。詳しくは `src/abw_memory/ingest.py` の先頭。
- `--namespace`（または `AMEM_NAMESPACE`）: 誰の元か（例: `acme/abw-main`）。すべての鍵と group の頭に付く。同じ元を別の機械で取り込めば同じ ID、別の持ち主の元は、ファイル名と本文が同じでも別の記録になる。人ごとのメモリを会社のメモリにまとめるときに要る。
- 何度流してもよい。すでにある単位（同じ鍵と本文）は足さない（`unchanged`）。
- `key` の単位は、本文が変わると、同じ鍵の古い記録を置き換える。前の本文に戻ると、前の記録がもう一度今の記録になる（`restored`）。古い書き出しを流し直すと、その内容に戻ることに注意する。
- `by_topics: true` を付けた `key` の単位は、`topics` だけが変わったときも置き換える（使い方を決める印を `topics` に書く元のため）。付けなければ、`topics` だけの変更は反映しない。
- `group` の単位は、同じ group の中で、消えた古い本文を、いちばん似た新しい本文（似ている度合い 0.6 以上）が置き換える。相手のない古い本文は、そのまま残す（元で消えてもメモリでは消さない）。group の単位は、1 回の実行でまとめて渡す。
- 実行ごとに `journal/imports.jsonl` に、元の名前、`cursor`（アダプターが次にどこから続けるか）、件数を残す。
- `--dry-run` で、足すものだけを出す。取り込みの間は似た記録の確かめと、記録ごとの索引の同期を省く（速さのため）。

元をまたいで結び付けるもの:

- 台帳の識別子: `amem entity identify person/x github:<login> email:<address>`、`amem entity identify project/y github-repo:<owner>/<repo>`。取り込み口は、元に書かれた識別子（GitHub のログイン名、メールアドレス）からエンティティを決める（`amem resolve <名前> --identifier github:<login>` の A 段）。ほかのエンティティが持つ識別子は付けられない（`identifier_taken`）。
- 記録どうしの参照: `amem annotate related <参照する記録> <参照される記録> [--undo] --reason …`。あとから付ける（記録のファイルは書き換えない。`journal/annotations.jsonl`）。たとえば、作業のログの「PR #18 をマージ」と、GitHub の PR #18 の記録。`amem show` は `related`（参照する先）と `referred_by`（参照してくる記録）を出す。記録に書いた `related` も `--undo` で外せる。

## ベクトル検索

`uv sync --extra vector` で入れると、検索は「全文検索 + 本文のベクトルの融合（RRF）→ 上位 20 件をリランカーで並べ替え」になる（torch は使わず onnxruntime で動かす）。入れていないとき、または `AMEM_VECTOR=off` のときは全文検索だけ。

- 埋め込み: `sirasagi62/ruri-v3-30m-ONNX`（`cl-nagoya/ruri-v3-30m` の ONNX 変換版。`AMEM_EMBED_MODEL`・`AMEM_EMBED_FILE` で替えられる）
- リランカー: `hotchpotch/japanese-reranker-xsmall-v2` の qint8（`AMEM_RERANK=off` で切る）
  - 融合した上位 20 件（`AMEM_RERANK_TOP`）を、1 件ずつ（`AMEM_RERANK_BATCH`）、最大 512 トークン（`AMEM_RERANK_MAX_TOKENS`）で読む。まとめて読むと短い記録も長い記録の長さに埋められ、遅くなる。記録 4,961 件・4 コアの CPU で、モデルを読み込んだままの検索は 1 回約 1.1 秒（10 件ずつのときは約 2.0 秒。質は同じ）。上位 15 件にすると約 1.0 秒だが、確かめの問いで 1 問落ちた
- 既定のモデルは版（コミット）を固定してある。モデルを替えるときは `AMEM_EMBED_REVISION`・`AMEM_RERANK_REVISION` で版を指定できる。
- モデルは初回に Hugging Face から取得する（`HF_HOME` の下）。ベクトルは `.index/vectors.db` に、本文のハッシュごとに持つ（索引を作り直しても計算し直さない）。
- `amem search --method hybrid|vector|fts` で方式を選べる。
- 結果にはリランカーの点数（`score`）が付く。いちばん良い点数が `AMEM_WEAK_SCORE`（既定 -4.0）より低いと「近い記録なし」（`match: none`、`close_match: false` と `note`）、そこから 2.0 以内なら「弱い一致」（`match: weak`）を返す。ベクトルと点数の材料には、本文の前に「作業 › 見出し」を付ける。結果は出すが、メモリにその話がない見込みが高い。既定の値は、評価の 40 問（答えのある問い）と、メモリにない話題の 12 問で決めた（2026-12-08、記録 818 件）。ない話題の 9 問を見分け、答えのある問いを 1 問だけ誤って「なし」とした。目安であって確かではない。

## 結び付けの理由と、取り消し

記録とエンティティの結び付きは、どれも次のどれかで作られ、どれも記録が残る。

| 作られ方 | 残る場所 | 取り消し |
|---|---|---|
| 書いた時点で記録に書かれた（`subject`・`entities`・`mentions`） | 記録のファイル | `amem detach <記録> <エンティティ>` |
| あとから人が結び付けた | `journal/links.jsonl` | `amem detach`（その記録だけ）、`amem mention unlink` |
| 範囲つきの名前（規則）が結び付けた | `journal/links.jsonl`（どの名前か付き） | その記録だけなら `amem detach`。名前そのものが違うなら `amem entity unalias <id> <名前> --scope <範囲>`（その名前が作った結び付きもまとめて外れる） |
| 台帳に足したエンティティの名前が本文にあった（`amem entity scan --apply`） | `journal/links.jsonl`（どの名前か付き。`rule:name`） | その記録だけなら `amem detach`。名前が違うなら `amem entity unalias` のあと、付いた結び付きを `amem ties --entity <id> --by rule:name` で見て `amem detach` |
| 統合した相手の記録だった | `journal/identity.jsonl` | 統合が違うなら `amem entity unmerge`。その記録だけなら `amem detach` |
| 上位の概念から下位をたどった（`--with-narrower`） | 台帳の `instance_of` / `broader` / `part_of` | 台帳の関係を直す |

- `amem explain <記録> [--entity <id>]` で、結び付きごとに理由と直し方を出す。`amem search ... --explain` は、語が記録の本文に当たったのか、結び付いたエンティティの名前に当たったのかも出す。
- `amem detach <記録> <エンティティ> [--to <別のエンティティ>]` は記録のファイルを書き換えず、決定を journal に残す。人が外した結び付きは、規則（`amem mention apply`・`amem entity scan`）がもう一度付けない。
- `amem entity scan [<id>] [--apply]` は、台帳の名前と強い別名（弱い呼び方は使わない）が本文にあるのに結び付いていない記録を探す。エンティティを足す前に書かれた記録に使う。`--apply` を付けないと一覧だけ。日本語を含む名前は部分一致、英字の名前は語の単位で一致（`note-tool` は `note-tool-system` に当たらない）。
- `amem ties [--entity <id>] [--text <呼び方>] [--by written|user|rule:scoped-name|merged|attached] [--scope]` で、結び付きを理由つきでまとめて一覧にする。エージェントに見直させるときは `amem --json ties ...` の結果を渡し、外すものを `amem detach ... --by agent:<名前>` で記録させる（誰が外したかが残る）。
- `amem mention rules` で、範囲つきの名前ごとに、付けた数と人が外した数を出す。外された数が多い名前は、範囲を狭めるか外す。

## あとから付ける主体と置き換え

記録のファイルは書き換えないので、書いたあとで分かった「何についての記録か」「どの記録を置き換えるか」は `journal/annotations.jsonl` に残し、索引で重ねる。

- `amem annotate subject <記録> <エンティティ>`（`--undo` で記録に書かれたものに戻す）
- `amem annotate supersedes <新しい記録> <古い記録>`（`--undo` で取り消す）。置き換えられた記録は消えず、検索では `--include-superseded` のときだけ出る。
- `amem annotate same <記録> <記録>`（`--undo` で取り消す）: 同じ事実の記録（写しや二重の記録）。検索では 1 件だけ出し、ほかは `same_as` に並べる。
- `amem annotate scope-subject <範囲またはパターン> <エンティティ>`（`--undo` で外す。引数なしで一覧）: その範囲の記録の主体を、まとめて決める（例: `'abw/shop-system-*'` → shop-system）。記録に書かれた主体と、記録ごとに付けた主体（`annotate subject`。エンティティなしで「主体なし」）が優先する。あとから足した記録にも効く。`amem explain` に規則として出て、記録ごとに `amem detach` で外せる。範囲の代わりに `'source:<ファイルのパターン>'` と書くと、取り込み元のファイルで決める（例: `'source:*knowledge/acmebooks.md'` → acmebooks。範囲の規則より優先する）。
- `amem annotate date <記録> <YYYY-MM-DD>`（`--undo` で取り消す）: 日付なしで書かれた記録に、あとで分かった日付を付ける（取り込み元のファイル名の日付など）。記録に書かれた日付があれば、そちらが優先する。書かれた日付が誤っている（期限や発効日を出来事の日と取り違えたなど）ときは `--correct --reason <理由>` で置き換える（`--undo` で書かれた日付に戻る）。`amem lint` は、書いた時刻より後の日付を `date_after_written` として知らせる。

## 新しい順に見る

- `amem recent [--entity <id>] [--scope <範囲>] [--with-narrower] [--since <日付>] [--limit 20]`: 最新の記録から並べる。エンティティについて、範囲（作業）の中、または全体。
- `amem timeline <エンティティ> [--newest] [--limit N]`: エンティティについての記録を日付順（既定は古い順）。漏れなく集めたいとき（ある API の注意点をすべて、など）は、質問文の検索より `timeline --with-narrower` を使う。検索は並べ替えなので、短い事実を上位に出さないことがある。
- `search`・`recent`・`timeline` に `--full` を付けると、本文と元（`source`、あれば `pin`）も出す。`amem show <id> <id> ...` は複数をまとめて出す。
- 日付のない記録は、保存した時刻の位置に並ぶ（`recent` はその件数を出す）。
- 同じ日付の記録は、書いた時刻、次に元のファイルの行番号（`source` の `#L<行>`）の順に並ぶ。書いた時刻は既定で保存した時刻。取り込んだ記録には `amem annotate written <記録> <時刻>` で、元の行を書いた時刻（git でその行を足したコミットの時刻など）を付けられる。日付そのものは変わらない。

## 個人の内容（タグと表示の範囲）

記録と台帳のエンティティに `sensitivity`（`none` / `personal` / `restricted`）を付ける。表示の範囲（`--view` か `AMEM_VIEW`）で、見せるものを決める。

| 表示の範囲 | 出すもの |
|---|---|
| `work`（既定） | `none` だけ |
| `personal` | `none` と `personal` |
| `all` | すべて |

- 範囲の外の記録は、検索・時系列・言及の一覧に出ず、`show` と `explain` は断る。主体（`subject`）が範囲の外のエンティティである記録も出さない。
- 範囲の外のエンティティは、照合の候補に出ない。その名前と ID は、出力のどこにあっても `［非表示］` に置き換える（台帳に登録した名前だけ。登録していない呼び方は置き換えられないので、記録そのものにタグを付ける）。
- 範囲の外のエンティティと同じ名前で新しく登録しようとすると断る（重複を作らない）。
- 主体（`subject`）が個人のエンティティである記録は、タグを付け忘れても `personal` になる。主体でなく、関係するエンティティや言及として出てくるだけなら、記録のタグは変えず、名前を伏せる。
- 仕事で会う人は、エンティティにタグを付けない（`none`）。タグを付けるのは、家族など、その人に関する記録がすべて個人の内容になる相手だけ。
- タグは見せ方を決めるだけで、ファイルを消さない。git の履歴からの削除は別に考える。

## エージェントから使う（MCP）

`uv sync --extra mcp --extra vector` のあと、MCP のサーバーとして登録する（標準入出力）。

```json
{"mcpServers": {"abw-memory": {"command": "uv", "args": ["run", "-q", "--project", "<このリポジトリ>", "--extra", "mcp", "--extra", "vector", "amem-mcp"],
  "env": {"AMEM_ROOT": "<メモリのフォルダ>", "AMEM_AUTHOR": "<書き手の名前>"}}}}
```

- 道具（読み取りだけ）: `memory_resolve`、`memory_search`、`memory_timeline`、`memory_recent`、`memory_show`（複数）、`memory_explain`。`AMEM_MCP_WRITE=1` のときだけ `memory_add` も出す（abw では、メモリは作業の記録の取り込みで埋めるので、エージェントは書かない）。誤りは `{"error": ..., "message": ..., "hint": ...}` で返る。
- 一覧の答えは小さく保つ: 1 件は `id`・`type`・`date`・`text`・`subject`・`context`（書いた作業 › 見出し）・`source` などだけ。300 字を超える記録は要約だけで `long: true`（全文は `memory_show`）。`full: true` で全文と `pin`。
- `memory_timeline` は既定で 50 件ずつ。`total`（全件数）と `truncated` を返し、切ったときは `next_offset` で続きを取る。`type`・`since`・`until` で絞れる。
- `memory_search` は `match`（close / weak / none）と `fts_hits`（質問の語をすべて含む記録の数）を返す。
- 使い方の説明（今の状態は各作業の状態のファイル、経緯はメモリ。名前は先に resolve。漏れなく集めるのは timeline。`close_match: false` なら「記録なし」と答える。新しい記録が古い記録を変えることがあるので日付で判断する）は、サーバーの instructions として渡る（`src/abw_memory/mcp_server.py`）。
- モデルは最初の呼び出しで 1 回だけ読み込む。呼び出しごとにメモリを開き直すので、ほかの道具や取り込みで変わった記録・台帳・journal も拾う。表示の範囲（`AMEM_VIEW`）と伏せ字は CLI と同じ。
- 書き換えの道具（detach、annotate、entity の変更）は MCP に出していない（人が CLI で行う）。
- モデルは手元にあれば Hugging Face に問い合わせずに読む（初回だけ取得する）。
