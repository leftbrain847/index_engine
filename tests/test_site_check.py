"""Integrity hashes for large CDN files, and the publish gate (tools/vendor.py + tools/site_check.py).
No network needed: fetch is faked; the browser test passes offline too."""
import sys

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
from site_check import check, runtime_violations  # noqa: E402
from vendor import Vendor, add_integrity, external_loads, lock_entry, sri, unapproved  # noqa: E402

DUCK = "https://cdn.jsdelivr.net/npm/@duckdb/duckdb-wasm@1.29.0/dist/duckdb-browser.mjs"   # a large dep
LIC = "https://cdn.jsdelivr.net/npm/@duckdb/duckdb-wasm@1.29.0/LICENSE"
BYTES = {DUCK: b"export const duck = 1;" * 100, LIC: b"MIT"}
DEP = {"name": "duckdb-wasm", "version": "1.29.0", "url": DUCK, "license": "MIT", "license_files": [LIC]}


def vendor(files=BYTES, max_bytes=10):
    fetch = lambda url, ua=None: files[url]
    return Vendor([DEP], {DUCK: lock_entry(DEP, lambda u, ua=None: BYTES[u])}, [], max_bytes, fetch)


def test_large_files_stay_on_the_cdn_with_the_locked_hash():
    v = vendor()
    out = v.rewrite(f'<script type="module" src="{DUCK}"></script>')
    assert f'src="{DUCK}" integrity="{sri(BYTES[DUCK])}" crossorigin="anonymous"' in out
    assert DUCK in v.hashed and unapproved(out, v.on_cdn()) == []


def test_cdn_serving_different_bytes_gets_no_hash_and_fails_the_gate():
    v = vendor(files={**BYTES, DUCK: b"changed upstream"})
    out = v.rewrite(f'<script src="{DUCK}"></script>')
    assert "integrity" not in out and v.problems
    assert unapproved(out, v.on_cdn())                     # the gate refuses the page


def test_existing_integrity_and_crossorigin_are_kept():
    page = f"<link rel=modulepreload href='{DUCK}' crossorigin=use-credentials integrity='sha384-old'>"
    assert add_integrity(page, DUCK, "sha384-new") == page
    page2 = f'<script src="{DUCK}" crossorigin></script>'
    assert add_integrity(page2, DUCK, "sha384-new").count("crossorigin") == 1


def test_gate_rejects_every_external_load_that_is_neither_self_hosted_nor_hashed():
    on_cdn = {DUCK: "sha384-good"}
    page = (f'<script src="{DUCK}" integrity="sha384-good" crossorigin="anonymous"></script>'   # ok
            '<script src="vendor/three/r128/three.min.js"></script>'                             # ok, local
            '<link rel="preconnect" href="https://fonts.gstatic.com">'                           # a hint, not a load
            '<a href="https://example.com/lib.js">link</a>'                                      # a link, not a load
            '<script src="https://unpkg.com/x@1/x.js"></script>'
            f'<script src="{DUCK}"></script>'                                                    # no hash
            f'<script src="{DUCK}" integrity="sha384-evil" crossorigin></script>'                # wrong hash
            '<link rel="stylesheet" href="//fonts.googleapis.com/css2?family=X">'
            '<style>@import url("https://cdn.x/a.css"); @font-face{src:url(https://cdn.x/f.woff2)}</style>'
            '<script type=module>import * as d from "https://esm.sh/d3@7";'
            f'new Worker("https://cdn.x/w.js"); import("{DUCK}")</script>')                        # dynamic + locked: ok
    bad = unapproved(page, on_cdn)
    assert len(bad) == 7, bad
    assert not any("example.com" in b or "fonts.gstatic" in b or "import " + DUCK in b for b in bad)


def test_amp_escaped_urls_are_recognised():
    page = '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=A&amp;display=swap">'
    assert external_loads(page)[0]["url"] == "https://fonts.googleapis.com/css2?family=A&display=swap"


def test_runtime_check_allows_own_site_hashed_files_and_pictures_only():
    reqs = [("http://127.0.0.1:5/vendor/x.js", "script"), (DUCK, "script"), ("https://img.x/a.png", "image"),
            ("https://cdn.x/duckdb-eh.wasm", "fetch"), ("https://api.x/data.json", "fetch"),
            ("https://cdn.jsdelivr.net/npm/lodash@4.17.21", "fetch"),            # no extension, still code
            ("https://fonts.gstatic.com/s/a/v1/a.woff2", "font")]
    assert runtime_violations(reqs, {DUCK}, "http://127.0.0.1:5/") == [
        "loaded https://api.x/data.json (fetch)", "loaded https://cdn.jsdelivr.net/npm/lodash@4.17.21 (fetch)",
        "loaded https://cdn.x/duckdb-eh.wasm (fetch)", "loaded https://fonts.gstatic.com/s/a/v1/a.woff2 (font)"]
    assert runtime_violations(reqs, {DUCK}, "http://127.0.0.1:5/", {"api.x"}) == [   # an allowed data API
        "loaded https://cdn.jsdelivr.net/npm/lodash@4.17.21 (fetch)", "loaded https://cdn.x/duckdb-eh.wasm (fetch)",
        "loaded https://fonts.gstatic.com/s/a/v1/a.woff2 (font)"]
    code = [("https://api.x/evil.js", "script"), ("https://api.x/s.css", "stylesheet"), ("https://api.x/f.woff2", "font")]
    assert runtime_violations(code, set(), "", {"api.x"}) == [   # a data host never exempts code, styles or fonts
        "loaded https://api.x/evil.js (script)", "loaded https://api.x/f.woff2 (font)", "loaded https://api.x/s.css (stylesheet)"]


def test_markup_scan_reads_tags_the_way_a_browser_does():
    page = ('<script/src=https://a.x/1.js></script>'
            '<script data-x=" src=local.js" src=https://b.x/2.js></script>'
            '<link rel=stylesheet title="a>b" href=//c.x/3.css>'
            '<svg><script href="https://d.x/4.js"/></svg>'
            '<script src="vendor/ok.js" SRC="https://e.x/5.js"></script>')          # first attribute wins
    assert sorted(l["url"] for l in external_loads(page)) == [
        "//c.x/3.css", "https://a.x/1.js", "https://b.x/2.js", "https://d.x/4.js"]


def test_published_copies_are_opened_in_a_browser_and_only_unsafe_pages_fail(tmp_path):
    site = tmp_path / "site"
    (site / "vendor/lib/1.0.0").mkdir(parents=True)
    (site / "vendor/lib/1.0.0/lib.js").write_text("window.LIB = 1;")
    good = ('<!doctype html><html><head><meta name="viewport" content="width=device-width"><title>Good</title>'
            '<script src="vendor/lib/1.0.0/lib.js"></script></head><body><h1>Works</h1>'
            '<p id=o>waiting for the library to load</p>'
            '<script>document.getElementById("o").textContent = "library " + LIB + " loaded fine";</script></body></html>')
    (site / "good.html").write_text(good)
    (site / "sub").mkdir()
    (site / "sub/index.html").write_text(good.replace("vendor/", "../vendor/"))
    # the code builds the URL, so only the browser pass can see it
    (site / "sneaky.html").write_text(good.replace("</body>", '<script>const s = document.createElement("script");'
                                                   's.src = "https://cdn" + ".invalid/x.js"; document.head.append(s);</script></body>'))
    (site / "broken.html").write_text(good.replace("vendor/lib/1.0.0/lib.js", "vendor/missing.js"))
    # loads only when tapped, and with no file extension
    (site / "tap.html").write_text(good.replace("</body>", '<button onclick="fetch(\'https://cdn.invalid/lodash@4\')'
                                                '.catch(() => {})">Load more</button></body>'))
    # a large dep whose CDN copy no longer matches the lock: its hash can't be trusted, so the page fails
    big = vendor(files={**BYTES, DUCK: b"changed upstream"})
    (site / "big.html").write_text(good.replace("</head>", f'<script type="module" src="{DUCK}" '
                                                f'integrity="{sri(BYTES[DUCK])}" crossorigin="anonymous"></script></head>'))
    problems = check(site, big)
    # security holds pages back; a page that merely breaks (a missing local file) still goes up, with a note
    assert set(problems) == {"sneaky.html", "tap.html", "big.html", "site_deps"}, problems
    assert any("cdn.invalid" in p for p in problems["sneaky.html"])
    assert not any(p.startswith("UAT ") for bad in problems.values() for p in bad)
    assert any("cdn.invalid/lodash@4" in p for p in problems["tap.html"])
    assert any("not in site_deps.yml" in p for p in problems["big.html"])
    assert "good.html" not in problems and "sub/index.html" not in problems


def test_a_page_that_times_out_in_parallel_gets_one_retry_alone(tmp_path, monkeypatch):
    import site_check
    import uat
    (tmp_path / "a.html").write_text("<p>a</p>")
    (tmp_path / "b.html").write_text("<p>b</p>")
    calls = []

    def fake_parallel(fn, items, workers, launch=None):
        calls.append((list(items), workers))
        if workers > 1:   # first pass: b times out
            return [[] if i == "a.html" else ["UAT js-errors: page did not load: Timeout"] for i in items]
        return [[] for _ in items]   # alone, it loads
    monkeypatch.setattr(uat, "parallel", fake_parallel)
    assert site_check.browse(tmp_path, set(), set()) == {}
    assert calls[1] == (["b.html"], 1)



def test_a_retry_keeps_blocking_a_page_that_fails_again_and_remembers_external_loads(tmp_path, monkeypatch):
    import site_check
    import uat
    (tmp_path / "a.html").write_text("<p>a</p>")
    (tmp_path / "b.html").write_text("<p>b</p>")
    timeout = "UAT js-errors: page did not load: Timeout"

    def fake_parallel(fn, items, workers, launch=None):
        if workers > 1:
            return [[timeout, "loaded https://evil.example/x.js (script)"] if i == "a.html" else [timeout] for i in items]
        return [[] if i == "a.html" else [timeout] for i in items]   # alone: a loads cleanly, b still fails
    monkeypatch.setattr(uat, "parallel", fake_parallel)
    out = site_check.browse(tmp_path, set(), set())
    assert out["a.html"] == ["loaded https://evil.example/x.js (script)"]   # the load it saw isn't forgotten
    assert out["b.html"] == [timeout]


def test_the_browser_pass_reopens_only_pages_that_changed_or_failed(tmp_path, monkeypatch):
    """Real browser: a recorded pass is reused while the page and every site file it loaded are unchanged."""
    import json
    from datetime import date, timedelta

    import site_check
    import uat
    site = tmp_path / "site"
    (site / "js").mkdir(parents=True)
    (site / "js/app.js").write_text("document.getElementById('o').textContent = 'app loaded and running fine';")
    page = ('<!doctype html><html><head><meta name="viewport" content="width=device-width"><title>T</title></head>'
            '<body><p id=o>waiting</p><script src="js/app.js"></script></body></html>')
    (site / "a.html").write_text(page)
    (site / "b.html").write_text(page.replace("<title>T", "<title>B"))
    (site / "bad.html").write_text(page.replace("js/app.js", "js/missing.js"))
    cache = tmp_path / "site_check_cache.json"
    cache.write_text(json.dumps({"showcase/index.html": {"key": "k", "passed_on": "2026-01-01", "files": {}}}))
    opened = []
    real = uat.parallel
    monkeypatch.setattr(uat, "parallel", lambda fn, items, w, launch=None: opened.extend(items) or real(fn, items, w, launch))
    day = date(2026, 12, 4)

    def run(today=day):
        opened.clear()
        out = site_check.browse(site, set(), set(), cache, today)
        return out, sorted(opened)

    out, first = run()
    assert first == ["a.html", "b.html", "bad.html"] and set(out) == {"bad.html"}
    rec = json.loads(cache.read_text())
    assert set(rec) == {"site/a.html", "site/b.html", "showcase/index.html"}   # failures aren't recorded; the other site's kept
    assert rec["site/a.html"]["files"].keys() == {"a.html", "js/app.js"}

    again, reopened = run()
    assert set(again) == {"bad.html"} and reopened == ["bad.html"]             # passed + unchanged: not reopened
    (site / "b.html").write_text(page.replace("<title>T", "<title>B2"))
    assert run()[1] == ["b.html", "bad.html"]                                   # its own bytes changed
    (site / "js/app.js").write_text((site / "js/app.js").read_text() + "\n// v2")
    assert run()[1] == ["a.html", "b.html", "bad.html"]                         # a file it loads changed
    assert run(day + timedelta(days=uat.REUSE_DAYS))[1] == ["a.html", "b.html", "bad.html"]   # too old
    (site / "b.html").unlink()
    run(day + timedelta(days=uat.REUSE_DAYS))
    assert "site/b.html" not in json.loads(cache.read_text())                   # pages gone from the site drop out


def test_without_a_record_file_nothing_is_cached(tmp_path, monkeypatch):
    import site_check
    import uat
    (tmp_path / "a.html").write_text("<p>a</p>")
    monkeypatch.setattr(uat, "parallel", lambda fn, items, w, launch=None: [[] for _ in items])
    assert site_check.browse(tmp_path, set(), set()) == {}
    assert not list(tmp_path.glob("*.json"))


def test_a_changed_gate_or_allowed_loads_retests_every_page(tmp_path):
    import site_check
    (tmp_path / "a.html").write_text("<p>a</p>")
    k = lambda allowed=(), hosts=(): site_check.page_key(tmp_path, "a.html", {"settle_ms": 1}, set(allowed), set(hosts))
    assert k() == k() and k() != k(allowed={"https://cdn.x/a.js"}) and k() != k(hosts={"api.x"})
    assert site_check.own_files([("http://127.0.0.1:9/", "document"), ("http://127.0.0.1:9/d/x%20y.js?v=2", "script"),
                                 ("https://cdn.x/a.js", "script")], "http://127.0.0.1:9/") == ["d/x y.js", "index.html"]


def test_a_page_that_asked_for_a_made_up_path_is_not_recorded(tmp_path):
    import site_check
    (tmp_path / "a.html").write_text("<p>a</p>")
    assert site_check.recordable(tmp_path, ["a.html"])
    assert not site_check.recordable(tmp_path, ["a.html", "plugins/index.html"])   # a directory listing, not a file


CLASSIC, MODULE = "importScripts('lib.js');", "import './lib.js';"   # what the worker or worklet pulls in


@pytest.mark.parametrize("start, worker", [
    ("navigator['service' + 'Worker'].register('w.js')", CLASSIC),   # name built up: no text search finds it
    ("new SharedWorker('w.js')", CLASSIC),
    ("CSS.paintWorklet.addModule('w.js')", MODULE),
    ("new AudioContext().audioWorklet.addModule('w.js')", MODULE),
    ("new Worker('w0.js')", CLASSIC),                                   # w0.js starts w.js: a worker inside a worker
])
def test_a_change_to_what_a_worker_or_worklet_imports_reopens_the_page(tmp_path, monkeypatch, start, worker):
    """Real browser: workers and worklets fetch files the page's request listener may never see. Either the record
    covers them, or nothing new is recorded for the site: a changed import always reopens the page."""
    from datetime import date

    import site_check
    import uat
    site = tmp_path / "site"
    site.mkdir()
    ok = '<!doctype html><title>T</title><p>plain page with enough text to not be blank</p>'
    (site / "plain.html").write_text(ok)
    (site / "w.js").write_text(worker + "\n")
    (site / "lib.js").write_text("// imported by the worker\n")
    (site / "w0.js").write_text("new Worker('w.js');\n")
    (site / "uses.html").write_text(ok + f"<script>try {{ {start} }} catch (e) {{}}</script>")
    # another page fetching the same files must not hide them (the served-vs-seen comparison alone would miss it)
    (site / "other.html").write_text(ok + "<script>fetch('w.js'); fetch('lib.js'); fetch('w0.js')</script>")
    cache, opened, real = tmp_path / "c.json", [], uat.parallel
    monkeypatch.setattr(uat, "parallel", lambda fn, items, w, launch=None: opened.extend(items) or real(fn, items, w, launch))
    site_check.browse(site, set(), set(), cache, date(2026, 12, 4))
    for f in ("w.js", "lib.js", "w0.js"):   # whichever file the listener missed, its change must reopen the page
        (site / f).write_text((site / f).read_text() + "// changed\n")
        opened.clear()
        site_check.browse(site, set(), set(), cache, date(2026, 12, 4))
        assert "uses.html" in opened, f


def test_files_served_that_no_listener_saw_record_no_new_passes(tmp_path, monkeypatch):
    import json
    from datetime import date

    import site_check
    import uat
    (tmp_path / "a.html").write_text("<p>a</p>")
    (tmp_path / "hidden.js").write_text("//")

    def fake_parallel(fn, items, workers, launch=None):
        for srv in [o for o in __import__("gc").get_objects() if isinstance(o, site_check.ThreadingHTTPServer)]:
            if getattr(srv, "served", None) is not None:
                srv.served.add("hidden.js")   # as if a worklet fetched it out of the listener's sight
        return [[] for _ in items]
    monkeypatch.setattr(uat, "parallel", fake_parallel)
    cache = tmp_path / "c.json"
    site_check.browse(tmp_path, set(), set(), cache, date(2026, 12, 4))
    assert json.loads(cache.read_text()) == {}


def test_plain_pages_still_get_recorded_in_a_real_browser(tmp_path):
    """The worker guards mustn't switch the record off for ordinary pages (e.g. a download kind they don't know)."""
    import json
    from datetime import date

    import site_check
    (tmp_path / "s").mkdir()
    (tmp_path / "s/img.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>')
    (tmp_path / "s/a.css").write_text("p{color:red}")
    (tmp_path / "s/d.json").write_text("{}")
    (tmp_path / "s/a.html").write_text('<!doctype html><title>T</title><link rel=stylesheet href=a.css>'
                                       '<p>plain page with enough text to not be blank</p><img src=img.svg>'
                                       "<iframe src=b.html></iframe><script>fetch('d.json')</script>")
    (tmp_path / "s/b.html").write_text('<!doctype html><title>B</title><p>an embedded page with plenty of text</p>')
    cache = tmp_path / "c.json"
    assert site_check.browse(tmp_path / "s", set(), set(), cache, date(2026, 12, 4)) == {}
    assert set(json.loads(cache.read_text())) == {"s/a.html", "s/b.html"}


def test_a_page_that_never_finishes_loading_is_still_watched_for_third_party_loads(tmp_path, monkeypatch):
    """Real browser. The load event never fires (an image the server holds open), so goto times out; requests the page
    makes afterwards, and on tapping a control, must still reach the publish gate."""
    import time

    import site_check
    import uat
    site = tmp_path / "site"
    site.mkdir()
    (site / "slow.html").write_text('<!doctype html><title>S</title><p>a page that takes forever to finish loading</p>'
                                    '<img src="hang.png"><button onclick="fetch(\'https://cdn.invalid/tap.js\')">Go</button>'
                                    "<script>setTimeout(() => { const s = document.createElement('script');"
                                    " s.src = 'https://cdn' + '.invalid/late.js'; document.head.append(s); }, 50)</script>")
    real_send_head = site_check._Quiet.send_head

    def hang(self):
        if self.path.endswith("hang.png"):
            time.sleep(6)   # longer than the patched goto timeout below
        return real_send_head(self)
    monkeypatch.setattr(site_check._Quiet, "send_head", hang)
    import playwright.sync_api as pw
    orig = pw.Page.goto   # uat.run_one waits 15 s for the load event; 1.5 s here
    monkeypatch.setattr(pw.Page, "goto", lambda self, url, **kw: orig(self, url, **{**kw, "timeout": 1500}))
    out = site_check.browse(site, set(), set())
    assert any("cdn.invalid/late.js" in b for b in out["slow.html"]), out
    assert any("cdn.invalid/tap.js" in b for b in out["slow.html"]), out
    assert any(b.startswith("UAT js-errors: page did not load") for b in out["slow.html"])


def _slow_goto(monkeypatch, timeout_ms=1500, url=None):
    import playwright.sync_api as pw
    orig = pw.Page.goto   # uat.run_one waits 15 s for the load event; much less here
    monkeypatch.setattr(pw.Page, "goto", lambda self, u, **kw: orig(self, url or u, **{**kw, "timeout": timeout_ms}))


def _hang_png(monkeypatch, seconds=6):
    import time

    import site_check
    real = site_check._Quiet.send_head

    def hang(self):
        if self.path.endswith("hang.png"):
            time.sleep(seconds)
        return real(self)
    monkeypatch.setattr(site_check._Quiet, "send_head", hang)


def test_a_page_stuck_in_a_loop_cannot_hang_the_publish(tmp_path, monkeypatch):
    import time

    import site_check
    (tmp_path / "loop.html").write_text('<!doctype html><title>L</title><img src="hang.png"><button>a</button>'
                                        "<script>setTimeout(() => { while (true) {} }, 100)</script>")
    _hang_png(monkeypatch)
    _slow_goto(monkeypatch)
    t0 = time.time()
    out = site_check.browse(tmp_path, set(), set())
    assert time.time() - t0 < 90, "the slow-page watch must give up on a stuck page"
    assert not any(site_check.blocks(b) for b in out.get("loop.html", []))   # broken, not unsafe: it goes up


def test_one_control_that_cant_be_tapped_doesnt_skip_the_rest(tmp_path, monkeypatch):
    import site_check
    (tmp_path / "overlay.html").write_text(
        '<!doctype html><title>O</title><img src="hang.png">'
        '<div style="position:fixed;inset:0;z-index:9"></div>'                      # covers button a only
        '<button id=a>a</button><button id=b style="position:relative;z-index:10" '
        "onclick=\"const s = document.createElement('script'); s.src = 'https://cdn.invalid/tap2.js'; document.head.append(s)\">b</button>")
    _hang_png(monkeypatch)
    _slow_goto(monkeypatch)
    out = site_check.browse(tmp_path, set(), set())
    assert any("cdn.invalid/tap2.js" in b and site_check.blocks(b) for b in out["overlay.html"]), out


def test_a_page_the_browser_never_showed_is_held_back(tmp_path, monkeypatch):
    import site_check
    (tmp_path / "c.html").write_text("<p>c</p>")
    _slow_goto(monkeypatch, url="chrome://crash")   # the renderer dies: nothing on the page could be checked
    out = site_check.browse(tmp_path, set(), set())
    assert any(b.startswith("UAT unverified:") and site_check.blocks(b) for b in out["c.html"]), out


def test_a_slow_page_that_crashes_while_watched_is_held_back(tmp_path, monkeypatch):
    """Real browser: the renderer dies during the slow-page watch, so a load it would make later is never seen."""
    import subprocess

    import site_check
    import uat
    (tmp_path / "s.html").write_text('<!doctype html><title>S</title><img src="hang.png"><p>slow page</p>'
                                     "<script>setTimeout(() => { const s = document.createElement('script');"
                                     " s.src = 'https://cdn.invalid/late.js'; document.head.append(s); }, 2500)</script>")
    _hang_png(monkeypatch)
    _slow_goto(monkeypatch)
    real_watch = uat.watch_slow_page

    def crash_then_watch(page, cfg):
        subprocess.run(["pkill", "-9", "-f", "--", "--type=renderer"], check=False)   # this test's browser is the only one
        real_watch(page, cfg)
    monkeypatch.setattr(uat, "watch_slow_page", crash_then_watch)
    out = site_check.browse(tmp_path, set(), set())
    assert any(b.startswith("UAT unverified:") and site_check.blocks(b) for b in out["s.html"]), out
