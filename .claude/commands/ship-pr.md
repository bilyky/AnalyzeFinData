# Ship a Change → PR → CI (auto-PR on push)

A repo-agnostic workflow for landing a change: branch, validate, commit, push — and let **GitHub open
the pull request itself**. A GitHub Actions workflow opens (or reuses) the PR on push using the
runner's `GITHUB_TOKEN`, so `git push` is the whole "open a PR" step. Agent-agnostic: any agent can
follow this file; snippets are POSIX `git`/`gh`. One-time setup and tool installation live in
[docs/skills/ship-pr-reference.md](../../docs/skills/ship-pr-reference.md) — open it only when a step
points you there.

Substitute `<owner>/<repo>`, `<branch>` and the default base branch for the current repo. Project
pre-flight (test command, linters, commit conventions) comes from the repo's own docs
(`CONTRIBUTING`, `AGENT.md`/`CLAUDE.md`, `README`); this skill owns only the PR/CI plumbing.

## 1. Branch, validate, commit

- **Before writing new functionality, match it to what exists.** Search the feature list
  (`Data/wiki.json`, `AETHER_REFERENCE.md`) and the code for a feature that already does part of the
  job (the same data read, calculation, gate, report section or job). Extend or reuse it instead of
  building a parallel one; if a new piece is still right, say why. Name the existing features it
  builds on in the PR body. The list can lag the code, so a grep of the code is part of the search.

- **Fit the architecture plan, on every PR, a one-line fix included.** The plan is
  `plans/aether-services.md` (services, layers, P1-P9, the migration steps); the decisions behind it
  are in `docs/adr/`. Before writing code, decide where the change belongs in it, then check:
  - **One writer per store, and no private path to it.** Never open, edit and write back a file
    another module owns, and don't build your own path to read it. The portfolio state
    (`Data/ai_portfolio_game.json`) belongs to the portfolio service (`aether/services/portfolio`,
    since #295): `JsonPortfolioRepository` owns the file, its backups (keep 15) and its format, and
    `aether/bootstrap.py` is the one place that names the path. The game reads and writes it through
    `load_game()` / `save_game()` (the service's `LegacyStateGateway`); other code reads it through the
    service (or `load_game()` until S4's read model, `PortfolioQueries`, exists).
  - **A module's own data lives in its own file**, under `paths.data_dir()`, with its redirect in
    `tests/__init__.py` in the same PR. Never park a module's memory inside another store (the
    portfolio state, the workbook, a shared cache).
  - **New rules are pure where they can be:** input in, decision out, with the caller doing the I/O.
    Logic added to `aether/scenario/steps.py` (it reaches the game through `_pkg()`, listed as debt in
    `tests/test_architecture.py`) is migration debt: keep it small and pure so it moves with S9, and
    don't change the state dict from a new rule when it can return a value (P1 puts such rules on
    domain objects).
  - **Dependency rules** (`tests/test_architecture.py`, enforced): nothing under `aether/` imports
    root code (shrink `KNOWN_ROOT_IMPORTS`, never grow it); `aether/core` depends on nothing; a service
    is used only through its `api`; a domain does no I/O; only `aether/bootstrap.py` and a service's
    own `adapters/` import its adapters. Shared needs go to `aether/core` or the composition root, not a
    new `_pkg()`-style lookup.
  - **Use the owner's API, not its constants or paths.** Another module's file name, format or
    backup folder copied into your code is a second home for it.
  - **Build new code in its target service, ready to run on its own** (owner, 2026-12-02: "provide
    encapsulation, I do not want to rewrite code if we deploy in k8s").
    - **Where it goes:** new functionality goes into `aether/services/<name>/`, wired in `bootstrap`:
      - `api.py` with frozen DTOs;
      - a pure `domain/` holding the value objects;
      - `Protocol` ports in `ports.py`;
      - the I/O in `adapters/`.

      If the service doesn't exist yet, the body names it and the plan step that moves the code, and
      the code is shaped so the move is only a re-home.
    - **What breaks in a separate pod:**
      - no module globals that carry state between calls: return a status with the result;
      - no store reached by a local path: put a port in front of the JSON/JSONL file;
      - no loose dicts where a value object fits.

    Reviewers rate a miss 🟠. A procedural module outside its service, with a clean move named, is 🟡.
  - **Say it in the body:** an "Architecture fit" line naming the part of the plan the change
    follows, or the debt it adds and why it can't wait. #288 broke the first two rules (its memory
    in the game file, a second writer with its own backup and indent); #297 had to undo it. #289's
    first version added a reader with its own copy of the path; it now reads through `load_game()`.

- **Start from the latest default branch, in its own worktree or branch** — never commit feature work
  to `main`: `git fetch origin && git switch -c feat/<slug> origin/main`. Use a conventional prefix
  (`feat/ fix/ chore/ refactor/ ci/ docs/ perf/`); the Auto-PR workflow keys off it. Pick a branch name
  no other session uses (`git branch -a --list '*<slug>*'` first).
- **Run the repo's pre-flight and paste real output** — test suite, linters, type-checks, build. Never
  `--no-verify`; if a hook fails, fix the cause.
- **Prove every new test is red without the change.** Commit (or copy) your work first, swap the
  pre-change file in with `git show origin/main:<path> > <path>`, run the test, then restore **from where
  you saved it**: `git checkout HEAD -- <path>` only if the fix is committed, else copy your private copy
  back (`checkout HEAD` on an uncommitted fix deletes it). Never restore from the shared stash or from
  `stash@{0}` — another session's entry may be on top. A test that passes either way proves nothing.
  - Read the red's failure message: it must fail on the new behaviour. An assertion on text the old
    code also produces (an echoed command line, a fixture value) passes either way.
  - A test that only *errors* on the old code (the new name doesn't exist yet) is not a red. Mutate
    the new code instead (delete the counter, flip the comparison) and confirm a test fails.
  - When the code under test runs inside a longer flow, assert the test's own precondition still
    held at that point (an earlier step may move the stop, refill the cash, reset the state).
    Otherwise the test can pass for the wrong reason.
- **Code with a pinned copy** (a parity test, a strangler-fig extraction): change both copies, their
  tests and any mutation anchors in the same PR. If another open PR adds such a copy of code you
  change, whichever merges second ports the change, and only a suite run on the merged tree shows it.
- **No new lint debt.** The change must not add a raw `print()` (use the project logger, or
  `sys.stdout.write` for intentional CLI output), an inline/mid-file import, a bare `except`, or a
  silent `except: … pass`. Touching a file makes its pre-existing violations yours when the gate checks
  whole files — fix them rather than parking them. **No new suppressions** (`# noqa`, new `ignore` /
  `per-file-ignores` entries) without the user's explicit say-so, reason in the config comment.
- **Stage deliberately** (`git add <paths>`, never `-A`) so scratch, generated and secret files stay
  out. Never commit secrets, tokens or PII.
- **Text written by a script is unreviewed text.** String escapes silently rewrite Windows paths
  (`"Data\notes"` gains a newline, `"Data\rapidapi.lock"` a carriage return). Prefer the editor
  tool or raw strings, then scan the result for control characters and re-read every path in it.
- **Follow the repo's commit-message convention**, including any trailer the environment mandates. The
  first commit's subject becomes the PR title (§2), so make it describe the whole change.
- **Always actually push** once the gate is green — showing a diff and waiting is not shipping.

```bash
git add <paths> && git commit -m "<type>: <summary>" && git push -u origin HEAD
```

## 2. The PR the push opens

- Auto-PR opens a PR **to the default branch** titled with the latest commit subject, and reuses it on
  later pushes. Not set up in this repo? See reference §A, or the fallbacks in §4.
- **Stacked change** (depends on an unmerged PR)? Auto-PR still targets `main` (or may not open one —
  use §4); retarget right after the push — `gh pr edit <n> --base <parent-branch>` — and note the
  dependency in the body. When the parent squash-merges, retarget to `main` and merge `main` in
  (review-prs §8 covers the conflict pattern).
  - **Keep it current** by merging down in order: `main` into the bottom, then each parent into its
    child. Each PR's diff stays its own; no rebase.
  - **Land it** in order, or fold it: merge each child PR into its parent from the top, check the
    bottom's `^{tree}` equals the reviewed top head's, then sync with `main`. If a higher PR fixes a
    lower one's bug, say on the lower PR that they land together.
- **Feature docs: choose one, in this PR.** If the change alters what the app does as a user sees it
  (a new module, report or email section, dashboard tab or endpoint, scheduled job, gate or alert, or
  removes one), update the feature docs in the same PR: `AETHER_REFERENCE.md`, the `Data/wiki.json`
  entry and its About-tab card (`.claude/commands/doc-sentry.md`). Otherwise write **"No feature-doc
  change"** in the body, with the reason (bug fix, study, refactor, tests). Reviewers check the choice.
- **Multi-stage projects live on the Development page, and every PR updates it** (owner, 2026-11-19).
  A project with several stages or PRs (the services migration's S-steps and F-fixes, the one
  buy-idea spec set, a study series that ends in a rule change) gets its items in
  `plans/aether-services-progress.json`, which the Development page shows. Each PR in it sets its
  item's `status` (todo → in_progress → in_review → done) and `pr` in the same PR; `tests/test_dev_progress.py`
  fails on an `in_review` or `done` item without a PR. A new multi-stage effort adds its items
  before its first PR, not after.
- **Keep title and body true.** When a later push changes the payload or the conclusion (a study's
  verdict, a scope cut), edit them: `gh pr edit <n> --title … --body-file …`.
- **Several open PRs at once?** Each merge puts the others behind. Re-merge `main` into each, and when
  git auto-merged a file both edited, check that both sides' content survived before re-running tests.
  A text-clean merge can still fail the suite, so test the merged tree. Re-check `behind` just before
  saying "ready": `main` often moves while the suite runs.
- **PROD notes ship with their PR.** When a deploy needs steps beyond "pull" (a backup, a re-register,
  a config patch, a data script, checks to run after), write them as a note in the repo's PROD-notes
  folder (here `docs/prod-notes/YYYY-MM-DD-prod-<topic>-<PR>.md`, helper scripts beside it) and commit
  it **in the same PR**, so the steps are reviewed and versioned with the code they deploy. A note in an
  ignored folder (`Data/`) is invisible to the review and drifts. Cite the note from the PR body's
  deploy section; when a later PR supersedes a step, say so in both notes. **Public repo:** a note
  holds no account digits, balances, keys, tokens, emails, internal IPs or share paths; anything that
  needs them stays private, and the README in the folder names what was left out.
- **CI:** a bot-opened PR may not trigger `pull_request` runs; the push-triggered run is the gate.
  Read the check-runs for the head SHA, not the PR badge. A failed job that ran **zero steps** never
  checked the code: `gh run rerun <run-id>`, don't debug it.
- **After it merges,** clean up branches and worktrees losslessly (review-prs reference §F).

## 3. Respond to review (author side)

1. Fetch **all three** comment surfaces (`issues/<n>/comments`, `pulls/<n>/reviews`,
   `pulls/<n>/comments`) — reviews here are often plain PR comments.
2. Treat each finding as a checklist item: fix it, or reply why not. A finding that changes the
   conclusion (a statistic, a verdict) changes the title, body and docs too.
3. Re-prove what the review questioned: red-check new tests, re-run the mutation the reviewer named,
   re-run the suite on the branch merged with today's `main`.
4. Reply once with an item → commit map and the evidence (real `Ran N … OK`, red-check output). Claim
   only what you ran; say what you could not verify.
5. Behind `main`? Merge it in (review-prs §8) — never rebase + force-push.

## 4. Manual fallbacks (no Auto-PR, or a non-prefixed branch)

- **`gh`:** `gh pr create --base <default> --head <branch> --title "<t>" --body-file <f>` (install,
  auth and proxy notes: reference §B).
- **No auth at all:** open `https://github.com/<owner>/<repo>/pull/new/<branch>` in a browser.

> ⚠️ Don't scrape a token out of the `origin` remote URL or any credential store. Use the Actions
> `GITHUB_TOKEN`, `gh auth login`, or `gh auth token` (gh's own stored credential).

## 5. Verify state — including behind a restrictive network

When the REST API is unreachable but `git` works, verify over the git transport:

- **Open PRs:** `git ls-remote origin 'refs/pull/*/head'`. **A push landed:**
  `git ls-remote origin 'refs/heads/<branch>'`.
- **A merge landed — by effect, not the badge.** Get the merge commit
  (`gh api repos/<owner>/<repo>/pulls/<n> --jq .merge_commit_sha`), check
  `git merge-base --is-ancestor <sha> origin/main`, and confirm the change's content is on `main`
  (`git show origin/main:<path>`). A history rewrite can drop a "merged" commit.
- **Merged ≠ deployed.** A deploy that pulls `main` ships every merge since the target last updated —
  list them (`git log --oneline <deployed-sha>..origin/main`) before calling a change "ready for PROD".
  Read each one for steps the pull does not perform: scheduler or service re-registration, new config
  keys whose **defaults change behavior**, migrations, env vars. Time the deploy by checking that no
  job is running (lock files, processes), not by a clock window — schedules change with the code.
  Getting one PR ready for PROD (merge-in, real-data smoke, deploy notes in the body):
  `review-prs.md` §8.
- **CI logs** the agent can't reach: point the user at `https://github.com/<owner>/<repo>/actions`.

"Can't fetch GitHub" is usually the tool's egress lacking the proxy, not an outage — verify with
`git`, which has it.
