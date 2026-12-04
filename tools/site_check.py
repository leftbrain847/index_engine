"""Publish gate for a built public site: run on the folder about to be pushed, exit 1 if it must not go up.

    python tools/site_check.py SITE_DIR [--no-browser] [--drop-bad LIST_FILE]

--no-browser  markup checks only (fast; what project repos run on their snapshots in CI).
--drop-bad    contain failures: delete each failing page, write their paths to LIST_FILE, remove links to them
              from the rest of the site (tools/unlink.py), and pass if nothing site-wide failed. One bad page
              then costs one page, not the whole site. If the front page fails, or more than MAX_DROP pages do,
              nothing is dropped and the site stays blocked as before (that looks systemic, not one bad page).

Every published page (not vendor/) must:
1. load no third-party script, stylesheet or font that is neither self-hosted (vendor/) nor pinned by hash:
   - in the markup: <script src>, <link rel=stylesheet|preload|modulepreload|prefetch>, CSS @import and font
     urls, ES module imports and workers (tools/vendor.py `unapproved`);
   - in a real browser (served over local HTTP, both viewports, after tapping controls): every request to another
     host except images, media and embedded pages must be a large dep locked in site_deps.lock.json (its CDN bytes
     re-checked against the lock right here) or a host in config.vendor.allow_data_hosts.
2. (reported, never blocking) whether it still works: UAT on the published copy, uat.py's checks (JS errors,
   console errors, failed requests, blank render, errors after tapping controls). A broken picture or a slow
   page is J's call, not a reason to take a page down; only the security checks in 1 hold a page back.

The browser pass skips a page that passed it before (site_check_cache.json, which the refresh keeps in the private
data repo): same page bytes, same bytes in every file of the site it loaded, same checks, settings and browser, and
passed under uat.REUSE_DAYS ago. Only clean passes are recorded, so a page that failed is always opened again.
The markup and CDN-lock checks run on every page every time.
"""
from __future__ import annotations

import hashlib
import json
import sys
import threading
from datetime import date
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import yaml

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))
from vendor import FOLDER, Vendor, unapproved  # noqa: E402

# third-party requests a page may make: pictures, audio/video and embedded pages. Anything else (scripts, styles,
# fonts, fetch/XHR, wasm, workers, beacons) must be a locked large dep, or a host in config.vendor.allow_data_hosts.
HARMLESS_TYPES = {"image", "media", "document"}
DATA_TYPES = {"fetch", "xhr"}   # the only request types allow_data_hosts exempts (never scripts, styles, fonts)
# UAT checks worth a note in the run log (a vendoring mistake could trip them); they never block publishing.
# Layout checks (overflow, tap size, ...) are judged by the nightly UAT.
BREAKS = {"js-errors", "blank-render", "interaction-errors", "console-errors", "failed-requests", "unverified"}


def blocks(problem: str) -> bool:
    """Pure: does this browser-pass finding hold a page back? Only security does: a third-party load, or a page the
    browser never showed (crashed, navigation failed), whose loads nobody could check."""
    return not problem.startswith("UAT ") or problem.startswith("UAT unverified:")
CACHE = HERE / "site_check_cache.json"   # pages that passed the browser pass; an input from the private data repo
SELF = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]   # a change to this gate retests every page


def pages(site: Path) -> list[Path]:
    return sorted(p for p in site.rglob("*.html") if FOLDER not in p.relative_to(site).parts[:1])


def runtime_violations(requests: list[tuple[str, str]], allowed: set[str], own: str = "",
                       data_hosts: set[str] = frozenset()) -> list[str]:
    """Pure: (url, resource type) pairs a page requested -> third-party loads that aren't allowed."""
    return sorted({f"loaded {u} ({t})" for u, t in requests
                   if u.startswith(("http://", "https://")) and not (own and u.startswith(own))
                   and t not in HARMLESS_TYPES and u not in allowed
                   and not (t in DATA_TYPES and urlparse(u).hostname in data_hosts)})


# kinds of download (the browser's Sec-Fetch-Dest) a page's request listener reports. Workers of every kind (a worker
# started by a worker, service and shared workers) and worklets download outside it, and a file they fetch may also be
# fetched by another page, which hides it from the served-vs-seen comparison: any download of another kind stops new
# passes being recorded for the site that night. A site with workers is then opened in full: slower, never less safe.
LISTENER_SEES = {"document", "iframe", "frame", "script", "style", "image", "font", "empty", "json", "audio",
                 "video", "track", "manifest", "object", "embed"}


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_head(self):
        # everything served, to compare with what the pages' request listeners saw: workers, worklets and service
        # workers fetch files the listener never hears about
        dest = self.headers.get("Sec-Fetch-Dest", "")
        with self.server.lock:
            self.server.served.add(site_path(self.path))
            if dest not in LISTENER_SEES:   # a service worker, shared worker or worklet (or no marker at all)
                self.server.hidden.add(dest or "unmarked")
        return super().send_head()


def serve(site: Path) -> ThreadingHTTPServer:
    """Serve the built site over HTTP on localhost, as GitHub Pages will (not file://)."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(site)))
    srv.served, srv.hidden, srv.lock = set(), set(), threading.Lock()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def file_hash(site: Path, rel: str) -> str:
    f = site / rel
    return hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else "missing"


def site_path(url: str) -> str:
    """Pure: a URL or request path on the local server -> the site file it names."""
    rel = unquote(urlparse(url).path).lstrip("/")
    return rel + "index.html" if rel == "" or rel.endswith("/") else rel


def own_files(requests: list[tuple[str, str]], origin: str) -> list[str]:
    """Pure: the site files (paths relative to the site) a page asked the local server for."""
    return sorted({site_path(u) for u, _ in requests if u.startswith(origin)})


def recordable(site: Path, files: list[str]) -> bool:
    """Only a pass whose inputs the record can see is recorded: not one that asked for a path that isn't a file
    (a directory listing the local server makes up). Workers are caught at run time (browse: served vs seen)."""
    return all((site / f).is_file() for f in files)


def page_key(site: Path, rel: str, cfg: dict, allowed: set[str], data_hosts: set[str]) -> str:
    """Same page bytes, checks, settings, allowed loads, gate code and browser: same verdict (uat.fingerprint)."""
    import uat
    return uat.fingerprint((site / rel).read_text(errors="replace"), f"site-check {site.name}/{rel}",
                           {**cfg, "allowed": sorted(allowed), "data_hosts": sorted(data_hosts), "gate": SELF}, {}, False)


def still_passes(entry: dict | None, key: str, site: Path, today: date) -> bool:
    """A recorded pass stands in for tonight's: same key, under uat.REUSE_DAYS old, and every site file the page
    loaded then has the same bytes now."""
    import uat
    if not entry or entry.get("key") != key:
        return False
    try:
        if (today - date.fromisoformat(entry["passed_on"])).days >= uat.REUSE_DAYS:
            return False
    except (KeyError, TypeError, ValueError):
        return False
    files = entry.get("files")
    return isinstance(files, dict) and all(file_hash(site, f) == h for f, h in files.items())


def load_cache(path: Path | None) -> dict:
    try:
        data = json.loads(path.read_text()) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def browse(site: Path, allowed: set[str], data_hosts: set[str], cache: Path | None = None,
           today: date | None = None) -> dict[str, list[str]]:
    """UAT on each published copy (both viewports, plus tapping its controls), watching every request it makes.
    With `cache`, pages that passed before and haven't changed are not opened again, and new passes are recorded."""
    import uat
    cfg = yaml.safe_load((HERE / "uat.yml").read_text())
    cfg["allowed_hosts"] = sorted({urlparse(u).netloc for u in allowed} | data_hosts)
    (HERE / "uat").mkdir(exist_ok=True)
    today = today or date.today()
    record = load_cache(cache)
    rels = [p.relative_to(site).as_posix() for p in pages(site)]
    keys = {r: page_key(site, r, {k: v for k, v in cfg.items() if k != "workers"}, allowed, data_hosts) for r in rels}
    reused = [r for r in rels if still_passes(record.get(f"{site.name}/{r}"), keys[r], site, today)]
    todo = [r for r in rels if r not in reused]
    srv = serve(site)
    origin = f"http://127.0.0.1:{srv.server_address[1]}/"
    out: dict[str, list[str]] = {}
    loaded: dict[str, list[str]] = {}
    def one(b, rel: str) -> list[str]:
        seen: list[tuple[str, str]] = []
        issues = uat.run_one(b, origin + quote(rel), "site-check " + rel.replace("/", "_"), cfg, {},
                             on_request=lambda u, t: seen.append((u, t)))
        loaded[rel] = sorted(set(own_files(seen, origin)) | {rel})
        bad = runtime_violations(seen, allowed, origin, data_hosts)
        return bad + [f"UAT {i['check']}: {i['detail']}" for i in issues if i["check"] in BREAKS]
    try:
        results = dict(zip(todo, uat.parallel(one, todo, cfg.get("workers", 1))))   # several pages at once
        # a page that timed out while others loaded beside it gets one more try on its own before it's blocked
        slow = [r for r, bad in results.items() if any(b.startswith("UAT js-errors: page did not load") for b in bad)]
        if slow and cfg.get("workers", 1) > 1:
            print(f"retrying alone: {', '.join(slow)}")
            for r, new in zip(slow, uat.parallel(one, slow, 1)):   # never forget an external load pass 1 saw
                results[r] = sorted(set(new) | {b for b in results[r] if b.startswith("loaded ")})
        out.update({r: bad for r, bad in results.items() if bad})
    finally:
        srv.shutdown()
    print(f"{site.name}: opened {len(todo)} page(s) in a browser; {len(reused)} unchanged since they passed, reused")
    unseen = srv.served - {f for fs in loaded.values() for f in fs}
    if unseen or srv.hidden:   # a worker or worklet fetched files a pass can't vouch for
        print(f"{site.name}: {len(unseen)} file(s) no page's listener saw, downloads by {sorted(srv.hidden) or 'none'}; "
              "no new passes recorded")
        results = {}
    if cache is not None:
        # this site's entries are replaced (pages gone from it drop out); the other site's are kept
        mine = {f"{site.name}/{r}": record[f"{site.name}/{r}"] for r in reused}
        mine.update({f"{site.name}/{r}": {"key": keys[r], "passed_on": today.isoformat(),
                                          "files": {f: file_hash(site, f) for f in loaded.get(r, [r])}}
                     for r, bad in results.items() if not bad and recordable(site, loaded.get(r, [r]))})
        rest = {k: v for k, v in record.items() if not k.startswith(site.name + "/")}
        cache.write_text(json.dumps(dict(sorted({**rest, **mine}.items())), indent=1) + "\n")
    return out


def check(site: Path, v: Vendor, browser: bool = True, data_hosts: set[str] | None = None,
          cache: Path | None = None) -> dict[str, list[str]]:
    """Every problem that keeps this site from publishing, by page ("site_deps" = the dependency list)."""
    on_cdn = v.on_cdn()
    texts = {p.relative_to(site).as_posix(): p.read_text(errors="replace") for p in pages(site)}
    for d in v.deps:   # large deps the pages use: the CDN must still serve exactly the locked bytes
        if d["url"] in on_cdn and any(d["url"] in t or d["url"].replace("&", "&amp;") in t for t in texts.values()):
            v._ready(d)   # on failure, v.problems says why
    verified = {u: h for u, h in on_cdn.items() if u in v._bytes}
    problems: dict[str, list[str]] = {"site_deps": list(v.problems)}
    for rel, text in texts.items():
        if bad := unapproved(text, verified):      # a dep whose CDN copy changed counts as not pinned
            problems.setdefault(rel, []).extend(bad)
    if browser:
        for rel, bad in browse(site, set(verified), set(data_hosts or ()), cache).items():
            for note in sorted({b for b in bad if not blocks(b)}):
                print(f"note       {site.name}/{rel}: {note} (published anyway)")
            if bad := [b for b in bad if blocks(b)]:
                problems.setdefault(rel, []).extend(bad)
    return {k: sorted(set(b)) for k, b in problems.items() if b}


MAX_DROP = 3                     # more failing pages than this looks systemic (bad dep, flaky browser): block instead
KEEP = {"index.html"}            # never published without its front page


def drop_bad(site: Path, problems: dict[str, list[str]], max_drop: int = MAX_DROP) -> list[str]:
    """Delete every page with its own problems; the site-wide "site_deps" group can't be fixed by dropping.
    Drops nothing (so the whole site stays blocked) if the front page fails or too many pages do."""
    dropped = sorted(rel for rel in problems if rel != "site_deps" and (site / rel).is_file())
    if len(dropped) > max_drop or KEEP & set(dropped):
        return []
    for rel in dropped:
        (site / rel).unlink()
    return dropped


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="site_check.py")
    ap.add_argument("site", type=Path)
    ap.add_argument("--no-browser", action="store_true", help="markup checks only")
    ap.add_argument("--drop-bad", type=Path, metavar="LIST_FILE", help="hold back failing pages, list them here")
    a = ap.parse_args(argv)
    site, browser, drop_to = a.site, not a.no_browser, a.drop_bad
    cfg = ((yaml.safe_load((HERE / "index.yml").read_text()) or {}).get("config") or {}).get("vendor") or {}
    problems = check(site, Vendor.load(), browser=browser, data_hosts=set(cfg.get("allow_data_hosts") or []), cache=CACHE)
    if drop_to is not None:
        from unlink import unlink
        dropped = drop_bad(site, problems)
        drop_to.write_text("".join(f"{r}\n" for r in dropped))
        unlink(site, dropped)
        for rel in dropped:
            for b in problems.pop(rel):
                print(f"::warning::{site.name}/{rel} held back: {b}")
        if dropped:
            print(f"held back {len(dropped)} page(s) from {site.name}; the rest can publish")
    n = len(pages(site))
    if not problems:
        works = "pages work" if browser else "markup only, not opened in a browser"
        print(f"site check passed: {n} pages; third-party files self-hosted or pinned by hash; {works}")
        return 0
    for where, bad in problems.items():
        for b in bad:
            print(f"::error::{site.name}/{where}: {b}")
    print(f"site check FAILED for {site.name}: {len(problems)} problem group(s); this site is not published")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
