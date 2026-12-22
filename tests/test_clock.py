"""The clock (clock.yml): GitHub's schedule skips most runs, so each round starts what is due and then the next round."""
from datetime import datetime, timedelta, timezone

import pytest

from tracker import clock

NOW = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)  # 1 PM in New York


class GitHub:
    """Stands in for GitHub: answers what the clock asks and remembers what it starts."""

    def __init__(self, wait=15, private=False, runs=(), last_failed=None, broken=0):
        self.wait, self.private, self.runs, self.last_failed, self.broken = wait, private, list(runs), last_failed, broken
        self.started = []

    def __call__(self, path, **fields):
        if path.endswith("/dispatches"):
            if self.broken:
                self.broken -= 1
                raise RuntimeError("GitHub is having a moment")
            self.started.append((path.split("/")[-2], fields))
            return {}
        if "/environments/" in path:
            if self.wait is None:
                raise RuntimeError("HTTP 404")
            return {"name": "timer", "protection_rules": [{"type": "wait_timer", "wait_timer": self.wait}] if self.wait else []}
        if "status=failure" in path:
            return {"workflow_runs": [{"run_started_at": self.last_failed}] if self.last_failed else []}
        if "/actions/runs" in path:
            return {"workflow_runs": self.runs}
        return {"private": self.private}


def run(id, name="clock.yml", status="waiting", ago=16):
    return {"id": id, "path": f".github/workflows/{name}", "status": status, "run_started_at": (NOW - timedelta(minutes=ago)).isoformat().replace("+00:00", "Z")}


def ready(github, me=50, previous=None):
    return clock.ready(github, "me/tracker", me, previous)[0]


def test_a_round_starts_when_the_timer_is_set_up():
    assert ready(GitHub(runs=[run(50, status="in_progress")]))


@pytest.mark.parametrize("github", [GitHub(wait=None), GitHub(wait=0), GitHub(wait=1)])
def test_without_a_real_wait_it_never_starts(github):
    """Otherwise each round would start the next one at once, all day."""
    assert not ready(github)


def test_it_never_runs_in_a_private_repository():
    assert not ready(GitHub(private=True))  # there every run uses up paid minutes


def test_there_is_only_one_clock():
    assert not ready(GitHub(runs=[run(50, status="in_progress"), run(49)]))  # one is already waiting
    assert ready(GitHub(runs=[run(50, status="in_progress"), run(49, status="completed")]))
    assert ready(GitHub(runs=[run(50, status="in_progress"), run(49, status="in_progress")]), previous=49)  # the round that started this one
    assert ready(GitHub(runs=[run(50, status="in_progress"), run(51)]))  # of two that start together, the older one goes on
    assert ready(GitHub(runs=[run(50, status="in_progress"), run(49, name="sync.yml", status="in_progress")]))


def do_round(github, last_sync, ago=16, monkeypatch=None):
    clock.do_round(github, "me/tracker", "main", 50, NOW - timedelta(minutes=ago), NOW, last_sync, pause=0)
    return github.started


SYNCED, DUE = NOW - timedelta(minutes=30), NOW - timedelta(hours=20)
NEXT = ("clock.yml", {"ref": "main", "previous": "50"})
CHECK = ("rebuild.yml", {"ref": "main", "only_if_changed": "true"})
SYNC = ("sync.yml", {"ref": "main", "only_if_due": "true"})


def test_each_round_looks_for_saved_changes_and_starts_the_next_round():
    assert do_round(GitHub(), SYNCED) == [CHECK, NEXT]


def test_the_daily_sync_starts_when_it_is_due():
    assert do_round(GitHub(), DUE) == [SYNC, NEXT]


def test_after_a_failed_sync_it_waits_three_hours():
    assert do_round(GitHub(last_failed="2026-12-22T17:10:00Z"), DUE) == [CHECK, NEXT]
    assert do_round(GitHub(last_failed="2026-12-22T14:10:00Z"), DUE) == [SYNC, NEXT]


@pytest.mark.parametrize("busy", ["sync.yml", "rebuild.yml"])
def test_nothing_is_started_twice(busy):
    assert do_round(GitHub(runs=[run(48, name=busy, status="in_progress")]), DUE) == [NEXT]


def test_a_round_that_did_not_wait_starts_nothing():
    assert do_round(GitHub(), DUE, ago=1) == []


def test_a_hiccup_does_not_stop_the_clock():
    assert do_round(GitHub(broken=1), SYNCED) == [NEXT]  # the check failed, the next round still starts
    assert do_round(GitHub(broken=3), SYNCED) == [NEXT]  # tried again
    with pytest.raises(RuntimeError):
        do_round(GitHub(broken=9), SYNCED)
