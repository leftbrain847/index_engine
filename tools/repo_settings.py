"""Hold every repo J owns to the settings baseline in repo_settings.yml (GitHub copies files, never settings).

    SETTINGS_TOKEN=... python tools/repo_settings.py [--config repo_settings.yml]

Runs as its own job in the refresh workflow, with its own token, and reads no repo's files: only repo metadata,
the list of workflow files, and the settings themselves. So nothing in any repo can steer it.

Every call goes through `Api.call`, which allows only the method/path pairs in ALLOWED: no DELETE, no visibility,
no ruleset edits, no Pages changes on a repo that already has a site (see repo_settings.yml for why).
Public output: counts, and per-repo lines for public repos only; a private repo's name is never printed.
Exit 1 only when a change it tried failed for a reason other than the plan not offering that feature.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.github.com"
_R = r"/repos/[\w-][\w.-]*/[\w-][\w.-]*"
ALLOWED = [   # (method, path regex): everything this tool may ever ask GitHub
    ("GET", r"/user/repos\?.*"),
    ("GET", _R + r"/actions/permissions"), ("PUT", _R + r"/actions/permissions"),
    ("GET", _R + r"/actions/permissions/workflow"), ("PUT", _R + r"/actions/permissions/workflow"),
    ("GET", _R + r"/actions/permissions/fork-pr-contributor-approval"),
    ("PUT", _R + r"/actions/permissions/fork-pr-contributor-approval"),
    ("GET", _R + r"/actions/permissions/artifact-and-log-retention"),
    ("PUT", _R + r"/actions/permissions/artifact-and-log-retention"),
    ("GET", _R), ("PATCH", _R),   # PATCH only ever carries security_and_analysis (checked in call)
    ("GET", _R + r"/vulnerability-alerts"), ("PUT", _R + r"/vulnerability-alerts"),
    ("GET", _R + r"/automated-security-fixes"), ("PUT", _R + r"/automated-security-fixes"),
    ("GET", _R + r"/actions/workflows\?.*"),
    ("GET", _R + r"/pages"), ("POST", _R + r"/pages"),
    ("GET", _R + r"/rulesets"), ("POST", _R + r"/rulesets"),
    # read-only, after applying: who else can write to the repo (a backdoor would outlive a one-day token)
    ("GET", _R + r"/collaborators\?affiliation=direct&per_page=100"), ("GET", _R + r"/keys\?per_page=100"),
]
UNAVAILABLE = (403, 404, 409, 422)   # the plan or repo doesn't offer it: a note, not a failure


class Refused(Exception):
    pass


class ScopeError(Exception):
    """The token can see more than the repos this run targets: SETTINGS_TOKEN must be made for this run's repo only."""


class HttpError(Exception):
    def __init__(self, status: int, msg: str = ""):
        super().__init__(f"HTTP {status}")
        self.status, self.msg = status, msg


class Api:
    def __init__(self, token: str, send=None):
        self.token, self.send = token, send or self._send
        self.calls: list[tuple[str, str]] = []

    def call(self, method: str, path: str, body: dict | None = None):
        if not any(m == method and re.fullmatch(p, path) for m, p in ALLOWED):
            raise Refused(f"{method} {path.split('/')[1]}/… is not on the allowlist")
        if method == "PATCH" and set(body or {}) != {"security_and_analysis"}:
            raise Refused("PATCH may only carry security_and_analysis")
        self.calls.append((method, path))
        return self.send(method, path, body)

    def _send(self, method, path, body):
        req = urllib.request.Request(API + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raise HttpError(e.code) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise HttpError(0) from None   # network trouble: a failure, and never a message with a repo in it


@dataclass
class Result:
    name: str
    private: bool
    in_scope: bool
    drift: list[str] = field(default_factory=list)     # what differs from the baseline
    changed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)     # not offered here, or report-only by design
    failed: list[str] = field(default_factory=list)
    access: list[str] = field(default_factory=list)    # write access beyond the owner (collaborators, deploy keys)


def load(path: Path = ROOT / "repo_settings.yml") -> dict:
    """Read the YAML baseline. Only the compile step (no token in its environment) imports yaml."""
    import yaml
    cfg = yaml.safe_load(path.read_text())
    cfg["apply_since"] = str(cfg["apply_since"])
    return cfg


def list_repos(api: Api) -> list[dict]:
    out, page = [], 1
    while True:
        batch = api.call("GET", f"/user/repos?affiliation=owner&per_page=100&page={page}")
        out += batch
        if len(batch) < 100:
            return out
        page += 1


def check_repo(api: Api, repo: dict, cfg: dict) -> Result:
    full, private = repo["full_name"], repo["private"]
    apply = cfg["mode"] == "apply" and (repo["created_at"][:10] >= str(cfg["apply_since"])
                                        or repo["name"] in cfg.get("apply_also", []))
    res = Result(repo["name"], private, apply)
    base = f"/repos/{full}"

    def setting(label, get_path, want: dict, put_path=None, put_method="PUT", body=None, is_set=None):
        try:
            have = api.call("GET", get_path)
        except HttpError as e:
            if e.status == 404:
                return res.notes.append(f"{label}: not offered")
            return res.failed.append(f"{label}: read {e}")   # 403 here usually means the token lacks access
        ok = is_set(have) if is_set else all(have.get(k) == v for k, v in want.items())
        if ok:
            return
        res.drift.append(label)
        if not apply:
            return
        try:
            api.call(put_method, put_path or get_path, body if body is not None else want)
            res.changed.append(label)
        except HttpError as e:
            (res.notes if e.status in UNAVAILABLE else res.failed).append(f"{label}: {e}")

    try:
        have = api.call("GET", f"{base}/actions/permissions")
        if not have.get("enabled"):
            res.notes.append("actions: off in this repo, left alone")
        elif have.get("sha_pinning_required") is not True:
            want = {"enabled": True, "allowed_actions": have.get("allowed_actions", "all"), "sha_pinning_required": True}
            res.drift.append("actions SHA pinning")
            if apply:
                try:
                    api.call("PUT", f"{base}/actions/permissions", want)
                    res.changed.append("actions SHA pinning")
                except HttpError as e:
                    (res.notes if e.status in UNAVAILABLE else res.failed).append(f"actions: {e}")
    except HttpError as e:
        res.failed.append(f"actions: read {e}")
    setting("workflow permissions", f"{base}/actions/permissions/workflow", cfg["workflow"])
    setting("log retention", f"{base}/actions/permissions/artifact-and-log-retention",
            {"days": cfg["log_retention_days"]})
    if not private:
        setting("fork PR approval", f"{base}/actions/permissions/fork-pr-contributor-approval",
                {"approval_policy": cfg["fork_pr_approval"]})

    sec = cfg["security"]
    if sec.get("dependabot_alerts"):
        try:   # 204 = on, 404 = off
            api.call("GET", f"{base}/vulnerability-alerts")
        except HttpError as e:
            if e.status != 404:
                res.notes.append(f"dependabot alerts: {e}")
            else:
                res.drift.append("dependabot alerts")
                if apply:
                    try:
                        api.call("PUT", f"{base}/vulnerability-alerts")
                        res.changed.append("dependabot alerts")
                    except HttpError as e2:
                        (res.notes if e2.status in UNAVAILABLE else res.failed).append(f"dependabot alerts: {e2}")
    if sec.get("dependabot_security_updates"):
        setting("dependabot security updates", f"{base}/automated-security-fixes", {"enabled": True},
                body={}, is_set=lambda h: h.get("enabled") is True)
    if not private and (sec.get("secret_scanning") or sec.get("push_protection")):
        want = {}
        if sec.get("secret_scanning"):
            want["secret_scanning"] = {"status": "enabled"}
        if sec.get("push_protection"):
            want["secret_scanning_push_protection"] = {"status": "enabled"}
        setting("secret scanning", base, want, put_method="PATCH", body={"security_and_analysis": want},
                is_set=lambda h: all((h.get("security_and_analysis") or {}).get(k, {}).get("status") == "enabled"
                                     for k in want))

    # Pages: only switch on a site that doesn't exist yet, for a repo that has a deploy workflow.
    try:
        api.call("GET", f"{base}/pages")
    except HttpError as e:
        if e.status == 404:
            try:
                wfs = api.call("GET", f"{base}/actions/workflows?per_page=100").get("workflows", [])
            except HttpError:
                wfs = []
            if any(w.get("path") in cfg["pages"]["workflow_files"] for w in wfs):
                res.drift.append("pages")
                if apply:
                    try:
                        api.call("POST", f"{base}/pages", {"build_type": "workflow"})
                        res.changed.append("pages")
                    except HttpError as e2:
                        (res.notes if e2.status in UNAVAILABLE else res.failed).append(f"pages: {e2}")
        elif e.status not in UNAVAILABLE:
            res.failed.append(f"pages: read {e}")

    # Ruleset: public repos only on the free plan; created when missing, never edited.
    rs = cfg["ruleset"]
    if private:
        res.notes.append("ruleset: not offered on private repos (free plan)")
    else:
        try:
            names = [r.get("name") for r in api.call("GET", f"{base}/rulesets")]
            if rs["name"] not in names:
                res.drift.append("ruleset")
                if apply:
                    api.call("POST", f"{base}/rulesets", rs)
                    res.changed.append("ruleset")
        except HttpError as e:
            (res.notes if e.status in UNAVAILABLE else res.failed).append(f"ruleset: {e}")
    return res


NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def pick(repos: list[dict], only: str | None = None, new_days: int | None = None, today: str | None = None) -> list[dict]:
    """The repos this run covers: one named repo, or those created in the last new_days days (UTC), or all."""
    if only:
        return [r for r in repos if r["name"].lower() == only.lower()]
    if new_days is not None:
        import datetime as dt
        now = dt.date.fromisoformat(today) if today else dt.datetime.now(dt.timezone.utc).date()
        since = (now - dt.timedelta(days=new_days)).isoformat()
        return [r for r in repos if r["created_at"][:10] >= since]
    return repos


def check_scope(visible: list[dict], picked: list[dict]) -> None:
    """A targeted run needs a token made for its repo only: refuse (before any change) if it can see others.
    The message carries counts only, never a name, since the extra repos may be private."""
    extra = len({r["name"] for r in visible} - {r["name"] for r in picked})
    if extra:
        raise ScopeError(f"SETTINGS_TOKEN can see {extra} repo(s) beyond this run's target; nothing was changed. "
                         "Create a token for this one repo only (see the workflow's notes) and run again")


def check_access(api: Api, repo: dict) -> list[str]:
    """Read-only: direct collaborators and deploy keys. A new repo should have neither, so any count stands out."""
    base = f"/repos/{repo['full_name']}"
    out = []
    for label, path in (("direct collaborators", "/collaborators?affiliation=direct&per_page=100"),
                        ("deploy keys", "/keys?per_page=100")):
        try:
            n = len(api.call("GET", base + path))
        except HttpError as e:
            out.append(f"{label}: could not check ({e})")
            continue
        if n:
            out.append(f"{n} {label}")
    return out


def run(api: Api, cfg: dict, only: str | None = None, new_days: int | None = None) -> list[Result]:
    skip = set(cfg.get("never_touch", []))
    out = []
    targeted = only is not None or new_days is not None
    visible = list_repos(api)
    picked = pick(visible, only, new_days)
    if targeted:
        check_scope(visible, picked)
    for repo in picked:
        if targeted:   # a repo J picked by hand (or a brand-new one) gets the baseline whatever its creation date
            cfg = {**cfg, "apply_also": list(cfg.get("apply_also", [])) + [repo["name"]]}
        if repo["name"] in skip or (cfg.get("skip_archived") and repo.get("archived")) \
                or (cfg.get("skip_forks") and repo.get("fork")):
            continue
        try:
            res = check_repo(api, repo, cfg)
            if targeted:
                res.access = check_access(api, repo)
            out.append(res)
        except Exception as e:   # one bad repo never stops the rest; the type only, so no repo name is echoed
            out.append(Result(repo["name"], repo["private"], False, failed=[f"error: {type(e).__name__}"]))
    return out


def report(results: list[Result], mode: str) -> tuple[list[str], bool]:
    """Lines safe for a public log, and whether anything failed."""
    lines = []
    for r in sorted((r for r in results if not r.private), key=lambda r: r.name):
        bits = []
        if r.changed:
            bits.append("set " + ", ".join(r.changed))
        left = [d for d in r.drift if d not in r.changed]
        if left:
            bits.append(("differs (" + ("older repo, report only" if mode == "apply" else "report mode") + "): ")
                        + ", ".join(left))
        if r.failed:
            bits.append("FAILED " + "; ".join(r.failed))
        if r.access:
            bits.append("CHECK ACCESS: " + ", ".join(r.access))
        if bits:
            lines.append(f"{r.name}: " + " | ".join(bits))
    priv = [r for r in results if r.private]
    if priv:
        lines.append(f"{len(priv)} private repos: {sum(bool(r.drift) for r in priv)} differ, "
                     f"{sum(len(r.changed) for r in priv)} settings set, {sum(bool(r.failed) for r in priv)} with failures, "
                     f"{sum(bool(r.access) for r in priv)} with collaborators or deploy keys to check")
    pub = [r for r in results if not r.private]
    lines.append(f"mode {mode}: {len(results)} repos checked ({len(pub)} public), "
                 f"{sum(len(r.changed) for r in results)} settings set, {sum(not r.drift and not r.failed for r in results)} already match, "
                 f"{sum(len(r.notes) for r in results)} notes, {sum(bool(r.failed) for r in results)} with failures")
    return lines, any(r.failed for r in results)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "repo_settings.yml"))
    ap.add_argument("--compile", action="store_true", help="print the baseline as JSON (run without the token)")
    ap.add_argument("--baseline", help="the JSON from --compile; the step with the token reads this, not YAML")
    ap.add_argument("--only", help="check (and in apply mode, set) just this repo, by name")
    ap.add_argument("--new-days", type=int, help="check (and in apply mode, set) repos created in the last N days")
    args = ap.parse_args(argv)
    if args.only is not None and not NAME.fullmatch(args.only):
        print("::error::--only must be a plain repo name")
        return 2
    if args.new_days is not None and not 0 <= args.new_days <= 30:
        print("::error::--new-days must be 0..30")
        return 2
    if args.compile:
        print(json.dumps(load(Path(args.config))))
        return 0
    token = os.environ.get("SETTINGS_TOKEN", "")
    if not token:   # a run that changed nothing must not look like a pass
        print("::error::SETTINGS_TOKEN is not set: nothing was checked or changed. Add a token made for this repo only "
              "to the repo_settings environment (see the workflow's notes) and run again")
        return 1
    cfg = json.loads(Path(args.baseline).read_text()) if args.baseline else load(Path(args.config))
    try:
        results = run(Api(token), cfg, args.only, args.new_days)
    except HttpError as e:
        print(f"::error::could not list repos ({e}); check SETTINGS_TOKEN")
        return 1
    except ScopeError as e:
        print(f"::error::{e}")
        return 1
    if args.only is not None and not results:
        print("::error::no repo by that name, or it is in never_touch, archived or a fork")
        return 1
    lines, failed = report(results, cfg["mode"])
    print("\n".join(lines))
    if any(r.access for r in results):
        print("::warning::the repo has collaborators or deploy keys (or they couldn't be read): check they're expected")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
