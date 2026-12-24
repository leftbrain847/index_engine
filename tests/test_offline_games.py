"""One-game offline copies: which builds get a button, what the worker answers, and the whole trip in a browser."""
import functools
import json
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import build_showcase as bs  # noqa: E402

BASE = "https://me.github.io/sprint/"


def entry(key, href, day=None):
    return {"key": key, "title": key.title(), "sprint_href": href, "href": BASE + href, **({"day": {"href": BASE + day}} if day else {})}


def test_only_published_self_contained_builds_get_a_button(tmp_path, capsys):
    (tmp_path / "a-latest.html").write_text('<img src="data:x"><a href="other.html">x</a><script>1</script>')
    (tmp_path / "b.html").write_text('<script src="vendor/three.js"></script>')
    (tmp_path / "e.html").write_text('<script src="https://cdn.x/three.js"></script>')
    es = [entry("a", "a-latest.html", "a.html"), entry("b", "b.html"), entry("c", "gone.html"), entry("e", "e.html"),
          {"key": "d", "title": "D", "sprint_href": "https://x.io/d.html", "href": "https://x.io/d.html"}]
    got = bs.offline_games(["a", "a", "b", "c", "d", "e", "nope"], es, tmp_path, BASE)
    assert [(g["key"], g["url"], g["day"]) for g in got] == [("a", "/sprint/a-latest.html", "/sprint/a.html")]
    assert capsys.readouterr().out.count("::warning::") == 5
    v = got[0]["version"]
    (tmp_path / "a-latest.html").write_text("new")
    assert bs.offline_games(["a"], es, tmp_path, BASE)[0]["version"] != v
    assert bs.offline_games(["a"], es, None, BASE) == []


def test_the_tiles_the_refresh_builds_get_their_buttons(tmp_path):
    """Through sprint_builds and attach_days, the way main() does it: a -latest page, a day build, a site of its own."""
    rows = [{"project": "Aa", "repo": "aa", "date": "2026-12-02", "href": "aa-latest.html", "day_href": "aa.html", "current": True},
            {"project": "Bb", "repo": "bb", "date": "2026-12-23", "href": "bb.html", "day_href": "bb.html", "current": False},
            {"project": "Cc", "repo": "cc", "date": "2026-12-20", "href": "https://me.github.io/cc/", "day_href": "cc.html", "current": True}]
    for f in ("aa-latest", "aa", "bb", "cc"):
        (tmp_path / f"{f}.html").write_text(f)
    tiles, _ = bs.sprint_builds(rows, [], [], {}, "me", BASE)
    bs.attach_days(tiles, bs.day_links(rows, BASE))
    for base in (BASE, BASE.rstrip("/")):
        got = bs.offline_games(("aa", "bb", "cc"), tiles, tmp_path, base)
        assert [(g["title"], g["url"]) for g in got] == [("Aa", "/sprint/aa-latest.html"), ("Bb", "/sprint/bb.html"),
                                                         ("Cc (Dec 20 build)", "/sprint/cc.html")]


@pytest.mark.parametrize("bad", [5, True, None, "a", {"a": 1}, [{"a": 1}, ["a"], None]])
def test_a_bad_setting_means_no_buttons_not_a_failed_refresh(bad, tmp_path):
    (tmp_path / "a.html").write_text("a")
    assert bs.offline_games(bad, [entry("a", "a.html")], tmp_path, BASE) == []


def test_worker_answers_for_listed_games_only_and_the_caches_stay_apart():
    sw = bs.service_worker(["./"], [{"files": ["/sprint/a-latest.html", "./", "builds/a/"], "day": "/sprint/a.html"},
                                     {"files": ["/sprint/b.html"], "day": ""}])
    paths = json.loads(sw.split("new Set(")[1].split(")")[0])
    assert paths == ["/", "/builds/a/", "/index.html", "/sprint/a-latest.html", "/sprint/a.html", "/sprint/b.html"]
    assert not bs.OFFLINE["game_prefix"].startswith(bs.OFFLINE["cache_prefix"])


def test_kill_switch_removes_saved_games_too(monkeypatch):
    monkeypatch.setitem(bs.OFFLINE, "enabled", False)
    sw = bs.service_worker(["./"], [])
    assert bs.OFFLINE["game_prefix"] in sw and bs.OFFLINE["cache_prefix"] in sw and "unregister" in sw


@pytest.fixture
def site(tmp_path):
    """A built site in miniature, served over http: homepage, one build page, one game it can save, one it can't."""
    (tmp_path / "sprint").mkdir()
    (tmp_path / "builds/a").mkdir(parents=True)
    (tmp_path / "sprint/a.html").write_text("<title>game one</title>")
    (tmp_path / "sprint/other.html").write_text("<title>other</title>")
    (tmp_path / "builds/a/index.html").write_text("<title>case</title>")
    es = [entry("a", "a.html")]

    def build():
        games = [{**g, "files": bs.game_files(g, tmp_path)} for g in bs.offline_games(["a"], es, tmp_path / "sprint", BASE)]
        (tmp_path / "index.html").write_text(bs.render([], {}, {"title": "Home"}, "Dec 23", games=games))
        man = {"version": "1", "files": ["./"], "games": games}
        (tmp_path / "offline.json").write_text(json.dumps(man))
        (tmp_path / "sw.js").write_text(bs.service_worker(man["files"], games))

    build()

    class Quiet(SimpleHTTPRequestHandler):
        drop = ""   # a path whose connection breaks, as on a bad signal

        def do_GET(self):
            if self.drop and self.path.startswith(self.drop):
                self.close_connection = True
                return self.connection.close()
            super().do_GET()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield tmp_path, f"http://127.0.0.1:{srv.server_port}/", build, Quiet
    srv.shutdown()


def test_save_one_game_then_open_it_with_no_network(site):
    from playwright.sync_api import Error, sync_playwright
    root, url, build, server = site
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        page = ctx.new_page()
        ready = "document.getElementById('offline-games-s').textContent.includes('ready offline')"
        page.goto(url)
        btn = page.locator("[data-game=a]")
        assert btn.inner_text() == "Save A offline"
        btn.click()
        page.wait_for_function(ready)
        page.wait_for_function("navigator.serviceWorker.controller")
        ctx.set_offline(True)
        for path, title in (("", "Home"), ("builds/a/", "case"), ("sprint/a.html", "game one")):
            page.goto(url + path)
            assert page.title() == title
        with pytest.raises(Error):   # a game nobody saved still fails, as before
            page.goto(url + "sprint/other.html")
        ctx.set_offline(False)
        # the big download replaces only its own copies
        page.goto(url)
        page.click("#offline")
        page.wait_for_function("document.getElementById('offline-s').textContent.startsWith('Saved')")
        assert len(page.evaluate("caches.keys()")) == 2
        # a new version of the game: the button offers it, a failed update keeps the old copy, a good one replaces it
        (root / "sprint/a.html").write_text("<title>game two</title>")
        build()
        page.goto(url)
        page.wait_for_function("document.querySelector('[data-game=a]').textContent === 'Update A'")
        (root / "builds/a").rename(root / "gone")   # one of its files is missing (the folder too, or the test server lists it)
        btn.click()
        page.wait_for_function("document.getElementById('offline-games-s').textContent.startsWith(\"Couldn't save\")")
        assert len(page.evaluate("caches.keys()")) == 2
        (root / "gone").rename(root / "builds/a")
        # a connection that breaks: the worker must not pass the old game off as the new one
        server.drop = "/sprint/a.html"
        btn.click()
        page.wait_for_function("document.getElementById('offline-games-s').textContent.startsWith('Saving')")
        page.wait_for_function("!document.querySelector('[data-game=a]').disabled")
        assert page.inner_text("#offline-games-s").startswith("Couldn't save") and btn.inner_text() == "Update A"
        server.drop = ""
        btn.click()
        page.wait_for_function(ready)
        assert len(page.evaluate("caches.keys()")) == 2
        ctx.set_offline(True)
        page.goto(url + "sprint/a.html")
        assert page.title() == "game two"
        b.close()
