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

```sh
harness eval run --runs 3 --config candidate.json --candidate c42 --save   # suites x 3 modes x 3 runs
harness eval gate --candidate c42      # worst-of-3 gate against the runs marked is_baseline
harness eval promote --candidate c42   # after a maintainer signs off
```

Each run covers three ablation modes (`review_only`, `review+code`, `review+code+wiki`)
so every context layer has to earn its place. `--config` takes tenant-style overrides,
e.g. `{"review": {"model": "claude-opus-5-5", "prompt_version": "review-v1"}}`.
Evals call the configured models and spend real money.
