from pathlib import Path

import pytest

from framework.host.playbook.revisions import RevisionRegistry


def test_revision_lifecycle(tmp_path: Path) -> None:
    path = tmp_path / "revisions.db"
    registry = RevisionRegistry(path)
    base = registry.register("a", "old")
    assert registry.register("a", "old") == base
    registry.bootstrap("a", base, approved=True)
    pinned = registry.pin("a")
    candidate = registry.register("a", "new", parent=base)
    assert registry.evaluate(
        candidate, base, case_ids=["case"], baseline_quality=.7,
        candidate_quality=.8, baseline_cost=2, candidate_cost=1,
    )
    registry.promote("a", candidate, expected=base, approved=True)
    assert RevisionRegistry(path).pin("a") == (candidate, "new")
    assert pinned == (base, "old")
    registry.promote("a", base, expected=candidate, approved=True, rollback=True)
    assert registry.pin("a") == pinned


def test_rejected_and_stale_candidates(tmp_path: Path) -> None:
    registry = RevisionRegistry(tmp_path / "revisions.db")
    base = registry.register("a", "old")
    registry.bootstrap("a", base, approved=True)
    bad = registry.register("a", "bad", parent=base)
    assert not registry.evaluate(
        bad, base, case_ids=["case"], baseline_quality=.8,
        candidate_quality=.7, baseline_cost=1, candidate_cost=1,
    )
    with pytest.raises(ValueError, match="not eligible"):
        registry.promote("a", bad, expected=base, approved=True)
    with pytest.raises(ValueError, match="changed"):
        registry.promote("a", bad, expected="stale", approved=True)
    with pytest.raises(ValueError, match="approval"):
        registry.promote("a", bad, expected=base, approved=False)
    with pytest.raises(ValueError, match="same playbook"):
        registry.register("other", "script", parent=base)
    assert registry.pin("a") == (base, "old")
