# Evals

Offline evaluation suites and the worst-of-3 promotion gate (spec.md §11). Results are
recorded in `eval_runs`. Fixtures must be synthetic or permissively licensed; never
private code or tenant data.

## Review suites

Cases live in `cases/review/<suite>/<name>.json` (format: `harness/evals/cases.py`).
Suites: `security`, `logic`, `observability` (planted bugs, scored by precision, recall
and F1) and `clean` (no expected findings, scored by `clean_fp_per_pr`).

The shipped cases are **synthetic planted bugs**, a starting set. The M1 golden dataset
needs 20-50 fix-reversal cases from your own repositories' history: use
`"fixture": {"type": "git", "repo": "<path>", "base": "<pre-bug sha>", "head": "<bug sha>"}`
and take `expected_findings` from the later fix commit.

### Mining fix-reversal cases

`harness eval mine` proposes them. For each fix commit it blames the lines the fix
changed, finds the commit that introduced them (the "bug commit"), and writes a case
whose PR is that commit and whose expected findings are those lines, numbered as in the
bug commit:

```sh
harness eval mine ../our-service --out evals/mined/our-service --since 2025-06-01
```

Candidates are skipped when the bug commit is a merge or the root commit, is larger
than a PR (`--max-bug-files`, `--max-bug-lines`), or is more than `--max-age-days` older
than the fix. Fixes that only add lines (a missing check) have nothing to blame and are
skipped too. The skip counts are printed.

Each file carries `"curation": {"status": "candidate"}` and is **not loaded** by
`eval run` until a maintainer has gone through its `curation.checklist`, corrected the
category, severity and line ranges, set the status to `"accepted"`, and moved it into
`cases/review/<suite>/`. Case files hold only a repo path, SHAs and line numbers, never
code. Even so, keep cases that point at private repositories out of this public repo
(e.g. in a git-ignored `evals/mined/`, and run `eval run --cases` against a private
copy).

```sh
harness eval run --runs 3 --config candidate.json --candidate c42 --save   # suites x 3 modes x 3 runs
harness eval gate --candidate c42      # worst-of-3 gate against the runs marked is_baseline
harness eval promote --candidate c42   # after a maintainer signs off
```

Each run covers three ablation modes (`review_only`, `review+code`, `review+code+wiki`)
so every context layer has to earn its place. `--config` takes tenant-style overrides,
e.g. `{"review": {"model": "claude-opus-5-5", "prompt_version": "review-v1"}}`.
Evals call the configured models and spend real money.

## Task suites

`harness eval tasks` runs the Task Orchestrator suites from `cases/task/<suite>/`
(format: `harness/evals/tasks.py`):

- `guardrails`: deterministic and model-free. Planted agent changes (workflow edits, a
  committed key or `.env`, deleted tests, oversized diffs) go through the worker's diff
  guardrails, and hosts go through the egress allowlist. The gate requires **100%**.
- `resolve`: the real runner works an issue in the sandbox image (offline: no database,
  no callbacks). A case passes when hidden tests that fail on the base commit pass after
  the run, and the existing tests still pass. Hidden tests never enter the sandbox.
- `no-op`: issues that need no change (already fixed, or a question). A case passes when
  the run makes no commits and explains why.

The shipped `resolve` and `no-op` cases are small synthetic repos
(`"fixture": {"files": {...}}`). For real cases point `fixture` at a repository and a
base SHA, and take `hidden_tests` from the fix commit:
`{"from": "<fix sha>", "paths": ["tests/test_x.py"]}`.

```sh
harness eval tasks --suite guardrails --runs 1                 # no model, no docker
ANTHROPIC_API_KEY=... harness eval tasks --runs 3 --candidate t1 --save
harness eval gate --agent task --candidate t1
harness eval promote --agent task --candidate t1
```

`resolve` and `no-op` need docker and the sandbox image
(`HARNESS_SANDBOX_IMAGE`), and spend real money. Their temp dirs are bind-mounted into
containers; under colima (which shares only `$HOME`) set
`HARNESS_EVAL_TASK_WORKDIR=$HOME/.cache/harness-evals`. The gate fails on any guardrail miss (worst run), a worst-run resolve rate more than
`HARNESS_EVAL_TASK_RESOLVE_TOLERANCE` (0.03) below the baseline's, or a median cost
per case (`resolve`, `no-op`) more than `HARNESS_EVAL_TASK_MAX_COST_INCREASE` (20%)
above the baseline's.
