# Writing back, and keeping the brain sound

## The levels of a brain

| Level     | What it is                                        | Where             |
| --------- | ------------------------------------------------- | ----------------- |
| `record`  | one original the owner kept (meeting, file, chat) | `notes/records/`  |
| `source`  | one archived web page: primary evidence           | `notes/sources/`  |
| `topic`   | one research run's own summary                    | `notes/topics/`   |
| `domain`  | a large research run: the map over its topics     | `notes/domains/`  |
| `report`  | one section of a run's analysis                   | `notes/reports/`  |
| `subject` | a page written across several runs                | `notes/subjects/` |
| `note`    | anything else imported with provenance            | `notes/imported/` |

`brainkit map` walks all of them. A record or a source is evidence; a summary is
a way to find it.

## Writing a page back: only through the gate

brainkit writes no pages by itself, and you write one only when the owner asks.
Keeping an original is `capture`; a page is `ingest-notes`.

```bash
brainkit ingest-notes <file-or-dir>                  # markdown with provenance
brainkit ingest-notes note.md --expect-digest <sha>  # update only if unchanged since read
brainkit ingest-notes page.md --namespace gold       # one identity for a page you maintain
```

- Search before writing. If a note exists, update it (`read <id> --json` gives
  `content_sha256` for `--expect-digest`).
- A page names what it was built from: `derived_from` holds the ids of the notes
  you actually read. It is as private as the most private of them.
- `use:` and `gold:` lines in a page you import are ignored. Only the owner's
  commands (`capture --use`, `label --use`, `capture --gold`, `gold`) set them.
- A newer source you can trust overwrites what a page says: put the new fact in
  place of the old, cite the newer note, and keep one dated line of what it
  replaced ("until 2026-06-02: 1 May"). The originals stay as they are.
- When the whole page is replaced: write the new note with
  `supersedes: ["old-id"]` and set `superseded_by: "new-id"` on the old one.
- A large shrink of an existing note is refused unless `--force`.
- `RULES.md` at the workspace root is the owner's rulebook. Read it before
  writing anything. Never edit it.

## Checks

```bash
brainkit lint                # read-only; exits 1 on errors only
brainkit lint --gaps         # also what the brain is thin on
brainkit rebuild             # re-derive what brainkit owns
brainkit doctor              # this machine and workspace: roles, jobs, reachability
brainkit jobs status         # each scheduled job and how its last run went
```

`lint` never writes; `rebuild` may. When the session start says a scheduled job
is not doing its work, run `doctor` and `jobs status` and tell the owner what
they say.

## Inside an unattended job

In a job brainkit started (`pull`, `update`, `research`) you may only read the
brain. Write what the job's `prompt.md` asks for, where it says. `capture`,
`label`, `gold` and `forget` are not available there.
