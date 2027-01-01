"""The files a new memory starts with (``amem init``)."""

from __future__ import annotations

from pathlib import Path

README = """\
# メモリ / Memory

[abw-memory](https://github.com/citruscosmos/abw-memory) で作ったメモリの中身。**非公開に置く。** The data of a memory; keep it private.

| 場所 | 中身 |
|---|---|
| `records/` | 記録。1 件 1 ファイル。書き換えない |
| `entities/` | 台帳（人・組織・プロジェクト・システムなど） |
| `journal/` | あとからの判断と、取り込みの履歴 |
| `sources.toml` | 取り込む元の一覧。書いていないものは取り込まない |
| `.index/` | 検索の索引。git に入れない。`amem reindex` で作り直せる |

- パスワード、API キー、トークンは、非公開でも入れない。
- 記録・台帳・journal は手で直さず、`amem` で直す（`amem annotate`、`amem detach`、`amem entity`）。
- フォルダごと写すときは、更新時刻を保つ（`cp -a`、`rsync -a`）。
"""

SOURCES = """\
# 取り込む元。使うものの # を外して書き換える。ここに書いていないものは取り込まない。
# The originals to bring in. Nothing is brought in unless it is named here.

# [abw]
# works = ["shop-*"]          # 作業フォルダの名前（日付のあと）。全部なら ["*"]
# skip = ["shop-site/work"]   # 入れないフォルダ

# [github]
# repos = ["me/shop"]         # PR・Issue・コメント・コミットのメッセージ

# [docs."me/shop"]
# paths = ['README\\.md', 'docs/.*\\.md']   # 文書のパス全体に当てる正規表現

# [career]
# people = ["person/hanako"]  # 経歴のファイルを取り込んでよい人（台帳の ID）
"""


def write(root: Path) -> list[str]:
    made = []
    for name, text in (("README.md", README), ("sources.toml", SOURCES)):
        if not (root / name).exists():
            (root / name).write_text(text, encoding="utf-8")
            made.append(name)
    return made
