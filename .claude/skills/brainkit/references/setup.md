# Setting up a brain, and the machines that hold it

## A brain for a project

```bash
brainkit setup                      # in the project's repository: name = the folder's
brainkit setup acme --repo ~/git/api --repo ~/git/web
brainkit setup acme --under personal   # also a sub-brain of the workspace "personal"
```

`setup` creates the workspace beside the code (`~/brains/<name>`, never inside a
repository), links the repository, creates `drop/`, pins this machine's name and
installs the background timer. It is safe to run again. Tell the owner where the
`drop/` folder is.

- **Before the first setup of a project, ask whether its brain already exists on
  another of the owner's machines.** If it does, join it (below): two separate
  setups make two separate brains that nothing merges.
- When `setup` refuses, it says what it needs from the owner. Relay that; do not
  work around it.
- Ask before adding `--pointer`: it writes the pointer into the repository's
  `AGENTS.md`, a committed file that names the workspace.
- No brain linked to this folder? Say so, and offer to set one up or to link the
  repository to an existing workspace (`brainkit doctor`, run outside any
  workspace, lists them). Do not create one unasked.

## Brains in levels

A workspace can name others as its sub-brains (`brainkit subs add <name>`, or
`setup <name> --under <main>`). A question to the main brain is also put to
each. A project brain also reads the brain above it, with nothing to configure:
what the owner keeps for all projects is found from inside each. A hit that
names a `brain` lives there: read it with `--sub <brain>`; to change it, act on
that workspace (`--workspace <brain>`).

## Several machines: one writes, the others mirror

```bash
brainkit setup acme --join studio.local:brains/acme   # on a second machine: a mirror
brainkit machines                                     # who is who, and when each was last seen
brainkit role                                         # what this machine is
brainkit role writer                                  # make THIS machine the writer
```

- One machine is the writer: it files what arrives and runs the jobs. Every
  other machine is a mirror: it reads everything, and what is captured there is
  queued and sent to the writer. Do not work around that by editing files.
- "Make this machine the writer": run `brainkit role writer` on it. It asks the
  old writer to step down and checks first. If a check fails, it prints what is
  missing: ask the owner before going on.
- The old writer is gone (off, lost): `role writer` says when it was last seen
  and what would need filing again. Put that to the owner. Only on their yes:
  `brainkit role writer --force --yes`. Nothing the old writer held is deleted;
  when it comes back it keeps a copy and re-sends what only it had.
- The other machines find out by themselves at their next sync.
- The session start says which machine this is. When it says the roles are in
  conflict, nothing is written until it is settled: show the owner the message
  and run `brainkit doctor`.
- On a mirror, `label`, `gold`, `privacy` and `forget --purge --yes` are carried
  out on the writer over ssh. When it cannot be reached, say so.
