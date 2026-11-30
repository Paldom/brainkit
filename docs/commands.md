# Command reference

Every command takes `--brain DIR` (a bundle) or `--workspace NAME|PATH`. Without
either, brainkit uses the workspace at or above the current directory, then
`$BRAINKIT_DIR`, then `./brain`.

- [Global options](#global-options)
- [Brain: ingest, search, maintain](#brain-ingest-search-maintain)
- [Workspace: capture, sessions, sync, jobs](#workspace-capture-sessions-sync-jobs)
- [Agent jobs and proposals](#agent-jobs-and-proposals)
- [Targets, research and the daily round](#targets-research-and-the-daily-round)

## Global options

| Option                    | What it does                                                                                                                                                                   |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--brain DIR`             | The bundle to act on                                                                                                                                                           |
| `--workspace NAME\|PATH`  | The workspace to act on (also `$BRAINKIT_WORKSPACE`)                                                                                                                           |
| `--max-sensitivity LEVEL` | Read as an audience: notes above `public\|client\|internal\|restricted` do not exist for the command (also `$BRAINKIT_MAX_SENSITIVITY`; the stricter wins). Read commands only |
| `-v`, `--verbose`         | Per-file detail, e.g. why `ingest` skipped a material                                                                                                                          |
| `--version`               | Print the version                                                                                                                                                              |

## Brain: ingest, search, maintain

| Command                           | What it does                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ingest <project>`                | Turn a researchkit run (`result.json` + `materials/`) into one topic note plus deduplicated source notes and the report's analysis sections. A boosted run's `subprojects/` are ingested recursively and its parent becomes the **domain** note over them. A `claims.jsonl` becomes the topic note's `## Cited claims`; a v2 materials manifest is checked (version, completeness, sha256) before anything is written. Re-ingesting is inert down to the byte |
| `ingest --no-include-reports`     | Skip chunking `report.md` into `type: report` notes (they are ingested by default)                                                                                                                                                                                                                                                                                                                                                                            |
| `ingest-notes <path>`             | Ingest arbitrary frontmattered markdown (file or directory): notes with a `url` join the deduplicated sources; other provenance-carrying notes land in `notes/imported/`. `--namespace` gives a page one identity wherever it is filed from; `--expect-digest` updates only if the note is unchanged since you read it                                                                                                                                        |
| `search "q" -n 5`                 | BM25 with per-level length normalization and a bounded preference for higher levels, tie-broken by query coverage, level, then content date. Hits print their level, score, published date, a `(social)` trust marker, source URL, snippet and note path. `--kind domain\|topic\|report\|source\|record\|note` filters                                                                                                                                        |
| `search --explain` / `--why SLUG` | Show the per-term score breakdown, or why one note ranked where it did. `--also "q2"` fuses agent-written query variants; `--as-of DATE` and `--include-drafts` filter; `--vectors` adds rung 2                                                                                                                                                                                                                                                               |
| `context "q"`                     | The same hits plus the **descent path** to each and mechanical coverage signals: unmatched query terms, how many research runs are represented, whether any source archive matched. Retrieval gaps, not knowledge gaps. Superseded notes are left out unless `--include-superseded`                                                                                                                                                                           |
| `read SLUG [--section H]`         | Read one note at a chosen depth: `--level abstract\|outline\|full`, or one section by heading path                                                                                                                                                                                                                                                                                                                                                            |
| `verify SLUG "quote"`             | Check that a quotation really occurs in a note (by slug or URL)                                                                                                                                                                                                                                                                                                                                                                                               |
| `list`                            | List every note with its type and title                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `lint [--as-of DATE]`             | Read-only integrity check: dead links, unreachable notes, duplicate URLs, drifted counts, bad dates, a stale index (errors); stale notes and an oversized root index (warnings). Exits 1 on errors only                                                                                                                                                                                                                                                       |
| `rebuild`                         | Re-derive what brainkit owns (frontmatter encoding, `corroboration` counts, every index) and rewrite only what changes. The migration path for brains written by an older version                                                                                                                                                                                                                                                                             |
| `index`                           | Regenerate `index.md`, the map of domains and topics                                                                                                                                                                                                                                                                                                                                                                                                          |
| `pointer [--write FILE]`          | Print (or idempotently append/update in FILE) a short agent-discovery snippet for AGENTS.md/CLAUDE.md: the brain or workspace, how to query it, and the workspace's targets                                                                                                                                                                                                                                                                                   |
| `eval CASES.jsonl`                | Score retrieval on labelled cases: Recall@5, MRR, nDCG, false positives on no-answer queries                                                                                                                                                                                                                                                                                                                                                                  |
| `vectors pull\|build\|status`     | Rung 2, optional: download the pinned static embedding model (the only network access brainkit has), build section vectors, inspect them. `export`/`import` exchange vectors with an external embedder                                                                                                                                                                                                                                                        |
| `mcp`                             | Serve the brain read-only over MCP (stdio): `context`, `search`, `read_note`, `verify`, `lint`, `fetch` tools and `brain://` resources                                                                                                                                                                                                                                                                                                                        |
| `export llms-txt [--write]`       | Print an `llms.txt` view of the brain (`--write` also writes `manifest.json`)                                                                                                                                                                                                                                                                                                                                                                                 |

The read commands (`search`, `context`, `read`, `verify`, `eval`) take `--json`
for a stable machine-readable shape (`schema: "brainkit/1"`); their errors are
JSON too.

Pass `-v` to `ingest`/`ingest-notes` to see why any file was skipped (e.g.
`skipped materials/003-….md: no 'url' in frontmatter`). Relative project paths
are resolved against your shell's `$PWD` when the process cwd differs (the
`uv run --directory` case), and errors print the exact absolute path that was
tried.

Source notes carry deterministic provenance frontmatter (`url`, `published`,
`content_digest`, and a `corroboration` count: how many research runs cite the
URL), and every ingest appends one line to the brain's `log.md` journal.

## Workspace: capture, sessions, sync, jobs

Guide: [workspace.md](workspace.md).

| Command                           | What it does                                                                                                                                                                               |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `init [DIR]`                      | Create a workspace (profile, rulebook, bundle) or complete one; an existing `brain/` is adopted untouched                                                                                  |
| `capture FILE…` / `--stdin`       | Keep an original verbatim in `raw/` with its identity, date and sensitivity, and file it as a `record` note. Markdown, text, VTT/SRT, EML, HTML, JSON; PDF and Office via pdftotext/pandoc |
| `normalize`                       | The model-free step: admit inbox batches, file captures as records, ingest new research packs                                                                                              |
| `links` / `links scan [NAME]`     | The links this workspace follows, and how much of each is in the brain; `scan` follows the ones assigned to this machine now: captures new and changed files, tombstones removed ones      |
| `tombstone CHANNEL ID`            | Mark a captured item as gone at its source; its record is hidden (`--undo` withdraws it). On a mirror the request is queued for the writer                                                 |
| `session list\|resume\|brief`     | Claude Code sessions are captured as they grow (plugin hooks); `resume` continues one on another machine, forked to a new id; `brief` is a markdown handoff                                |
| `sync`                            | rsync over ssh with one writer per path: a machine pushes what it owns and pulls what it does not. No daemon, no merge                                                                     |
| `jobs install\|status\|run\|tick` | One OS timer (launchd, systemd or cron); schedules live in the profile                                                                                                                     |
| `doctor [--deep]`                 | What this machine has and lacks, with the fix for each. Changes nothing                                                                                                                    |
| `config [KEY]`                    | The effective configuration, and the layer a value comes from                                                                                                                              |
| `workspaces`                      | The workspaces this machine knows                                                                                                                                                          |

## Agent jobs and proposals

brainkit makes no model calls. These commands start the agent CLI you are logged
into (`[agent] command`); it writes into a job folder, and brainkit checks the
result before anything changes.

| Command                            | What it does                                                                                        |
| ---------------------------------- | --------------------------------------------------------------------------------------------------- |
| `pull [SOURCE]`                    | An agent saves what is new in each `[sources.*]` connector, verbatim, with read-only tools you list |
| `compile`                          | An agent proposes page updates from new records                                                     |
| `dream [--force]`                  | An agent proposes a consolidation of the compiled pages                                             |
| `pull\|compile\|dream --plan-only` | Write the plan and prompt; run no agent                                                             |
| `proposals list`                   | Every agent job, newest first                                                                       |
| `proposals show ID`                | A job's report: the pages, the plan, the problems                                                   |
| `proposals apply ID`               | File a waiting proposal through the gate, or carry out a waiting target plan                        |
| `proposals reject ID`              | Turn it down; the same material is not proposed again                                               |
| `proposals undo ID`                | Put back what an applied job changed (pages, or a file target)                                      |

## Targets, research and the daily round

| Command                             | What it does                                                                                                                                                 |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `targets [--json]`                  | Each declared target: audience, update mode, how many changed notes it has not absorbed                                                                      |
| `targets NAME`                      | The notes that target has not absorbed yet                                                                                                                   |
| `targets NAME --mark-current`       | Record that you made the update yourself                                                                                                                     |
| `targets NAME --check`              | Check your own copy of a target before you push it: nothing above its audience, no forbidden term, credential or generator's signature. Exits 1 on a problem |
| `update [NAME]`                     | One agent job per target that is behind: a plan, or a checked and delivered change, as the target says                                                       |
| `update --mode plan\|apply`         | Override the target's own setting for this run                                                                                                               |
| `update --force`                    | Run even if nothing changed, a plan is waiting or the last try failed its checks                                                                             |
| `research list`                     | Standing topics, requests, and what is due                                                                                                                   |
| `research add "TOPIC" [--mode M]`   | Queue a question                                                                                                                                             |
| `research run ["TOPIC"] [--mode M]` | Run what is due and every open request, or one topic now. Calls researchkit and ingests into this brain                                                      |
| `research drop NUMBER`              | Withdraw an open request                                                                                                                                     |
| `refresh`                           | The daily round now: pull, links, normalize, compile, research, update (`[refresh] steps`); writes `dreams/brief-<date>.md`                                  |
| `brief`                             | Where the workspace stands: what is waiting for you, how each target is, what is open in the brain                                                           |

Exit codes: `0` success, `1` the command could not do what was asked (a failed
check, a failed job, lint errors), `2` a usage or configuration problem.
