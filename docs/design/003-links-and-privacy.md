# 003 — linked context, a private brain, and the machine's user

Date: 2026-11-30 · Status: implemented, unreleased · Guide:
[../workspace.md](../workspace.md#linked-context-other-projects-and-folders) ·
Builds on [001](001-workspace.md) and [002](002-targets.md)

## The questions

After targets ([002](002-targets.md)), the owner asked for three things:

1. **Remote context.** Folders relevant to the brain that are not in it but
   linked, such as another project that is built continuously; and how sync
   between machines works in that situation.
2. **A private brain with public targets.** The brain is always a private
   repository; a target, even one inside it, may be public (an open-source skill
   project, for example). Context and research stay private.
3. **Git as the machine user.** Target updates are committed, by default, as the
   user of the machine that makes them.

## How it was decided

- **Research.** One time-boxed researchkit run on linking outside context
  (2026-11-30, three sub-investigations: how tools reference a folder they do
  not own; how to take a linked folder in incrementally; how linked context
  works across machines).
- **The design already in place.** One writer per path, bronze as the only way
  in, and records as evidence ([001](001-workspace.md)) decided most of it: a
  link had to be another way of capturing, not a second kind of storage.
- **An independent review** of the finished code, as in [002](002-targets.md).
- **A trial** against a real repository, listed under
  [What was verified](#what-was-verified).

## The decision

### Links

**A link is followed, not mounted.** `[links.<name>]` names a folder (`path`), a
mapped repository (`repo`) or a Git remote (`url`). Nothing in the workspace
points at it: no symbolic link, no submodule, no path the sync would have to
understand. One machine reads it and captures the included files that are new or
changed, each as a revision of an item in `raw/` (channel = the link's name, id
= the file's path, revision = the commit). From there the file is a record like
any other: searchable, citable, labelled, able to put a target behind.

Reading in place was the alternative. It was not chosen because a brain that
answers from a folder it does not hold cannot cite what it read (the file
changes under the citation), cannot label it, and answers differently on every
machine.

**One follower per link.** `on` names it; the default is the writer. Two
machines with different checkouts of one project would otherwise take turns
replacing each other's view, and revisions are ordered by when they were seen.

**Sync carries what was taken, never the folder.**

| The link points at          | Follower             | Reaches the other machines            |
| --------------------------- | -------------------- | ------------------------------------- |
| a Git remote                | the writer, by clone | as records, through the normal sync   |
| a folder on the writer      | the writer           | the same                              |
| a folder on another machine | that machine (`on`)  | inbox batch, sync, admitted by writer |

A remote is the form for a project that is built continuously: the always-on
machine follows it, and nothing waits for a laptop. The clone lives under the
follower's `.brainkit/links/`, which is never synced.

**A link takes little.** The default is `*.md` and `docs/**`. Folders that
cannot match are not walked. Credentials, keys, symbolic links, empty files and
files over 512 KB are never taken, whatever `include` says. Commit history is
opt-in (`history = N`), because it changes with every commit and every change
puts targets behind.

**A removed file is tombstoned**, by a request that also works from a mirror: a
follower that is not the writer cannot write `raw/`, so it publishes the request
to its inbox and the writer applies it when it admits the batch.

### A private brain, public targets

**The brain is pushed only where it is confirmed private.**
`[git] visibility = "private"` is the default: a path on this machine, or a
GitHub repository `gh` says is private. A host brainkit cannot ask is refused
until the owner vouches for it (`"unverified"`). Publishing a brain is possible
and has to be said (`"public"`).

**A public target is written for the public.** A target is public when the owner
says so or GitHub says so about its remote. Its `audience` must then be
`public`, and brainkit refuses to plan or update it otherwise, before any agent
runs. This is what makes a public target safe beside a private brain: the agent
reads only public notes, so everything else in a change is a leak the checks can
catch, instead of something the agent was entitled to use.

**A target may live inside the workspace.** Its repository is its own: the
brain's Git ignores it and sync does not carry it. Work done by hand there, with
the whole brain as context, is the one path the update checks do not cover, so
`brainkit targets NAME --check` applies the same content rules to the owner's
own copy, and can be a `pre-push` hook.

### The machine's user

**Updates are committed as the user of the machine that makes them.** That is
`[identity]` in the machine's own configuration when set, else the machine's Git
identity. It is a fact about the machine, so it is merged as a machine layer and
never written into a profile that travels; a workspace's own `[identity]` still
wins.

## What research changed

The run confirmed the shape (a stable name per link with the real path kept per
machine; one designated reader; an always-on machine following a Git remote in
preference to a folder; a snapshot wherever a known revision has to be cited)
and changed these details:

| Finding                                                                                     | What it changed                                                                                                |
| ------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| An unmounted share, a dangling link or an unreachable remote looks like an empty folder     | A scan that finds none of the files it had tombstones nothing: absent is not removed                           |
| Check the commit first, hash last                                                           | A remote whose commit and patterns are unchanged is not read again                                             |
| Cite every excerpt at a full commit id, and say how old the snapshot is                     | A record's `revision` is the full id; a remote's files are dated by their commit, not by when they were cloned |
| Symbolic links that work on one machine arrive broken on another                            | Nothing in the workspace is ever a symbolic link, and none is followed in a linked folder                      |
| Ignore files are not access control; planted instruction files in a repository are followed | Secrets are left out by name and by pattern before anything is captured; linked text is data like any note     |
| A Git index must not be synced between machines                                             | The follower's clone lives under `.brainkit/`, which never leaves the machine                                  |

## What review changed

A second agent that had not seen the design reviewed the finished code and
reported ten defects, nine of them reproduced. Four more were found and fixed
before it reported (a link name that could leave the workspace, a URL or branch
read as a Git option, two remote forms mistaken for a path on this machine).

| Found                                                                                           | Now                                                                                                          |
| ----------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `--check` read the working tree only: text in an unpushed commit, or staged, was reported clean | It reads every commit the remote lacks (all of them without a remote), then the index, then the working tree |
| A file reverted to earlier bytes, or relabelled, kept its old record                            | Seeing known bytes again under another label or revision is a new observation and becomes the latest         |
| `gh` was asked without the machine user's token, so a public target could read as unknown       | It is asked as the machine's user; a declared visibility is read whatever its spelling                       |
| The machine user's token was offered to any https host a link named                             | A token goes only to `[identity] host` (github.com unless set), for links and for pushes                     |
| A file gone and back before the writer looked could end up hidden                               | Tombstone requests are applied in the order they were made, and wait for a capture still on its way          |
| The privacy check read the fetch URL; the push went elsewhere                                   | Every push URL of the remote is checked                                                                      |
| A payload named `tombstones.json` was read as tombstone requests                                | Only a batch brainkit named as one is                                                                        |
| The follower's state file was the only memory of what was taken                                 | `raw/` is the memory; the state only says where a follower is ahead of it                                    |
| Some credential files were not on the never-list                                                | The list is wider and matched whatever the case; a leading `/` in a pattern is read as written               |
| A nested repository could still be added to the brain's Git                                     | Embedded repositories are dropped from the index before every commit, declared or not                        |

## What was verified

On the owner's machine, 2026-11-30:

- A link to a real repository as a folder took 8 documentation files and, with
  `history = 10`, its commit log, each at the checkout's commit; the same
  repository as a remote was cloned under `.brainkit/links/` and gave the same
  files. The records were found by search.
- A second scan with nothing changed took 0.12 seconds once folders that cannot
  match were skipped (5 seconds before).
- The tests cover the mirror path end to end: a mirror follows a link, the
  writer admits its batches, a file removed on the mirror is hidden on the
  writer and shown again when it returns.

Not verified live: a link followed from a second physical machine, and a push
refused by a real public GitHub remote (`gh` is exercised with canned replies).

## Deliberately not built

- Reading a linked folder in place at query time.
- Symbolic links, submodules or subtrees inside the workspace.
- Two followers for one link, or reconciling two machines' views of it.
- Following a link on a file-change event. A scan every 15 minutes is the price
  of having no daemon.
- Asking any host other than github.com whether a repository is private.
- Rewriting a public target's history when a leak is found after the fact.

## Risks that remain

- A link's records are as fresh as the follower's last scan, and a follower that
  is off follows nothing. `brainkit links` and the brief show the last scan.
- A linked project's text is data, but it is data an agent reads. Trust labels
  mark instruction-shaped text; they do not remove it.
- `--check` reads the owner's copy when it is run. It protects a push only when
  it is run before one, by hand or as a hook.
- Whether a repository is public is known for GitHub alone. Elsewhere it rests
  on `visibility` being declared.
