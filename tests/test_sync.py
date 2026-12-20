"""Sync: real rsync between a writer and a mirror, real git, canned ssh."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from brainkit import sync
from brainkit import workspace as wsp
from brainkit.sync import SyncError, SyncReport
from brainkit.workspace import Workspace

Reply = tuple[int, str, str]  # returncode, stdout, stderr

REMOTE = "me@hub:brains/acme"
RSH = ["-e", "ssh -o BatchMode=yes -o ConnectTimeout=5"]


def _write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _tree(root: Path, *prefixes: str) -> dict[str, str]:
    """Every file under ``root`` (whose path starts with a prefix) -> its text."""
    return {
        rel: path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and (rel := path.relative_to(root).as_posix()).startswith(prefixes or "")
    }


def _mirror(root: Path, peer: str, extra: str = "") -> Workspace:
    """A mirror of ``hub``. The profile is the writer's to replace, so the
    peer address lives in the machine-local file, which never syncs."""
    wsp.init(root, overrides={"sync": {"writer": "hub"}})
    local = f"[sync]\npeer = {json.dumps(peer)}\n{extra}"
    _write(root / ".brainkit" / "local.toml", local)
    return wsp.load(root)


def _writer(root: Path, **git: str) -> Workspace:
    """A workspace this machine writes, with the given ``[git]`` settings."""
    return wsp.init(root, overrides={"git": git})[0]


@pytest.fixture
def pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Workspace, Workspace]:
    """A writer (``hub``) and a mirror (``testbox``) in two folders."""
    monkeypatch.setenv("BRAINKIT_MACHINE", "hub")
    writer, _ = wsp.init(tmp_path / "hub" / "acme")
    monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
    return writer, _mirror(tmp_path / "laptop" / "acme", str(writer.root))


def _fill_writer(root: Path) -> None:
    _write(root / "brain/notes/a.md", "A\n")
    _write(root / "brain/notes/deep/b.md", "B\n")
    _write(root / "brain/.brainkit/cache.bin", "the writer's cache\n")
    _write(root / "brain/notes/.a.md.tmp-1", "half written\n")
    _write(root / "raw/r1/item.json", "{}\n")
    _write(root / "dreams/d1/plan.md", "plan\n")
    _write(root / "eval/q.yaml", "q\n")
    _write(root / "sessions/hub/claude-code/s1.jsonl", "{}\n")
    _write(root / "state/hub/jobs.json", "{}\n")
    _write(root / "inbox/other/b9/x.md", "another machine's capture\n")
    _write(root / "unlisted.txt", "the writer's own business\n")
    with (root / "brainkit.toml").open("a", encoding="utf-8") as profile:
        profile.write("\n# edited on the writer\n")


OWN = (
    "inbox/",
    "sessions/testbox/",
    "state/testbox/",
    "brain/.brainkit/",
    ".brainkit/local.toml",
    "scratch.txt",
)


def _own(root: Path) -> dict[str, str]:
    """What this machine owns, as it is. Not its card: that says when it last
    synced, so it differs after every sync."""
    tree = _tree(root, *OWN)
    tree.pop("state/testbox/machine.json", None)
    # (And not what brainkit itself keeps beside the bundle: a lock, and the
    # file that says whose copy this folder is.)
    tree.pop("brain/.brainkit/job.lock", None)
    return tree


def _fill_mirror(ws: Workspace) -> None:
    _write(ws.inbox / "b1" / "c.md", "captured here\n")
    _write(ws.sessions / "testbox/claude-code/mine.jsonl", "{}\n")
    _write(ws.state / "jobs.json", "{}\n")
    _write(ws.bundle / ".brainkit/index.bin", "the local index\n")
    _write(ws.root / "scratch.txt", "not brainkit's\n")


def _kind(argv: Sequence[str]) -> str:
    """Which step a command is: fetch/push/pull, ``ssh``, or the git verb."""
    if argv[0] == "git":
        return argv[3]
    if argv[0] != "rsync":
        return argv[0]
    if "--delete" in argv:
        return "pull"
    return "push" if "--partial" in argv else "fetch"


class Peer:
    """A ``run`` that records every command and answers from canned replies.

    Without ``real`` it plays a remote writer that needs no network: the fetch
    delivers a profile naming ``hub``, everything else succeeds silently. With
    ``real`` the commands that have no canned reply run for real.
    """

    def __init__(
        self, replies: Mapping[str, Reply] | None = None, *, real: bool = False
    ) -> None:
        self.replies = dict(replies or {})
        self.real = real
        self.calls: list[list[str]] = []

    @property
    def kinds(self) -> list[str]:
        return [_kind(call) for call in self.calls]

    def __call__(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        call = list(argv)
        self.calls.append(call)
        kind = _kind(call)
        if kind not in self.replies and self.real:
            return sync._run(call)
        if kind == "fetch" and kind not in self.replies:
            _write(Path(call[-1]) / "brainkit.toml", '[sync]\nwriter = "hub"\n')
        return subprocess.CompletedProcess(call, *self.replies.get(kind, (0, "", "")))


# --- peers ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("peer", "parts"),
    [
        ("hub:brains/acme", ("hub", "brains/acme")),
        ("me@hub.example:/srv/brains/acme/", ("me@hub.example", "/srv/brains/acme")),
        ("hub:~/brains/acme", ("hub", "~/brains/acme")),
        ("/mnt/hub/acme", ("", "/mnt/hub/acme")),
        ("/mnt/odd:name/acme/", ("", "/mnt/odd:name/acme")),
        ("C:\\brains", ("C", "\\brains")),  # not supported: read as a host
    ],
)
def test_peer_parts(peer: str, parts: tuple[str, str]) -> None:
    assert sync.peer_parts(peer) == parts


def test_peer_parts_expands_the_home_directory() -> None:
    assert sync.peer_parts("~/brains/acme") == ("", str(Path.home() / "brains/acme"))


@pytest.mark.parametrize(
    "peer", ["", "relative/path", "hub:", "hub:/", ":path", "-oProxyCommand=x:path"]
)
def test_peer_parts_refuses_what_it_cannot_address_safely(peer: str) -> None:
    with pytest.raises(SyncError, match="bad peer"):
        sync.peer_parts(peer)


def test_reachable(pair: tuple[Workspace, Workspace], tmp_path: Path) -> None:
    writer, mirror = pair
    assert sync.reachable(mirror) == ""
    assert sync.reachable(writer) == "no peer configured"
    gone = _mirror(tmp_path / "gone", str(tmp_path / "unmounted"))
    assert sync.reachable(gone) == f"{tmp_path / 'unmounted'} is not a directory"
    assert "bad peer" in sync.reachable(_mirror(tmp_path / "bad", "not/absolute"))


def test_reachable_asks_a_remote_peer_over_ssh(tmp_path: Path) -> None:
    mirror = _mirror(tmp_path / "m", REMOTE)
    up = Peer()
    assert sync.reachable(mirror, run=up) == ""
    assert up.calls == [
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "me@hub", "true"]
    ]
    down = Peer({"ssh": (255, "", "ssh: connect to host hub: timed out\nmore\n")})
    assert sync.reachable(mirror, run=down) == "ssh: connect to host hub: timed out"
    assert sync.reachable(mirror, run=Peer({"ssh": (1, "", "")})) == "exit status 1"


# --- the writer -------------------------------------------------------------


def test_the_writer_transfers_nothing(tmp_path: Path) -> None:
    for name, git in (("off", {"mode": "off"}), ("never", {"auto_commit": "never"})):
        run = Peer()
        ws = _writer(tmp_path / name, **git)
        assert sync.sync(ws, run=run) == SyncReport(role="writer")
        assert run.calls == []


def test_the_writer_commits_when_the_profile_asks(
    tmp_path: Path, git_identity: None
) -> None:
    ws = _writer(tmp_path / "ws", mode="local")
    report = sync.sync(ws)
    assert report.role == "writer"
    assert report.committed == _git(ws.root, "rev-parse", "--short", "HEAD")
    assert _git(ws.root, "log", "-1", "--format=%s") == "brainkit: sync"


# --- a mirror: skips and refusals -------------------------------------------


def test_a_mirror_without_a_peer_is_skipped(tmp_path: Path) -> None:
    run = Peer()
    report = sync.sync(_mirror(tmp_path / "m", ""), run=run)
    assert report == SyncReport(role="mirror", skipped="no peer configured")
    assert run.calls == []


def test_an_unreachable_peer_is_a_skip_not_an_error(tmp_path: Path) -> None:
    offline = _mirror(tmp_path / "a", str(tmp_path / "unmounted"))
    report = sync.sync(offline)
    assert re.fullmatch(r"peer unreachable: \S.*", report.skipped)
    assert (report.pushed, report.pulled) == ([], False)

    remote = _mirror(tmp_path / "b", REMOTE)
    down = Peer({"fetch": (255, "", "ssh: connect to host hub: timed out\nmore\n")})
    report = sync.sync(remote, run=down)
    assert report.skipped == "peer unreachable: ssh: connect to host hub: timed out"
    assert down.kinds == ["fetch"]


def test_an_empty_peer_folder_is_never_pulled_from(tmp_path: Path) -> None:
    """An unmounted volume looks like an empty folder; mirroring it with
    ``--delete`` would wipe the brain."""
    (tmp_path / "mountpoint").mkdir()
    mirror = _mirror(tmp_path / "m", str(tmp_path / "mountpoint"))
    _write(mirror.bundle / "notes/a.md", "A\n")
    run = Peer(real=True)
    report = sync.sync(mirror, run=run)
    assert report.skipped == (
        f"peer unreachable: no brainkit.toml at {tmp_path / 'mountpoint'}"
    )
    assert run.kinds == ["fetch"]
    assert (mirror.bundle / "notes/a.md").read_text(encoding="utf-8") == "A\n"
    assert list((tmp_path / "mountpoint").iterdir()) == []


@pytest.mark.parametrize(
    ("replacement", "message"),
    [
        ('writer = "elsewhere"', "names the writer 'elsewhere', this .* 'hub'"),
        ("", r"names the writer '\(none\)'"),
        ("writer = = broken", "the peer's profile is unreadable: .*not valid TOML"),
    ],
)
def test_a_peer_with_another_writer_is_refused(
    pair: tuple[Workspace, Workspace], replacement: str, message: str
) -> None:
    writer, mirror = pair
    _fill_mirror(mirror)
    profile = writer.root / "brainkit.toml"
    text = profile.read_text(encoding="utf-8")
    assert 'writer = "hub"' in text
    profile.write_text(text.replace('writer = "hub"', replacement), encoding="utf-8")
    before = _tree(mirror.root, "brain/", "brainkit.toml")
    with pytest.raises(SyncError, match=message):
        sync.sync(mirror)
    assert not (writer.root / "inbox").exists()  # nothing was pushed
    assert _tree(mirror.root, "brain/", "brainkit.toml") == before  # nor pulled


def test_a_bundle_outside_brain_is_refused(tmp_path: Path) -> None:
    extra = '[workspace]\nbundle = "kb"\n'
    mirror = _mirror(tmp_path / "m", REMOTE, extra)
    run = Peer()
    with pytest.raises(SyncError, match="carries the bundle as brain/ only"):
        sync.sync(mirror, run=run)
    assert run.calls == []


@pytest.mark.parametrize("recorded", ['{"machine": "testbox", "id": "f00"}', "{nope"])
def test_two_machines_may_not_share_a_name(
    pair: tuple[Workspace, Workspace], recorded: str
) -> None:
    writer, mirror = pair
    _fill_mirror(mirror)
    _write(writer.root / "state/testbox/identity.json", recorded)
    with pytest.raises(SyncError, match="another machine already syncs as 'testbox'"):
        sync.sync(mirror)
    assert not (writer.root / "inbox").exists()
    assert _tree(writer.root, "state/") == {"state/testbox/identity.json": recorded}


def test_identity_is_recorded_truthfully_and_accepted_again(
    pair: tuple[Workspace, Workspace],
) -> None:
    writer, mirror = pair
    expected = {"id": wsp.machine_id(), "machine": "testbox"}
    # A folder copied from another machine brings that machine's record along.
    _write(mirror.state / "identity.json", '{"id": "copied", "machine": "testbox"}')
    sync.sync(mirror)
    for root in (mirror.root, writer.root):
        text = (root / "state/testbox/identity.json").read_text(encoding="utf-8")
        assert json.loads(text) == expected
    assert sync.sync(mirror).pulled  # the same machine is welcome back


# --- a mirror: push, pull, delete -------------------------------------------


def test_first_sync_pushes_what_it_owns_and_pulls_what_the_writer_owns(
    pair: tuple[Workspace, Workspace],
) -> None:
    writer, mirror = pair
    _fill_writer(writer.root)
    _fill_mirror(mirror)
    own = _own(mirror.root)
    theirs = _tree(writer.root)

    report = sync.sync(mirror)

    assert report == SyncReport(
        role="mirror", pushed=["inbox", "sessions", "state"], pulled=True
    )
    for rel in (
        "brainkit.toml",
        "RULES.md",
        "brain/notes/a.md",
        "brain/notes/deep/b.md",
        "raw/r1/item.json",
        "dreams/d1/plan.md",
        "eval/q.yaml",
        "sessions/hub/claude-code/s1.jsonl",
        "state/hub/jobs.json",
    ):
        assert (mirror.root / rel).read_text(encoding="utf-8") == theirs[rel], rel
    for rel in (
        "brain/.brainkit/cache.bin",
        "brain/notes/.a.md.tmp-1",
        "inbox/other",
        "unlisted.txt",
    ):
        assert not (mirror.root / rel).exists(), rel
    # What this machine owns is where it was, plus the identity it now has...
    identity = "state/testbox/identity.json"
    after = _own(mirror.root)
    assert json.loads(after.pop(identity))["machine"] == "testbox"
    assert after == own
    # ...and has arrived on the writer, which lost nothing.
    arrived = _tree(writer.root)
    for rel in (
        "inbox/testbox/b1/c.md",
        "sessions/testbox/claude-code/mine.jsonl",
        "state/testbox/jobs.json",
        identity,
        "state/testbox/machine.json",  # its card: where the others find it
    ):
        assert arrived.pop(rel) == _tree(mirror.root)[rel], rel
    assert arrived == theirs
    assert (mirror.local / "sync/manifest.json").is_file()


def test_a_machine_with_nothing_captured_pushes_only_its_state(
    pair: tuple[Workspace, Workspace],
) -> None:
    _, mirror = pair
    assert sync._push(mirror, "", "unused/", Peer()) == []  # nothing to push yet
    assert sync.sync(mirror).pushed == ["state"]


def test_pull_deletes_what_the_writer_deleted_and_nothing_else(
    pair: tuple[Workspace, Workspace],
) -> None:
    writer, mirror = pair
    _fill_writer(writer.root)
    _fill_mirror(mirror)
    sync.sync(mirror)
    _write(mirror.root / "inbox/other/kept.md", "not this machine's, not pulled\n")
    own = _own(mirror.root)

    (writer.root / "brain/notes/a.md").unlink()
    (writer.root / "sessions/hub/claude-code/s1.jsonl").unlink()
    shutil.rmtree(writer.root / "raw/r1")
    shutil.rmtree(writer.root / "dreams")
    _write(writer.root / "brain/notes/deep/b.md", "B, rewritten on the writer\n")
    report = sync.sync(mirror)

    assert (report.pulled, report.conflicts) == (True, [])
    for rel in (
        "brain/notes/a.md",
        "sessions/hub/claude-code/s1.jsonl",
        "raw/r1",
        "dreams",
    ):
        assert not (mirror.root / rel).exists(), rel
    assert _tree(mirror.root, "brain/notes/") == {
        "brain/notes/deep/b.md": "B, rewritten on the writer\n"
    }
    assert _own(mirror.root) == own


def test_pull_spares_own_subtrees_when_the_writer_has_no_such_folder(
    pair: tuple[Workspace, Workspace],
) -> None:
    """The filter alone must protect them: no push has created ``sessions/``,
    ``state/`` or ``inbox/`` on the writer here."""
    writer, mirror = pair
    _fill_mirror(mirror)
    own = _own(mirror.root)
    sync._pull(mirror, "", f"{writer.root}/", sync._run)
    assert _own(mirror.root) == own


def test_push_never_deletes_on_the_peer(pair: tuple[Workspace, Workspace]) -> None:
    writer, mirror = pair
    _fill_mirror(mirror)
    sync.sync(mirror)
    before = _tree(writer.root)
    card = "state/testbox/machine.json"

    shutil.rmtree(mirror.inbox / "b1")
    (mirror.sessions / "testbox/claude-code/mine.jsonl").unlink()
    _write(mirror.inbox / "b2" / "d.md", "a second capture\n")
    _write(mirror.inbox / "b2" / ".d.md.tmp-7", "half written\n")
    _write(mirror.root / "inbox/stranger/s.md", "not this machine's to push\n")
    sync.sync(mirror)

    after = _tree(writer.root)
    # (The card is sent again: it now says when this machine last synced.)
    assert json.loads(after.pop(card))["synced_at"] and before.pop(card)
    assert after == {**before, "inbox/testbox/b2/d.md": "a second capture\n"}


def test_a_failed_push_stops_before_the_pull(pair: tuple[Workspace, Workspace]) -> None:
    writer, mirror = pair
    _write(writer.root / "brain/notes/a.md", "A\n")
    run = Peer({"push": (23, "", "rsync: write failed\nrsync error: ...\n")}, real=True)
    with pytest.raises(SyncError, match=r"push to .* failed: rsync: write failed$"):
        sync.sync(mirror, run=run)
    assert run.kinds == ["fetch", "push"]
    assert not (mirror.root / "brain/notes/a.md").exists()


def test_a_remote_peer_gets_the_same_rules_over_ssh(tmp_path: Path) -> None:
    mirror = _mirror(tmp_path / "m", REMOTE)
    _write(mirror.inbox / "b1" / "c.md")
    hub = Peer()
    report = sync.sync(mirror, run=hub)
    assert (report.pushed, report.pulled) == (["inbox", "state"], True)
    here, there = f"{mirror.root}/", f"{REMOTE}/"
    facts = [
        *("rsync", "-rlt", *RSH),
        "--include=/brainkit.toml",
        "--include=/state/",
        "--include=/state/testbox/",
        "--include=/state/testbox/identity.json",
        *("--include=/state/*/", "--include=/state/*/machine.json"),
        *("--include=/.brainkit/", "--include=/.brainkit/whoami.json"),
        "--exclude=*",
        *(there, f"{mirror.local}/sync/peer/"),
    ]
    assert hub.calls == [
        facts,
        [
            *("rsync", "-rlt", *RSH, "--partial", "--exclude=.*.tmp-*"),
            *("--include=/inbox/", "--include=/inbox/testbox/", "--exclude=/inbox/*"),
            *("--include=/state/", "--include=/state/testbox/", "--exclude=/state/*"),
            "--exclude=/*",
            *(here, there),
        ],
        # (The peer's profile once more, just before anything is replaced.)
        facts,
        [
            *("rsync", "-rlt", *RSH, "--delete", "--delay-updates", "--partial"),
            "--exclude=.*.tmp-*",
            "--exclude=/brain/.brainkit/",
            "--exclude=/sessions/testbox/",
            "--exclude=/state/testbox/",
            *("--include=/brain/", "--include=/raw/", "--include=/dreams/"),
            *("--include=/eval/", "--include=/sessions/", "--include=/state/"),
            # (Not the profile: it is put in place last, from what was fetched.)
            "--include=/RULES.md",
            "--exclude=/*",
            *(there, here),
        ],
    ]
    assert (mirror.root / "brainkit.toml").read_text("utf-8") == (
        '[sync]\nwriter = "hub"\n'
    )


# --- a mirror: local edits ---------------------------------------------------


def test_local_edits_are_set_aside_before_the_pull_replaces_them(
    pair: tuple[Workspace, Workspace],
) -> None:
    writer, mirror = pair
    _fill_writer(writer.root)
    sync.sync(mirror)
    profile = (writer.root / "brainkit.toml").read_text(encoding="utf-8")

    _write(mirror.root / "brain/notes/a.md", "A, edited on the mirror\n")
    _write(mirror.root / "eval/mine.yaml", "written on the mirror\n")
    _write(mirror.root / "brainkit.toml", profile + "# a local tweak\n")
    (mirror.root / "RULES.md").unlink()  # gone is not an edit; the pull restores it
    os.utime(mirror.root / "brain/notes/deep/b.md", (1_000_000_000, 1_000_000_000))
    # Never transferred, so never at risk and never reported:
    _write(mirror.root / "brain/.brainkit/index.bin", "the local index\n")
    _write(mirror.root / "brain/notes/.n.md.tmp-3", "half written\n")
    _write(mirror.root / "brain/.build.tmp-3/part.md", "half built\n")
    _write(mirror.root / "brain/notes/.~tmp~/a.md", "rsync's own leftovers\n")
    (mirror.root / "brain/notes/link.md").symlink_to("a.md")

    report = sync.sync(mirror)

    edited = ["brain/notes/a.md", "brainkit.toml", "eval/mine.yaml"]
    assert report.conflicts == edited
    (kept,) = (mirror.local / "conflicts").iterdir()
    assert re.fullmatch(r"\d{8}T\d{6}Z", kept.name)
    assert _tree(kept) == {
        "brain/notes/a.md": "A, edited on the mirror\n",
        "brainkit.toml": profile + "# a local tweak\n",
        "eval/mine.yaml": "written on the mirror\n",
    }
    # The mirror is the writer's copy again.
    for rel in ("brain/notes/a.md", "brainkit.toml", "RULES.md"):
        assert (mirror.root / rel).read_bytes() == (writer.root / rel).read_bytes()
    assert not (mirror.root / "eval/mine.yaml").exists()
    assert _tree(
        mirror.root, "brain/.brainkit/i", "brain/notes/.n", "brain/.build"
    ) == {
        "brain/.brainkit/index.bin": "the local index\n",
        "brain/notes/.n.md.tmp-3": "half written\n",
        "brain/.build.tmp-3/part.md": "half built\n",
    }

    again = sync.sync(mirror)
    assert again.conflicts == []
    assert list((mirror.local / "conflicts").iterdir()) == [kept]


def test_unchanged_files_are_not_hashed_again(
    pair: tuple[Workspace, Workspace], monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, mirror = pair
    _fill_writer(writer.root)
    sync.sync(mirror)

    def hashed(path: Path) -> str:
        raise AssertionError(f"{path} was hashed although nothing changed")

    monkeypatch.setattr(sync, "_sha256", hashed)
    assert sync.sync(mirror).conflicts == []


@pytest.mark.parametrize("manifest", ["{nope", "[1]", '{"brain/notes/a.md": [1, 2]}'])
def test_an_unreadable_manifest_sets_everything_aside(
    pair: tuple[Workspace, Workspace], manifest: str
) -> None:
    writer, mirror = pair
    _fill_writer(writer.root)
    sync.sync(mirror)
    _write(mirror.local / "sync/manifest.json", manifest)
    report = sync.sync(mirror)
    assert {"brainkit.toml", "RULES.md", "brain/notes/a.md", "eval/q.yaml"} <= set(
        report.conflicts
    )
    assert sync.sync(mirror).conflicts == []


def test_a_failed_pull_raises_and_remembers_what_it_already_set_aside(
    pair: tuple[Workspace, Workspace],
) -> None:
    writer, mirror = pair
    _fill_writer(writer.root)
    sync.sync(mirror)
    edit = "A, edited on the mirror\n"
    _write(mirror.root / "brain/notes/a.md", edit)
    broken = Peer({"pull": (12, "", "rsync: connection lost\nmore\n")}, real=True)

    with pytest.raises(
        SyncError, match=r"pull from .* failed: rsync: connection lost$"
    ):
        sync.sync(mirror, run=broken)

    copies = _tree(mirror.local / "conflicts")
    assert list(copies.values()) == [edit]
    manifest = json.loads((mirror.local / "sync/manifest.json").read_text("utf-8"))
    assert manifest["brain/notes/a.md"][2] == hashlib.sha256(edit.encode()).hexdigest()

    report = sync.sync(mirror)  # the peer is back: nothing is set aside twice
    assert (report.pulled, report.conflicts) == (True, [])
    assert (mirror.root / "brain/notes/a.md").read_text(encoding="utf-8") == "A\n"
    assert _tree(mirror.local / "conflicts") == copies


# --- a mirror: pruning the inbox ---------------------------------------------


@pytest.mark.parametrize(
    ("receipt", "pruned"),
    [
        ('["b1", "", ".", "..", "../b2", "b1/c.md", "nope", "link", 7]', ["b1"]),
        ('["b2", "b1"]', ["b1", "b2"]),
        ('{"b1": true}', []),
        ("{nope", []),
    ],
)
def test_admitted_batches_are_pruned_and_nothing_else(
    pair: tuple[Workspace, Workspace], tmp_path: Path, receipt: str, pruned: list[str]
) -> None:
    writer, mirror = pair
    _write(mirror.inbox / "b1" / "c.md", "one\n")
    _write(mirror.inbox / "b2" / "d.md", "two\n")
    _write(mirror.inbox / "loose.md", "a file, not a batch\n")
    elsewhere = _write(tmp_path / "elsewhere" / "keep.md").parent
    (mirror.inbox / "link").symlink_to(elsewhere, target_is_directory=True)
    assert sync.sync(mirror).pruned == []  # no receipt yet

    _write(writer.root / "state/hub/receipts/testbox.json", receipt)
    report = sync.sync(mirror)

    assert report.pruned == pruned
    left = {path.name for path in mirror.inbox.iterdir()}
    assert left == {"b1", "b2", "loose.md", "link"} - set(pruned)
    assert (elsewhere / "keep.md").is_file()
    # The writer's copies are the writer's to remove.
    assert (writer.root / "inbox/testbox/b1/c.md").is_file()
    assert (writer.root / "inbox/testbox/b2/d.md").is_file()


# --- forwarding a note --------------------------------------------------------


def test_forward_notes_stages_pushes_and_asks_the_writer_to_ingest(
    tmp_path: Path,
) -> None:
    mirror = _mirror(tmp_path / "m", REMOTE)
    source = tmp_path / "notes"
    _write(source / "a.md", "# a\n")
    _write(source / "sub" / "b.md", "# b\n")
    hub = Peer({"ssh": (0, "filed 2 notes\n", "")})
    staged: dict[str, str] = {}

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "ssh":
            staged.update(_tree(mirror.inbox))
        return hub(argv)

    assert sync.forward_notes(mirror, source, namespace="research", run=run) == (
        0,
        "filed 2 notes\n",
    )
    assert hub.kinds == ["push", "ssh", "fetch", "push", "fetch", "pull"]
    assert hub.calls[0] == [
        *("rsync", "-rlt", *RSH, "--partial", "--exclude=.*.tmp-*"),
        *("--include=/inbox/", "--include=/inbox/testbox/", "--exclude=/inbox/*"),
        "--exclude=/*",
        *(f"{mirror.root}/", f"{REMOTE}/"),
    ]
    assert hub.calls[1][:3] == ["ssh", "me@hub", "--"]
    words = shlex.split(hub.calls[1][3])
    (batch,) = {rel.split("/")[0] for rel in staged}
    assert re.fullmatch(r"notes-[0-9a-f]{8}", batch)
    assert staged == {f"{batch}/a.md": "# a\n", f"{batch}/sub/b.md": "# b\n"}
    assert words == [
        *("brainkit", "--workspace", "./brains/acme", "ingest-notes"),
        f"./brains/acme/inbox/testbox/{batch}",
        *("--namespace", "research"),
    ]
    assert list(mirror.inbox.iterdir()) == []  # filed, so no longer waiting


def test_forward_notes_passes_the_options_and_quotes_for_the_remote_shell(
    tmp_path: Path,
) -> None:
    extra = 'remote_command = "uv run brainkit"\n'
    mirror = _mirror(tmp_path / "m", "hub:/srv/brains/acme", extra)
    note = _write(tmp_path / "note.md", "# a\n")
    hub = Peer()
    code, _ = sync.forward_notes(
        mirror,
        note,
        namespace="research notes",
        expect_digest="abc123",
        force=True,
        run=hub,
    )
    assert code == 0
    command = hub.calls[1][3]
    assert "'research notes'" in command
    words = shlex.split(command)
    assert re.fullmatch(r"/srv/brains/acme/inbox/testbox/notes-[0-9a-f]{8}", words[6])
    assert words[:6] + words[7:] == [
        *("uv", "run", "brainkit", "--workspace", "/srv/brains/acme", "ingest-notes"),
        *("--namespace", "research notes", "--expect-digest", "abc123", "--force"),
    ]


def test_forward_notes_keeps_the_batch_until_the_writer_has_it(tmp_path: Path) -> None:
    mirror = _mirror(tmp_path / "m", REMOTE)
    note = _write(tmp_path / "note.md", "# a\n")

    down = Peer({"ssh": (255, "", "ssh: connect to host hub: timed out\n")})
    assert sync.forward_notes(mirror, note, namespace="n", run=down) == (
        1,
        "writer unreachable: ssh: connect to host hub: timed out; nothing was written",
    )
    refused = Peer({"ssh": (3, "digest mismatch\n", "refused\n")})
    assert sync.forward_notes(mirror, note, namespace="n", run=refused) == (
        3,
        "digest mismatch\nrefused\n",
    )
    assert refused.kinds == ["push", "ssh"]  # nothing filed, nothing to pull
    cut = Peer({"push": (12, "", "rsync: connection unexpectedly closed\n")})
    assert sync.forward_notes(mirror, note, namespace="n", run=cut) == (
        1,
        f"writer unreachable: push to {REMOTE} failed: rsync: connection "
        "unexpectedly closed; nothing was written",
    )
    assert cut.kinds == ["push"]
    # Three attempts, one batch: a retry reuses it.
    (batch,) = mirror.inbox.iterdir()
    assert _tree(batch) == {"note.md": "# a\n"}

    assert sync.forward_notes(mirror, note, namespace="n", run=Peer())[0] == 0
    assert list(mirror.inbox.iterdir()) == []


@pytest.mark.parametrize(
    ("replies", "problem"),
    [
        ({"fetch": (255, "", "ssh: offline\n")}, "peer unreachable: ssh: offline"),
        ({"pull": (12, "", "boom\n")}, f"pull from {REMOTE} failed: boom"),
    ],
)
def test_forward_notes_succeeds_even_when_the_refresh_does_not(
    tmp_path: Path, replies: dict[str, Reply], problem: str
) -> None:
    mirror = _mirror(tmp_path / "m", REMOTE)
    note = _write(tmp_path / "note.md", "# a\n")
    hub = Peer({"ssh": (0, "filed\n", ""), **replies})
    assert sync.forward_notes(mirror, note, namespace="n", run=hub) == (
        0,
        "filed\n\nfiled on the writer; the local copy is not refreshed yet "
        f"({problem})",
    )


def test_forward_notes_refuses_without_writing(
    pair: tuple[Workspace, Workspace], tmp_path: Path
) -> None:
    writer, local_mirror = pair
    note = _write(tmp_path / "note.md", "# a\n")
    (tmp_path / "empty").mkdir()
    remote = _mirror(tmp_path / "m", REMOTE)
    cases = [
        (writer, note, "this machine is the writer"),
        (local_mirror, note, "this machine is a mirror of hub; filing a note needs"),
        (_mirror(tmp_path / "bad", "-oProxyCommand=x:path"), note, "bad peer"),
        (remote, tmp_path / "missing.md", "missing.md: nothing to forward"),
        (remote, tmp_path / "empty", "empty: nothing to forward"),
    ]
    for ws, source, message in cases:
        run = Peer()
        code, output = sync.forward_notes(ws, source, namespace="n", run=run)
        assert code == 1
        assert message in output
        assert run.calls == []
        assert not (ws.root / "inbox").exists()


# --- sync and forward over a stand-in ssh -------------------------------------

_SSH_STAND_IN = """\
#!/bin/sh
# Stands in for ssh: drop the options and the host, run the command here.
while [ "$1" = "-o" ]; do shift 2; done
shift
[ "$1" = "--" ] && shift
exec sh -c "$*"
"""

_BRAINKIT_STAND_IN = """\
#!/bin/sh
# Stands in for the writer's brainkit: record the arguments, list the batch.
printf '%s\\n' "$@" > "$0.args"
ls "$4" && echo filed
"""


def test_a_remote_peer_end_to_end_through_a_stand_in_ssh(
    pair: tuple[Workspace, Workspace], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real rsync in remote mode and a real remote command; only ssh is fake."""
    writer, _ = pair
    _fill_writer(writer.root)
    tools = tmp_path / "bin"
    _write(tools / "ssh", _SSH_STAND_IN).chmod(0o755)
    brainkit = _write(tools / "writer-brainkit", _BRAINKIT_STAND_IN)
    brainkit.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    extra = f"remote_command = {json.dumps(str(brainkit))}\n"
    mirror = _mirror(tmp_path / "remote" / "acme", f"hub:{writer.root}", extra)
    _fill_mirror(mirror)
    own = _own(mirror.root)

    assert sync.reachable(mirror) == ""
    report = sync.sync(mirror)
    assert (report.pushed, report.pulled) == (["inbox", "sessions", "state"], True)
    assert (mirror.root / "brain/notes/a.md").read_text(encoding="utf-8") == "A\n"
    assert not (mirror.root / "unlisted.txt").exists()
    assert (writer.root / "inbox/testbox/b1/c.md").is_file()
    assert {**_own(mirror.root), **own} == _own(mirror.root)

    note = _write(tmp_path / "note.md", "# hello\n")
    assert sync.forward_notes(mirror, note, namespace="research") == (
        0,
        "note.md\nfiled\n",
    )
    args = Path(f"{brainkit}.args").read_text(encoding="utf-8").splitlines()
    batch = Path(args[3])
    assert args == [
        *("--workspace", str(writer.root), "ingest-notes", str(batch)),
        *("--namespace", "research"),
    ]
    assert batch.parent == writer.root / "inbox/testbox"
    assert _tree(batch) == {"note.md": "# hello\n"}
    assert [path.name for path in mirror.inbox.iterdir()] == ["b1"]


# --- git on the writer ---------------------------------------------------------


@pytest.fixture
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Commits work without, and regardless of, the developer's Git config."""
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test Writer")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "writer@example.invalid")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def test_commit_does_nothing_where_it_must_not(
    pair: tuple[Workspace, Workspace], tmp_path: Path
) -> None:
    _, mirror = pair
    run = Peer()
    assert sync.commit(mirror, "m", run=run) == "skipped: not the writer"
    assert sync.commit(_writer(tmp_path / "off", mode="off"), "m", run=run) == ""
    odd = _writer(tmp_path / "odd")
    _write(odd.local / "local.toml", '[git]\nmode = "sometimes"\n')
    assert sync.commit(wsp.load(odd.root), "m", run=run) == ""
    assert run.calls == []


def test_commit_creates_the_repository_and_tracks_only_curated_files(
    tmp_path: Path, git_identity: None
) -> None:
    ws = _writer(tmp_path / "ws", mode="local")
    _write(ws.bundle / "notes/a.md", "A\n")
    _write(ws.raw / "r1/item.json", "{}\n")
    _write(ws.inbox / "b1/c.md", "c\n")

    sha = sync.commit(ws, "first")

    assert sha == _git(ws.root, "rev-parse", "--short", "HEAD")
    assert _git(ws.root, "log", "-1", "--format=%s") == "first"
    tracked = _git(ws.root, "ls-files").splitlines()
    assert {"brainkit.toml", "RULES.md", "brain/notes/a.md"} <= set(tracked)
    assert not [p for p in tracked if p.startswith(("raw/", "inbox/", ".brainkit/"))]

    assert sync.commit(ws, "nothing changed") == ""
    _write(ws.bundle / "notes/b.md", "B\n")
    second = sync.commit(ws, "second")
    assert second == _git(ws.root, "rev-parse", "--short", "HEAD") != sha
    assert _git(ws.root, "rev-list", "--count", "HEAD") == "2"


def test_commit_leaves_an_enclosing_repository_alone(
    tmp_path: Path, git_identity: None
) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    _git(outer, "init")
    ws = _writer(outer / "ws", mode="local")
    assert sync.commit(ws, "m") == (
        "skipped: the workspace is inside another repository "
        f'({outer.resolve()}); commit there yourself or set [git] mode = "off"'
    )
    assert not (ws.root / ".git").exists()
    assert _git(outer, "status", "--porcelain") == "?? ws/"  # nothing was staged


def test_commit_pushes_only_to_a_remote_that_is_already_there(
    tmp_path: Path, git_identity: None
) -> None:
    bare = tmp_path / "hub.git"
    _git(tmp_path, "init", "--bare", str(bare))
    ws = _writer(tmp_path / "ws", mode="remote")

    first = sync.commit(ws, "first")
    sha = _git(ws.root, "rev-parse", "--short", "HEAD")
    assert first == f"committed {sha}; push skipped: no remote named 'origin'"
    assert _git(ws.root, "remote") == ""  # and brainkit did not add one

    _git(ws.root, "remote", "add", "origin", str(bare))
    _write(ws.bundle / "notes/a.md", "A\n")
    second = sync.commit(ws, "second")
    assert second == _git(ws.root, "rev-parse", "--short", "HEAD")
    head = _git(ws.root, "rev-parse", "HEAD")
    assert _git(bare, "log", "--all", "-1", "--format=%H") == head

    _git(ws.root, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))
    _write(ws.bundle / "notes/b.md", "B\n")
    third = sync.commit(ws, "third")
    sha = _git(ws.root, "rev-parse", "--short", "HEAD")
    assert third.startswith(f"committed {sha}; push failed: ")
    assert _git(bare, "log", "--all", "-1", "--format=%H") == head  # commit kept


def test_commit_does_not_push_to_a_remote_the_profile_does_not_name(
    tmp_path: Path, git_identity: None
) -> None:
    bare, other = tmp_path / "hub.git", tmp_path / "other.git"
    for repository in (bare, other):
        _git(tmp_path, "init", "--bare", str(repository))
    ws = _writer(tmp_path / "ws", mode="remote", url=str(bare))
    _git(ws.root, "init")
    _git(ws.root, "remote", "add", "origin", str(other))

    out = sync.commit(ws, "first")
    sha = _git(ws.root, "rev-parse", "--short", "HEAD")
    assert out == f"committed {sha}; push skipped: remote URL differs from the profile"
    assert _git(ws.root, "remote", "get-url", "origin") == str(other)  # unchanged
    for repository in (bare, other):
        assert _git(repository, "log", "--all", "--format=%H") == ""

    _git(ws.root, "remote", "set-url", "origin", str(bare))  # the owner fixes it
    _write(ws.bundle / "notes/a.md", "A\n")
    assert sync.commit(ws, "second") == _git(ws.root, "rev-parse", "--short", "HEAD")
    assert _git(bare, "log", "--all", "-1", "--format=%s") == "second"


@pytest.mark.parametrize(
    ("replies", "outcome", "last"),
    [
        (
            {"init": (1, "", "fatal: cannot mkdir .git\nmore\n")},
            "skipped: git init failed: fatal: cannot mkdir .git",
            "init",
        ),
        (
            {"add": (128, "", "fatal: Unable to create index.lock\n")},
            "skipped: git add failed: fatal: Unable to create index.lock",
            "add",
        ),
        (
            {"commit": (1, "", "\npre-commit hook said no\nmore\n")},
            "skipped: git commit failed: pre-commit hook said no",
            "commit",
        ),
        (
            {"commit": (1, "Author identity unknown\n", "")},
            "skipped: git commit failed: Author identity unknown",
            "commit",
        ),
        (
            {"commit": (1, "", "")},
            "skipped: git commit failed: exit status 1",
            "commit",
        ),
        ({"diff": (0, "", "")}, "", "diff"),
    ],
)
def test_commit_reports_what_git_refused(
    tmp_path: Path, replies: dict[str, Reply], outcome: str, last: str
) -> None:
    ws = _writer(tmp_path / "ws", mode="remote")
    canned: dict[str, Reply] = {
        "rev-parse": (128, "", "fatal: not a git repository\n"),
        "diff": (1, "", ""),  # something is staged
        **replies,
    }
    run = Peer(canned)
    assert sync.commit(ws, "m", run=run) == outcome
    assert run.kinds[-1] == last  # it stopped there: no commit, no push
    flat = [word for call in run.calls for word in call]
    assert not {"--no-verify", "--force", "-f", "--amend"} & set(flat)
    assert all(call[:3] == ["git", "-C", str(ws.root)] for call in run.calls)


# --- review additions --------------------------------------------------------


def test_a_first_sync_keeps_a_brain_that_was_already_here(
    pair: tuple[Workspace, Workspace],
) -> None:
    writer, mirror = pair
    _fill_writer(writer.root)
    # This folder held a brain before anyone pointed it at a writer.
    _write(mirror.bundle / "notes/mine.md", "my own research\n")
    _write(mirror.root / "eval/mine.jsonl", "{}\n")
    report = sync.sync(mirror)
    assert report.pulled
    assert "brain/notes/mine.md" in report.conflicts
    assert "eval/mine.jsonl" in report.conflicts
    # The profile and rulebook `init` wrote are not somebody's work.
    assert "brainkit.toml" not in report.conflicts
    assert "RULES.md" not in report.conflicts
    (kept,) = list((mirror.local / "conflicts").iterdir())
    assert (kept / "brain/notes/mine.md").read_text("utf-8") == "my own research\n"
    assert not (mirror.bundle / "notes/mine.md").exists()  # the writer's tree won
    assert sync.sync(mirror).conflicts == []


def test_only_one_sync_of_a_workspace_runs_at_a_time(
    pair: tuple[Workspace, Workspace],
) -> None:
    import fcntl

    _, mirror = pair
    lock = mirror.local / "locks" / "sync.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        report = sync.sync(mirror)
    assert report.skipped == "another sync of this workspace is running"
    assert not report.pulled
    assert sync.sync(mirror).pulled


def test_forward_notes_reaches_a_home_relative_peer(tmp_path: Path) -> None:
    mirror = _mirror(tmp_path / "m", "hub:~/brains/acme")
    note = _write(tmp_path / "note.md", "# a\n")
    hub = Peer()
    code, _ = sync.forward_notes(mirror, note, namespace="gold", run=hub)
    assert code == 0
    words = shlex.split(hub.calls[1][3])
    # ssh starts in the home directory, and a quoted "~" would not expand.
    assert words[1:3] == ["--workspace", "./brains/acme"]
    assert words[4].startswith("./brains/acme/inbox/testbox/notes-")


def test_a_push_that_failed_is_retried_when_there_is_nothing_new(
    tmp_path: Path, git_identity: None
) -> None:
    bare = tmp_path / "hub.git"
    _git(tmp_path, "init", "--bare", str(bare))
    ws = _writer(tmp_path / "ws", mode="remote")
    first = sync.commit(ws, "first")
    assert "push skipped: no remote named 'origin'" in first
    assert (ws.local / "push-owed").is_file()
    assert sync.commit(ws, "nothing new") == (
        "skipped: push skipped: no remote named 'origin'"
    )
    _git(ws.root, "remote", "add", "origin", str(bare))
    assert sync.commit(ws, "nothing new") == (
        "pushed the commits an earlier push left behind"
    )
    assert not (ws.local / "push-owed").exists()
    head = _git(ws.root, "rev-parse", "HEAD")
    assert _git(bare, "log", "--all", "-1", "--format=%H") == head
    assert sync.commit(ws, "still nothing") == ""
