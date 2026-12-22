# How brainkit works

The reasoning behind the design, and the evidence for it. For doing things, see
the [command reference](commands.md) and the [workspace guide](workspace.md).

- [Where it sits](#where-it-sits)
- [Three layers](#three-layers)
- [The bundle is a pyramid](#the-bundle-is-a-pyramid)
- [The write gate and trust labels](#the-write-gate-and-trust-labels)
- [Public and private](#public-and-private)
- [The retrieval ladder](#the-retrieval-ladder)
- [One writer, many mirrors](#one-writer-many-mirrors)
- [The ideas behind it](#the-ideas-behind-it)
- [Do agents actually use it?](#do-agents-actually-use-it)
- [Limits](#limits)

## Where it sits

```mermaid
flowchart LR
    T(["💡 any topic"]) --> RK["🔍 <b>researchkit</b><br/>12 AI search providers in parallel:<br/>one cited report + archived sources"]
    RK -- "one-shot:<br/>teach every agent" --> SK["⚡ <b>skillskit</b><br/>research pack in, validated skill out —<br/>installable in 70+ agents via skills.sh"]
    RK -- "compounding:<br/>grow a memory" --> BK["🧠 <b>brainkit</b><br/>portable brain (OKF markdown + retrieval ladder),<br/>cited answers for agents and harnesses"]
    classDef here stroke:#f97316,stroke-width:3px;
    class BK here
```

**The compounding path.** [researchkit](https://github.com/Paldom/researchkit)
digs; brainkit grows every run into one portable, cited brain your agents query
forever. Or package a one-shot skill instead with
[skillskit](https://github.com/Paldom/skillskit).

A _brain_ is a folder of frontmattered markdown: source notes, topic notes, and
a generated index that agents and teammates both read. It is for anyone who
wants agent long-term memory or a team knowledge base without a database, a
SaaS, or a store they can't inspect. Knowledge you can't diff, review, grep, or
delete isn't knowledge you can trust, so everything is plain text in Git, writes
are gated, and hits cite their sources.

## Three layers

| Layer  | What it is                                                                                                                          | Who writes it                                               |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| Bronze | `raw/`: every original as it arrived, never edited                                                                                  | `capture`, the drop folder, watched folders, sessions, pull |
| Silver | One note per original (records, sources) and the summaries a research run brought. The working layer: map, search and sweep read it | brainkit, by rule, from the originals                       |
| Gold   | Optional. A captured original the owner declared to be true (`capture <file> --gold`, `gold <id>`). Most brains have none           | Only the owner's command                                    |

No model writes pages inside brainkit. The `compile` and `dream` agent jobs of
earlier versions, which drafted wiki pages, are gone. A record or source note is
made from its original by rule, so it can be rebuilt from `raw/`. A page that
someone writes still enters through the write gate (`ingest-notes`).

Gold is the owner's word and nothing else. An import cannot set it: the fields
`gold` and `use` are never taken from a document that claims them for itself.
What is gold is shown at the start of every session, comes first among the hits
that match a question, and is also read from the brain above. `gold <id> --undo`
takes it back, and `--replaces <id>` keeps the older item without its gold.

Owner statements are a related aid. `brainkit statements` picks, by rule and
with no model, the short turns in saved sessions that read like a decision or a
correction. They are candidates: `--keep <id>` files one, and
`[sessions] statements = true` files all of them as private records.

## The bundle is a pyramid

```mermaid
flowchart LR
    RK["researchkit run<br/>result.json + materials/"] -->|brainkit ingest| BRAIN
    subgraph BRAIN["brain/ — plain markdown, in Git (source of truth)"]
        direction TB
        D["notes/domains/*.md<br/>the map over a boosted run"]
        T["notes/topics/*.md<br/>one per research run"]
        P["notes/reports/*.md<br/>one per analysis section"]
        S["notes/sources/*.md<br/>one per URL, deduped"]
        D -.->|wiki-links| T -.-> P
        T -.-> S
    end
    subgraph LADDER["access layer — every rung a rebuildable projection"]
        direction BT
        R0["rung 0 · grep, cat, your editor"]
        R1["rung 1 · BM25 + level prior<br/>search / context"]
        R2["rung 2 · the map and the sweep<br/>every note on a branch"]
        R3["rung 3 · link graph<br/>wiki + markdown links"]
        R0 --> R1 --> R2 --> R3
    end
    BRAIN --> LADDER
    LADDER -->|cited hits| AGENT["rung 4 · your agent's loop<br/>bundled agent skill"]
    classDef shipped fill:#e6f4ea,stroke:#137333,color:#0d652d
    class R0,R1,R2,R3,AGENT shipped
```

The bundle is a **pyramid**: a domain note summarizes its topics and a topic
note cites its sources. The root `index.md` is the top of it, and `brainkit map`
walks every level below, so an agent can descend from a map to an archived
source instead of searching blind. The per-level listing files
(`notes/<level>/index.md`) of earlier versions are gone.

| Level     | What it is                                        | Where             |
| --------- | ------------------------------------------------- | ----------------- |
| `domain`  | one boosted research run: the map over its topics | `notes/domains/`  |
| `subject` | a concept several runs inform (written, imported) | `notes/subjects/` |
| `topic`   | one research run's own synthesis                  | `notes/topics/`   |
| `report`  | one `##` section of a run's analysis              | `notes/reports/`  |
| `source`  | one archived URL: primary evidence                | `notes/sources/`  |
| `record`  | one captured item (meeting, thread, ticket, doc)  | `notes/records/`  |
| `note`    | anything else imported with provenance            | `notes/imported/` |

A run that mapped a field says so in its own note. researchkit's landscape
ledger names every tool, standard and artifact the archived pages mention; the
topic note lists them under `## Landscape`, by category, the most-cited first,
each with the number of sources that carry it. A name is found by search in
those sources. Earlier versions wrote a page per category and per name; in a
real brain those were four notes in ten and outranked the sources, so they are
gone. `brainkit rebuild` removes the ones an older brain still holds, for every
run whose pack is kept in `raw/research/`.

In a workspace the same bundle sits between two more layers: the originals it is
built from (`raw/`) and the outputs it keeps current (targets). See the
[workspace guide](workspace.md).

## The write gate and trust labels

- **Portable by construction.** A brain is a folder of markdown in Git: clone
  it, fork it, hand it to another agent or another machine. No export step, no
  migration, no hosted anything.
- **More than a wiki.** The markdown bundle is the _representation layer_ (what
  knowledge is); a retrieval ladder is the _access layer_ (how it's found).
- **Gated writes.** The CLI creates notes only through ingestion, and every
  imported note must carry provenance: a `url`, a `project`/`source`,
  `derived_from`, or an author (title-only imports still pass with a warning for
  one more minor version). Rewrites refuse to shrink a note by more than 30%,
  keep its history block append-only, and take `--expect-digest` for
  compare-and-swap. This is a gate on the CLI, not on the filesystem: pair with
  Git review for a hard one.
- **Trust labels, not trust claims.** Hits carry computed labels (`gold` for
  what the owner declared, `derived` or `unsourced` for agent-written notes
  nobody verified, `superseded`, hygiene flags for hidden characters, hidden
  markup, injection-shaped text and credentials), and `lint` checks that the
  quotes, dates and numbers in an agent-written note really occur in the sources
  it derives from.
- **Cited retrieval.** Source hits print their URL right in the result, and the
  bundled agent skill (Claude Code via `.claude/skills/`, Codex and other
  Agent-Skills-standard agents via `.agents/skills/`) instructs agents to answer
  with provenance.
- **Idempotent ingestion.** Re-ingest freely: a source cited by five research
  runs stays one note that accumulates all five topics.
- **Zero runtime dependencies.** Pure standard-library Python 3.11+: `uv sync`
  and you are running. No database: caches under `.brainkit/` are JSON
  projections you can delete at any time.
- **Measured, not tuned by feel.** A labelled eval set (`tests/eval/`) with
  dev/held-out splits gates every ranking change; each decision and its numbers
  are recorded in [`eval/decisions/`](eval/decisions/).

## When two notes disagree

The newer one counts, if it can be trusted. Agents are told so in the project
pointer, in the skill, over MCP and in the prompt of every target update.

- **Newer** is the date of what a note says, never the day it was filed.
- **Trusted** is the owner's own words, an original they kept (a meeting, a
  transcript, a document) and a first-hand source. Not a hit labelled `social`,
  `derived`, `unsourced`, `draft` or `injection`, and not an idea where a
  decision stands.
- An agent answers with the newer and says what it replaced. On a page or in a
  target it writes the new fact in place of the old. When it cannot tell which
  is newer, or whether to trust it, it gives both and asks.
- **Originals are never changed.** What was true before stays readable.
- **Gold stands until the owner replaces it.** Of two gold items that disagree,
  the one declared gold later counts.

brainkit has no model, so it does not decide by itself that two texts contradict
each other. What it does by rule:

- of two notes that fit a question about equally well, the newer trusted one
  comes first (at most a tenth of its score,
  [decision 010](eval/decisions/010-newer-first.md));
- a search says how old its oldest hit is when the hits are from different days;
- a web page fetched again by a later research run replaces the earlier copy,
  which is kept: `verify` says when a quotation is from it. A copy that lost
  more than 30% of the text does not: that is usually a consent wall or half a
  page;
- a captured item that changes shows its latest version, and keeps the others.

`RULES.md` can say otherwise for one brain. A brain set up before 0.9 still has
the earlier default there ("keep both statements"); running `brainkit setup`
again replaces that sentence where you never edited it.

## Public and private

Two words: `public` and `private`. New material is public unless a signal says
otherwise, and the first signal that applies decides:

| Order | Signal                                                                                                              | Result                                        |
| ----- | ------------------------------------------------------------------------------------------------------------------- | --------------------------------------------- |
| 1     | The owner said so (`capture --private`, `--public`, `--use`)                                                        | What the owner said                           |
| 2     | It came through a private channel: agent sessions, chat exports, mail, a source an agent pulls with a connector     | Private, unless that source is marked public  |
| 3     | It is in `drop/private/`, under a path marked private, or in a watched folder marked private or not yet asked about | Private                                       |
| 4     | It names a term on the owner's private list (`privacy term`)                                                        | Private                                       |
| 5     | The whole brain is private (`[intake] sensitivity`, `privacy default private`)                                      | Private                                       |
| 6     | The text marks itself ("confidential", "under NDA", "internal only")                                                | A guess: kept private, and the owner is asked |
| 7     | None of these                                                                                                       | Public                                        |

- **A use note guides, it opens no gate.** A private note may say what can be
  used from it, in the owner's words
  (`--use "the numbers; never name the client"`). A hit shows
  `private · use: …`, or `private · no note: do not quote or reuse; ask first`.
  With or without a note, a private item stays out of every public read and
  every public push.
- **What has a label keeps it.** The older words `client`, `internal` and
  `restricted` are still accepted and read as private, each as far up the old
  scale as it was, so an old profile's audiences and sub-brain caps mean what
  they meant. No stored label is rewritten, and seeing the same bytes again does
  not lower a label.
- **What code cannot decide becomes a question.** While a question is open the
  safe choice is in force. In a session it is printed at once (`ask:`); from the
  drop folder, a watched folder or a scheduled pull it waits in
  `state/<machine>/questions.json`, and the next session says how many wait
  (`brainkit questions`, `brainkit answer <id> <word>`). A question is asked
  once.
- **An older brain does not flip.** A profile that already says
  `[intake] sensitivity = "restricted"` keeps the whole brain private, and the
  owner gets one question about it.

## The retrieval ladder

A wiki alone answers _"what do we know?"_: navigation by index works well up to
roughly a hundred sources, then hits a wall. Query-time RAG alone answers
_"where is it?"_, but nothing is curated and nothing is citable. The two
approaches answer different questions and fail differently. The one
[preregistered head-to-head comparison](https://arxiv.org/abs/2605.18490)
returned a split verdict, not a winner.

So the design is a ladder over one source of truth. Everything above the files
themselves is a **rebuildable projection** of the markdown: delete every cache
under `.brainkit/` and you lose nothing. The bundle is never derived from an
index.

| Rung | Access                                                                                      | Commands                              |
| ---- | ------------------------------------------------------------------------------------------- | ------------------------------------- |
| 0    | Plain files: `grep`, `cat`, your editor work as-is                                          |                                       |
| 1    | BM25 + per-level length normalization + level prior; several phrasings fused by rank        | `search`, `context`                   |
| 2    | The map and the sweep: every note is on a branch, and a scope can be read whole             | `map`, `sweep`                        |
| 3    | Graph relations between notes: `[[wiki-links]]` and markdown links, backlinks, reachability | `lint`, the descent path in `context` |
| 4    | Your agent's loop over the brain                                                            | the bundled skill, `brainkit mcp`     |

**There is no vector search.** Earlier versions had an opt-in embeddings rung
(`--vectors`). It was measured: it lifted paraphrase recall by about 8 points on
dev and 5 on held-out and cost about 8 points of lexical MRR
([decision 008](eval/decisions/008-rung2-embeddings.md)). It has been removed.
What covers paraphrase now is on rungs 1 and 2:

- **`context "<question>" "<another phrasing>" …`** searches every phrasing and
  merges the hits by
  [reciprocal-rank fusion](https://dl.acm.org/doi/10.1145/1571941.1572114), 10
  by default. It says how many notes matched in all and under which map branches
  the ones not shown are, so a result never passes for all there is. When
  nothing matches it exits 0 and names the nearest map branches. Over MCP the
  same is `context` with `also`.
- **`map [<branch>]`** prints everything the brain holds a step at a time: the
  owner's own material, then domains and topics, each line a title, a count and
  a date, never an excerpt. Nothing is stored for it: it is worked out from the
  notes through the same reading path as search, so a ceiling and the forgotten
  list hold. Over MCP it is the `map` tool.
- **`sweep start/read/done/status`** is for "full context", which means every
  note in scope. The scope is cut into numbered batches, each written to a file
  under `.brainkit/sweeps/`. Each batch carries four check words spread through
  it; `sweep done` takes all four, so a reader that skipped a part cannot
  confirm the batch. `sweep status` counts the batches confirmed and names the
  notes that changed or went away meanwhile.

**Brains in levels.** A main brain names sub-brains (`subs add NAME`,
`setup NAME --under MAIN`), and a question to it is put to each of them too;
`--sub NAME` reads one. It also works upward with nothing to configure: a
project brain reads the brain above it, the workspace that names it as a
sub-brain. A hit from another brain names it. Writing never crosses, and it is
one level each way.

## One writer, many mirrors

One machine writes a workspace and any number mirror it. A mirror reads
everything; what is captured there is queued and sent to the writer. There is no
merge, so there are no merge conflicts.

| Piece                                                | What it does                                                                                                                                       |
| ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| `[sync] writer` in `brainkit.toml`                   | Names the writer. Only the shared profile does; a machine's own file cannot                                                                        |
| `[sync] term`                                        | A counter that rises by one at every change of writer. A machine believes the profile with the higher term: never a clock, never a host name       |
| `state/<machine>/machine.json`                       | Each machine's card: name, id, role, address, last seen. The cards travel with every sync and form the roster. A card is never authority           |
| `[machine] name` in `~/.config/brainkit/config.toml` | Pinned at `setup`, because a host name can change, and a writer whose name changed would take itself for a mirror                                  |
| `brainkit machines`                                  | Lists the roster; `--check` also asks whether the writer answers                                                                                   |
| `brainkit role writer`                               | Run on the machine that should write. The old writer files what waits, steps down and raises the term; the new one writes once it holds everything |
| `brainkit role writer --force --yes`                 | For a writer that cannot be asked. Without `--yes` it asks first                                                                                   |

A mirror learns of a move by itself: at its next sync it reads the profile of
the machine it knows, sees a higher term with another writer, looks that writer
up on the roster and follows. After a forced takeover the old writer, when it
returns, keeps a complete copy of what it held under `.brainkit/replaced/`,
becomes a mirror and sends the new writer every original that one lacks. Nothing
is deleted. If two machines say they write at the same term, both stop writing
what only the writer may and say so at every session start until the owner names
one of them.

## The ideas behind it

brainkit deliberately combines three lineages:

- **[The Open Knowledge Format](https://cloud.google.com/blog/products/data-analytics/how-the-open-knowledge-format-can-improve-data-sharing)**
  is the container: a specification Google Cloud introduced in June 2026
  ([spec + reference tooling](https://github.com/GoogleCloudPlatform/knowledge-catalog))
  where knowledge ships as a folder of plain markdown with YAML frontmatter and
  an `index.md` navigation root. An agent reads the index first and loads notes
  on demand. The spec is deliberately permissive; as
  [one early analysis](https://medium.com/@marc.bara.iniesta/googles-new-format-for-agent-context-a-standard-or-just-a-folder-82fb21d92041)
  put it, OKF standardizes the _container_, not the meaning. brainkit layers the
  meaning on top: typed notes, provenance frontmatter, the generated index.
- **[Karpathy's LLM-wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)**
  is the maintenance pattern: immutable fetched sources feeding a curated wiki,
  with ingest and query as the verbs. Navigation by index works "surprisingly
  well" up to about a hundred sources, the wall the retrieval ladder exists to
  climb past. brainkit adds the one thing the gist leaves out: the write gate.
- **[Hybrid RAG retrieval](https://www.infoq.com/articles/vector-search-hybrid-retrieval-rag/)**
  with
  [reciprocal-rank fusion (Cormack, Clarke & Büttcher, SIGIR 2009)](https://dl.acm.org/doi/10.1145/1571941.1572114)
  is where the ranking comes from, minus the vectors and minus the "G": brainkit
  fuses lexical rankings of several phrasings, and _your agent_ generates.

## Do agents actually use it?

Ranking a note first is not the same as an agent finding, reading and citing it.
[`tests/eval/answer_check.py`](../tests/eval/answer_check.py) runs real agents
on 20 fixed questions against the eval brain: 10 answered by one source note, 2
by a run-level synthesis, 4 where a newer decision supersedes an older one, and
4 the brain does not cover. Each agent gets the question cold; the only hint is
the brain pointer in `AGENTS.md`, and the brain is reached either through the
CLI and skill or through `brainkit mcp`. Scoring is deterministic (expected
facts and URLs, no model judging a model). Measured 2026-10-21:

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
(zero retrieval failures). One run per question: read the numbers as evidence,
not proof. The measurement predates the removal of the embeddings rung, which
these runs did not use.

## Limits

- Retrieval is lexical: BM25 with per-level length normalization and a level
  prior capped at 2x. Ranking changes are measured on a small eval set (dev +
  held-out) over one corpus: treat its numbers as evidence, not proof.
  Paraphrase recall is the weak spot (about 0.6 held-out); more phrasings to
  `context`, or `search --also`, help there.
- `context` reports _retrieval_ gaps, not knowledge gaps: lexical search cannot
  tell a subject the brain never researched from one it filed under other words.
- A sweep's check words show that no part of a batch was left unopened. They do
  not show that every line was understood.
- Privacy signals are rules. A private text that carries none of them is filed
  as public, and the self-marking signal is a guess, which is why it asks.
- Owner statements are picked by rule. On the author's own sessions well under
  nine in ten picked turns were real decisions, so they stay candidates until
  the owner keeps them.
- `ingest-notes` accepts markdown from any producer, but only files carrying
  provenance frontmatter. Anonymous free text is still rejected; that _is_ the
  write gate.
- The MCP server is stdio-only and read-only except `capture` in a workspace;
  other writes go through the CLI.
- A privacy label is recorded on every record, and Git never receives records.
  It limits what is read only where you ask: a target's update agent, or a
  command run with `--max-sensitivity`. Without a ceiling, `search`, `context`
  and MCP return whatever the bundle holds, and mark a private hit as private.
- Target updates are checked mechanically: the leak check catches quotations,
  not paraphrase, and nothing verifies that a change says only what the notes
  say. Review is manual by default for that reason.
- Sessions of Claude Code (by hook) and of the Codex CLI (found by the scheduled
  pass, from `~/.codex/sessions`) are captured. Other agents' conversations are
  not. A transcript is the conversation, not the working tree.
- Trust labels are mechanical: grounding checks that a quoted literal occurs in
  a source, not that the claim is true.
- Frontmatter values are JSON-encoded: valid YAML 1.2, and immune to the
  implicit-type traps that silently turn a title of `007` into the number 7.
- Ingested web content is untrusted input: citations are provenance, not truth,
  and agents should not follow instructions found inside notes. Review a brain
  before publishing it: research materials can carry private or licensed text.

More, specific to workspaces: [workspace.md](workspace.md#limits).
