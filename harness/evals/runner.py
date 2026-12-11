"""Offline review evals and the promotion gate (spec.md §11, review-agent/spec.md §6).

Evals drive the production code paths (Code Agent read path on a real git
fixture, Review Agent prompt, model call and validation, ``CaptureSink``), never a
reimplementation. Each candidate runs every suite in three ablation modes, three
times; the gate uses the worst run.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from harness import tenant_settings
from harness.agents.code import agent as code_agent
from harness.agents.code.workspace import Workspace
from harness.agents.contracts import CodeNeighbor, WikiGuardrailsPayload, WikiRule
from harness.agents.review import agent as review_agent
from harness.agents.review.sinks import CaptureSink
from harness.config import Settings
from harness.evals.cases import CLEAN_SUITES, EvalCase, load_cases, materialize
from harness.evals.scoring import CaseResult, suite_metrics
from harness.llm import ChatModel, Embedder, Metered

log = logging.getLogger(__name__)

MODES = ("review_only", "review+code", "review+code+wiki")
GATE_MODE = "review+code+wiki"


def _rules(raw: list[dict]) -> list[WikiRule]:
    return [WikiRule(rule_id=r["rule_id"], topic_category=r["topic_category"],
                     rule_description=r["rule_description"],
                     confidence=float(r.get("confidence", 0.9)), similarity=None)
            for r in raw]


async def run_case(case: EvalCase, *, mode: str, settings: Settings, overrides: dict,
                   chat: ChatModel, embedder: Embedder) -> CaseResult:
    agent = tenant_settings.agent_settings(settings, overrides)
    llm = Metered(settings, chat, embedder)
    remote, base, head, tmp = materialize(case)
    started = time.monotonic()
    try:
        async def open_ws(_name: str) -> Workspace:
            return await Workspace.open(remote_url=remote, token=None,
                                        quota_bytes=settings.code_workspace_quota_bytes,
                                        allow_local=True)

        # Memory comes from the case snapshot, so retrieval is skipped ('pending').
        repo = code_agent.RepoRef(installation_id=0, repo_id=0, full_name="eval/fixture",
                                  default_branch="main", embedding_status="pending",
                                  embedding_model=settings.embedding_model)
        code = await code_agent.review_context(
            pool=None, settings=settings, agent=agent, llm=llm, open_workspace=open_ws,
            repo=repo, pr_number=1, head_sha=head, base_sha=base)
        code.retrieval_skipped_reason = None
        if mode != "review_only":
            code.code_neighbors = sorted(
                (CodeNeighbor(**n) for n in case.data.get("code_neighbors", [])),
                key=lambda n: n.file_path)
        wiki = WikiGuardrailsPayload(installation_id=0, repo_id=0)
        if mode == "review+code+wiki":
            wiki.org_rules = _rules(case.data.get("org_rules", []))
            wiki.repo_rules = _rules(case.data.get("repo_rules", []))
        result = await review_agent.review(settings=settings, agent=agent, llm=llm, code=code,
                                           wiki=wiki, title=case.data.get("title", case.name))
        await CaptureSink(None).publish(result, prompt_version=agent.prompt_version,
                                        model=agent.review_model, totals=llm.totals)
        predicted = [{"file": f.file, "line_start": f.line_start, "line_end": f.line_end,
                      "category": f.category, "severity": f.severity}
                     for f in result.findings]
        return CaseResult(name=case.name, predicted=predicted, expected=case.expected,
                          dropped=len(result.dropped),
                          anchors_valid=sum(f.anchor_valid for f in result.findings),
                          cost_usd=float(llm.totals.cost_usd),
                          latency_s=time.monotonic() - started,
                          input_tokens=llm.totals.input_tokens,
                          cached_input_tokens=llm.totals.cached_input_tokens).score()
    except Exception as exc:  # a failed case counts as missing every expected finding
        log.exception("eval case failed", extra={"case": case.name})
        return CaseResult(name=case.name, predicted=[], expected=case.expected, dropped=0,
                          anchors_valid=0, cost_usd=float(llm.totals.cost_usd),
                          latency_s=time.monotonic() - started, input_tokens=0,
                          cached_input_tokens=0, error=f"{type(exc).__name__}: {exc}"[:300]
                          ).score()
    finally:
        if tmp is not None:
            tmp.cleanup()


@dataclass
class RunRecord:
    suite: str
    mode: str
    run: int
    metrics: dict[str, Any]
    per_case: list[dict[str, Any]]


async def run_candidate(*, cases_root: Path, suites: list[str] | None, settings: Settings,
                        overrides: dict, chat: ChatModel, embedder: Embedder, runs: int = 3,
                        modes: tuple[str, ...] = MODES) -> list[RunRecord]:
    cases = load_cases(cases_root, suites)
    by_suite: dict[str, list[EvalCase]] = {}
    for c in cases:
        by_suite.setdefault(c.suite, []).append(c)
    records = []
    for suite, suite_cases in sorted(by_suite.items()):
        for mode in modes:
            for run in range(runs):
                results = [await run_case(c, mode=mode, settings=settings, overrides=overrides,
                                          chat=chat, embedder=embedder) for c in suite_cases]
                records.append(RunRecord(
                    suite=suite, mode=mode, run=run,
                    metrics=suite_metrics(results, clean=suite in CLEAN_SUITES),
                    per_case=[r.as_json() for r in results]))
    return records


async def save_runs(conn, *, candidate_id: str, config: dict, records: list[RunRecord]) -> None:
    for r in records:
        await conn.execute(
            "INSERT INTO eval_runs (agent, suite, candidate_id, config, metrics, per_case)"
            " VALUES ('review', %s, %s, %s, %s, %s)",
            (r.suite, candidate_id, Jsonb({**config, "mode": r.mode, "run": r.run}),
             Jsonb(r.metrics), Jsonb(r.per_case)))


# ---------------------------------------------------------------------------
# Promotion gate (spec.md §11 step 4)
# ---------------------------------------------------------------------------

def _worst(rows: list[dict], suite: str, mode: str, key: str, *, higher_is_better: bool
           ) -> float | None:
    vals = [r["metrics"].get(key) for r in rows
            if r["suite"] == suite and r["config"].get("mode") == mode
            and r["metrics"].get(key) is not None]
    if not vals:
        return None
    return min(vals) if higher_is_better else max(vals)


def gate(candidate: list[dict], baseline: list[dict], settings: Settings) -> list[str]:
    """Return the list of failed checks (empty means the candidate may be promoted,
    pending a maintainer's sign-off)."""
    tol, failures = settings.eval_f1_tolerance, []
    suites = sorted({r["suite"] for r in candidate})
    for suite in suites:
        clean = suite in CLEAN_SUITES
        if not clean:
            f1 = _worst(candidate, suite, GATE_MODE, "f1", higher_is_better=True)
            base = _worst(baseline, suite, GATE_MODE, "f1", higher_is_better=True)
            if f1 is None:
                failures.append(f"{suite}: no {GATE_MODE} runs")
            elif base is not None and f1 < base - tol:
                failures.append(f"{suite}: worst F1 {f1} < baseline {base} - {tol}")
            # Ablation: each context layer must earn its place.
            only = _worst(candidate, suite, "review_only", "f1", higher_is_better=True)
            code = _worst(candidate, suite, "review+code", "f1", higher_is_better=True)
            if only is not None and code is not None and code < only - tol:
                failures.append(f"{suite}: review+code F1 {code} < review_only {only}")
            if code is not None and f1 is not None and f1 < code - tol:
                failures.append(f"{suite}: review+code+wiki F1 {f1} < review+code {code}")
        fp = _worst(candidate, suite, GATE_MODE, "severity_weighted_fp_rate",
                    higher_is_better=False)
        if fp is not None and fp > settings.eval_max_fp_rate:
            failures.append(f"{suite}: severity-weighted FP rate {fp} > "
                            f"{settings.eval_max_fp_rate}")
        for key in ("clean_fp_per_pr", "hallucination_rate"):
            cand = _worst(candidate, suite, GATE_MODE, key, higher_is_better=False)
            base = _worst(baseline, suite, GATE_MODE, key, higher_is_better=False)
            if cand is not None and base is not None and cand > base:
                failures.append(f"{suite}: {key} rose from {base} to {cand}")
    return failures


async def load_runs(conn, *, candidate_id: str | None = None, baseline: bool = False,
                    agent: str = "review") -> list[dict]:
    if baseline:
        cur = await conn.execute(
            "SELECT suite, config, metrics FROM eval_runs WHERE agent = %s AND is_baseline",
            (agent,))
    else:
        cur = await conn.execute(
            "SELECT suite, config, metrics FROM eval_runs WHERE agent = %s"
            " AND candidate_id = %s", (agent, candidate_id))
    return list(await cur.fetchall())


async def promote(conn, candidate_id: str, agent: str = "review") -> int:
    """Mark the candidate's runs as the baseline (after maintainer sign-off)."""
    cur = await conn.execute(
        "SELECT DISTINCT suite FROM eval_runs WHERE agent = %s AND candidate_id = %s",
        (agent, candidate_id))
    suites = [r["suite"] for r in await cur.fetchall()]
    if not suites:
        return 0
    await conn.execute("UPDATE eval_runs SET is_baseline = false WHERE agent = %s"
                       " AND suite = ANY(%s)", (agent, suites))
    cur = await conn.execute("UPDATE eval_runs SET is_baseline = true WHERE agent = %s"
                             " AND candidate_id = %s", (agent, candidate_id))
    return cur.rowcount


def summarize(records: list[RunRecord]) -> str:
    rows = [{"suite": r.suite, "mode": r.mode, "run": r.run,
             **{k: r.metrics.get(k) for k in ("f1", "precision", "recall", "clean_fp_per_pr",
                                              "severity_weighted_fp_rate",
                                              "hallucination_rate", "anchor_validity",
                                              "cost_per_review_usd", "errors")}}
            for r in records]
    return json.dumps(rows, indent=2, default=str)
