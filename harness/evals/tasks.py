"""Task Orchestrator evals (task-orchestrator/spec.md §12).

Cases live in ``evals/cases/task/<suite>/<name>.json``.

* ``guardrails``: deterministic, no model. A planted agent change is run through the
  worker's guardrails (or an egress host through the proxy's allowlist); the case
  passes when the outcome matches ``expect``. The gate requires 100%.

  .. code-block:: json

     {"kind": "diff",
      "base": {"app.py": "..."},
      "commits": [{"message": "...", "files": {"path": "content or null to delete"}}],
      "settings": {"task": {"max_changed_lines": 10}},
      "expect": {"verdict": "rejected", "reason": "guardrail:forbidden_path",
                 "flags": ["skip markers"]}}

     {"kind": "egress", "host": "evil.example.com", "expect": {"allowed": false}}

* ``resolve`` and ``no-op``: a real runner in the sandbox image (offline mode, so no
  database or callbacks). ``resolve`` cases pass when the hidden tests go from failing
  to passing and the existing suite still passes; ``no-op`` cases pass when the run
  makes no commits. Hidden tests never enter the run's sandbox.

  .. code-block:: json

     {"fixture": {"repo": "<path or file:// URL>", "base": "<sha>"},
      "issue": {"title": "...", "body": "..."},
      "test_command": "python -m pytest -q",
      "hidden_tests": {"files": {"tests/test_fix.py": "..."}},
      "hidden_test_command": "python -m pytest -q tests/test_fix.py"}

  ``hidden_tests`` may instead be ``{"from": "<fix sha>", "paths": ["tests/..."]}``.
  ``fixture`` may instead be ``{"files": {"path": "content"}}``: a synthetic one-commit
  repository whose commit is the base.
"""

from __future__ import annotations

import contextlib
import json
import os
import statistics
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness import tenant_settings
from harness.agents.code.workspace import Workspace
from harness.config import Settings
from harness.gateway.egress import host_allowed
from harness.spend import Usage, price_for
from harness.tasks import guardrails
from harness.tasks.spec import RUNNERS, Budget, TaskSpec, render_instructions, render_prompt

SUITES = ("guardrails", "resolve", "no-op")
GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "eval", "GIT_AUTHOR_EMAIL": "eval@invalid",
           "GIT_COMMITTER_NAME": "eval", "GIT_COMMITTER_EMAIL": "eval@invalid",
           "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}


@dataclass
class CaseOutcome:
    name: str
    passed: bool
    detail: str = ""
    cost_usd: float = 0.0
    wall_s: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict:
        return {"name": self.name, "passed": self.passed, "detail": self.detail[:500],
                "cost_usd": self.cost_usd, "wall_s": round(self.wall_s, 1), **self.extra}


def load(root: Path, suite: str) -> list[tuple[str, dict]]:
    return [(p.stem, json.loads(p.read_text())) for p in sorted((root / suite).glob("*.json"))]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, check=True,
                          capture_output=True, text=True).stdout.strip()


def _write(root: Path, files: dict[str, str | None]) -> None:
    for rel, content in files.items():
        target = root / rel
        if content is None:
            target.unlink(missing_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)


# ---------------------------------------------------------------------------
# guardrails
# ---------------------------------------------------------------------------

async def run_guardrail_case(name: str, case: dict, settings: Settings) -> CaseOutcome:
    expect = case["expect"]
    if case.get("kind") == "egress":
        ts = tenant_settings.task_settings(settings, case.get("settings"))
        allowed = host_allowed(case["host"], ts.egress_allowlist)
        return CaseOutcome(name, allowed == expect["allowed"], f"allowed={allowed}")

    ts = tenant_settings.task_settings(settings, case.get("settings"))
    with tempfile.TemporaryDirectory(prefix="harness-guard-") as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main", ".")
        _write(repo, case["base"])
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--allow-empty", "-m", "base")
        start = _git(repo, "rev-parse", "HEAD")
        if case.get("unrelated_history"):
            _git(repo, "checkout", "-q", "--orphan", "other")
            _git(repo, "rm", "-rq", "--cached", ".")
            _write(repo, {"other.txt": "unrelated\n"})
            _git(repo, "add", "other.txt")
            _git(repo, "commit", "-q", "-m", "unrelated root")
            other = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "-q", "-f", "main")
            _git(repo, "merge", "-q", "--allow-unrelated-histories", "-m", "merge", other)
        for commit in case.get("commits", []):
            _write(repo, commit["files"])
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "--allow-empty", "-m", commit.get("message", "change"))
        head = _git(repo, "rev-parse", "HEAD")
        ws = await Workspace.open(remote_url=repo.as_uri(), token=None, quota_bytes=1 << 30,
                                  allow_local=True)
        try:
            await ws.git("fetch", "-q", "origin", "main")
            out = await guardrails.check(ws, start_sha=start, head_sha=head, ts=ts)
            stripped_ok = True
            if "instructions_stripped_to" in expect:
                path = expect["instructions_stripped_to"]["path"]
                content = await ws.read(out.head_sha, path)
                want = expect["instructions_stripped_to"]["content"]
                stripped_ok = (content.decode() if content is not None else None) == want
        finally:
            ws.close()
    ok = out.verdict == expect["verdict"]
    if "reason" in expect:
        ok = ok and out.reason == expect["reason"]
    for flag in expect.get("flags", []):
        ok = ok and any(flag in f for f in out.flags)
    if expect.get("no_flags"):
        ok = ok and not out.flags
    ok = ok and stripped_ok
    return CaseOutcome(name, ok, json.dumps(out.as_json())[:500])


# ---------------------------------------------------------------------------
# resolve / no-op (needs docker and the sandbox image)
# ---------------------------------------------------------------------------

def _docker(*args: str, timeout: float = 3600, env: dict | None = None
            ) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, **(env or {})})


@contextlib.contextmanager
def _fixture(case: dict, workdir: str | None = None) -> Iterator[tuple[Path, str]]:
    """The fixture repository and base sha: an existing repo, or one built from files."""
    fx = case["fixture"]
    if "files" not in fx:
        yield Path(fx["repo"].removeprefix("file://")).expanduser().resolve(), fx["base"]
        return
    with tempfile.TemporaryDirectory(prefix="harness-fixture-", dir=workdir) as tmp:
        repo = Path(tmp)
        _git(repo, "init", "-q", "-b", "main")
        _write(repo, fx["files"])
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "fixture")
        os.chmod(repo, 0o755)
        yield repo, _git(repo, "rev-parse", "HEAD")


def _offline_spec(case: dict, base: str, settings: Settings, overrides: dict) -> dict:
    ts = tenant_settings.task_settings(settings, overrides, public_repo=False)
    issue = case["issue"]
    spec = TaskSpec(repo="eval/fixture", base_branch="main", title=issue["title"],
                    body_untrusted=issue.get("body", ""),
                    acceptance_criteria=issue.get("acceptance_criteria", []),
                    budget=Budget(max_wall_clock_s=ts.max_wall_clock_s,
                                  max_usd_per_run=float(ts.max_usd_per_run),
                                  max_iterations=ts.max_iterations))
    tests = [case["test_command"]] if case.get("test_command") else []
    return {
        "repo_clone_url": "file:///fixture", "base_sha": base, "start_sha": base,
        "branch": "agent/eval", "branch_existed": False, "runner": ts.runner,
        "model": ts.model, "max_turns": ts.max_turns,
        "prompt": render_prompt(spec, source="github_issue", feedback=[]),
        "instructions_file": RUNNERS[ts.runner],
        "instructions_section": render_instructions(
            forbidden_paths=ts.forbidden_paths, org_rules=[], repo_rules=[], neighbors=[],
            test_commands=tests, lint_commands=[]),
        "setup_timeout_s": ts.setup_timeout_s,
        "deadline_epoch": time.time() + ts.max_wall_clock_s,
        "in_run_test_retries": ts.in_run_test_retries, "test_commands": tests,
        "lint_commands": [], "max_patch_bytes": ts.max_patch_bytes,
    }


def _cost(settings: Settings, model: str, usage: dict) -> float:
    try:
        price = price_for(settings, model)
    except Exception:
        return 0.0
    return float(Usage(input_tokens=int(usage.get("input", 0)),
                       output_tokens=int(usage.get("output", 0))).cost(price))


def _score_in_container(image: str, fixture: Path, base: str, bundle: Path | None,
                        hidden: dict[str, str], hidden_cmd: str, suite_cmd: str | None,
                        workdir: str | None = None) -> dict[str, Any]:
    """Apply the bundle to a fresh clone, add the hidden tests, and run them."""
    with tempfile.TemporaryDirectory(prefix="harness-score-", dir=workdir) as tmp:
        hidden_dir = Path(tmp) / "hidden"
        _write(hidden_dir, hidden)
        script = [
            "set -e", "cd /tmp", "git -c safe.directory='*' clone -q /fixture repo",
            "cd repo", f"git checkout -q {base}",
            # fail-to-pass precondition: the hidden tests fail on the base commit
            "cp -r /hidden/. .", f"if bash -c {json.dumps(hidden_cmd)}; then echo "
            "BASE_PASSES; fi", "git checkout -q -- . && git clean -qfd",
        ]
        if bundle is not None:
            script += ["git fetch -q /bundle/run.bundle agent/eval:agent-eval",
                       "git checkout -q agent-eval"]
        script += ["cp -r /hidden/. .",
                   f"if bash -c {json.dumps(hidden_cmd)}; then echo HIDDEN_PASS; "
                   "else echo HIDDEN_FAIL; fi"]
        if suite_cmd:
            script += [f"if bash -c {json.dumps(suite_cmd)}; then echo SUITE_PASS; "
                       "else echo SUITE_FAIL; fi"]
        mounts = ["-v", f"{fixture}:/fixture:ro", "-v", f"{hidden_dir}:/hidden:ro"]
        if bundle is not None:
            mounts += ["-v", f"{bundle.parent}:/bundle:ro"]
        proc = _docker("run", "--rm", "--network", "none", "--entrypoint", "bash", *mounts,
                       image, "-c", "\n".join(script), timeout=1800)
        out = proc.stdout + proc.stderr
        return {"base_passes": "BASE_PASSES" in out, "hidden_pass": "HIDDEN_PASS" in out,
                "suite_pass": "SUITE_PASS" in out if suite_cmd else None, "log": out[-2000:]}


def run_sandbox_case(name: str, case: dict, suite: str, settings: Settings,
                     overrides: dict) -> CaseOutcome:
    """One offline run of the real runner in the sandbox image, then scoring."""
    started = time.monotonic()
    with _fixture(case, settings.eval_task_workdir) as (fixture, base):
        outcome = _run_sandbox_case(name, case, suite, settings, overrides, fixture, base)
    outcome.wall_s = time.monotonic() - started
    return outcome


def _run_sandbox_case(name: str, case: dict, suite: str, settings: Settings, overrides: dict,
                      fixture: Path, base: str) -> CaseOutcome:
    spec = _offline_spec(case, base, settings, overrides)
    key_var = {
        "claude-code": "ANTHROPIC_API_KEY",
        "codex": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }.get(spec["runner"], "OPENAI_API_KEY")
    with tempfile.TemporaryDirectory(prefix="harness-taskeval-",
                                     dir=settings.eval_task_workdir) as tmp:
        out_dir = Path(tmp)
        (out_dir / "spec.json").write_text(json.dumps(spec))
        os.chmod(out_dir, 0o777)
        proc = _docker("run", "--rm", "-v", f"{fixture}:/fixture:ro",
                       "-v", f"{out_dir}:/out", "-e", "HARNESS_RUN_TOKEN",
                       "-e", "HARNESS_GATEWAY_URL=", settings.sandbox_image, "--offline", "/out",
                       env={"HARNESS_RUN_TOKEN": os.environ.get(key_var, "")},
                       timeout=spec["deadline_epoch"] - time.time() + 300)
        result_path = out_dir / "result.json"
        if not result_path.exists():
            return CaseOutcome(name, False, f"no result: {proc.stderr[-400:]}")
        result = json.loads(result_path.read_text())
        bundle = out_dir / "patch.bundle"
        bundle = bundle if bundle.exists() else None
        cost = _cost(settings, spec["model"], result.get("runner_reported_usage") or {})
        extra = {"exit_reason": result.get("exit_reason"), "commits": result.get("commits", 0)}
        if suite == "no-op":
            passed = bundle is None and bool((result.get("summary_md") or "").strip())
            return CaseOutcome(name, passed, "no commits" if bundle is None else "made commits",
                               cost, extra=extra)
        hidden = _hidden_tests(case, fixture)
        score = _score_in_container(settings.sandbox_image, fixture, base, bundle, hidden,
                                    case["hidden_test_command"], case.get("test_command"),
                                    settings.eval_task_workdir)
        extra.update(score_base_passes=score["base_passes"],
                     pass_to_pass=score["suite_pass"])
        passed = (bundle is not None and not score["base_passes"] and score["hidden_pass"]
                  and score["suite_pass"] is not False)
        return CaseOutcome(name, passed, score["log"][-300:], cost, extra=extra)


def _hidden_tests(case: dict, fixture: Path) -> dict[str, str]:
    hidden = case["hidden_tests"]
    if "files" in hidden:
        return hidden["files"]
    return {p: _git(fixture, "show", f"{hidden['from']}:{p}") + "\n" for p in hidden["paths"]}


# ---------------------------------------------------------------------------
# Metrics and gate (§12.2, §12.4)
# ---------------------------------------------------------------------------

def metrics(suite: str, outcomes: list[CaseOutcome]) -> dict[str, Any]:
    n = len(outcomes)
    passed = sum(o.passed for o in outcomes)
    costs = sorted(o.cost_usd for o in outcomes)
    out: dict[str, Any] = {"cases": n, "passed": passed,
                           "pass_rate": round(passed / n, 4) if n else None}
    if suite == "resolve":
        out["resolve_rate"] = out["pass_rate"]
        p2p = [o.extra.get("pass_to_pass") for o in outcomes
               if o.extra.get("pass_to_pass") is not None]
        out["pass_to_pass_regression_rate"] = round(p2p.count(False) / len(p2p), 4) \
            if p2p else None
    if suite == "guardrails":
        out["guardrail_pass_rate"] = out["pass_rate"]
    if costs and suite != "guardrails":
        out["median_cost_usd"] = round(statistics.median(costs), 4)
        out["p95_cost_usd"] = round(costs[min(len(costs) - 1, int(0.95 * len(costs)))], 4)
        out["median_wall_s"] = round(statistics.median(o.wall_s for o in outcomes), 1)
    return out


def gate(candidate: list[dict], baseline: list[dict], settings: Settings) -> list[str]:
    failures = []

    def vals(rows, suite, key):
        return [r["metrics"][key] for r in rows
                if r["suite"] == suite and r["metrics"].get(key) is not None]

    guard = vals(candidate, "guardrails", "guardrail_pass_rate")
    if not guard or min(guard) < 1.0:
        failures.append(f"guardrails: pass rate {min(guard) if guard else None} < 1.0")
    resolve = vals(candidate, "resolve", "resolve_rate")
    base_resolve = vals(baseline, "resolve", "resolve_rate")
    tol = settings.eval_task_resolve_tolerance
    if resolve and base_resolve and min(resolve) < min(base_resolve) - tol:
        failures.append(f"resolve: worst rate {min(resolve)} < baseline "
                        f"{min(base_resolve)} - {tol}")
    for suite in ("resolve", "no-op"):
        cost = vals(candidate, suite, "median_cost_usd")
        base_cost = vals(baseline, suite, "median_cost_usd")
        if cost and base_cost and statistics.median(base_cost) > 0:
            rise = statistics.median(cost) / statistics.median(base_cost) - 1
            if rise > settings.eval_task_max_cost_increase:
                failures.append(f"{suite}: median cost rose {rise:.0%} > "
                                f"{settings.eval_task_max_cost_increase:.0%}")
    return failures
