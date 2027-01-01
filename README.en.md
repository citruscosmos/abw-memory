# 🧠 abw-memory — long-term memory for AI agents

[日本語](README.md) | English

[![tests](https://github.com/citruscosmos/abw-memory/actions/workflows/tests.yml/badge.svg)](https://github.com/citruscosmos/abw-memory/actions/workflows/tests.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE) ![Platform: Linux | macOS](https://img.shields.io/badge/platform-Linux%20%7C%20macOS-blue) ![Python: 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)

From the records of finished work, the exchanges on GitHub and documents, abw-memory keeps "what was decided, when and why" as Markdown, one file per record, and lets AI agents look it up together with where it came from. It is made as the memory part of [abw](https://github.com/citruscosmos/abw) (a workspace for handing work to AI) and works without abw too.

This repository holds the mechanism only. The memory itself lives in a private repository of the person using it.

> 🌐 **Language**: the search models, the instructions given to agents over MCP, the sentence that introduces each record from GitHub, and [docs/reference.md](docs/reference.md) are in Japanese or made for it. The commands and their help are in English. For records in another language, set other models (`AMEM_EMBED_MODEL`, `AMEM_RERANK_MODEL`); this has not been tried.

| 📚 Contents | |
| --- | --- |
| 🚀 **Start** | [What it does](#-what-it-does) · [Try it](#-try-it) · [Make your own memory](#-make-your-own-memory) · [Use it from an agent](#-use-it-from-an-agent) |
| 🔍 **Look closer** | [How it works](#-how-it-works) · [When it fits and when it does not](#-when-it-fits-and-when-it-does-not) · [Every feature (Japanese)](docs/reference.md) · [Tests](#-tests) |
| 🔐 **Use it safely** | [What to watch out for](#-what-to-watch-out-for) · [License and responsibility](#-license-and-responsibility) |

## 🎯 What it does

| | |
| --- | --- |
| 📄 **Markdown is the source of truth** | Records and the ledger are plain files: kept in git, readable in any editor. The search index can be rebuilt from them at any time. |
| 🔗 **Names are not mixed up** | A ledger holds people, organizations, systems and so on. When nothing settles who "Mori" is, it returns candidates instead of deciding. Why a record is tied to an entity can be looked up, and a wrong tie taken back. |
| 🕰️ **Nothing is rewritten** | A change is added as a new record; the old one stays, marked as superseded. |
| 🔁 **Importing again changes nothing** | Ids come from the place of the original and its text, so importing again adds no copies and breaks no citation. |
| 🙅 **It says when there is nothing** | If no record is close to the question, it tells you so. |
| 💻 **It runs on your machine** | Search and import run on your own CPU. No LLM is used and no record is sent out. |

## 🚀 Try it

You need git and [uv](https://docs.astral.sh/uv/) (uv provides Python 3.12 or newer).

```sh
git clone https://github.com/citruscosmos/abw-memory
cd abw-memory
uv sync --extra vector
```

A memory of an imaginary coffee shop (7 records, in Japanese) is included.

```sh
uv run amem --root examples/coffee-shop search "豆の仕入れ先はどこか" --limit 3   # where do the beans come from?
uv run amem --root examples/coffee-shop timeline org/aozora-roaster
uv run amem --root examples/coffee-shop resolve 森さん
```

What `timeline` answers (chose the roaster; the roaster announced a higher price; signed a yearly contract):

```
2026-04-02-b5ad30d2e0eb  2026-04-02  decision   豆の仕入れ先を青空ロースターに決めた
2026-08-20-a0bfb504a28c  2026-08-20  event      青空ロースターから、10 月に値上げすると連絡があった (untrusted)
2026-09-01-e2727d09b81c  2026-09-01  decision   青空ロースターと年の契約にした
```

The first `search` fetches two search models from Hugging Face. To use full-text search only, install without `--extra vector`.

## 🌱 Make your own memory

abw-memory is the tool; a memory is data. Make the memory in a folder of its own, not inside the clone of this repository, and keep it in a private repository. You can have several (work, private life). For an abw environment `abw-<environment>`, the name `abw-memory-<environment>` makes the pair easy to see. Like the work folders, a memory is private by default.

```sh
export AMEM_ROOT=~/my-memory
uv run amem init
```

Name the sources in `~/my-memory/sources.toml`, which `amem init` made. **What is not named there is not brought in.**

```toml
[abw]
works = ["shop-*"]          # names of work folders, without the date; ["*"] for all
skip = ["shop-site/work"]   # folders to leave out

[github]
repos = ["me/shop"]         # pull requests, issues, comments, commit messages
```

```sh
uv run amem import abw <root of your abw environment>
uv run amem import github          # needs the GitHub CLI (gh), signed in
uv run amem lint                   # look for what is wrong
```

From the second time on, only what changed is added. Grow the ledger (people, projects) with `amem entity add`; `amem entity scan --apply` ties a new name to earlier records as well.

Documents of a repository (`amem import docs`), a career history as one record for each project, achievement, skill and certification (`amem import career`), repositories that were renamed or made anew, and connecting other sources (mail, notes) are described in [docs/reference.md](docs/reference.md#元から取り込む) (Japanese).

## 🤖 Use it from an agent

Register it as an MCP server. By default it only reads.

```json
{"mcpServers": {"abw-memory": {
  "command": "uv",
  "args": ["run", "-q", "--project", "<where abw-memory is>", "--extra", "mcp", "--extra", "vector", "amem-mcp"],
  "env": {"AMEM_ROOT": "<where the memory is>"}}}}
```

The agent gets tools for resolving names, searching, timelines and whole records, with instructions on which to use when.

> **With abw**: in an environment of [abw](https://github.com/citruscosmos/abw), `scripts/ws memory on` starts using a memory. Records are brought in at the end of a session and when a work is closed, and a work looks them up with `.roles/common/plugins/memory search "<question>"`. The registration above is not needed.

## 🔍 How it works

```
 Sources (abw works, GitHub, documents…)    The memory (your own private repository)
 ───────────────────────────────    ──────────────────────────────
 an adapter cuts them into units  ─ingest→  records/   one file each, never rewritten
                                            entities/  the ledger: people, organizations, projects, systems…
                                            journal/   later judgements (merges, ties, corrections)
                                              └→ .index/  search index (can be rebuilt; not in git)
                                                   └→ amem (command), amem-mcp (agents)
```

Search joins full-text search and search by meaning (vectors), and a model reorders the best results. The models are [ruri-v3-30m](https://huggingface.co/sirasagi62/ruri-v3-30m-ONNX) (Apache-2.0) and [japanese-reranker-xsmall-v2](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2) (MIT), both for Japanese, pinned to a fixed version.

## 📏 When it fits and when it does not

- **It fits** when works pile up and you want to take them off your machine, or when the originals are spread over several places (work folders, GitHub, documents).
- **It does not fit** when the originals are at hand and few. Compared on the author's environment with 17 works (about 4 MB of Markdown), an agent that searched and read the folders directly gave more accurate answers.
- **It does not hold the present state.** A record is a fact of the time it was written. For how things stand now, look at the original place.
- Speed, as a guide: with 4,961 records on a 4-core CPU, a search takes about 1.1 seconds once the models are loaded.

This is a personal project; formats and commands may change. It is checked mainly on Linux and with records in Japanese. On macOS only the tests (without the search models) are run.

## 🧪 Tests

```sh
uv sync --extra mcp
uv run pytest
```

## 🔐 What to watch out for

- **Keep the memory private.** It brings many sources together, so pieces that are harmless one by one can tell a lot in combination. For anything you want to publish, do not release the records as they are: rewrite it and keep it separately.
- **Leave out passwords and API keys.** Import copies what the originals say almost as it is (only passwords handed to `sshpass` are masked). Put a check such as [gitleaks](https://github.com/gitleaks/gitleaks) on the repository of the memory as well.
- **The `sensitivity` tag sets what is shown; it does not protect.** Whoever can read the files sees everything.
- **A record is not an instruction.** Text from outside may carry instructions aimed at agents. Have agents treat records as material about facts.
- What went into git stays in its history after it is deleted.

## 📄 License and responsibility

MIT License ([LICENSE](LICENSE)). Provided as is, without warranty of any kind. The author is not liable for any malfunction or damage arising from its use.

- The contents of a memory you make are yours.
- The search models are not included; they come under the licenses of their providers.
- GitHub, Claude and other names belong to their owners. This is a personal project, not affiliated with any of them.
- Report security problems as [SECURITY.md](SECURITY.md) says.
