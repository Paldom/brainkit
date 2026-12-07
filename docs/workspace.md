# Workspaces: a project's second brain

A _brain_ used to be the output of one research run. A **workspace** is the
folder a whole project lives in: every research run, the project context that
keeps arriving (meetings, chat, mail, documents, tickets), the agent sessions in
which the work was done, and the brain compiled from all of it. It moves between
your machines, and scheduled jobs keep it current.

Nothing about a plain bundle changed: `brainkit --brain DIR …` works exactly as
before, and a workspace's bundle is an ordinary Open Knowledge Format bundle.

For why it is built this way, see the design records:
[workspaces](design/001-workspace.md), [targets](design/002-targets.md),
[links and privacy](design/003-links-and-privacy.md).

## Contents

- [The shape](#the-shape)
- [Start one](#start-one)
- [Getting material in](#getting-material-in)
- [Linked context: other projects and folders](#linked-context-other-projects-and-folders)
- [Sessions that follow you](#sessions-that-follow-you)
- [Two machines](#two-machines)
- [Jobs that run by themselves](#jobs-that-run-by-themselves)
- [Agent jobs: pull, compile, dream](#agent-jobs-pull-compile-dream)
- [Targets: what the brain is for](#targets-what-the-brain-is-for)
- [Research on a schedule](#research-on-a-schedule)
- [The daily round](#the-daily-round)
- [Configuration](#configuration)
- [Git](#git)
- [Checking a machine](#checking-a-machine)
- [With researchkit](#with-researchkit)
- [Limits](#limits)

## The shape

```text
acme/                          one workspace per project
├── brainkit.toml              the profile: policy, no secrets          writer
├── RULES.md                   the rulebook every agent job reads       writer
├── brain/                     the bundle: index.md, log.md, notes/     writer
├── raw/                       originals, write-once                    writer
│   ├── <channel>/<item>/      a payload and its envelope per revision
│   └── research/<run>/        researchkit packs
├── dreams/<job>/              agent-job plans, proposals, changesets   writer
├── dreams/brief-<date>.md     what a daily round did and left waiting  writer
├── eval/cases.jsonl           questions with known answers             writer
├── inbox/<machine>/           what a machine captured, awaiting the writer
├── sessions/<machine>/        agent session transcripts
├── state/<machine>/           job status, cursors, receipts
└── .brainkit/                 this machine only: local.toml, locks, caches
```

Three layers, in the order material moves through them:

| Layer      | Where                                          | Written by                                   | Promise                                                             |
| ---------- | ---------------------------------------------- | -------------------------------------------- | ------------------------------------------------------------------- |
| **Bronze** | `raw/`                                         | `capture`, `ingest`, pulls                   | The original bytes, never edited. A new revision is a new file.     |
| **Silver** | `brain/notes/sources`, `brain/notes/records`   | `normalize` and `ingest`, with no model      | One searchable, citable note per original. Rebuildable from bronze. |
| **Gold**   | `brain/notes/subjects`, `brain/notes/imported` | a person or an agent, through `ingest-notes` | Compiled pages. Every one names the notes it was derived from.      |

A `record` is the new note type for project context: a meeting transcript, a
chat thread, an email, a ticket, a document. It is evidence in the same way an
archived web source is, identified by its id in the system it came from instead
of by a URL, and it ranks and is cited like a source.

**One writer per path.** Exactly one machine, the _writer_ named in the profile,
writes everything marked "writer" above. Every machine writes only the subtrees
that carry its own name. That is why moving between machines never needs a
merge: a machine pushes what it owns and pulls what it does not.

Code repositories are not copied in. The profile lists them, each machine says
where its checkout is, and agents working in those repositories read the same
brain (see [Start one](#start-one)).

## Start one

The short way is one command, and it is the one an agent runs when you say "set
up a brain for this project":

```bash
cd ~/git/api
brainkit setup                       # name = the folder's; or: brainkit setup acme
```

It creates the workspace beside the code (`~/brains/api`, never inside a
repository), links this repository to it on this machine, creates a `drop/`
folder, and installs the background timer. In a workspace it creates, new
material is private (`[intake] sensitivity = "restricted"`) and page drafting is
on, with drafts waiting for your approval. It is safe to run again, takes
`--repo PATH` for every repository of the project, and `--no-timer` to leave the
scheduler alone.

On a second machine, join the workspace that exists, do not create another:

```bash
brainkit setup acme --join mini.tailnet.ts.net:brains/acme
```

`--join` copies the profile from the other machine (so both agree who the writer
is), records where the peer is in this machine's `.brainkit/local.toml`, and
syncs.

`setup` refuses when going on would need your decision:

- the repository's own instructions point at a workspace that is not on this
  machine (creating one here would be a second, separate brain: use `--join`);
- a workspace with the folder's name already exists and this repository is not
  linked to it (say `brainkit setup <that name>` if it is the same project, or
  give this one a name of its own);
- the repository has a `brain/` of its own (move it to become the workspace's
  brain first, or the repository would start answering from an empty one);
- the workspace would land inside a Git checkout.

Nothing can tell that a project already has a brain on a machine this one has
never heard of. When you set up a second machine, join.

The long way, piece by piece:

```bash
brainkit init ~/brains/acme          # profile, RULES.md, an empty bundle, raw/
cd ~/brains/acme
brainkit doctor                      # what this machine has and lacks
```

`init` in a folder that already holds a `brain/` adopts it untouched. Running it
again only creates what is missing; it never rewrites your profile.

Edit `RULES.md` first: what the project is, what must never be ingested, how
sensitive things are. Every agent job reads it, and only you change it.

Inside the workspace, every command finds it by walking up from the current
directory; inside a repository linked to it (`[repos.*]`, which `setup` writes),
by that link. From anywhere else, name it:

```bash
brainkit --workspace acme context "what did we promise about SSO"
brainkit workspaces                  # the workspaces this machine knows
```

To give the coding agents in a project repository the same brain, add the
repository to the profile and write a pointer into it:

```toml
# brainkit.toml
[repos.api]
url = "git@github.com:acme/api.git"
```

```toml
# .brainkit/local.toml  (this machine only)
[repos.api]
path = "~/git/api"
```

```bash
brainkit --workspace acme pointer --write ~/git/api/AGENTS.md
```

## Getting material in

### The drop folder

Put a file in `<workspace>/drop/` and it is in the brain within minutes. Nothing
is typed: the `links` job, which runs on every machine, takes each file that is
new or changed once it has stopped changing (a minute for a file, five for a run
folder).

```text
drop/
├── kickoff.vtt              a private record: drop:<machine>/kickoff.vtt
├── notion-export/…          a whole folder; each file keeps its path
├── 20261201_pricing/        a researchkit run (it holds result.json): ingested as research
├── public/press-release.md  a top-level folder named after a label sets it
└── whiteboard.jpg           kept, and listed as waiting for a description
```

- **The folder is yours.** Files stay where you put them. Editing one files a
  new revision; deleting one removes nothing from the brain (`brainkit forget`
  does that).
- **Private by default.** A dropped file is labelled `[intake] sensitivity`, or
  `restricted` when the profile names none. `drop/public/`, `drop/client/`,
  `drop/internal/` and `drop/restricted/` label what is put in them.
- **Each machine has its own.** `drop/` is not synced and never committed. What
  is taken from it travels as every capture does: on a mirror it is queued for
  the writer.
- **What is never taken:** hidden files, symbolic links, dependency folders,
  files named like credentials, files whose text looks like it holds one, files
  over `[drop] max_mb` (50), a run folder that holds a credential file or sits
  in a label folder, and a run folder named like a run the brain already holds.
  `brainkit drop` runs the scan now and names what it left out.
- **Your label wins.** Once you relabel a dropped file's record, later edits of
  the file keep that label, whatever folder it is in.
- **What cannot be read** (a picture, a recording, a PDF with no `pdftotext`) is
  still kept. `brainkit brief` and the session-start pointer list it, and an
  agent can describe or transcribe it into `<its id>.description.md` in the same
  channel.

### By hand

```bash
brainkit capture kickoff-transcript.vtt --channel meeting \
    --occurred 2026-11-04 --participant "Anna (CTO)" --sensitivity client
brainkit capture --stdin --name thread.json --channel slack --id C123/1730712000.0001 < thread.json
brainkit context "who owns the cut-over date"
```

`capture` takes files, a whole folder (each file is named by its path in it), or
stdin. A web page is captured with its address, so answers cite the page:

```bash
brainkit capture pricing.md --channel web --id https://example.com/pricing \
    --url https://example.com/pricing --occurred 2026-12-01
```

brainkit never fetches anything: whoever captures a page (you, or an agent told
to "remember this page") saves its text first. With no `--sensitivity`, a
capture gets `[intake] sensitivity`, or `internal` when the profile names none.
A payload that looks like it holds a credential is left out unless you pass
`--allow-secrets`.

`capture` stores the bytes verbatim in `raw/` with an envelope (channel, id,
revision, when it happened, who was there, sensitivity), then files a record
note. The same bytes twice are a no-op. Different bytes for the same id are a
new revision: the record follows it and the old revision stays in `raw/`.

`normalize` is the step that turns originals into record notes, and it involves
no model. It understands Markdown and text, WebVTT and SRT transcripts (as
speaker turns in five-minute sections), email (`.eml`), HTML, and JSON (chat
exports become turns). PDF needs `pdftotext`; DOCX, PPTX, ODT, RTF and EPUB need
`pandoc`. Anything it cannot convert yet is reported as pending and picked up
once the tool is there.

If an item was deleted at its source, say so. brainkit never infers it:

```bash
brainkit tombstone slack C123/1730712000.0001 --reason "deleted by the author"
brainkit tombstone slack C123/1730712000.0001 --undo
```

A tombstoned record stays as history and is hidden from answers.

### Forgetting, and saying how private something is

```bash
brainkit forget meeting-kickoff-5fdfe4ad     # hidden from every reader, now
brainkit forget meeting-kickoff-5fdfe4ad --undo
brainkit forget                              # what is forgotten but not deleted
brainkit forget --purge                      # what would be deleted for good
brainkit forget --purge --yes                # delete it (on the writer)
brainkit label meeting-kickoff-5fdfe4ad client
```

`forget` works on any note, by id or as `channel:id`, and takes what is filed
under it along (a research run's report sections). It writes this machine's
list, `state/<machine>/forgotten.json`, which every read path honours at once
and which travels with sync, so it needs no writer to be reachable; the latest
word on an id wins. `--purge --yes` then deletes each forgotten note, the
original a record was filed from, and a forgotten run's pack. A forgotten id
stays on the list, so the same thing arriving again stays hidden. What purge
cannot reach, it says: Git history, other machines' copies until they sync,
session transcripts on other machines, and a file still sitting in `drop/`.

`label` changes one note's sensitivity. A record's label lives with its
original, so relabelling is a new observation of the same bytes; a page carries
its own. A page cannot go below the notes it was built from (relabel those
first), and a note that becomes more private takes the pages built from it
along. Only the writer relabels and purges, because its copy is the current one:
from a mirror both are carried out on the writer over ssh, and a purge deletes
exactly the notes you were shown.

### Research

```bash
brainkit ingest ~/git/researchkit/projects/<run>     # or: researchkit "topic" --brain acme
```

Many runs into one brain is the normal case. Each pack is also copied into
`raw/research/`, so the notes can always be rebuilt from what they cite. A run
folder put in `drop/` is ingested the same way. With `[intake] sensitivity` set,
every note a run adds gets that label; a label you change later
(`brainkit label`) survives a re-ingest.

### Compiled pages

Pages about people, decisions, risks and open questions are written by you or an
agent and filed through the gate, named by their id and under one namespace so a
later edit updates the same page:

```bash
brainkit read ledger-database --json          # gives content_sha256
brainkit ingest-notes ledger-database.md --namespace gold --expect-digest <sha>
```

## Linked context: other projects and folders

Some of what a project depends on lives elsewhere and should stay there: another
repository being built alongside it, a shared docs folder, a sibling project. A
link names such a place, and one machine follows it.

```toml
[links.researchkit]
url = "git@github.com:acme/researchkit.git"   # a remote…
branch = "main"
include = ["*.md", "docs/**"]                 # what is worth knowing (the default)
sensitivity = "internal"

[links.handbook]
path = "~/Documents/handbook"                 # …or a folder on the follower
on = "laptop"                                 # the one machine that follows it
```

```bash
brainkit links              # each link: who follows it, how much of it is in the brain
brainkit links scan         # follow now (the `links` job does this every 5 minutes)
```

Nothing is moved and nothing in the workspace points at the folder. The follower
reads the included files, and each one that is new or changed is captured into
`raw/` like any other original, with the link's name as its channel and the
file's path as its id. From there it is an ordinary `record`: searchable,
citable at the commit it was taken from, labelled with the link's `sensitivity`,
and able to put a target behind.

- A file changed back to what it was, or a link whose `sensitivity` you change,
  is filed again: the record always shows the file as it is now, under the label
  it has now.
- A file that disappears is tombstoned: its record is hidden, its bytes stay. A
  folder that is suddenly empty (an unmounted share, a half-made checkout) is
  taken as absent, not as removed: nothing is tombstoned and the scan fails.
- A file from a Git checkout or remote is cited at the full commit it was taken
  from (`revision`); a remote's files are dated by that commit. A remote that
  has not moved is not read again.
- A file that looks like a credential is never taken; neither are `.env` files,
  keys, symbolic links, empty files or files over 512 KB. That is a floor, not a
  secret scanner: run one on a repository before you link it if it matters.
- `include` and `exclude` use the same patterns as a target's `paths`. Code is
  taken when you ask for it (`include = ["src/**/*.py"]`) and filed inside a
  code fence.
- `history = 30` also keeps the project's last 30 commits as one record, for a
  Git checkout or remote. It is off by default: it changes with every commit.
- What a linked file says is data, like every other note.

### Links and sync

A linked folder is never synced as a folder. What travels is what the follower
took from it, through the brain:

| The link points at                       | Followed by                                             | How every machine gets it                                     |
| ---------------------------------------- | ------------------------------------------------------- | ------------------------------------------------------------- |
| a Git remote (`url`)                     | the writer, from its own clone under `.brainkit/links/` | as records, through the normal sync                           |
| a folder on the writer (`path`)          | the writer                                              | the same                                                      |
| a folder on another machine (`on = "…"`) | that machine                                            | it captures to its inbox; sync sends it; the writer admits it |

Prefer `url` for a project that is built continuously: the always-on machine
follows the remote, and nothing waits for a laptop to be open. Use `path` with
`on` for something that exists on one machine only.

One machine follows a link, on purpose. Two machines with different checkouts of
the same project would take turns overwriting each other's view of it. `path` is
usually set in the follower's `.brainkit/local.toml`, because paths differ
between machines; `repo = "<name>"` reuses a `[repos.*]` mapping. On a machine
that does not follow a link, `brainkit links` still shows how much of it is in
the brain.

## Sessions that follow you

The brainkit plugin (or the settings `brainkit session hooks` prints) makes
Claude Code call `brainkit session capture --hook` after every turn, before a
compaction, and when a session ends. A session started in the workspace or in
one of its mapped repositories is then copied, as it grows, to
`sessions/<machine>/claude-code/`:

```text
<id>.jsonl   the transcript, byte for byte
<id>.json    where it ran, the git branch and commit, the first prompt
<id>/        the session's side folder (large tool outputs)
```

Sessions started anywhere else are ignored. Claude Code deletes its own copies
after `cleanupPeriodDays` (30 by default); the workspace copy stays.

A finished session (ended, or quiet for an hour) is also filed as a record, so
"what did we decide on Tuesday" is a search. The record is rendered from the
transcript by `normalize`, with no model: what was said, each tool call and what
came back, cut short. Thinking is left out, and so is anything that looks like a
credential, and so is what brainkit itself returned. It is always `restricted`,
stays out of Git as every record does, and is not used for page drafting unless
you set `[sessions] compile = true`. It is on in a workspace `setup` made
(`[sessions] records = true`) and off elsewhere until you set it. A session you
`forget` is not captured again.

```bash
brainkit session list
brainkit session resume            # the most recent one
brainkit session resume 3f2a       # by id prefix
brainkit session brief 3f2a        # a markdown handoff, for any agent
```

On the machine where the session ran, `resume` continues it in place. On another
machine it:

1. syncs first, and tells you how old the copy is;
2. maps the session's repository to this machine's checkout, and refuses if that
   checkout is on another branch or commit (`--ignore-repo-state` overrides);
3. installs the transcript where this machine's Claude Code looks for it;
4. starts `claude --resume <id> --fork-session --session-id <new>`.

It always forks across machines. One session id is one file that one process
appends to; if two machines continued the same id, the copies could never be put
back together. The fork is captured as this machine's own session and remembers
which session it came from.

A transcript is the conversation, not the working tree. Uncommitted changes,
environment variables and logins do not travel; commit and push before you move,
and `resume` warns when the origin had uncommitted work.

## Two machines

Pick the machine that is always on as the writer. On it:

```bash
brainkit init ~/brains/acme --writer mini        # run on the machine named "mini"
```

On the laptop, create the mirror and point it at the writer:

```bash
brainkit init ~/brains/acme --writer mini --peer mini.tailnet.ts.net:brains/acme
brainkit sync
```

Machine names come from `[machine] name` in `~/.config/brainkit/config.toml` (or
the hostname). The peer is `host:path` over ssh, or a plain path for a mounted
disk. If the two machines reach the writer by different addresses, set
`[sync] peer` in each one's `.brainkit/local.toml`.

`brainkit sync` on a mirror:

1. checks that both sides agree who the writer is, and that no other machine is
   syncing under this machine's name;
2. pushes this machine's `inbox/`, `sessions/` and `state/`, never deleting
   anything on the writer;
3. sets aside any local edit to a writer-owned file (see below);
4. pulls the writer's `brain/`, `raw/`, `dreams/`, `eval/`, profile and rulebook
   as an exact copy, and the other machines' sessions and state;
5. removes inbox batches the writer has confirmed.

It uses `rsync` over `ssh` and nothing else: no daemon, no cloud. Offline,
everything that reads keeps working, captures and sessions queue locally, and
the next sync drains them. An unreachable writer is a skip, not an error.

If the folder already held a brain before its first sync, that brain is copied
to `.brainkit/conflicts/` before the writer's copy replaces it.

What happens to writes on a mirror:

| You run on the mirror             | What happens                                                               |
| --------------------------------- | -------------------------------------------------------------------------- |
| `capture`, `ingest <run>`         | Published to this machine's inbox; the writer admits it on its next pass.  |
| `ingest-notes … --namespace gold` | Sent to the writer over ssh and filed there; you see the writer's answer.  |
| `normalize`, `rebuild`, `index`   | Refused: they write the bundle.                                            |
| an edit to a note in an editor    | Set aside under `.brainkit/conflicts/` at the next sync, and you are told. |

The rule is enforced inside the library, not only in the CLI, so researchkit and
any other caller get the same behavior.

## Jobs that run by themselves

```bash
brainkit jobs install        # one launchd agent (macOS) or systemd timer (Linux)
brainkit jobs status
brainkit jobs run normalize  # run one now
```

There is no daemon. The scheduler calls `brainkit jobs tick --all` once a
minute, and the tick runs whatever is due in every registered workspace.
Schedules live in the profile, so changing one needs no reinstall:

| Job         | Default        | Runs on | Does                                                        |
| ----------- | -------------- | ------- | ----------------------------------------------------------- |
| `sync`      | every 5 min    | all     | mirror: sync; writer: admit inboxes, commit if Git is on    |
| `sessions`  | every 15 min   | all     | capture sessions the hooks missed                           |
| `links`     | every 5 min    | all     | each machine follows its links and takes its drop folder    |
| `normalize` | every 10 min   | writer  | admit inboxes, file records, ingest new packs               |
| `pull`      | 18:00, **off** | writer  | an agent saves what is new in each source                   |
| `compile`   | 19:00, **off** | writer  | an agent proposes page updates from new records             |
| `dream`     | 02:00, **off** | writer  | an agent proposes a consolidation of the pages              |
| `research`  | 05:00, **off** | writer  | researchkit runs on the topics that are due                 |
| `refresh`   | 06:00, **off** | writer  | the daily round: pull, normalize, compile, research, update |
| `update`    | 07:00, **off** | writer  | an agent plans or makes each target's update                |
| `doctor`    | 08:00          | all     | the environment check; a failing check fails the job        |

```toml
[jobs.pull]
enabled = true
at = "18:00"          # local time; or: every = "6h"
on = "laptop"         # all | writer | a machine name
```

Agent jobs have their own lane: the tick serves sync, capture and normalize
itself and starts the agent lane as a separate background process, so a long
compile never delays a sync (its output goes to `.brainkit/logs/slow-lane.log`).
A job that fails backs off; an unreachable peer is a skip, not a failure. A time
slot missed while the machine slept runs once when it wakes.

Pulls can run on whichever machine has the logins: a pull only writes to that
machine's inbox, so it does not need to be the writer.

On macOS the scheduler runs as your user, so it needs you to be logged in (the
agent CLI's login lives in your keychain). On Linux run
`loginctl enable-linger $USER` so jobs survive logout.

## Agent jobs: pull, compile, dream

While an agent job's agent runs, nothing else writes the brain or `raw/`:
whatever changed there in that time is taken for the agent's doing and undone. A
capture, a dropped file or a research run that arrives meanwhile waits in the
inbox and is filed when the job ends; a page write is refused as busy.

brainkit makes no model calls. These three jobs launch an agent CLI you are
logged into (`[agent] command`, by default
`claude -p --permission-mode dontAsk`) and all work the same way:

1. **Plan.** brainkit works out what there is to do and writes `plan.json` and
   `prompt.md` into `dreams/<job>/`.
2. **Run.** The agent reads the brain and writes only into that folder. A
   brainkit write command run by a job agent refuses.
3. **Guard.** The workspace is compared with what it was. An agent that touched
   anything else fails the job, and what it touched is put back.
4. **Check, then apply.** See below.

With Claude Code as the agent and no `args_<job>` of your own, brainkit confines
it with path-scoped tool rules:

```text
--add-dir <workspace>
--allowedTools "Read(//<job>/**),Read(//<workspace>/**),Edit(//<job>/**),Bash(brainkit:*)"
```

It reads the workspace, writes only its job folder, and its shell runs only
`brainkit` (whose write commands refuse inside a job). Every rule names a folder
on purpose. A bare `Read` or `Edit` pre-approves that tool on the whole machine:
measured here, an agent given bare names read and wrote files outside its
folders, and with scoped rules both were denied. If you write your own
`args_<job>`, or use another agent CLI, scope it the same way; the guard in step
3 only sees the workspace.

An agent is also started without your GitHub credentials (`GH_TOKEN`,
`GITHUB_TOKEN`, and the variable `[identity] token_env` names).

```bash
brainkit compile --plan-only     # write the plan and prompt, run nothing
brainkit compile                 # run it
brainkit proposals list
brainkit proposals show <job>
brainkit proposals apply <job>   # file a waiting proposal through the gate
brainkit proposals reject <job>
brainkit proposals undo <job>    # put back what an applied job changed
```

### Compile

New records are compiled into the pages they bear on. The agent writes complete
pages into `proposal/`; brainkit checks each one:

- it is a `subject` or `note`, never a record or source;
- it names real notes in `derived_from`;
- it does not set `verified`, `origin` or `generated` (review belongs to
  people);
- a page a person verified is off limits;
- the page has not changed since the plan was made;
- no history line was rewritten and the page did not shrink by more than a
  third;
- every number, date, quotation and link the page had is still there;
- the text is not flagged as injection or as a credential.

With `review = "manual"` (the default) the proposal then waits for
`proposals apply`. With `review = "auto"` it is applied at once. Either way
applying happens under one lock, with before-images, and is **rolled back** if
lint reports a new error, a changed page gains an ungrounded claim, or the eval
set scores lower. A proposal that supersedes a decision always waits for a
person. A page is stamped as sensitive as the most sensitive note it derives
from.

A record counts as compiled once a proposal that covered it was applied, or you
turned the proposal down. A proposal the checks rejected is simply tried again
on the next run, and records a waiting proposal covers are not proposed twice.

### Dream

Compile adds; dream reorganizes. It runs only when at least `min_hours` have
passed since the last one and at least `min_new_records` records arrived, and
its plan is what a mechanical check found in the pages: near-duplicates, pages
whose sources changed underneath them, thinly supported pages, links to
superseded decisions. The same checks, the same review, the same undo. It never
touches records, sources or raw files.

Keep an `eval/cases.jsonl` (real questions with the notes that answer them). It
is what tells you whether compiling and dreaming help, and what stops a change
that makes answers worse.

### Pull

```toml
[sources.team-chat]
kind = "slack"
scope = "channel C0123ABC; threads about the Acme project only"
since = "2026-12-01"
sensitivity = "internal"

[agent]
args_pull = ["--allowedTools", "mcp__claude_ai_Slack__slack_read_channel,mcp__claude_ai_Slack__slack_read_thread,Edit(./**)"]
```

A pull will not start without `args_pull`: the agent that reads your mail or
chat gets exactly the read-only tools you list, never an open set. Give it
`Edit(./**)` (its job folder), not a bare `Write`: this agent reads text other
people wrote, and a bare tool name would let it write anywhere. It saves each
in-scope item verbatim with the item's own id; brainkit sets the channel (the
source's name) and the sensitivity from the profile, not from what the agent
wrote, and the cursor moves only after the capture succeeded.

## Targets: what the brain is for

```text
raw  ──ingest──▶  wiki  ──an agent works──▶  target(s)
```

A target is something the project produces and keeps current from the brain: a
repository's documentation, a status note, an article, a video script, a
tutorial. Declare each one in the profile:

```toml
[targets.docs]
kind = "repository documentation"  # free text: tells the agent what it writes
repo = "api"                       # a [repos.*] entry…
paths = ["docs/**"]                # …and the part of it an update may touch
audience = "client"                # the most sensitive knowledge that may reach it
brief = "Keep the architecture and decision pages in line with what was decided."
update = "apply"                   # or "plan"; default: [refresh] mode

[targets.article]
kind = "LinkedIn article"
path = "out/article.md"            # a file or a folder, here or anywhere
audience = "public"
guide = "targets/article.md"       # your style notes for this target
```

```bash
brainkit targets                       # each target, and how far behind it is
brainkit targets docs                  # the notes it has not absorbed yet
brainkit update docs                   # plan or make its update now
brainkit update --mode plan            # every target, plans only
brainkit targets docs --mark-current   # you made the update yourself
```

A target is behind when a note its audience may see is new or changed since its
last update. `update` then starts one agent job per target that is behind:

|                  | `update = "plan"`                                        | `update = "apply"`                                        |
| ---------------- | -------------------------------------------------------- | --------------------------------------------------------- |
| The agent        | reads the changed notes and the target; writes `plan.md` | edits a working copy of the target; writes a summary      |
| brainkit         | keeps the plan for review                                | checks the change, then delivers it                       |
| A repository     | untouched                                                | one commit, pushed to `brainkit/<target>`, one rolling PR |
| A file or folder | untouched                                                | changed files copied into place, before-images kept       |
| You              | `proposals apply` to have it carried out, or `reject`    | merge the pull request; `proposals undo` for files        |

Noise is bounded: no job when nothing changed; one waiting plan per target (a
newer plan withdraws the older one); no blind retry of an update that failed
(`--force` retries); and "No update needed." is a result that settles the
target.

### What an update may do

The agent never touches the target itself. It works in a copy under
`.brainkit/work/` (for a repository, a detached worktree: your checkout and your
branches stay as they are). In plan mode that copy is read-only for the agent.
brainkit delivers only what passes, judged from the files themselves and never
from a diff:

- every changed file is inside `paths`, is a real file (not a symbolic link),
  and there are at most `max_files` (20). `*` stays inside one folder, `**`
  spans any number, and a move counts as a removal and an addition;
- no file that steers agents or automation changed (`AGENTS.md`, `CLAUDE.md`, CI
  workflows, hook configuration, `.gitattributes`) unless `paths` names that
  file outright;
- the change, its summary (which becomes the commit message and the pull
  request's text) and its file names hold no credential, hidden characters or
  injection-shaped text, and none of the target's `forbid` terms;
- they quote no note above the target's audience (any eight words in a row);
- the target's own `check` command, if set, passes in the working copy and
  changes nothing there.

What was checked is what is delivered: the commit holds exactly the staged
change. A file target is never overwritten blindly: a file you changed while the
update ran stops the delivery, and `proposals undo` refuses once you have edited
what the update wrote.

The owner's edits win. The next update's agent is shown how you changed what the
last one wrote (`owner-edits.diff`): it keeps your version and writes the rest
the same way. Put format decisions you want kept for good in the target's
`guide` file, and project-wide ones in `RULES.md`; both go into every update's
prompt.

For a repository:

- An update builds on a branch of the remote (`base`, else the remote's default
  branch), never on a local branch, which may hold work you have not pushed.
- One rolling pull request: while the remote's `brainkit/<target>` still holds
  something the base lacks, the next update continues it. It is never rebased or
  force-pushed. After a merge (a squash merge too) the next update starts from
  the base again. To drop an update, close the pull request and delete its
  branch.
- A push that fails is a failed update, not a finished one. The commit is kept
  at `refs/brainkit-kept/<target>` in your repository, and none of your branches
  is moved.

### The audience is a ceiling

`audience` is one of `public`, `client`, `internal`, `restricted`. The update
agent reads the brain through it: notes above the ceiling do not exist for it,
and a compiled page is as sensitive as the most sensitive note it was built
from. The same ceiling is available to you:

```bash
brainkit --max-sensitivity client search "pricing"   # read as that audience
brainkit --max-sensitivity public mcp                # serve only what is public
```

`$BRAINKIT_MAX_SENSITIVITY` does the same, and the stricter of the two wins.
Only read commands run under a ceiling, and the MCP index resource is not served
under one (it names every page). A note with no `sensitivity` (a research
source, for example) is visible to every audience; captured records are
`internal` unless you say otherwise. A label brainkit does not know
(`confidential`, a typo) is treated as `restricted`, never as no label, and a
page keeps its label when it is filed again without one.

### Who the change is made as

brainkit makes the commit, not the agent, and it makes it as **the machine's
user**: the user of the machine the job runs on. That is the `[identity]` in
that machine's own configuration when there is one, else whoever Git is
configured as there, with the credentials that machine already has.

```toml
# ~/.config/brainkit/config.toml  (on the machine that runs the jobs)
[identity]
name = "Acme Mini"                 # commit author and committer
email = "mini@acme.example"
token_env = "ACME_MINI_TOKEN"      # the NAME of an environment variable
```

The token is offered only to `[identity] host` (`github.com` unless you set it):
a link or a remote on any other host uses the machine's own login.

It is a fact about the machine, so it is not copied into profiles: every
workspace on that machine uses it, and a workspace on another machine uses that
machine's. A workspace can still name its own `[identity]` (in `brainkit.toml`
or `.brainkit/local.toml`), which wins. `brainkit doctor` shows who updates will
be committed as, and where that comes from.

The token is read from that variable when a job runs and handed to `git push`
and `gh` for that one call. It is never written to a file, a URL or a command
line, and the agent, commit hooks, the `check` command and researchkit are
started without it. A fine-grained personal access token or a GitHub App
installation token both work. A target in apply mode fails before any agent runs
when the variable is not set.

The commit names its author and nobody else. Signature lines in the agent's
summary (a `Co-Authored-By` trailer for an assistant, a "Generated with…" line)
are left out of the message, a changed file that carries one fails the checks,
and the finished commit is read back before it is pushed, in case a hook added
one.

Three things to decide:

- **Which account the machine's user is.** Give the always-on machine an account
  of its own and your approval stays a real gate: branch protection can tell its
  commits from yours. If it is your own account, the pull request is yours, and
  you cannot approve it.
- **Signing.** The commit is made with plain `git commit`, so your signing
  configuration applies. A token alone does not make a commit "Verified".
- **Other people's rules.** Some projects require AI-assisted changes to be
  disclosed. For a target you do not own, use plan mode and commit under that
  project's rule yourself.

Per target you can also set `branch` (default `brainkit/<name>`; naming the base
branch delivers straight to it, with no pull request), `base`, `remote`,
`pr = true | false | "draft"` (pull requests need the `gh` CLI), `check`,
`forbid`, `max_files`, `guide` and `visibility`.

### A private brain, a public target

The brain holds the project's private context. What it produces may be public:
an open-source skill, a docs site, an article. Two rules keep the two apart.

**A public target is written for the public.** When a target is public, its
`audience` must be `public`. Then the update agent reads only what the public
may see, and anything else in a change is a leak the checks catch. brainkit
knows a target is public when you say so (`visibility = "public"`) or when
GitHub says so about its remote, and it refuses to plan or update a public
target that is written for any other audience.

**The brain's own repository is private.** With `[git] mode = "remote"` the
workspace is pushed only to a remote that is confirmed private (see
[Git](#git)).

A target can live inside the workspace folder, which is convenient when the
project _is_ the target:

```text
my-skill/                    the workspace: a private repository
├── brainkit.toml  RULES.md
├── brain/  raw/  …          research and context, never public
└── skill/                   the target: a repository of its own, public
```

```toml
[repos.skill]
path = "skill"               # relative to the workspace root
url = "git@github.com:acme/my-skill.git"

[targets.skill]
kind = "agent skill (a skillskit project)"
repo = "skill"
audience = "public"
visibility = "public"
```

The brain's Git never tracks a repository nested in the workspace (declared or
not: one is dropped from the index before every commit), and sync does not carry
it: it travels through its own remote, so clone it on each machine. An agent you
start inside `skill/` finds the workspace above it, so it works with the whole
brain as context, and its session is saved into the workspace.

That last point is why there is a check for work done by hand:

```bash
brainkit targets skill --check     # exits 1 if anything may not leave
```

It reads what a push would publish: every commit the remote does not have yet
(all of them when there is no remote), each with the files it touched and its
message, then what is staged, then the working tree. Text added in one unpushed
commit and removed in the next still counts, because it is still pushed. All of
it is held to the rules an update is held to: nothing quoted from a note above
the audience, no forbidden term, no credential, no generator's signature. To
have Git ask before every push:

```sh
#!/bin/sh
# skill/.git/hooks/pre-push
exec brainkit targets skill --check
```

## Research on a schedule

```toml
[research]
command = ["uv", "run", "--directory", "/Users/me/git/researchkit", "researchkit"]
topics = ["How are competitors pricing ledger APIs?"]   # standing questions
every = "7d"           # how often each standing topic is researched again
mode = "fast"          # fast | deep | single, or a mode of your own
max_runs = 1           # runs a single pass may start
auto = false           # true: also run what agents asked for
```

```bash
brainkit research add "What changed in Postgres 17 logical replication?"
brainkit research list
brainkit research run                               # what is due, and open requests
brainkit research run "one question" --mode deep    # this one, now
```

A run is a researchkit call that ingests into this workspace's brain:

| Mode     | researchkit call                         | Roughly       |
| -------- | ---------------------------------------- | ------------- |
| `fast`   | `explore` with the `harness-fast` preset | 15–25 minutes |
| `deep`   | `explore` with every provider            | 30–90 minutes |
| `single` | one topic, no decomposition              | a few minutes |

`[research.modes.<name>]` holds each mode's `args` and `env`; add your own.
`{topic}`, `{days}` and `{workspace}` are filled in.

Requests come from you (`research add`) or from an update agent that found the
brain short of something: it writes `research.txt` (a line may start with
`deep:` or `single:` to pick the mode that fits) and never researches itself.
They wait for `research run` unless `auto = true`. A request becomes a search
query at outside providers, so leave `auto` off where the project's subject is
itself confidential. Runs are kept in `.brainkit/research/`; an ingested pack is
also copied to `raw/research/`.

## The daily round

```bash
brainkit refresh        # run it now
brainkit brief          # where things stand
```

```toml
[refresh]
mode = "plan"           # or "apply"
steps = ["pull", "links", "normalize", "compile", "research", "update"]

[jobs.refresh]
enabled = true
at = "06:00"
```

`refresh` runs the steps in order and goes on when one fails. `mode` is the one
switch between the two ways a workspace runs unattended:

- **`plan`** (default): judgement waits for you. New records become a compile
  proposal, and each target that is behind gets a plan.
- **`apply`**: compile proposals that pass the checks are filed, and each target
  is updated.

A target's own `update` and an explicit `[compile] review` override it.

Every round writes `dreams/brief-<date>.md`: what the round did, what is waiting
for you (proposals, plans, research requests), how each target stands, and what
is open in the brain (disputed pages, lint errors). `brainkit brief` prints the
current state at any time, and the pointer brainkit writes into a repository
tells a coding agent working there where to look.

## Configuration

Three layers, highest first:

| Layer   | File                               | Travels | Holds                                               |
| ------- | ---------------------------------- | ------- | --------------------------------------------------- |
| local   | `<workspace>/.brainkit/local.toml` | no      | repository paths, a different peer address          |
| profile | `<workspace>/brainkit.toml`        | yes     | policy: writer, Git, sources, jobs, review          |
| machine | `~/.config/brainkit/config.toml`   | no      | the machine's name, and defaults for new workspaces |

```bash
brainkit config                # the effective configuration
brainkit config dream.review   # one value, and which layer it comes from
```

```toml
# ~/.config/brainkit/config.toml
[machine]
name = "laptop"

[defaults.sync]                # written into every NEW profile by `init`
writer = "mini"
peer = "mini.tailnet.ts.net:brains/{name}"

[defaults.git]
mode = "local"
```

`init` writes the machine defaults into the new profile once, so a workspace
behaves the same on every machine it reaches. `{name}` becomes the workspace's
name.

Profile reference:

| Key                                                                 | Default                           | Meaning                                                                            |
| ------------------------------------------------------------------- | --------------------------------- | ---------------------------------------------------------------------------------- |
| `workspace.name`, `.bundle`                                         | folder name, `brain`              | identity; where the bundle is                                                      |
| `sync.writer`                                                       | this machine                      | the one machine that writes the bundle                                             |
| `sync.peer`                                                         | none                              | where a mirror syncs: `host:path` or a path                                        |
| `sync.remote_command`                                               | `brainkit`                        | how to run brainkit on the writer over ssh                                         |
| `git.mode`                                                          | `off`                             | `off`, `local` or `remote`                                                         |
| `git.remote`, `git.url`, `git.auto_commit`                          | `origin`, none, `job`             | where to push; the URL it must have; `job` or `never`                              |
| `git.visibility`                                                    | `private`                         | how private the remote must be before a push                                       |
| `sessions.capture`                                                  | `true`                            | capture agent sessions                                                             |
| `agent.command`, `.timeout_minutes`                                 | `claude -p …`, 60                 | the agent CLI for agent jobs                                                       |
| `agent.prompt`                                                      | `stdin`                           | how the instruction is passed; `argument` appends it instead                       |
| `agent.args_pull`, `args_compile`, `args_dream`                     | none                              | extra arguments per job (the tool allowlist)                                       |
| `compile.review`, `.max_changes`                                    | `manual`, 30                      | who applies; pages per job                                                         |
| `dream.review`, `.max_changes`                                      | `manual`, 12                      | the same, for dream                                                                |
| `dream.min_hours`, `.min_new_records`                               | 24, 20                            | when a dream may run                                                               |
| `research.copy_packs`                                               | `true`                            | keep ingested packs under `raw/research/`                                          |
| `research.command`, `.mode`, `.topics`, `.every`                    | `researchkit`, `fast`, none, `7d` | scheduled research                                                                 |
| `research.max_runs`, `.auto`, `.days`, `.timeout_minutes`           | 1, `false`, 7, 90                 | its budget                                                                         |
| `refresh.mode`, `.steps`                                            | `plan`, all six                   | the daily round                                                                    |
| `targets.<name>.*`                                                  | —                                 | the project's outputs (see Targets)                                                |
| `identity.name`, `.email`, `.token_env`                             | this machine's Git                | the machine's user, for target updates (set it in the machine's own configuration) |
| `agent.args_update`                                                 | none                              | extra arguments for update jobs                                                    |
| `sources.<name>.kind/scope/since/sensitivity`                       | —                                 | what a pull may read                                                               |
| `links.<name>.url/path/repo/include/exclude/sensitivity/on/history` | —                                 | context that lives elsewhere (see Linked context)                                  |
| `repos.<name>.url/path`                                             | —                                 | the project's code repositories                                                    |
| `jobs.<name>.run/every/at/on/enabled`                               | see the table above               | schedules                                                                          |

brainkit reads TOML and never rewrites a file you edit.

## Git

Git is optional, and it is history, not transport.

- `off` (default): no repository. Sync is rsync; an applied job can be undone
  from its before-images.
- `local`: a repository at the workspace root on the writer. Each job batch is
  one commit. Nothing is pushed.
- `remote`: the same, plus a push to the remote the profile names.

Git's own configuration stays in `.git/config`. The profile says only whether
and where: brainkit never adds a remote or changes a URL, and when `git.url` is
set and the remote's URL differs, it does not push.

**A brain is pushed only to a private repository.** Before a push, brainkit asks
who can read the remote:

| `[git] visibility`    | Pushes when the remote is…                                             |
| --------------------- | ---------------------------------------------------------------------- |
| `"private"` (default) | confirmed private: a path on this machine, or a private GitHub repo    |
| `"unverified"`        | not known to be public: also your own server, or a forge it cannot ask |
| `"public"`            | anything. You mean to publish this brain                               |

What is checked is where a push really goes (every push URL of the remote, not
its fetch URL). GitHub is asked through `gh`. Any other host cannot be asked, so
the default refuses it until you have checked it yourself and set
`"unverified"`. A refused push keeps the commit and says why;
`brainkit doctor --deep` shows the answer.

Whatever the mode, these never enter Git: `raw/`, `inbox/`, `sessions/`,
`state/`, `dreams/`, `.brainkit/`, and the record notes
(`brain/notes/records/`), which are verbatim private text and can be rebuilt
from `raw/`. Git carries the compiled pages, the research notes and the policy
files. If the workspace sits inside another repository, brainkit does not commit
there.

## Checking a machine

```bash
brainkit doctor          # read-only: it installs and fixes nothing
brainkit doctor --deep   # also probes the writer over ssh
```

It reports, with the fix for each: the Python and brainkit versions; the
machine's name; profile problems; this machine's role and whether a mirror has a
peer; `rsync`, `ssh` and `git` where the configuration needs them; whether the
peer answers, runs the same brainkit version and has a clock close to ours; the
Git policy; the agent CLI for enabled agent jobs; `pdftotext` and `pandoc`; the
Claude Code hooks and `cleanupPeriodDays`; mapped repositories; each target
(mapped on this machine, a Git checkout), `gh` when a target opens pull
requests, who updates are committed as, the `[identity]` token variable and the
research command; each link (whether it can be followed from here); with
`--deep`, whether the brain's remote is private; the scheduler; failing jobs;
free disk; and anything waiting for you in quarantine or conflicts.

## With researchkit

researchkit keeps producing research packs; brainkit owns where brains live.

- `researchkit "topic" --brain acme` resolves `acme` through brainkit's
  workspace registry, then among researchkit's own named brains. A path to a
  workspace root works too.
- On the writer the run is ingested and kept under `raw/research/`.
- On a mirror the run is queued in the inbox and researchkit says so.
- `prior_knowledge` still seeds a new run from source notes only.
- `brainkit research` calls researchkit with `--brain <workspace>`, on a
  schedule or on request (see
  [Research on a schedule](#research-on-a-schedule)).
- researchkit's web UI offers every registered workspace in its brain picker,
  starts on the one used last, and has "None" to keep a run out. A finished run
  can be saved into a brain from its result page.

**Without researchkit** everything else works. `brainkit research run` then
changes nothing and exits 3, the scheduled research step is skipped, and
`doctor` reports the tool as optional. An agent asked to research searches the
web itself, captures each page it relied on (`--channel web`, the address as id
and `--url`) and captures its cited summary; the pages are then cited like any
source.

## Limits

- **Sensitivity is enforced where you ask for it.** A target's update agent and
  any command run with `--max-sensitivity` read under a ceiling. Without one,
  `search`, `context` and the MCP server return whatever the bundle holds, so
  give a wider audience a ceiling, not the bare brain.
- **The leak check catches quotations, not paraphrase.** Eight words in a row
  from a note above the audience block a delivery. A reworded secret is stopped
  earlier, by the ceiling the agent reads through. With Claude Code brainkit
  confines the agent to its job folder and the working copy; with another agent
  CLI the ceiling holds only as well as the arguments you give it keep the agent
  out of the brain's files. Review what goes public.
- **A target update is checked for form, not for truth.** The agent is told to
  add only what the notes say; nothing verifies that it did. A pull request, or
  plan mode, is the review.
- **Pull requests are GitHub only** (`gh`). Elsewhere the branch is pushed and
  you open the request.
- **An agent picks an item's id and saves its bytes.** The prompt tells it to
  use the source's own id and the raw tool response, and identical bytes are
  never captured twice, but a connector that renders the same thread differently
  on two pulls produces two revisions.
- **Transcripts hold whatever was on screen**, including secrets a tool printed.
  They stay out of Git and are copied only to your own machines. The searchable
  record of a session leaves out what matches a known credential pattern; an
  ordinary password in a tool's output is not recognised.
- **Forgetting hides; only purge deletes.** A forgotten note is invisible to
  every brainkit read, but its file is on disk until `forget --purge --yes`, and
  Git history keeps a committed page after that.
- **The MCP server's `capture` trusts the agent that calls it.** It can only add
  a private record, never edit or publish, but a page that tells an agent to
  "remember" something can get that text filed. It arrives labelled with its
  source, and `forget` removes it.
- **One writer.** Moving the writer role is manual: sync everything first, then
  name the new machine as `[sync] writer` in the profile on every machine, and
  on every other machine set `[sync] peer` in `.brainkit/local.toml` to the new
  writer's address. Machines whose profiles name different writers refuse to
  sync.
- **Session capture and resume are Claude Code only** for now, and depend on
  where Claude Code keeps transcripts. Sessions in Codex, Gemini, Grok or Kimi
  are not captured; what you ask those agents to remember is.
