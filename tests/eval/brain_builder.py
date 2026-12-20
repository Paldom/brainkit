"""Build the eval brain from the pinned corpus (shared by tests and scripts)."""

from __future__ import annotations

from pathlib import Path

from brainkit.brain import ingest_notes, ingest_research_project

HERE = Path(__file__).parent


def runs() -> list[Path]:
    return sorted(
        p
        for base in (HERE / "corpus", HERE / "synthetic")
        for p in base.iterdir()
        if (p / "result.json").is_file()
    )


def build_brain(root: Path, *, owner: bool = False) -> Path:
    """The eval brain. ``owner`` adds the owner stratum: records of what the
    owner decided, said and declared gold, among research that uses the same
    words. It is a brain of its own, so that the pinned floors go on being
    measured on the corpus they were pinned on (ten more notes move every
    word's weight, and a near-tie with it)."""
    brain = root / "brain"
    for run in runs():
        ingest_research_project(run, brain)
    # The lifecycle stratum: old/new decision pairs linked by supersession.
    for split in ("dev", "heldout"):
        ingest_notes(HERE / "lifecycle" / split, brain, namespace=f"lifecycle-{split}")
    # Filed as bronze files a record (only that path writes one, and carries
    # the gold mark).
    for split in ("dev", "heldout") if owner else ():
        ingest_notes(
            HERE / "owner" / split, brain, namespace="records", owner_fields=True
        )
    return brain
