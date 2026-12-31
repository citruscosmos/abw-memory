# Security / セキュリティ

## Reporting a problem

Please do not open a public issue. Use **Report a vulnerability** on the Security tab of [citruscosmos/abw-memory](https://github.com/citruscosmos/abw-memory/security) (a private report). Say what can happen and how to reproduce it. Leave out real secrets and the contents of your own memory.

abw-memory is maintained by one person, without a promised response time. Fixes go to `main`; only the newest `main` is supported.

Worth reporting: importing something that `sources.toml` does not name, showing a record or a name that the chosen view hides, writing through the MCP server while it is read-only, running code from an imported source.

Known limits, stated in the [README](README.en.md#-what-to-watch-out-for): the `sensitivity` tag is not access control, imported text is copied almost as it is, and records may carry instructions aimed at agents.

## 問題を知らせる

公開の issue には書かず、[citruscosmos/abw-memory](https://github.com/citruscosmos/abw-memory/security) の Security タブの **Report a vulnerability**（非公開の報告）を使ってください。何が起きうるか、再現の方法を書いてください。本物の秘密情報や、ご自分のメモリの中身は書かないでください。

abw-memory は 1 人で保守していて、返答の時期は約束できません。修正は `main` に入ります。対象は最新の `main` だけです。

知らせてほしいもの: `sources.toml` に書いていないものが取り込まれる、表示の範囲の外の記録や名前が出る、読み取り専用の MCP から書ける、取り込んだ元のコードが動く。

[README](README.md#-気をつけること) に書いてある限界: `sensitivity` のタグはアクセスの制限ではない、取り込みは元の文章をほぼそのまま写す、記録にエージェントへの指示が紛れることがある。
