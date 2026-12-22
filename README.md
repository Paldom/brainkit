<h1 align="center">
  <img src="icon.svg" alt="brainkit icon" width="112">
  <br>
  brainkit
</h1>

<h4 align="center">A memory for your project and its AI agents that can show where every answer came from.</h4>

<p align="center">
  <a href="#quick-start">Quick start</a> •
  <a href="#what-you-get">What you get</a> •
  <a href="#how-it-works">How it works</a> •
  <a href="#features">Features</a> •
  <a href="#from-research-to-a-public-skill">Research to skill</a> •
  <a href="#documentation">Docs</a>
</p>

<p align="center">
  <a href="https://github.com/Paldom/brainkit/actions/workflows/ci.yml"><img src="https://github.com/Paldom/brainkit/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License: MIT"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+"></a>
</p>

<p align="center">
  <img src="docs/assets/how-it-works.png" alt="Everything goes in once, every answer comes out with its source. Dropped files, agent sessions and research runs are captured as raw originals, compiled into a wiki of cited notes, and come out as cited answers, updated docs and reports, and public skills" width="100%">
</p>

brainkit is for developers and small teams who build a project with Claude Code,
Codex or another coding agent. Meeting notes, research and past agent sessions
go into one folder of markdown; your agent answers from it and cites the note.

## What you get

- 🧾 **Every answer names its source.** A hit prints its record or URL.
- 📥 **Nothing to operate.** Drop a file in a folder, or say "remember this".
- 🧭 **Nothing is out of reach.** Several phrasings, a map, a full sweep.
- 🔒 **Private stays private.** Public or private, a ceiling, a leak check.
- 🔄 **Docs that keep up.** Updated by a plan you approve or a pull request.
- 🖥️ **One writer, many mirrors.** One machine writes, so nothing is merged.
- 📦 **Yours, in plain files.** Markdown in Git: no database, no service.
- 🤖 **Works with your agents.** A Claude Code plugin, a pointer, an MCP server.

## Quick start

You need Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv tool install git+https://github.com/Paldom/brainkit
claude plugin marketplace add Paldom/brainkit && claude plugin install brainkit@brainkit   # Claude Code
```

Open your project in your agent and say **"Set up a brain for this project"**.
That is the whole setup. From then on you drop files into
`~/brains/<project>/drop/` and ask questions.

<details>
<summary><b>The same by hand, with the output</b></summary>

Run it inside your project's repository:

```bash
brainkit setup acme
cp kickoff.md ~/brains/acme/drop/        # filed by itself within minutes
brainkit search "single sign-on first release"
```

```text
[record 1.7] kickoff.md [2026-12-05] (record: drop:mac/kickoff.md)
    Kickoff, 4 November. We agreed to ship single sign-on in the first release.
    note: ~/brains/acme/brain/notes/records/drop-mac-kickoff-md-1681e4d8.md
```

Another agent than Claude Code: run `brainkit setup --pointer` in the
repository. With researchkit: steps 1 and 2 of
[From research to a public skill](#from-research-to-a-public-skill).

</details>

![A terminal session: brainkit setup creates a workspace, a meeting note is copied into its drop folder, a search returns the sentence with its source record, and the same search under a public ceiling returns no matches](docs/demo/demo.gif)

<sub>Illustrative session, compiled from
<a href="docs/demo/demo.json">docs/demo/demo.json</a>: nothing was executed,
every line is brainkit's real output, shortened.</sub>

## How it works

1. **Capture.** Dropped files, agent sessions and research runs are kept as is.
2. **File.** Each original becomes one note, by rule. No model writes pages.
3. **Ask.** A search hit prints its source; your agent cites the note.
4. **Publish.** Docs, reports and skills follow the brain by plan or pull
   request.

| Layer  | What it holds                                                                                        | Who writes it                                     |
| ------ | ---------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| Bronze | `raw/`: every original, never edited                                                                 | Capture, the drop folder, sessions, research runs |
| Silver | One note per original (records, sources) and research summaries: what `map`, search and `sweep` read | brainkit, from the originals                      |
| Gold   | Optional: only what you declared to be true, in your words. Most brains have none                    | Your command only (`capture --gold`, `gold <id>`) |

## What you say

| You say                                | What happens                                                                                            |
| -------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| "Set up a brain for this project"      | A workspace in `~/brains/<project>`, this repository linked to it, a `drop/` folder                     |
| _(you put files in `drop/`)_           | Within minutes each is a cited record: notes, transcripts, PDFs, export folders, research runs          |
| "Remember this" / "this page"          | Pasted text, a file, or a page the agent fetches is kept verbatim with its source                       |
| A question about the project           | The agent answers from the brain and cites the note                                                     |
| "Read everything we have on X"         | The agent sweeps every note in that scope in batches and reports how much it read                       |
| "Research X"                           | A researchkit run if it is installed; otherwise the agent searches the web and files every page it used |
| "Apply it"                             | A drafted target update waits for your word; the agent tells you how many are waiting                   |
| "That is private" / "make that public" | The note is relabelled; a private note can carry what may be used from it                               |
| "Make that gold"                       | The note is declared gold: shown at every session start and first among matching hits                   |
| "What am I in the middle of?"          | The open threads with their next step, what waits for you, what was finished lately                     |
| "Forget X"                             | Hidden from every reader at once (deleted only when you confirm)                                        |

## Features

| Feature                 | What you get                                                                                                | Read more                                                            |
| ----------------------- | ----------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| **Drop and watch**      | Copy a file in, or `watch add` a synced Drive or Dropbox folder: each file becomes a cited record           | [Workspace](docs/workspace.md#start-one)                             |
| **Cited search**        | Every hit carries its level, its score and its source                                                       | [Look inside a brain](docs/concepts.md#the-bundle-is-a-pyramid)      |
| **Context, map, sweep** | Several phrasings merged; every note on a map; a whole scope read in batches                                | [Finding](#finding)                                                  |
| **Public and private**  | Public unless a signal says otherwise; `--max-sensitivity public` is a ceiling; open questions wait for you | [Privacy](#privacy)                                                  |
| **Forget and label**    | "Forget X" hides at once; "make X public" relabels                                                          | [Workspace](docs/workspace.md#start-one)                             |
| **Gold and statements** | What you declared true ranks first; `statements` lists decision-like turns from saved sessions              | [How it works](#how-it-works)                                        |
| **Gated writes**        | No note without provenance; rewrites cannot quietly shrink a page                                           | [Why brainkit](#why-brainkit)                                        |
| **Targets**             | Docs, reports and skills kept current by plan or pull request                                               | [Targets](docs/workspace.md#targets-what-the-brain-is-for)           |
| **Linked projects**     | Read another repository or folder as context, without copying it                                            | [Links](docs/workspace.md#linked-context-other-projects-and-folders) |
| **Brains in levels**    | A main brain reads its sub-brains; a project brain reads the brain above it                                 | [Sub-brains](docs/workspace.md#sub-brains-one-brain-over-several)    |
| **Scheduled research**  | Standing questions re-run; a daily round keeps the brain current                                            | [Schedule](docs/workspace.md#research-on-a-schedule)                 |
| **Work list**           | One to-do list on all your machines: you type, agents tick, finished work becomes a searchable record       | [Work](docs/workspace.md#work-what-is-open)                          |
| **Sync without merges** | One machine writes, the others read and queue; the writer role can move                                     | [Several machines](#from-research-to-a-public-skill)                 |
| **Any agent**           | A skill and plugin for Claude Code, a pointer for `AGENTS.md`, an MCP server                                | [Agents](#use-it-from-your-agent)                                    |

Measured on 20 fixed questions, Claude and Codex each consulted the brain 20/20
times and answered 20/20 right:
[method and caveats](docs/concepts.md#do-agents-actually-use-it).

## Finding

| Command                          | What it does                                                                                                                                                                                                      |
| -------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `context "<question>" "<again>"` | Searches every phrasing and merges the hits (10 by default). Says how many notes matched in all and under which map branches the ones not shown are. Exits 0 when nothing matches, and names the nearest branches |
| `map [<branch>]`                 | Everything the brain holds, a step at a time: titles, counts and dates. Every note is on some branch                                                                                                              |
| `sweep start/read/done/status`   | Full context means every note in scope: the scope is cut into batches, each written to a file, and the account says what was and was not read                                                                     |

## Privacy

Two words: `public` and `private`. New material is public unless one of these
says otherwise; the first that applies decides.

| Signal                                                                                                                               | Result                                     |
| ------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------ |
| You said so (`capture --private`, `--public`, `label <id> private`)                                                                  | What you said                              |
| It came through agent sessions, chat exports, mail or an agent's connector                                                           | Private (a connector can be marked public) |
| Its folder or source is marked private (`drop/private/`, a private path, a watched folder; a new watched folder is asked about once) | Private                                    |
| It names a term on your private list (`privacy term "Acme Corp"`)                                                                    | Private                                    |
| The whole brain is private (`privacy default private`)                                                                               | Private                                    |
| It marks itself ("confidential", "under NDA")                                                                                        | A guess: kept private, and you are asked   |

A private note can carry a use note
(`capture offer.pdf --use "the numbers; never name the client"`); a hit shows
`private · use: …`, or `private · no note: do not quote or reuse; ask first`.
The note guides the agent and opens no gate. `questions` lists what waits for
you, `answer <id> <word>` settles it. The older words `client`, `internal` and
`restricted` still work and read as private; no stored label is rewritten.

In the folder of a public output (a target whose `audience` is `public`), reads
show public notes only, so nothing private is carried into it; `--show-private`
lifts that for one command, on your word.

## From research to a public skill

brainkit works alone. With its two siblings it covers the whole way from a
question to a skill others can install:
[researchkit](https://github.com/Paldom/researchkit) digs, **brainkit**
remembers, [skillskit](https://github.com/Paldom/skillskit) packages.

| Step                        | You do                                                                | What to know                                                                      |
| --------------------------- | --------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| 1. Research                 | Type a topic in the researchkit UI, or say "Research X"               | Many AI search providers in parallel: one cited report plus archived sources      |
| 2. Save to the brain        | Pick a brain in the UI's **Brain** list, or copy the run into `drop/` | Public unless something marks it private; a source cited by five runs is one note |
| 3. Develop in a target repo | Add a `[targets.<name>]` block, or skillskit's `/create-skill-repo`   | `brainkit update <target>` plans the change, or opens one rolling pull request    |
| 4. Publish a skill          | skillskit's `/publish-repo`                                           | History goes public too; the leak check catches quotations, not paraphrase        |
| 5. Several machines         | `brainkit setup <project> --join <host>:brains/<project>`             | One writer, many mirrors, no merge; `brainkit role writer` moves the writer       |

<details>
<summary><b>1. Set up and research</b></summary>

Do this first on the machine that is always on, if you have one: the machine
that sets a brain up is the one that owns it (see step 5).

Install as in the [quick start](#quick-start), then say **"Set up a brain for
this project"**. That gives a workspace in `~/brains/<project>`, the repository
linked to it, a `drop/` folder, one timer. `<project>` is the name setup prints:
the repository folder's name, lowercased, with anything that is not a letter or
digit turned into a hyphen. In an agent other than Claude Code, run
`brainkit setup --pointer` in the repository instead.

researchkit is optional and separate. In another terminal:

```bash
mkdir -p ~/git && git clone https://github.com/Paldom/researchkit ~/git/researchkit && cd ~/git/researchkit
uv sync --all-extras && cp .env.example .env                       # put one provider key in .env
(cd web && npm install && npm run build) && uv run researchkit-server   # UI: http://127.0.0.1:8000
```

| Start a research run | How (shell commands run inside `~/git/researchkit`)                                                                                                                                                                                                                                        |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| In the UI            | Type a topic, watch each provider live                                                                                                                                                                                                                                                     |
| From a shell         | `uv run researchkit "your topic" --days 7 --materials`                                                                                                                                                                                                                                     |
| With no API keys     | The UI's "Harness only" switch, or `uv run researchkit explore "topic"` on your logins                                                                                                                                                                                                     |
| From your agent      | "Research X". Without researchkit the agent searches the web and files what it read. With it, tell brainkit where it is: `command = ["uv", "run", "--directory", "/Users/you/git/researchkit", "researchkit"]` (an absolute path) under `[research]` in `~/brains/<project>/brainkit.toml` |

</details>

<details>
<summary><b>2. Results land in the brain</b></summary>

| You are in…        | You do                                                                                                                          | Result                                             |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| The researchkit UI | Pick a brain in the **Brain** list (it remembers; "None" opts out)                                                              | The finished run is ingested                       |
| An older run       | "save to brain…" on its page, or `uv run researchkit brain add <project> <run>` in `~/git/researchkit`                          | Same                                               |
| A shell            | `uv run researchkit "topic" --brain <project>` in `~/git/researchkit`, or `brainkit --workspace <project> ingest <path-to-run>` | Same; a boosted run's sub-projects come too        |
| Finder             | Copy anything into `~/brains/<project>/drop/`                                                                                   | Filed within minutes; your file stays where it was |
| Your agent         | "Remember this" / "remember this page"                                                                                          | Kept verbatim, with its source                     |

Everything new is **public** unless a [signal](#privacy) marks it private;
`brainkit label <id> private` changes one note. A source cited by five runs
stays one note.

</details>

<details>
<summary><b>3. Make a repo a target, and develop in it</b></summary>

A target is something the brain keeps current: a repository's docs, a skills
repo, an article.

| Starting from                 | Do                                                                                                                                                                                       |
| ----------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The repo you set up in step 1 | Add a `[targets.docs]` block to `~/brains/<project>/brainkit.toml` ([example](docs/workspace.md#targets-what-the-brain-is-for)); its `repo` is the name setup printed for the repository |
| Another repo of the project   | `brainkit setup <project> --repo ~/git/other`, then a block like it under a name of its own (`[targets.other-docs]`), with `repo` set to the name setup printed                          |
| Nothing                       | skillskit's `/create-skill-repo <name> <idea>`: a private GitHub repo, a brain beside it, and a `[targets.skills]` target                                                                |

Then work in the repo as usual. Your agent finds the brain by itself and cites
it; in a skills repo, `/skill-from-research <run>` and `/add-skill` write skills
evals-first, and `make check` gates them.

```bash
brainkit targets                  # how far behind each target is
brainkit update <target>          # docs, skills…: an agent plans the change (or makes it: update = "apply")
brainkit proposals apply <job>    # carry out a plan you approve
```

`apply` on a repository is one commit on `brainkit/<target>` and one rolling
pull request (given a GitHub remote and `gh`), made as the user of the machine
the job runs on, with no "generated with" line.

</details>

<details>
<summary><b>4. Make a skill public: what to watch</b></summary>

Run skillskit's `/publish-repo` (only you can invoke it). Others then install
with `npx skills add <owner>/<repo>`.

| Watch out for                        | Why, and the check                                                                                                                                                                                                                              |
| ------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **History goes public too**          | Everything ever pushed becomes visible, and cannot be taken back. Scan the full history (gitleaks, trufflehog)                                                                                                                                  |
| **Private notes in a public repo**   | `brainkit --workspace <project> targets <target> --check` (works as a `pre-push` hook). It checks what you are about to push, not the history already published                                                                                 |
| **Paraphrase slips through**         | The leak check catches quotations (eight words in a row), not rewording. Read what goes out                                                                                                                                                     |
| **Know what is private**             | `brainkit privacy` shows how this brain decides. In a brain kept private as a whole, open single runs with skillskit's `open_research.py`. Never cite a brain path in a skill                                                                   |
| **Licensed or personal source text** | Research materials can carry it. A fact enters a skill as cleaned text with its public source                                                                                                                                                   |
| **"Validated" needs evidence**       | `make release-check`: an unmeasured skill may not be called validated                                                                                                                                                                           |
| **The brain stays private**          | It is not pushed anywhere unless you set `[git] mode = "remote"`, and then only to a remote confirmed private (`[git] visibility` changes that). Publishing a target does not publish the brain; a public target must say `audience = "public"` |

</details>

<details>
<summary><b>5. Several machines: one writer, many mirrors</b></summary>

One machine is the **writer**: it files what arrives, runs the jobs and alone
changes the brain. Every other machine is a **mirror**: it reads everything, and
what you capture there is queued for the writer. Nothing is merged.

```mermaid
flowchart LR
    L["💻 laptop (mirror)<br/>reads everything<br/>queues what it captures"] -->|"push: inbox, sessions, state"| W["🖥 always-on machine (writer)<br/>the only one that writes the brain"]
    W -->|"pull: brain, raw, drafts, rules, profile,<br/>other machines' sessions and cards"| L
```

Who is who is written in the brain: `[sync] writer` and `term` in
`brainkit.toml`, and a card per machine (`state/<machine>/machine.json`: name,
role, address, last seen) that travels with every sync. A machine's name is
pinned at `setup` in `~/.config/brainkit/config.toml`. The first machine set up
writes until you move the role. Join from the new machine's checkout of the
repository; it needs `rsync` and key-based `ssh` to the writer.

```bash
brainkit setup <project> --join <host>:brains/<project>   # add a machine (the only address you type)
brainkit machines                # who writes, who mirrors, when each was last seen (--check: is the writer reachable)
brainkit role writer             # run on the machine that should write: the old writer hands over
brainkit role writer --force     # the old writer is gone: it asks first; --yes carries it out
```

| Situation                                               | What happens                                                                                                                                                                                                                                                                                             |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| You drop, remember or research on a mirror              | Queued in its inbox; the writer takes it in at the next sync and files it within about a quarter of an hour (researchkit says "queued")                                                                                                                                                                  |
| You are offline, or the writer is unreachable           | Reading works, captures queue, the next sync (every five minutes) drains them. A skip, not an error                                                                                                                                                                                                      |
| The writer moved to another machine                     | `term` rises by one at every change of writer. At its next sync a mirror reads the profile of the machine it knows, sees a higher term with another writer, looks up that writer's card, points itself there and carries on                                                                              |
| You took over with `--force` and the old writer returns | It finds the higher term and becomes a mirror. First it keeps a full copy of what it held in `.brainkit/replaced/`, then it sends the new writer every original that one lacks. Nothing is deleted                                                                                                       |
| Two machines say they write at the same term            | Both stop writing and say so at every session start; captures wait in the inbox. Name one: `brainkit role writer --force --yes` on it, and the other follows                                                                                                                                             |
| You edit a brain note by hand on a mirror               | Your copy is set aside in `.brainkit/conflicts/` and the writer's replaces it, usually by the background sync, silently: `brainkit doctor` points you to the folder                                                                                                                                      |
| The folder already held notes before its first sync     | They are copied to `.brainkit/conflicts/` first                                                                                                                                                                                                                                                          |
| Two machines send different research runs with one name | Both are kept; the second as `<name>-<8 characters>`. Dropped into `drop/`, the second is skipped: rename its folder                                                                                                                                                                                     |
| Two machines claim the same machine name                | Sync refuses until one is renamed                                                                                                                                                                                                                                                                        |
| You forget or relabel on a mirror                       | Forgetting hides at once and travels with sync. A relabel is done on the writer right away, or not at all if it is unreachable                                                                                                                                                                           |
| Brain and your own edits meet in a target repo          | The update is its own branch and one rolling pull request, which you merge like any other (resolving a Git conflict there if both changed a line). Your checkout is left alone, and the next agent is shown your edits to what the last update wrote, once they are on the branch the update starts from |

</details>

<details>
<summary><b>Watch the 90-second animated tour</b></summary>

![An animated tour: scattered project knowledge becomes one cited brain in Git; dropped files are kept as they were, every note names its source, a question returns its citation, a ceiling keeps private notes out of public work, targets are updated by plan or pull request, and a daily round keeps it current](docs/demo/tutorial.gif)

</details>

## Why brainkit

|                                       | A notes file kept by hand  | A vector-database RAG service | brainkit                                                     |
| ------------------------------------- | -------------------------- | ----------------------------- | ------------------------------------------------------------ |
| Where it lives                        | One file in the repository | A database and a service      | Markdown in a folder, in Git                                 |
| An answer names its source            | Only if you wrote it down  | Depends on the pipeline       | Always: a hit prints its record or URL                       |
| Private notes kept out of public work | By hand                    | Depends on the service        | A label on every note, a ceiling on every read               |
| Finds a paraphrase                    | No                         | **Yes, its strength**         | Weaker: search is lexical; `context` takes several phrasings |
| Keeps docs current                    | No                         | Not its job                   | Targets: a plan, or one rolling pull request                 |

<details>
<summary><b>The nine reasons, one line each</b></summary>

- **Portable.** A folder of markdown in Git: clone it, fork it, hand it on.
- **More than a wiki.** The bundle holds it; search, map and sweep find it.
- **Gated writes.** A note enters only with provenance; a rewrite cannot shrink
  it by more than 30% and keeps its history.
- **Trust labels, not trust claims.** Hits are labelled `derived`, `unsourced`
  or `superseded`, and flagged for hidden or injection-shaped text and secrets.
- **Newer counts.** Where two notes disagree, the newer trusted one does; the
  original of the older one stays.
- **Cited retrieval.** A source hit prints its URL; the skill asks for
  citations.
- **Idempotent ingestion.** A source cited by five runs stays one note.
- **Zero runtime dependencies.** Standard-library Python 3.11+; caches under
  `.brainkit/` can be deleted at any time.
- **Measured.** A labelled eval set gates every ranking change:
  [decisions](docs/eval/decisions/).

</details>

How the layers, the write gate and the retrieval ladder work, and
[the ideas behind it](docs/concepts.md#the-ideas-behind-it):
[docs/concepts.md](docs/concepts.md).

## Use it from your agent

```bash
brainkit pointer --write AGENTS.md     # tell coding agents the brain exists
brainkit mcp                           # serve it to any MCP client
brainkit --workspace acme mcp          # for an app with no shell: name the workspace
```

Claude Code gets a plugin with a skill; Codex, Gemini, Grok and Kimi read the
pointer; anything else connects over MCP (stdio, read-only except `capture`;
`context` takes `also`, and there is a `map` tool). A session starts with a
fixed pointer (how to find, keep and treat private notes) and "The brain now":
this machine's role, what the brain holds, what arrived, the questions and
stalled jobs that wait, how much work is open, and the gold. In Claude Code the
hook prints both at startup, on resume and after a compaction.

## Commands

| Command                                               | What it does                                                                                      |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `brainkit setup [name]` / `subs add <name>`           | Workspace, repository link, drop folder, timer; name a sub-brain (`setup --under MAIN` does both) |
| `brainkit capture <file>`                             | Keep an original verbatim, with its source (`--private`, `--public`, `--use`, `--gold`)           |
| `brainkit ingest <run>`                               | Take in a researchkit run                                                                         |
| `brainkit search "…"` / `context "…" "…"`             | Ranked, cited hits; `context` merges phrasings, adds the descent path and the gaps                |
| `brainkit map [branch]` / `sweep start [branch]`      | Walk everything the brain holds; read a whole scope in batches                                    |
| `brainkit read <id>` / `verify <id> "quote"`          | Read a note; check a quotation against it                                                         |
| `brainkit label <id> public\|private` / `forget <id>` | Change who may read a note; hide it                                                               |
| `brainkit privacy` / `questions` / `answer`           | How the brain decides what is private; what waits for you; your answer                            |
| `brainkit gold [id]` / `statements`                   | Declare or list gold; list decision-like turns from saved sessions (`--keep <id>` files one)      |
| `brainkit work` / `work show <thread>`                | What is open, where it stands and what waits for you                                              |
| `brainkit watch add <folder>` / `drop`                | Watch a folder elsewhere on the machine; take in the drop folder now                              |
| `brainkit targets` / `update <target>`                | How far behind each target is; bring it up to date                                                |
| `brainkit machines` / `role writer`                   | Who writes and who mirrors; make this machine the writer                                          |
| `brainkit sync` / `doctor`                            | Exchange with the writer; what this machine has and lacks                                         |
| `brainkit pointer` / `mcp`                            | Tell coding agents the brain exists; serve it to any MCP client                                   |

Every command takes `--workspace NAME` or `--brain DIR`; read commands take
`--json`. Exit codes: `0` success, `1` could not do it, `2` usage or
configuration. Full reference: [docs/commands.md](docs/commands.md).

## Limitations

- **Search is lexical.** No vector search; paraphrase recall is the weak spot
  (about 0.6 held-out). Give `context` several phrasings.
- **Privacy signals are rules.** A private text that carries none is filed as
  public: say `--private`, or keep the whole brain private.
- **Checks are mechanical.** A quoted literal must occur in a source; nothing
  checks that a claim is true, and the leak check misses paraphrase.
- **Sessions of Claude Code and the Codex CLI are captured.** Other agents read
  the brain through the pointer and MCP; their conversations are not recorded.
- **Forgetting hides; only `forget --purge --yes` deletes**, and Git history
  keeps a page that was committed.

The full lists: [concepts](docs/concepts.md#limits) ·
[workspace](docs/workspace.md#limits).

## Documentation

| Document                               | What is in it                                                                                                                                                                              |
| -------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [Visuals](docs/demo/README.md)         | How the demo, the illustration and the tour are generated                                                                                                                                  |
| [Workspace guide](docs/workspace.md)   | Capture, sessions, sync, jobs, targets, research                                                                                                                                           |
| [Command reference](docs/commands.md)  | Every command and flag                                                                                                                                                                     |
| [How brainkit works](docs/concepts.md) | The layers, the write gate, privacy, machines, finding, evidence                                                                                                                           |
| Design records                         | [Workspaces](docs/design/001-workspace.md) · [targets](docs/design/002-targets.md) · [links and privacy](docs/design/003-links-and-privacy.md) · [ranking decisions](docs/eval/decisions/) |

## Contributing

```bash
uv sync && uv run pre-commit install
uv run ruff check . && uv run ruff format --check . && uv run mypy src tests && uv run pytest --cov -q
```

The gate is ruff, mypy `--strict` and pytest with at least 90% branch coverage.
[Changelog](CHANGELOG.md) · [Security](SECURITY.md)

## License

MIT. See [LICENSE](LICENSE).
