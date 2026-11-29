"""tools/repo_settings.py: holds repos to the baseline, touches only what it's allowed to, and never names a
private repo in the public log."""
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import repo_settings as rs  # noqa: E402

CFG = rs.load()
REFRESH = yaml.safe_load((ROOT / ".github" / "workflows" / "refresh.yml").read_text())
WRITES = {"PUT", "POST", "PATCH", "DELETE"}


def repo(name, private=False, created="2026-12-01T00:00:00Z", **kw):
    return {"name": name, "full_name": f"j/{name}", "private": private, "created_at": created, **kw}


class Fake:
    """A GitHub that starts with every setting off, no Pages site and no ruleset, unless told otherwise."""

    def __init__(self, repos, pages=(), rulesets=None, workflows=None, refuse_put=()):
        self.repos, self.pages = repos, set(pages)
        self.rulesets = rulesets or {}
        self.workflows = workflows or {}
        self.refuse_put = set(refuse_put)
        self.writes = []

    def __call__(self, method, path, body):
        if method in WRITES:
            self.writes.append((method, path))
            if any(path.endswith(s) for s in self.refuse_put):
                raise rs.HttpError(422)
            return {}
        if path.startswith("/user/repos"):
            return self.repos
        name = path.split("/")[3]
        if path.endswith("/vulnerability-alerts"):
            raise rs.HttpError(404)
        if path.endswith("/pages"):
            if name in self.pages:
                return {"build_type": "legacy"}
            raise rs.HttpError(404)
        if path.endswith("/rulesets"):
            return [{"name": n} for n in self.rulesets.get(name, [])]
        if "/actions/workflows" in path:
            return {"workflows": [{"path": p} for p in self.workflows.get(name, [])]}
        return {}


def run(fake, **over):
    cfg = {**CFG, **over}
    return rs.run(rs.Api("t", send=fake), cfg)


def test_allowlist_refuses_deletes_visibility_and_ruleset_edits():
    api = rs.Api("t", send=lambda *a: {})
    for method, path, body in [("DELETE", "/repos/j/x", None),
                               ("PATCH", "/repos/j/x", {"private": False}),
                               ("PATCH", "/repos/j/x", {"security_and_analysis": {}, "name": "y"}),
                               ("PUT", "/repos/j/x/rulesets/1", {}),
                               ("PUT", "/repos/j/x/pages", {"build_type": "workflow"}),
                               ("DELETE", "/repos/j/x/rulesets/1", None),
                               ("POST", "/repos/j/x/transfer", {})]:
        with pytest.raises(rs.Refused):
            api.call(method, path, body)


def test_report_mode_writes_nothing():
    fake = Fake([repo("a"), repo("b", private=True)], workflows={"a": [".github/workflows/pages.yml"]})
    results = run(fake, mode="report")
    assert fake.writes == []
    assert all(r.drift for r in results)


def test_apply_touches_new_repos_only():
    fake = Fake([repo("new"), repo("old", created="2026-11-01T00:00:00Z")])
    results = {r.name: r for r in run(fake, mode="apply")}
    assert results["new"].changed and not results["old"].changed
    assert all("/j/old/" not in p and not p.endswith("/j/old") for _, p in fake.writes)


def test_apply_also_brings_an_older_repo_in():
    fake = Fake([repo("old", created="2026-11-01T00:00:00Z")])
    run(fake, mode="apply", apply_also=["old"])
    assert fake.writes


def test_never_touch_repos_are_not_even_read():
    fake = Fake([repo("index", private=True), repo("leftbrain847.github.io")])
    api = rs.Api("t", send=fake)
    assert rs.run(api, {**CFG, "mode": "apply", "apply_since": "2000-01-01"}) == []
    assert [p for _, p in api.calls if p.startswith("/repos/")] == []


def test_existing_pages_site_is_never_changed():
    fake = Fake([repo("site")], pages={"site"}, workflows={"site": [".github/workflows/pages.yml"]})
    run(fake, mode="apply")
    assert not any(p.endswith("/pages") for _, p in fake.writes)


def test_pages_switched_on_only_with_a_deploy_workflow():
    fake = Fake([repo("app"), repo("lib")], workflows={"app": [".github/workflows/pages.yml"],
                                                       "lib": [".github/workflows/ci.yml"]})
    run(fake, mode="apply")
    pages = [p for m, p in fake.writes if p.endswith("/pages")]
    assert pages == ["/repos/j/app/pages"]


def test_ruleset_created_when_missing_never_edited_and_skipped_on_private():
    fake = Fake([repo("a"), repo("b", rulesets=None), repo("p", private=True)], rulesets={"b": ["protect_main"]})
    run(fake, mode="apply")
    posts = [p for m, p in fake.writes if p.endswith("/rulesets")]
    assert posts == ["/repos/j/a/rulesets"]


def test_unavailable_feature_is_a_note_not_a_failure():
    fake = Fake([repo("a")], refuse_put=["/fork-pr-contributor-approval"])
    (r,) = run(fake, mode="apply")
    assert not r.failed and any("fork PR approval" in n for n in r.notes)


def test_public_log_never_names_a_private_repo():
    fake = Fake([repo("public_one"), repo("secret_project", private=True)])
    lines, _ = rs.report(run(fake, mode="apply"), "apply")
    text = "\n".join(lines)
    assert "public_one" in text and "secret_project" not in text and "1 private repos" in text


def test_no_token_is_a_notice_not_a_crash(monkeypatch, capsys):
    monkeypatch.delenv("SETTINGS_TOKEN", raising=False)
    assert rs.main([]) == 0
    assert "not set" in capsys.readouterr().out


def test_settings_job_holds_only_its_own_token_and_reads_no_other_repo():
    job = REFRESH["jobs"]["settings"]
    text = yaml.safe_dump(job)
    assert "SETTINGS_TOKEN" in text
    for other in ("INDEX_READ_TOKEN", "INDEX_WRITE_TOKEN", "SITE_TOKEN"):
        assert other not in text
    for st in job["steps"]:
        if "checkout" in str(st.get("uses", "")):
            assert "repository" not in (st.get("with") or {}) and st["with"]["persist-credentials"] is False
    assert job.get("permissions") == {"contents": "read"}
    # the refresh job never gets the admin token
    assert "SETTINGS_TOKEN" not in yaml.safe_dump(REFRESH["jobs"]["refresh"])
