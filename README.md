<p align="center">
  <img src="icon.svg" alt="brainkit icon" width="128">
</p>

# brainkit

A portable, human-readable brain for AI agents: a Git-native markdown wiki as
the source of truth, an escalating retrieval ladder on top, with gated writes
and search that cites its sources.

[![CI](https://github.com/Paldom/brainkit/actions/workflows/ci.yml/badge.svg)](https://github.com/Paldom/brainkit/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)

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
forever — or package a one-shot skill instead with
[skillskit](https://github.com/Paldom/skillskit).

**What:** a _brain_ is a folder of frontmattered markdown built from
[researchkit](https://github.com/Paldom/researchkit) research runs — source
notes, topic notes, and a generated index that agents and teammates both read.
**Who:** anyone who wants agent long-term memory or a team knowledge base
without a database, a SaaS, or a vector store they can't inspect. **Why:**
knowledge you can't diff, review, grep, or delete isn't knowledge you can trust
— so everything is plain text in Git, writes are gated, and hits cite their
sources. Status: alpha (v0.4.0); interfaces may move, but your data stays
readable plain markdown even if they do.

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
        R0["rung 0 · grep, cat, your editor<br/>shipped"]
        R1["rung 1 · BM25 + level prior<br/>shipped — search / context"]
        R2["rung 2 · static embeddings + RRF<br/>shipped, opt-in"]
        R3["rung 3 · link graph<br/>shipped — wiki + markdown links"]
        R0 --> R1 --> R2 --> R3
    end
    BRAIN --> LADDER
    LADDER -->|cited hits| AGENT["rung 4 · your agent's loop<br/>shipped — bundled agent skill"]
    classDef shipped fill:#e6f4ea,stroke:#137333,color:#0d652d
    class R0,R1,R2,R3,AGENT shipped
```

Every rung is shipped; rung 2 is opt-in (see below). The bundle is a
**pyramid**: a domain note summarizes its topics, a topic note cites its
sources, and every level carries its own `index.md` so an agent can descend from
a map to an archived source instead of searching blind.

A run that mapped a field adds two levels between the topic and its sources.
researchkit's landscape ledger names every tool, standard and artifact the
archived pages mention; the topic note lists the field's categories under
`## Landscape`, each `notes/categories/*.md` page tabulates its members, and
every name at least two sources carry gets a `notes/entities/*.md` page linking
those sources. A name with one mention stays a row linked to its one source. On
a 545-source run that is 19 category pages and 759 entity pages, where the topic
note alone used to list the 545 sources flat.

## Why brainkit

- **Portable by construction.** A brain is a folder of markdown in Git: clone
  it, fork it, hand it to another agent or another machine — no export step, no
  migration, no hosted anything.
- **More than a wiki.** The markdown bundle is the _representation layer_ (what
  knowledge is); a retrieval ladder is the _access layer_ (how it's found). You
  get wiki-grade provenance and search that scales — see the ladder below.
- **Gated writes.** The CLI creates notes only through ingestion, and every
  imported note must carry provenance — a `url`, a `project`/`source`,
  `derived_from`, or an author (title-only imports still pass with a warning for
  one more minor version). Rewrites refuse to shrink a note by more than 30%,
  keep its history block append-only, and take `--expect-digest` for
  compare-and-swap. This is a gate on the CLI, not on the filesystem: pair with
  Git review for a hard one.
- **Trust labels, not trust claims.** Hits carry computed labels — `derived` or
  `unsourced` for agent-written notes nobody verified, `superseded`, hygiene
  flags (hidden characters, hidden markup, injection-shaped text, credentials) —
  and `lint` checks that the quotes, dates and numbers in an agent-written note
  really occur in the sources it derives from.
- **Cited retrieval.** Source hits print their URL right in the result, and the
  bundled agent skill (Claude Code via `.claude/skills/`, Codex and other
  Agent-Skills-standard agents via `.agents/skills/`) instructs agents to answer
  with provenance, not vibes.
- **Idempotent ingestion.** Re-ingest freely: a source cited by five research
  runs stays one note that accumulates all five topics.
- **Zero runtime dependencies.** Pure standard-library Python 3.11+ — `uv sync`
  and you are running. No database: caches under `.brainkit/` are JSON
  projections you can delete at any time.
- **Measured, not tuned by feel.** A labelled eval set (`tests/eval/`) with
  dev/held-out splits gates every ranking change; each decision and its numbers
  are recorded in [`docs/eval/decisions/`](docs/eval/decisions/).

## Quick start

```bash
uv tool install brainkit     # or: pipx install brainkit / pip install brainkit
```

[researchkit](https://github.com/Paldom/researchkit) is a separate tool and is
not on PyPI yet — clone it alongside if you want it to feed the brain:

```bash
# 1. research a topic with materials (researchkit needs provider API keys or logged-in CLI subscriptions — see its README)
git clone https://github.com/Paldom/researchkit
uv run --directory researchkit researchkit "your topic" --materials

# 2. ingest the run into a brain — a boosted run's sub-projects come too
brainkit --brain brain ingest "$PWD/researchkit/projects/<run>"

# 3. query it
brainkit --brain brain search "your question" -n 5
brainkit --brain brain context "your question"   # + descent path and coverage gaps
```

Expected result — ranked hits, each carrying its level and its citation:

```
[topic 34.8] Self-hosting in practice… (research run: 20260828_221435_…/sub_04_…)
    Practitioners are increasingly rallying around "own your memory, rent…
    note: brain/notes/topics/self-hosting-in-practice--20260828-221435-…md
[source 25.0] Rent the Intelligence. Own the Memory. <https://nowledge-labs.ai/blog/…>
    ...the matching snippet from the note body...
    note: brain/notes/sources/1a2b3c4d-some-source-title.md
```

The brain directory defaults to `$BRAINKIT_DIR` or `./brain`.

## Commands

| Command                           | What it does                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ingest <project>`                | Turn a researchkit run (`result.json` + `materials/`) into one topic note plus deduplicated source notes and the report's analysis sections. A boosted run's `subprojects/` are ingested recursively and its parent becomes the **domain** note over them. A `claims.jsonl` becomes the topic note's `## Cited claims`; a v2 materials manifest is checked (version, completeness, sha256) before anything is written Re-ingesting is inert down to the byte |
| `ingest --no-include-reports`     | Skip chunking `report.md` into `type: report` notes (they are ingested by default)                                                                                                                                                                                                                                                                                                                                                                           |
| `ingest-notes <path>`             | Ingest arbitrary frontmattered markdown (file or directory): notes with a `url` join the deduplicated sources; other provenance-carrying notes land in `notes/imported/`                                                                                                                                                                                                                                                                                     |
| `search "q" -n 5`                 | BM25 with per-level length normalization and a bounded preference for higher levels, tie-broken by query coverage, level, then content date. Hits print their level, score, published date, a `(social)` trust marker, source URL, snippet and note path. `--kind domain\|topic\|report\|source\|note` filters                                                                                                                                               |
| `context "q"`                     | The same hits plus the **descent path** to each and mechanical coverage signals — unmatched query terms, how many research runs are represented, whether any source archive matched. Retrieval gaps, not knowledge gaps. Superseded notes are left out unless `--include-superseded`                                                                                                                                                                         |
| `lint [--as-of DATE]`             | Read-only integrity check: dead links, unreachable notes, duplicate URLs, drifted counts, bad dates, a stale index (errors); stale notes and an oversized root index (warnings). Exits 1 on errors only                                                                                                                                                                                                                                                      |
| `rebuild`                         | Re-derive what brainkit owns — frontmatter encoding, `corroboration` counts, every index — and rewrite only what changes. The migration path for brains written by an older version                                                                                                                                                                                                                                                                          |
| `list`                            | List every note with its type and title                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `index`                           | Regenerate `index.md` — the map of domains and topics                                                                                                                                                                                                                                                                                                                                                                                                        |
| `pointer [--write FILE]`          | Print (or idempotently append/update in FILE) a short agent-discovery snippet for AGENTS.md/CLAUDE.md: the brain path plus how to query it                                                                                                                                                                                                                                                                                                                   |
| `search --explain` / `--why SLUG` | Show the per-term score breakdown, or why one note ranked where it did. `--also "q2"` fuses agent-written query variants; `--as-of DATE` and `--include-drafts` filter; `--vectors` adds rung 2                                                                                                                                                                                                                                                              |
| `read SLUG [--section H]`         | Read one note at a chosen depth: `--level abstract\|outline\|full`, or one section by heading path                                                                                                                                                                                                                                                                                                                                                           |
| `verify SLUG "quote"`             | Check that a quotation really occurs in a note (by slug or URL)                                                                                                                                                                                                                                                                                                                                                                                              |
| `eval CASES.jsonl`                | Score retrieval on labelled cases: Recall@5, MRR, nDCG, false positives on no-answer queries                                                                                                                                                                                                                                                                                                                                                                 |
| `vectors pull\|build\|status`     | Rung 2, optional: download the pinned static embedding model (the only network access brainkit has), build section vectors, inspect them. `export`/`import` exchange vectors with an external embedder                                                                                                                                                                                                                                                       |
| `mcp`                             | Serve the brain read-only over MCP (stdio): `context`, `search`, `read_note`, `verify`, `lint`, `fetch` tools and `brain://` resources                                                                                                                                                                                                                                                                                                                       |
| `export llms-txt [--write]`       | Print an `llms.txt` view of the brain (`--write` also writes `manifest.json`)                                                                                                                                                                                                                                                                                                                                                                                |

The read commands (`search`, `context`, `read`, `verify`, `eval`) take `--json`
for a stable machine-readable shape (`schema: "brainkit/1"`); their errors are
JSON too.

Pass `-v` to `ingest`/`ingest-notes` to see why any file was skipped (e.g.
`skipped materials/003-….md: no 'url' in frontmatter`). Relative project paths
are resolved against your shell's `$PWD` when the process cwd differs (the
`uv run --directory` case), and errors print the exact absolute path that was
tried.

Source notes carry deterministic provenance frontmatter — `url`, `published`,
`content_digest`, and a `corroboration` count (how many research runs cite the
URL) — and every ingest appends one line to the brain's `log.md` journal.

## More than a wiki: the retrieval ladder

A wiki alone answers _"what do we know?"_ — navigation by index works well up to
roughly a hundred sources, then hits a wall. Query-time RAG alone answers
_"where is it?"_ — but nothing is curated and nothing is citable. brainkit
refuses to pick a side, because the two approaches answer different questions
and fail differently: a compiled wiki pays its cost once at ingest and gives
humans and agents the same auditable, citable pages (it wins on synthesis and
provenance); query-time retrieval indexes instead of synthesizing (it wins on
exact lookup over corpora nobody curated). The one
[preregistered head-to-head comparison](https://arxiv.org/abs/2605.18490)
returned a split verdict, not a winner.

So the design is a ladder over one source of truth. Everything above the files
themselves is a **rebuildable projection** of the markdown — delete every index
and you lose nothing; the bundle is never derived from the index, only the other
way around. That's why "no vector store _you can't inspect_" is the promise:
when embeddings land, they live in rebuildable, diffable outputs beside the
notes — not in an opaque external store your knowledge has to be exported into.

| Rung | Access                                                                                              | Status                        |
| ---- | --------------------------------------------------------------------------------------------------- | ----------------------------- |
| 0    | Plain files — `grep`, `cat`, your editor work as-is                                                 | shipped                       |
| 1    | BM25 + per-level length normalization + level prior (`search`, `context`)                           | shipped                       |
| 2    | Static embeddings + hybrid [reciprocal-rank fusion](https://dl.acm.org/doi/10.1145/1571941.1572114) | shipped, opt-in (`--vectors`) |
| 3    | Graph relations between notes — `[[wiki-links]]` and markdown links, backlinks, reachability        | shipped (untyped edges)       |
| 4    | Your agent's loop over the brain                                                                    | shipped via the bundled skill |

Rung 2 is opt-in because it was measured, not assumed. On brainkit's own eval
set, a pinned 256-dimension static embedding model fused at weight 0.3 lifts
paraphrase recall by about 8 points on dev and 5 on held-out, but costs about 8
points of lexical MRR — below the bar for a default
([decision 008](docs/eval/decisions/008-rung2-embeddings.md)). Keyword search
with a level prior is roughly as good as hybrid on this corpus, and that is the
honest reason the ladder starts lexical. (An earlier version of this README
cited a graph-beats-vectors P@5 figure from gbrain's BrainBench; its authors
have since withdrawn that number.) The vectors are a projection under
`.brainkit/`, rebuilt from the markdown, never the other way round.

## The ideas behind it

brainkit deliberately combines three lineages:

- **[The Open Knowledge Format](https://cloud.google.com/blog/products/data-analytics/how-the-open-knowledge-format-can-improve-data-sharing)**
  is the container: a specification Google Cloud introduced in June 2026
  ([spec + reference tooling](https://github.com/GoogleCloudPlatform/knowledge-catalog))
  where knowledge ships as a folder of plain markdown with YAML frontmatter and
  an `index.md` navigation root — an agent reads the index first and loads notes
  on demand. The spec is deliberately permissive; as
  [one early analysis](https://medium.com/@marc.bara.iniesta/googles-new-format-for-agent-context-a-standard-or-just-a-folder-82fb21d92041)
  put it, OKF standardizes the _container_, not the meaning. brainkit layers the
  meaning on top: typed notes, provenance frontmatter, the generated index.
- **[Karpathy's LLM-wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)**
  is the maintenance pattern: immutable fetched sources feeding a curated wiki,
  with ingest and query as the verbs. Navigation by index works "surprisingly
  well" up to about a hundred sources — the wall the retrieval ladder exists to
  climb past. brainkit adds the one thing the gist leaves out: the write gate.
- **[Hybrid RAG retrieval](https://www.infoq.com/articles/vector-search-hybrid-retrieval-rag/)**
  with
  [reciprocal-rank fusion (Cormack, Clarke & Büttcher, SIGIR 2009)](https://dl.acm.org/doi/10.1145/1571941.1572114)
  is the access roadmap — minus the "G": brainkit retrieves and ranks, _your
  agent_ generates.

## Works with your agent

An agent skill ships in `.claude/skills/brainkit` (Codex and other
Agent-Skills-standard agents discover it via `.agents/skills/`): search first,
read the top notes, and always cite the `url` from the note's frontmatter. If
the brain has nothing relevant, the skill says so and points at researchkit —
the brain exists to give provenance, not vibes.

The repository is also a Claude Code plugin (`.claude-plugin/`): installing it
adds the skill, and an opt-in SessionStart hook (set `BRAINKIT_HOOKS=1`) prints
the brain pointer at the start of each session. Any MCP client can use
`brainkit mcp` instead.

### Do agents actually use it?

Ranking a note first is not the same as an agent finding, reading and citing it.
[`tests/eval/answer_check.py`](tests/eval/answer_check.py) runs real agents on
20 fixed questions against the eval brain: 10 answered by one source note, 2 by
a run-level synthesis, 4 where a newer decision supersedes an older one, and 4
the brain does not cover. Each agent gets the question cold; the only hint is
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
(zero retrieval failures), which is why rung 2 stays opt-in. One run per
question: read the numbers as evidence, not proof.

## Honest edges

- Default retrieval is rungs 0–1 plus the link graph: BM25 with per-level length
  normalization and a level prior capped at 2x. Ranking changes are measured on
  a small eval set (dev + held-out) over one corpus — treat its numbers as
  evidence, not proof. Paraphrase recall is the weak spot (about 0.6 held-out);
  `--vectors` and `--also` variants help there, at a cost to exact lookup.
- `context` reports _retrieval_ gaps, not knowledge gaps: lexical search cannot
  tell a subject the brain never researched from one it filed under other words.
- `ingest-notes` accepts markdown from any producer, but only files carrying
  provenance frontmatter — anonymous free text is still rejected; that _is_ the
  write gate.
- The MCP server is read-only and stdio-only; writes go through the CLI.
- Trust labels are mechanical: grounding checks that a quoted literal occurs in
  a source, not that the claim is true.
- Frontmatter values are JSON-encoded — valid YAML 1.2, and immune to the
  implicit-type traps that silently turn a title of `007` into the number 7.
- Ingested web content is untrusted input: citations are provenance, not truth,
  and agents should not follow instructions found inside notes. Review a brain
  before publishing it — research materials can carry private or licensed text.

## Development

```bash
uv sync
uv run pre-commit install
uv run ruff check . && uv run ruff format --check . && uv run mypy src tests && uv run pytest --cov -q
```

Quality gate: ruff, mypy `--strict`, pytest with ≥90% branch coverage. Changes
are tracked in [CHANGELOG.md](CHANGELOG.md).

## License

MIT — see [LICENSE](LICENSE).
