# Working on this repo

This page is for anyone who builds on this repo, a person or a coding agent of any make. It
lists the rules the project works to, each with its reason and the place it is checked. Read it
before the first change.

- Setup, the build and the release workflow: [BUILDING.md](BUILDING.md).
- Changing the in-app help and the generated docs: [docs/dev/editing-help.md](docs/dev/editing-help.md).

The maintainer owns the repo and approves every item, merge and release. Work is tracked on the
maintainer's build board as items with stable ids, such as DBT-05; a PR title starts with its id.
The rule ids below (A1, B3, C6 and so on) are stable too, and build briefs cite them. A few ids are
not on this page: those rules apply only to the maintainer's own PC and reach a builder with each
brief.

## 1. Testing

- **A1. Every fix ships negative tests.** Assert that the wrong behaviour does not happen, not only
  that the fixed path works. At least one new test fails on the old code.
  *Why:* a test of the fixed path alone lets the same defect come back by another route.
  *Checked:* at review; the hand-back shows the new tests failing on the old code (S3).
- **A2. A failing placeholder beats a plausible guess.** Where a value or a wording is not known,
  write a marked TODO and a guard test that fails, never a guessed value or text that passes.
  *Why:* a guess that passes hides the fact that nobody knew.
  *Example:* the skill scaffold's TODO marker, which
  tests/test_help_coverage.py::test_no_skill_ships_a_scaffold_marker fails on.
- **A3. A parser plan needs a real input specimen first.** Builders get synthetic fixtures modelled
  on a specimen the maintainer has checked.
  *Why:* writing an assumption about a file layout down is the failure, not the cure: a parser
  built on it passes its own tests and fails on the real file.
- **A4. CI is never green over zero tests.** pytest exit codes 2 to 5 fail the run; no
  continue-on-error around a test step; no module-level sys.exit in a test file.
  *Why:* in August a module-level sys.exit stopped pytest at collection and CI reported success
  over zero tests.
  *Checked:* ci.yml, step "Run tests (non-build-time-only)".
  *Exception:* continue-on-error on the step "Lock file is in sync with requirements.txt", which
  only reports (see R-14).
- **A5. Before every push, run the full CI test selection locally in the build environment:**
  Python 3.13 installed from the lock (BUILDING.md), never whichever Python is first on PATH.
  From the repo root: `cd src`, then `python -m pytest ../tests/` with that environment's python
  (CI also sets PASK_REQUIRE_QPDF=1, so the qpdf tests cannot skip there).
  *Why:* a newer Python on PATH fails three tests on its own, and the lock environment is the one
  CI tests. A red CI run also emails the maintainer.
- **A6. A test that stands in for a shell command must win whichever bash runs it,** and must pass
  in the local Windows run (A5).
  *Why:* Git for Windows' bash puts /usr/bin first on PATH, so a stand-in placed on PATH is
  shadowed and the real command runs. There is no Windows test job in CI; the A5 run is the
  Windows run.
- **A7. Test data is made up.** Fixtures are generated (reportlab and xlwt are in the test
  dependencies for this) or written by hand, never copied or adapted from a real statement, book
  or return.
  *Why:* the repo is public and its history is permanent, so whatever is in a fixture is
  published for good.
- **A8. A guard is never weakened to get a change through.** No skip, xfail, deletion or loosened
  assertion in a guard test, and no new entry in an allow, ignore or exception list, without the
  maintainer's go.
  *Why:* a guard that gives way when it fails guards nothing. On 6 Dec a lock update failed a CI
  check; the fix was a newer pin in its own PR, not an exception that let it pass.
- **R-1. Test files do not edit sys.path;** pytest's pythonpath setting in pyproject.toml does.
  *Why:* an edit carries over into other tests and hides module-name clashes.
  *Checked:* tests/test_dbt01_test_path_guard.py. Its ALLOWED table lists the edits that remain,
  each with its reason. A new entry needs the maintainer's go (A8).
- **R-2. Importing the web UI starts no background network probe under test.**
  *Why:* the probe would reach the network from inside the test run.
  *Checked:* tests/conftest.py sets PASK_NO_BACKGROUND_PROBE=1.
- **R-3. Tests leave nothing behind** in the repo or the system temp folder.
  *Why:* a test once wrote a rules file into the shipped template settings (LEG-12).
  *Checked:* tests/conftest.py.
- **R-4. A test that reads real local sample files carries the local_samples marker** and never
  runs in CI.
  *Why:* those files are not in the repo.
- **R-5. Review tabs accept a file only from a known folder;** a test that needs a temporary
  folder opts in through tests/conftest.py.
  *Why:* a review tab shows what a run produced, from the run's own folders. A test registers its
  folder instead of widening the rule for everyone.
- **R-12. Browser-render tests may not skip silently in CI.**
  *Why:* a skip is green, so a missing browser or package would hide these tests.
  *Checked:* ci.yml, step "Browser-render tests ran". *Exception:* the "no profile to check"
  skips, which are skips by design.

## 2. The books and the return

- **B3. A live accounting book is only ever opened read-only; nothing under test writes one.**
  Books are opened through src/agents/gnc_book.py.
  *Why:* a bad write corrupts the books.
  *Checked:* tests/test_dbt05_book_write_guard.py fails if a skill opens an existing book for
  writing.
- **B5. Never break learned rules.** Saved corrections match on description text, so any change to
  matching, normalising or de-duplication is pinned by tests and checked old against new before
  merge.
  *Why:* a changed normaliser silently orphans corrections the maintainer has already made, and
  nothing fails to say so.
- **B6. Never map or post to a hidden or placeholder account;** reading its history is fine. An
  account that only looks dormant is still a target, but the row is highlighted in Review with the
  reason.
  *Why:* a posting to a header or hidden account is invisible or invalid, so the books look
  complete when they are not.
  *Checked:* src/agents/gnucash_accounts.py (TargetGuard and dormant_reason), used by the mapper,
  the pipeline, card-spend booking, the foreign-dividend journal, the partner reconciliation and
  the 26AS journal. *Known gap:* the broker-bills step does not yet check the four accounts it
  posts to from its settings (KRC-06).
- **B7. Every entities.yaml key has a field on the Entities screen:** default shown, validated on
  save, kept on save.
  *Why:* a setting with no field gets edited by hand, and a hand edit breaks easily.
- **B8. Double booking is always a defect, and anything that would misstate the books or a return
  is raised first and loudly:** at the top of the hand-back, marked RED FLAG, even when it is
  outside the item being built.
  *Why:* the books and the return are what this app produces. On 25 Sep a dry run found the 26AS
  journal re-booking a TDS amount the partner journal already books; importing both would have
  overstated income.
  *Example:* the s.194T already-booked check in src/agents/skill_26as_journal/agent.py.
- **B9. All TDS is booked from Form 26AS, except a partner's s.194T.** Order of work: bank
  entries, then the partner step, then 26AS.
  *Why:* one source for each credit avoids double booking (B8).
  *Checked:* the double-booking check in skill_26as_journal, not a check of the order.
- **B10. Public text describes the model options as they are.** The app can use a model on this
  machine, on the local network or hosted, including a cloud model served through a local Ollama.
  No text says that everything stays on the machine.
  *Why:* the PortableApps text and the splash already say "local, LAN or cloud"; the README said
  otherwise until this page was written.
  *Example:* src/agents/llm_model_params.py gives cloud models the hosted time limit.

## 3. Build and CI

- **R-6. CI installs from the lock,** minus the two native-window packages, then adds the
  test-only packages the lock does not hold.
  *Why:* a green suite must describe the versions that ship.
  *Checked:* scripts/ci_lock_subset.py; tests/test_aud14_test_only_deps.py.
  *Exception:* the weekly loose-pin run (R-15), by design.
- **C6. The build and CI both install the lock, never the loose requirements;** requirements.txt
  is only the input for regenerating the lock.
  *Why:* in August the lock sat uninstallable on main for weeks without breaking a build. The build
  installs it with --no-deps while CI then tested the loose pins, so the install routes ran
  different versions.
  *Checked:* bundling/build.py stops when the lock is missing (DBT-05).
  *Exception:* R-15.
- **R-14. The lock is UTF-8, fully hashed and installable, and is regenerated only with
  `python scripts/regen_lock.py`.**
  *Why:* the build installs it with --require-hashes --no-deps, so a lock in any other shape stops
  the build. The script is the one route that keeps that shape.
  *Checked:* ci.yml, job lock-check. Its step "Lock file is in sync with requirements.txt" only
  reports: pip-compile's exact output varies by pip-tools version, and on 6 Aug a pip release
  broke pip-tools overnight, which took that job down and skipped the whole test job.
- **R-8. Generated docs are changed at their source, then regenerated; never edited by hand.**
  Generated: the README skills table (between the SKILLS-TABLE markers), docs/user-guide/*.md,
  docs/USER-GUIDE.html and docs/dev/skills-reference.md. To change one, edit the skill's
  skill.yaml help: block (or scripts/gen_docs.py for the layout) and run
  `python scripts/gen_docs.py`. The rest of README.md is written by hand.
  *Why:* the help blocks are the one source. A hand edit fails CI and is overwritten at the next
  regeneration anyway.
  *Checked:* tests/test_help_coverage.py runs gen_docs.py --check.
- **R-7. CI jobs get read-only repo permission, and third-party actions are pinned to a full
  commit SHA.**
  *Why:* a pinned action runs the code that was reviewed, not whatever a moving tag points to
  later, and a test job cannot change the repo.
  *Exceptions, by design:* release.yml writes (it creates the release);
  check-native-binaries.yml can open issues.
- **R-10. Nothing GPL, LGPL or AGPL in the lock, and no allowlist.**
  *Why:* the packaged app ships every locked package, so a copyleft package would bring its terms
  to the whole app. LIC-01 took one out; a flagged package is removed or replaced, not excused.
  *Checked:* scripts/license_gate.py, in ci.yml step "Licence gate".
  *Exception:* the weekly loose-pin run tolerates absent packages, never a GPL-family one.
- **R-13. A v* tag starts a release; a tag with a hyphen is a prerelease.**
  *Why:* release.yml builds and publishes on the tag alone, so pushing a tag is the release. Tags
  are pushed only on the maintainer's go (C3).
- **R-15. Once a week CI installs the loose pins, runs the full suite, builds the packaged app and
  smoke-tests it** (compat-check.yml, on Windows).
  *Why:* the lock hides what a fresh install would break; this run finds it before the lock
  moves. It is the deliberate exception to C6.
- **R-16. Once a week CI opens one issue when a bundled program (Tesseract, Poppler, qpdf) has a
  newer upstream release** (check-native-binaries.yml). Pins and sha256 sums live in
  bundling/binaries.toml; the workflow compares versions and never runs a downloaded file.
  *Why:* these programs do not come through pip, so nothing else says when they fall behind.
- **R-17. Tracked files hold no invisible characters and no byte-order mark;** write such a
  character as an escape (\u00a0, \ufeff) instead.
  *Why:* an invisible character looks like its neighbour in an editor and in a diff, so a change
  to one cannot be reviewed. Three files carried one unnoticed until this rule was written.
  *Checked:* tests/test_source_hygiene.py. *Exception:* the third-party trees
  bundling/launcher-gen/, bundling/installer/ and vendor/, kept as shipped upstream.

## 4. Changes, merges and releases

- **C1. One small PR per board item,** opened as a draft, one commit, title "ID: what changed".
  The body says what changed, the tests, and any deviation from the brief.
  *Why:* a small PR is reviewed in one sitting and reverted cleanly; one commit gives one squash
  line per item; a draft cannot be merged by accident.
  Line endings need no care: .gitattributes stores text as LF (.ini, .bat and .cmd stay CRLF;
  golden_*.csv fixtures are kept byte-exact).
- **C2. Squash merges only on the maintainer's explicit go.** Each step is run alone and checked,
  never chained; no --auto; main's CI is watched to green before the next merge.
  *Why:* the repo has no required checks, so --auto merges at once; and in November a chained
  step merged a PR after an earlier step had failed.
- **C3. Release only a substantial build.** Before each tag: a help catch-up for the user-facing
  PRs since the last help refresh, and a by-hand start-up check of the packaged app (it starts,
  the page loads, it closes through Exit with code 0).
  *Why:* every release is installed by hand, so a release per small fix costs an install for
  little gain; and v2.13.0 shipped a package that could not start. The automated smoke test in
  release.yml does not replace the by-hand check.
- **C4. CHANGELOG.md is not edited by builds or releases.** Release notes are set after the
  release workflow runs: one line per board id, as "- ID: text", then read back:
  `gh release edit vX.Y.Z --notes-file notes.md` (UTF-8, LF) and
  `gh release view vX.Y.Z --json body`.
  *Why:* the board holds what changed and why; the notes are a short index into it by id. The
  future of CHANGELOG.md is an open board item (DOC-04), so nothing writes to it meanwhile.
  *Known:* CHANGELOG.md still has an [Unreleased] section, and release.yml still generates notes
  that the edit replaces.
- **C5. Never kill the app or its launcher on the maintainer's PC;** close it through its Exit
  button.
  *Why:* a killed run leaves state behind and skews start-up measurements.
  *Exception:* the CI smoke tests force-stop the process on throwaway runners.
- **C7. Never rewrite history, or delete tags or releases, without the maintainer's word.**
  *Why:* history and tags are what a regression is traced back to, and every clone and link
  depends on them. On record: the tags below v2.23.1 were deleted on 31 Jul with the
  maintainer's word.
- **C8. No comment, close, reopen, label or review on a PR or an issue without the maintainer's
  go.** A command to a bot, such as `@dependabot rebase`, is a comment.
  *Why:* the repo is public, so each of these is published the moment it is made, and a bot
  command acts at once: a rebase rewrites the PR's branch and restarts its checks.
- **C9. Never push to main.** Branch off origin/main and open a PR (C1).
  *Why:* every change reaches main as the squash of one reviewed PR, so main reads one line per
  item and each line can be reverted on its own. A direct push skips the review and the PR's
  checks.
- **C10. Stage files by explicit path** (git add followed by the paths); never git add -A, git
  add . or git commit -a.
  *Why:* the repo is public and its history is permanent (A7), so a stray file staged by a sweep
  (a scratch copy, a log, a local settings file) is published when the branch is pushed.

## 5. How we work

- **D1. Before proposing a new capability, check that it does not already exist,** often inline
  in a pipeline. A missing tab is not a missing feature.
  *Why:* in August a stand-alone bank reconciliation was proposed as new work. The import
  pipeline already removes duplicates inline, and a reconciler skill existed, hidden from the UI
  on purpose. Building it would have cost a round of work to rediscover a decision already
  written down.
- **D2. Before saying where something is in the app, trace it:** the skill's category, then
  ui/webui.py, then the tab. Quote the path as it appears on screen.
  *Why:* the maintainer uses the app by its tabs. In September a skill was referred to by its
  source folder for three weeks while on screen it sat as the last sub-tab under GnuCash > ITR,
  where nobody looked.
- **D3. Before raising a break risk, or claiming that something does not exist, trace the data
  flow and count.** Say "checked: N affected" or "not checked: needs X".
  *Why:* a risk stated without evidence steers a decision as much as a real one. In November a
  claimed risk to learned rules affected none of the 429 saved patterns when counted, and a claim
  that no other balance check existed turned out wrong.
- **D4. A design call with a few real options goes to the maintainer as sketched choices,
  recommendation first;** a builder that meets one stops and hands it back. A call with an
  obvious answer, or one that follows an existing pattern, is not a design call: take the
  conventional option and say so in one line.
  *Why:* the maintainer lives with the result, and shown sketches they have chosen against the
  recommendation. The choice is made before the build, not after it.
- **D5. The maintainer's approved order is the order of work.** A rank or status on the board is
  intent, not authorisation: nothing is built until that item is approved. An answer to a
  decision settles that decision only: it is not a go to build, merge, release or delete,
  unless the question said that picking an option is one.
  *Why:* the board is re-ranked as priorities change, and approval is given item by item;
  building ahead spends work on items that may yet be parked or dropped.
- **D6. Never work around a permission denial;** stop and say what was refused.
  *Why:* a denial is the maintainer's decision at that moment, and a workaround overrides it
  without their knowing.

## 6. Briefs and hand-backs

- **S2. A build brief has five parts:** the approval (the item, and what is not approved); the
  rule ids that apply; numbered steps; constraints (the scratch folder, read-only areas, test
  data); and the hand-back format.
  *Why:* a builder can start without the planning conversation.
- **S3. A hand-back gives:** each step with its proof; the negative tests and that they fail on
  the old code; CI results by check name; every deviation from the brief; anything odd, red flags
  first (B8); what was not done; short commit SHAs; and the PR link for any merge request.
  *Why:* a claim without proof gets checked again anyway, so the proof saves a round trip.

## 7. Known gaps

These are on the board. Do not work around them, and do not fix them inside another item.

- **DBT-02.** The UI run handler and the tab tree are still large single blocks
  (ui/tabs/_generic.py, ui/webui.py).
- **LEG-13.** Where a financial year starts (April) is written out in many places.
- **UI-43.** Not every settings file has a screen to edit it (see B7).
- **KRC-06.** The broker-bills step does not check its settings accounts against the book (see B6).
