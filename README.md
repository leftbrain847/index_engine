# index_engine

The engine behind J's project index: it scans his GitHub repos, grades them against `rubric.yml`, builds the Command Center page, and publishes the public homepage.

## How it's split
- **This repo (public): code.** Scanner, grader, page builders, tests and workflows.
- **`index` (private): data.** The real `index.yml` (projects, notes, homepage tiles, sprint log), the generated reports and findings, and day snapshots. The nightly refresh reads it and writes its results back to it.
- **Demo data here.** `index.yml` and `findings.json` at the root are made up, so the tests and local dry runs work without private data. The `config:` block in `index.yml` mirrors the real settings.

## Test
```
pip install -r requirements-ci.txt
python -m playwright install chromium
pytest -q
```
CI runs this on every PR and after each merge to `main`.

## Dry run (made-up repos, nothing pushed)
```
python tools/fixture_scan.py /tmp/scan && tools/dry_run.sh /tmp/scan
```

## Did today's sprint day land?
```
python tools/check_day.py OWNER/REPO --project "Project" --public
```
Runs the refresh's own discovery on a fresh clone of the repo's default branch. `OK` (exit 0) means tonight's refresh will find the day; `NOT FOUND` means the snapshot is still only in a PR or branch, and it prints the time left before the day locks at midnight ET. Run it after merging a sprint day's PR, before calling the day done.

## Nightly refresh
Added in a follow-up PR: a scheduled workflow that checks out `index`, runs the engine, commits the results back to `index`, and publishes the homepage.

## Work lists (the To do tab)
`work_lists.py` reads hand-kept JSON lists from one of your repos (`config.work_lists` in `index.yml`) and shows them on the Command Center. Items can carry any facts; its header says which few get special treatment. Name an item's branch after its ID and it shows as in progress instead of also landing in the queue.
```yaml
work_lists:
  repo: demo_lists
  lists:
    - {file: plans.json, title: Outstanding}
```

## Contributing
Outside PRs are welcome, but their workflow runs wait for the owner's approval and they are never merged automatically.
