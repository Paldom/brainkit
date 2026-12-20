# Targets, research and what arrives by itself

## Targets: the outputs a project keeps current

A workspace may declare targets (`[targets.*]` in `brainkit.toml`): a
repository's docs, a status note, an article. Each has an `audience`, the most
private knowledge that may reach it.

```bash
brainkit brief                          # what is waiting for the owner; how each target stands
brainkit targets                        # each target, and how far behind it is
brainkit targets docs                   # the notes that target has not absorbed yet
brainkit --max-sensitivity public context "<question>"   # read as the target's audience
brainkit targets docs --mark-current    # after you updated it yourself, in this session
brainkit targets docs --check           # before a push: nothing private in it
brainkit proposals list                 # drafted update plans that wait for the owner
```

- When your work changes what a target should say, update the target too. Read
  what it has not absorbed under its audience, make the smallest edit, then
  `--mark-current`.
- Nothing above the audience reaches a target, reworded or not. A public target
  takes nothing from a private note. To publish part of a private item, the
  owner makes that part public (capture it as its own public item).
- The owner's edits to a target are the truth. Keep them.
- Do not sign a target, a commit or a pull request with a tool or model name.
- `brainkit proposals apply <id>` carries out a drafted plan. Only when the
  owner says so. `brainkit update` and `brainkit refresh` start unattended agent
  jobs: run them only when the owner asks.

## Research

```bash
brainkit research add "<a precise question>"   # queue it; the owner runs it
brainkit research run "<topic>"                # run it now
brainkit ingest <path-to-a-researchkit-run>    # file a finished run
```

`research run` exits with code 3 when no research tool is installed. Then
research it yourself: search the web, prefer primary sources, capture each page
you rely on (`--channel web`, the page's address as `--id` and `--url`), write a
short summary whose every claim names its page, and capture that too. Tell the
owner what you found and what you could not confirm.

What research runs brought in is public unless something marks it private. In a
brain that an older setup made private as a whole, `brainkit privacy research`
lists what would become public; `brainkit privacy research public` does it, on
the owner's word.

## What arrives by itself

| Route            | How                                                                                                                                |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| Drop folder      | files in `<workspace>/drop/` are filed within minutes; `drop/private/` makes them private                                          |
| Watched folders  | `brainkit watch add <folder>`: a synced Drive or Dropbox folder, filed like the drop folder. When it refuses a name, pass `--name` |
| Agent sessions   | Claude Code by hook, Codex by the scheduled pass; private; searchable where records are turned on                                  |
| Connectors       | `brainkit sources add <name> --kind slack --tool mcp__<server>__<tool>`: name only tools that read                                 |
| Owner statements | `brainkit statements` lists what the owner decided in sessions; `--keep <id>` files a real one                                     |

A new source (a watched folder, a connector source) is asked about once: is
everything from it private, and may anything be used from it? Until answered it
is private with no note. `brainkit watch set <name> private --use "..."` and
`brainkit privacy source <name> private --use "..."` record the answer.

A file brainkit kept but cannot read (an image, a recording): offer to describe
it. Read the original, write the text, and capture it under the same channel as
`<its id>.description.md`.
