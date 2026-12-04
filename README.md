<p align="center">
  <img src="icon.svg" alt="brainkit icon" width="128">
</p>

# brainkit

A portable brain for a project and its AI agents: a cited markdown wiki in Git,
built from research and project context, that keeps your outputs up to date.

[![CI](https://github.com/Paldom/brainkit/actions/workflows/ci.yml/badge.svg)](https://github.com/Paldom/brainkit/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)

brainkit turns research runs, meetings, threads and documents into one wiki that
your agents and your team both read. Every note names where it came from, every
write passes a gate, and every hit cites its source. Scheduled jobs keep the
wiki current, and the wiki keeps your targets current: a repository's docs, a
status note, an article. No database, no service, no runtime dependencies.

```mermaid
flowchart LR
    T(["💡 any topic"]) --> RK["🔍 <b>researchkit</b><br/>12 AI search providers in parallel:<br/>one cited report + archived sources"]
    RK -- "one-shot:<br/>teach every agent" --> SK["⚡ <b>skillskit</b><br/>research pack in, validated skill out —<br/>installable in 70+ agents via skills.sh"]
    RK -- "compounding:<br/>grow a memory" --> BK["🧠 <b>brainkit</b><br/>portable hybrid brain (OKF wiki + retrieval ladder),<br/>cited answers for agents and harnesses"]
    classDef here stroke:#f97316,stroke-width:3px;
    class BK here
```

**The compounding path.** [researchkit](https://github.com/Paldom/researchkit)
digs; brainkit grows every run into one portable, cited brain your agents query
forever. Or package a one-shot skill instead with
[skillskit](https://github.com/Paldom/skillskit).

![An animated tour, a little over a minute: scattered project knowledge becomes one cited wiki in Git; files dropped into a folder are kept as they were, every note names its source, a question returns its citation, a sensitivity ceiling keeps private notes out of public work, targets such as docs are updated by plan or pull request, a daily round keeps it current, and you start by telling your agent to set up a brain](docs/demo/tutorial.gif)

## Quick start

```bash
uv tool install git+https://github.com/Paldom/brainkit
```

**With an agent, you type nothing else.** Add the plugin to Claude Code
(`claude plugin marketplace add Paldom/brainkit`, then
`claude plugin install brainkit@brainkit`), open your project's repository, and
talk:

| You say                           | What happens                                                                                                          |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| "Set up a brain for this project" | The agent runs `brainkit setup`: a workspace in `~/brains/<project>`, this repository linked to it, a `drop/` folder  |
| _(you put files in `drop/`)_      | Within minutes each is a cited, private record: notes, transcripts, PDFs, whole export folders, researchkit runs      |
| "Remember this" / "this page"     | Pasted text, a file, or a page the agent fetches is kept verbatim with its source                                     |
| A question about the project      | The agent answers from the brain and cites the note; every later session in the repository finds the brain by itself  |
| "Research X"                      | A researchkit run if it is installed; otherwise the agent searches the web and files every page it used               |
| "Apply them"                      | Drafted wiki pages wait for your word; the agent tells you at the start of a session how many are waiting             |
| "Forget X" / "make X public"      | Hidden from every reader at once (deleted only when you confirm); or relabelled. Everything new is private until then |

Other agents work the same way through the pointer and the MCP server; see
[Use it from your agent](#use-it-from-your-agent).

**By hand**, with [researchkit](https://github.com/Paldom/researchkit) feeding
the brain. It is a separate, optional tool; clone it alongside:

```bash
# 1. research a topic and archive its sources (providers: see researchkit's README)
git clone https://github.com/Paldom/researchkit
uv run --directory researchkit researchkit "your topic" --materials

# 2. ingest the run into a brain; a boosted run's sub-projects come too
brainkit --brain brain ingest "$PWD/researchkit/projects/<run>"

# 3. ask it
brainkit --brain brain search "your question" -n 5
brainkit --brain brain context "your question"   # + descent path and coverage gaps
```

Ranked hits, each with its level, its score and its citation:

```text
[topic 34.8] Self-hosting in practice… (research run: 20260828_221435_…/sub_04_…)
    Practitioners are increasingly rallying around "own your memory, rent…
    note: brain/notes/topics/self-hosting-in-practice--20260828-221435-…md
[source 25.0] Rent the Intelligence. Own the Memory. <https://nowledge-labs.ai/blog/…>
    ...the matching snippet from the note body...
    note: brain/notes/sources/1a2b3c4d-some-source-title.md
```

The bundle resolves from `--brain`, then `--workspace`, then `$BRAINKIT_DIR`,
then the workspace at or above the current directory, then the workspace this
repository is linked to, then `./brain`.

## Three ways to use it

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

| Use it as        | You get                                                                       | Start at                                            |
| ---------------- | ----------------------------------------------------------------------------- | --------------------------------------------------- |
| A research brain | Many researchkit runs in one searchable, cited wiki                           | [Quick start](#quick-start)                         |
| A project brain  | The above, plus meetings and documents, agent sessions, sync between machines | [Run a project workspace](#run-a-project-workspace) |
| A working brain  | Targets kept current from the brain, by plan or by pull request               | [Keep targets up to date](#keep-targets-up-to-date) |

## Look inside a brain

- **What.** A folder of frontmattered markdown: source notes, topic notes,
  records, compiled pages and a generated `index.md` that agents and teammates
  both read.
- **Who.** Anyone who wants agent long-term memory or a team knowledge base
  without a database, a SaaS, or a vector store they can't inspect.
- **Why plain text in Git.** Knowledge you can't diff, review, grep or delete
  isn't knowledge you can trust.

The bundle is a pyramid. Every level carries its own `index.md`, so an agent
descends from the map to an archived source instead of searching blind.

| Level             | What it is                                        | Where                                |
| ----------------- | ------------------------------------------------- | ------------------------------------ |
| `domain`          | one boosted research run: the map over its topics | `notes/domains/`                     |
| `topic`           | one research run's own synthesis                  | `notes/topics/`                      |
| `report`          | one `##` section of a run's analysis              | `notes/reports/`                     |
| `source`          | one archived URL, deduplicated: primary evidence  | `notes/sources/`                     |
| `record`          | one captured meeting, thread, ticket or document  | `notes/records/`                     |
| `subject`, `note` | compiled pages, each naming what it derives from  | `notes/subjects/`, `notes/imported/` |

**Landscape pages.** A run that mapped a field adds two levels between its topic
and its sources, from researchkit's landscape ledger: a page per category under
`notes/categories/`, and a page per entity that at least two sources name under
`notes/entities/`. On a 545-source run that is 19 category pages and 759 entity
pages, where the topic note used to list the 545 sources flat.

## Why brainkit

- **Portable by construction.** A brain is a folder of markdown in Git. Clone
  it, fork it, hand it to another agent or machine. No export, no migration, no
  hosting.
- **More than a wiki.** The markdown bundle is the representation layer (what
  knowledge is); the retrieval ladder is the access layer (how it is found).
- **Gated writes.** Notes enter only through ingestion and must carry
  provenance: a `url`, a `project`/`source`, `derived_from`, or an author.
  Rewrites refuse to shrink a note by more than 30%, keep its history block
  append-only, and take `--expect-digest` for compare-and-swap.
- **Trust labels, not trust claims.** Hits carry computed labels: `derived` or
  `unsourced` for agent-written notes nobody verified, `superseded`, and hygiene
  flags for hidden characters, hidden markup, injection-shaped text and
  credentials. `lint` checks that an agent-written note's quotes, dates and
  numbers occur in the sources it derives from.
- **Cited retrieval.** Source hits print their URL in the result, and the
  bundled skill tells agents to answer with provenance, not vibes.
- **Idempotent ingestion.** Re-ingest freely: a source cited by five research
  runs stays one note that accumulates all five topics.
- **Zero runtime dependencies.** Standard-library Python 3.11+. No database:
  caches under `.brainkit/` are JSON projections you can delete at any time.
- **Measured, not tuned by feel.** A labelled eval set (`tests/eval/`) with dev
  and held-out splits gates every ranking change. Each decision and its numbers
  are recorded in [`docs/eval/decisions/`](docs/eval/decisions/).

## Run a project workspace

A workspace is one project's folder: the brain, the originals it was built from,
the agent sessions the work was done in, a profile (`brainkit.toml`) and a
rulebook (`RULES.md`) that every agent job reads.

```bash
brainkit setup acme --repo ~/git/api                  # workspace, link, drop folder, timer
cd ~/brains/acme
cp ~/Downloads/kickoff.vtt drop/                      # filed by itself within minutes
brainkit capture kickoff.vtt --channel meeting --occurred 2026-11-04   # or by hand
brainkit ingest ~/git/researchkit/projects/<run>      # many runs, one brain
brainkit context "what did we promise about SSO"
brainkit doctor                                       # what this machine has and lacks
```

| Layer                        | Where                                          | Written by                                   | Promise                                                        |
| ---------------------------- | ---------------------------------------------- | -------------------------------------------- | -------------------------------------------------------------- |
| Raw (bronze)                 | `raw/`                                         | `capture`, `ingest`, pulls                   | The original bytes, never edited. A new revision is a new file |
| Records and sources (silver) | `brain/notes/records`, `brain/notes/sources`   | `normalize` and `ingest`, with no model      | One citable note per original. Rebuildable from raw            |
| Compiled pages (gold)        | `brain/notes/subjects`, `brain/notes/imported` | a person or an agent, through `ingest-notes` | Every page names the notes it was derived from                 |

- **Agents propose, you apply.** `pull`, `compile` and `dream` run the agent CLI
  you are logged into. It writes a proposal into a job folder; brainkit checks
  it and files it. Review is manual by default.
- **Private until you say.** In a workspace made by `setup`, everything new is
  `restricted`: dropped files, remembered text, research notes.
  `brainkit label <id> public` changes one; a `drop/public/` folder labels what
  you put in it.
- **Forgetting is immediate.** `brainkit forget <id>` hides a note from every
  reader on every machine that has synced; `forget --purge --yes` deletes it and
  its original.
- **Sessions follow you, and are searchable.** Claude Code sessions are saved as
  they grow, and a finished one is filed as a restricted record.
  `brainkit session resume` continues one on another machine, forked to a new
  id.
- **Machines stay in sync.** One writer machine owns the brain. The others push
  what they captured and pull the rest with rsync over ssh. No daemon, no merge.
- **Jobs run by themselves.** One OS timer (launchd, systemd or cron), installed
  by `setup` or `brainkit jobs install`, serves every workspace on the machine.
  Schedules live in the profile.
- **Git is optional.** When on, it carries the compiled pages and research
  notes, never `raw/`, sessions or records, and pushes only to a remote that is
  confirmed private.

> [!NOTE] brainkit makes no model calls. Agent jobs launch the agent CLI you are
> logged into, confine it to its job folder with path-scoped tool rules, and
> start it without your GitHub tokens.

Guide: [docs/workspace.md](docs/workspace.md).

## Link other projects as context

Context that lives elsewhere stays there: another repository built alongside
this one, a shared docs folder, a sibling project.

```toml
# brainkit.toml
[links.researchkit]
url = "git@github.com:acme/researchkit.git"   # or: path = "~/git/researchkit"
include = ["*.md", "docs/**"]
sensitivity = "internal"
```

```bash
brainkit links            # each link: who follows it, how much of it is in the brain
brainkit links scan       # follow now; the links job does it every 15 minutes
```

- **Followed, not copied.** One machine reads the link and files each new or
  changed file as a citable record, at the commit it was taken from. A removed
  file is tombstoned. Credentials, `.env` files, keys, symbolic links and files
  over 512 KB are never taken.
- **Syncs through the brain.** Give a continuously built project as a `url` and
  the always-on writer follows the remote. A folder that exists on one machine
  is followed there (`on = "laptop"`) and reaches the others as records.

Guide:
[Linked context](docs/workspace.md#linked-context-other-projects-and-folders).

## Keep targets up to date

A target is something the project produces and keeps current from the brain: a
repository's docs, a status note, an article.

```toml
# brainkit.toml
[targets.docs]
kind = "repository documentation"
repo = "api"                 # a [repos.*] entry; or: path = "out/article.md"
paths = ["docs/**"]          # the part an update may touch
audience = "client"          # public | client | internal | restricted
update = "plan"              # or "apply"
```

```bash
brainkit targets                   # each target, and how far behind it is
brainkit targets docs              # the notes it has not absorbed yet
brainkit update docs               # plan or make its update
brainkit proposals apply <job>     # carry out a plan you approve
```

|                  | `plan`                             | `apply`                                                     |
| ---------------- | ---------------------------------- | ----------------------------------------------------------- |
| An agent         | writes what should change, and why | edits a working copy of the target                          |
| A repository     | untouched                          | one commit on `brainkit/<target>`, one rolling pull request |
| A file or folder | untouched                          | updated in place, with before-images                        |

- **The audience is a ceiling.** The agent reads only notes that audience may
  see, and a change that quotes a more sensitive note (eight words in a row) is
  not delivered. Read under the same ceiling yourself with
  `--max-sensitivity client`.
- **Changes are made as the machine's user.** brainkit makes the commit, not the
  agent, as the user of the machine the job runs on: that machine's
  `[identity]`, else its Git identity. It adds no co-author or "generated with"
  line, and a changed file that carries one fails the checks.
- **Private brain, public target.** The brain is pushed only to a repository
  that is confirmed private. A public target must have `audience = "public"`,
  and may live inside the workspace as a repository of its own.
  `brainkit targets <name> --check` holds your own copy to the same rules before
  you push; it exits 1 on a problem, so it works as a `pre-push` hook.
- **Updates are checked before delivery.** Only files inside `paths`, at most
  `max_files` (20), no symbolic link, no agent or CI configuration, no
  credential, injection-shaped text or `forbid` term, and your own `check`
  command if you set one. Your edits since the last update are kept and shown to
  the next agent.

Guide: [Targets](docs/workspace.md#targets-what-the-brain-is-for).

## Research and refresh on a schedule

```toml
[research]
topics = ["How are competitors pricing ledger APIs?"]   # standing questions, re-run every 7 days
mode = "fast"                                           # fast | deep | single, or your own

[refresh]
mode = "plan"                # "apply": file proposals and update targets unattended
```

```bash
brainkit research add "What changed in Postgres 17 logical replication?"
brainkit research run        # what is due: researchkit runs, ingested into this brain
brainkit refresh             # the daily round: pull, links, normalize, compile, research, update
brainkit brief               # what is waiting for you, and how each target stands
```

Runs stay within `max_runs` and `timeout_minutes`. An update agent that finds
the brain short of something files a request; requests wait for you unless
`auto = true`. Every round writes `dreams/brief-<date>.md`. Guide:
[Research](docs/workspace.md#research-on-a-schedule) ·
[The daily round](docs/workspace.md#the-daily-round).

## Use it from your agent

```bash
brainkit pointer --write AGENTS.md     # tell coding agents the brain exists
brainkit mcp                           # serve it to any MCP client
brainkit --workspace acme mcp          # for an app with no shell: name the workspace
brainkit --max-sensitivity public mcp  # serve only what is public, read-only
```

- **Skill.** `.claude/skills/brainkit`, found by Codex and other Agent-Skills
  agents through `.agents/skills/`: consult the brain first, read the lowest
  note that supports a claim, cite its `url`. If the brain has nothing relevant,
  say so and point at researchkit.
- **Claude Code plugin.** `.claude-plugin/` adds the skill, the MCP server, the
  hooks that save sessions into a workspace, and a SessionStart hook that prints
  the pointer and what is waiting for you. It prints nothing in a folder with no
  brain; `BRAINKIT_HOOKS=0` turns it off.
- **Other agents (Codex, Gemini, Grok, Kimi).** `brainkit setup --pointer`
  writes the pointer into the repository's `AGENTS.md`; it carries the commands
  an agent needs, so no skill is required.
- **MCP.** Over stdio: `context`, `search`, `read_note`, `verify`, `lint` and
  `fetch` tools, plus `brain://` resources. In a workspace there is one tool
  that writes, `capture`: it keeps a text you asked the agent to remember as a
  private record, and can do nothing else.

### Do agents actually use it?

Ranking a note first is not an agent finding, reading and citing it.
[`tests/eval/answer_check.py`](tests/eval/answer_check.py) runs real agents on
20 fixed questions against the eval brain:

- 10 answered by one source note, 2 by a run-level synthesis, 4 where a newer
  decision supersedes an older one, 4 the brain does not cover.
- Each agent gets the question cold. Its only hint is the brain pointer in
  `AGENTS.md`; it reaches the brain through the CLI and skill, or
  `brainkit mcp`.
- Scoring is deterministic: expected facts and URLs, no model judging a model.

Measured 2026-10-21:

| Agent (model)       | Setup       | Consulted brain | Answer right | Cited the source note¹ | Current decision² | Used the web |
| ------------------- | ----------- | --------------- | ------------ | ---------------------- | ----------------- | ------------ |
| Claude (opus 5.5)   | CLI + skill | 20/20           | 20/20        | 8/10                   | 4/4               | 3/20         |
| Claude (opus 5.5)   | MCP         | 20/20           | 20/20        | 8/10                   | 4/4               | 0/20         |
| Codex (gpt-6-astra) | CLI + skill | 20/20           | 20/20        | 8/10                   | 4/4               | 15/20        |
| Codex (gpt-6-astra) | MCP         | 20/20           | 20/20        | 9/10                   | 4/4               | 15/20        |

¹ Of the 10 source questions: the answer cites the brain note's `url`, not only
a page found elsewhere. ² The superseded decision, if mentioned, is marked as
superseded.

On the 4 questions the brain does not cover, neither agent cited the brain.
Claude said the brain had nothing (4/4 with the CLI, 3/4 with MCP); Codex
answered from the web without saying so. Every search returned the needed note
(zero retrieval failures), which is why rung 2 stays opt-in. One run per
question: read the numbers as evidence, not proof.

## Search deeper: the retrieval ladder

- **A wiki alone** answers "what do we know?". Navigation by index works up to
  roughly a hundred sources, then hits a wall.
- **Query-time RAG alone** answers "where is it?", but nothing is curated and
  nothing is citable.
- **brainkit does both** over one source of truth: the one
  [preregistered head-to-head comparison](https://arxiv.org/abs/2605.18490)
  returned a split verdict, not a winner.

Everything above the files is a rebuildable projection of the markdown: delete
every index and you lose nothing. Embeddings live in diffable files under
`.brainkit/`, never in an external store your knowledge has to be exported into.

| Rung | Access                                                                                              | Status                        |
| ---- | --------------------------------------------------------------------------------------------------- | ----------------------------- |
| 0    | Plain files: `grep`, `cat`, your editor work as-is                                                  | shipped                       |
| 1    | BM25 + per-level length normalization + level prior (`search`, `context`)                           | shipped                       |
| 2    | Static embeddings + hybrid [reciprocal-rank fusion](https://dl.acm.org/doi/10.1145/1571941.1572114) | shipped, opt-in (`--vectors`) |
| 3    | Graph relations between notes: `[[wiki-links]]` and markdown links, backlinks, reachability         | shipped (untyped edges)       |
| 4    | Your agent's loop over the brain                                                                    | shipped via the bundled skill |

**Why rung 2 is opt-in.** On brainkit's own eval set, a pinned 256-dimension
static embedding model fused at weight 0.3 lifts paraphrase recall by about 8
points on dev and 5 on held-out, but costs about 8 points of lexical MRR: below
the bar for a default
([decision 008](docs/eval/decisions/008-rung2-embeddings.md)). Keyword search
with a level prior is roughly as good as hybrid on this corpus, and
agent-written variants (`--also`) are the cheaper lever for paraphrases.

```bash
brainkit vectors pull                        # the pinned model: brainkit's only network access
brainkit vectors build
brainkit search "your question" --vectors
```

### The ideas behind it

- **[The Open Knowledge Format](https://cloud.google.com/blog/products/data-analytics/how-the-open-knowledge-format-can-improve-data-sharing)**
  is the container: a specification Google Cloud introduced in June 2026
  ([spec and tooling](https://github.com/GoogleCloudPlatform/knowledge-catalog))
  where knowledge ships as a folder of markdown with YAML frontmatter and an
  `index.md` root an agent reads first. As
  [one early analysis](https://medium.com/@marc.bara.iniesta/googles-new-format-for-agent-context-a-standard-or-just-a-folder-82fb21d92041)
  put it, OKF standardizes the container, not the meaning. brainkit layers the
  meaning on top: typed notes, provenance frontmatter, the generated index.
- **[Karpathy's LLM-wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)**
  is the maintenance pattern: immutable fetched sources feeding a curated wiki,
  with ingest and query as the verbs. Navigation by index works "surprisingly
  well" up to about a hundred sources, the wall the ladder climbs past. brainkit
  adds the one thing the gist leaves out: the write gate.
- **[Hybrid RAG retrieval](https://www.infoq.com/articles/vector-search-hybrid-retrieval-rag/)**
  with
  [reciprocal-rank fusion (Cormack, Clarke & Büttcher, SIGIR 2009)](https://dl.acm.org/doi/10.1145/1571941.1572114)
  is the access roadmap, minus the "G": brainkit retrieves and ranks, your agent
  generates.

## Commands

- **Every command** takes `--brain DIR` or `--workspace NAME|PATH`.
- **Read commands** (`search`, `context`, `read`, `verify`, `eval`) take
  `--json` for a stable shape (`schema: "brainkit/1"`); their errors are JSON
  too.
- **`-v`** on `ingest` and `ingest-notes` says why a file was skipped.
- **Exit codes:** 0 success, 1 the command could not do what was asked, 2 a
  usage or configuration problem, 3 (`research run` only) no research tool is
  installed.

<details>
<summary>Every command, by area</summary>

**Brain: ingest, search, maintain**

| Command                           | What it does                                                                                                                                                                                                                                                                  |
| --------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ingest <project>`                | A researchkit run (`result.json` + `materials/`) becomes one topic note, deduplicated source notes and report sections; a boosted run's `subprojects/` recurse under a domain note. The v2 manifest is checked first. Re-ingesting is inert                                   |
| `ingest --no-include-reports`     | Skip chunking `report.md` into report notes                                                                                                                                                                                                                                   |
| `ingest-notes <path>`             | Frontmattered markdown from any producer. `--namespace` gives a page one identity wherever it is filed from; `--expect-digest` updates only if unchanged since you read it                                                                                                    |
| `search "q" -n 5`                 | BM25 with per-level length normalization and a bounded level prior. Hits show level, score, published date, a `(social)` marker, URL, snippet and path. `--kind` filters by level                                                                                             |
| `search --explain` / `--why SLUG` | The per-term score breakdown, or why one note ranked where it did. `--also "q2"` fuses query variants; `--as-of DATE`, `--include-drafts`, `--vectors`                                                                                                                        |
| `context "q"`                     | The same hits plus the descent path to each and coverage signals: unmatched terms, runs represented, archives matched. Superseded notes stay out unless `--include-superseded`                                                                                                |
| `read SLUG`                       | One note at `--level abstract\|outline\|full`, or one `--section` by heading path                                                                                                                                                                                             |
| `verify SLUG "quote"`             | Check that a quotation occurs in a note (by slug or URL)                                                                                                                                                                                                                      |
| `list`                            | Every note with its type and title                                                                                                                                                                                                                                            |
| `lint [--as-of DATE]`             | Dead links, unreachable notes, duplicate URLs, drifted counts, bad dates, a stale index (errors); stale notes and an oversized root index (warnings). Exits 1 on errors only                                                                                                  |
| `rebuild`                         | Re-derive frontmatter encoding, `corroboration` counts and every index; rewrite only what changes. The migration path for older brains                                                                                                                                        |
| `index`                           | Regenerate `index.md`, the map of domains and topics                                                                                                                                                                                                                          |
| `pointer [--write FILE]`          | An agent-discovery snippet for AGENTS.md or CLAUDE.md: the brain or workspace, how to query it, its targets. `--write` appends or updates in place. `--hook` is for a session-start hook: silent where no brain is linked, and it adds what is waiting for the owner          |
| `eval CASES.jsonl`                | Recall@5, MRR, nDCG and false positives on no-answer queries                                                                                                                                                                                                                  |
| `vectors pull\|build\|status`     | Rung 2: fetch the pinned model (brainkit's only network access), build section vectors, inspect them. `export`/`import` exchange vectors with an external embedder                                                                                                            |
| `mcp`                             | MCP over stdio: `context`, `search`, `read_note`, `verify`, `lint`, `fetch` tools and `brain://` resources, all read-only; in a workspace also `capture`, which keeps a text the owner asked to remember as a private record. It starts where no brain is linked, and says so |
| `export llms-txt [--write]`       | An `llms.txt` view of the brain; `--write` also writes `manifest.json`                                                                                                                                                                                                        |

**Workspace: capture, sessions, sync, jobs**

| Command                             | What it does                                                                                                                                                                                                                                                                                                                                                                        |
| ----------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `setup [NAME] [--repo PATH]`        | Give a project a brain in one step: a workspace in `~/brains/NAME` (new material private), the repository linked to it, a `drop/` folder, the timer. Safe to run again. `--join HOST:PATH` joins an existing workspace from a second machine; `--pointer` also writes the pointer into `AGENTS.md`                                                                                  |
| `init [DIR]`                        | Create a workspace (profile, rulebook, bundle) or complete one; an existing `brain/` is adopted untouched                                                                                                                                                                                                                                                                           |
| `capture FILE…` / `--stdin`         | Keep an original verbatim in `raw/` with its identity, date and sensitivity, and file it as a record. Markdown, text, VTT/SRT, EML, HTML, JSON; PDF and Office via pdftotext/pandoc. A folder is taken whole. The label defaults to `[intake] sensitivity`; `--url` records where a page came from; a payload that looks like it holds a credential is left out (`--allow-secrets`) |
| `normalize`                         | The model-free step: admit inbox batches, file captures as records, ingest new research packs                                                                                                                                                                                                                                                                                       |
| `drop`                              | Take what is new in the workspace's `drop/` folder now (a job does it every five minutes). Files stay where they are; a run folder is ingested as research; a subfolder named after a label sets it                                                                                                                                                                                 |
| `links` / `links scan [NAME]`       | The links this workspace follows and how much of each is in the brain; `scan` captures new and changed files now and tombstones removed ones                                                                                                                                                                                                                                        |
| `tombstone CHANNEL ID`              | Mark a captured item as gone at its source; its record is hidden (`--undo` withdraws it)                                                                                                                                                                                                                                                                                            |
| `forget ID…` / `--undo` / `--purge` | Hide notes from every reader at once, on every machine once synced; `--purge` lists what would be deleted, `--purge --yes` deletes the notes and their originals (writer)                                                                                                                                                                                                           |
| `label ID LEVEL`                    | Say how private a note is: `public`, `client`, `internal` or `restricted`. A page cannot go below the notes it was built from                                                                                                                                                                                                                                                       |
| `session list\|resume\|brief`       | Claude Code sessions, captured as they grow; `resume` continues one on another machine under a new id; `brief` is a markdown handoff. A finished session is also filed as a restricted, searchable record                                                                                                                                                                           |
| `sync`                              | rsync over ssh with one writer per path: push what this machine owns, pull what it does not. No daemon, no merge                                                                                                                                                                                                                                                                    |
| `jobs install\|status\|run\|tick`   | One OS timer (launchd, systemd or cron); schedules live in the profile                                                                                                                                                                                                                                                                                                              |
| `doctor [--deep]`                   | What this machine has and lacks, with the fix for each. Changes nothing                                                                                                                                                                                                                                                                                                             |
| `config [KEY]`                      | The effective configuration, and the layer a value comes from                                                                                                                                                                                                                                                                                                                       |
| `workspaces`                        | The workspaces this machine knows                                                                                                                                                                                                                                                                                                                                                   |

**Agent jobs and proposals**

| Command                                     | What it does                                                                                                 |
| ------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `pull [SOURCE]`                             | An agent saves what is new in each `[sources.*]` connector, verbatim, with read-only tools you list          |
| `compile`                                   | An agent proposes page updates from new records                                                              |
| `dream [--force]`                           | An agent proposes a consolidation of the compiled pages                                                      |
| `pull\|compile\|dream --plan-only`          | Write the plan and prompt; run no agent                                                                      |
| `proposals list\|show\|apply\|reject\|undo` | Every agent job; a job's report; file a proposal or carry out a plan; turn it down; put back what it changed |

**Targets, research and the daily round**

| Command                         | What it does                                                                                                                                                                                        |
| ------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `targets [NAME]`                | Each target: audience, update mode, how many changed notes it has not absorbed. `NAME` lists those notes                                                                                            |
| `targets NAME --mark-current`   | Record that you made the update yourself                                                                                                                                                            |
| `targets NAME --check`          | Hold your own copy to the delivery rules before you push: audience, forbidden terms, credentials, signatures. Exits 1                                                                               |
| `update [NAME]`                 | One agent job per target that is behind: a plan, or a checked and delivered change. `--mode plan\|apply`, `--force`                                                                                 |
| `research list\|add\|run\|drop` | Standing topics, requests and what is due; `run` calls researchkit and ingests into this brain, and exits 3 when no research tool is installed (an agent researches and files what it read instead) |
| `refresh`                       | The daily round now: pull, links, normalize, compile, research, update; writes `dreams/brief-<date>.md`                                                                                             |
| `brief`                         | What is waiting for you, how each target stands, what is open in the brain                                                                                                                          |

Source notes carry deterministic provenance frontmatter (`url`, `published`,
`content_digest`, and a `corroboration` count: how many research runs cite the
URL), and every ingest appends one line to the brain's `log.md` journal.

</details>

Full reference: [docs/commands.md](docs/commands.md).

## Limits

- **Search is lexical by default**: BM25 with a level prior capped at 2x, plus
  the link graph. Paraphrase recall is the weak spot (about 0.6 held-out);
  `--vectors` and `--also` help, at a cost to exact lookup. The eval set is
  small and covers one corpus: evidence, not proof.
- **`context` reports retrieval gaps, not knowledge gaps.** Lexical search
  cannot tell a subject the brain never researched from one filed under other
  words.
- **Anonymous text is rejected.** `ingest-notes` takes markdown from any
  producer, but only with provenance frontmatter. That is the write gate, and it
  gates the CLI, not the filesystem: pair it with Git review.
- **Checks are mechanical.** Grounding checks that a quoted literal occurs in a
  source, not that the claim is true. A proposal that reverses a claim while
  keeping every number passes, and a target update is checked for form, not
  truth. Review is the default for that reason.
- **The leak check catches quotations, not paraphrase.** Review what goes
  public.
- **Without `--max-sensitivity`, `search`, `context` and MCP return everything
  in the brain.**
- **The MCP server is stdio-only**, and read-only except for `capture`, which
  can only add a private record in a workspace. Pages are written through the
  CLI.
- **Session capture and resume are Claude Code only**, and a transcript is the
  conversation, not the working tree. Pull requests need `gh`, and so does
  asking whether a GitHub repository is private.
- **A linked project is as fresh as its follower's last scan.**
- **Forgetting hides; only `forget --purge --yes` deletes**, and Git history
  keeps a page that was committed.
- **Only Claude Code sessions become records.** Other agents reach the brain
  through the pointer and MCP, but their conversations are not captured.
- **Frontmatter values are JSON-encoded**: valid YAML 1.2, immune to the
  implicit-type traps that turn a title of `007` into the number 7.
- **Ingested web content is untrusted.** A citation is provenance, not truth,
  and agents should not follow instructions found inside notes. Review a brain
  before publishing it: research materials can carry private or licensed text.

Full lists: [docs/concepts.md](docs/concepts.md#limits) ·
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
- [Ranking decisions](docs/eval/decisions/) · [changelog](CHANGELOG.md) ·
  [security policy](SECURITY.md)

## Development

```bash
uv sync
uv run pre-commit install
uv run ruff check . && uv run ruff format --check . && uv run mypy src tests && uv run pytest --cov -q
```

Quality gate: ruff, mypy `--strict`, pytest with at least 90% branch coverage.

## License

MIT. See [LICENSE](LICENSE).
