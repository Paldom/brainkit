# brainkit as a Customer LLM Wiki

How to run a per-customer "second brain" on brainkit: getting meeting
transcripts, memos, tickets, threads, documents and research into it on an
ongoing basis, querying it, improving it over time, and governing it. Covers
what works today (tested), what is missing, and what to build next.

Status: assessment and playbook, 2026-11-05. Based on a multi-provider research
run (researchkit `explore`, 3 sub-investigations, 10 providers each),
independent reviews of this repository by four models (GPT-6 Astra, Claude Fable
5.1, Grok 4.7, Kimi for Coding) and a hands-on test against brainkit 0.3.0.
Vendor and market claims are as reported by the research run and dated; re-check
them before a buying decision.

> **Update, 2026-11-30.** Much of the roadmap below now exists as
> [workspaces](workspace.md): verbatim capture with source identity and
> revisions, record notes with their own type and dates, converters for
> transcripts, mail and chat exports, a compile job with review, sensitivity
> recorded and inherited, scheduled jobs, and a gap hint that suggests capturing
> the missing source before public research. Sensitivity can now be enforced
> when reading (`--max-sensitivity`), and client-safe outputs are
> [targets](workspace.md#targets-what-the-brain-is-for) with an audience ceiling
> and a leak check. Still open from this assessment: filtering by fields at
> query time and feedback into eval cases. The commands in "What works today"
> describe 0.3.0; use `brainkit capture` in a workspace instead.

## The target: a governed, continuously enriched account context layer

The concept this document answers:

```mermaid
flowchart LR
    subgraph IN["Context in"]
        direction TB
        I1[Meeting transcripts and recordings]
        I2[Meeting memos]
        I3[Support issues]
        I4[Customer documents]
        I5[Slack, Teams, email]
        I6[Architecture and decisions]
        I7[Feedback, learnings, research]
    end
    W["Customer LLM Wiki<br/>curated customer context<br/>continuously enriched"]
    subgraph OUT["Context at work"]
        direction TB
        O1[Account team: SA + AE]
        O2[Specialists + delivery]
        O3[Product + engineering]
        O4[Approved AI agents]
    end
    IN --> W --> OUT
```

Constraints: it is a governed operating concept, not a product; it lives where
the account is approved to work (GitHub, Google Drive or another governed
repository); customer context must be reusable rather than trapped in a
hand-off.

## Verdict

**brainkit fits the middle box and the right-hand side well, and the left-hand
side poorly.**

- **Fits:** one Git repository per account holding plain markdown; gated,
  provenance-carrying writes; review via pull requests; cited retrieval
  (`context`, `search`, `read`, `verify`); read-only MCP for approved agents;
  supersession for decisions that change; a retrieval eval harness. This is the
  "compiled, reviewed, cited" layer the research identifies as the part that
  pays off.
- **Does not fit yet:** everything that turns raw customer material into notes.
  There are no format converters (PDF, DOCX, VTT, email, Slack exports, ticket
  JSON), no connectors or sync, no account-shaped note types, no PII redaction,
  no sensitivity filter and no compile step that turns a pile of transcripts
  into account, people and decision pages.
- **The non-obvious risk:** the write gate checks the _shape_ of provenance, not
  its truth or its audience. A transcript tagged `author: zoom` passes; a
  confidential document passes. Without a compile-and-review step, a per-account
  brain fed daily becomes a well-indexed dump of customer text that every
  approved agent can read in full. All four model reviews reached this
  conclusion independently.

Recommended stance: **adopt brainkit as the representation and retrieval layer
now, put a thin capture layer in front of it (scripts plus existing recorder
APIs), and add the roadmap items below in order.** Do not use Google Drive as
the source of truth for a brainkit brain: the write gate, compare-and-swap and
CI lint all assume Git, and a two-way Drive sync fights the generated indexes.
If an account only approves Drive, publish a read-only export there instead.

## What the research says a good customer wiki looks like

The research run converged on a three-layer design (details and sources in
[the research summary](#sources-and-method)):

1. **Immutable raw sources** in Git: transcripts, tickets, threads, documents,
   landed once, never edited, re-landed only when the upstream hash changes.
2. **Compiled pages** maintained by an LLM: account, people, systems, decisions,
   open questions. Every claim points back to the raw lines that support it.
3. **Retrieval and agents** over the compiled layer, with agent edits passing a
   human review queue before they count as knowledge.

Why compile at all: in LangChain's OpenWiki experiment (28 October 2026, 111
synthetic documents) a compiled wiki raised accuracy on _connected_ questions
from 0.10 to 0.52 and cut cost per correct answer from about $0.55 to $0.19,
while simple lookups were unchanged (0.84 vs 0.83). The valuable account
questions are the connected ones: _"what did we promise about SSO, and has
anything since contradicted it?"_ One synthetic experiment is evidence, not
proof.

### How that maps onto a brain

| Research layer         | brainkit today                                                        | Gap                                                        |
| ---------------------- | --------------------------------------------------------------------- | ---------------------------------------------------------- |
| Raw, immutable sources | `notes/sources/` (by URL) and `notes/imported/` (by origin path)      | No converters; no source-system id/revision; no tombstones |
| Compiled pages         | `type: subject` in `notes/subjects/`, `derived_from` ≥ 2 notes        | Nothing compiles them; agents write them by hand           |
| Claim → source lines   | `lint` grounding checks quotes, dates, numbers; `derived_digests`     | Per-note, not per-claim; no line locators                  |
| Decisions that change  | `supersedes` / `superseded_by`, checked by `lint`                     | No `effective_date`; conflicts are a writing convention    |
| Review queue           | Git pull requests; `verified` field; `status: draft` hidden           | PR volume will exceed what an account team reads           |
| Retrieval              | BM25 + level prior, opt-in vectors, link graph, descent via `context` | No filtering by account fields (`channel`, `participants`) |
| Agent access           | `brainkit mcp` (read-only, stdio), bundled skill, `pointer`           | No per-reader filtering                                    |
| Quality loop           | `eval CASES.jsonl`, `lint --gaps`, `answer_check.py`                  | No feedback capture, no query-miss log                     |

## Layout: one brain per account

```text
acme-brain/                      # a private GitHub repo, one per customer
├── AGENTS.md                    # `brainkit pointer --write AGENTS.md`
├── .github/workflows/brain.yml  # rebuild + lint gate (docs/git-workflow.md)
├── inbox/                       # drop zone: normalized markdown waiting for ingest
│   ├── meetings/
│   ├── tickets/
│   ├── threads/
│   └── docs/
├── raw/                         # optional: original payloads (VTT, JSON, PDF), never edited
├── eval/cases.jsonl             # account questions with known answers
└── brain/                       # the brainkit bundle (BRAINKIT_DIR)
    ├── index.md
    ├── log.md
    └── notes/{sources,imported,subjects,topics,reports,domains}/
```

One repository per customer is the isolation boundary: repository access _is_
the access control, and every agent pointed at it sees everything in it. The
research is blunt about why this matters: compiled pages do not inherit their
sources' permissions (Microsoft says the same of SharePoint knowledge bases),
and filtering after retrieval misses much of what a user may read. Within one
account, keep material with a narrower audience (internal debate about a
renewal, a contract) out of the shared brain or in a separate one.

## Getting context in

### What works today (tested on brainkit 0.3.0)

Any markdown file with provenance frontmatter can be ingested. A meeting memo
and a support ticket, as a recorder export or a small script would write them:

```markdown
---
title: "Acme kickoff call — 2026-11-04"
author: "granola:dpal"
source: "meeting:granola/8f3a2c"
published: "2026-11-04"
account: "acme"
channel: "meeting"
participants: ["Anna Kovacs (Acme CTO)", "Domonkos Pal (SA)"]
tags: ["kickoff", "databricks"]
---

# Acme kickoff call

## Decisions

- Unity Catalog is mandatory for all new pipelines; no hive_metastore.
- Target go-live for the churn model is 2027-01-31.

## Open questions

- Does Acme's Azure tenant allow serverless SQL warehouses?
```

```markdown
---
title: "Support ticket ACME-4411: serverless warehouse blocked by tenant policy"
author: "zendesk-export"
url: "https://acme.zendesk.com/agent/tickets/4411"
published: "2026-11-05"
account: "acme"
channel: "ticket"
---

Azure policy `deny-public-network` blocks serverless SQL warehouses. Workaround:
classic pro warehouse with private link until the policy exception is approved.
```

```bash
brainkit --brain brain ingest-notes inbox --namespace acme
# Ingested 2 notes (0 skipped)

brainkit --brain brain context "can acme use serverless sql warehouse"
# [source 4.2] Support ticket ACME-4411: serverless warehouse blocked …
#     note: brain/notes/sources/db17a62f-…md  <https://acme.zendesk.com/agent/tickets/4411>
# [note 1.2] Acme kickoff call — 2026-11-04  (… · unsourced)
#     § Acme kickoff call > Open questions

brainkit --brain brain search "go-live date churn model" -n 3
# [note 3.5] Acme kickoff call — 2026-11-04 [2026-11-04]
#     - Target go-live for the churn model is 2027-01-31.
```

What this shows:

- The ticket, which has a `url`, joins the deduplicated sources and is cited
  with its link. The meeting, which has no `url`, lands in `notes/imported/`.
- Custom fields (`account`, `channel`, `participants`) are preserved verbatim in
  the stored note, so nothing is lost while brainkit learns to use them.
- `--namespace acme` makes the import identity stable across machines and
  checkouts, so re-ingesting the same file updates one note.

Friction the test exposed, each a small fix (see the roadmap):

- The meeting is labelled `unsourced` and described as a "research run", because
  the trust model expects a web URL or a researchkit project.
- The gap hint suggests a public-web researchkit search. For private account
  questions that is the wrong move and should be suppressed or replaced.
- Stopwords ("can", "use") are reported as coverage gaps.
- `published` is the only date field; there is no `occurred` or
  `effective_date`, and no way to filter by `channel` or `account`.
- Frontmatter values must be single-line JSON-compatible values; multi-line YAML
  is rejected, so converters must emit it in brainkit's form.

### Per source: the convenient path

Every source follows the same contract: **normalize to one markdown file per
item, with a stable id, a content hash and provenance; drop it in `inbox/`;
ingest; commit; open a PR.** The table lists the least-effort way to get each
source there, based on the research findings (dates are as reported).

| Source                      | Least-effort capture                                                                                                                  | Notes from the research                                                                                                                                       |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Meeting recordings (vendor) | Fathom webhook (API and webhooks on the free plan) or Fireflies (documents re-delivery on edits) → small receiver → `inbox/meetings/` | Granola's API needs Business; its webhooks only report summary edits and never replay missed events. No recorder sends deletion webhooks: poll and reconcile. |
| Meeting recordings (native) | Teams/Meet transcript API → VTT → converter                                                                                           | Meet deletes transcript entries 30 days after the call; Teams needs an admin-enabled tenant control. Copy fast; retention is then yours.                      |
| Meeting recordings (local)  | `video-transcribe` skill or WhisperX → VTT/markdown with timecodes                                                                    | Diarization needs a Hugging Face token; one author saw faster-whisper int8 drop speech in 13 of 15 runs. Spot-check.                                          |
| Meeting memos               | Write them as markdown with the frontmatter above, or let an agent draft from the transcript with `derived_from`                      | A memo derived from a transcript should cite it, so the memo can be checked against it.                                                                       |
| Support tickets             | Scheduled export (Zendesk/Jira API) → one file per ticket, `url` = ticket link                                                        | Qualify ticket ids by subdomain; Zendesk has announced removing incremental APIs for third parties. Tombstone tickets that disappear.                         |
| Slack / Teams / email       | Read via official MCP servers for ad-hoc pulls; for sync, use native change APIs → one file per thread                                | MCP has no push and no deletion feed, so it cannot drive a sync. Gmail needs a full re-sync when its history id expires.                                      |
| Customer documents          | Drive/SharePoint export → PDF/DOCX → markdown converter → `inbox/docs/` with `url` = file link and revision id                        | Drive's `removed` can mean deleted _or_ access lost; treat both as "stop serving".                                                                            |
| Architecture and decisions  | Write ADR-style notes; when one replaces another, set `supersedes` and `superseded_by`                                                | Already fully supported; `lint` checks both directions.                                                                                                       |
| Research materials          | `researchkit "topic" --materials`, then `brainkit ingest <run>` (or `researchkit explore … --ingest brain`)                           | The native path: source notes are deduplicated by URL and counted for corroboration.                                                                          |
| Feedback and learnings      | A short note per retro or correction with `author` and `derived_from`; later a `brainkit feedback` verb                               | Each correction should also become an eval case (see below).                                                                                                  |

The receiver pattern that works in public use (a Granola-to-Git receiver
published 31 October 2026): verify the webhook signature, skip an already-seen
`event_id`, fetch the current note and transcript, and overwrite the markdown
only when `content_sha256` changes. Add a daily inventory sweep that lists
everything upstream and marks missing items, because every recorder studied
loses events or deletions somewhere. `gitwatch` can auto-commit a drop folder if
you want history without code.

### Assigning material to the right customer

A transcript in the wrong customer's repo is a data leak. The research's order
of trust:

1. An explicit CRM or account id at capture (calendar invite tag, recorder
   workspace, ticket organization).
2. A mapping a person has reviewed.
3. Email domains, only as supporting evidence; fuzzy domain matching produces
   false positives.

Anything ambiguous goes to a human. In practice: the receiver writes to a
quarantine folder outside every account repo when it cannot resolve the account,
and a person moves the file.

### Proposed frontmatter contract for account sources

brainkit already keeps unknown keys, so this can be adopted today and enforced
by `lint` later:

| Field            | Meaning                                                                       |
| ---------------- | ----------------------------------------------------------------------------- |
| `account`        | Account id, matching the repo                                                 |
| `channel`        | `meeting` \| `memo` \| `ticket` \| `thread` \| `email` \| `doc` \| `decision` |
| `source` / `url` | Provenance; `url` when there is a stable link                                 |
| `external_id`    | Source-system id, qualified (`zendesk:acme/4411`)                             |
| `revision`       | Upstream revision or edit timestamp                                           |
| `content_digest` | sha256 of the original bytes                                                  |
| `occurred`       | When it happened (meeting time, ticket opened)                                |
| `published`      | When it was captured (today the only date brainkit reads)                     |
| `participants`   | People present or on the thread                                               |
| `sensitivity`    | `internal` \| `customer-shared` \| `restricted`                               |
| `recording_url`  | Link back to the recording, if any                                            |

## Querying it

### People

The same three verbs serve everyone, CLI or agent:

```bash
brainkit --brain brain context "what did we promise about SSO"     # hits + descent path + gaps
brainkit --brain brain context "what did we promise about SSO" --budget 6000   # the evidence text
brainkit --brain brain read <slug> --section "Decisions"           # one section
brainkit --brain brain verify <slug> "Unity Catalog is mandatory"  # before quoting
```

- When wording does not match (paraphrase recall is the measured weak spot,
  about 0.6 held-out), add variants:
  `search "…" --also "sso saml okta" --also "single sign-on commitment"`. Two
  variants lifted recall from 0.72 to 0.84 on brainkit's eval.
- `--as-of 2026-10-01` answers "what did we know before that meeting".
- Superseded decisions are hidden unless `--include-superseded`, and labelled
  when they appear.

Useful standing questions for an account team:

- "Open questions from the last three meetings, and whether any was answered
  since."
- "Every commitment we made with a date, and its current status."
- "What does the customer's architecture look like today, and which decision set
  each part."
- "Who on the customer side cares about X, and what did they say."

The first two need compiled pages (below); raw retrieval only finds fragments.

### Agents

Approved agents get the brain through the bundled skill or MCP:

```bash
# Claude Code, per account repo
claude mcp add acme-brain -- brainkit --brain /path/to/acme-brain/brain mcp

# any repo an agent works in: tell it the brain exists
brainkit --brain brain pointer --write AGENTS.md
```

brainkit's own end-to-end check (20 questions, 2026-10-21) had Claude and Codex
consult the brain on 20/20 questions and handle every superseded decision
correctly, through both the CLI skill and MCP. The known failure: on questions
the brain did not cover, Codex answered from the web without saying so. For
customer work, instruct agents that an uncovered account question is answered
"not in the brain", not from the web.

Context cost matters: the research cites a naive MCP call returning 40
transcripts (about 325k tokens) cut to about 19k with server-side excerpting.
`context` already returns excerpts and a descent path rather than whole notes;
keep agents on `context` → `read --section`, not bulk reads.

## Improving it over time ("training")

Nothing here changes model weights. A customer brain gets better through three
things: compiling raw material into pages, reviewing those pages, and measuring
retrieval against real questions.

### 1. Compile: raw material into account pages

After each ingest batch, an agent (Claude Code or Codex with the brainkit skill)
updates a small set of `type: subject` pages from what changed:

| Page             | Holds                                                              |
| ---------------- | ------------------------------------------------------------------ |
| `account-acme`   | Who they are, goals, current engagement, key dates, the people map |
| `people-…`       | One page per stakeholder: role, concerns, aliases, what they said  |
| `system-…`       | Their architecture, one page per major system                      |
| `decision-…`     | ADR-style; `supersedes` the decision it replaces                   |
| `commitments`    | Every promise with date, owner and status                          |
| `open-questions` | Unanswered questions and where they were raised                    |

Rules the bundled skill already teaches and that matter more here:

- **Extend, don't create.** Update the existing page; add a history line.
- **Every claim cites the note it came from** (`derived_from`), and `lint`
  checks that quoted literals, dates and numbers really occur there.
- **Record contradictions, don't resolve them.** Two values with dates and
  sources, marked `Status: Disputed`, until a person decides.
- **Keep audiences apart.** Do not compile internal-only material into a page
  the customer-facing team shares.

Today an agent does this by hand with `ingest-notes`; `--expect-digest` prevents
two agents overwriting each other. A `brainkit compile` verb that lists what
changed since the last compile and emits page stubs is roadmap item 5.

### 2. Review: the human gate

- Every ingest-and-compile batch is one pull request. The CI gate from
  [`git-workflow.md`](git-workflow.md) checks that `rebuild` changes nothing and
  `lint` passes.
- The account owner (SA or AE) reviews **compiled pages**, not raw transcripts.
  Raw sources need only the account assignment and sensitivity checked. This is
  what keeps PR volume readable.
- A reviewer marks a page checked with
  `verified: [{"by": "human:<id>", "at": "…"}]`; unverified agent-written pages
  carry the `derived` label and lose the ranking bonus.

### 3. Measure: account eval cases

Keep `eval/cases.jsonl` per account and run `brainkit eval eval/cases.jsonl` in
CI. Cases worth writing, from the research:

- stakeholder aliases ("Anna", "A. Kovacs", her email),
- historical decisions (what was decided before a supersession),
- conflicting commitments,
- questions the brain cannot answer (it must say so).

Every correction from a user becomes two things: a reviewed page change and a
new eval case. `lint --gaps` lists what the brain is thin on.

### Staleness

Unchanged source text does not prove a fact is still true. Set `stale_after` on
volatile pages (pricing, team, timelines) and let `lint` warn. The research
reports a 490-page agent-maintained wiki that still had about 30 stale pages
marked authoritative despite a 20-check linter; budget a periodic human pass.

## Governance

| Concern              | What to do with brainkit                                                                                                     |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Isolation            | One private repo per account; never a shared multi-customer brain                                                            |
| Access control       | Repo permissions are the ACL. MCP serves the whole brain to whoever runs it                                                  |
| Approved agents      | Only configure MCP or the skill in approved agent runtimes; log their use outside Git (Git records no reads)                 |
| PII                  | Redact before ingest; brainkit only flags credential-shaped secrets today. Automated detection never catches everything      |
| Recording consent    | All-party consent jurisdictions (e.g. California) apply; check each recorder's training and retention terms before use       |
| Deletion / retention | A deleted source must be chased through compiled pages, indexes, Git history and every clone. Plan for it; it is never cheap |
| Signed history       | Sign commits so the history says who vouched for what                                                                        |

Deletion deserves a plan up front: a source removed upstream gets a tombstone,
the compiled pages that `derived_from` it are flagged (`lint`'s
`stale-derivation` mechanism is the basis), and true erasure needs a history
rewrite that still leaves copies in clones. Keep raw recordings out of the repo
where possible (link with `recording_url`) to shrink what must be erased.

## Roadmap for brainkit

Synthesized from the four model reviews and the research; ordered by how much
each item unblocks the use case. Effort is relative (S, M, L).

| #   | Feature                               | Design                                                                                                                                                                                      | Effort |
| --- | ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------ |
| 1   | Account-aware provenance              | Treat `source`/`external_id` as first-class provenance (no `unsourced` label, no "research run" wording); read `occurred`; `lint` checks the contract above when `account` is set           | S      |
| 2   | Private-brain mode                    | A brain-level setting that suppresses the public-web researchkit gap hint and drops stopwords from coverage signals                                                                         | S      |
| 3   | Field filters                         | `search`/`context` `--where channel=meeting --where account=acme`, also on MCP                                                                                                              | S      |
| 4   | Converters                            | `brainkit convert` for VTT/SRT (speaker turns and timecodes as `## [hh:mm]` sections), EML, Slack export JSON, ticket JSON; stdlib only. PDF/DOCX via an optional extra or external tool    | M      |
| 5   | Compile verb                          | `brainkit compile --since <ref>` lists notes changed since the last compile, grouped by account page, and emits stubs with `derived_from` for an agent to fill                              | M      |
| 6   | Sensitivity and PII hold              | `sensitivity` field; `status: hold` hidden like `draft`; a denylist file and pattern lint for emails, phones; `mcp --max-sensitivity`                                                       | M      |
| 7   | Tombstones and revision-aware updates | An upstream deletion marks the note `tombstoned` and flags derived pages; an update keyed by `external_id` + `revision` replaces the body even when shorter (today the fuller capture wins) | M      |
| 8   | Feedback into eval                    | `brainkit feedback "<question>" --expect <slug>` appends a case to `eval/cases.jsonl`; a query-miss log for `context` calls with no confident match                                         | S      |
| 9   | Watch / sync                          | `brainkit watch inbox/` for a drop folder; connector receivers stay outside brainkit (they need credentials and network)                                                                    | M      |

Deliberately out of scope for brainkit itself: audio transcription, OAuth
connectors and webhook receivers. They need credentials, network access and
dependencies; brainkit's value is the zero-dependency, inspectable layer they
write into. Ship them as separate small tools or agent skills that emit the
frontmatter contract.

## Alternatives and how they relate

No head-to-head benchmark of account wikis exists; roles below are from each
product's documented design (as of the research date).

| Option                  | Role                                                                  | Relation to brainkit                                                                                           |
| ----------------------- | --------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Basic Memory 1.0        | Markdown wiki with MCP tools, hybrid search, diff review queue        | Closest DIY peer; exports OKF bundles (`bm okf export`), so interop via `ingest-notes` is plausible (untested) |
| Graphiti, Cognee, mem0  | Graph and temporal memory; Cognee records which conflicting fact wins | Possible derived layers over the markdown; not a source of truth                                               |
| Khoj                    | Search and chat over a vault                                          | Query UI only; no compiler                                                                                     |
| Letta                   | Git-versioned memory for one agent                                    | Single-agent, not a team wiki                                                                                  |
| Glean                   | Enterprise search with connectors                                     | Buy option; no list price; solves connectors, not compiled pages                                               |
| Notion AI, M365 Copilot | Workspace-bundled AI                                                  | Easy to buy; deletion and retention terms need scrutiny                                                        |

Packaged products are easier to buy, but none solves the hardest problem: a
compiled page does not inherit its sources' permissions. DIY on brainkit gives
diffable history, plain-file portability and your own review queue, and in
exchange you own the permission boundary, the deletion chain and the access
logs.

## A day in the life (target state)

1. **After a customer call**, the recorder webhook drops
   `inbox/meetings/2026-11-04-acme-kickoff.md` into the Acme repo; a scheduled
   job runs `ingest-notes` and opens a PR.
2. **The compile agent** reads the diff, updates `account-acme`, `commitments`
   and `open-questions`, and pushes to the same PR.
3. **The SA reviews** the compiled page changes (not the transcript), marks them
   `verified`, merges.
4. **Next morning**, the AE asks their agent "what's still open with Acme before
   Thursday's call?"; the agent runs `context`, reads `open-questions`, verifies
   quotes and answers with links to the meeting and the ticket.
5. **A delivery engineer** joining the project asks "why no serverless
   warehouses?" and gets the ticket, the Azure policy and the decision that
   superseded the original plan.
6. **A wrong answer** becomes a `brainkit feedback` case and a page fix in the
   next PR; CI's `eval` keeps it from regressing.

Today steps 1, 2 and 6 are manual or scripted outside brainkit; 3 to 5 work as
written.

## Sources and method

- Research run: `researchkit explore` (harness preset; Claude, Codex, Gemini,
  Grok and Kimi CLIs plus API search providers), 2026-11-05, three
  sub-investigations: capture and ingestion; compiling, querying and improving;
  governance and build-vs-buy. The super-summary and sub-reports (with full
  citation lists) are kept locally under `.local/research/20261105_180933_…/`
  and are not committed.
- Model reviews of this repository via `acpx` (GPT-6 Astra, Claude Fable 5.1
  with 1M context, Grok 4.7, Kimi for Coding), same prompt, read-only; kept
  under `.local/acpx/`.
- Hands-on test: brainkit 0.3.0, a scratch brain with one meeting memo and one
  ticket, commands and output as shown above.

Key external references (from the research run):

- [Karpathy: LLM wiki gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- [Basic Memory](https://github.com/basicmachines-co/basic-memory)
- [Memory systems vs. RAG preprint (arXiv 2610.34073)](https://arxiv.org/abs/2610.34073)
- [Granola webhooks](https://docs.granola.ai/webhooks),
  [Fathom developer FAQ](https://developers.fathom.ai/faq),
  [Fireflies webhooks](https://guide.fireflies.ai/articles/4539113610-how-to-integrate-webhooks-with-fireflies),
  [Otter public API](https://help.otter.ai/hc/en-us/articles/36130822688279-Otter-ai-Public-API)
- [Your meeting tool shouldn't own your transcripts](https://aaronmakelky.com/blog/your-meeting-tool-shouldnt-own-your-transcripts)
- [Permission-aware retrieval, incl. lexical search](https://dev.to/izgorodin/can-a-user-retrieve-information-outside-their-permissions-including-through-the-lexical-search-115m)
- [GitHub: removing sensitive data from a repository](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository)
- [Notion AI security practices](https://www.notion.com/help/notion-ai-security-practices)
- [Cognee: you pick which fact wins](https://www.cognee.ai/newsroom/you-pick-which-fact-wins)
- [Graphiti overview](https://help.getzep.com/v4/graphiti/getting-started/overview)
