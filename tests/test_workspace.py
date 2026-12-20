"""The workspace: discovery, the three configuration layers, and ``init``."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from brainkit import workspace as wsp
from brainkit.workspace import ConfigError


def _machine(config_dir: Path, text: str) -> None:
    (config_dir / "config.toml").write_text(text, encoding="utf-8")


@pytest.fixture
def config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "config"
    path.mkdir()
    monkeypatch.setenv("BRAINKIT_CONFIG_DIR", str(path))
    return path


def test_merge_replaces_scalars_and_merges_tables() -> None:
    base = {"a": {"x": 1, "y": 2}, "b": [1], "c": "keep"}
    over = {"a": {"y": 3, "z": {"deep": True}}, "b": [2], "d": {"new": 1}}
    assert wsp.merge(base, over) == {
        "a": {"x": 1, "y": 3, "z": {"deep": True}},
        "b": [2],
        "c": "keep",
        "d": {"new": 1},
    }
    assert base["a"] == {"x": 1, "y": 2}  # the inputs are not modified


def test_read_toml_missing_file_is_empty_and_bad_toml_names_the_file(
    tmp_path: Path,
) -> None:
    assert wsp.read_toml(tmp_path / "absent.toml") == {}
    bad = tmp_path / "bad.toml"
    bad.write_text("a = = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"bad\.toml: not valid TOML"):
        wsp.read_toml(bad)
    binary = tmp_path / "binary.toml"
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ConfigError, match="cannot read"):
        wsp.read_toml(binary)


def test_emit_toml_round_trips_nested_tables() -> None:
    table = {
        "top": "value",
        "workspace": {"name": "acme", "odd key": 'q"uote'},
        "jobs": {"sync": {"every": "5m", "enabled": True, "n": 3}},
        "agent": {"command": ["claude", "-p"]},
        "empty": {},
    }
    assert tomllib.loads(wsp.emit_toml(table)) == table


def test_emit_toml_refuses_what_it_cannot_write() -> None:
    with pytest.raises(ConfigError, match="cannot write a NoneType"):
        wsp.emit_toml({"a": {"b": None}})


@pytest.mark.parametrize(
    ("text", "seconds"), [("5m", 300), ("90s", 90), ("2h", 7200), ("1 d", 86400)]
)
def test_duration_seconds(text: str, seconds: int) -> None:
    assert wsp.duration_seconds(text) == seconds


@pytest.mark.parametrize("text", ["", "5", "0m", "5w", "m5", "-1h"])
def test_duration_seconds_rejects(text: str) -> None:
    with pytest.raises(ConfigError, match="bad interval"):
        wsp.duration_seconds(text)


def test_clock_minutes() -> None:
    assert wsp.clock_minutes("00:00") == 0
    assert wsp.clock_minutes("7:05") == 425
    assert wsp.clock_minutes("23:59") == 1439
    for bad in ("24:00", "12:60", "noon", "1200"):
        with pytest.raises(ConfigError, match="bad time of day"):
            wsp.clock_minutes(bad)


def test_config_dir_follows_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BRAINKIT_CONFIG_DIR", str(tmp_path / "explicit"))
    assert wsp.config_dir() == tmp_path / "explicit"
    monkeypatch.delenv("BRAINKIT_CONFIG_DIR")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert wsp.config_dir() == tmp_path / "xdg" / "brainkit"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert wsp.config_dir() == tmp_path / "home" / ".config" / "brainkit"


def test_machine_name_sources(
    monkeypatch: pytest.MonkeyPatch, config_dir: Path
) -> None:
    assert wsp.machine_name() == "testbox"  # $BRAINKIT_MACHINE wins
    monkeypatch.delenv("BRAINKIT_MACHINE")
    _machine(config_dir, '[machine]\nname = "Mac Mini"\n')
    assert wsp.machine_name() == "mac-mini"
    assert wsp.machine_name({"machine": {"name": "Other"}}) == "other"
    monkeypatch.setattr(
        "brainkit.workspace.socket.gethostname", lambda: "HUL-0095.local"
    )
    assert wsp.machine_name({}) == "hul-0095"
    monkeypatch.setattr("brainkit.workspace.socket.gethostname", lambda: "...")
    assert wsp.machine_name({"machine": "not a table"}) == "machine"


def test_registry_round_trip(config_dir: Path, tmp_path: Path) -> None:
    assert wsp.load_registry() == {}
    wsp.register("beta", tmp_path / "b")
    wsp.register("alpha", tmp_path / "a")
    wsp.register("beta", tmp_path / "b2")  # re-registering moves it
    assert wsp.load_registry() == {"alpha": tmp_path / "a", "beta": tmp_path / "b2"}
    text = (config_dir / "workspaces.toml").read_text(encoding="utf-8")
    assert text.startswith("# brainkit workspace registry")
    with pytest.raises(ConfigError, match="invalid workspace name"):
        wsp.register("Bad Name", tmp_path)


def test_registry_ignores_garbage(config_dir: Path) -> None:
    (config_dir / "workspaces.toml").write_text(
        'workspaces = "nope"\n', encoding="utf-8"
    )
    assert wsp.load_registry() == {}
    (config_dir / "workspaces.toml").write_text(
        '[workspaces]\nok = "/tmp/ok"\nempty = ""\nnumber = 3\n', encoding="utf-8"
    )
    assert wsp.load_registry() == {"ok": Path("/tmp/ok")}


def test_init_creates_a_complete_workspace(config_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "Acme Project"
    ws, done = wsp.init(root, name="acme")
    assert ws.name == "acme"
    assert ws.root == root.resolve()
    assert (root / "brainkit.toml").is_file()
    assert (root / "RULES.md").read_text(encoding="utf-8").count("**acme**") == 1
    assert (ws.bundle / "index.md").is_file()
    assert ws.raw.is_dir()
    assert (ws.local / ".gitignore").read_text(encoding="utf-8") == "*\n"
    ignore = (root / ".gitignore").read_text(encoding="utf-8")
    for name in (
        "/raw/",
        "/inbox/",
        "/sessions/",
        "/state/",
        "/dreams/",
        "/.brainkit/",
        "/brain/notes/records/",
    ):
        assert name in ignore
    assert wsp.load_registry() == {"acme": root.resolve()}
    assert ws.is_writer
    assert ws.writer == "testbox"
    assert ws.problems() == []
    assert "wrote brainkit.toml" in done
    assert "created an empty bundle at brain/" in done
    profile = tomllib.loads((root / "brainkit.toml").read_text(encoding="utf-8"))
    assert profile["workspace"] == {"name": "acme", "bundle": "brain"}
    assert profile["sync"] == {"writer": "testbox", "peer": ""}
    assert profile["git"]["mode"] == "off"


def test_init_is_idempotent_and_never_rewrites_the_profile(
    config_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "ws"
    wsp.init(root, name="ws")
    profile = root / "brainkit.toml"
    profile.write_text(
        profile.read_text(encoding="utf-8") + "\n# my comment\n", encoding="utf-8"
    )
    (root / "RULES.md").write_text("mine\n", encoding="utf-8")
    ws, done = wsp.init(root, name="ignored-the-second-time")
    assert done == []
    assert ws.name == "ws"
    assert profile.read_text(encoding="utf-8").endswith("# my comment\n")
    assert (root / "RULES.md").read_text(encoding="utf-8") == "mine\n"


def test_init_adopts_an_existing_bundle_untouched(
    config_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "ws"
    note = root / "brain" / "notes" / "imported" / "a.md"
    note.parent.mkdir(parents=True)
    note.write_text('---\ntitle: "A"\ntype: "note"\n---\n\nBody.\n', encoding="utf-8")
    before = note.read_bytes()
    ws, done = wsp.init(root)
    assert "indexed the existing bundle at brain/" in done
    assert note.read_bytes() == before
    assert ws.name == "ws"  # from the folder name


def test_init_applies_machine_defaults_once(config_dir: Path, tmp_path: Path) -> None:
    _machine(
        config_dir,
        '[machine]\nname = "laptop"\n'
        '[defaults.sync]\nwriter = "mini"\npeer = "mini.ts.net:brains/{name}"\n'
        '[defaults.git]\nmode = "local"\n'
        '[defaults.sources.chat]\nkind = "slack"\ntags = ["{name}", 3]\n',
    )
    ws, _ = wsp.init(tmp_path / "acme", overrides={"git": {"remote": "backup"}})
    profile = tomllib.loads((ws.root / "brainkit.toml").read_text(encoding="utf-8"))
    assert profile["sync"] == {"writer": "mini", "peer": "mini.ts.net:brains/acme"}
    assert profile["git"]["mode"] == "local"
    assert profile["git"]["remote"] == "backup"
    assert profile["sources"]["chat"] == {"kind": "slack", "tags": ["acme", 3]}
    assert ws.machine == "testbox"
    assert not ws.is_writer
    assert ws.peer == "mini.ts.net:brains/acme"


def test_init_rejects_a_bad_name_and_a_bad_profile(
    config_dir: Path, tmp_path: Path
) -> None:
    with pytest.raises(ConfigError, match="invalid workspace name"):
        wsp.init(tmp_path / "x", name="Not OK")
    assert not (tmp_path / "x").exists()
    with pytest.raises(ConfigError, match=r"\[git\] mode"):
        wsp.init(tmp_path / "y", overrides={"git": {"mode": "sometimes"}})


def test_layers_local_over_profile_over_machine_over_builtin(
    config_dir: Path, tmp_path: Path
) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    # Set after init: defaults present at init are written INTO the profile.
    _machine(
        config_dir,
        '[agent]\ncommand = ["codex", "exec"]\n'
        "[defaults.research]\nmax_runs = 5\ndays = 30\n",
    )
    profile = ws.root / "brainkit.toml"
    profile.write_text(
        profile.read_text(encoding="utf-8") + "\n[research]\ndays = 14\n",
        encoding="utf-8",
    )
    (ws.local / "local.toml").write_text(
        '[research]\nmode = "deep"\n[repos.api]\npath = "~/git/api"\n'
        '[repos.docs]\nurl = "x"\n',
        encoding="utf-8",
    )
    ws = wsp.load(ws.root)
    assert ws.text("research", "mode") == "deep"  # local
    assert ws.number("research", "days") == 14  # profile over machine
    assert ws.number("research", "max_runs") == 5  # machine defaults
    assert ws.number("research", "timeout_minutes") == 90  # built-in
    assert ws.strings("agent", "command") == ["codex", "exec"]  # machine fact
    assert wsp.origin(ws, "research", "mode") == "local"
    assert wsp.origin(ws, "research", "days") == "profile"
    assert wsp.origin(ws, "research", "max_runs") == "machine"
    assert wsp.origin(ws, "research", "timeout_minutes") == "built-in"
    assert wsp.origin(ws, "research", "no_such_key") == "unset"
    assert ws.repos() == {"api": Path("~/git/api").expanduser()}


def test_typed_accessors_tolerate_wrong_types(config_dir: Path, tmp_path: Path) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    (ws.local / "local.toml").write_text(
        'sync = "not a table"\n[research]\ndays = true\nmode = 3\n'
        '[agent]\ncommand = "claude"\n[sessions]\ncapture = "yes"\n',
        encoding="utf-8",
    )
    ws = wsp.load(ws.root)
    # Who writes is the shared profile's to say: a machine's own file cannot
    # change it, not even by being wrong.
    assert ws.table("sync") == {"writer": "testbox", "term": 0, "handover": ""}
    assert ws.table("nope", "deeper") == {}
    assert ws.text("sync", "peer") == ""
    assert ws.number("research", "days") == 0
    assert ws.text("research", "mode") == ""
    assert ws.strings("agent", "command") == []
    assert ws.flag("sessions", "capture") is False
    assert ws.writer == "testbox"


def test_paths_hang_off_the_root_and_the_machine(
    config_dir: Path, tmp_path: Path
) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    root = ws.root
    assert ws.bundle == root / "brain"
    assert ws.sessions == root / "sessions"
    assert ws.inbox == root / "inbox" / "testbox"
    assert ws.dreams == root / "dreams"
    assert ws.state == root / "state" / "testbox"
    assert ws.local == root / ".brainkit"


def test_problems_name_every_bad_setting(config_dir: Path, tmp_path: Path) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    (ws.local / "local.toml").write_text(
        '[workspace]\nbundle = "../elsewhere"\n'
        '[git]\nmode = "push"\nauto_commit = "always"\n'
        "[agent]\ncommand = []\n"
        '[jobs]\nbroken = "x"\n'
        '[jobs.both]\nrun = "sync"\nevery = "5m"\nat = "10:00"\n'
        '[jobs.neither]\nrun = "sync"\n'
        '[jobs.badkind]\nrun = "teleport"\nevery = "5m"\n'
        '[jobs.badevery]\nrun = "sync"\nevery = "soon"\n'
        '[jobs.badat]\nrun = "sync"\nat = "25:00"\n'
        '[sources.nokind]\nscope = "x"\n'
        '[sources.fine]\nkind = "slack"\n',
        encoding="utf-8",
    )
    problems = "\n".join(wsp.load(ws.root).problems())
    for expected in (
        "[git] mode = 'push'",
        "[git] auto_commit",
        "[agent] command",
        "[workspace] bundle = '../elsewhere'",
        "[jobs.broken]: expected a table",
        "[jobs.both]: set exactly one",
        "[jobs.neither]: set exactly one",
        "[jobs.badkind] run = 'teleport'",
        "[jobs.badevery]: bad interval",
        "[jobs.badat]: bad time of day",
        "[sources.nokind]: needs kind",
    ):
        assert expected in problems
    assert "sources.fine" not in problems


def test_find_root_and_resolve_ref(config_dir: Path, tmp_path: Path) -> None:
    ws, _ = wsp.init(tmp_path / "ws", name="acme")
    deep = ws.bundle / "notes" / "sources"
    deep.mkdir(parents=True)
    assert wsp.find_root(deep) == ws.root
    assert wsp.find_root(tmp_path) is None
    assert wsp.resolve_ref("acme") == ws.root
    assert wsp.resolve_ref(str(ws.root)) == ws.root
    with pytest.raises(ConfigError, match="unknown workspace 'nope'"):
        wsp.resolve_ref("nope")
    with pytest.raises(ConfigError, match="is not a workspace"):
        wsp.resolve_ref(str(tmp_path / "elsewhere"))
    with pytest.raises(ConfigError, match="empty workspace reference"):
        wsp.resolve_ref("  ")
    with pytest.raises(ConfigError, match="is not a workspace"):
        wsp.load(tmp_path)


def test_resolve_ref_reports_an_empty_registry(config_dir: Path) -> None:
    with pytest.raises(ConfigError, match="none registered"):
        wsp.resolve_ref("anything")


def test_discover_order(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, _ = wsp.init(tmp_path / "one")
    two, _ = wsp.init(tmp_path / "two")
    monkeypatch.chdir(one.bundle)
    found = wsp.discover()
    assert found is not None and found.root == one.root
    monkeypatch.setenv("BRAINKIT_WORKSPACE", "two")
    found = wsp.discover()
    assert found is not None and found.root == two.root
    found = wsp.discover("one")  # the flag beats the environment
    assert found is not None and found.root == one.root
    monkeypatch.delenv("BRAINKIT_WORKSPACE")
    assert wsp.discover(start=tmp_path) is None


def test_for_bundle_finds_only_the_owning_workspace(
    config_dir: Path, tmp_path: Path
) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    owner = wsp.for_bundle(ws.bundle)
    assert owner is not None and owner.root == ws.root
    other = ws.root / "other-brain"
    other.mkdir()
    assert wsp.for_bundle(other) is None  # inside the workspace, not its bundle
    assert wsp.for_bundle(tmp_path / "missing") is None
    bare = tmp_path / "bare"
    bare.mkdir()
    assert wsp.for_bundle(bare) is None


def test_write_ignore_creates_appends_and_refreshes(tmp_path: Path) -> None:
    assert wsp.write_ignore(tmp_path) is True
    path = tmp_path / ".gitignore"
    assert path.read_text(encoding="utf-8") == wsp.ignore_block()
    assert wsp.write_ignore(tmp_path) is False  # already current
    path.write_text("node_modules", encoding="utf-8")  # no trailing newline
    assert wsp.write_ignore(tmp_path) is True
    assert path.read_text(encoding="utf-8") == "node_modules\n" + wsp.ignore_block()
    stale = path.read_text(encoding="utf-8").replace("/raw/\n", "")
    path.write_text(stale + "after\n", encoding="utf-8")
    assert wsp.write_ignore(tmp_path) is True
    text = path.read_text(encoding="utf-8")
    assert text == "node_modules\n" + wsp.ignore_block() + "after\n"


def test_machine_id_is_created_once_and_survives(config_dir: Path) -> None:
    first = wsp.machine_id()
    assert len(first) == 32
    assert wsp.machine_id() == first
    (config_dir / "machine-id").write_text("not an id\n", encoding="utf-8")
    second = wsp.machine_id()
    assert second != first and len(second) == 32


def test_a_higher_layer_replaces_a_jobs_schedule(
    config_dir: Path, tmp_path: Path
) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    profile = ws.root / "brainkit.toml"
    profile.write_text(
        profile.read_text(encoding="utf-8")
        + '\n[jobs.pull]\nevery = "6h"\nenabled = true\n'
        + '[jobs.sync]\nat = "07:30"\n'
        + '[jobs.custom]\nrun = "sync"\nevery = "1h"\nat = "09:00"\n',
        encoding="utf-8",
    )
    (ws.local / "local.toml").write_text(
        '[jobs.pull]\non = "laptop"\n[jobs.research]\nenabled = true\njobs = 1\n',
        encoding="utf-8",
    )
    ws = wsp.load(ws.root)
    assert ws.table("jobs", "pull") == {
        "run": "pull",
        "every": "6h",
        "on": "laptop",
        "enabled": True,
    }
    assert ws.table("jobs", "sync") == {"run": "sync", "at": "07:30", "on": "all"}
    assert ws.table("jobs", "research")["at"] == "05:00"  # no layer rescheduled it
    # A layer that names both is the owner's mistake, and is reported as one.
    assert any("[jobs.custom]: set exactly one" in p for p in ws.problems())
    assert wsp.BUILTINS["jobs"]["pull"] == {  # type: ignore[index]
        "run": "pull",
        "at": "18:00",
        "on": "writer",
        "enabled": False,
    }


def test_schedules_survive_a_jobs_table_that_is_not_one(
    config_dir: Path, tmp_path: Path
) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    (ws.local / "local.toml").write_text('jobs = "nonsense"\n', encoding="utf-8")
    assert wsp.load(ws.root).table("jobs") == {}
    (ws.local / "local.toml").write_text('[jobs]\nsync = "x"\n', encoding="utf-8")
    assert "[jobs.sync]: expected a table" in wsp.load(ws.root).problems()


def test_the_bundle_cannot_take_a_reserved_folder(
    config_dir: Path, tmp_path: Path
) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    (ws.local / "local.toml").write_text(
        '[workspace]\nbundle = "inbox"\n', encoding="utf-8"
    )
    problems = wsp.load(ws.root).problems()
    assert any("that folder has another job" in p for p in problems)


def test_init_on_a_mirror_leaves_the_bundle_to_sync(
    config_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "ws"
    _, done = wsp.init(root, overrides={"sync": {"writer": "hub"}})
    assert any("run `brainkit sync` to fetch the brain" in line for line in done)
    assert not (root / "brain").exists()
    (root / "brain").mkdir()  # it has arrived
    _, done = wsp.init(root)
    assert done == []


def test_problems_in_targets_research_and_the_round(tmp_path: Path) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    (ws.local / "local.toml").write_text(
        '[refresh]\nmode = "yolo"\nsteps = ["pull", "teleport"]\n'
        '[research]\nmode = "warp"\nevery = "often"\n'
        '[targets]\nflat = "x"\n'
        '[targets.Bad_Name]\nkind = "docs"\npath = "out"\naudience = "public"\n'
        '[targets.nokind]\npath = "out"\naudience = "public"\n'
        '[targets.norepo]\nkind = "docs"\nrepo = "missing"\naudience = "public"\n'
        '[targets.nowhere]\nkind = "docs"\naudience = "public"\n'
        '[targets.noaudience]\nkind = "docs"\npath = "out"\n'
        '[targets.badupdate]\nkind = "docs"\npath = "out"\naudience = "public"\n'
        'update = "always"\npr = "maybe"\n',
        encoding="utf-8",
    )
    problems = "\n".join(wsp.load(ws.root).problems())
    for expected in (
        '[refresh] mode: expected "plan" or "apply"',
        "[refresh] steps: expected a list from pull, links, normalize",
        "[research] mode = 'warp': [research.modes.warp] needs args",
        "[research] every: bad interval 'often'",
        "[targets.flat]: expected a table",
        "[targets.Bad_Name]: name it with lowercase letters",
        "[targets.nokind]: needs kind",
        "[targets.norepo]: repo = 'missing' is not one of [repos.*]",
        "[targets.nowhere]: needs repo",
        "[targets.noaudience]: needs audience = one of public, client",
        '[targets.badupdate]: update must be "plan" or "apply"',
        '[targets.badupdate]: pr must be true, false or "draft"',
    ):
        assert expected in problems, expected

    (ws.local / "local.toml").write_text(
        '[repos.api]\npath = "/src/api"\n'
        '[targets.docs]\nkind = "docs"\nrepo = "api"\naudience = "client"\n'
        'update = "apply"\npr = "draft"\n',
        encoding="utf-8",
    )
    assert wsp.load(ws.root).problems() == []


def test_a_profile_from_before_the_jobs_were_retired_still_loads(
    config_dir: Path, tmp_path: Path
) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    profile = ws.root / "brainkit.toml"
    profile.write_text(
        profile.read_text(encoding="utf-8")
        + '\n[compile]\nreview = "auto"\nmax_changes = 30\n'
        + '[dream]\nreview = "manual"\nmin_hours = 12\n'
        + "[sessions]\ncompile = true\n"
        + '[refresh]\nsteps = ["pull", "normalize", "compile", "research", "update"]\n'
        + "[jobs.compile]\nenabled = true\n"
        + '[jobs.dream]\nenabled = true\nat = "02:00"\n'
        + '[jobs.nightly]\nrun = "dream"\nevery = "1h"\n',
        encoding="utf-8",
    )
    assert wsp.load(ws.root).problems() == []
    assert wsp.init(ws.root)[1] == []  # init refuses a profile with problems


def test_problems_in_links(tmp_path: Path) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    (ws.local / "local.toml").write_text(
        '[sources.chat]\nkind = "slack"\n'
        '[links.Bad_Name]\npath = "x"\n'
        '[links.research]\npath = "x"\n'
        '[links.chat]\npath = "x"\n'
        '[links.both]\npath = "x"\nurl = "git@h:o/r.git"\n'
        '[links.norepo]\nrepo = "missing"\n'
        '[links.odd]\npath = "x"\nsensitivity = "secret"\ninclude = "*.md"\n'
        "exclude = [1]\nhistory = -1\n"
        '[links.fine]\nurl = "git@h:o/r.git"\nhistory = 10\n',
        encoding="utf-8",
    )
    problems = "\n".join(wsp.load(ws.root).problems())
    for expected in (
        "[links.Bad_Name]: name it with lowercase letters",
        "[links.research]: name it with lowercase letters",
        "[links.chat]: a source has the same name",
        "[links.both]: give one of path, url and repo, not path and url",
        "[links.norepo]: repo = 'missing' is not one of [repos.*]",
        "[links.odd]: sensitivity must be one of public, client",
        "[links.odd]: include must be a list of path patterns",
        "[links.odd]: exclude must be a list of path patterns",
        "[links.odd]: history must be a number of commits",
    ):
        assert expected in problems, expected
    assert "[links.fine]" not in problems
