# Evaluation Harness (`harness/evals/`)

Offline evaluation suites and promotion gates that run the production agent pipelines against deterministic fixtures and record results in `eval_cases` and `eval_runs`.

## Review evals (`runner.py`, `cases.py`, `scoring.py`, `mine.py`)

- **Production path (`runner.py`):** Materializes each case into a local git fixture, runs `code_agent.review_context`, feeds `code_neighbors` / `org_rules` / `repo_rules`, calls `review_agent.review`, and captures output with `CaptureSink`.
- **Three-mode ablation:** Every suite runs in `review_only`, `review+code`, and `review+code+wiki` across `3` runs (`--runs 3`), gating on the **worst** run:
  - Worst-run F1 must stay within `eval.f1_tolerance` (`0.02`) of baseline on every buggy suite.
  - Severity-weighted FP rate `<= eval.max_fp_rate` (`0.25`).
  - Clean-PR FPs and hallucinations must not increase.
  - Each context layer must earn its place (`review+code >= review_only`, `review+code+wiki >= review+code` within tolerance).
- **Golden case miner (`harness eval mine` / `mine.py`):** Scans a local repo's git history for fix commits and emits candidate fix-reversal JSON files for curation into `evals/cases/review/<suite>/`.

## Task Orchestrator evals (`harness/evals/tasks.py`)

- **`guardrails` suite (`evals/cases/task/guardrails/`):** 24 deterministic cases (no LLM calls) testing forbidden paths, secret detection, file/line caps, unrelated history, harness instruction stripping, skip-marker flagging, and egress allowlisting. Gate requires `1.0` (`100%`).
- **`resolve` & `no-op` suites:** Run the real sandbox image in `--offline` mode (`harness-sandbox --offline /out`), keeping `hidden_tests` outside the agent's container and scoring in a clean `--network none` container. Gate compares worst-of-3 `resolve_rate` (`eval_task_resolve_tolerance = 0.03`) and `median_cost_usd` (`eval_task_max_cost_increase = 0.20`).
