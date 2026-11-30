# 002 — the brain keeps its targets current

Date: 2026-11-30 · Status: implemented, unreleased · Guide:
[../workspace.md](../workspace.md#targets-what-the-brain-is-for) · Builds on
[001](001-workspace.md)

## The question

[001](001-workspace.md) made the brain a project's working context. The owner
then asked what the context is _for_:

```text
raw  ──ingest──▶  wiki  ──an agent works──▶  target(s)
```

1. Targets: one or several outputs per project (repositories, a document, an
   article, a video, a tutorial), tracked in the configuration.
2. A running project keeps working from new information and researches on its
   own from time to time, in whichever mode fits.
3. A daily refresh that keeps the targets current, with two options: only a plan
   of what needs updating, or the updates themselves.
4. Updates made under the owner's own username and token, with no agent named.

## How it was decided

- **Research.** One time-boxed researchkit run on this exact question
  (2026-11-30, three sub-investigations: how tools model targets and provenance;
  identity, credentials and attribution; scheduled self-research, safety and
  failure bounds).
- **Field practice** from a delivery team that runs LLM-maintained project wikis
  daily and judges them by their outputs.
- **An independent review** of the finished code by a second agent that had not
  seen the design: twelve defects, eleven reproduced. Each changed the code (see
  [What review changed](#what-review-changed)).
- **Live trials**, listed under [What was verified](#what-was-verified).

The research's main finding shaped everything below: the setups that work put
their controls in mechanisms a model cannot talk its way past. Instruction files
and agent settings were reported as ignored or leaky in all three
sub-investigations.

## The decision

**A target is a declared output** (`[targets.<name>]`): what it is, where it
lives (a `[repos.*]` entry with `paths`, or a file or folder), the `audience` it
is for, and whether its update is a `plan` or is applied.

**A target is behind when a note its audience may see is new or changed.** The
change of a hash only starts a job; the agent decides whether it matters, and
"No update needed." settles the target. Nothing runs when nothing changed.

**The agent never touches the target.** It edits a working copy (for a
repository, a detached worktree, so the owner's checkout and branches are never
involved). brainkit checks the change and delivers it. In plan mode the working
copy is read-only for the agent and discarded whatever it did: plan-only is a
property of the mechanism, not of the prompt.

**The agent is confined by path.** Its tool rules name two folders, its job
folder and the working copy, and nothing else on the machine. The copies the
workspace guard keeps are held outside both.

**The audience is a ceiling, enforced twice.** The agent reads the brain through
`--max-sensitivity`, so more sensitive notes do not exist for it, and a page is
as sensitive as the most sensitive note it was compiled from. Before delivery
the change, its summary and its file names are compared with every note above
the ceiling (eight words in a row) and with the target's `forbid` terms. A label
brainkit does not know counts as the most restricted one.

**What is checked is the files, and what is delivered is what was checked.** A
diff is never parsed, and the commit holds exactly what was staged when the
checks ran.

**brainkit commits, as the owner.** The agent has no Git. The commit uses the
repository's own identity, or `[identity]`, whose token is named by environment
variable and never stored. A generator's signature is left out of the message,
refused in a changed file, and looked for on the finished commit before the
push, because a hook may have added one.

**One rolling pull request per target**, on `brainkit/<target>`, continued while
it holds something the base lacks and never rebased or force-pushed, so the
owner's pushes survive. An update builds on a branch of the remote, never on a
local one. `pr = "draft"` and plan mode are the cautious settings; naming the
base branch delivers straight to it.

**A delivery that did not arrive is a failure.** Nothing is recorded as done,
the commit is parked under `refs/brainkit-kept/`, and no branch of the owner's
is moved.

**The owner's edits win.** The next update's agent is shown how the owner
changed what the last one wrote, keeps their version and writes the rest the
same way.

**Research is budgeted.** Standing topics re-run on an interval; requests (from
the owner, or from an update agent that found the brain short) wait for the
owner unless `auto` is set; a pass starts at most `max_runs` runs, each under a
timeout.

**One switch.** `[refresh] mode = "plan" | "apply"` decides whether the daily
round proposes or does. Each round ends with a brief of what waits for the
owner.

## What research changed

| Finding                                                                     | What it changed                                                                                                    |
| --------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| Instructions do not enforce a posture; permissions do                       | Plan mode discards the working copy; the commit is read back after hooks ran; the ceiling is in the read path      |
| Planted instructions spread through agent and rules files                   | An update may not change `AGENTS.md`, `CLAUDE.md`, CI or hook configuration unless `paths` names the file outright |
| Draft-only pull requests are the common safe default for doc agents         | `pr = "draft"`                                                                                                     |
| Bots that rebase over human pushes lose trust; bots that stop go stale      | The rolling branch is continued from whatever is on it; nothing is force-pushed                                    |
| Sensitivity labels do not follow reworded content                           | The agent is kept from the notes, not only checked afterwards; the leak check is documented as quotation-only      |
| Committing as the owner removes the approval gate that a bot identity gives | `[identity]` supports a separate machine user; the trade-off is in the guide                                       |
| Empty scheduled runs are most of the cost                                   | No job without a change; no second plan for the same changes; no blind retry after failed checks                   |
| A changed hash does not prove a material change                             | The agent judges materiality; "No update needed." marks the notes as absorbed                                      |

## What review changed

| Found                                                                                          | Now                                                                                                         |
| ---------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| The guard's copies of every authored page sat in the update agent's own job folder             | They are kept under `.brainkit/guard/`, outside what the agent can read                                     |
| Bare tool names pre-approved file access on the whole machine (confirmed against the real CLI) | Every agent job gets path-scoped rules; plan mode has no write rule for the working copy                    |
| Text could be hidden from the checks through `git diff` (attributes, a NUL byte, odd lines)    | Added text is read from the files; `.gitattributes` is a protected file                                     |
| The commit message and pull-request text were never checked                                    | The summary and the file names are checked with the change; note ids stay in the job folder                 |
| A misspelt label, an oddly written `derived_from` or a same-batch page lost its sensitivity    | Unknown labels rank highest; references are normalized; a batch is settled as a whole; a label is kept      |
| A move, or a file the `check` command wrote, reached the commit unseen                         | Rename detection is off; a check may change nothing; the commit is exactly the staged change                |
| A failed push counted as done, and the fallback moved the owner's branch                       | It is a failure; the commit is parked in its own ref namespace; local branches only move forward            |
| A file target could overwrite the owner's concurrent edit; `undo` overwrote later edits        | Changes are measured against the copy's starting point; drift stops delivery and undo                       |
| The push token was in the environment of the agent, hooks, `check` and researchkit             | It is removed everywhere but the push and `gh`                                                              |
| The MCP index resource listed pages hidden by the ceiling                                      | It is not served under a ceiling                                                                            |
| With no known default branch, an update was built on whatever the owner had checked out        | The base is always a branch of the remote; otherwise the target asks for `base`                             |
| Only check failures were remembered; plans piled up; a failing topic took every round          | Any failure after an agent ran is remembered; one waiting plan per target; a tried topic waits its interval |

## What was verified

On the owner's machine, 2026-11-30, with the default agent
(`claude -p --permission-mode dontAsk`) and a throwaway repository with a local
bare remote:

- A repository target in apply mode: two documentation files updated from one
  client-level meeting record in 44 seconds, committed as the repository's own
  Git user, pushed to `brainkit/docs`; the commit carried no agent name, the
  owner's checkout stayed on its branch, and the worktree was removed.
- A restricted record in the same brain did not reach the change, the plan or
  the agent: its plan states the client-level record is the only note the brain
  holds for that audience.
- A file target in plan mode produced a plan with questions for the owner;
  `proposals apply` carried it out and wrote the file.
- `--max-sensitivity client search` did not return the restricted record; the
  same search without a ceiling did.

- `brainkit research run` called researchkit, which ingested 21 sources into the
  trial workspace and kept the pack under `raw/research/`; both targets then
  showed the new notes as not yet absorbed. A run that found no sources was
  reported as failed, with researchkit's own reason.
- The agent's reach, measured with three small probes: with bare tool names it
  read and wrote a file outside its folders; with the path-scoped rules both
  were denied, its job folder stayed writable, and a folder given read-only
  could not be written.

- The same trial again under the path-scoped rules. Given nine new research
  notes, the agent read six through the ceilinged CLI and changed nothing
  ("background research records no decision"): both targets settled without a
  commit. Given a new decision record, it edited two files in the working copy;
  the commit was pushed onto the open rolling branch as the owner, with no note
  id, agent name or restricted figure in it.

Not verified live: a pull request on GitHub (the trial remote was local; `gh` is
exercised by tests with canned replies) and a token-authenticated push.

## Deliberately not built

- Auto-merge, and trust that grows with merged pull requests.
- Publishing to platforms (LinkedIn, a CMS, a video tool). A target is files;
  what posts them is someone else's job.
- A disclosure trailer option. A project that requires one gets plan mode and
  the owner's own commit.
- Minting GitHub App tokens. `token_env` accepts one that something else minted.
- Per-claim provenance for targets. The job folder records which notes a change
  was planned over and which ones the agent says it rests on (`sources.md`).
  They are kept out of the commit on purpose: a note id can name a client.
- Pull requests on anything but GitHub.

## Risks that remain

- The confinement is Claude Code's. Another agent CLI needs the equivalent in
  `[agent] args_update`, and so do your own `args_<job>` for Claude Code: a bare
  tool name there reopens the whole machine.
- An agent could still write to a target directly if its CLI let it; brainkit's
  guard watches the workspace, not your repositories.
- A closed pull request whose branch is kept comes back with the next update.
  Delete the branch to drop it.
- A reworded secret passes the leak check. Review what goes public.
- A change is checked for form, not for truth.
- Under the owner's own account the owner cannot approve the pull request, and
  branch protection cannot tell the two apart.
