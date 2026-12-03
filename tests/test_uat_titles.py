"""A living version is titled with the bare project name; UAT must not flag that as a title mismatch."""
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import uat  # noqa: E402

PAGE = ('<!doctype html><html><head><meta name="viewport" content="width=device-width">'
        '<title>{t}</title></head><body><p>{body}</p></body></html>')


def _mismatch(tmp_path, title, titles=()):
    pw = pytest.importorskip("playwright.sync_api")
    cfg = yaml.safe_load((Path(uat.__file__).parent / "uat.yml").read_text())
    f = tmp_path / "p.html"
    f.write_text(PAGE.format(t=title, body="enough text to not count as a blank render " * 3))
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception:
            pytest.skip("no browser")
        try:
            issues = uat.run_one(b, f, "2026-11-23 - Kart", cfg, {}, offline=True, shot=None, titles=titles)
        finally:
            b.close()
    return any(i["check"] == "title-mismatch" for i in issues)


def test_living_version_title_is_accepted(tmp_path):
    assert not _mismatch(tmp_path, "Kart", titles=("Kart",))


def test_day_page_still_needs_the_dated_title(tmp_path):
    assert _mismatch(tmp_path, "Kart")
    assert not _mismatch(tmp_path, "2026-11-23 - Kart")


def test_latest_records_are_wired_to_the_project_title():
    """main() must give latest records the bare project title and pass it to run_one (caught a dropped line before)."""
    src = (Path(uat.__file__).parent / "uat.py").read_text()
    assert '"titles": [e["project"]]' in src
    assert 'titles=tuple(rec.get("titles", ()))' in src
