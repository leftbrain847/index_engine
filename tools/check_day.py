"""Is a sprint day actually where the refresh will find it? Run before calling a sprint day done.

    python tools/check_day.py OWNER/REPO [--date YYYY-MM-DD] [--project NAME] [--public] [--url URL]

Clones the repo's default branch (bare, depth 1) and runs the refresh's own discovery (sprint.discover) on it, so it
answers the same question the nightly refresh asks. A snapshot that is only on a branch or in an open PR is NOT found:
the refresh reads the default branch only. Exit 0 if the day is there (and opted in, with --public); exit 1 otherwise,
with the reason and the time left before the day locks at midnight in J's time zone.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sprint import discover  # noqa: E402

TZ = "America/New_York"   # the sprint day's clock: a day locks at midnight here


def today(tz: str = TZ, now: datetime | None = None) -> str:
    return (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz)).date().isoformat()


def time_left(tz: str = TZ, now: datetime | None = None) -> timedelta:
    n = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz))
    midnight = datetime.combine(n.date() + timedelta(days=1), datetime.min.time(), ZoneInfo(tz))
    return midnight - n


def check(scan: Path, repo: str, day: str, project: str | None = None, public: bool = False) -> tuple[bool, str]:
    """Pure over a scan folder holding <repo>.git: (ok, message)."""
    found = [e for e in discover(scan, {}) if e["repo"] == repo and e["date"] == day]
    if project:
        found = [e for e in found if e["project"] == project]
    if not found:
        return False, (f"NOT FOUND: no snapshots/{day} - {project or '<Project>'}.html on {repo}'s default branch. "
                       "The refresh reads only the default branch: merge the PR that carries the snapshot.")
    e = found[0]
    if public and not e["public"]:
        return False, f"FOUND but PRIVATE: {e['file']} has no sprint-public opt-in, so it will not show in daily builds."
    live = e.get("latest_file") or "none"
    return True, f"OK: {e['file']} is on the default branch (public: {e['public']}, living version: {live})."


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("repo", help="OWNER/REPO")
    ap.add_argument("--date", help="YYYY-MM-DD (default: today in America/New_York)")
    ap.add_argument("--project", help="project name as in the snapshot file name")
    ap.add_argument("--public", action="store_true", help="also require the sprint-public opt-in")
    ap.add_argument("--url", help="clone this instead of https://github.com/OWNER/REPO (tests)")
    a = ap.parse_args(argv)
    day = a.date or today()
    name = a.repo.split("/")[-1]
    with tempfile.TemporaryDirectory() as tmp:
        scan = Path(tmp)
        url = a.url or f"https://github.com/{a.repo}"
        r = subprocess.run(["git", "clone", "-q", "--bare", "--depth", "1", url, str(scan / f"{name}.git")], capture_output=True, text=True)
        if r.returncode:
            print(f"could not clone {a.repo}: {r.stderr.strip()}")
            return 1
        ok, msg = check(scan, name, day, a.project, a.public)
    print(msg)
    if not ok and day == today():
        left = time_left()
        print(f"Day {day} locks at midnight {TZ}: {int(left.total_seconds() // 3600)}h {int(left.total_seconds() % 3600 // 60)}m left.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
