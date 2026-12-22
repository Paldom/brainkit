# Workspaces: a project's second brain

A **workspace** is the folder a whole project's knowledge lives in: research
runs, the context that keeps arriving (meetings, chat, mail, documents), the
agent sessions in which the work was done, and the brain built from all of it.
It moves between your machines, and scheduled jobs keep it current.

A plain bundle still works by itself (`brainkit --brain DIR …`). Every command
and flag is in the [command reference](commands.md). For why it is built this
way, see the design records: [workspaces](design/001-workspace.md),
[targets](design/002-targets.md),
[links and privacy](design/003-links-and-privacy.md).

## The shape

```text
acme/                          one workspace per project
├── brainkit.toml              the profile: policy, no secrets          writer
├── RULES.md                   the rulebook every agent job reads       writer
├── brain/                     the bundle: index.md, log.md, notes/     writer
├── raw/<channel>/<item>/      originals, write-once                    writer
├── raw/research/<run>/        researchkit packs                        writer
├── dreams/                    agent-job folders, daily briefs          writer
├── eval/cases.jsonl           questions with known answers             writer
├── inbox/<machine>/           what a machine captured, awaiting the writer
├── sessions/<machine>/        agent session transcripts
├── state/<machine>/           machine card, job status, questions, work log
├── work/                      the work list (todo.md) and its overview (NOW.md)
├── drop/                      your files, on this machine only
└── .brainkit/                 this machine only: local.toml, locks, caches
```

| Layer              | Where                                          | Written by                                   | Promise                                                        |
| ------------------ | ---------------------------------------------- | -------------------------------------------- | -------------------------------------------------------------- |
| Bronze (originals) | `raw/`                                         | `capture`, `ingest`, the drop folder, pulls  | The original bytes, never edited. A new revision is a new file |
| Silver (notes)     | `brain/notes/sources`, `brain/notes/records`   | `normalize` and `ingest`, with no model      | One searchable, citable note per original                      |
| Pages              | `brain/notes/subjects`, `brain/notes/imported` | a person or an agent, through `ingest-notes` | Each names the notes it was derived from                       |
| Gold (optional)    | a mark on an original in `raw/`                | the owner's `capture --gold` or `gold <id>`  | What the owner declared, word for word. Most brains have none  |

A `record` is the note type for project context: a transcript, a chat thread, an
email, a document. It is evidence like an archived web source, and it is
identified by its id in the system it came from.

**One writer per path.** One machine, the _writer_ named in the profile, writes
everything marked "writer" above. Every machine writes only the subtrees that
carry its own name. So moving between machines never needs a merge. Code
repositories are not copied in: the profile lists them (`[repos.*]`).

## Start one

One command. It is what an agent runs when you say "set up a brain for this
project":

```bash
cd ~/git/api
brainkit setup                       # name = the folder's; or: brainkit setup acme
brainkit setup acme --join mini.tailnet.ts.net:brains/acme   # on a second machine
brainkit --workspace acme context "what did we promise about SSO"
```

`setup` does this, and is safe to run again:

| Step                     | Detail                                                                                          |
| ------------------------ | ----------------------------------------------------------------------------------------------- |
| Creates the workspace    | In `~/brains/<name>`, never inside a repository                                                 |
| Links the repository     | On this machine, so commands and sessions started there find the brain. `--repo PATH` adds more |
| Pins the machine's name  | In `~/.config/brainkit/config.toml`, so a changed hostname does not make a new machine          |
| Creates `drop/`          | Files put there are filed by themselves                                                         |
| Installs the timer       | `--no-timer` leaves the scheduler alone                                                         |
| Turns on session records | `[sessions] records = true` in the profile                                                      |

New material is public unless something marks it private (see
[Public and private](#public-and-private)).

`--join` copies the profile from the other machine, so both agree who the writer
is, records the peer in `.brainkit/local.toml`, and syncs. Nothing can tell that
a project already has a brain on a machine this one has never heard of. On a
second machine, join.

`setup` refuses when going on would need your decision: the repository's
instructions point at a workspace that is not on this machine; a workspace with
that name exists and this repository is not linked to it; the repository has a
`brain/` of its own; or the workspace would land inside a Git checkout.

`setup --dir DIR` puts the workspace somewhere else than `~/brains/<name>`. It
never rewrites a profile that is there. Edit `RULES.md` first: what the project
is and what must never be ingested. Every agent job reads it.

Inside the workspace or a linked repository every command finds the workspace by
itself. From anywhere else, name it with `--workspace`.

## What an agent sees at session start

The plugin's session-start hook runs `brainkit pointer --hook`. It fires when a
session starts, when one is resumed, and after a compaction. It prints two
parts.

**The pointer** is fixed text: how to find things, how to keep things, and how
to treat private notes. It names no note and no state, so it is safe to commit.
For agents without the plugin, write it into the repository:

```bash
brainkit --workspace acme pointer --write ~/git/api/AGENTS.md
```

**The brain now** is printed only, never written to a file:

| Line                                  | What it says                                                                                                                                   |
| ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `This machine (…)`                    | Which machine this is, and whether it writes or mirrors                                                                                        |
| `Above this brain: …`                 | The brain above this one, when there is one                                                                                                    |
| `HOLDS: …`                            | How many notes, then the top of the map                                                                                                        |
| `New since your last session here: …` | What arrived since the last session on this machine, by channel                                                                                |
| `Waiting for the owner: …`            | How many questions wait                                                                                                                        |
| `WORK: …`                             | How many threads are open and stale, how many of their questions wait. Counts only, never the words of a next step                             |
| `GOLD: …`                             | What the owner declared, word for word, also from the brain above                                                                              |
| Waiting block                         | Plans awaiting approval, unreadable files, items queued for the writer, jobs that failed three times in a row or have not succeeded for a week |

## Getting material in

| Way            | How                                        | Becomes                            |
| -------------- | ------------------------------------------ | ---------------------------------- |
| Drop folder    | put a file in `<workspace>/drop/`          | a record under the channel `drop`  |
| Watched folder | `watch add <folder>`                       | records under the channel `<name>` |
| By hand        | `capture <file-or-folder>` or `--stdin`    | a record under `--channel`         |
| Connector      | `pull` (an agent job)                      | records under the source's name    |
| Link           | `[links.<name>]` in the profile            | records under the link's name      |
| Research       | `ingest <run>`, or a run folder in `drop/` | topic, report and source notes     |
| Written page   | `ingest-notes <file> --namespace N`        | a page                             |

Every original is stored verbatim in `raw/` with an envelope (channel, id,
revision, date, privacy). The same bytes twice change nothing. Different bytes
for the same id are a new revision, and the old one stays in `raw/`. `normalize`
turns originals into record notes with no model. It reads Markdown, text, WebVTT
and SRT, email (`.eml`), HTML and JSON chat exports. PDF needs `pdftotext`;
DOCX, PPTX, ODT, RTF and EPUB need `pandoc`. What it cannot convert yet waits
until the tool is there.

### The drop folder and watched folders

The `links` job runs on every machine every five minutes. It takes each file
that is new or changed, once it has stopped changing.

| Rule                | What it means                                                                                                                  |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| The folder is yours | Files stay where you put them. Editing one files a new revision. Deleting one removes nothing from the brain                   |
| Privacy             | Decided like every other item. `drop/private/` makes what is put in it private; no other folder labels                         |
| One per machine     | `drop/` is not synced and never committed. On a mirror, what is taken is queued for the writer                                 |
| Never taken         | Hidden files, symbolic links, dependency folders, files that look like credentials, files over `[drop] max_mb` (50)            |
| Your label wins     | The same file keeps the label you gave it. An edited file is judged again and can only become more private by that             |
| What cannot be read | A picture or a recording is still kept. `brainkit brief` lists it, and an agent can describe it into `<its id>.description.md` |

A folder elsewhere on this machine (a synced Drive or Dropbox folder) can be
watched the same way:

```bash
brainkit drop                        # take what is new in drop/ now
brainkit watch add ~/Dropbox/acme-contracts --name contracts --private --use "dates and amounts"
brainkit watch                       # the watched folders, and how private each is
brainkit watch set contracts public
brainkit watch scan contracts        # take what is new now
```

The table `[watch.<name>]` is written to this machine's `.brainkit/local.toml`,
because the path exists here only. A folder added without `--private` or
`--public` gets one question for the owner, and everything from it is private
until that is answered.

### By hand, research and written pages

```bash
brainkit capture kickoff.vtt --channel meeting --occurred 2026-11-04 --participant "Anna (CTO)"
brainkit capture --stdin --name thread.json --channel slack --id C123/1730712000.0001 < thread.json
brainkit capture pricing.md --channel web --id https://example.com/pricing --url https://example.com/pricing
brainkit forget slack:C123/1730712000.0001 --reason "deleted by the author"
brainkit ingest ~/git/researchkit/projects/<run>     # or: researchkit "topic" --brain acme
brainkit read ledger-database --json                 # gives content_sha256
brainkit ingest-notes ledger-database.md --namespace gold --expect-digest <sha>
```

brainkit never fetches a web page: whoever captures it saves its text first. An
item that is gone at its source is forgotten by its channel and id; brainkit
never infers that. It is hidden from answers at once (`--undo` brings it back).

Many runs into one brain is the normal case. Each pack is also copied into
`raw/research/`. Pages about people, decisions and open questions are written by
you or an agent. `--namespace` gives a page one identity, so a later edit
updates the same page. brainkit does not draft pages by itself.

### Forgetting

```bash
brainkit forget meeting-kickoff-5fdfe4ad     # hidden from every reader, now
brainkit forget meeting-kickoff-5fdfe4ad --undo
brainkit forget --purge                      # what would be deleted for good
brainkit forget --purge --yes                # delete it (on the writer)
```

`forget` takes a note id or `channel:id`. It writes this machine's list,
`state/<machine>/forgotten.json`, which every read honours at once and which
travels with sync. A forgotten id stays on the list, so the same thing arriving
again stays hidden. Purge cannot reach Git history, other machines' copies until
they sync, or a file still sitting in `drop/`.

## Public and private

There are two words: `public` and `private`. A private note may carry a _use
note_: what may be used from it, in the owner's words.

New material is public unless one of these applies. The first match decides:

| #   | Signal                                                                                  | Result                          |
| --- | --------------------------------------------------------------------------------------- | ------------------------------- |
| 1   | The owner said so (`--private`, `--public`)                                             | as said                         |
| 2   | It came through sessions, chat exports, mail, or a connector an agent pulls from        | private                         |
| 3   | It sits in `drop/private/`, under a private path, or in a watched folder marked private | private                         |
| 4   | It names a term on the owner's private list                                             | private                         |
| 5   | The whole brain is private (`[intake] sensitivity`)                                     | private                         |
| 6   | It marks itself ("confidential", "under NDA", "internal only")                          | private, and the owner is asked |
| 7   | None of these                                                                           | public                          |

Signal 6 is a guess, which is why it comes with a question. A payload that looks
like it holds a credential is refused (`--allow-secrets` overrides).

```bash
brainkit privacy                                   # how this brain decides
brainkit privacy default private                   # the whole brain is private
brainkit privacy term "Acme Corp"                  # whatever names it is private
brainkit privacy path ~/Documents/Acme             # whatever is under it is private
brainkit privacy source team-chat private --use "decisions; no names"
brainkit capture contract.md --private --use "the dates; never name the client"
brainkit label meeting-kickoff-5fdfe4ad private --use "the dates only"
```

The lists live in the profile (`[privacy] terms`, `paths`, `channels`). A hit on
a private note says how to treat it:

```text
[record 0.1] kickoff  (2026-12-20 · meeting)
    Kickoff meeting. We decided the cut-over date is March 3.
    id: meeting-kickoff-md-22310853  ·  map yours/meeting
    private · use: the date; never name Anna
```

With no use note the line reads
`private · no note: do not quote or reuse; ask first`. A use note guides the
agent that reads the note. It opens no gate: a private note stays out of every
public audience's reads and out of every public target.

| Topic                       | Rule                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Labels                      | A record's label lives with its original. A page cannot go below the notes it was built from, and a note that becomes private takes the pages built from it along                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Older words                 | `client`, `internal` and `restricted` are still accepted. Each ranks where it did and reads as private. No stored label is rewritten. An unknown label counts as the strictest                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| A brain an older setup made | A profile with `[intake] sensitivity = "restricted"` stays private as a whole, and one question is queued about it. `setup` no longer writes that line                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Research notes              | A page a research run archived is public unless it names a private term. In a brain an older setup made private, `privacy research` lists the run notes still labelled `restricted` that would become public; `privacy research public` does it. A run with a source that names a private term, has a use note or looks like it holds a credential stays private; so does anything you labelled by hand                                                                                                                                                                                                            |
| An import never lowers      | `ingest-notes` cannot make a page less private than it is, whatever the file says of itself, and cannot file a record: `label` and `capture` do those, on the owner's word                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| In a public output's folder | In the folder of a target whose `audience` is `public`, `search`, `context`, `map`, `sweep`, `read`, `verify` and the MCP server show public notes only, and the session start shows no titles and no gold. `--show-private` lifts it for one command, on the owner's word. Commands that only list private things (`statements`, `questions`, `brief`, `work`, `session`, `targets` without `--check`, `proposals list` and `show`, `lint`, `eval`, `forget` without an id, `privacy research`) are refused there without it. `capture` works as everywhere, and says there only that an item is private, not why |

### Questions for the owner

What code cannot decide becomes a question. While it is open, the safe choice is
in force, and the question says which. `capture` prints at most three `ask:`
lines, and the agent puts them to the owner in one message.

Each one names the question, what holds until it is answered, and the `answer`
command for each choice.

When nobody is there (the drop folder, a watched folder, a scheduled pull) the
question waits in `state/<machine>/questions.json`, and the next session starts
by saying how many wait. A question is asked once, and one that any machine has
closed is closed on all.

```bash
brainkit questions                   # the next three (--all: every one)
brainkit answer <id> private         # record the answer and carry it out
```

## Gold

Gold is optional, and most brains have none. It is for the few things the owner
declares to be true in these exact words: a house rule, a decision that stands.

```bash
brainkit capture rule.md --gold      # capture it and declare it gold
brainkit gold <id>                   # declare a captured original gold
brainkit gold                        # what is gold
brainkit gold <id> --undo
brainkit gold <new-id> --replaces <old-id>
```

| Rule                     | What it means                                                                                                                                                                                                                                                                                                                  |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Only the owner's command | An agent runs these only when the owner said so. Nothing becomes gold by itself                                                                                                                                                                                                                                                |
| Word for word            | Gold is stored on the captured original. A written page cannot be gold                                                                                                                                                                                                                                                         |
| Ranks first              | Among the hits that match a question, gold comes first and is marked `gold`                                                                                                                                                                                                                                                    |
| Shown at session start   | In "The brain now", also the gold of the brain above                                                                                                                                                                                                                                                                           |
| One question on overlap  | When older gold speaks of the same subject, the owner is asked once whether the new one replaces it. Until then both stand. A replaced item is kept, labelled replaced, comes last in a search and is left out of `context`. A kept statement that corrects one earlier kept statement of its session replaces it the same way |

## Finding things

```bash
brainkit context "who owns the cut-over date" "migration owner" "Anna cut-over"
brainkit map                         # the top: every branch, with counts and dates
brainkit map yours/meeting           # one step down
```

`context` searches each phrasing and merges the hits (10 by default, `-n` for
more). Each hit prints its id and its map branch. It says how many notes matched
in all, and under which map branches the ones not shown are. When nothing
matches it prints where to look on the map and exits 0. Over MCP, `context`
takes `also` (more phrasings) and there is a `map` tool.

`map` shows everything the brain holds, a step at a time: titles, counts and
dates, never excerpts. A large group is split by site, then by month, then into
pages (`--page N`). It is worked out from the notes each time, under the same
ceiling and forgotten list as every read. It replaces the per-level listing
files (`notes/<level>/index.md`) that older versions wrote; the root `index.md`
stays.

| Branch                                 | Holds                                                               |
| -------------------------------------- | ------------------------------------------------------------------- |
| `yours`, `yours/<channel>`             | records the owner captured, statements, gold; one channel's records |
| `<domain id>`                          | a boosted research run: its topics                                  |
| `<topic id>`, `<topic id>/site:<host>` | a research run: report sections, sources; its sources from one site |
| `pages`, `unfiled`                     | notes someone wrote and imported; whatever has no place above       |

**Sweep.** "Full context" means every note in scope. When that does not fit one
reader, `sweep` cuts the scope into numbered batches and keeps the account.

```bash
brainkit sweep start yours/meeting           # or no branch: the whole brain
brainkit sweep start --query "pricing" --depth summaries
brainkit sweep read <id> 1                   # writes batch 1 to a file, prints its path
brainkit sweep done <id> 1 <word> <word> <word> <word>
brainkit sweep status <id>                   # the line that goes into the answer
```

| Piece             | What it means                                                                                                                         |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| A batch is a file | Under `.brainkit/sweeps/`, because a terminal hands an agent only the first part of a long output. One reader (a sub-agent) per batch |
| Check words       | Four per batch, spread through the file. `sweep done` takes all four, so no part of the file was left unopened                        |
| The account       | `sweep status` counts the batches confirmed and names notes that changed or went away since the start                                 |
| Depth             | `full`: every note whole. `summaries`: one line per note. `--above` also takes the brain above (whole-brain sweeps only)              |

## Linked context

Some of what a project depends on lives elsewhere and should stay there: another
repository, a shared docs folder. A link names such a place, and one machine
follows it.

```toml
[links.researchkit]
url = "git@github.com:acme/researchkit.git"   # a remote: the writer follows it
include = ["*.md", "docs/**"]                 # what is worth knowing (the default)
sensitivity = "internal"
```

`brainkit links` shows each link, who follows it and how much of it is in the
brain. `brainkit links scan` follows now; the `links` job does it every five
minutes. Nothing is moved. Each included file that is new or changed is captured
with the link's name as its channel and the file's path as its id. It is then an
ordinary record, labelled with the link's `sensitivity`. A linked folder is
never synced as a folder: what travels is the records.

| Case                         | What happens                                                                                                          |
| ---------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| A file changes               | It is filed again: the record shows the file as it is now                                                             |
| A file disappears            | It is tombstoned: the record is hidden, the bytes stay                                                                |
| The folder is suddenly empty | Taken as absent (an unmounted share). Nothing is tombstoned and the scan fails                                        |
| A Git checkout or remote     | Files are cited at the full commit they were taken from                                                               |
| Never taken                  | Files that look like credentials, `.env` files, keys, symbolic links, empty files, files over 512 KB                  |
| `history = 30`               | Also keeps the last 30 commits as one record. Off by default                                                          |
| A folder on one machine      | `path = "~/Documents/handbook"` with `on = "<machine>"`: that machine captures to its inbox, and the writer admits it |

One machine follows a link, on purpose: two machines with different checkouts
would take turns overwriting each other's view. The credential check is a floor,
not a secret scanner.

## Brains in levels

When several workspaces belong together (a company brain over its project
brains), name the others as **sub-brains** in the main brain's profile:

```toml
# ~/brains/foo/brainkit.toml
[subs.bar]                      # a workspace this machine knows, by its name
[subs.xyz]
max_sensitivity = "internal"    # optional: the most foo may read of xyz
```

```bash
brainkit subs                   # the sub-brains of this workspace, and whether each is here
brainkit subs add bar           # name an existing workspace as one (on the writer)
brainkit setup xyz --under foo  # or create a workspace and name it in one step
brainkit --workspace foo --sub bar read meeting-zebra-38aa53de
brainkit --workspace foo --no-subs search "zebra"       # foo alone
```

A sub-brain is an ordinary workspace. It keeps its own writer, sync, drop
folder, labels and forgotten list.

| Rule                         | What it means                                                                                                                                                     |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Downwards                    | Reading the main brain (`search`, `context`, the MCP tools) reads each sub-brain too. A hit from one names it (`brain: bar`); read and verify it with `--sub bar` |
| Upwards                      | A brain that another workspace on this machine names as its sub-brain also reads that brain above it. Nothing is configured for it                                |
| One level each way           | A sub-brain's own sub-brains are not followed. A workspace cannot name itself                                                                                     |
| Writing never crosses        | `capture`, `drop/`, `ingest`, `forget`, `label`, jobs and sync act on one workspace. To change something in `bar`, use `--workspace bar`                          |
| Ceilings combine             | `--max-sensitivity` applies to every brain read; a sub-brain's `max_sensitivity` lowers it further for that one                                                   |
| The main brain ranks first   | Scores of different brains do not compare, so hits are merged by rank: two places for the main brain for each place of another                                    |
| Not inside an agent job      | A pull or a target update reads the one brain it works for. `--no-subs` and `BRAINKIT_NO_SUBS=1` turn the other brains off                                        |
| Each machine has what it has | A brain is found by its name in this machine's registry. One that is not here is skipped, and `doctor` says so                                                    |

`max_sensitivity` shapes what the main brain shows. It is not a lock on the
sub-brain, which anyone who can run `--workspace bar` reads in full. A page
whose `derived_from` names a note only a sub-brain holds is filed at the
strictest level, and `lint` reports the id as dangling.

## Sessions and owner statements

The plugin (or the settings `brainkit session hooks` prints) makes Claude Code
call `brainkit session capture --hook` after every turn, before a compaction,
and when a session ends. A session started in the workspace or in a linked
repository is copied, as it grows, to `sessions/<machine>/claude-code/`: the
transcript byte for byte (`<id>.jsonl`), a sidecar (`<id>.json`: where it ran,
branch and commit, first prompt), and its side folder. Claude Code deletes its
own copies after `cleanupPeriodDays`; the workspace copy stays.

With `[sessions] records = true`, a finished session is also filed as a record,
so "what did we decide on Tuesday" is a search. The record is rendered with no
model. Thinking is left out, and so is anything that looks like a credential. It
is private and stays out of Git. A session you `forget` is not captured again.

```bash
brainkit session list
brainkit session brief 3f2a          # a markdown handoff, for any agent
brainkit statements                  # what reads like a decision or a correction
brainkit statements --keep <id>      # file the real ones as private records
```

`session resume` is gone. Use `session brief` to hand work to a new session.

**Owner statements.** `statements` picks out, by rule and with no model, the
short turns the owner typed that carry a cue for a standing rule, a decision or
a correction ("from now on …", "we decided …"). They are candidates only: the
rule picks too many turns that are not decisions to file them unseen. Kept ones
are stored word for word and dated by their turn. `[sessions] statements = true`
files them without asking.

## Work: what is open

A _thread_ is one line of work that spans sessions: a heading, its next step, a
few lines to tick, and behind it what was decided, rejected and checked. There
is one list of threads per brain, and it is the same on every machine.

| File                         | What it is                                                                    |
| ---------------------------- | ----------------------------------------------------------------------------- |
| `work/todo.md`               | The list. Type in it, on any machine, in any editor, offline too              |
| `work/NOW.md`                | The overview: what waits for you, what is open and where it stands. Generated |
| `state/<machine>/work.jsonl` | Every change made on that machine, in order. Travels with sync                |
| `state/<writer>/work-*.json` | The list as the writer published it, with the history of each thread          |

```text
## SSO login
target: docs
next: Write the OIDC rejection into the plan.
- [ ] docs still show the SAML paragraph
- [x] read the old contract

## inbox
- ask Anna about the March cutover
```

| You type                                   | What happens                                                                                                 |
| ------------------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| A heading (`## …`)                         | A thread opens. Agents can open one too; the overview says so                                                |
| `next: …`, `- [ ] …`, any other line       | The thread's next step, a line to tick, a note. Loose lines go under `## inbox`                              |
| Another heading in the place of one        | The same thread, renamed. When that is not clear you are asked, or you say it: `was: SSO login` under it     |
| `done` on a line of its own                | The thread is finished, and a question it still had is closed                                                |
| `answer w-91ab3c: …`                       | Your answer to a question the overview shows                                                                 |
| _(you delete a section)_                   | The thread is off the list. It is not filed                                                                  |
| The heading of a thread that left the list | For 14 days it is taken up again with its history. Later it is a new thread; a finished one is in its record |

`done`, `answer` and `was:` lines are taken out of the list once they are
recorded, and a second section with the same heading is joined to the first.
brainkit changes nothing else of what you typed, except that a line two machines
changed apart gets the machine and the date behind it.

**One list, published by the writer.** What you type or an agent changes is
written to the log of the machine it happened on and shows there at once. The
writer takes the logs in, in order, and publishes the list; every other machine
shows that after its next sync. When the writer role moves, the new writer
publishes from then on. A change it had not received is taken in when that
machine's log arrives.

| When two machines changed the same thread | What you get                                                                                   |
| ----------------------------------------- | ---------------------------------------------------------------------------------------------- |
| Different lines                           | Both                                                                                           |
| The same line                             | Both, and the later one says where and when it was typed                                       |
| The next step                             | The newest; yours before an agent's. The other one is kept in the thread's history             |
| One finished it, one added to it          | It stays open, or comes back, because there is more to do. A tick alone does not bring it back |

The last line of `todo.md` says which version of the list you typed into. Leave
it there: it is how an editor that saves an old version over a newer one is
noticed, and what came in between is kept. The list files brainkit replaces, and
an overview somebody edited, are kept in `.brainkit/work/kept/` (the last 40).

**Finished threads are filed.** An agent finishes a thread only when nothing in
it is open and it says what it checked
(`work done <thread> --verified "pytest -> 41 passed"`). It does not wait for
you: the overview shows for 14 days what was finished, by whom and with which
check. The writer files the thread as a private record, so
`context "SAML rejected" "SSO login"` finds it later. A record you had forgotten
stays forgotten, also when its thread is finished again.

**Questions hold a thread.** `work ask` stores the question before it shows it,
with what happens until you answer. Silence approves nothing. An answer is used
once (`work take`), and not at all when the file it was about (`--covers`) has
changed since: then you are asked again. `proposals apply` stays a separate
step.

**The list can be wrong.** A thread nobody touched for 14 days is shown as
stale, and the overview says how many commits a repository moved since. Where
the list and a repository disagree, the repository is right.

The list, its overview and its records are private. `todo.md` and `NOW.md` are
in the generated `.gitignore` block. In the folder of a public output `work` is
refused without `--show-private`, and the session start does not mention it.

Limits:

- Two windows on one machine that hold the same version of the list are two
  saves of one file: the second counts, until brainkit has seen the file rest
  for five minutes (it looks every five). What the second one replaced is in the
  log.
- A list that was committed to Git before is taken out of the next commit, not
  out of the history.
- A list that is a link to a file outside the workspace is written there, and
  the Git of that place is yours to watch.
- `work take` on a mirror cannot know that another machine used the same answer
  a moment ago. It says so.
- A change stays in the log of its machine for 60 days, and earlier texts of the
  list in its `.brainkit/work/` until newer ones take their place (200 texts, 40
  replaced files), also when you deleted the line or purged the record of its
  thread.
- A machine with an older brainkit carries the logs and shows no list. If that
  is the writer, nothing is published until it is updated; the overview says so.

## Machines: one writer, many mirrors

One machine writes a workspace and any number mirror it.

| Piece           | Where                                              | What it is                                                                                                           |
| --------------- | -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| Machine name    | `~/.config/brainkit/config.toml`, `[machine] name` | Pinned by `setup`                                                                                                    |
| Writer and term | `brainkit.toml`, `[sync] writer`, `term`           | Who writes. `term` rises by one at every change of writer, and the higher term is believed, never a clock            |
| Peer, address   | `.brainkit/local.toml`, `[sync]`                   | Where this machine syncs, and where others reach its copy                                                            |
| Card            | `state/<machine>/machine.json`                     | Each machine's name, id, role as it saw it, address, last seen. Cards travel with sync; together they are the roster |

```bash
brainkit machines                # the roster: who writes, who mirrors, last seen
brainkit machines --check        # also ask whether the writer answers
brainkit role                    # what this machine is here
brainkit sync
```

`brainkit sync` on a mirror checks that the peer's profile names the same
writer, pushes this machine's `inbox/`, `sessions/` and `state/` (never deleting
anything there), sets aside any local edit to a writer-owned file under
`.brainkit/conflicts/`, then pulls the writer's `brain/`, `raw/`, `dreams/`,
`eval/`, profile and rulebook as an exact copy. It uses `rsync` over `ssh` and
nothing else. Offline, reads keep working and captures queue locally. An
unreachable writer is a skip, not an error.

| You run on a mirror                                                            | What happens                                                             |
| ------------------------------------------------------------------------------ | ------------------------------------------------------------------------ |
| `capture`, `drop/`, `ingest <run>`                                             | Published to this machine's inbox; the writer admits it on its next pass |
| `ingest-notes … --namespace N`, `label`, `gold`, `privacy …`, `forget --purge` | Carried out on the writer over ssh                                       |
| `forget`                                                                       | Written to this machine's own list, which travels with sync              |
| `normalize`, `rebuild`                                                         | Refused: they write the bundle                                           |
| an edit to a note in an editor                                                 | Set aside under `.brainkit/conflicts/` at the next sync                  |

### Changing the writer

```bash
brainkit role writer                 # planned: run it on the machine that should write
brainkit role writer --force --yes   # the old writer is gone and cannot be asked
```

| Case                    | What happens                                                                                                                                                                                                                                                                                                                                                                                                                           |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Planned                 | The new machine syncs, then asks the writer over ssh to step down (`role step-down`). The old writer files what is waiting, raises the term and names the new one. The new writer starts writing once its next sync holds everything. If the owner must agree first, it prints `ask:` lines and exits 3; run it again with `--yes`. A writer reached as a mounted folder cannot be asked from here; the command says what to run on it |
| Forced                  | The term is raised here. What the old writer filed and never shared is not known here until it returns                                                                                                                                                                                                                                                                                                                                 |
| The old writer returns  | It finds the higher term and steps aside: it keeps a full copy under `.brainkit/replaced/<stamp>/`, becomes a mirror, and after its first pull re-sends every original only it held. It does not re-send what was since forgotten. Its own later label changes are named in a question. Nothing is deleted                                                                                                                             |
| Mirrors                 | Follow by themselves: at its next sync a mirror sees the later term, looks the new writer up on the roster, and follows once that machine has taken over                                                                                                                                                                                                                                                                               |
| Two writers at one term | Each stops writing what only the writer may (captures wait in the inbox) and says so at every session start, until the owner names one with `role writer --force --yes`                                                                                                                                                                                                                                                                |

## Jobs that run by themselves

```bash
brainkit jobs install        # one launchd agent (macOS) or systemd timer (Linux)
brainkit jobs status
brainkit jobs run normalize  # run one now
```

There is no daemon. The scheduler calls `brainkit jobs tick --all` once a
minute, and the tick runs whatever is due in every registered workspace.

| Job         | Default        | Runs on | Does                                                       |
| ----------- | -------------- | ------- | ---------------------------------------------------------- |
| `sync`      | every 5 min    | all     | mirror: sync; writer: admit inboxes, commit if Git is on   |
| `sessions`  | every 15 min   | all     | capture sessions the hooks missed                          |
| `links`     | every 5 min    | all     | follow links, take the drop folder and the watched folders |
| `normalize` | every 10 min   | writer  | admit inboxes, file records, ingest new packs              |
| `pull`      | 18:00, **off** | writer  | an agent saves what is new in each source                  |
| `research`  | 05:00, **off** | writer  | researchkit runs on the topics that are due                |
| `refresh`   | 06:00, **off** | writer  | the daily round                                            |
| `update`    | 07:00, **off** | writer  | an agent plans or makes each target's update               |
| `doctor`    | 08:00          | all     | the environment check; a failing check fails the job       |

Schedules live in the profile: `[jobs.<name>]` takes `enabled`, `at = "18:00"`
or `every = "6h"`, and `on` (`all`, `writer` or a machine name). Agent jobs run
in their own background process, so a long agent run never delays a sync. A job
that fails backs off. A slot missed while the machine slept runs once when it
wakes. On macOS the scheduler needs you to be logged in; on Linux run
`loginctl enable-linger $USER`.

A profile from an older version may still name `compile` or `dream` jobs, steps
or settings. They are accepted and ignored: those jobs no longer exist.

## Agent jobs: pull

brainkit makes no model calls. A pull and a target update launch the agent CLI
you are logged into (`[agent] command`, by default
`claude -p --permission-mode dontAsk`):

1. **Plan.** brainkit writes `plan.json` and `prompt.md` into `dreams/<job>/`.
2. **Run.** The agent reads the brain and writes only into that folder. A
   brainkit write command run by a job agent refuses. A capture or a dropped
   file that arrives meanwhile waits in the inbox.
3. **Guard.** An agent that touched anything else fails the job, and what it
   touched is put back.
4. **Capture or deliver.** What a pull saved is captured like any other item. A
   target update is checked, then delivered.

```toml
[sources.team-chat]
kind = "slack"
scope = "channel C0123ABC; threads about the Acme project only"
since = "2026-12-01"
tools = ["mcp__claude_ai_Slack__slack_read_channel"]   # the read-only tools, by name
privacy = "private"
use = "decisions and dates; no names"
```

```bash
brainkit sources                      # each source, its privacy, how many tools
brainkit sources add team-chat --kind slack --scope "channel C0123ABC" --tool mcp__claude_ai_Slack__slack_read_channel
```

The tool names are the connector's own, as your agent lists them; brainkit
cannot know them, and takes only names of the form `mcp__<server>__<tool>`.

`brainkit pull --plan-only` writes the plan and prompt and runs no agent.

| Rule                        | What it means                                                                                                                                                                    |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Each source names its tools | The agent that reads your mail or chat gets exactly the read-only tools the sources list, plus its job folder. An agent other than Claude Code takes `[agent] args_pull` instead |
| brainkit sets the labels    | The channel (the source's name) and the privacy come from the profile, never from what the agent wrote                                                                           |
| Private unless said         | What a connector brings is private unless the source says `privacy = "public"`. A new source gets one question for the owner                                                     |
| Any machine with the logins | A pull writes only to that machine's inbox. The agent is started without your GitHub credentials                                                                                 |

## Targets: what the brain is for

A target is something the project keeps current from the brain: a repository's
documentation, a status note, an article.

```toml
[targets.docs]
kind = "repository documentation"  # free text: tells the agent what it writes
repo = "api"                       # a [repos.*] entry…
paths = ["docs/**"]                # …and the part of it an update may touch
audience = "private"               # the most private knowledge that may reach it
update = "apply"                   # or "plan"; default: [refresh] mode
```

```bash
brainkit targets                       # each target, and how far behind it is
brainkit targets docs                  # the notes it has not absorbed yet
brainkit update docs                   # plan or make its update now
brainkit targets docs --mark-current   # you made the update yourself
brainkit targets docs --check          # check your own copy before you push it
brainkit proposals list                # every agent job, newest first
brainkit proposals apply <job>         # carry out a waiting plan
brainkit proposals undo <job>          # put back what an applied job changed
```

A target is behind when a note its audience may see is new or changed since its
last update. `update` starts one agent job per target that is behind:

|                  | `update = "plan"`                                        | `update = "apply"`                                                  |
| ---------------- | -------------------------------------------------------- | ------------------------------------------------------------------- |
| The agent        | reads the changed notes and the target; writes `plan.md` | edits a working copy of the target; writes a summary                |
| brainkit         | keeps the plan for review                                | checks the change, then delivers it                                 |
| A repository     | untouched                                                | one commit, pushed to `brainkit/<target>`, one rolling pull request |
| A file or folder | untouched                                                | changed files copied into place, before-images kept                 |
| You              | `proposals apply` or `reject`                            | merge the pull request; `proposals undo` for files                  |

There is no job when nothing changed, one waiting plan per target, and no blind
retry of a failed update (`--force` retries). The agent works in a copy under
`.brainkit/work/`. brainkit delivers only what passes these checks, judged from
the files themselves:

| Check                     | Rule                                                                                                                                                                                                                                                                  |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Scope                     | Every changed file is inside `paths`, is a real file, and there are at most `max_files` (20)                                                                                                                                                                          |
| Steering files            | `AGENTS.md`, `CLAUDE.md`, CI workflows and hook configuration do not change unless `paths` names them outright                                                                                                                                                        |
| Content                   | No credential, hidden characters, injection-shaped text or `forbid` term in the change, its summary or its file names                                                                                                                                                 |
| Quotation                 | No eight words in a row from a note above the target's audience                                                                                                                                                                                                       |
| Your check                | The target's own `check` command, if set, passes                                                                                                                                                                                                                      |
| Your edits                | A file you changed while the update ran stops the delivery. The next update is shown your edits and keeps them                                                                                                                                                        |
| The audience is a ceiling | `audience` is `public` or `private` (the older words still work). The agent reads the brain through it. You can too: `--max-sensitivity public` before a read command, or `$BRAINKIT_MAX_SENSITIVITY`. A note with no label is visible to every audience              |
| A public target           | Its `audience` must be `public`. brainkit knows a target is public from `visibility = "public"` or from GitHub, and refuses to plan or update it otherwise                                                                                                            |
| Work by hand              | `targets <name> --check` reads what a push would publish (unpushed commits, the index, the working tree) and exits 1 if anything may not leave. Call it from a `pre-push` hook                                                                                        |
| A repository              | Built on the remote's `base` branch. One rolling pull request, never rebased or force-pushed. A failed push keeps the commit at `refs/brainkit-kept/<target>`                                                                                                         |
| Who commits               | brainkit, as the machine's user: `[identity]` (`name`, `email`, `token_env`, `host`) in that machine's `config.toml`, else its Git identity. The token is read from the named variable for the one push and never stored. Signature lines from the agent are left out |
| More keys                 | `path` (a file or a folder instead of `repo`), `branch`, `base`, `remote`, `pr = true \| false \| "draft"` (needs `gh`), `check`, `forbid`, `max_files`, `guide`, `brief`, `visibility`                                                                               |

A target repository can sit inside the workspace folder. The brain's Git never
tracks it, and sync does not carry it.

## Research and the daily round

```toml
[research]
command = ["uv", "run", "--directory", "/Users/me/git/researchkit", "researchkit"]
topics = ["How are competitors pricing ledger APIs?"]   # standing questions
every = "7d"           # how often each standing topic is researched again
mode = "fast"          # fast | deep | single, or one of [research.modes.<name>]
auto = false           # true: also run what agents asked for
```

```bash
brainkit research add "What changed in Postgres 17 logical replication?"
brainkit research list
brainkit research run                               # what is due, and open requests
brainkit research run "one question" --mode deep    # this one, now
brainkit refresh                                    # the daily round, now
brainkit brief                                      # where things stand
```

Research requests come from you or from an update agent that found the brain
short of something. They wait for `research run` unless `auto = true`. A request
becomes a search query at outside providers, so leave `auto` off where the
subject itself is confidential. Without researchkit, `research run` changes
nothing and exits 3; an agent asked to research searches the web itself and
captures each page it relied on.

`refresh` runs its steps in order (`[refresh] steps`: pull, links, normalize,
research, update) and goes on when one fails. With `[refresh]` `mode = "plan"`
(the default) each target that is behind gets a plan that waits for you; with
`"apply"` each target is updated. A target's own `update` setting overrides it.
Every round writes `dreams/brief-<date>.md`: what it did, what is waiting, how
each target stands.

## Configuration

Three layers. The local one wins over the profile, the profile over the machine:

| Layer   | File                               | Travels | Holds                                                         |
| ------- | ---------------------------------- | ------- | ------------------------------------------------------------- |
| local   | `<workspace>/.brainkit/local.toml` | no      | repository paths, the peer, watched folders                   |
| profile | `<workspace>/brainkit.toml`        | yes     | policy: writer, term, privacy, Git, sources, jobs             |
| machine | `~/.config/brainkit/config.toml`   | no      | the machine's name, identity, `[defaults.*]` for new profiles |

```bash
brainkit config                # the effective configuration
brainkit config git.mode       # one value, and which layer it comes from
```

| Key                                                                      | Default                                 | Meaning                                                            |
| ------------------------------------------------------------------------ | --------------------------------------- | ------------------------------------------------------------------ |
| `workspace.name`, `.bundle`                                              | folder name, `brain`                    | identity; where the bundle is                                      |
| `sync.writer`, `.term`                                                   | this machine, 0                         | the one machine that writes; how often that changed                |
| `sync.peer`, `.address`                                                  | none                                    | where a mirror syncs; where others reach this copy (local)         |
| `sync.remote_command`                                                    | `brainkit`                              | how to run brainkit on the writer over ssh                         |
| `intake.sensitivity`                                                     | empty                                   | when set, the whole brain is private (`privacy default` writes it) |
| `privacy.terms`, `.paths`, `.channels`                                   | none                                    | what marks an item private                                         |
| `drop.max_mb`                                                            | 50                                      | the largest file the drop folder takes                             |
| `watch.<name>.path/privacy/use`                                          | —                                       | watched folders (local)                                            |
| `sessions.capture`, `.records`, `.statements`                            | `true`, `false`, `false`                | capture sessions; file finished ones; file owner statements        |
| `git.mode`, `.remote`, `.url`, `.auto_commit`, `.visibility`             | `off`, `origin`, none, `job`, `private` | see [Git](#git)                                                    |
| `agent.command`, `.timeout_minutes`                                      | `claude -p …`, 60                       | the agent CLI for agent jobs                                       |
| `agent.args_pull`, `.args_update`                                        | none                                    | extra arguments per job (the tool allowlist)                       |
| `research.command`, `.mode`, `.topics`, `.every`                         | `researchkit`, `fast`, none, `7d`       | scheduled research                                                 |
| `research.max_runs`, `.auto`, `.days`, `.timeout_minutes`, `.copy_packs` | 1, `false`, 7, 90, `true`               | its budget; keep packs under `raw/research/`                       |
| `refresh.mode`, `.steps`                                                 | `plan`, all five                        | the daily round                                                    |
| `identity.name`, `.email`, `.token_env`, `.host`                         | this machine's Git, `github.com`        | who target updates are made as                                     |
| `sources.<name>.kind/scope/since/privacy/use`                            | —                                       | what a pull may read (`sensitivity` is still read)                 |
| `links.<name>.url/path/repo/include/exclude/sensitivity/on/history`      | —                                       | context that lives elsewhere                                       |
| `subs.<name>.max_sensitivity`                                            | —                                       | sub-brains                                                         |
| `targets.<name>.*`, `repos.<name>.url/path`                              | —                                       | the project's outputs and code repositories                        |
| `jobs.<name>.run/every/at/on/enabled`                                    | see the jobs table                      | schedules                                                          |

## Git

Git is optional, and it is history, not transport.

`[git] mode` is `off` (the default: no repository), `local` (a repository at the
workspace root on the writer, one commit per job batch) or `remote` (the same,
plus a push to the remote the profile names).

A brain is pushed only to a private repository. Before a push, brainkit asks who
can read the remote:

| `[git] visibility`    | Pushes when the remote is…                                             |
| --------------------- | ---------------------------------------------------------------------- |
| `"private"` (default) | confirmed private: a path on this machine, or a private GitHub repo    |
| `"unverified"`        | not known to be public: also your own server, or a forge it cannot ask |
| `"public"`            | anything. You mean to publish this brain                               |

GitHub is asked through `gh`. A refused push keeps the commit and says why.
brainkit never adds a remote or changes a URL.

These never enter Git: `raw/`, `inbox/`, `sessions/`, `state/`, `dreams/`,
`drop/`, `.brainkit/`, and the record notes (`brain/notes/records/`). Git
carries the written pages, the research notes and the policy files.

## Checking a machine

`brainkit doctor` is read-only: it installs and fixes nothing. `--deep` also
probes the writer over ssh. It reports, with the fix for each: the Python and
brainkit versions; the machine's name; profile problems; this machine's role and
term; the roster and anything the copies disagree about; `rsync`, `ssh` and
`git` where needed; whether the peer answers, runs the same version and has a
close clock; the Git policy; the agent CLI; `pdftotext` and `pandoc`; the Claude
Code hooks; mapped repositories; each target and link; the research tool
(optional); the scheduler; failing jobs; free disk; and anything waiting for
you.

## Limits

- **Privacy is enforced where you ask for it.** A target's update agent and any
  command run with `--max-sensitivity` read under a ceiling. Without one,
  `search`, `context` and the MCP server return private notes too, marked as
  private.
- **A use note is guidance, and the self-marking signal is a guess.** Nothing
  checks that the reading agent followed a use note. A private text that does
  not mark itself, names no listed term and comes through no private channel is
  filed public.
- **The leak check catches quotations, not paraphrase.** A reworded secret is
  stopped earlier, by the ceiling the agent reads through.
- **A target update is checked for form, not for truth.** A pull request, or
  plan mode, is the review. Pull requests are GitHub only (`gh`).
- **Transcripts hold whatever was on screen**, including secrets a tool printed.
  They stay out of Git. The searchable record leaves out only what matches a
  known credential pattern.
- **Forgetting hides; only purge deletes.** Git history keeps a committed page
  even after a purge.
- **The MCP server's `capture` trusts the agent that calls it.** It can only add
  a record, but a page that tells an agent to "remember" something can get that
  text filed. `forget` removes it.
- **Sweep check words show a file was opened to the end**, not that it was
  understood.
- **A forced takeover can miss what only the old writer held** until that
  machine comes back and re-sends it.
- **Session capture covers Claude Code and the Codex CLI.** Codex has no hook,
  so its sessions arrive with the scheduled pass. What you ask other agents to
  remember is still kept.
