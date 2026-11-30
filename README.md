<p align="center">
  <img src="icon.svg" alt="brainkit icon" width="128">
</p>

# brainkit

A portable second brain for a project and its AI agents: a cited markdown wiki
in Git, built from research and project context, that keeps your outputs up to
date.

[![CI](https://github.com/Paldom/brainkit/actions/workflows/ci.yml/badge.svg)](https://github.com/Paldom/brainkit/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)

brainkit turns research runs, meetings, threads and documents into one wiki that
your agents and your team both read. Every note says where it came from, every
write passes a gate, and every search hit cites its source. Scheduled jobs keep
the wiki current, and the wiki keeps your targets current: a repository's docs,
a status note, an article. No database, no service, no runtime dependencies.

Status: alpha (v0.5.0). Interfaces may move; your data stays plain markdown.

## How it fits together

```mermaid
flowchart LR
    R["researchkit runs"] -->|ingest| RAW
    C["meetings, chat, mail,<br/>documents, tickets"] -->|"capture · pull"| RAW
    L["other projects<br/>and folders"] -->|links| RAW
    RAW["<b>raw/</b><br/>originals, verbatim"] -->|"normalize · compile"| WIKI["<b>brain/</b><br/>cited markdown wiki"]
    WIKI -->|"search · context · MCP"| A["you and your agents"]
    WIKI -->|"update: plan or apply"| T["<b>targets</b><br/>repo docs, reports, articles"]
    classDef here stroke:#f97316,stroke-width:3px;
    class WIKI here
```

Part of a family: [researchkit](https://github.com/Paldom/researchkit) digs,
brainkit remembers, and [skillskit](https://github.com/Paldom/skillskit)
packages a one-shot skill instead.

| Use it as        | You get                                                                                      | Start at                                            |
| ---------------- | -------------------------------------------------------------------------------------------- | --------------------------------------------------- |
| A research brain | Many [researchkit](https://github.com/Paldom/researchkit) runs in one searchable, cited wiki | [Quick start](#quick-start)                         |
| A project brain  | The above, plus project context, agent sessions, sync between machines                       | [Run a project workspace](#run-a-project-workspace) |
| A working brain  | Targets kept current from the brain, by plan or by pull request                              | [Keep targets up to date](#keep-targets-up-to-date) |

## Quick start

```bash
uv tool install brainkit     # or: pipx install brainkit / pip install brainkit
```

[researchkit](https://github.com/Paldom/researchkit) feeds the brain. It is a
separate tool and not on PyPI yet, so clone it alongside:

```bash
# 1. research a topic and archive its sources (see researchkit's README for providers)
git clone https://github.com/Paldom/researchkit
uv run --directory researchkit researchkit "your topic" --materials

# 2. ingest the run into a brain
brainkit --brain brain ingest "$PWD/researchkit/projects/<run>"

# 3. ask it
brainkit --brain brain context "your question"
```

Expected result: ranked hits, each with its level, its citation and the path
from the map down to it.

```text
[topic 34.8] Self-hosting in practice… (research run: 20260828_221435_…/sub_04_…)
    Practitioners are increasingly rallying around "own your memory, rent…
    note: brain/notes/topics/self-hosting-in-practice--20260828-221435-…md
[source 25.0] Rent the Intelligence. Own the Memory. <https://nowledge-labs.ai/blog/…>
    ...the matching snippet from the note body...
    note: brain/notes/sources/1a2b3c4d-some-source-title.md
```

## Run a project workspace

A workspace is one project's folder: the brain, the originals it was built from,
the agent sessions the work was done in, and a profile (`brainkit.toml`).

```bash
brainkit init ~/brains/acme
cd ~/brains/acme
brainkit capture kickoff.vtt --channel meeting --occurred 2026-11-04
brainkit ingest ~/git/researchkit/projects/<run>      # many runs, one brain
brainkit context "what did we promise about SSO"
```

- **Three layers.** `raw/` keeps originals verbatim; each becomes a citable
  `record` or `source` note without a model; agents compile those into pages
  that name what they were derived from.
- **Agents propose, you apply.** `pull`, `compile` and `dream` run the agent CLI
  you are logged into. It writes a proposal; brainkit checks it and files it.
  Review is manual by default.
- **Sessions follow you.** Claude Code sessions are saved as they grow.
  `brainkit session resume` continues one on another machine.
- **Machines stay in sync.** One machine writes the brain; the others push what
  they captured and pull the rest over ssh. No daemon, no merge.
  `brainkit doctor` says what a machine is missing.
- **Jobs run by themselves.** `brainkit jobs install` adds one OS timer;
  schedules live in the profile.
- **Git is optional.** When on, it carries the compiled pages, never the raw
  material.

Guide: [docs/workspace.md](docs/workspace.md).

## Link other projects as context

Context that lives elsewhere stays there: another repository being built
alongside this one, a shared docs folder.

```toml
[links.researchkit]
url = "git@github.com:acme/researchkit.git"   # or: path = "~/git/researchkit"
include = ["*.md", "docs/**"]
```

```bash
brainkit links            # each link, who follows it, how much is in the brain
brainkit links scan       # follow now; a job does it every 15 minutes
```

- **Followed, not copied.** One machine reads the link and files what changed as
  citable records; a removed file is hidden. Credentials, keys and symbolic
  links are never taken.
- **Syncs through the brain.** Give a continuously built project as a `url` and
  the always-on machine follows the remote. A folder that exists on one machine
  is followed there (`on = "laptop"`) and reaches the others as records.

Guide:
[Linked context](docs/workspace.md#linked-context-other-projects-and-folders).

## Keep targets up to date

A target is something the project produces from what it knows.

```toml
# brainkit.toml
[targets.docs]
kind = "repository documentation"
repo = "api"                 # or: path = "out/article.md"
paths = ["docs/**"]
audience = "client"          # public | client | internal | restricted
update = "plan"              # or "apply"
```

```bash
brainkit targets                   # each target, and how far behind it is
brainkit update docs               # plan or make its update
brainkit proposals apply <job>     # carry out a plan you approve
```

|               | `plan`                             | `apply`                                                     |
| ------------- | ---------------------------------- | ----------------------------------------------------------- |
| An agent      | writes what should change, and why | edits a working copy of the target                          |
| A repository  | untouched                          | one commit on `brainkit/<target>`, one rolling pull request |
| A file/folder | untouched                          | updated in place, with before-images                        |

- **The audience is a ceiling.** The agent reads only notes that audience may
  see, and a change that quotes a more sensitive note is not delivered. You can
  read under the same ceiling: `--max-sensitivity client`.
- **Changes are made as the machine's user.** brainkit makes the commit as the
  user of the machine the job runs on: that machine's `[identity]`, else its Git
  identity. It adds no co-author or "generated with" line.
- **Private brain, public target.** The brain is pushed only to a repository
  that is confirmed private. A public target must be written for
  `audience = "public"`, and may live inside the workspace as a repository of
  its own. `brainkit targets <name> --check` checks your own copy before you
  push it.
- **Updates are checked first.** Only files inside `paths`, no agent or CI
  configuration, no credentials, and your own `check` command if you set one.
  Your edits since the last update are kept.

Guide: [Targets](docs/workspace.md#targets-what-the-brain-is-for).

## Research and refresh on a schedule

```toml
[research]
topics = ["How are competitors pricing ledger APIs?"]   # re-run every 7 days

[refresh]
mode = "plan"                # "apply": file proposals and update targets unattended
```

```bash
brainkit research add "What changed in Postgres 17 logical replication?"
brainkit research run        # what is due: researchkit runs, ingested into this brain
brainkit refresh             # the daily round: pull, links, normalize, compile, research, update
brainkit brief               # what is waiting for you, and how each target stands
```

Research runs in the mode that fits (`fast`, `deep` or `single`), within a
budget you set. Guide: [Research](docs/workspace.md#research-on-a-schedule) ·
[The daily round](docs/workspace.md#the-daily-round).

## Use it from your agent

```bash
brainkit pointer --write AGENTS.md     # tell coding agents the brain exists
brainkit mcp                           # serve it read-only to any MCP client
```

- **Skill.** `.claude/skills/brainkit` (also found by Codex and other
  Agent-Skills agents): consult the brain first, read the lowest note that
  supports a claim, cite its source.
- **Claude Code plugin.** Adds the skill, a session-start pointer (set
  `BRAINKIT_HOOKS=1`) and the hooks that save sessions into a workspace.
- **Measured.** On 20 fixed questions, Claude and Codex consulted the brain and
  answered correctly 20/20 times
  ([details](docs/concepts.md#do-agents-actually-use-it)).

## Commands

| Area      | Commands                                                                                                                     |
| --------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Brain     | `ingest` `ingest-notes` `search` `context` `read` `verify` `list` `lint` `rebuild` `eval` `vectors` `mcp` `export` `pointer` |
| Workspace | `init` `capture` `links` `normalize` `tombstone` `session` `sync` `jobs` `doctor` `config` `workspaces`                      |
| Agents    | `pull` `compile` `dream` `proposals`                                                                                         |
| Outputs   | `targets` `update` `research` `refresh` `brief`                                                                              |

Read commands take `--json`. Full reference:
[docs/commands.md](docs/commands.md).

## Why it is built this way

- **Plain files are the source of truth.** Clone, diff, review, grep or delete
  them. Every index is a projection you can rebuild.
- **Nothing anonymous becomes knowledge.** Notes enter through a gate that
  requires provenance, refuses large shrinks and keeps history append-only.
- **Hits carry labels, not claims.** `derived`, `superseded`, `social`,
  injection-shaped text and credentials are flagged on the result.
- **Retrieval is a ladder.** Files, then BM25 with a level prior, then opt-in
  embeddings, then the link graph. Each step was measured before it shipped.
- **brainkit makes no model calls.** Your agent CLI does the writing; brainkit
  plans, guards, checks and delivers.

More: [docs/concepts.md](docs/concepts.md) · [design records](docs/design/).

## Limits

- Search is lexical by default. Paraphrase recall is the weak spot; `--vectors`
  and `--also` help, at a cost to exact lookup.
- Checks are mechanical. A proposal that reverses a claim while keeping every
  number passes, and a target update is checked for form, not truth. Review is
  the default for that reason.
- The leak check catches quotations, not paraphrase. Review what goes public.
- Without `--max-sensitivity`, search and MCP return everything in the brain.
- Session capture and resume are Claude Code only. Pull requests need `gh`, and
  so does asking whether a GitHub repository is private.
- A linked project is as fresh as its follower's last scan.
- Ingested web content is untrusted: a citation is provenance, not truth.

Full list: [docs/concepts.md](docs/concepts.md#limits) ·
[workspace limits](docs/workspace.md#limits).

## Documentation

- [Workspace guide](docs/workspace.md): capture, sessions, sync, jobs, targets,
  research, configuration
- [Command reference](docs/commands.md)
- [How brainkit works](docs/concepts.md): the bundle, the write gate, the
  retrieval ladder, the evidence
- Design records: [workspaces](docs/design/001-workspace.md),
  [targets](docs/design/002-targets.md),
  [links and privacy](docs/design/003-links-and-privacy.md)
- [Ranking decisions](docs/eval/decisions/) · [changelog](CHANGELOG.md)

## Development

```bash
uv sync
uv run pre-commit install
uv run ruff check . && uv run ruff format --check . && uv run mypy src tests && uv run pytest --cov -q
```

Quality gate: ruff, mypy `--strict`, pytest with at least 90% branch coverage.

## License

MIT. See [LICENSE](LICENSE).
