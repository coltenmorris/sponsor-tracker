"""Keeps the updates on time (.github/workflows/clock.yml).

GitHub's own schedule skips most runs. The clock restarts itself instead: each round waits in the "timer" environment (waiting
there uses no computer time), starts whatever is due, then starts the next round. `ready` runs before the wait and `do_round`
after it. Without a real wait a round would start the next one at once, over and over, so then it stops.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from .gate import should_run

LEAST_WAIT = 5  # minutes


def github(path: str, **fields):
    """Ask GitHub's API; with fields, start a workflow (`ref` and its inputs)."""
    ref = fields.pop("ref", None)
    req = Request(f"https://api.github.com/{path}", method="POST" if ref else "GET", data=json.dumps({"ref": ref, "inputs": fields}).encode() if ref else None,
                  headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    with urlopen(req, timeout=30) as answer:
        return json.loads(answer.read() or b"{}")


def when(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((text or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _unfinished(api, repo: str) -> list[dict]:
    return [r for r in api(f"repos/{repo}/actions/runs?per_page=50").get("workflow_runs") or [] if r.get("status") != "completed"]


def _is(run: dict, workflow: str) -> bool:
    return str(run.get("path") or "").split("@")[0].endswith("/" + workflow)


def ready(api, repo: str, me: int, previous: int | None = None) -> tuple[bool, str]:
    """Whether this round may wait and go on. `previous`: the round that started this one (it is just finishing)."""
    if api(f"repos/{repo}").get("private") is not False:
        return False, "This repository is private, where every run uses up paid minutes. The clock stays off."
    try:
        rules = api(f"repos/{repo}/environments/timer").get("protection_rules") or []
    except Exception:  # noqa: BLE001 - not created yet
        rules = []
    wait = max([int(r.get("wait_timer") or 0) for r in rules if r.get("type") == "wait_timer"], default=0)
    if wait < LEAST_WAIT:
        return False, ("The clock is not set up yet: Settings > Environments > New environment, name it timer, tick Wait timer, "
                       "enter 15, Save protection rules. Then run this again.")
    if any(_is(r, "clock.yml") and r["id"] < me and r["id"] != previous for r in _unfinished(api, repo)):
        return False, "The clock is already running."
    return True, f"Next round in {wait} minutes."


def _start(api, repo: str, workflow: str, tries: int = 1, pause: float = 20, **fields) -> None:
    for left in range(tries - 1, -1, -1):
        try:
            api(f"repos/{repo}/actions/workflows/{workflow}/dispatches", **fields)
            print(f"Started {workflow}.")
            return
        except Exception as e:  # noqa: BLE001
            print(f"Could not start {workflow}: {e}", file=sys.stderr)
            if not left:
                raise
            time.sleep(pause)


def _daily_sync_due(api, repo: str, now: datetime, last_sync: datetime | None) -> bool:
    failed = api(f"repos/{repo}/actions/workflows/sync.yml/runs?status=failure&per_page=1").get("workflow_runs") or [{}]
    return should_run(now, last_sync, when(failed[0].get("run_started_at")))[0]


def do_round(api, repo: str, branch: str, me: int, started: datetime, now: datetime, last_sync: datetime | None, pause: float = 20) -> None:
    if now - started < timedelta(minutes=LEAST_WAIT):
        print("::warning::The timer did not wait, so the clock stops here. Check the timer environment's wait time.")
        return
    try:
        if any(_is(r, "sync.yml") or _is(r, "rebuild.yml") for r in _unfinished(api, repo)):
            print("A sync or rebuild is running; nothing else to start.")
        elif _daily_sync_due(api, repo, now, last_sync):
            _start(api, repo, "sync.yml", ref=branch, only_if_due="true")  # it checks once more, and rebuilds the pages too
        else:
            _start(api, repo, "rebuild.yml", ref=branch, only_if_changed="true")
    except Exception as e:  # noqa: BLE001 - the next round tries again
        print(f"Skipped this time: {e}", file=sys.stderr)
    _start(api, repo, "clock.yml", tries=4, pause=pause, ref=branch, previous=str(me))


def main(what: str) -> None:
    repo, me = os.environ["GITHUB_REPOSITORY"], int(os.environ["GITHUB_RUN_ID"])
    if what == "ready":
        go, why = ready(github, repo, me, int(os.environ.get("PREVIOUS") or 0) or None)
        print(f"go={'yes' if go else 'no'}")
        print(("" if go or "already" in why else "::notice::") + why, file=sys.stderr)
        return
    started = when(github(f"repos/{repo}/actions/runs/{me}").get("run_started_at"))
    last = Path("vault/last_run.txt")
    do_round(github, repo, os.environ["GITHUB_REF_NAME"], me, started, datetime.now(timezone.utc), when(last.read_text()) if last.exists() else None)


if __name__ == "__main__":
    main(sys.argv[1])
