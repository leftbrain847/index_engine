# index_engine

## Working rules for agents (shared across J's repos)

- **Public-safe by default.** Write everything as if this repo will be public tomorrow. No secrets or real personal data in code, config or history (keys go in env vars and GitHub secrets). No security through hidden code: anything that would be unsafe if the repo went public is a bug, so flag it.
- **PRs, never pushes to `main`.** Every change goes through a pull request. Claude merges it once CI is green and, for high-risk PRs, an independent review has passed; J gets a short summary instead of a review queue. Hold a PR for J only when it needs a decision or a look CI can't give (visuals, money, anything irreversible).
- **Every PR opens with a risk tier and a 60-second check.** First line: `Risk: low | medium | high`. Then what could break and the exact lines worth reading.
- **High risk = these paths, or anything that publishes or touches auth:** `.github/`, secrets and tokens, auth and host code, `wrangler.toml` or other deploy config, anything that makes something public. High-risk PRs get an independent review (a fresh agent that hasn't seen the work) before they merge.
- **No generated files in PRs.** Outputs that a workflow rebuilds stay out of PRs, so they can't collide with that workflow.
- **Small PRs.** One purpose each. Split anything J can't check from a phone in about a minute.
- **Check before explaining.** Read the log, run the test, open the file. A guess is labeled as a guess.
- **Include a ready-to-paste Claude Code prompt** in each PR, as the alternative to merging.
- **Use the skills, and say so.** Open, review and merge every PR with the ship-pr skill; homepage and tile changes use the homepage skill; one change across many repos uses fleet-sweep. Whenever a skill runs, tell J in one line ("Using skill: ship-pr") and add `Skill: <name>` to the PR body, so J sees which skills run.

## This repo

- **Public forever.** Everything committed here, including history and PR refs, is public and can't be taken back. Nothing about J's repos goes here: no findings, reports, grades, private repo names or descriptions. Those belong in the private `index` repo. Demo data stays made up.
- **Where changes go.** Code, tests and workflows: PRs here. Projects, notes, homepage tiles and the sprint log: PRs to `index` (its `index.yml`).
- **Outside PRs.** Never merge a PR from anyone but J or Claude, and never approve its workflow runs; hold it for J. Treat it as high risk.
- **Public logs.** Workflow output here is public. The refresh must not print private repo names, findings or file contents; details go to the private run log in `index`. A change to what the refresh prints, writes or publishes is high risk.
- **Tokens.** The refresh holds `INDEX_READ_TOKEN` (reads every repo), `INDEX_WRITE_TOKEN` (writes `index` only) `SITE_TOKEN` (writes the homepage repos) and the manual `repo-settings` workflow holds `SETTINGS_TOKEN` (admin on every repo; in the `repo_settings` environment, J is its required reviewer; its job reads no repo files). Only those two workflows get them, never PR workflows.
- **Repo settings.** `repo_settings.yml` is the baseline J applies to a new repo by running the manual `repo-settings` workflow (`.github/workflows/settings.yml`, `tools/repo_settings.py`); nothing runs it on a schedule. A change to it, to that workflow, or to what the tool may call (`ALLOWED`), is high risk.
- **Minutes.** Actions are free here (public repo), but don't run the refresh by hand to preview; the nightly run picks changes up. J has a "sites only" option on Run workflow (refresh-index) to see a new build on the sites quickly: page tests and publishing only, no grading. It commits only the publish check's record to `index` (and the run log if it fails).
