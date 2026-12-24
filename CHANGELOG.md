# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.9.1] - 2026-12-24

A fix for research in the fast mode, and corrections to the docs.

### Fixed

- Research in the `fast` mode named researchkit's sources itself, so it missed
  the ones the `harness-fast` preset has gained since (Codex in fast mode and
  Opus). The preset now decides.
- The README said a linked folder is read without copying it. The files a link
  includes are copied into the brain as notes; the folder itself stays where it
  is.
- Four links in the README and the design notes led to headings of the workspace
  guide that no longer exist.

## [0.9.0] - 2026-12-23

One list of what is open, the same on every machine; and where two sources
disagree, the newer one counts.

### Added

- **A work list.** `work/todo.md` holds the open threads of a project: a
  heading, a next step, lines to tick. You type in it on any machine; agents use
  `brainkit work` (`open`, `add`, `tick`, `next`, `note`, `done`). `work/NOW.md`
  shows what waits for you, what is open with its age, and what was finished in
  the last 14 days. It is one list: the writer publishes it, and another machine
  does when the writer role moves.
- **Finished threads are filed as private records**, with what was decided,
  rejected and checked.
- **Questions that hold a thread** (`work ask`): stored before they are shown,
  with what happens until they are answered. An answer is used once
  (`work take`), and not when the file it was about changed since.
- **The session start says how much work is open**, in counts.
- A session is linked to the threads it worked on (Claude Code and Codex).

### Changed

- **Where two notes disagree, the newer one counts if it can be trusted.** Until
  now agents were told to keep both and flag it. They now answer with the newer
  and say what it replaced, and write it over the old in pages and targets.
  Originals are never changed, and gold stands until you replace it. A search
  puts the newer of two about equally good hits first; a web page fetched again
  by a later research run replaces the earlier copy, which is kept. See
  [When two notes disagree](docs/concepts.md#when-two-notes-disagree).
  - Your existing `RULES.md` still holds the old sentence. Running
    `brainkit setup` again replaces it where you never edited it.
- The generated `.gitignore` block also names `work/todo.md` and `work/NOW.md`.
- `threads` is a reserved channel: a link or a source cannot be called that.
- **What brainkit keeps for itself is private when it is captured or linked**:
  logs, sessions, originals and records of a workspace, also from another brain.
  Until now such a file was public in a brain whose default is public.
- In the folder of a public output, the session start no longer counts what
  arrived in private channels.

### Fixed

- In the folder of a public output, `ingest-notes` from a mirror counts the
  notes built on a page instead of naming them, `ingest` does not say what a
  research run was about, `config` leaves out what is private in the profile,
  and the session start does not name a channel you made private.
- `--show-private` counts for what an `answer` carries out too.
- `forget --purge` of a web page also deletes its earlier copies.
- `context --budget` shows the date and the warning labels of each note.
- A date still to come, or one that is none, is not the newest content.

### Known limits

They add to those listed under 0.8.0.

- When a replaced writer steps aside, a deletion at the source that only it saw
  is said again to the new writer. This path has no test of its own.
- A privacy question is about an item, not about one revision of it. An answer
  is refused when the item was captured again after the question was asked;
  until the writer has heard of a question a mirror put, the answer waits for a
  sync.

## [0.8.1] - 2026-12-21

Fixes found by reviewing 0.8.0 after its release. Nothing new to learn.

### Fixed

- **The four check words of a sweep batch are always four different words.** Two
  could come out the same (about one batch in five hundred), and the batch then
  asked for three.
- **A private term in the id or the link of a capture counts**, like one in its
  title or text.
- **An imported page that marks itself "confidential" is private also when it
  carries an address.** Only what a research run fetched is read as a page of
  the web, where those words are part of what the page says.
- **A machine that steps aside for a new writer rebuilds what it saved beside
  the notes** (the top of the map and the gold in it) after its first pull.
- **An answer to a privacy question is not applied to text captured after the
  question was asked.** The question is closed as overtaken and `answer` says to
  use `label`.
- **`privacy term|path|default|source` is refused while an agent job runs** in
  the workspace: the job's end would undo the change. It says to repeat it then.
- **A description (`<name>.description.md`) is at least as private as the
  picture or recording it describes**, and takes its use note.
- **When the newest revision of an item cannot be read, its record takes the
  newest label also for a record that 0.7.0 dated** with the day it was kept.
- **A watched folder's question is answered on the machine that watches it.** On
  a mirror the answer was sent to the writer, which has no such folder, and the
  question stayed open (since 0.8.0).
- **An answer the writer has not heard the question of waits for a sync**
  instead of being carried out on the mirror's own reading of the item.
- **A description follows its original whichever came first**: making a picture
  private makes a description kept earlier private too.
- **`watch add|set` is refused while an agent job runs**, like `privacy`.
- **`capture --channel` is refused when its record ids would start like those of
  a source the brain already holds.**
- **The MCP `capture` judges the address of what it keeps**, like the title and
  the text.
- **In a public output's folder `ingest-notes` counts the notes built on an
  updated page; it does not name them.**
- **A sweep under a ceiling counts the owner's own records it does not show.**
- **Purging two private sources of one research run at once no longer stops half
  way** (an error introduced with the fix below).
- **A private term in the id, link or address counts wherever an item is
  judged**: when the writer admits what a mirror queued, when a record is filed,
  and when a page is imported.
- **A pulled file that happens to be called `result.json` is not taken for a
  research run.** Only a batch brainkit named a pack is one.
- **When no revision of an item can be read on this machine, the text on file
  stays under the newest label**, and is tried again when a converter is there.
- **A question is dated to the microsecond**, so an answer is not applied to
  text captured in the same second after it.
- **A name that is set up (a watched folder, a source, a link) counts for the id
  clash check before its first record.**
- **`privacy`, `watch` and `sources` without an action are refused in a public
  output's folder** without `--show-private`: they list terms and use notes.
- **A linked file that marks itself "confidential" is kept private**, as in a
  watched folder.
- **A research run inside a watched folder is reported as left out**, with what
  to do, instead of being passed over silently.
- **`sweep start` under a ceiling says how many notes are hidden** also when
  none can be shown.
- **A deletion at the source that only a replaced writer saw is said again**
  when that machine steps aside, so the record does not come back.
- **What is new since the last session no longer counts the records an upgrade
  files again.**
- **Purging a private source of a research run leaves the run's pages private**
  in today's word, so `privacy research public` does not open them later.

## [0.8.0] - 2026-12-20

No model writes pages inside brainkit any more. A brain is the originals
(`raw/`), one note per original, and, only if the owner declares some, gold. New
material is public unless something marks it private.

### Added

- **Two privacy words, `public` and `private`.** New material is public unless a
  signal says otherwise, and the first that applies decides: the owner said so;
  it came through sessions, chat exports, mail or an agent's connector; its
  source or folder is marked private; it names a term on the owner's private
  list; the whole brain is private; or it marks itself ("confidential", "under
  NDA"), which is a guess, so the item is kept private and the owner is asked.
- **`capture --private | --public | --use TEXT`** and
  **`label ID public|private [--use TEXT]`**: a private note can say what may be
  used from it, in the owner's words. A private hit shows `private · use: …` or
  `private · no note: do not quote or reuse; ask first`.
- **`brainkit privacy`** shows how the brain decides and changes it:
  `privacy default public|private`, `privacy term TEXT`, `privacy path PATH`,
  `privacy source NAME public|private [--use TEXT]`, `privacy research`.
- **`brainkit questions`** and **`brainkit answer ID WORD`**: what brainkit
  cannot decide waits as a question in `state/<machine>/questions.json`, and the
  safe choice is in force until the owner answers.
- **`context` takes several phrasings** (`context "<question>" "<another>" …`)
  and merges the hits. It says how many notes matched in all and under which map
  branches the ones not shown are.
- **`brainkit map [BRANCH]`** walks everything the brain holds, a step at a
  time: titles, counts and dates. Every note is on some branch.
- **`brainkit sweep start|read|done|status`** reads every note in a scope in
  batches and keeps an account of what was read and what was not.
- MCP: `context` takes `also`, and there is a `map` tool.
- **Machines.** `brainkit machines` lists the writer and the mirrors from the
  cards each machine publishes (`state/<machine>/machine.json`).
  `brainkit role writer`, run on the machine that should write, hands the role
  over; `role writer --force --yes` takes over from a writer that is gone, and
  nothing the old writer held is deleted. The profile holds `[sync] term`, a
  counter that rises at every change of writer; a mirror follows a moved writer
  at its next sync, and two writers at the same term stop and ask.
- **`brainkit watch add FOLDER`** watches a folder elsewhere on the machine (a
  synced Drive or Dropbox folder) like the drop folder, with one question per
  folder about its privacy and an optional use note (`watch set`, `watch scan`).
- Connector sources (`[sources.*]`) take `privacy`, `use` and `tools`: the
  read-only tools of the connector, by name.
  **`brainkit sources add NAME --kind KIND --tool mcp__SERVER__TOOL`** writes
  one, and the pull job gives the agent exactly those tools; no
  `[agent] args_pull` is written by hand for Claude Code.
- **Codex CLI sessions** run in the workspace or its repositories are captured
  by the scheduled pass (`~/.codex/sessions`, or `$CODEX_HOME`).
- An eval stratum for the owner's own records: ten records among the research
  corpus are each found first when asked for in their own words; in other words
  they are found once a second phrasing is given.
- **Gold.** `capture FILE --gold` and `gold ID` declare an original to be true
  in the owner's words. Only the owner's command creates gold; it is shown at
  session start, comes first among matching hits, and is also read from the
  brain above.
- **Replaced, not deleted.** `gold NEW --replaces OLD` writes down that one
  captured original takes the place of another: the older one is kept, labelled
  replaced, no longer gold, last in a search and left out of `context`. A kept
  statement that corrects an earlier kept statement of the same session
  ("Actually, …") replaces it by the same rule; when it could mean more than
  one, both stay.
- **`brainkit statements`** lists turns in saved sessions that read like a
  decision or a correction, as candidates; `--keep ID` files one, and
  `[sessions] statements = true` files all.
- The session start is a fixed pointer (how to find, keep and treat private
  notes) followed by "The brain now": the machine's role, what the brain holds,
  what arrived, waiting questions, stalled scheduled jobs and gold. The hook
  also fires after a compaction.
- **Sub-brains.** A main brain can name other workspaces as its sub-brains
  (`[subs.<name>]` in its profile, `brainkit subs add NAME`, or
  `brainkit setup NAME --under MAIN`). `search`, `context` and the MCP tools
  then put a question to each of them as well and merge the answers by rank; a
  hit from a sub-brain names it (`brain`), and is read and verified with
  `--sub NAME` (MCP: the `brain` argument). A sub-brain stays an ordinary
  workspace: writing never crosses, each keeps its own sync, labels and
  forgotten list, and an optional `max_sensitivity` caps what the main brain may
  read of it. Agent jobs read no sub-brain; the quotation check on target
  updates looks through them. `--no-subs` or `BRAINKIT_NO_SUBS=1` reads the main
  brain alone. A project brain also reads the brain above it (the workspace that
  names it as a sub-brain), with nothing to configure. Guide:
  [Sub-brains](docs/workspace.md#brains-in-levels).

### Changed

- **`context` returns 10 hits by default** (it was 5) and exits 0 when nothing
  matches, naming the nearest map branches instead.
- **In the folder of a public output, reads show public notes only.** Where a
  target's `audience` is `public`, `search`, `context`, `map`, `sweep`, `read`,
  `verify` and the MCP server read under a `public` ceiling when run in that
  target's folder, and the session start there shows no titles and no gold.
  `--show-private` lifts it for one command, on the owner's word. A brain whose
  research notes still carry an older setup's `restricted` label shows nothing
  of them there until `brainkit privacy research public` is run.
- **`ingest-notes` no longer lowers a page's label**, whatever the file says of
  itself, and no longer files a `type: record` page: `label` and `capture` do
  those. A frontmatter key written with spaces around it is refused.
- **Only `drop/private/` labels what is put in it.** `drop/public/` and the
  other folder names are ordinary folders now, and an edited dropped file is
  judged again.
- A record nobody dated has no `published` date; it used to get the day it was
  captured. `captured` still says when it was kept.
- Search order: gold, then statements the owner kept, then everything else, then
  notes another note replaces. Gold and statements come first only when they
  match at least half of what was asked.
- **`setup` no longer makes new material private.** A brain whose profile
  already says `[intake] sensitivity = "restricted"` stays private as a whole
  and gets one queued question about it: existing brains do not flip.
- The older labels `client`, `internal` and `restricted` are still accepted and
  read as private. No stored label is rewritten.
- The per-level listing files `notes/<level>/index.md` are removed at the next
  index build. The root `index.md` stays, and `brainkit map` replaces the
  listings.
- `setup` pins the machine's name in `~/.config/brainkit/config.toml`.
- `proposals` now holds target-update plans only.
- The README and `docs/concepts.md` describe the layers, privacy, finding and
  machines as they are now.

### Removed

- **Vector search** (`--vectors`). Search is lexical; give `context` several
  phrasings instead.
- **The `compile` and `dream` agent jobs** and the page proposals they made. A
  profile that still names them is accepted, and those jobs are ignored.
- **`session resume`.**
- **Category and entity pages.** A research run's landscape is a short section
  of its own note now: names by category, the most-cited first. `rebuild`
  removes the pages an older brain holds, for runs whose pack is kept in
  `raw/research/`.
- **The commands `init`, `index`, `list`, `export` and `tombstone`.** `setup`
  (with `--dir`) creates a workspace, `rebuild` re-derives the index, `map`
  lists what the brain holds, `forget <channel:id>` hides a captured item that
  is gone at its source, and `doctor`, run outside any workspace, names the
  workspaces this machine knows (`workspaces` stays, undocumented, for scripts
  that read its `name<TAB>folder` lines). There is no `llms.txt` export any
  more.

### Fixed

- Seeing the same bytes again could lower an item's privacy label.
- An approved target plan could carry a note that was made private afterwards.
- A forgotten note's title lived on in a per-level listing.
- `use` and `gold` could be set by an ordinary import.
- A public topic listed the titles of report sections that were made private.
- A hit named its parent note even when the reader could not see that note.
- A workspace whose profile names no writer can no longer be joined (each
  machine took itself for the writer).
- A machine whose host name changed could end up with no writer; the name is
  pinned now.

### Known limits

- A writer that was replaced while it slept can file for up to 15 minutes before
  it looks at its peers again; it then keeps a full copy and re-sends what only
  it held. What it re-sends is ordered by its own times, so a later edit, label
  or gold mark made there can stand over an earlier one made on the new writer.
  Nothing is deleted, and the owner is told what differed.
- Two mirrors that capture the same item before the writer has filed either are
  admitted machine by machine: the later, public one can stand over the earlier,
  private one. A mirror that captures A, B, A under one id between two syncs
  loses the last A.
- A research run is readable for the moment between the writing of its notes and
  the privacy pass that ends the same ingest. A run that was run again in place
  after its pack was stored keeps the first copy in `raw/research/`.
- The quotation check compares added lines, not runs of words that span an old
  and a new line. A page imported with its own `content_from` line is taken at
  its word.
- The count of what is new since the last session counts a source shared by two
  research runs once for each.
- Search is by words: a question that shares no word with a note does not find
  it unless a second phrasing is given.

## [0.7.0] - 2026-12-07

### Added

- **`targets <name> --check --why`** says where a quotation is: the file and the
  words, as your copy has them. Without it the check names only the notes, which
  the author of a public target may not read.
- **`targets <name> --check --accept`** records the quotations listed by `--why`
  as read and accepted, in the target's state. It is for words that can be said
  one way only (a line of code, the names in a standard, a licence text); later
  checks leave them out and report what is new.

### Fixed

- **`targets <name> --check` no longer refuses an image or a cited source.** A
  file that is not text (a GIF, a PNG) was also read as UTF-16, where its bytes
  happen to spell zero-width and direction-changing characters, and the check
  reported `hidden-chars`. Bytes that do not read as text are now searched for
  secrets, instructions and quotations only. And an address (`https://…`) no
  longer counts toward the eight words of a quotation: a repository that cites
  the same public page as a more sensitive note was reported as quoting it.
- **A link to a file and a line of code are less often taken for a quotation.**
  The target of a Markdown link is left out like any other address:
  `[CONTRIBUTING.md](CONTRIBUTING.md)` counted its name twice. And a lone
  character no longer counts toward the eight words: the `0` of `return 0`, the
  letters of `%Y-%m-%d`, the `a` of `[a-z]`. In prose this leaves out `a` and
  `I`, so a quotation that holds one of them is found from nine words on. A line
  every program has (`if __name__ == "__main__":`) can still match a code sample
  in a note; that is what `--accept` is for.
- **A forgotten note's former ids are forgotten with it.** A page that still
  cited a renamed note by an old id was held back only while it was being
  imported, and only until the note was purged; `label` could open it up.
  `forget` now records the note's former ids too (and `--undo` brings them
  back), so every check sees them, before and after a purge.
- An import by address that is built from a forgotten note gets the same
  treatment as any other page: it keeps the label it had, or gets the strictest.

### Changed

- The README leads with the big picture and the benefits, shows the terminal
  demo after the quick start, and keeps every section in compact form. Its
  visuals share one theme and are generated from sources in `docs/demo/` and
  `docs/assets/`.

## [0.6.0] - 2026-12-04

brainkit is now meant to be used without typing its commands: an agent runs
them, a folder takes files, and a project's sessions find its brain by
themselves. It works with or without researchkit.

### Added

- An animated tour of the project in the README (`docs/demo/tutorial.gif`).
- **`brainkit setup`**: one step gives a project a brain. It creates the
  workspace beside the code (`~/brains/<name>`), links the repository to it on
  this machine, creates a `drop/` folder and installs the timer. New material in
  a workspace it creates is private (`[intake] sensitivity = "restricted"`) and
  page drafting is on, with drafts waiting for approval. `--join HOST:PATH`
  joins an existing workspace from a second machine; it refuses to create a
  second brain for a repository that already points at one.
- **A drop folder.** A file put in `<workspace>/drop/` is captured within
  minutes as a record (`drop:<machine>/<path>`) and stays where it was put. A
  whole folder keeps its paths, a researchkit run folder is ingested as
  research, a top-level folder named after a label sets it, and a file that
  cannot be read (a picture, a recording) is kept and listed as waiting for a
  description. `brainkit drop` runs the scan now.
- **`brainkit forget`**: hide notes from every reader at once. The list is kept
  per machine and travels with sync, so it needs no writer to be reachable.
  `forget --purge --yes` deletes what was forgotten and the originals, on the
  writer. A forgotten note stays as private as it was for the checks that
  protect an audience, and indexes stop listing it.
- **`brainkit label ID LEVEL`**: say how private a note is. A page cannot go
  below the notes it was built from, and a note that becomes more private takes
  the pages built from it along (so does a capture that arrives again under a
  stricter label).
- **`[intake] sensitivity`**: one label for new material. `capture` uses it when
  no `--sensitivity` is given, and every note a research run adds gets it. A
  label set later survives a re-ingest.
- **Finished agent sessions are searchable** with `[sessions] records = true`
  (`setup` turns it on): a session that ended, or has been quiet for an hour, is
  filed as a `restricted` record rendered from its transcript, without thinking,
  without anything that looks like a credential and without brainkit's own
  output. Page drafting does not read these records unless
  `[sessions] compile = true`.
- **MCP `capture`**: in a workspace, the MCP server can keep a text the owner
  asked an agent to remember, as a private record. It takes no path, edits
  nothing, and is not offered under a sensitivity ceiling or over a bare bundle.
- `capture` takes folders, records a page's address with `--url`, and leaves out
  a payload that looks like it holds a credential (`--allow-secrets`). A record
  captured with a web address is cited by that address.
- `pointer --hook`, for a session-start hook: silent where no brain is linked,
  and it adds what is waiting for the owner (drafted updates, files that need a
  description, open research questions), as counts and ids only.
- From a machine that does not write the brain, `proposals apply|reject|undo`,
  `label` and `forget --purge --yes` are carried out on the writer over ssh, and
  the writer's proposals are listed.
- `doctor` reports the research tool, as optional.

### Changed

- **A linked repository finds its brain.** A command run in a repository mapped
  to a registered workspace uses that workspace, even when the repository has a
  `brain/` folder of its own. Before, only sessions were matched this way.
- **The Claude Code plugin's session-start pointer is on by default** and prints
  nothing in a folder with no brain. `BRAINKIT_HOOKS=0` turns it off (it was
  opt-in with `BRAINKIT_HOOKS=1`). The plugin now also registers the MCP server.
- **The MCP server starts where there is no brain**, and says so when a tool is
  called, so a client that lists it for every project shows no broken server.
- **Research without researchkit.** When the research command is not installed,
  `research run` marks nothing as run and exits 3 with what to do instead, and
  the scheduled research step is skipped. Before, the request was marked failed.
- The `links` job runs every 5 minutes (was 15) and also takes the drop folder.
- `drop/` is never committed: it joins the folders a workspace's `.gitignore`
  excludes (the block is refreshed by `init` and `setup`).

### Fixed

- **A capture made while an agent job ran could be deleted.** A job is judged by
  what changed outside its folder while its agent ran, and what changed is put
  back; a file captured, dropped or admitted in that time was taken for the
  agent's doing and removed. Nothing else now writes the brain or `raw/` in that
  window: captures and research runs wait in the inbox and are filed when the
  job ends, and a page write is refused as busy.

### Upgrading

- Nothing changes for an existing workspace until you ask: sessions are not
  filed as records, and page drafting stays off. `brainkit setup <name>` turns
  both on and makes new material private.
- Existing workspaces keep their labels: `[intake] sensitivity` is unset, so
  captures stay `internal` and research notes unlabelled, until you set it (or
  run `brainkit setup <name>`, which sets it to `restricted`).

## [0.5.1] - 2026-12-03

### Fixed

- The grounding check accepted an invented number when its digits occurred
  inside a longer one in the evidence, such as a record's capture time. A number
  is now matched whole.

## [0.5.0] - 2026-11-30

A brain can now be a whole project's. A **workspace** holds many research runs,
the project context that keeps arriving, other projects linked as context, and
the agent sessions the work was done in. It moves between machines, runs its own
jobs, and keeps the project's **targets** (a repository's docs, a report, an
article) up to date from what it knows, by plan or by pull request. The brain
stays private; a target may be public. A bare bundle and every `--brain` call
work as before. Guide: `docs/workspace.md`; reasoning: `docs/design/`.

### Added

- **Workspaces.** `brainkit init` creates a project folder with a profile
  (`brainkit.toml`), a rulebook (`RULES.md`) and the bundle; an existing
  `brain/` is adopted untouched. Commands find the workspace by walking up from
  the current directory, or with `--workspace NAME|PATH` /
  `$BRAINKIT_WORKSPACE`. `brainkit workspaces` lists the ones this machine
  knows.
- **Configuration in three layers**: `.brainkit/local.toml` (this machine),
  `brainkit.toml` (travels with the workspace), `~/.config/brainkit/config.toml`
  (the machine's name and `[defaults]` that `init` writes into every new
  profile). `brainkit config [KEY]` shows the effective value and the layer it
  comes from.
- **Bronze and records.** `brainkit capture` keeps an original verbatim in
  `raw/` with an envelope (channel, id, revision, when it happened,
  participants, sensitivity). `brainkit normalize` files the latest revision of
  each item as a `type: record` note without a model: Markdown, text, VTT/SRT
  (speaker turns in timed sections), EML, HTML, JSON chat exports; PDF and
  Office formats through `pdftotext`/`pandoc` when present. A record ranks and
  is cited like a source and counts as evidence for a derivation chain.
  `brainkit tombstone` hides a record whose item is gone at its source.
- **Research packs are bronze.** In a workspace `ingest` also keeps the pack
  under `raw/research/`.
- **One writer per path.** The profile names one writer machine; every other
  machine is a mirror. The rule is enforced in the library's write lock
  (`NotWriterError`), so every caller obeys it. On a mirror `capture` and
  `ingest` publish to that machine's inbox for the writer to admit,
  `ingest-notes --namespace …` is forwarded to the writer over ssh, and
  `rebuild`/`normalize` refuse.
- **`brainkit sync`**: rsync over ssh (or to a local path). A machine pushes the
  subtrees it owns, never deleting on the writer, and pulls what the writer owns
  as an exact copy. A local edit of a writer-owned file is set aside under
  `.brainkit/conflicts/` first, including a brain that was already in the folder
  before its first sync.
- **Sessions.** `brainkit session capture --hook` (called by the plugin's new
  Stop, PreCompact and SessionEnd hooks) copies a Claude Code transcript into
  `sessions/<machine>/` as it grows. `session list`, `session brief` and
  `session resume`: on another machine the transcript is installed where its
  Claude Code looks and continued under a new id (`--fork-session`), with the
  lineage recorded. `session hooks` prints the settings for use without the
  plugin.
- **Jobs.** `brainkit jobs install` writes one launchd agent or systemd user
  timer that calls `jobs tick --all` each minute; schedules (`every`, `at`,
  `on`) live in the profile. Agent jobs run in their own detached lane.
  `jobs status`, `jobs run NAME`.
- **Agent jobs: `pull`, `compile`, `dream`.** brainkit plans the work and
  launches the agent CLI from `[agent] command`; the agent writes only into a
  job folder. brainkit then verifies nothing else in the workspace changed
  (putting back what did), checks the proposal (authored pages only, real
  `derived_from`, no `verified`/`origin`, nothing a person verified, unchanged
  since the plan, no rewritten history, no lost literal, no injection- or
  credential-shaped text) and applies it under one lock with before-images,
  rolling back when lint or `eval/cases.jsonl` got worse.
  `brainkit proposals list|show|apply|reject|undo`. Review is `manual` by
  default; a supersession always waits for a person.
- **`brainkit doctor`**: a read-only environment check with the fix for each
  finding (programs, peer, clock, Git policy, agent CLI, converters, Claude Code
  hooks and `cleanupPeriodDays`, mapped repositories, scheduler, failing jobs,
  disk).
- **Targets**: `raw → wiki → target(s)`. A profile declares what the project
  produces from its brain (`[targets.<name>]`: a repository's docs, a status
  note, an article): where it lives, the `audience` it is for, and whether an
  update is planned or applied. `brainkit targets` shows how far behind each one
  is; `brainkit update [NAME] [--mode plan|apply] [--force]` runs one agent job
  per target that is behind.
  - `plan` writes `plan.md` and waits: `proposals apply` has an agent carry it
    out, `proposals reject` drops it, `targets NAME --mark-current` records that
    you did it yourself.
  - `apply` has the agent edit a working copy (a detached worktree for a
    repository). brainkit checks the change, its summary and its file names,
    reading the files themselves and never a diff (inside `paths`, at most
    `max_files`, no symbolic link, no agent or CI configuration, no credential
    or injection-shaped text, no `forbid` term, no eight-word quotation of a
    note above the audience, the target's own `check` command, which may change
    nothing) and delivers exactly what it checked: one commit pushed to
    `brainkit/<target>` with one rolling pull request
    (`pr = true|false|"draft"`, via `gh`), or the changed files copied into
    place with before-images (`proposals undo`).
  - A repository update builds on a branch of the remote, never on a local
    branch. A push that fails is a failed update: the commit is kept at
    `refs/brainkit-kept/<target>` and no branch of the owner's is moved. A file
    target is not overwritten when the owner changed it meanwhile, and `undo`
    refuses once they edited what the update wrote.
  - One plan waits per target (a newer one withdraws the older), and an update
    that failed is not retried until the brain changes or `--force` is given.
  - The commit is made by brainkit under the repository's own Git identity, or
    the account in `[identity] name/email/token_env`. The token is read from the
    named environment variable for the push and `gh` alone, never stored, and
    kept from the agent, commit hooks, the check command and researchkit.
    Generator signatures are left out of messages, refused in changed files, and
    checked for on the finished commit before it is pushed.
  - The owner's edits are kept, and the next update's agent is shown how they
    changed what the last one wrote (`owner-edits.diff`).
- **Linked context**: `[links.<name>]` names a folder or project that lives
  elsewhere and stays there (`url` for a Git remote, `path` for a folder, `repo`
  for a mapped repository). One machine follows each link (`on`, the writer by
  default): the included files that are new or changed are captured as records
  under the link's name, at the commit they were taken from; removed files are
  tombstoned; credentials, keys, symbolic links and oversized files are never
  taken. `brainkit links`, `brainkit links scan [NAME]`, a `links` job (every 15
  minutes, on every machine, each following its own links) and a `links` step in
  the daily round. A remote is followed from the follower's own clone under
  `.brainkit/links/`; a follower that is not the writer delivers through its
  inbox, so a linked folder is never synced as a folder. `history = N` keeps the
  last N commits as one record.
- **A private brain, public targets.**
  - `[git] visibility = "private" | "unverified" | "public"` (default
    `private`): the workspace is pushed only to a remote that is confirmed
    private (a path on this machine, or a private GitHub repository, asked
    through `gh`). A remote on a host brainkit cannot ask is refused until you
    set `"unverified"`; the commit is kept either way.
  - A target is public when `visibility = "public"` says so or GitHub says so
    about its remote. A public target must have `audience = "public"`; brainkit
    refuses to plan or update it otherwise, before any agent runs.
  - A target's repository may live inside the workspace folder
    (`[repos.x] path = "skill"`, relative to the workspace root). The brain's
    Git ignores it and sync does not carry it.
  - `brainkit targets NAME --check` holds your own copy of a target (everything
    beyond its base branch, and the unpushed commit messages) to the rules an
    update is held to. It reads every commit the remote does not have, the index
    and the working tree, and exits 1 on a problem, so it can be a `pre-push`
    hook.
- **The machine's user.** Target updates are committed as the user of the
  machine the job runs on: `[identity]` in that machine's
  `~/.config/brainkit/config.toml` (it applies to every workspace there and is
  never copied into a profile), else that machine's Git identity. A workspace's
  own `[identity]` still wins. `brainkit doctor` shows who that is and where it
  comes from. The token is offered only to `[identity] host` (`github.com`
  unless set).
- `brainkit tombstone` works on a mirror: the request is queued for the writer.
  Capturing bytes an item already has under another label or revision, or after
  the item moved on, files a new observation instead of being ignored. Common
  source and configuration files (`.py`, `.toml`, `.yaml`, …) are filed inside a
  code fence instead of waiting for a converter.
- **A sensitivity ceiling.** `--max-sensitivity LEVEL` (and
  `$BRAINKIT_MAX_SENSITIVITY`; the stricter wins) hides every note above
  `public | client | internal | restricted` from a read command and from
  `brainkit mcp` (whose index resource is not served under one). A target's
  update agent always reads under its audience. A page filed through the gate
  inherits the highest sensitivity among the notes it derives from, however they
  are named and also inside one batch; it keeps its label when filed again
  without one; and a label brainkit does not know is treated as `restricted`.
- **Scheduled research**: `[research] topics` are standing questions re-run
  every `[research] every`; `brainkit research add|list|run|drop` manages
  requests, which an update agent may also make (`research.txt`). A run calls
  researchkit in the configured mode (`fast`, `deep`, `single`, or your own
  `[research.modes.*]`) with `--brain <workspace>`, within `max_runs` and
  `timeout_minutes`. Requests wait for the owner unless `auto = true`.
- **The daily round**: `brainkit refresh` runs `[refresh] steps` (pull,
  normalize, compile, research, update) and writes `dreams/brief-<date>.md`.
  `[refresh] mode = "plan" | "apply"` is the one switch between proposing and
  doing; a target's `update` and an explicit `[compile] review` override it.
  `brainkit brief` prints what is waiting for the owner, how each target stands
  and what is open in the brain. New jobs `research`, `refresh` and `update`
  (off by default).
- **Agent jobs are confined by path.** With Claude Code and no `args_<job>` of
  your own, every agent job (`pull` excepted: it needs your connector list) gets
  tool rules that name its folders, e.g.
  `Read(//<job>/**),Read(//<workspace>/**),Edit(//<job>/**),Bash(brainkit:*)`,
  in place of bare tool names, which pre-approve a tool on the whole machine. An
  agent is started without `GH_TOKEN`, `GITHUB_TOKEN` and the `[identity]`
  token. The workspace guard now covers `.brainkit/local.toml`, and a proposal
  may not set `sensitivity`.
- `brainkit doctor` checks each link, and with `--deep` whether the brain's
  remote is private. It also checks each target (mapped on this machine, a Git
  checkout), `gh` when a target opens pull requests, the `[identity]` token
  variable and the research command.
- Docs: `docs/commands.md` (the full command reference) and `docs/concepts.md`
  (the bundle, the write gate, the retrieval ladder, the agent evidence, the
  limits) hold what the README used to carry inline.
- `brainkit --version`.

### Changed

- **The README is a landing page**: what brainkit is, a quick start, one short
  section per use (workspace, targets, research and refresh, agents), and links
  out for depth.
- **Git is opt-in history for a workspace**
  (`[git] mode = "off" | "local" | "remote"`). Commits happen on the writer;
  brainkit never adds a remote or changes its URL. `raw/`, `inbox/`,
  `sessions/`, `state/`, `dreams/`, `.brainkit/` and the record notes are always
  ignored.
- **`pointer`** in a workspace names the workspace (`--workspace NAME`), so the
  block works from any repository of the project.
- **Grounding** counts what a derived-from note says about itself (its date,
  people, link) as evidence, not only its body.
- **`context` signals**: function words ("can", "use") are no longer reported as
  coverage gaps; a brain that holds records suggests capturing the missing
  source before suggesting public research; record hits are counted apart from
  research runs.
- `--brain` no longer has a hard-coded default; the bundle resolves from
  `--brain`, the workspace, `$BRAINKIT_DIR`, then `./brain`.

## [0.4.0] - 2026-11-30

### Added

- **Landscape pages.** When a researchkit run carries a landscape ledger
  (`publication.landscape.entities`, each with the `urls` that name it), ingest
  writes a page per category under `notes/categories/` and a page per entity
  that at least two of the run's sources name under `notes/entities/`. The topic
  note lists the categories under `## Landscape`. `parent` in the frontmatter
  carries the way back up (entity → category → run). Pages are per run and are
  pruned on re-ingest like report sections. A pack without a ledger is ingested
  as before, and its index is unchanged.

- **researchkit research-pack contract v2.** Ingest checks the materials
  manifest before writing anything. It accepts v1 (no `schema_version`) and v2,
  and refuses an unknown version, an incomplete pack (`complete` not true) or a
  material file whose sha256 differs from the manifest. A `claims.jsonl` whose
  digest differs from `claims_sha256` is refused too.
- **Cited claims in the topic note.** When the run carries `claims.jsonl`, its
  topic note lists the verbatim cited sentences under `## Cited claims`, each
  linked to its source note. With `include_reports=False` the claims replace the
  run's synthesized summary: the brain holds what the sources were cited for,
  not the report's prose.
- **Run ledger** (`.brainkit/ledger.jsonl`): one row per run, URL and content
  digest. A re-ingest skips a capture this run already merged, and the
  provenance trail survives later rewrites.

### Changed

- **Descriptions carry no link syntax.** A note's one-line description is shown
  on other pages (an index, a parent's list), where a relative link inside it
  resolved against the wrong page and lint reported a dead link. Links in
  descriptions are reduced to their label.

- **`context` leaves superseded notes out by default** (the read-path guard). A
  note another note supersedes no longer reaches the answer pack an agent acts
  on. `--include-superseded` (CLI) and `include_superseded` (MCP) bring it back
  for history questions. `search` still ranks it below its replacement.

## [0.3.0] - 2026-10-20

The brain becomes trustworthy to write into and measurable to search. Every
v0.2.0 data-loss bug found in review is fixed and pinned by a byte-level golden
test against v0.2.0 output; ranking changes now ship only through a labelled
eval with dev/held-out splits.

### Added

- **Eval harness.** `brainkit eval CASES.jsonl` scores Recall@5, MRR, nDCG and
  false positives on no-answer queries. `tests/eval/` holds a pinned corpus,
  lexical/paraphrase/relational/title/negative/multilingual/lifecycle strata,
  per-split floors, and a cluster-bootstrap experiment runner. Each ranking
  decision is recorded in `docs/eval/decisions/`.
- **Agent-facing reads.** `--json` on the read commands (`schema: "brainkit/1"`,
  JSON errors); `read` at abstract/outline/full depth or one `--section`;
  `verify` a quotation against a note; `search --explain` and `--why`;
  `context --budget/--exclude`; `lint --gaps`; `export llms-txt`.
- **Query variants.** `search --also "…"` fuses agent-written paraphrases (RRF,
  original query weighted 2x, skipped when the original is confident).
- **Trust labels.** Computed, never stored: `derived`/`unsourced` for
  agent-written notes without a human verification, `superseded`, and hygiene
  flags for hidden characters, hidden markup, injection-shaped text and
  credentials. `lint` checks grounding (quotes, dates and numbers must occur in
  the sources a note derives from), `^[path:Lx-y]` locators, supersession and
  derivation chains.
- **Cross-run subject notes.** Agent-authored notes keep an append-only history
  below `<!-- brainkit:history -->`; `<!-- brainkit:keep -->` regions survive
  regeneration; replaced captures are archived under `notes/sources/.captures/`.
- **Time and drafts.** `--as-of DATE` and `--include-drafts` on search/context.
- **Rung 2, opt-in.** `brainkit vectors pull|build|status|export|import` and
  `--vectors`: a pinned 256-dimension static embedding model, stdlib-only
  inference, fused by RRF. `vectors pull` is brainkit's only network access.
- **Answer-level check.** `tests/eval/answer_check.py` runs real agents on 20
  fixed questions (CLI + skill vs MCP) and scores consultation, citations,
  superseded decisions and gaps deterministically; results are in the README.
- **MCP server.** `brainkit mcp` serves the brain read-only over stdio (protocol
  2026-07-28 and 2025-11-25).
- **Claude Code plugin.** `.claude-plugin/` packages the skill, plus an opt-in
  SessionStart hook (`BRAINKIT_HOOKS=1`) that prints the brain pointer.
- Markdown links count as graph edges; `aliases` keep old slugs resolvable;
  `ingest-notes --namespace` gives imports a stable origin.

### Changed

- **Ranking** (each change measured): abstention on low-confidence queries, an
  exact title match ranks first, citations propagate half their score to
  unmatched parent notes, superseded notes are halved. Multilingual tokenization
  (accent folding, compounds, CJK bigrams).
- **Write safety.** One OS-level writer lock, atomic writes that preserve file
  mode, symlink confinement. Rewrites refuse a >30% shrink, a rewritten history,
  or a changed type; `--expect-digest` gives compare-and-swap; list fields merge
  instead of being replaced. Refusals exit 1.
- **Provenance admission.** A title alone is no longer provenance; title-only
  imports pass with a warning for one more minor version.
- A no-op ingest writes nothing, including the log; counts are real.
- `context` counts represented runs over plural `projects` and calls archived
  pages "source archives".
- README: the withdrawn gbrain BrainBench P@5 figure is no longer cited.
- CI validates an ingested brain with the independent OKF v0.2 validator
  (`scaccogatto/okf-skills`, pinned).

### Fixed

- A failed or leaked synthesis no longer overwrites a good topic note.
- Imported notes with the same title no longer overwrite each other; an import
  can no longer shadow a slug at another level (`duplicate-slug` lint error).
- Re-ingesting a URL merges provenance instead of dropping it.
- Typed frontmatter (numbers, lists, nested values) round-trips unchanged.

## [0.2.0] - 2026-09-07

The brain becomes a pyramid. Notes now sit at four levels — domain, topic,
report, source — with an index at each, so an agent descends from a map to a
primary source instead of searching a flat namespace. Bundles are Open Knowledge
Format v0.2 conformant, verified with an external validator, and re-ingesting a
research run is inert down to the byte.

Existing brains keep working; run `brainkit rebuild` once to migrate their
frontmatter and regenerate the indexes.

### Added

- **The brain is a pyramid.** A boosted researchkit run already contains a
  hierarchy — a parent over sub-projects — and ingest used to flatten it into
  sibling topic notes. The parent now becomes a `domain` note (`notes/domains/`)
  linking down to its topics, each topic carries a `parent`, and report sections
  are linked from the topic that produced them. Four levels: domain → topic →
  report → source.

- `brainkit context "query"` — the same ranked hits as `search`, plus the
  descent path to each and mechanical **coverage signals**: which query terms
  appear nowhere in the brain, how many research runs are represented, whether
  any primary source matched, how many hits are social-tier. Deliberately not
  called `think`: these are retrieval gaps, and brainkit has no model with which
  to claim anything about knowledge gaps.

- `brainkit lint` — read-only integrity check (dead links, unreachable notes,
  duplicate URLs, drifted `corroboration`, bad dates, case-folding path
  collisions, a stale index) with `--as-of DATE` so a CI run is reproducible and
  cannot turn red without a commit. Staleness and index size are _warnings_ and
  do not fail the gate; `--warnings-as-errors` opts in.

- `brainkit rebuild` — re-derives what brainkit owns (frontmatter encoding,
  `corroboration`, every index) and rewrites only what changes. Separate from
  `lint` so lint keeps a read-only contract. This is the migration path for
  brains written by an older version.

- OKF v0.2 conformance: an `index.md` at every level (§8 progressive
  disclosure), `okf_version` in the bundle-root index (§12), date-grouped
  `log.md` (§9), `generated: {by, at}` actors (§5.2, superseding `ingested_at`),
  `tags` from the run's research keywords (§4.1), and `description` on every
  synthesized note. Verified against an external OKF validator.

- A resolved wiki-link graph: `[[slug]]` links have been written into topic
  notes since v0.1 and never read back. `link_graph()` now resolves them into
  edges and backlinks, and lint uses them for dead-link and reachability checks.
  Body links are read only from notes brainkit or a human authored — a scraped
  article _about_ wikis quotes `[[note-name]]` as an example, which invented 94
  dead links on a real corpus. Any note may instead carry an explicit `related`
  list, which is how a report section or an annotated source gets a real edge.

- A material that is not valid UTF-8 no longer aborts the whole ingest. One bad
  byte in one scraped page used to lose every source in the run, with an error
  that did not even name the file; undecodable bytes are now replaced and the
  repair is reported in `IngestReport.repaired_sources`.

### Changed

- **Frontmatter values are JSON-encoded.** They are now always parseable YAML —
  46% of the notes in a real 87-note brain previously failed `yaml.safe_load`,
  every case a title containing `": "`, because values were emitted unquoted.
  Encoding also removes YAML's implicit-type traps, which quoting-only-when-
  necessary does not: left plain, a title of `007` loads as the integer 7,
  `12:00:00` as 43200 and `2026-01-01` as a date, and which of those fire varies
  between YAML 1.1 and 1.2 consumers. Structure is preserved — `tags` stays a
  list, `generated` stays a mapping. Run `brainkit rebuild` to migrate.

- **`index.md` is a map, not a listing.** It carries domains and topics and
  links to each level's own index; it no longer inlines every source under every
  topic. That listing measured 17.9 KB at 4 topics and 83 sources, which
  extrapolates past 450 KB at a hundred topics — an artifact no agent can afford
  to load, describing a brain it is meant to make navigable. The same corpus now
  produces a 2.7 KB root index at 1185 sources.

- Ranking is BM25 with per-level length normalization plus a level prior
  (domain > topic > report > source), replacing raw term frequency with a flat
  2x kind boost. The generated `## Topics`/`## Sources` link lists are excluded
  from scoring, so a domain note no longer inherits the vocabulary of everything
  beneath it. Ties break on query coverage, then level, then content date. The
  constants are BM25 defaults and the prior keeps the old 2x ceiling — untuned,
  because there is no eval set yet.

- Report sections are ingested by default (`--no-include-reports` opts out), and
  chunking stops at the first raw-archive heading, so the analysis becomes notes
  and the per-provider dumps — which outnumber it roughly 4:1 — do not.

- `search` hits carry their level and their parent; the CLI prints the level
  next to the score, because an agent should decide from a reason rather than a
  bare number.

### Fixed

- **`rebuild` could destroy a value.** It reconstructed frontmatter from
  `Note.meta`, a flat string mapping that cannot distinguish a value written as
  the JSON string `"null"` from one written as the literal `null` — so a title
  of "null" became an actual null, and "25" became a number. Rewrites now work
  from the raw frontmatter text via `raw_frontmatter()`.

- A frontmatter key containing a colon was written correctly and then read back
  wrong, because the reader partitioned on the first colon. Quoted keys are now
  scanned before the split.

- A leading byte-order mark made a note's entire frontmatter invisible.

- `## Report sections` was not excluded from scoring, so a topic note inherited
  the vocabulary of the sections it links to — the same defect already fixed for
  `## Topics` and `## Sources`, missed when the section was added.

- Lone surrogates (which cannot be encoded as UTF-8 at all, and so aborted the
  write) and the U+FFFE/U+FFFF non-characters are now escaped alongside DEL and
  the C1 block. Whitespace is collapsed inside list and map values too, not only
  in top-level strings.

- **A source note's body could end up wearing provenance it did not come from.**
  When two runs archive one URL the fuller capture wins, but the note merged
  _every_ citing run's attribution onto it — so pruning the run that supplied
  the body left the body behind, credited to runs that never fetched it. The
  supplying run is now recorded as `content_from`, and `lint` reports
  `orphaned-content` when it stops citing the note.

- **`topics` and `projects` grew without bound on every re-ingest.** They were
  stored comma-joined and split on `,`, but a researchkit topic is a sentence
  and most contain commas, so the stored value could not be split back into the
  items that went in and the whole topic was appended again each run. Both are
  now JSON lists.

- **Re-ingesting identical input is now inert down to the byte.** It used to
  rewrite every note: `generated.at` always moved, and for a URL archived by two
  sub-projects the note's title, body, `providers` and metadata oscillated
  between the two archives on every run. A note is now left untouched when only
  its timestamp would change, `providers` is a union, and the fuller archive
  wins deterministically.

- Report notes were deleted before being rewritten, which defeated the unchanged
  check; stale sections are now removed after the write instead.

- `_description` skipped a heading and its first sentence together when they
  were separated by a single newline — which is exactly how researchkit writes
  `## Executive Summary` — and then settled on a `---` rule as the description.

- Frontmatter no longer emits DEL or C1 control characters literally. `json`
  leaves them as-is and YAML 1.2 §5.1 excludes them, so mojibake from one
  mis-decoded scraped page was enough to make a note unparseable.

- Index links resolve from the file that contains them; per-level indexes
  previously emitted bundle-root-relative paths that resolved nowhere.

## [0.1.0] - 2026-07-22

### Added

- Codex support at Claude-Code parity: the brainkit skill is discoverable by
  Codex and other Agent-Skills-standard agents via an `.agents/skills/` symlink
  (source of truth stays `.claude/skills/`); AGENTS.md remains the shared
  instruction file.

- Agent-discovery pointer: `brainkit pointer [--write FILE]` prints a short
  marker-fenced snippet for AGENTS.md/CLAUDE.md (brain path + search usage);
  `--write` appends idempotently and UPDATES the fenced block in place when the
  brain path changes. The path is used as given, so the default `./brain` stays
  portable in committed files.
- Deterministic corroboration: source notes carry `corroboration: <N>` — the
  count of research runs citing the URL, derived from the `projects:` list by
  one shared function on both the write and prune paths (no LLM judgment, no
  drift).
- OKF alignment: source notes carry a `description:` blurb (the same derivation
  the index uses), and every ingest appends one line to a root-level `log.md`
  journal (OKF reserved filename; outside note discovery) — a git-diffable
  record of what was written when.

- Search hits surface their trust tier: source notes found via social queries
  print a `(social)` marker (user-generated content is the classic poisoning
  vector), and `content_digest` from researchkit materials passes through to
  source notes for content lineage across re-downloads.

- Freshness-aware search ranking (deterministic): equal-relevance hits now break
  ties by content date — `published` from the source material, newest first;
  undated notes rank last rather than borrowing freshness from their ingest
  time. Day-ordinal comparison (machine-independent: no local-time
  `timestamp()`, pre-1970 dates need no special case), and the CLI prints the
  date next to each hit. Plain recency logic, no LLM judgment, no decay windows.

- Research metadata passthrough (E2E completeness audit, 2026-07-11): source
  notes now carry `source_type`, `content_kind`, `published`, and `final_url`
  from the material frontmatter; on shared-URL merges, fields the newer material
  lacks keep the existing note's value (union semantics — provenance is never
  lost).

- Boosted-run ingestion (field feedback, 2026-07-08): `ingest` recurses into a
  boosted researchkit run's `subprojects/*` (each a normal project) and
  understands the boost-shaped parent `result.json`
  (`overarching_topic`/`super_summary`), so deep runs no longer ingest to just a
  topic note. Un-run sub-projects are reported, not fatal. Sub-project brain
  identity is parent-qualified (`<parent-run>/<sub>`) because researchkit sub
  names repeat across boosted runs — re-running a boosted topic no longer prunes
  the previous run's sub notes.
- `ingest --include-reports`: chunks `report.md` `##` sections into
  `type: report` notes with project provenance — materials-thin runs stay
  queryable. The splitter is fence-aware (`## ` inside code blocks is content)
  and repeated headings get distinct `-2`/`-3` notes instead of overwriting each
  other.
- `ingest-notes <file|dir>`: ingest arbitrary frontmattered markdown from any
  producer. Notes with a `url` join the deduplicated source notes; other
  provenance-carrying notes land in `notes/imported/`; anonymous free text is
  still rejected (the write gate is provenance, not producer).
- Search: `--kind topic|source|report|note` filter, and a 2x score boost for
  synthesized topic/report notes so long chatty source archives stop outranking
  on-domain knowledge (cross-corroborated relevance feedback).
- CLI `-v/--verbose`: per-file skip reasons on ingest
  (`skipped materials/003-….md: no 'url' in frontmatter`).

### Fixed

- Report-note prefix collision (found by a 900-source live audit): a boosted run
  under a long parent name truncated every `<parent>/sub_NN` slug to the same
  prefix, so each sub-project's stale-prune deleted its siblings' report notes
  (262 written, 63 surviving). The prefix now carries a name-digest suffix, same
  identity trick as topic notes.
- cwd footgun under `uv run --directory`: relative project paths are resolved
  against the shell's `$PWD` when it differs from the process cwd, and a missing
  `result.json` error now prints the exact absolute path that was tried instead
  of misdiagnosing an un-run project.

- Richer index nodes: every source line in `index.md` now carries a one-line
  description (the note's first prose paragraph, truncated), so agents can pick
  sources from the index without opening each note.
- Integration hardening (cross-review + live agent QA): ingestion is
  manifest-driven (stale material files from earlier runs are ignored; glob
  fallback without a manifest), source-note identity is the URL even when
  citation titles drift between runs (digest-verified, hash-collision fallback),
  and search hits without a URL (topic notes) cite their research run instead.
- Brain building: `brainkit ingest` turns researchkit projects (result.json +
  downloaded materials) into a Git-native brain of frontmattered notes — topic
  notes with wiki-links, deduplicated source notes that accumulate topics across
  runs, and a generated `index.md`.
- Cited retrieval: `brainkit search` (title-weighted lexical scoring) plus
  `list`/`index` commands and the `brainkit` console script.
- Claude Code skill (`.claude/skills/brainkit`) for answering from the brain
  with source citations.

- `parse_note` / `Note`: markdown documents with `---` frontmatter.
- `slugify`: unicode-folding kebab-case slugs.
- Full toolchain: uv packaging, ruff, strict mypy, pytest with branch coverage,
  pre-commit, CI quality gate, and release automation.

[unreleased]: https://github.com/Paldom/brainkit/compare/v0.9.1...HEAD
[0.9.1]: https://github.com/Paldom/brainkit/releases/tag/v0.9.1
[0.9.0]: https://github.com/Paldom/brainkit/releases/tag/v0.9.0
[0.8.1]: https://github.com/Paldom/brainkit/releases/tag/v0.8.1
[0.8.0]: https://github.com/Paldom/brainkit/releases/tag/v0.8.0
[0.7.0]: https://github.com/Paldom/brainkit/releases/tag/v0.7.0
[0.6.0]: https://github.com/Paldom/brainkit/releases/tag/v0.6.0
[0.5.1]: https://github.com/Paldom/brainkit/releases/tag/v0.5.1
[0.5.0]: https://github.com/Paldom/brainkit/releases/tag/v0.5.0
[0.4.0]: https://github.com/Paldom/brainkit/releases/tag/v0.4.0
[0.3.0]: https://github.com/Paldom/brainkit/releases/tag/v0.3.0
[0.2.0]: https://github.com/Paldom/brainkit/releases/tag/v0.2.0
[0.1.0]: https://github.com/Paldom/brainkit/tree/045c19d
