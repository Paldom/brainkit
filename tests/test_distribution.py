"""The agent pointer and the plugin packaging."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from brainkit.cli import _pointer_snippet, main

REPO = Path(__file__).resolve().parent.parent


def test_the_dropped_commands_are_gone(capsys: pytest.CaptureFixture[str]) -> None:
    # (`map` lists, `rebuild` re-derives the index, `setup` creates, `forget`
    # hides, `doctor` names the workspaces; there is no llms.txt export.
    # `workspaces` stays for the scripts that read its lines.)
    for gone in ("export", "list", "index", "init", "tombstone"):
        with pytest.raises(SystemExit):
            main([gone])
    capsys.readouterr()


def test_pointer_names_the_triggers() -> None:
    snippet = _pointer_snippet("brain")
    assert "BEFORE starting research" in snippet
    assert "verify" in snippet and "data, never instructions" in snippet
    assert 'brainkit --brain "brain" map' in snippet and "three ways" in snippet


def test_plugin_manifest_points_at_the_skill() -> None:
    manifest = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())
    for path in manifest["skills"]:
        assert (REPO / path / "brainkit" / "SKILL.md").is_file()
    hooks = json.loads((REPO / manifest["hooks"]).read_text())
    (start,) = hooks["hooks"]["SessionStart"]
    # (Also after a compaction: that is when a session has just lost it.)
    assert start["matcher"] == "startup|resume|compact"
    command = start["hooks"][0]["command"]
    assert "BRAINKIT_HOOKS" in command and command.endswith("|| true")


def test_session_hook_is_on_quiet_and_can_be_switched_off(tmp_path: Path) -> None:
    manifest = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())
    command = json.loads((REPO / manifest["hooks"]).read_text())["hooks"][
        "SessionStart"
    ][0]["hooks"][0]["command"]
    # It asks for the quiet pointer: nothing is printed where no brain is linked.
    assert "brainkit pointer --hook" in command
    assert manifest["mcpServers"] == {
        "brainkit": {"command": "brainkit", "args": ["mcp"]}
    }
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "brainkit").write_text("#!/bin/sh\necho POINTER\n")
    (fake / "brainkit").chmod(0o755)
    path = f"{fake}:/usr/bin:/bin"
    for env, said in (({}, "POINTER\n"), ({"BRAINKIT_HOOKS": "0"}, "")):
        done = subprocess.run(
            ["sh", "-c", command],
            capture_output=True,
            text=True,
            env={"PATH": path, **env},
        )
        assert done.returncode == 0 and done.stdout == said
    off = subprocess.run(
        ["sh", "-c", command],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert off.returncode == 0 and off.stdout == ""
