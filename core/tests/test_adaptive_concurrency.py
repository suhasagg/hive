import pytest

from framework.host.playbook.adaptive_concurrency import AdaptiveAdmission, Policy, Window


def test_throttle_and_recovery() -> None:
    controller = AdaptiveAdmission(Policy())
    healthy = Window(10, 0, 0, 100, 5)
    assert controller.observe(healthy, now=0).limit == 5
    throttled = Window(10, 1, 1, 100, 5, retry_after=40)
    assert controller.observe(throttled, now=1).limit == 2
    assert not controller.can_admit(active=0, now=40)
    assert controller.observe(healthy, now=20).limit == 2
    assert controller.observe(healthy, now=42).limit == 3
    assert controller.can_admit(active=2, now=42)
    assert not controller.can_admit(active=3, now=42)


def test_bounds_and_isolation() -> None:
    policy = Policy(maximum=4)
    first = AdaptiveAdmission(policy)
    second = AdaptiveAdmission(policy)
    bad = Window(10, 0, 0, 6000, 10)
    for now in (0, 10, 20):
        first.observe(bad, now=now)
    assert first.limit == 1
    assert second.limit == 4
    healthy = Window(10, 0, 0, 100, 10)
    for now in (0, 10, 20):
        assert second.observe(healthy, now=now).limit == 4


def test_empty_window_and_validation() -> None:
    controller = AdaptiveAdmission(Policy())
    empty = Window(0, 0, 0, 0, 10)
    assert controller.observe(empty, now=10).limit == 4
    with pytest.raises(ValueError, match="monotonic"):
        controller.observe(empty, now=9)
    with pytest.raises(ValueError):
        Policy(initial=0)
    with pytest.raises(ValueError):
        Window(2, 3, 0, 1, 0)
    with pytest.raises(ValueError):
        Window(2, 0, 0, float("nan"), 0)
