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
  - a branch named after an unfinished item's ID in that item's repo (`item_id`, `prefix/item_id`, `item_id_2`) is that
    item being worked on. `claim()` marks its "Unmerged work in progress" finding, which keeps it out of Queue and Lost
    work. The finding is still recorded and scored, its decision is untouched, and once the branch goes cold the stale
    finding shows as usual, so forgotten work is never hidden.
  - an item in a `picked` status is built once its repo has a sprint day on or after the item's `added` date.

The files are untrusted input: size-capped, never from a fork, parsed as JSON only. A bad file becomes a note on the
page (never its contents), and a setting of the wrong type falls back to its default. Neither stops the run.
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
PATH = re.compile(r"(?!/)(?!.*(^|/)\.\.(/|$))[\w .\-/]{1,200}")
MAX_DEPTH = 50                     # nesting inside a file; far deeper would break the page's own JSON reader


def usable(key: str, v) -> object | None:
    """A setting's value if it has the right type (one word is fine where a list of words goes), else None."""
    want = DEFAULTS[key]
    if key == "repo":
        return v if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{1,100}", v) else None
    if isinstance(want, bool):
        return v if isinstance(v, bool) else None
    if isinstance(want, int):
        return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None
    if isinstance(want, str):
        return v if isinstance(v, str) else None
    if isinstance(want, dict):
        return {str(k): str(x) for k, x in v.items()} if isinstance(v, dict) else None
    if key == "lists":
        return [e for e in v if isinstance(e, dict) and PATH.fullmatch(text(e.get("file")))] if isinstance(v, list) else None
    return [v] if isinstance(v, str) else [str(x) for x in v] if isinstance(v, list) else None


def config(index_cfg: dict) -> dict:
    raw = (index_cfg.get("config") or {}).get("work_lists")
    good = {k: usable(k, v) for k, v in raw.items() if k in DEFAULTS} if isinstance(raw, dict) else {}
    return {**DEFAULTS, **{k: v for k, v in good.items() if v is not None}}


class Facts(dict):
    """A JSON object that remembers whether a key was repeated (plain JSON parsing keeps the last one silently)."""
    repeated = 0


def keep_repeats(pairs: list) -> Facts:
    d = Facts(pairs)
    d.repeated = len(pairs) - len(d)
    return d


def parse(raw: bytes, filename: str) -> tuple[list[dict], str | None]:
    """Items as [{id, facts}] in file order, and a note (None when clean). Facts are kept whatever they are."""
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=keep_repeats)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return [], f"{filename} couldn't be read: not valid JSON"
    if isinstance(data, list):     # [{"id": ..., ...}] works too
        pairs = [(d.get("id"), {k: v for k, v in d.items() if k != "id"}) if isinstance(d, dict) else (None, None) for d in data]
    elif isinstance(data, dict):
        pairs = list(data.items())
    else:
        return [], f"{filename} couldn't be read: not a list of items"
    level, depth = [data], 0
    while level and depth <= MAX_DEPTH:
        level, depth = [x for v in level if isinstance(v, (dict, list)) for x in (v.values() if isinstance(v, dict) else v)], depth + 1
    if level:
        return [], f"{filename} couldn't be read: nested more than {MAX_DEPTH} deep"
    good, seen, repeated = [], set(), getattr(data, "repeated", 0)
    for i, f in pairs:
        if i in (None, "") or isinstance(i, (list, dict)) or not isinstance(f, dict):
            continue
        if str(i) in seen:
            repeated += 1
            continue
        seen.add(str(i))
        good.append({"id": str(i), "facts": f})
    bad = len(pairs) - len(good) - (repeated if isinstance(data, list) else 0)
    notes = [f"{bad} skipped (no ID, or not a set of facts)"] * bool(bad) + [f"{repeated} skipped (ID used twice)"] * bool(repeated)
    return good, f"{filename}: {', '.join(notes)}" if notes else None


def read(index_cfg: dict, scan: Path | str | None) -> list[dict]:
    """[{file, title, items, note}] from the scan. [] when the feature is off."""
    c = config(index_cfg)
    if not c["enabled"] or not c["repo"]:
        return []
    scan = Path(scan) if scan else default_scan()
    if not c["lists"]:
        return [{"file": "", "title": "To do", "items": [], "note": "config.work_lists in index.yml has no usable lists"}]
    out = []
    for entry in c["lists"]:
        name = text(entry["file"])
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
        out.append({"file": name, "title": text(entry.get("title")) or name, "items": items, "note": note})
    return out


def forks(scan: Path) -> set[str]:
    return set((scan / "forks.txt").read_text().split()) if (scan / "forks.txt").exists() else set()


def text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def ids(v) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else [str(v)] if isinstance(v, (str, int)) and not isinstance(v, bool) and v != "" else []


def is_branch_of(branch: str, item_id: str) -> bool:
    return re.fullmatch(rf"(?:[^/]+/)?{re.escape(item_id)}(?:_\d{{1,2}})?", branch) is not None


def built_on(facts: dict, sprint: list[dict]) -> str | None:
    """The first sprint day of the item's repo on or after the item was added."""
    try:
        added = date.fromisoformat(str(facts.get("added"))).isoformat()
    except ValueError:
        return None
    repo = text(facts.get("repo"))
    return min((str(s["date"]) for s in sprint if repo and s.get("repo") == repo and str(s["date"]) >= added), default=None)


def settle(c: dict, lists: list[dict], sprint: list[dict]) -> None:
    """Give every item `status`, `built` (a date or None) and `finished`. The one place that decides them."""
    for li in lists:
        for it in li["items"]:
            it["status"] = text(it["facts"].get("status"))
            it["built"] = built_on(it["facts"], sprint) if it["status"] in c["picked"] else None
            it["finished"] = bool(it["built"]) or it["status"] in c["hide"]


def claim(index_cfg: dict, scan: Path | str | None, findings: list, sprint: list[dict]) -> dict[str, dict]:
    """Finding code -> {file, id} of the unfinished item its branch belongs to. Changes no finding."""
    lists = read(index_cfg, scan)
    settle(config(index_cfg), lists, sprint)
    mine = [(text(it["facts"].get("repo")), it["id"], li["file"]) for li in lists for it in li["items"] if not it["finished"]]
    out = {}
    for f in findings:
        if f.check != CLAIMED_CHECK or not f.evidence:
            continue
        hits = [(file, i) for repo, i, file in mine if repo == f.repo and is_branch_of(f.evidence[0], i)]
        hit = max(hits, key=lambda h: len(h[1]), default=None)     # `a_2` is item a_2's branch before it's a second one for item a
        if hit:
            out[f.code] = {"file": hit[0], "id": hit[1]}
    return out


def view(index_cfg: dict, scan: Path | str | None, sprint: list[dict], findings: list[dict]) -> dict | None:
    """What the page shows, or None when the feature is off. `facts` goes along whole, so a new fact needs no change here."""
    lists = read(index_cfg, scan)
    if not lists:
        return None
    c = config(index_cfg)
    settle(c, lists, sprint)
    owner = (index_cfg.get("config") or {}).get("owner", "")
    started: dict[tuple, list[str]] = {}
    for f in findings:
        if f.get("claimed"):
            started.setdefault((f["claimed"]["file"], f["claimed"]["id"]), []).append(f["evidence"][0])
    done = {(li["file"], it["id"]) for li in lists for it in li["items"] if it["finished"]}
    known = {(li["file"], it["id"]) for li in lists for it in li["items"]}
    out = []
    for li in lists:
        items = []
        for it in li["items"]:
            f, i = it["facts"], it["id"]
            # an ID in `after` means the item in this list, or else one in another list
            blocked = [a for a in ids(f.get("after")) if not
                       ((li["file"], a) in done if (li["file"], a) in known else any(d[1] == a for d in done))]
            branches = [] if it["finished"] else started.get((li["file"], i), [])
            state = ("finished" if it["finished"] else "started" if branches
                     else "ready" if it["status"] in c["ready"] and not blocked else "open")
            brief = text(f.get("brief"))
            link = (brief if HTTPS.fullmatch(brief) else
                    f"https://github.com/{owner}/{c['repo']}/blob/HEAD/{brief}" if PATH.fullmatch(brief) else None)
            prompt = c["start_prompt"] if link else c["start_prompt_no_brief"]
            fill = {"owner": owner, "lists_repo": c["repo"], "brief": brief, "id": i, "file": li["file"]}
            prompt = re.sub(r"\{(\w+)\}", lambda m: str(fill.get(m[1], m[0])), prompt)
            items.append({"id": i, "key": f"{li['file']}#{i}", "facts": f, "state": state, "blocked": blocked, "branches": branches,
                          "built": it["built"], "label": "Built" if it["built"] else c["labels"].get(it["status"], it["status"]),
                          "brief": link, "prompt": prompt})
        out.append({"title": li["title"], "file": li["file"], "note": li["note"], "items": items})
    return {"lists": out, "now_max": c["now_max"]}
