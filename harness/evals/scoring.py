"""Scoring for review evals (review-agent/spec.md §6, spec.md §11).

Predicted and expected findings match one-to-one (maximum bipartite matching)
when they share the file and category and their line ranges overlap. Extra
findings on the same bug are false positives, so repetition cannot raise recall.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Any

SEVERITY_WEIGHT = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def _matches(p: dict, e: dict) -> bool:
    return (p["file"] == e["file"] and p["category"] == e["category"]
            and p["line_start"] <= e["line_end"] and e["line_start"] <= p["line_end"])


def match(predicted: list[dict], expected: list[dict]) -> list[tuple[int, int]]:
    """Maximum bipartite matching (augmenting paths); returns (pred_idx, exp_idx) pairs."""
    adj = [[j for j, e in enumerate(expected) if _matches(p, e)] for p in predicted]
    owner: dict[int, int] = {}

    def augment(i: int, seen: set[int]) -> bool:
        for j in adj[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in owner or augment(owner[j], seen):
                owner[j] = i
                return True
        return False

    for i in range(len(predicted)):
        augment(i, set())
    return sorted((i, j) for j, i in owner.items())


@dataclass
class CaseResult:
    name: str
    predicted: list[dict]
    expected: list[dict]
    dropped: int
    anchors_valid: int
    cost_usd: float
    latency_s: float
    input_tokens: int
    cached_input_tokens: int
    error: str | None = None
    tp: int = 0
    fp: int = 0
    fn: int = 0
    fp_weight: int = 0
    pred_weight: int = 0

    def score(self) -> CaseResult:
        pairs = match(self.predicted, self.expected)
        matched = {i for i, _ in pairs}
        self.tp = len(pairs)
        self.fp = len(self.predicted) - self.tp
        self.fn = len(self.expected) - self.tp
        self.pred_weight = sum(SEVERITY_WEIGHT[p["severity"]] for p in self.predicted)
        self.fp_weight = sum(SEVERITY_WEIGHT[p["severity"]]
                             for i, p in enumerate(self.predicted) if i not in matched)
        return self

    def as_json(self) -> dict[str, Any]:
        return {"name": self.name, "tp": self.tp, "fp": self.fp, "fn": self.fn,
                "dropped": self.dropped, "error": self.error, "cost_usd": self.cost_usd,
                "latency_s": round(self.latency_s, 3),
                "predicted": [{k: p[k] for k in ("file", "line_start", "line_end",
                                                 "category", "severity")}
                              for p in self.predicted]}


@dataclass
class SuiteMetrics:
    values: dict[str, float | None] = field(default_factory=dict)


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(int(round(q * (len(ordered) - 1))), len(ordered) - 1)]


def suite_metrics(results: list[CaseResult], *, clean: bool) -> dict[str, float | None]:
    tp = sum(r.tp for r in results)
    fp = sum(r.fp for r in results)
    fn = sum(r.fn for r in results)
    kept = sum(len(r.predicted) for r in results)
    dropped = sum(r.dropped for r in results)
    inputs = sum(r.input_tokens for r in results)
    latencies = [r.latency_s for r in results]
    pred_weight = sum(r.pred_weight for r in results)
    m: dict[str, float | None] = {
        "cases": len(results),
        "errors": sum(r.error is not None for r in results),
        "tp": tp, "fp": fp, "fn": fn,
        "severity_weighted_fp_rate":
            round(sum(r.fp_weight for r in results) / pred_weight, 4) if pred_weight else 0.0,
        "anchor_validity": round(sum(r.anchors_valid for r in results) / kept, 4) if kept else 1.0,
        "hallucination_rate": round(dropped / (kept + dropped), 4) if kept + dropped else 0.0,
        "cache_hit_ratio": round(sum(r.cached_input_tokens for r in results) / inputs, 4)
        if inputs else 0.0,
        "latency_p50_s": round(_pct(latencies, 0.5), 3),
        "latency_p95_s": round(_pct(latencies, 0.95), 3),
        "cost_per_review_usd": round(statistics.fmean([r.cost_usd for r in results]), 6)
        if results else 0.0,
    }
    if clean:
        m["clean_fp_per_pr"] = round(fp / len(results), 4) if results else 0.0
        m["precision"] = m["recall"] = m["f1"] = None  # undefined on clean suites
    else:
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        m["precision"] = round(precision, 4)
        m["recall"] = round(recall, 4)
        m["f1"] = round(2 * precision * recall / (precision + recall), 4) \
            if precision + recall else 0.0
        m["clean_fp_per_pr"] = None
    return m
