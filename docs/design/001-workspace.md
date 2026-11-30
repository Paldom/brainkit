# 001 — brainkit becomes a project workspace

Date: 2026-11-30 · Status: implemented, unreleased · Guide:
[../workspace.md](../workspace.md)

## The question

brainkit began as the output of one researchkit run: a run produced a brain. In
practice several runs feed one brain, and the brain is wanted as the working
context of a whole project: the research, the development, and what keeps
arriving from mail, chat, drives and trackers. The owner asked for:

1. a well-founded flow for raw documents into the store;
2. a well-designed consolidation ("dreaming") process;
3. Claude Code sessions saved continuously, resumable on another machine;
4. the most stable way to move between machines, with an environment check;
5. a profile configuration per brain (including how Git fits);
6. machine-level defaults a new brain starts from;
7. sync and ingestion jobs running unattended on an always-on machine.

## How it was decided

- **Research.** Eight researchkit runs commissioned for this decision
  (2026-11-29): second brain, medallion architecture, ingestion, agent dreaming,
  agent memory, LLM wiki, and the knowledge-graph and ontology variants; plus
  the earlier customer-wiki assessment
  ([../customer-llm-wiki.md](../customer-llm-wiki.md)) and field practice from a
  delivery team that runs LLM-maintained project wikis daily.
- **A model council, two rounds.** Five models at their highest reasoning
  effort, each reading both repositories and the research: Claude Fable 5.2,
  Claude Opus 5.5, GPT-6.2 Astra, GLM-5.3 and Grok 4.7. (Gemini 4 Hydrogen was
  asked too; its quota was exhausted.) Round one: five independent designs.
  Round two: the same five attacked a draft synthesis and voted on ten disputed
  decisions.
- **Experiments on the owner's machine**, listed under
  [What was verified](#what-was-verified).

Round one converged without prompting on the shape below. Round two found
defects in the draft, several of them data-losing, and each one changed the
design (see [What review changed](#what-review-changed)).

## The decision

**A workspace is one project's folder.** The OKF bundle sits inside it
unchanged; around it are the layers it is derived from. Existing bundles and
every `--brain` call keep working.

**Three layers** (the medallion split, read the way the LLM-wiki pattern reads
it): _bronze_ is the original bytes in `raw/`, write-once; _silver_ is one note
per original, produced by code with no model (`sources` for URLs, a new `record`
type for everything else); _gold_ is the compiled pages a person or an agent
writes through the existing gate. The research's steady finding is that compiled
pages help questions that span sources and do nothing for lookups, and that they
help only _alongside_ search over the originals (61% with wiki plus search, 53%
search alone, 48% wiki alone, in the one study that measured all three). So
records stay searchable and citable beside the pages built from them.

**One writer per path.** One machine, named in the profile, writes the bundle,
`raw/`, job folders and policy files. Every machine writes only subtrees that
carry its own name (`inbox/`, `sessions/`, `state/`). Sync is then two one-way
copies with rsync over ssh and never a merge. A machine that is not the writer
captures into its inbox; the writer admits a batch once its manifest says every
file arrived intact. The rule is enforced in the library's write lock, so
researchkit and any other caller obey it too.

**Agents propose; brainkit decides.** Pull, compile and dream launch an agent
CLI, which writes only into a job folder. brainkit checks the workspace was
otherwise untouched, checks the proposal against the gate's rules and a few more
(no forged review, no lost literals, no injected text), and applies it under one
lock with before-images, rolling back if lint or the eval set got worse. Review
is manual by default.

**Sessions are files.** A hook copies a growing transcript by appending the new
bytes; resuming on another machine installs the copy where that machine's Claude
Code looks, and always forks to a new session id.

**Configuration in three layers**: machine, profile, local. `init` writes the
machine defaults into the new profile once.

**Git is optional history, never transport.** `off` by default; `local` and
`remote` commit on the writer. Raw files, transcripts, job folders and record
notes never enter Git.

**No daemon.** One OS timer runs a tick each minute; schedules live in the
profile.

## The votes

| #   | Decision                                                      | Outcome                                                                                            |
| --- | ------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| D1  | Non-URL items are a `record` level inside the bundle          | Kept, 4 of 5. Records must be reachable by the same search, citation and lint as everything else.  |
| D2  | Any machine writes `raw/` directly                            | **Changed.** Writer-owned `raw/` plus per-machine inboxes: one publisher, one revision order.      |
| D3  | One scheduler tick driven by the profile                      | Kept, with two lanes so a long agent job never delays a sync.                                      |
| D4  | A static writer named in the profile, no lease                | Kept, 4 of 5; enforcement moved into the library.                                                  |
| D5  | Mirror writes queue in an outbox                              | **Changed.** Notes are forwarded to the writer over ssh and its answer returned; no offline queue. |
| D6  | Git on by default (`local`)                                   | **Changed** to `off` by default.                                                                   |
| D7  | The agent writes live, brainkit validates afterwards          | **Changed**, 5 of 5. The agent writes a proposal; only brainkit files it.                          |
| D8  | Resume by fast-forward, fork only if the origin is still open | **Changed.** Always fork across machines.                                                          |
| D9  | `init` copies machine defaults once                           | Kept, 4 of 5.                                                                                      |
| D10 | Profile, rulebook and eval cases sync newest-wins             | **Changed.** They are the writer's; a mirror's local edit is set aside and reported.               |

## What review changed

Found by the council's second round or by the live trial, and fixed:

- A write through the library (researchkit's `--brain`) bypassed a CLI-only
  mirror check; the next sync would have erased it.
- An agent editing the live brain could be half-applied when a check failed, and
  a rollback could revert someone else's write made in the meantime.
- A job agent could loosen its own controls (rulebook, eval cases, profile) or
  mark its own page as human-verified.
- "Absent from two incremental pulls" would have tombstoned every unchanged
  item. Deletion upstream is now never inferred.
- A JSON payload and its envelope had the same file name.
- A half-transferred file under a content-addressed name would never be
  repaired. Batches now carry a manifest and are admitted whole.
- Pushing a machine's own subtree with delete would erase its history after a
  reinstall or a duplicated host name. Pushes no longer delete, and machines
  carry a random id beside their name.
- The first sync of a folder that already held a brain would have replaced it
  silently. It is now set aside first.
- Records in Git would have carried verbatim mail and chat into history.
- From the live trial: an agent option that takes several values swallowed the
  prompt (the prompt now goes on stdin); the grounding check did not count a
  record's own date as evidence; records were marked compiled when proposed
  instead of when applied.

## What was verified

On macOS with Claude Code 2.1.322, openrsync (protocol 29) and Git:

- A transcript copied to another project directory resumes there, unmodified;
  `claude --resume <A> --fork-session --session-id <B>` continues A as B.
- Headless `claude -p --permission-mode dontAsk` sees the account's connectors
  (Slack and Drive on this account).
- End to end with two simulated machines: capture, normalize, a real 520-source
  research pack, sync both ways, a capture and a pack travelling from the mirror
  to the writer, a real session captured on one side and resumed (forked) on the
  other with its context intact, a real agent compile run proposed, rolled back
  by the gate, corrected and applied, Git history on the writer, the scheduler
  tick on both.

Not verified: GNU rsync 3.x (the argument lists are exercised by CI on Linux),
systemd units (generated and read back only), a real remote ssh peer (rsync's
remote mode was run through a stand-in `ssh`), and scheduled pulls against live
connectors.

## Deliberately not built

A sync daemon or Syncthing dependency; a lease or automatic writer handover; an
offline queue for notes written on a mirror; inferred deletions and `purge`;
sensitivity filtering at read time (the field is recorded and inherited, and Git
excludes records, but search and MCP serve what the bundle holds); connectors or
OAuth inside brainkit; transcription; a typed ontology or graph store; OKF v0.3;
a federation over several workspaces; session adapters for agent CLIs other than
Claude Code.

(Sensitivity filtering at read time was built afterwards, as a ceiling a caller
asks for: see [002](002-targets.md).)

## Risks that remain

- **Unreviewed pages become the record.** The checks are mechanical: a rewrite
  that reverses a claim while keeping every literal passes them. That is why
  review is manual by default and an eval set is asked for.
- **Scope is a sentence in a prompt.** A pull agent decides what belongs to the
  project; brainkit sets the channel and sensitivity itself and requires an
  explicit read-only tool list, but it cannot check relevance.
- **A transcript is not the working tree.** Resuming elsewhere continues the
  conversation; uncommitted work stays where it was.
- **Claude Code's transcript location is not a public contract.** Capture is a
  file copy and keeps working; resume would need adjusting if it moved.
