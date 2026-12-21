"""Whether a scheduled run should sync now. Prints run=yes or run=no for GitHub Actions.

GitHub often starts scheduled runs hours late, so the workflow has many start times. The first one
to arrive at or after noon New York time (9 AM Pacific) does the day's sync; the rest skip.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def should_run(now: datetime, last: datetime | None) -> tuple[bool, str]:
    if last is None:
        return True, "No sync recorded yet."
    local = now.astimezone(NY)
    opens = local.replace(hour=11, minute=55, second=0, microsecond=0)
    if local >= opens:
        if last >= opens:
            return False, "Today's sync already ran; skipping."
        return True, "First run since noon New York time; syncing."
    if now - last > timedelta(hours=26):
        return True, "The last daily sync was missed; syncing now."
    return False, "Not noon in New York yet; skipping."


def main() -> None:
    p = Path("vault/last_run.txt")
    try:
        last = datetime.fromisoformat(p.read_text().strip())
    except (OSError, ValueError):
        last = None
    run, why = should_run(datetime.now(timezone.utc), last)
    print(f"run={'yes' if run else 'no'}")
    import sys

    print(why, file=sys.stderr)


if __name__ == "__main__":
    main()
