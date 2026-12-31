"""The To do tab: free-form lists read from one repo, shown once, never reported twice. All data here is made up."""
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import build_artifact as ba  # noqa: E402
import work_lists as wl  # noqa: E402
from fixture_scan import bare_repo  # noqa: E402

PLANS = {
    "first_thing": {"what": "Do the first thing", "repo": "demo_game", "status": "ready", "when": "anytime", "after": [],
                    "brief": "first.md", "added": "2026-01-02"},
    "second_thing": {"what": "Then the second", "repo": "demo_game", "status": "ready", "after": ["first_thing"]},
    "third_thing": {"what": "Someday", "status": "waiting", "mood": "curious", "size": {"hours": 3}, "links": ["a", "b"]},
    "old_thing": {"what": "Already done", "status": "done"},
    "bare_thing": {},
}
IDEAS = {
    "space_golf": {"what": "Golf on the moon", "repo": "space_golf", "status": "picked", "added": "2026-01-05", "score": 7},
    "no_status": {"what": "An idea with its own facts", "vibe": "https://example.com/vibe", "comment": "<!-- <script> here", "brief": ["odd"], "evil": "<img src=x onerror=alert(1)></script>"},
}


def cfg(**kw):
    lists = [{"file": "plans.json", "title": "Outstanding"}, {"file": "ideas.json", "title": "New builds"}]
    return {"config": {"owner": "someone", "work_lists": {"repo": "demo_lists", "lists": lists, **kw}}}


@pytest.fixture
def scan(tmp_path):
    def make(plans=json.dumps(PLANS), ideas=json.dumps(IDEAS)):
        bare_repo(tmp_path, "demo_lists", {"plans.json": plans, "ideas.json": ideas})
        return tmp_path
    return make


def finding(check="unmerged-active", repo="demo_game", branch="first_thing"):
    return SimpleNamespace(check=check, repo=repo, evidence=[branch], code=f"{check}:{repo}:{branch}")


def started(item, branch, file="plans.json"):
    return [{"claimed": {"file": file, "id": item}, "evidence": [branch]}, {"claimed": None, "evidence": []}]


def by_id(view):
    return {it["id"]: it for li in view["lists"] for it in li["items"]}


def test_off_without_a_repo():
    assert wl.read({}, None) == [] and wl.view({"config": {}}, None, [], []) is None
    assert wl.view(cfg(enabled=False), None, [], []) is None
    assert wl.claim({}, None, [finding()], []) == {}


def test_any_facts_pass_through_untouched(scan):
    got = by_id(wl.view(cfg(), scan(), [], []))
    assert {i: it["facts"] for i, it in got.items()} == {**PLANS, **IDEAS}


def test_states(scan):
    got = by_id(wl.view(cfg(), scan(), [], started("third_thing", "claude/third_thing")))
    assert {i: it["state"] for i, it in got.items()} == {
        "first_thing": "ready", "second_thing": "open", "third_thing": "started", "old_thing": "finished",
        "bare_thing": "open", "space_golf": "open", "no_status": "open"}
    assert got["second_thing"]["blocked"] == ["first_thing"]
    assert got["third_thing"]["label"] == "Later"          # "waiting" would read like "Waiting on you"


def test_start_prompt_and_brief(scan):
    got = by_id(wl.view(cfg(), scan(), [], []))
    assert got["first_thing"]["prompt"] == "In someone/demo_lists, read first.md and do it."
    assert got["first_thing"]["brief"] == "https://github.com/someone/demo_lists/blob/HEAD/first.md"
    assert got["bare_thing"]["prompt"] == "In someone/demo_lists, read item bare_thing in plans.json and do it."
    for bad in ("javascript:alert(1)", "../../other/file.md", "/etc/x", 'x"y.md', "http://example.com/x", 5, None):
        v = wl.view(cfg(), None, [], [])   # no scan: notes only, still a view
        assert all(li["note"] for li in v["lists"])
        assert not (wl.HTTPS.fullmatch(wl.text(bad)) or wl.PATH.fullmatch(wl.text(bad)))


def test_built_comes_from_the_sprint_log(scan):
    s = scan()
    day = lambda d, repo="space_golf": {"date": d, "repo": repo}
    state = lambda sprint: by_id(wl.view(cfg(), s, sprint, []))["space_golf"]
    assert state([day("2026-01-04")])["state"] == "open"                    # built before the idea was added
    assert state([day("2026-01-06", "other")])["state"] == "open"
    got = state([day("2026-01-08"), day("2026-01-06")])
    assert (got["state"], got["built"], got["label"]) == ("finished", "2026-01-06", "Built")
    ready = by_id(wl.view(cfg(), s, [day("2026-01-08", "demo_game")], []))["first_thing"]
    assert ready["state"] == "ready"                                        # only picked items turn into built


def test_an_items_branch_is_claimed_and_nothing_else(scan):
    s = scan()
    mine = [finding(), finding(branch="claude/first_thing"), finding(branch="first_thing_2")]
    others = [finding(check="unmerged-stale"), finding(repo="other"), finding(branch="first_thing_else"), finding(branch="not_first_thing"),
              finding(branch="a/b/first_thing"), finding(branch="first_thing_2026"), finding(branch="old_thing"), finding(check="no-tests")]
    assert wl.claim(cfg(), s, mine + others, []) == {f.code: {"file": "plans.json", "id": "first_thing"} for f in mine}


def test_a_built_idea_claims_nothing_and_blocks_nothing(tmp_path):
    ideas = {"golf": {"repo": "golf", "status": "picked", "added": "2026-01-05"}, "next": {"status": "ready", "after": ["golf"]}}
    bare_repo(tmp_path, "demo_lists", {"plans.json": "{}", "ideas.json": json.dumps(ideas)})
    built, f = [{"date": "2026-01-06", "repo": "golf"}], finding(repo="golf", branch="golf_2")
    assert list(wl.claim(cfg(), tmp_path, [f], [])) == [f.code] and wl.claim(cfg(), tmp_path, [f], built) == {}
    assert by_id(wl.view(cfg(), tmp_path, [], []))["next"]["blocked"] == ["golf"]
    assert by_id(wl.view(cfg(), tmp_path, built, []))["next"]["state"] == "ready"


def test_a_claimed_branch_leaves_the_queue_but_keeps_its_record(tmp_path):
    """Through control.py itself: out of Queue and Lost work; still graded, and an approval survives."""
    import subprocess
    root, scan, work = tmp_path / "engine", tmp_path / "scan", tmp_path / "work"
    shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    scan.mkdir()
    git = lambda *a: subprocess.run(["git", "-C", str(work), "-c", "user.name=f", "-c", "user.email=f@example.com", *a], check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    for n in range(4):
        git("commit", "-q", "--allow-empty", "-m", f"m{n}")
    for b in ("first_thing", "something_else"):
        git("checkout", "-q", "-b", b, "main"); git("commit", "-q", "--allow-empty", "-m", b)
    git("checkout", "-q", "main")
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(scan / "demo_game.git")], check=True)
    bare_repo(scan, "demo_lists", {"plans.json": json.dumps(PLANS), "ideas.json": "{}"})
    import yaml
    conf = yaml.safe_load((root / "index.yml").read_text())

    def run(on):
        conf["config"].pop("work_lists", None)
        if on:
            conf["config"]["work_lists"] = cfg()["config"]["work_lists"]
        (root / "index.yml").write_text(yaml.safe_dump(conf))
        (root / "deps.py").write_text("def check(*a):\n    return []\n")      # no network
        subprocess.run([sys.executable, "control.py", str(scan)], cwd=root, check=True, capture_output=True)
        data = json.loads((root / "findings.json").read_text())
        return data, {f["evidence"][0]: f for f in data["findings"] if f["check"] == "unmerged-active"}

    before, off = run(False)
    code = off["first_thing"]["code"]
    _, open_ = run(True)
    assert off["first_thing"]["in_queue"] and not open_["first_thing"]["in_queue"] and open_["something_else"]["in_queue"]
    queue = (root / "control" / "queue.md").read_text()
    assert code not in queue and open_["something_else"]["code"] in queue
    tasks = yaml.safe_load((root / "tasks.yml").read_text())
    tasks["decisions"][code]["status"] = "approved"
    (root / "tasks.yml").write_text(yaml.safe_dump(tasks))
    after, on = run(True)
    assert on["first_thing"]["claimed"] == {"file": "plans.json", "id": "first_thing"} and not on["first_thing"]["in_queue"]
    assert on["something_else"]["claimed"] is None
    assert on["first_thing"]["status"] == "approved" and after["grades"]["demo_game"] == before["grades"]["demo_game"]
    lost = (root / "control" / "lost-work.md").read_text()
    assert "something_else" in lost and "first_thing" not in lost


BAD = [None, 5, True, "x", [], {}, [None], [5], {"a": None}, -1]


@pytest.mark.parametrize("key", list(wl.DEFAULTS))
def test_bad_settings_never_stop_the_build(scan, key):
    s = scan()
    for v in BAD:
        c = cfg(**{key: v})
        wl.claim(c, s, [finding()], [])
        json.dumps(wl.view(c, s, [], []))
    assert wl.view({"config": {"work_lists": "x"}}, s, [], []) is None


def test_no_usable_lists_says_so_and_one_word_is_a_list(scan):
    assert "no usable lists" in wl.read(cfg(lists="plans.json"), scan())[0]["note"]
    assert wl.config(cfg(hide="done"))["hide"] == ["done"]


@pytest.mark.parametrize("key", ["what", "repo", "status", "when", "after", "brief", "added"])
def test_any_type_in_any_fact(tmp_path, key):
    odd = {f"i{n}": {"what": "x", "status": "picked", "added": "2026-01-01", key: v} for n, v in enumerate([*BAD, 1.5, {"x": [1, {"y": 2}]}])}
    bare_repo(tmp_path, "demo_lists", {"plans.json": json.dumps(odd), "ideas.json": "{}"})
    wl.claim(cfg(), tmp_path, [finding()], [{"date": "2026-01-02", "repo": "x"}])
    got = by_id(wl.view(cfg(), tmp_path, [{"date": "2026-01-02", "repo": "x"}], []))
    assert {i: it["facts"] for i, it in got.items()} == odd


def test_same_id_in_two_lists_stays_two_items(tmp_path):
    bare_repo(tmp_path, "demo_lists", {"plans.json": json.dumps({"a": {"repo": "one"}}), "ideas.json": json.dumps({"a": {"repo": "two"}})})
    got = wl.claim(cfg(), tmp_path, [finding(repo="two", branch="a")], [])
    assert list(got.values()) == [{"file": "ideas.json", "id": "a"}]
    plans, ideas = wl.view(cfg(), tmp_path, [], started("a", "a", "ideas.json"))["lists"]
    assert (plans["items"][0]["state"], ideas["items"][0]["state"]) == ("open", "started")
    assert plans["items"][0]["key"] != ideas["items"][0]["key"]


def test_the_closest_id_gets_the_branch_and_after_reaches_other_lists(tmp_path):
    plans = {"a": {"repo": "r"}, "a_2": {"repo": "r"}, "w": {"status": "ready", "after": "idea"}, "n": {"status": "ready", "after": 1}}
    for name, status in (("open", "idea"), ("done", "built")):
        scan = tmp_path / name
        scan.mkdir()
        bare_repo(scan, "demo_lists", {"plans.json": json.dumps(plans), "ideas.json": json.dumps({"idea": {"status": status}})})
        got = by_id(wl.view(cfg(), scan, [], []))
        assert (got["w"]["state"], got["n"]["state"]) == ("ready" if status == "built" else "open", "open")
    claims = wl.claim(cfg(), scan, [finding(repo="r", branch=b) for b in ("a", "a_2", "a_3")], [])
    assert [c["id"] for c in claims.values()] == ["a", "a_2", "a"]


@pytest.mark.parametrize("bad", [{"repo": "x" * 300}, {"repo": "a\0b"}, *({"lists": [{"file": f}]} for f in ("a\0b", "\ud800", "x" * 200000, "../x"))])
def test_unusable_names_never_stop_the_build(scan, bad):
    s = scan()
    wl.claim(cfg(**bad), s, [finding()], [])
    wl.view(cfg(**bad), s, [], [])


def test_absurd_nesting_is_a_note(scan):
    plans, _ = wl.read(cfg(), scan(plans='{"a": {"x": ' + "[" * 800 + "]" * 800 + "}}"))
    assert plans["items"] == [] and "nested" in plans["note"]


def test_an_id_used_twice_in_a_file_is_noted(scan):
    plans, _ = wl.read(cfg(), scan(plans='{"a": {"what": "1"}, "a": {"what": "2"}}'))
    assert "1 skipped (ID used twice)" in plans["note"]


@pytest.mark.parametrize("raw", ["{", "5", '"x"', "[" * 100000])
def test_a_bad_file_is_a_note_not_a_crash(scan, raw):
    plans, ideas = wl.read(cfg(), scan(plans=raw))
    assert plans["items"] == [] and "couldn't be read" in plans["note"]
    assert len(ideas["items"]) == 2 and ideas["note"] is None


def test_odd_items_are_counted_and_an_array_works(scan):
    plans, _ = wl.read(cfg(), scan(plans=json.dumps([{"id": "a", "what": "A"}, "junk", {"what": "no id"}])))
    assert plans["items"] == [{"id": "a", "facts": {"what": "A"}}] and "2 skipped (no ID" in plans["note"]


def test_missing_too_big_and_fork(scan):
    s = scan()
    assert "no such file" in wl.read(cfg(lists=[{"file": "nope.json"}]), s)[0]["note"]
    assert "over 10 bytes" in wl.read(cfg(max_bytes=10), s)[0]["note"]
    (s / "forks.txt").write_text("demo_lists\n")
    assert "fork" in wl.read(cfg(), s)[0]["note"]


def page_html(view):
    return ba.TEMPLATE.read_text().replace(ba.PLACEHOLDER, ba.embed({**ba.build_data(), "work_lists": view}))


@pytest.mark.skipif(not shutil.which("chromium") and not shutil.which("google-chrome")
                    and not Path.home().joinpath(".cache/ms-playwright").exists(), reason="no browser")
def test_the_tab_on_a_phone(scan, tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    html = page_html(wl.view(cfg(), scan(), [], started("third_thing", "claude/third_thing")))
    assert len(re.findall("</script>", html)) == 1
    with pw.sync_playwright() as p:
        exe = shutil.which("google-chrome")
        browser = p.chromium.launch(**({"executable_path": exe} if exe else {}))
        errors = []

        def load(name, text):
            (tmp_path / name).write_text(text)
            page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("https://fonts.**", lambda r: r.fulfill(status=200, body=""))
            page.goto((tmp_path / name).as_uri())
            return page

        page = load("on.html", html)
        ids = lambda: page.eval_on_selector_all("[data-todo]", "els => els.map(e => e.dataset.todo)")
        assert ids() == ["first_thing"]                                     # Now: ready items only
        page.click("nav button[data-tab=todo]")
        assert page.inner_text("nav button[data-tab=todo] .n") == "6"
        assert ids() == ["third_thing", "first_thing", "second_thing", "bare_thing", "old_thing", "space_golf", "no_status"]
        page.eval_on_selector_all("details", "els => els.forEach(e => e.open = true)")
        text = page.inner_text("#view")
        for want in ("In progress", "mood", "curious", '{"hours":3}', "a, b", "score", "<img src=x", "<!-- <script> here", "odd", "bare_thing"):
            assert want in text                                             # unknown facts show, markup stays text
        assert page.locator("#view img").count() == 0
        assert page.locator('a[href="https://example.com/vibe"]').count() == 1
        assert page.evaluate("document.documentElement.scrollWidth") <= 392
        assert min(page.eval_on_selector_all(".btn", "els => els.filter(b => b.offsetParent).map(b => b.getBoundingClientRect().height)")) >= 44

        # Lost work leaves out a claimed branch
        base = {"check": "unmerged-active", "category": "lost-work", "severity": "medium", "status": "open", "in_queue": False, "title": "t",
                "why": "w", "prompt": "p", "detail": "", "evidence": [], "due_in": None, "age": 0, "overdue": False}
        lost = [{**base, "code": "c1", "id": "c1", "repo": "seen_repo"}, {**base, "code": "c2", "id": "c2", "repo": "claimed_repo", "claimed": {"file": "f", "id": "i"}}]
        page = load("lost.html", ba.TEMPLATE.read_text().replace(ba.PLACEHOLDER, ba.embed({**ba.build_data(), "findings": lost})))
        page.click("nav button[data-tab=lost]")
        shown = page.text_content("#view")
        assert "seen_repo" in shown and "claimed_repo" not in shown

        page = load("off.html", page_html(None))
        assert page.locator("nav button[data-tab=todo]").count() == 0
        assert errors == []
        browser.close()
