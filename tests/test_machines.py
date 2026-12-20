"""Machines: who writes, who mirrors, and how the writer changes.

Three folders on one disk play three machines (a peer may be a local path), so
every transfer here is a real rsync; only the machine's name is pretended. The
second half is one test for each way a review found this could lose data or
end with two writers.
"""

from __future__ import annotations

import fcntl
import json
import os
import shlex
import stat
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from brainkit import (
    bronze,
    curate,
    doctor,
    jobs,
    machines,
    onboard,
    privacy,
    questions,
    sync,
)
from brainkit import workspace as wsp
from brainkit.brain import NotWriterError, build_index, job_window
from brainkit.cli import main
from brainkit.sync import SyncError
from brainkit.workspace import ConfigError, Workspace

Run = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _local(root: Path, **sync_keys: str) -> None:
    path = root / ".brainkit" / "local.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = "".join(
        f"{key} = {json.dumps(value)}\n" for key, value in sync_keys.items()
    )
    path.write_text(f"[sync]\n{lines}", encoding="utf-8")


class Trio:
    """``hub`` writes; ``alpha`` and ``beta`` mirror it."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.roots = {
            name: tmp_path / name / "acme" for name in ("hub", "alpha", "beta")
        }
        monkeypatch.setenv("BRAINKIT_MACHINE", "hub")
        wsp.init(self.roots["hub"])
        _local(self.roots["hub"], address=str(self.roots["hub"]))
        for name in ("alpha", "beta"):
            monkeypatch.setenv("BRAINKIT_MACHINE", name)
            wsp.init(self.roots[name], overrides={"sync": {"writer": "hub"}})
            _local(
                self.roots[name],
                peer=str(self.roots["hub"]),
                address=str(self.roots[name]),
            )

    def be(self, name: str) -> Workspace:
        """Act as the machine ``name`` from here on, and load its copy."""
        self.monkeypatch.setenv("BRAINKIT_MACHINE", name)
        return wsp.load(self.roots[name])

    def sync(self, name: str, run: Run = sync._run) -> sync.SyncReport:
        return sync.sync(self.be(name), run=run)

    def capture(
        self, name: str, text: str, item: str, sensitivity: str = "internal"
    ) -> None:
        ws = self.be(name)
        bronze.capture(
            ws,
            text.encode(),
            channel="file",
            external_id=item,
            filename=item,
            sensitivity=sensitivity,
        )
        if ws.is_writer:
            bronze.normalize(ws)

    def file(self, name: str) -> None:
        """What the writer's filing job does: admit the inboxes, file notes."""
        ws = self.be(name)
        bronze.admit(ws)
        bronze.normalize(ws)

    def hand_over(self, old: str, new: str) -> None:
        """A planned handover, as two folders do it: the writer steps down,
        the new writer's next sync brings the last copy."""
        machines.step_down(self.be(old), new, str(self.roots[new]))
        assert self.sync(new).pulled
        assert self.be(new).is_writer

    def records(self, name: str) -> set[str]:
        folder = self.roots[name] / "brain" / "notes" / "records"
        return {path.stem for path in folder.glob("*.md") if path.name != "index.md"}

    def label_of(self, name: str, item: str) -> str:
        ws = self.be(name)
        (found,) = [i for i in bronze.items(ws) if i.latest.external_id == item]
        return found.latest.sensitivity


@pytest.fixture
def trio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Trio:
    return Trio(tmp_path, monkeypatch)


def failing(kind: str, after: int = 0) -> Run:
    """Real commands, except that the pull (``--delete``) or the push
    (``--partial`` alone) fails, from the ``after``-th one on."""
    seen = {"n": 0}

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        is_pull = "--delete" in argv
        is_push = "--partial" in argv and not is_pull
        if (kind == "pull" and is_pull) or (kind == "push" and is_push):
            seen["n"] += 1
            if seen["n"] > after:
                return subprocess.CompletedProcess(list(argv), 23, "", "rsync: broke\n")
        return sync._run(argv)

    return run


# --- editing a file a person also edits ---------------------------------------------


def test_set_values_changes_those_values_and_not_one_other_byte(tmp_path: Path) -> None:
    path = tmp_path / "brainkit.toml"
    path.write_text(
        '# policy\n[workspace]\nname = "acme"\n\n[sync]\n'
        'writer = "hub"  # was "mac" # once\npeer = ""\n\n[git]\nmode = "off"\n',
        encoding="utf-8",
    )
    assert wsp.set_values(path, "sync", {"writer": "alpha", "term": 3})
    assert path.read_text(encoding="utf-8") == (
        '# policy\n[workspace]\nname = "acme"\n\n[sync]\nterm = 3\n'
        'writer = "alpha"  # was "mac" # once\npeer = ""\n\n[git]\nmode = "off"\n'
    )
    # The same again changes nothing, and says so.
    assert not wsp.set_values(path, "sync", {"writer": "alpha", "term": 3})


def test_set_values_keeps_line_endings_the_mode_and_a_link(tmp_path: Path) -> None:
    real = tmp_path / "real.toml"
    real.write_bytes(b'[sync]\r\nwriter = "hub"\r\n[git]\r\nmode = "off"')
    os.chmod(real, 0o600)
    link = tmp_path / "brainkit.toml"
    link.symlink_to(real)
    assert wsp.set_values(link, "sync", {"writer": "alpha", "term": 1})
    assert link.is_symlink()
    assert real.read_bytes() == (
        b'[sync]\r\nterm = 1\r\nwriter = "alpha"\r\n[git]\r\nmode = "off"'
    )
    assert stat.S_IMODE(real.stat().st_mode) == 0o600
    # A last line with no line ending gets one only when something follows it.
    assert wsp.set_values(link, "git", {"mode": "local"})
    assert real.read_bytes().endswith(b'[git]\r\nmode = "local"')
    assert wsp.set_values(link, "repos.api", {"path": "~/git/api"})
    assert real.read_bytes().endswith(
        b'mode = "local"\r\n\r\n[repos.api]\r\npath = "~/git/api"\r\n'
    )


def test_set_values_tells_true_from_one(tmp_path: Path) -> None:
    path = tmp_path / "brainkit.toml"
    path.write_text("[sync]\nterm = true\n", encoding="utf-8")
    assert wsp.set_values(path, "sync", {"term": 1})
    assert path.read_text(encoding="utf-8") == "[sync]\nterm = 1\n"
    assert wsp.set_values(path, "sync", {"term": 1.0})
    assert not wsp.set_values(path, "sync", {"term": 1.0})


def test_set_values_adds_a_table_and_a_file(tmp_path: Path) -> None:
    path = tmp_path / "config" / "config.toml"
    assert wsp.set_values(path, "machine", {"name": "mac"})
    assert path.read_text(encoding="utf-8") == '[machine]\nname = "mac"\n'
    assert wsp.set_values(path, "sync", {"peer": "hub:brains/acme"})
    assert path.read_text(encoding="utf-8") == (
        '[machine]\nname = "mac"\n\n[sync]\npeer = "hub:brains/acme"\n'
    )


@pytest.mark.parametrize(
    "text",
    [
        'sync = { writer = "hub" }\n',  # the table written inline
        '[sync]\nwriter = """\nhub"""\n',  # the value over several lines
        'sync.writer = "hub"\n',  # dotted keys, no table header
        "[sync]\nwriter = = broken\n",  # not TOML at all
        b"\xff\xfe".decode("latin-1"),
    ],
)
def test_set_values_refuses_what_it_cannot_edit_safely(
    tmp_path: Path, text: str
) -> None:
    path = tmp_path / "brainkit.toml"
    path.write_bytes(text.encode("latin-1"))
    with pytest.raises(ConfigError, match=r"by hand|not valid TOML"):
        wsp.set_values(path, "sync", {"writer": "alpha"})
    assert path.read_bytes() == text.encode("latin-1")


def test_set_values_writes_nothing_when_someone_saved_the_file_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "brainkit.toml"
    path.write_text('[sync]\nwriter = "hub"\n', encoding="utf-8")
    real = wsp.merge

    def merge_then_someone_saves(*args: object) -> object:
        path.write_text('[sync]\nwriter = "hub"\n# my note\n', encoding="utf-8")
        return real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(wsp, "merge", merge_then_someone_saves)
    with pytest.raises(ConfigError, match="changed by someone else"):
        wsp.set_values(path, "sync", {"writer": "alpha"})
    assert path.read_text(encoding="utf-8") == '[sync]\nwriter = "hub"\n# my note\n'
    assert sorted(p.name for p in tmp_path.iterdir()) == ["brainkit.toml"]


# --- names, terms, cards --------------------------------------------------------------


def test_the_machine_name_is_pinned_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BRAINKIT_MACHINE")
    monkeypatch.setattr("socket.gethostname", lambda: "HUL-0095.local")
    assert wsp.pin_machine_name() == "hul-0095"
    # The host name changes with the network; the machine does not.
    monkeypatch.setattr("socket.gethostname", lambda: "Mac.fritz.box")
    assert wsp.machine_name() == "hul-0095"
    assert wsp.pin_machine_name() == ""
    monkeypatch.setenv("BRAINKIT_MACHINE", "ci")
    assert wsp.pin_machine_name() == ""


def test_setup_pins_the_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BRAINKIT_MACHINE")
    monkeypatch.setattr("socket.gethostname", lambda: "studio.local")
    repo = tmp_path / "code"
    repo.mkdir()
    ws, done = onboard.setup(name="acme", repos=[repo], home=tmp_path, timer=False)
    assert ws.machine == "studio" and ws.is_writer
    assert any("called 'studio' from now on" in line for line in done)
    monkeypatch.setattr("socket.gethostname", lambda: "elsewhere")
    assert wsp.load(ws.root).is_writer


def test_a_profile_without_a_term_is_at_term_zero(tmp_path: Path) -> None:
    ws, _ = wsp.init(tmp_path / "acme")
    assert ws.term == 0 and not ws.problems()
    wsp.set_values(ws.root / "brainkit.toml", "sync", {"term": -1})
    bad = wsp.load(ws.root)
    assert bad.term == 0
    assert bad.problems() == ["[sync] term: expected a whole number, 0 or more"]


def test_only_the_shared_profile_says_who_writes(trio: Trio) -> None:
    # A machine's own file naming it the writer would be a second writer.
    _local(trio.roots["alpha"], writer="alpha", term="9")
    alpha = trio.be("alpha")
    assert (alpha.writer, alpha.term, alpha.is_writer) == ("hub", 0, False)
    assert not wsp.writes(alpha)
    # A profile that cannot be read names nobody.
    hub = trio.be("hub")
    assert wsp.writes(hub)
    (hub.root / "brainkit.toml").write_text("[sync\n", encoding="utf-8")
    assert not wsp.writes(hub)


def test_cards_make_the_roster_and_every_sync_sends_this_machines(trio: Trio) -> None:
    # (Nothing here writes a card by hand: a sync does, on any machine.)
    trio.sync("alpha")
    trio.sync("beta")
    hub = trio.be("hub")
    assert [card.name for card in machines.roster(hub)] == ["alpha", "beta"]
    assert sync.sync(hub).role == "writer"
    assert [card.name for card in machines.roster(hub)] == ["hub", "alpha", "beta"]
    trio.sync("beta")
    beta = trio.be("beta")
    cards = {card.name: card for card in machines.roster(beta)}
    assert cards["hub"].role == "writer" and cards["alpha"].role == "mirror"
    assert cards["alpha"].address == str(trio.roots["alpha"])
    # A card that says the same is not written again within the hour.
    path = beta.state / "machine.json"
    machines.write_card(beta)
    before = path.read_text(encoding="utf-8")
    assert json.loads(before)["synced_at"]
    machines.write_card(beta)
    assert path.read_text(encoding="utf-8") == before


def test_a_card_that_cannot_be_read_is_no_card(tmp_path: Path) -> None:
    path = tmp_path / "machine.json"
    assert machines.read_card(path) is None
    path.write_text("[]", encoding="utf-8")
    assert machines.read_card(path) is None
    path.write_text('{"name": "x", "term": true, "seen_at": "soon"}', "utf-8")
    assert machines.read_card(path) == machines.Card(name="x", seen_at="soon")
    assert sync.card_address(tmp_path, "nobody") == ""


def test_an_address_others_can_reach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, _ = wsp.init(tmp_path / "acme")
    monkeypatch.setattr("socket.gethostname", lambda: "studio.local")
    monkeypatch.setattr("getpass.getuser", lambda: "me")
    assert machines.own_address(ws) == f"me@studio.local:{ws.root}"
    config = wsp.config_dir() / "config.toml"
    wsp.set_values(config, "machine", {"host": "studio.tailnet"})
    assert machines.own_address(ws) == f"studio.tailnet:{ws.root}"
    _local(ws.root, address="/Volumes/shared/acme")
    assert machines.own_address(wsp.load(ws.root)) == "/Volumes/shared/acme"


def test_status_line(trio: Trio) -> None:
    hub = trio.be("hub")
    assert machines.status_line(hub) == "This machine (hub) writes this brain."
    alpha = trio.be("alpha")
    assert machines.status_line(alpha).endswith("mirrors hub, not synced yet.")
    trio.sync("alpha")
    assert "mirrors hub, synced just now." in machines.status_line(trio.be("alpha"))
    assert "Mirrors: alpha (here just now)" in machines.status_line(trio.be("hub"))
    _local(trio.roots["alpha"])
    assert "no way to reach it" in machines.status_line(trio.be("alpha"))


def test_ago() -> None:
    import datetime as dt

    now = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)
    assert machines.ago("2026-12-20T11:48:00+00:00", now) == "12 minutes ago"
    assert machines.ago("2026-12-20T11:00:00", now) == "1 hour ago"
    assert machines.ago("2026-12-17T12:00:00+00:00", now) == "3 days ago"
    assert machines.ago("2026-12-20T11:59:50+00:00", now) == "just now"
    assert machines.ago("", now) == machines.ago("yesterday", now) == ""


# --- a planned handover ----------------------------------------------------------


def test_a_planned_handover_ends_with_one_writer_and_nothing_lost(trio: Trio) -> None:
    trio.capture("hub", "Kickoff: we ship single sign-on first.", "kickoff.md")
    trio.sync("alpha")
    trio.sync("beta")
    trio.capture("alpha", "Queued on the mirror before the handover.", "late.md")

    said = machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    assert "alpha writes acme from now on (term 1)" in said
    hub = trio.be("hub")
    assert (hub.writer, hub.term, hub.peer) == ("alpha", 1, str(trio.roots["alpha"]))
    # Until alpha has the last copy there is no writer, and nothing is lost by
    # that: a capture on either machine waits in its inbox.
    assert not trio.be("alpha").is_writer
    trio.capture("hub", "Captured while nobody writes.", "between.md")
    assert [p.name[:4] for p in trio.be("hub").inbox.iterdir()] == ["cap-"]

    assert trio.sync("alpha").pulled
    alpha = trio.be("alpha")
    assert alpha.is_writer and alpha.term == 1
    trio.file("alpha")  # what it had queued as a mirror
    assert len(trio.records("alpha")) == 2

    # The old writer is a mirror like any other: it sends what it queued,
    # pulls, and nothing of its own is set aside.
    report = trio.sync("hub")
    assert report.pulled and not report.conflicts
    trio.file("alpha")
    trio.sync("hub")
    assert (
        trio.records("hub") == trio.records("alpha") and len(trio.records("hub")) == 3
    )

    # The other mirror still points at the old writer, and finds the new one.
    report = trio.sync("beta")
    assert report.followed == f"alpha at {trio.roots['alpha']}"
    assert trio.be("beta").peer == str(trio.roots["alpha"])
    assert trio.records("beta") == trio.records("alpha")
    again = trio.sync("beta")
    assert again.pulled and not again.followed


def test_stepping_down_needs_the_writer_and_a_machine_it_can_reach(trio: Trio) -> None:
    hub = trio.be("hub")
    where = str(trio.roots["alpha"])
    with pytest.raises(machines.RoleError, match="never synced"):
        machines.step_down(hub, "alpha", where)
    with pytest.raises(machines.RoleError, match="already writes"):
        machines.step_down(hub, "hub", str(hub.root))
    trio.sync("alpha")
    hub = trio.be("hub")
    with pytest.raises(machines.RoleError, match="bad peer"):
        machines.step_down(hub, "alpha", "relative/path")
    with pytest.raises(machines.RoleError, match="cannot reach alpha's copy"):
        machines.step_down(hub, "alpha", str(trio.roots["alpha"].with_name("gone")))
    alpha = trio.be("alpha")
    with pytest.raises(machines.RoleError, match="does not write acme: hub does"):
        machines.step_down(alpha, "beta", str(trio.roots["beta"]))
    assert trio.be("hub").is_writer and trio.be("hub").term == 0


def test_stepping_down_waits_for_what_is_running(trio: Trio) -> None:
    trio.sync("alpha")
    hub = trio.be("hub")
    where = str(trio.roots["alpha"])
    with (
        jobs._lock(hub.local / "locks" / "tick-slow.lock"),
        pytest.raises(machines.RoleError, match="agent job is running"),
    ):
        machines.step_down(hub, "alpha", where)
    with (
        jobs._lock(hub.local / "locks" / "tick-fast.lock"),
        pytest.raises(machines.RoleError, match="scheduler is busy"),
    ):
        machines.step_down(hub, "alpha", where, wait=0.3)
    with (
        job_window(hub.bundle),
        pytest.raises(machines.RoleError, match="agent job is running"),
    ):
        machines.step_down(hub, "alpha", where)
    # Another process is in the middle of a write that needs the role.
    with (hub.local / "locks" / "role.lock").open("a") as other:
        fcntl.flock(other, fcntl.LOCK_SH)
        with pytest.raises(machines.RoleError, match="being written here"):
            machines.step_down(hub, "alpha", where, wait=0.3)
    assert trio.be("hub").is_writer and trio.be("hub").term == 0
    assert "(term 1)" in machines.step_down(trio.be("hub"), "alpha", where)


def test_a_step_down_that_cannot_finish_changes_nothing(trio: Trio) -> None:
    trio.sync("alpha")
    # This machine's own file is written in a way brainkit will not edit.
    (trio.roots["hub"] / ".brainkit" / "local.toml").write_text(
        f'sync = {{ address = "{trio.roots["hub"]}" }}\n', encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="by hand"):
        machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    hub = trio.be("hub")
    assert hub.is_writer and hub.term == 0 and wsp.writes(hub)


def test_a_writer_reached_as_a_folder_is_not_spoken_for(trio: Trio) -> None:
    trio.sync("alpha")
    with pytest.raises(machines.RoleError) as refused:
        machines.take_over(trio.be("alpha"))
    said = str(refused.value)
    assert "is reached as a folder here" in said and "On hub, run:" in said
    assert f"brainkit role step-down --to alpha --address {trio.roots['alpha']}" in said
    assert trio.be("hub").is_writer and not trio.be("alpha").is_writer


def test_role_writer_asks_the_writer_over_ssh(
    trio: Trio, capsys: pytest.CaptureFixture[str]
) -> None:
    trio.capture("hub", "Kickoff.", "kickoff.md")
    _local(
        trio.roots["alpha"],
        peer=f"me@hub:{trio.roots['hub']}",
        address=str(trio.roots["alpha"]),
    )

    def wire(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """rsync and ssh to ``me@hub``, played on this disk: the folder is the
        host's, and what runs "there" runs as hub."""
        call = [a.replace("me@hub:", "") for a in argv if not a.startswith("ssh -o")]
        if call[0] == "rsync":
            return sync._run([a for a in call if a != "-e"])
        command = shlex.split(call[-1])
        assert call[:3] == ["ssh", "me@hub", "--"] and command[0] == "brainkit"
        trio.monkeypatch.setenv("BRAINKIT_MACHINE", "hub")
        code = main(command[1:])
        trio.monkeypatch.setenv("BRAINKIT_MACHINE", "alpha")
        return subprocess.CompletedProcess(call, code, capsys.readouterr().out, "")

    done = machines.take_over(trio.be("alpha"), run=wire)
    assert done.done and not done.ask
    assert "alpha writes acme from now on (term 1)" in done.lines[0]
    assert done.lines[1] == "alpha writes acme now"
    assert done.lines[2].startswith("filed what was waiting here")
    assert trio.be("alpha").is_writer and not trio.be("hub").is_writer
    assert machines.take_over(trio.be("alpha")).lines == ["alpha already writes acme"]


def test_role_writer_needs_a_peer_and_a_reachable_writer(trio: Trio) -> None:
    trio.sync("alpha")
    _local(trio.roots["alpha"], address=str(trio.roots["alpha"]))
    with pytest.raises(machines.RoleError, match="no way to reach hub"):
        machines.take_over(trio.be("alpha"))
    _local(trio.roots["alpha"], peer=str(trio.roots["hub"].with_name("nowhere")))
    with pytest.raises(machines.RoleError, match="could not sync with hub first"):
        machines.take_over(trio.be("alpha"))


def test_role_writer_says_what_the_new_writer_lacks_as_the_writer_has_it_now(
    trio: Trio,
) -> None:
    trio.sync("alpha")
    assert machines.concerns(trio.be("alpha")) == []
    # The writer turns jobs on after this machine last looked.
    profile = trio.roots["hub"] / "brainkit.toml"
    with profile.open("a", encoding="utf-8") as handle:
        handle.write(
            '\n[agent]\ncommand = ["no-such-agent-cli"]\n'
            "[jobs.pull]\nenabled = true\n"
            '[sources.chat]\nkind = "slack"\n'
            '[links.docs]\npath = "/nowhere/docs"\n'
        )
    wsp.set_values(profile, "git", {"mode": "local"})
    asked = machines.take_over(trio.be("alpha"))
    assert not asked.done and len(asked.ask) == 4
    assert "no-such-agent-cli" in asked.ask[0] and "chat" in asked.ask[1]
    assert "docs" in asked.ask[2] and "Git history" in asked.ask[3]
    assert all(line.endswith("Go on?") for line in asked.ask)


# --- following ------------------------------------------------------------------------


def test_a_mirror_does_not_follow_a_writer_that_has_not_taken_over(trio: Trio) -> None:
    trio.capture("hub", "Before the handover.", "a.md")
    trio.sync("alpha")
    trio.sync("beta")
    # The old writer has stepped down; alpha has not pulled the last copy yet.
    machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    before = trio.be("beta")
    report = trio.sync("beta")
    assert "alpha is taking over as the writer (term 1)" in report.skipped
    assert not report.pulled and not report.followed
    after = trio.be("beta")
    assert (after.peer, after.writer, after.term) == (before.peer, "hub", 0)
    # What it saw is remembered all the same: a takeover from here goes above.
    assert sync.high_term(after) == 1
    forced = machines.take_over(after, force=True, yes=True)
    assert "(term 2)" in forced.lines[0]


def test_the_new_writer_is_the_writer_only_once_it_holds_everything(
    trio: Trio,
) -> None:
    trio.capture("hub", "Before the handover.", "a.md")
    trio.sync("alpha")
    trio.sync("beta")
    trio.capture("hub", "The last thing the old writer filed.", "last.md")
    machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    # Its last pull breaks off half way.
    with pytest.raises(SyncError, match=r"pull from .* failed"):
        trio.sync("alpha", run=failing("pull"))
    alpha = trio.be("alpha")
    assert not alpha.is_writer and (alpha.writer, alpha.term) == ("hub", 0)
    # ... so nobody follows it yet,
    assert "has not finished" in trio.sync("beta").skipped
    # ... and the next try finishes the job.
    assert trio.sync("alpha").pulled and trio.be("alpha").is_writer
    assert len(trio.records("alpha")) == 2
    assert trio.sync("beta").followed


def test_a_writer_nobody_can_place_is_an_error_that_says_what_to_set(
    trio: Trio,
) -> None:
    trio.sync("alpha")
    trio.sync("beta")
    machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    # (No copy says where alpha is.)
    for name in ("hub", "beta"):
        (trio.roots[name] / "state" / "alpha" / "machine.json").unlink(missing_ok=True)
    with pytest.raises(SyncError, match="nothing here says where it is"):
        sync.sync(trio.be("beta"))


def test_a_new_writer_that_cannot_be_reached_is_a_skip(trio: Trio) -> None:
    trio.sync("alpha")
    trio.sync("beta")
    machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    trio.roots["alpha"].rename(trio.roots["alpha"].with_name("gone"))
    report = sync.sync(trio.be("beta"))
    assert "cannot be reached at" in report.skipped and not report.pulled


def test_a_mirror_follows_a_writer_that_has_handed_on_again(trio: Trio) -> None:
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")  # (alpha holds beta's card)
    trio.hand_over("hub", "alpha")
    # hub mirrors alpha; a fourth machine, gamma, joins and takes over.
    gamma = trio.roots["hub"].parent.parent / "gamma" / "acme"
    trio.roots["gamma"] = gamma
    trio.monkeypatch.setenv("BRAINKIT_MACHINE", "gamma")
    wsp.init(gamma, overrides={"sync": {"writer": "alpha", "term": 1}})
    _local(gamma, peer=str(trio.roots["alpha"]), address=str(gamma))
    trio.sync("gamma")
    trio.sync("hub")  # (hub hears of gamma through alpha's state)
    trio.hand_over("alpha", "gamma")
    # beta still points at hub, which names alpha (term 1); alpha names gamma.
    trio.sync("hub")
    report = trio.sync("beta")
    assert report.followed == f"gamma at {gamma}" and report.pulled
    assert (trio.be("beta").writer, trio.be("beta").term) == ("gamma", 2)


def test_two_writers_at_one_term_copy_nothing(trio: Trio) -> None:
    trio.capture("hub", "Shared.", "a.md")
    trio.sync("beta")
    wsp.set_values(trio.roots["hub"] / "brainkit.toml", "sync", {"writer": "alpha"})
    before = sorted(p.name for p in (trio.roots["beta"] / "brain").rglob("*"))
    with pytest.raises(SyncError, match=r"names the writer 'alpha'.*expects 'hub'"):
        sync.sync(trio.be("beta"))
    assert sorted(p.name for p in (trio.roots["beta"] / "brain").rglob("*")) == before


def test_a_copy_that_is_behind_is_not_pulled_from(trio: Trio) -> None:
    trio.sync("beta")
    beta = trio.be("beta")
    sync.note_seen(beta, term=2)
    assert sync.high_term(beta) == 2
    sync.note_seen(beta, term=1)  # it never goes back
    assert sync.high_term(beta) == 2
    # Not pulled from, and not an error either: the writer may be elsewhere.
    report = sync.sync(beta)
    assert "is behind: its profile is at term 0" in report.skipped
    assert not report.pulled


def test_another_workspace_at_the_peers_address_is_not_pulled(trio: Trio) -> None:
    trio.capture("hub", "Ours.", "a.md")
    trio.sync("beta")
    # The folder at the address is another project's now.
    aside = trio.roots["hub"].with_name("acme-moved")
    trio.roots["hub"].rename(aside)
    trio.monkeypatch.setenv("BRAINKIT_MACHINE", "hub")
    other, _ = wsp.init(trio.roots["hub"], name="other-project")
    with pytest.raises(SyncError, match="is another workspace, not 'acme'"):
        sync.sync(trio.be("beta"))
    assert trio.records("beta")
    assert sync.profile_at(trio.be("beta"), str(other.root)) is None


def test_a_peer_that_changes_between_the_look_and_the_pull_is_not_pulled(
    trio: Trio,
) -> None:
    trio.capture("hub", "Ours.", "a.md")
    trio.sync("beta")
    profile = trio.roots["hub"] / "brainkit.toml"

    def changes_after_the_push(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        done = sync._run(argv)
        if "--partial" in argv and "--delete" not in argv:
            with profile.open("a", encoding="utf-8") as handle:
                handle.write("# restored from a backup just now\n")
        return done

    with pytest.raises(SyncError, match="changed while this machine was syncing"):
        sync.sync(trio.be("beta"), run=changes_after_the_push)
    assert trio.records("beta")
    assert trio.sync("beta").pulled  # the next one starts over


def test_the_profile_is_put_in_place_by_what_it_says(trio: Trio) -> None:
    # Two profiles of one size and one time: rsync would call them the same.
    trio.sync("beta")
    profile = trio.roots["hub"] / "brainkit.toml"
    text = profile.read_text(encoding="utf-8")
    when = profile.stat()
    profile.write_text(text.replace('name = "acme"', 'name = "acme" '), "utf-8")
    profile.write_text(text.replace("# brainkit", "# Brainkit"), encoding="utf-8")
    os.utime(profile, ns=(when.st_atime_ns, when.st_mtime_ns))
    assert trio.sync("beta").conflicts == []
    mine = (trio.roots["beta"] / "brainkit.toml").read_text(encoding="utf-8")
    assert mine == profile.read_text(encoding="utf-8") and "# Brainkit" in mine
    assert trio.sync("beta").conflicts == []  # and it is not taken for an edit


# --- a write and a change of role cannot cross -----------------------------------


def test_a_sync_asks_what_this_machine_is_now_not_what_it_was(trio: Trio) -> None:
    trio.sync("alpha")
    stale = trio.be("alpha")  # loaded while alpha still mirrored hub
    trio.hand_over("hub", "alpha")
    trio.capture("alpha", "Filed by the new writer.", "new.md")
    held = trio.records("alpha")
    # The old command goes on with the workspace it loaded.
    report = sync.sync(stale)
    assert report.role == "writer" and not report.pulled
    assert trio.records("alpha") == held and len(held) == 1


def test_a_capture_cannot_land_while_the_role_changes_hands(trio: Trio) -> None:
    hub = trio.be("hub")
    # Another process is handing the role over right now.
    with (hub.local / "locks" / "role.lock").open("a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        bronze.capture(hub, b"x", channel="file", external_id="x.md", filename="x.md")
        assert not (hub.raw / "file").exists()
        assert [path.name[:4] for path in hub.inbox.iterdir()] == ["cap-"]
        with pytest.raises(bronze.CaptureError, match="changing hands"):
            bronze.admit(hub)
        with pytest.raises(Exception, match="changing hands"):
            build_index(hub.bundle)
    # Afterwards it is the writer again, and files what waited.
    trio.file("hub")
    assert len(trio.records("hub")) == 1


def test_a_process_that_outlives_a_change_of_writer_queues(trio: Trio) -> None:
    trio.sync("alpha")
    stale = trio.be("hub")  # loaded while hub still wrote
    machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    assert stale.is_writer and not wsp.writes(stale)
    bronze.capture(stale, b"late", channel="file", external_id="x.md", filename="x.md")
    assert not (stale.raw / "file").exists()
    assert [path.name[:4] for path in stale.inbox.iterdir()] == ["cap-"]
    with pytest.raises(NotWriterError, match="is written by 'alpha'"):
        build_index(stale.bundle)


def test_a_job_that_runs_on_the_writer_does_not_start_on_what_is_a_mirror_by_now(
    trio: Trio,
) -> None:
    trio.sync("alpha")
    stale = trio.be("hub")
    machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    ran: list[str] = []

    def runner(kind: str) -> jobs.Runner:
        def run(ws: Workspace) -> jobs.Outcome:
            ran.append(f"{kind} as {'writer' if ws.is_writer else 'mirror'}")
            return jobs.Outcome(kind, "ok")

        return run

    kinds = {kind: runner(kind) for kind in ("sync", "sessions", "links", "normalize")}
    jobs.tick(stale, kinds, lanes=("fast",))
    # normalize is the writer's, and did not run; the rest ran as a mirror.
    assert ran == ["sync as mirror", "sessions as mirror", "links as mirror"]
    assert jobs.run_one(stale, "normalize", kinds).status == "skipped"


# --- a forced takeover, and the old writer's return ------------------------------


def test_a_forced_takeover_asks_first(trio: Trio) -> None:
    trio.sync("alpha")
    alpha = trio.be("alpha")
    unknown = machines.take_over(alpha, force=True).ask[0]
    assert unknown.startswith("hub was last seen at an unknown time, and this")
    sync.sync(trio.be("hub"))  # (the writer's card)
    trio.sync("alpha")
    asked = machines.take_over(trio.be("alpha"), force=True)
    assert not asked.done and not asked.lines
    assert asked.ask[0].startswith("hub was last seen just now")
    assert "Take over?" in asked.ask[0]
    assert not trio.be("alpha").is_writer
    with (
        job_window(trio.be("alpha").bundle),
        pytest.raises(machines.RoleError, match="agent job is running here"),
    ):
        machines.take_over(trio.be("alpha"), force=True, yes=True)
    assert not trio.be("alpha").is_writer


def _split(trio: Trio) -> None:
    """hub goes on writing, out of reach, and alpha takes over without it."""
    trio.capture("hub", "Known to both.", "shared.md")
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")  # (alpha now holds beta's card too)
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done


def _come_back(trio: Trio) -> str:
    """hub notices, steps aside, and everything it owes reaches alpha."""
    said = machines.settle(trio.be("hub"))
    trio.sync("hub")
    trio.file("alpha")
    trio.sync("hub")
    return said


def test_a_replaced_writer_keeps_everything_and_sends_what_only_it_held(
    trio: Trio,
) -> None:
    trio.capture("hub", "Known to both.", "shared.md")
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")
    trio.capture("hub", "Filed on the old writer after the last sync.", "only.md")
    only = trio.records("hub") - trio.records("alpha")
    assert len(only) == 1
    hub_root = trio.roots["hub"]
    hidden = hub_root.with_name("offline")
    hub_root.rename(hidden)

    taken = machines.take_over(trio.be("alpha"), force=True, yes=True)
    assert taken.done and "term 1" in taken.lines[0]
    alpha = trio.be("alpha")
    assert alpha.is_writer and alpha.term == 1

    # The other mirror cannot reach the old writer and finds the new one.
    report = trio.sync("beta")
    assert report.followed.startswith("alpha at ") and report.pulled
    assert not trio.sync("beta").followed

    # The old writer comes back, still calling itself the writer.
    hidden.rename(hub_root)
    hub = trio.be("hub")
    assert hub.is_writer and hub.term == 0
    said = machines.settle(hub)
    assert "alpha writes acme now (term 1)" in said
    assert "1 original(s) only this machine held are queued for alpha" in said
    hub = trio.be("hub")
    assert not hub.is_writer and hub.peer == str(trio.roots["alpha"])
    (kept,) = [p for p in (hub.local / "replaced").iterdir() if p.is_dir()]
    assert (kept / "brainkit.toml").is_file()
    assert any((kept / "raw" / "file").iterdir())
    assert (kept / "brain" / "notes" / "records").is_dir()
    assert (kept / "state" / "alpha" / "machine.json").is_file()
    assert not (kept / "brain" / ".brainkit").exists()
    # One question tells the owner what happened and where the copy is.
    (asked,) = questions.waiting(hub)
    assert asked.kind == "replaced" and str(kept) in asked.text
    assert machines.finish_stepping_aside(hub) == ""  # nothing is owed twice

    # The new writer files what only the old one held.
    trio.sync("hub")
    trio.file("alpha")
    assert only <= trio.records("alpha")
    assert trio.sync("hub").pulled
    assert trio.records("hub") == trio.records("alpha")


def test_what_is_owed_survives_a_first_pull_that_fails(trio: Trio) -> None:
    _split(trio)
    trio.capture("hub", "Only on the old writer.", "only.md")
    hub = trio.be("hub")
    said = machines.step_aside(
        hub, "alpha", 1, str(trio.roots["alpha"]), run=failing("pull")
    )
    assert "Not synced with alpha yet (pull from" in said
    hub = trio.be("hub")
    assert not hub.is_writer and machines._owed(hub)
    # More tries fail; nothing is forgotten, and nothing is claimed.
    with pytest.raises(SyncError):
        trio.sync("hub", run=failing("pull"))
    assert machines._owed(trio.be("hub")) and not questions.waiting(trio.be("hub"))
    # The first pull that works deletes the original here: it is in the kept
    # copy, and from there it goes to the new writer.
    assert main(["--workspace", str(hub.root), "sync"]) == 0
    assert not machines._owed(trio.be("hub"))
    trio.file("alpha")
    trio.sync("hub")
    assert len(trio.records("alpha")) == 2 == len(trio.records("hub"))


def test_what_is_owed_is_written_down_before_the_role_is_given_up(
    trio: Trio, monkeypatch: pytest.MonkeyPatch
) -> None:
    _split(trio)
    trio.capture("hub", "Only on the old writer.", "only.md")
    hub = trio.be("hub")
    real = wsp.set_values

    def dies_at_the_profile(path: Path, section: str, values: object) -> bool:
        if path.name == "brainkit.toml":
            raise KeyboardInterrupt
        return real(path, section, values)  # type: ignore[arg-type]

    monkeypatch.setattr(wsp, "set_values", dies_at_the_profile)
    with pytest.raises(KeyboardInterrupt):
        machines.step_aside(hub, "alpha", 1, str(trio.roots["alpha"]))
    monkeypatch.setattr(wsp, "set_values", real)
    hub = trio.be("hub")
    # It died before the handover line: still the writer, a copy already kept,
    # and the debt on file. The next look does it again, whole.
    assert hub.is_writer and len(machines._owed(hub)) == 1
    assert "queued for alpha" in machines.settle(hub)
    trio.sync("hub")
    trio.file("alpha")
    assert len(trio.records("alpha")) == 2


def test_the_kept_copy_is_whole_and_does_not_change_with_the_files_it_copied(
    trio: Trio,
) -> None:
    _split(trio)
    hub = trio.be("hub")
    note = hub.bundle / "notes" / "records" / "page.md"
    note.write_text("as it was", encoding="utf-8")
    (hub.root / "sessions" / "beta" / "claude-code").mkdir(parents=True)
    (hub.root / "sessions" / "beta" / "claude-code" / "s.jsonl").write_text("{}\n")
    (hub.root / "eval").mkdir()
    (hub.root / "eval" / "cases.jsonl").write_text("{}\n", encoding="utf-8")
    (hub.bundle / "notes" / "link.md").symlink_to(note)
    kept = hub.local / "replaced" / "t"
    machines._keep(hub, kept)
    assert (kept / "sessions" / "beta" / "claude-code" / "s.jsonl").is_file()
    assert (kept / "state" / "beta" / "machine.json").is_file()
    assert (kept / "eval" / "cases.jsonl").is_file()
    assert not (kept / "brain" / "notes" / "link.md").exists()
    # An editor writes into the live file; the kept one is another file.
    with note.open("a", encoding="utf-8") as handle:
        handle.write(", and then edited in place")
    assert (kept / "brain" / "notes" / "records" / "page.md").read_text() == "as it was"
    # An original is never written into: for those, a second name is enough.
    (original,) = (hub.raw / "file").rglob("*.md")
    assert (
        kept / original.relative_to(hub.root)
    ).stat().st_ino == original.stat().st_ino


def test_a_folder_that_cannot_be_read_stops_the_copy(
    trio: Trio, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = trio.be("hub")

    def walk(top: object, onerror: Callable[[OSError], None]) -> list[object]:
        onerror(PermissionError("cannot list"))
        return []

    monkeypatch.setattr(os, "walk", walk)
    with pytest.raises(PermissionError):
        machines._keep(hub, hub.local / "replaced" / "t")


def test_what_the_owner_forgot_meanwhile_is_not_sent_back(trio: Trio) -> None:
    trio.capture("hub", "Known to both, then forgotten.", "shared.md")
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    alpha = trio.be("alpha")
    (slug,) = trio.records("alpha")
    curate.forget(alpha, [slug])
    curate.purge(alpha, [slug])
    assert not any(alpha.raw.rglob("*.md"))
    # hub still holds it, and a later look at it too.
    trio.capture("hub", "Known to both, then forgotten. And edited.", "shared.md")
    said = _come_back(trio)
    assert "0 original(s) only this machine held" in said
    assert not any(trio.be("alpha").raw.rglob("*.md")) and not trio.records("alpha")
    (asked,) = questions.waiting(trio.be("hub"))
    assert "2 more were not sent: you have since asked to forget" in asked.text


def test_a_label_changed_on_the_old_writer_meanwhile_is_a_question_not_a_fact(
    trio: Trio,
) -> None:
    _split(trio)
    alpha = trio.be("alpha")
    (slug,) = trio.records("alpha")
    assert "restricted" in curate.label(alpha, slug, "restricted")
    # The old writer, out of reach, makes the same record public, and sees
    # the file once more under its old default.
    assert "public" in curate.label(trio.be("hub"), slug, "public")
    trio.capture("hub", "Known to both. Seen again.", "shared.md", sensitivity="client")
    said = _come_back(trio)
    assert "1 label change(s) not carried over" in said
    assert trio.label_of("alpha", "shared.md") == "restricted"
    # (The newer text did arrive: only the label did not come down with it.)
    assert "Seen again" in "".join(
        p.read_text()
        for p in (trio.roots["alpha"] / "brain/notes/records").glob("*.md")
    )
    (asked,) = questions.waiting(trio.be("hub"))
    assert "file:shared.md to public" in asked.text


def test_a_note_the_old_writer_made_private_meanwhile_arrives_private(
    trio: Trio,
) -> None:
    """(Final review.) Nothing but the label changed on the old writer: that
    observation is the only thing the new writer has not seen, and it is the
    one that must not be dropped."""
    _split(trio)
    (slug,) = trio.records("hub")
    assert "private" in curate.label(trio.be("hub"), slug, "private")
    _come_back(trio)
    assert privacy.is_private(trio.label_of("alpha", "shared.md"))


def test_what_is_sent_again_arrives_in_the_order_it_was_seen(trio: Trio) -> None:
    trio.capture("hub", "A", "doc.md")
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    # Out of reach, the old writer sees B, and then A again.
    trio.capture("hub", "B", "doc.md")
    trio.capture("hub", "A", "doc.md")
    said = _come_back(trio)
    assert "2 original(s) only this machine held" in said
    (item,) = bronze.items(trio.be("alpha"))
    assert item.payload.read_text(encoding="utf-8") == "A"
    assert len(item.revisions) == 3


def test_a_research_run_of_the_same_name_and_other_content_is_sent_too(
    trio: Trio,
) -> None:
    _split(trio)
    for name, summary in (("hub", "what hub found"), ("alpha", "what alpha found")):
        pack = trio.roots[name] / "raw" / "research" / "topic"
        pack.mkdir(parents=True)
        (pack / "result.json").write_text(json.dumps({"topic": summary}), "utf-8")
    same = trio.roots["hub"] / "raw" / "research" / "same"
    same.mkdir()
    (same / "result.json").write_text("{}", encoding="utf-8")
    (trio.roots["alpha"] / "raw" / "research" / "same").mkdir()
    (trio.roots["alpha"] / "raw" / "research" / "same" / "result.json").write_text("{}")
    (trio.roots["hub"] / "raw" / "research" / "not-a-run").mkdir()
    machines.settle(trio.be("hub"))
    sent = [
        p.name for p in trio.be("hub").inbox.iterdir() if p.name.startswith("pack-")
    ]
    assert len(sent) == 1 and sent[0].startswith("pack-topic-")


# --- two machines that both claim the role ---------------------------------------


def test_a_conflict_stops_this_machine_until_it_is_settled(trio: Trio) -> None:
    trio.sync("alpha")
    wsp.set_values(trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "alpha"})
    hub = trio.be("hub")
    with pytest.raises(SyncError, match="hub and alpha both say they write acme"):
        machines.settle(hub)
    # Not for one look only: on every later one, at once, also when the
    # other machine does not answer.
    with pytest.raises(SyncError, match="at term 0"):
        machines.settle(hub)
    away = trio.roots["alpha"].with_name("away")
    trio.roots["alpha"].rename(away)
    with pytest.raises(SyncError, match="at term 0"):
        machines.settle(hub)
    away.rename(trio.roots["alpha"])
    # Meanwhile it writes nothing only the writer may; captures wait.
    assert not wsp.writes(hub)
    bronze.capture(hub, b"x", channel="file", external_id="x.md", filename="x.md")
    assert not (hub.raw / "file").exists() and any(hub.inbox.iterdir())
    with pytest.raises(bronze.CaptureError, match="both say they write"):
        bronze.normalize(hub)
    with pytest.raises(NotWriterError, match="both say they write"):
        build_index(hub.bundle)
    with pytest.raises(machines.RoleError, match="both say they write"):
        machines.step_down(hub, "alpha", str(trio.roots["alpha"]))
    assert "both say they write" in machines.status_line(hub)
    (check,) = [c for c in doctor.check_roster(hub) if c.status == "fail"]
    assert "role writer --force --yes" in check.fix


def test_the_owner_settles_a_conflict_on_the_machine_that_should_write(
    trio: Trio,
) -> None:
    trio.sync("alpha")
    wsp.set_values(trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "alpha"})
    hub = trio.be("hub")
    with pytest.raises(SyncError):
        machines.settle(hub)
    asked = machines.take_over(hub, force=True)
    assert not asked.done and "hub and alpha both say they write acme" in asked.ask[0]
    assert "Make this machine (hub) the one that writes?" in asked.ask[0]
    done = machines.take_over(hub, force=True, yes=True)
    assert done.done and "hub writes acme at term 1" in done.lines[0]
    hub = trio.be("hub")
    assert wsp.writes(hub) and hub.term == 1
    # The other one, which never noticed, follows when it next looks.
    said = machines.settle(trio.be("alpha"))
    assert "hub writes acme now (term 1)" in said
    assert not trio.be("alpha").is_writer
    assert machines.settle(trio.be("hub"), now=1e12) == ""


def test_a_conflict_ends_when_the_other_machine_is_heard_to_have_given_way(
    trio: Trio,
) -> None:
    trio.sync("alpha")
    alpha_profile = trio.roots["alpha"] / "brainkit.toml"
    wsp.set_values(alpha_profile, "sync", {"writer": "alpha"})
    hub = trio.be("hub")
    with pytest.raises(SyncError):
        machines.settle(hub)
    wsp.set_values(alpha_profile, "sync", {"writer": "hub"})  # (put right by hand)
    assert machines.settle(hub) == "" and wsp.writes(hub)


def test_a_writer_already_asked_raises_the_term_when_told_to(trio: Trio) -> None:
    hub = trio.be("hub")
    asked = machines.take_over(hub, force=True)
    assert "hub already writes acme. Raise the term" in asked.ask[0]
    assert machines.take_over(hub, force=True, yes=True).done
    assert trio.be("hub").term == 1


def test_two_machines_at_a_later_term_are_not_picked_between(trio: Trio) -> None:
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")
    # Each takes over on its own, out of reach of the other.
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    assert machines.take_over(trio.be("beta"), force=True, yes=True).done
    hub = trio.be("hub")
    with pytest.raises(SyncError, match="alpha and beta both say they write acme"):
        machines.settle(hub)
    assert trio.be("hub").is_writer  # it gave way to neither
    assert sync.high_term(hub) == 1
    # A fourth copy that cannot reach its peer does not pick one either.
    gamma = trio.roots["hub"].parent.parent / "gamma" / "acme"
    trio.roots["gamma"] = gamma
    trio.monkeypatch.setenv("BRAINKIT_MACHINE", "gamma")
    wsp.init(gamma, overrides={"sync": {"writer": "hub"}})
    _local(gamma, peer=str(gamma.with_name("nowhere")), address=str(gamma))
    for name in ("alpha", "beta"):
        card = trio.roots[name] / "state" / name / "machine.json"
        target = gamma / "state" / name / "machine.json"
        target.parent.mkdir(parents=True)
        target.write_text(card.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(SyncError, match="alpha and beta both say they write"):
        sync.sync(trio.be("gamma"))
    # The owner names alpha: everyone follows the later term.
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    assert "alpha writes acme now (term 2)" in machines.settle(trio.be("hub"))
    assert "alpha writes acme now (term 2)" in machines.settle(trio.be("beta"))
    sync.note_seen(trio.be("gamma"), looked_at=0)
    assert trio.sync("gamma").followed.startswith("alpha at ")


def test_a_copy_older_than_what_this_machine_last_wrote_does_not_go_on_by_itself(
    trio: Trio,
) -> None:
    # (This copy was put back from a backup made before a handover to it: it
    # may lack what the last writer filed.)
    trio.sync("alpha")
    wsp.set_values(
        trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "hub", "term": 4}
    )
    hub = trio.be("hub")
    with pytest.raises(SyncError, match="older than what this machine last wrote"):
        machines.settle(hub)
    assert not wsp.writes(hub) and trio.be("hub").term == 0
    with pytest.raises(SyncError, match="older than what"):  # and stays so
        machines.settle(hub)
    # The owner says this copy is the one to go on with.
    done = machines.take_over(hub, force=True, yes=True)
    assert done.done and trio.be("hub").term == 5 and wsp.writes(trio.be("hub"))
    assert machines.settle(trio.be("hub"), force=True) == ""


def test_settle_does_nothing_for_a_machine_alone_or_a_mirror(trio: Trio) -> None:
    def never(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"no network expected: {argv}")

    assert machines.settle(trio.be("hub"), run=never) == ""  # no other card
    trio.sync("alpha")
    assert machines.settle(trio.be("alpha"), run=never) == ""  # a mirror
    hub = trio.be("hub")
    assert machines.settle(hub) == ""  # the mirror agrees
    assert machines.settle(hub, run=never) == ""  # looked a moment ago
    with pytest.raises(AssertionError, match="no network expected"):
        machines.settle(hub, run=never, force=True)


def test_a_writer_that_was_replaced_finds_the_new_one_through_its_peer(
    trio: Trio, capsys: pytest.CaptureFixture[str]
) -> None:
    # Nothing here has a card for alpha: only an address the owner typed.
    wsp.set_values(
        trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "alpha", "term": 1}
    )
    hub = trio.be("hub")
    assert machines.settle(hub) == ""
    _local(hub.root, address=str(hub.root), peer=str(trio.roots["alpha"]))
    assert main(["--workspace", str(hub.root), "sync"]) == 0
    assert "alpha writes acme now (term 1)" in capsys.readouterr().out
    assert not trio.be("hub").is_writer


def test_stepping_aside_needs_an_address_and_waits_for_a_job(trio: Trio) -> None:
    hub = trio.be("hub")
    with pytest.raises(SyncError, match="nothing here says where it is"):
        machines.step_aside(hub, "alpha", 1, "")
    with job_window(hub.bundle):
        said = machines.step_aside(hub, "alpha", 1, str(trio.roots["alpha"]))
    assert "follows when its agent job ends" in said and trio.be("hub").is_writer
    with (hub.local / "locks" / "role.lock").open("a") as other:
        fcntl.flock(other, fcntl.LOCK_SH)
        said = machines.step_aside(hub, "alpha", 1, str(trio.roots["alpha"]))
    assert "what is being written here is done" in said and trio.be("hub").is_writer


# --- the commands ----------------------------------------------------------------


def test_machines_and_role_commands(
    trio: Trio, capsys: pytest.CaptureFixture[str]
) -> None:
    trio.sync("alpha")
    trio.be("alpha")
    root = str(trio.roots["alpha"])
    assert main(["--workspace", root, "role"]) == 0
    assert "mirrors hub" in capsys.readouterr().out
    assert main(["--workspace", root, "machines", "--check"]) == 0
    out = capsys.readouterr().out
    assert "alpha (this machine)  mirror" in out and "reaches the writer" in out
    assert main(["--workspace", root, "machines", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [(row["name"], row["role"]) for row in rows] == [
        ("hub", "writer"),
        ("alpha", "mirror"),
    ]
    assert main(["--workspace", root, "role", "step-down"]) == 2
    assert "needs --to NAME" in capsys.readouterr().err
    assert main(["--workspace", root, "role", "writer", "--force"]) == 3
    out = capsys.readouterr().out
    assert out.startswith("ask: hub was last seen")
    assert "until answered: nothing changes" in out
    # The writer is a folder here, so the command says what to run there.
    assert main(["--workspace", root, "role", "writer"]) == 1
    err = capsys.readouterr().err
    assert "On hub, run:" in err and "then here: brainkit sync" in err
    trio.be("hub")
    hub_root = str(trio.roots["hub"])
    step = ["role", "step-down", "--to", "alpha", "--address", root]
    assert main(["--workspace", hub_root, *step]) == 0
    assert "alpha writes acme from now on" in capsys.readouterr().out
    trio.be("alpha")
    assert main(["--workspace", root, "sync"]) == 0
    assert "this machine (alpha) writes acme from now on" in capsys.readouterr().out
    assert main(["--workspace", root, "role", "writer"]) == 0
    assert "alpha already writes acme" in capsys.readouterr().out
    trio.be("hub")
    assert main(["--workspace", hub_root, "machines", "--check"]) == 0
    out = capsys.readouterr().out
    assert "This machine (hub) mirrors alpha" in out and "cannot reach" not in out
    _local(trio.roots["hub"], peer=str(trio.roots["hub"].with_name("nowhere")))
    assert main(["--workspace", hub_root, "machines", "--check"]) == 0
    assert "cannot reach the writer" in capsys.readouterr().out


def test_a_tick_first_makes_sure_the_writer_still_is_one(
    trio: Trio, capsys: pytest.CaptureFixture[str]
) -> None:
    trio.sync("alpha")
    wsp.set_values(
        trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "alpha", "term": 1}
    )
    trio.be("hub")
    root = str(trio.roots["hub"])
    assert main(["--workspace", root, "jobs", "tick", "--lane", "fast"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("role: alpha writes acme now (term 1)")
    assert len(out.splitlines()) == 1  # nothing else ran this round
    assert not trio.be("hub").is_writer
    assert main(["--workspace", root, "jobs", "tick", "--lane", "fast"]) == 0
    out = capsys.readouterr().out
    assert "sync: ok" in out and "normalize" not in out


def test_no_tick_runs_anything_while_two_machines_claim_the_role(
    trio: Trio, capsys: pytest.CaptureFixture[str]
) -> None:
    trio.sync("alpha")
    wsp.set_values(trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "alpha"})
    trio.be("hub")
    for _ in range(3):  # (not on the first tick only)
        assert main(["--workspace", str(trio.roots["hub"]), "jobs", "tick"]) == 0
        out = capsys.readouterr().out
        assert out.startswith("role: hub and alpha both say they write acme at term 0")
        assert len(out.splitlines()) == 1
    assert main(["--workspace", str(trio.roots["hub"]), "sync"]) == 1
    assert "both say they write" in capsys.readouterr().err


def test_a_writer_that_must_wait_for_its_job_runs_nothing_and_looks_again(
    trio: Trio, capsys: pytest.CaptureFixture[str]
) -> None:
    trio.sync("alpha")
    wsp.set_values(
        trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "alpha", "term": 1}
    )
    hub = trio.be("hub")
    root = str(hub.root)
    with job_window(hub.bundle):
        assert main(["--workspace", root, "jobs", "tick", "--lane", "fast"]) == 0
        out = capsys.readouterr().out
        assert "follows when its agent job ends" in out and len(out.splitlines()) == 1
    assert main(["--workspace", root, "jobs", "tick", "--lane", "fast"]) == 0
    assert capsys.readouterr().out.startswith("role: alpha writes acme now (term 1)")


# --- doctor ------------------------------------------------------------------------


def test_doctor_names_a_host_name_that_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAINKIT_MACHINE", "mac")
    ws, _ = wsp.init(tmp_path / "acme")
    (ws.state).mkdir(parents=True)
    assert doctor.check_role(ws).detail == "writer"
    # The same disk, after the host name changed and nothing pinned the name.
    monkeypatch.delenv("BRAINKIT_MACHINE")
    monkeypatch.setattr("socket.gethostname", lambda: "HUL-0095.local")
    lost = wsp.load(ws.root)
    check = doctor.check_role(lost)
    # Nothing proves it (the writer kept no card): both readings, both fixes.
    assert check.status == "fail" and "if it IS mac, its name moved" in check.detail
    assert 'if this machine is mac: [machine] name = "mac"' in check.fix
    assert "if it is another machine: set [sync] peer" in check.fix
    assert not (wsp.config_dir() / "machine-id").exists()  # doctor writes nothing
    # With the writer's card on file, carrying this machine's id, it is plain.
    monkeypatch.setenv("BRAINKIT_MACHINE", "mac")
    sync.sync(wsp.load(ws.root))
    monkeypatch.delenv("BRAINKIT_MACHINE")
    check = doctor.check_role(wsp.load(ws.root))
    assert "it probably is mac" in check.detail
    assert check.fix.startswith('pin the name: [machine] name = "mac"')


def test_doctor_does_not_tell_a_mirror_to_take_the_writers_name(trio: Trio) -> None:
    trio.sync("alpha")  # a real mirror: the writer's state arrived by sync
    _local(trio.roots["alpha"])  # ... which then lost its peer
    trio.monkeypatch.delenv("BRAINKIT_MACHINE")
    trio.monkeypatch.setattr("socket.gethostname", lambda: "alpha.local")
    check = doctor.check_role(wsp.load(trio.roots["alpha"]))
    assert check.status == "fail" and check.fix.startswith("set [sync] peer")
    assert "probably" not in check.detail


def test_doctor_lists_the_other_machines_and_a_second_name(trio: Trio) -> None:
    trio.sync("alpha")
    hub = trio.be("hub")
    sync.sync(hub)
    # (One config folder plays every machine here, so all share one id.)
    checks = doctor.check_roster(hub)
    assert [check.status for check in checks] == ["warn", "info"]
    assert "also been here as alpha" in checks[0].detail
    assert "alpha (mirror, here just now)" in checks[1].detail
    assert doctor.check_role(hub).detail == "writer"
    wsp.set_values(hub.root / "brainkit.toml", "sync", {"term": 3})
    assert doctor.check_role(trio.be("hub")).detail == "writer, term 3"
    alone = wsp.init(trio.roots["hub"].with_name("solo"))[0]
    assert doctor.check_roster(alone) == []


# --- what a second review found ----------------------------------------------------


def test_set_values_leaves_a_key_that_is_right_exactly_as_it_was_typed(
    tmp_path: Path,
) -> None:
    path = tmp_path / "brainkit.toml"
    path.write_bytes(b'[sync]\n  writer\t=\t"hub"   \nterm=0\n')
    assert wsp.set_values(path, "sync", {"writer": "hub", "term": 1})
    assert path.read_bytes() == b'[sync]\n  writer\t=\t"hub"   \nterm=1\n'
    # A changed value keeps what stands around it, a comment after nan too.
    path.write_bytes(b"[x]\n  a\t=  nan   # keep\nb = -0.0\n")
    assert wsp.set_values(path, "x", {"a": "new"})
    assert path.read_bytes() == b'[x]\n  a\t=  "new"   # keep\nb = -0.0\n'
    # Minus zero is not zero, and is written when asked for.
    assert wsp.set_values(path, "x", {"b": 0.0})
    assert not wsp.set_values(path, "x", {"b": 0.0})
    assert path.read_bytes().endswith(b"b = 0.0\n")


def test_a_file_saved_by_someone_else_is_not_written_over(tmp_path: Path) -> None:
    path = tmp_path / "brainkit.toml"
    path.write_bytes(b"theirs, saved a moment ago\n")
    with pytest.raises(ConfigError, match="changed by someone else"):
        wsp.replace_if_unchanged(path, b"what was read\n", b"what would be written\n")
    assert path.read_bytes() == b"theirs, saved a moment ago\n"
    assert [p.name for p in tmp_path.iterdir()] == ["brainkit.toml"]
    # A table is appended the same way: never over a profile as it WAS.
    path.write_text('[sync]\nwriter = "hub"\n', encoding="utf-8")
    assert onboard.append_table(path, "subs.bar", [])
    assert not onboard.append_table(path, "subs.bar", [])
    assert path.read_text(encoding="utf-8").endswith("\n[subs.bar]\n")


def test_a_handover_the_new_writer_never_finished_does_not_cost_the_last_writes(
    trio: Trio,
) -> None:
    trio.capture("hub", "Known to both.", "shared.md")
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")
    trio.capture("hub", "The last thing the old writer filed.", "last.md")
    machines.step_down(trio.be("hub"), "alpha", str(trio.roots["alpha"]))
    assert sync.pending_handover(trio.be("hub"))["to"] == "alpha"
    # alpha never pulls that last copy. The owner makes it the writer anyway
    # (it lands on the very term the handover had).
    forced = machines.take_over(trio.be("alpha"), force=True, yes=True)
    assert "(term 1)" in forced.lines[0] and len(trio.records("alpha")) == 1
    # The old writer syncs with it. The role was not taken as planned, so what
    # it held is kept before the pull deletes it, and owed.
    assert trio.sync("hub").pulled
    hub = trio.be("hub")
    assert not sync.pending_handover(hub) and len(machines._owed(hub)) == 1
    assert len(trio.records("hub")) == 1
    assert "1 original(s) only this machine held" in machines.finish_stepping_aside(hub)
    trio.sync("hub")
    trio.file("alpha")
    trio.sync("hub")
    assert len(trio.records("alpha")) == 2 == len(trio.records("hub"))


def test_a_handover_taken_as_planned_keeps_no_copy(trio: Trio) -> None:
    trio.capture("hub", "Known to both.", "shared.md")
    trio.sync("alpha")
    trio.hand_over("hub", "alpha")
    assert trio.be("alpha").text("sync", "handover")  # the mark came with the pull
    assert trio.sync("hub").pulled
    hub = trio.be("hub")
    assert not sync.pending_handover(hub) and not machines._owed(hub)
    assert not (hub.local / "replaced").exists()


def test_a_machine_pointed_at_a_mirror_goes_to_the_writer_itself(trio: Trio) -> None:
    trio.capture("hub", "Filed on the writer.", "a.md")
    sync.sync(trio.be("hub"))  # (the writer's card, and whose copy its folder is)
    trio.sync("alpha")
    # beta was joined through alpha's folder, which is a mirror's.
    _local(
        trio.roots["beta"],
        peer=str(trio.roots["alpha"]),
        address=str(trio.roots["beta"]),
    )
    trio.capture("beta", "Captured on beta.", "b.md")
    report = trio.sync("beta")
    assert report.followed == f"hub at {trio.roots['hub']}" and report.pulled
    assert trio.be("beta").peer == str(trio.roots["hub"])
    # What it captured went to the writer, not into the mirror's inbox.
    assert not (trio.roots["alpha"] / "inbox" / "beta").exists()
    trio.file("hub")
    assert len(trio.records("hub")) == 2


def test_a_mirror_with_no_way_to_the_writer_says_what_to_set(trio: Trio) -> None:
    trio.sync("alpha")  # (the writer never said where it is: it has no card)
    _local(
        trio.roots["beta"],
        peer=str(trio.roots["alpha"]),
        address=str(trio.roots["beta"]),
    )
    with pytest.raises(SyncError, match="is alpha's, a mirror of hub"):
        trio.sync("beta")
    assert not (trio.roots["alpha"] / "inbox" / "beta").exists()


def test_the_role_is_taken_over_from_the_machine_that_had_it_only(trio: Trio) -> None:
    trio.sync("alpha")
    trio.sync("beta")
    # A mirror's copy that names beta the writer is not the writer's word.
    wsp.set_values(
        trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "beta", "term": 1}
    )
    _local(
        trio.roots["beta"],
        peer=str(trio.roots["alpha"]),
        address=str(trio.roots["beta"]),
    )
    with pytest.raises(SyncError, match="it is alpha's copy, not hub's"):
        trio.sync("beta")
    assert not trio.be("beta").is_writer


def test_what_was_purged_is_not_brought_back_by_a_copy_that_arrives_late(
    trio: Trio,
) -> None:
    trio.capture("hub", "Filed, then forgotten.", "gone.md")
    trio.sync("alpha")
    # A mirror saw the same file again; its copy is still on the way.
    trio.capture("alpha", "Filed, then forgotten. Seen again.", "gone.md")
    hub = trio.be("hub")
    (slug,) = trio.records("hub")
    curate.forget(hub, [slug])
    curate.purge(hub, [slug])
    assert not (hub.raw / "file").exists() or not any((hub.raw / "file").iterdir())
    trio.sync("alpha")
    trio.file("hub")
    assert not any(trio.be("hub").raw.rglob("*.md")) and not trio.records("hub")
    # Nor by the same thing captured here again: its id stays forgotten.
    trio.capture("hub", "Filed, then forgotten. Dropped in once more.", "gone.md")
    assert not any(trio.be("hub").raw.rglob("*.md")) and not trio.records("hub")


def test_a_note_made_more_private_on_the_old_writer_arrives_so(trio: Trio) -> None:
    _split(trio)
    # Held by the old writer alone: captured, then made private there.
    trio.capture("hub", "Seen on hub only.", "mine.md", sensitivity="public")
    hub = trio.be("hub")
    (slug,) = trio.records("hub") - trio.records("alpha")
    assert "restricted" in curate.label(hub, slug, "restricted")
    _come_back(trio)
    assert trio.label_of("alpha", "mine.md") == "restricted"
    (asked,) = questions.waiting(trio.be("hub"))
    assert "label change" not in asked.text  # nothing was held back


def test_the_same_bytes_seen_at_another_moment_are_another_observation(
    trio: Trio,
) -> None:
    trio.capture("hub", "A", "doc.md")
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    trio.capture("alpha", "B", "doc.md")  # the new writer sees B first
    trio.capture("hub", "A again? no: C", "doc.md")
    trio.capture("hub", "B", "doc.md")  # ... and the old one sees B last
    _come_back(trio)
    (item,) = bronze.items(trio.be("alpha"))
    assert item.payload.read_text(encoding="utf-8") == "B"
    assert [e.sha256[:4] for e in item.revisions][-1] == item.latest.sha256[:4]
    assert len(item.revisions) == 4  # A, B (alpha), C, B (hub, later)


def test_a_tie_stays_a_tie_while_one_of_the_two_does_not_answer(trio: Trio) -> None:
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    assert machines.take_over(trio.be("beta"), force=True, yes=True).done
    hub = trio.be("hub")
    with pytest.raises(SyncError, match="alpha and beta both say they write"):
        machines.settle(hub)
    away = trio.roots["beta"].with_name("away")
    trio.roots["beta"].rename(away)
    # Only alpha answers now: that is no decision.
    with pytest.raises(SyncError, match="alpha and beta both say they write"):
        machines.settle(hub)
    assert trio.be("hub").is_writer and not wsp.writes(hub)
    # A later term is one.
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    assert "alpha writes acme now (term 2)" in machines.settle(trio.be("hub"))


def test_a_writer_that_learns_it_was_replaced_stops_at_once_and_stays_stopped(
    trio: Trio, capsys: pytest.CaptureFixture[str]
) -> None:
    trio.sync("alpha")
    # A mirror's copy has heard of a new writer this machine cannot place.
    wsp.set_values(
        trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "gamma", "term": 3}
    )
    hub = trio.be("hub")
    with pytest.raises(SyncError, match="nothing here says where gamma is"):
        machines.settle(hub)
    assert not wsp.writes(hub)
    bronze.capture(hub, b"x", channel="file", external_id="x.md", filename="x.md")
    assert not (hub.raw / "file").exists() and any(hub.inbox.iterdir())
    for _ in range(2):  # on every tick, not once in a quarter of an hour
        assert main(["--workspace", str(hub.root), "jobs", "tick"]) == 0
        out = capsys.readouterr().out
        assert out.startswith("role: gamma writes acme now (term 3)")
        assert len(out.splitlines()) == 1
    # And when no copy that answers names anyone at that term any more:
    wsp.set_values(
        trio.roots["alpha"] / "brainkit.toml", "sync", {"writer": "hub", "term": 0}
    )
    with pytest.raises(SyncError, match="none that answers says which"):
        machines.settle(hub)
    assert not wsp.writes(hub)
    # The owner decides.
    assert machines.take_over(hub, force=True, yes=True).done
    assert wsp.writes(trio.be("hub")) and trio.be("hub").term == 4


def test_a_settlement_that_was_overtaken_does_nothing(trio: Trio) -> None:
    trio.sync("alpha")
    hub = trio.be("hub")
    # While this look was under way the owner made hub the writer at term 2.
    assert machines.take_over(hub, force=True, yes=True).done
    assert machines.take_over(trio.be("hub"), force=True, yes=True).done
    said = machines.step_aside(hub, "alpha", 1, str(trio.roots["alpha"]))
    assert "changed hands on this machine a moment ago (it is at term 2)" in said
    assert trio.be("hub").is_writer and not machines._owed(trio.be("hub"))


def test_a_mirror_remembers_the_latest_term_it_hears_of_and_follows_nothing_older(
    trio: Trio,
) -> None:
    trio.sync("alpha")
    trio.sync("beta")
    trio.sync("alpha")
    trio.sync("beta")  # (beta holds alpha's card)
    # alpha says it writes at term 2; beta's peer is gone; and a third copy
    # has heard of term 3 by a machine nobody here can reach.
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    assert machines.take_over(trio.be("alpha"), force=True, yes=True).done
    gamma = trio.roots["hub"].parent.parent / "gamma" / "acme"
    trio.monkeypatch.setenv("BRAINKIT_MACHINE", "gamma")
    wsp.init(gamma, overrides={"sync": {"writer": "delta", "term": 3}})
    sync.note_seen(trio.be("beta"), addresses={"gamma": str(gamma)})
    trio.roots["hub"].rename(trio.roots["hub"].with_name("away"))
    report = trio.sync("beta")
    assert not report.followed and not report.pulled
    assert sync.high_term(trio.be("beta")) == 3
    # A takeover from here goes above everything it has heard of.
    assert (
        "(term 4)" in machines.take_over(trio.be("beta"), force=True, yes=True).lines[0]
    )


def test_what_is_owed_is_filed_by_this_machine_when_it_writes_again(trio: Trio) -> None:
    trio.capture("hub", "Held here.", "mine.md")
    hub = trio.be("hub")
    kept = machines.keep_for_recovery(hub, "alpha")
    assert (kept / "raw" / "file").is_dir()
    # (The live original went with a pull; the role came back afterwards.)
    for item in (hub.raw / "file").iterdir():
        for path in item.iterdir():
            path.chmod(0o644)
            path.unlink()
        item.rmdir()
    for note in (hub.bundle / "notes" / "records").glob("file-*.md"):
        note.unlink()
    said = machines.finish_stepping_aside(hub)
    assert "1 original(s) only this machine held are queued for itself" in said
    trio.file("hub")
    assert len(trio.records("hub")) == 1 and not machines._owed(trio.be("hub"))


def test_planned_takeover_asks_about_the_daily_rounds_pull_and_a_linked_repository(
    trio: Trio,
) -> None:
    profile = trio.roots["hub"] / "brainkit.toml"
    with profile.open("a", encoding="utf-8") as handle:
        handle.write(
            "\n[jobs.refresh]\nenabled = true\n"
            '[sources.chat]\nkind = "slack"\n'
            '[repos.api]\nurl = "git@example.test:acme/api.git"\n'
            '[links.api-docs]\nrepo = "api"\n'
        )
    trio.sync("alpha")
    found = machines.concerns(trio.be("alpha"))
    assert any("chat" in line and "connectors" in line for line in found)
    assert any("linked repository api" in line for line in found)
