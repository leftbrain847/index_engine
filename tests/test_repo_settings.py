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
SETTINGS = yaml.safe_load((ROOT / ".github" / "workflows" / "settings.yml").read_text())
WRITES = {"PUT", "POST", "PATCH", "DELETE"}


def repo(name, private=False, created="2026-12-01T00:00:00Z", **kw):
    return {"name": name, "full_name": f"j/{name}", "private": private, "created_at": created, **kw}


class Fake:
    """A GitHub that starts with every setting off, no Pages site and no ruleset, unless told otherwise."""

    def __init__(self, repos, pages=(), rulesets=None, workflows=None, refuse_put=(), reads=None, broken=()):
        self.repos, self.pages = repos, set(pages)
        self.reads = reads or {}       # path suffix -> response (dict) or status (int) for GETs
        self.broken = set(broken)      # repo names whose every call is a network error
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
        if name in self.broken:
            raise rs.HttpError(0)
        for suffix, resp in self.reads.items():
            if path.endswith(suffix):
                if isinstance(resp, int):
                    raise rs.HttpError(resp)
                return resp
        if path.endswith("/actions/permissions"):
            return {"enabled": True, "allowed_actions": "all", "sha_pinning_required": False}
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


def run(fake, only=None, new_days=None, **over):
    cfg = {**CFG, **over}
    cfg["apply_since"] = str(cfg["apply_since"])
    return rs.run(rs.Api("t", send=fake), cfg, only, new_days)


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
    job = SETTINGS["jobs"]["settings"]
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


MATCHING = {
    "/actions/permissions": {"enabled": True, "allowed_actions": "all", "sha_pinning_required": True},
    "/actions/permissions/workflow": dict(CFG["workflow"]),
    "/actions/permissions/artifact-and-log-retention": {"days": CFG["log_retention_days"]},
    "/actions/permissions/fork-pr-contributor-approval": {"approval_policy": CFG["fork_pr_approval"]},
    "/vulnerability-alerts": {},
    "/automated-security-fixes": {"enabled": True},
    "/j/ok": {"security_and_analysis": {"secret_scanning": {"status": "enabled"},
                                         "secret_scanning_push_protection": {"status": "enabled"}}},
}


def test_a_repo_that_already_matches_gets_no_writes():
    fake = Fake([repo("ok")], rulesets={"ok": ["protect_main"]}, reads=MATCHING)
    (r,) = run(fake, mode="apply")
    assert fake.writes == [] and not r.drift and not r.failed
    lines, failed = rs.report([r], "apply")
    assert not failed and "1 already match" in lines[-1]


def test_a_token_without_access_fails_loudly_not_already_matches():
    fake = Fake([repo("a")], reads={"/actions/permissions": 403, "/actions/permissions/workflow": 403})
    (r,) = run(fake, mode="apply")
    assert r.failed
    lines, failed = rs.report([r], "apply")
    assert failed and "0 already match" in lines[-1]


def test_actions_switched_off_or_narrowed_are_left_alone():
    off = Fake([repo("a")], reads={"/actions/permissions": {"enabled": False, "allowed_actions": "all"}})
    run(off, mode="apply")
    assert not any(p.endswith("/actions/permissions") for _, p in off.writes)
    narrow = Fake([repo("b")], reads={"/actions/permissions": {"enabled": True, "allowed_actions": "selected",
                                                               "sha_pinning_required": False}})
    sent = []
    api = rs.Api("t", send=lambda m, p, b: (sent.append((m, p, b)), narrow(m, p, b))[1])
    rs.run(api, {**CFG, "mode": "apply", "apply_since": str(CFG["apply_since"])})
    (body,) = [b for m, p, b in sent if m == "PUT" and p.endswith("/actions/permissions")]
    assert body["allowed_actions"] == "selected" and body["sha_pinning_required"] is True


def test_one_broken_repo_never_stops_the_rest():
    fake = Fake([repo("bad"), repo("good")], broken={"bad"})
    results = {r.name: r for r in run(fake, mode="apply")}
    assert results["bad"].failed and results["good"].changed


def test_paths_with_dot_segments_are_refused():
    api = rs.Api("t", send=lambda *a: {})
    for path in ("/repos/../x/rulesets", "/repos/j/../rulesets", "/repos/j/./pages"):
        with pytest.raises(rs.Refused):
            api.call("GET", path)


def test_settings_job_only_runs_from_main_with_a_main_only_environment():
    job = SETTINGS["jobs"]["settings"]
    assert job["environment"] == "repo_settings"
    assert "github.ref == 'refs/heads/main'" in job["if"]


def test_the_step_with_the_token_runs_stdlib_only_python():
    steps = SETTINGS["jobs"]["settings"]["steps"]
    with_token = [st for st in steps if "SETTINGS_TOKEN" in str(st.get("env"))]
    assert len(with_token) == 1
    lines = [l.strip() for l in with_token[0]["run"].splitlines() if "repo_settings.py" in l]
    assert lines and all(l.startswith("python -I -S tools/repo_settings.py --baseline") for l in lines)
    assert not any("pip" in str(st.get("run")) for st in with_token)


def test_compiled_baseline_runs_without_site_packages(tmp_path):
    import json, os, subprocess
    out = subprocess.run([sys.executable, str(ROOT / "tools/repo_settings.py"), "--compile"],
                         capture_output=True, text=True, check=True).stdout
    (tmp_path / "b.json").write_text(out)
    assert json.loads(out)["mode"] in ("report", "apply")
    env = {k: v for k, v in os.environ.items() if k != "SETTINGS_TOKEN"}
    r = subprocess.run([sys.executable, "-I", "-S", str(ROOT / "tools/repo_settings.py"), "--baseline",
                        str(tmp_path / "b.json")], capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "not set" in r.stdout


# --- manual, targeted runs (no schedule) ---

def test_the_token_never_runs_on_a_schedule():
    assert "SETTINGS_TOKEN" not in (ROOT / ".github" / "workflows" / "refresh.yml").read_text()
    on = SETTINGS.get("on", SETTINGS.get(True))   # yaml reads a bare `on:` key as True
    assert set(on) == {"workflow_dispatch"}
    users = [p.name for p in (ROOT / ".github" / "workflows").glob("*.yml") if "SETTINGS_TOKEN" in p.read_text()]
    assert users == ["settings.yml"]


def test_the_repo_input_reaches_the_tool_as_env_not_shell_text():
    (step,) = [st for st in SETTINGS["jobs"]["settings"]["steps"] if "SETTINGS_TOKEN" in str(st.get("env"))]
    assert step["env"]["REPO"] == "${{ inputs.repo }}"
    assert "${{" not in step["run"]


def test_only_targets_one_repo_and_applies_whatever_its_age():
    fake = Fake([repo("old", created="2025-01-01T00:00:00Z"), repo("other")])
    results = run(fake, only="OLD", mode="apply")
    assert [r.name for r in results] == ["old"] and results[0].changed


def test_new_days_targets_only_recent_repos():
    repos = [repo("new", created="2026-12-02T09:00:00Z"), repo("old", created="2026-11-01T00:00:00Z")]
    assert [r["name"] for r in rs.pick(repos, new_days=3, today="2026-12-03")] == ["new"]


def test_targeted_runs_still_skip_never_touch():
    name = CFG["never_touch"][0]
    assert run(Fake([repo(name)]), only=name, mode="apply") == []


def test_only_rejects_anything_but_a_plain_name(monkeypatch, capsys):
    monkeypatch.setenv("SETTINGS_TOKEN", "t")
    assert rs.main(["--only", "a/../b"]) == 2
    assert rs.main(["--only", "a\n"]) == 2
    assert rs.main(["--new-days", "99"]) == 2


def test_log_retention_override_by_repo_name():
    keep14 = {"long/actions/permissions/artifact-and-log-retention": {"days": 14}}
    fake = Fake([repo("long")], reads=keep14)
    (r,) = run(fake, mode="apply", log_retention_overrides={"long": 14})
    assert "log retention" not in r.changed    # already 14, which is what the override asks for
    fake = Fake([repo("long")], reads=keep14)
    (r,) = run(fake, mode="apply")
    assert "log retention" in r.changed        # without the override the baseline's 1 day applies


def test_log_retention_override_sends_its_days():
    fake, sent = Fake([repo("long")]), []
    api = rs.Api("t", send=lambda m, p, b: (sent.append((m, p, b)), fake(m, p, b))[1])
    rs.run(api, {**CFG, "mode": "apply", "apply_since": str(CFG["apply_since"]), "log_retention_overrides": {"long": 14}})
    (body,) = [b for m, p, b in sent if m == "PUT" and p.endswith("/artifact-and-log-retention")]
    assert body == {"days": 14}


@pytest.mark.parametrize("bad", [{"index_engine": 14}, {"Index_Engine": 14}, {"x": True}, {"x": "14"},
                                 {"x": 14.5}, {"x": 0}, {"x": 91}])
def test_bad_log_retention_overrides_are_refused(bad):
    with pytest.raises(ValueError):
        rs.check_overrides({"log_retention_overrides": bad})


def test_index_engine_is_never_given_longer_logs():
    import yaml as _y
    cfg = _y.safe_load(open(Path(__file__).resolve().parents[1] / "repo_settings.yml"))
    assert "index_engine" not in (cfg.get("log_retention_overrides") or {})
    assert all(1 <= d <= 90 for d in (cfg.get("log_retention_overrides") or {}).values())
