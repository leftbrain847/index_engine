"""Hand-kept lists of planned work (outstanding items, build ideas) for the Command Center's To do tab.

The lists are JSON files on the default branch of one repo, named in index.yml → config.work_lists. That repo is the
only copy: the nightly run reads it from its clone, and nothing here writes back.

    {"item_id": {"what": "one line", "repo": "demo_game", "status": "ready", "brief": "briefs/item_id.md", ...}}

Facts are free-form. Any item can carry any facts, and lists can differ. The few below get special treatment when
present, none is required, and every other fact is shown on the page as it is:
  what     the title (falls back to the ID)        repo    links the repo; pairs the item with its branch
  status   grouping and pill (labels, ready, hide) after   IDs to finish first; until then the item isn't "ready"
  brief    a path in the lists' repo, or an https link

What a check already reports isn't reported twice:
  - a repo branch named after an item's ID (`item_id`, `any/prefix/item_id`, `item_id_2`) is that item being worked on.
    `claim()` takes its "Unmerged work in progress" finding out of the queue. Once the branch goes cold the stale
    finding still fires, so forgotten work is never hidden.
  - an item in a `picked` status is built once its repo has a sprint day on or after the item's `added` date.

The files are untrusted input: size-capped, never from a fork, parsed as JSON only. A bad file becomes a note on the
page (never its contents) and never stops the run.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from project_file import git, read_blob
from sprint import default_scan

DEFAULTS = {                       # overridden by index.yml → config.work_lists
    "enabled": True,
    "repo": None,                  # the repo holding the lists; none = no To do tab
    "lists": [],                   # [{file, title}], in page order
    "max_bytes": 262144,           # per file
    "now_max": 3,                  # ready items shown on Now
    "ready": ["ready"],            # statuses that can start today
    "picked": ["picked"],          # statuses that turn into "built" by themselves (see above)
    "hide": ["done", "built"],     # statuses folded away under "Finished"
    "labels": {"waiting": "Later"},   # status -> what the page calls it; others show as written
    "start_prompt": "In {owner}/{lists_repo}, read {brief} and do it.",
    "start_prompt_no_brief": "In {owner}/{lists_repo}, read item {id} in {file} and do it.",
}
CLAIMED_CHECK = "unmerged-active"
HTTPS = re.compile(r"https://[^\s\"<>]{1,500}")
PATH = re.compile(r"(?!/)(?!.*(^|/)\.\.(/|$))[\w .\-/]{1,300}")


def config(index_cfg: dict) -> dict:
    raw = (index_cfg.get("config") or {}).get("work_lists")
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def parse(raw: bytes, filename: str) -> tuple[list[dict], str | None]:
    """Items as [{id, facts}] in file order, and a note (None when clean). Facts are kept whatever they are."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return [], f"{filename} couldn't be read: not valid JSON"
    if isinstance(data, list):     # [{"id": ..., ...}] works too
        pairs = [(d.get("id"), {k: v for k, v in d.items() if k != "id"}) if isinstance(d, dict) else (None, None) for d in data]
    elif isinstance(data, dict):
        pairs = list(data.items())
    else:
        return [], f"{filename} couldn't be read: not a list of items"
    good = [{"id": str(i), "facts": f} for i, f in pairs if i not in (None, "") and isinstance(f, dict)]
    bad = len(pairs) - len(good)
    return good, f"{filename}: {bad} item{'s' if bad > 1 else ''} skipped (no ID, or not a set of facts)" if bad else None


def read(index_cfg: dict, scan: Path | str | None) -> list[dict]:
    """[{file, title, items, note}] from the scan. [] when the feature is off."""
    c = config(index_cfg)
    if not c["enabled"] or not c["repo"]:
        return []
    scan = Path(scan) if scan else default_scan()
    out = []
    for entry in c["lists"] or []:
        name = str(entry["file"])
        items, note = [], None
        bare = scan / f"{c['repo']}.git" if scan else None
        if not bare or not bare.is_dir():
            note = f"{name} couldn't be read: its repo wasn't in this build"
        elif c["repo"] in forks(scan):
            note = f"{name} ignored: its repo is a fork"
        else:
            raw, note = read_blob(bare, name, int(c["max_bytes"]))
            if raw is not None:
                items, note = parse(raw, name)
            elif not note:
                note = f"{name} couldn't be read: no such file"
        out.append({"file": name, "title": str(entry.get("title") or name), "items": items, "note": note})
    return out


def forks(scan: Path) -> set[str]:
    return set((scan / "forks.txt").read_text().split()) if (scan / "forks.txt").exists() else set()


def text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def ids(v) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else [v] if isinstance(v, str) and v else []


def is_branch_of(branch: str, item_id: str) -> bool:
    return re.fullmatch(rf"(?:.*/)?{re.escape(item_id)}(?:_\d+)?", branch) is not None


def claim(index_cfg: dict, scan: Path | str | None, findings: list) -> tuple[list, dict[str, list[str]]]:
    """(findings without the branches that are items being worked on, item ID -> those branches)."""
    c = config(index_cfg)
    mine = [(it["id"], text(it["facts"].get("repo"))) for li in read(index_cfg, scan) for it in li["items"]
            if text(it["facts"].get("status")) not in c["hide"]]
    kept, started = [], {}
    for f in findings:
        branch = f.evidence[0] if f.check == CLAIMED_CHECK and f.evidence else None
        hit = branch and next((i for i, repo in mine if repo == f.repo and is_branch_of(branch, i)), None)
        if hit:
            started.setdefault(hit, []).append(branch)
        else:
            kept.append(f)
    return kept, started


def built_on(facts: dict, sprint: list[dict]) -> str | None:
    """The first sprint day of the item's repo on or after the item was added."""
    try:
        added = date.fromisoformat(str(facts.get("added"))).isoformat()
    except ValueError:
        return None
    repo = text(facts.get("repo"))
    return min((str(s["date"]) for s in sprint if repo and s.get("repo") == repo and str(s["date"]) >= added), default=None)


def view(index_cfg: dict, scan: Path | str | None, sprint: list[dict], started: dict) -> dict | None:
    """What the page shows, or None when the feature is off. `facts` goes along whole, so a new fact needs no change here."""
    lists = read(index_cfg, scan)
    if not lists:
        return None
    c = config(index_cfg)
    owner = (index_cfg.get("config") or {}).get("owner", "")
    status_of = {it["id"]: text(it["facts"].get("status")) for li in lists for it in li["items"]}
    out = []
    for li in lists:
        items = []
        for it in li["items"]:
            f, i = it["facts"], it["id"]
            status, built = text(f.get("status")), None
            if status in c["picked"]:
                built = built_on(f, sprint)
            blocked = [a for a in ids(f.get("after")) if status_of.get(a) not in c["hide"]]
            branches = started.get(i) or []
            state = ("finished" if built or status in c["hide"] else "started" if branches
                     else "ready" if status in c["ready"] and not blocked else "open")
            brief = text(f.get("brief"))
            ok_path = bool(PATH.fullmatch(brief))
            link = brief if HTTPS.fullmatch(brief) else f"https://github.com/{owner}/{c['repo']}/blob/HEAD/{brief}" if ok_path else None
            tpl = c["start_prompt"] if link else c["start_prompt_no_brief"]
            for k, v in {"owner": owner, "lists_repo": c["repo"], "brief": brief, "id": i, "file": li["file"]}.items():
                tpl = tpl.replace("{" + k + "}", str(v))
            items.append({"id": i, "facts": f, "state": state, "blocked": blocked, "branches": branches, "built": built,
                          "label": "Built" if built else c["labels"].get(status, status), "brief": link, "prompt": tpl})
        out.append({"title": li["title"], "file": li["file"], "note": li["note"], "items": items})
    return {"lists": out, "now_max": int(c["now_max"])}
