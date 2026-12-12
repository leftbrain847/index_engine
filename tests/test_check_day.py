import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import check_day  # noqa: E402

PUBLIC = '<title>x</title><meta name="sprint-public" content="yes">'


def repo(tmp_path: Path, files: dict[str, str], branch_files: dict[str, str] | None = None) -> Path:
    """A work repo with files on main and, optionally, more files on an unmerged branch (like an open PR)."""
    work = tmp_path / "work"
    git = ["git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    for path, text in files.items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "main"], check=True)
    if branch_files:
        subprocess.run([*git, "checkout", "-qb", "pr"], check=True)
        for path, text in branch_files.items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_text(text)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "pr"], check=True)
        subprocess.run([*git, "checkout", "-q", "main"], check=True)
    return work


def run(work: Path, *args: str) -> int:
    return check_day.main(["me/game", "--url", work.as_uri(), *args])


def test_snapshot_only_in_an_open_pr_is_not_found(tmp_path, capsys):
    work = repo(tmp_path, {"README.md": "x"}, {"snapshots/2026-12-11 - Game.html": PUBLIC})
    assert run(work, "--date", "2026-12-11") == 1
    assert "NOT FOUND" in capsys.readouterr().out


def test_snapshot_on_main_is_found_with_its_living_version(tmp_path, capsys):
    work = repo(tmp_path, {"snapshots/2026-12-11 - Game.html": PUBLIC, "live/Game.html": PUBLIC})
    assert run(work, "--date", "2026-12-11", "--project", "Game", "--public") == 0
    out = capsys.readouterr().out
    assert "OK" in out and "live/Game.html" in out


def test_public_required_but_private_fails(tmp_path, capsys):
    work = repo(tmp_path, {"snapshots/2026-12-11 - Game.html": "<title>x</title>"})
    assert run(work, "--date", "2026-12-11") == 0
    assert run(work, "--date", "2026-12-11", "--public") == 1
    assert "PRIVATE" in capsys.readouterr().out


def test_wrong_day_or_project_fails(tmp_path):
    work = repo(tmp_path, {"snapshots/2026-12-11 - Game.html": PUBLIC})
    assert run(work, "--date", "2026-12-12") == 1
    assert run(work, "--date", "2026-12-11", "--project", "Other") == 1


def test_day_and_time_left_use_new_york_time():
    late = datetime(2026, 12, 12, 4, 30, tzinfo=ZoneInfo("UTC"))   # 23:30 in New York on Dec 11
    assert check_day.today(now=late) == "2026-12-11"
    assert check_day.time_left(now=late).total_seconds() == 30 * 60
