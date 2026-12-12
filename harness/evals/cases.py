"""Review eval cases and their fixtures.

A case lives in ``evals/cases/review/<suite>/<name>.json``:

```json
{
  "title": "PR title",
  "fixture": {"type": "files",
              "base": {"path": "content", ...},
              "head": {"path": "content", ...}},
  "code_neighbors": [{"file_path": "...", "functional_summary": "..."}],
  "org_rules": [{"rule_id": 1, "topic_category": "...", "rule_description": "..."}],
  "repo_rules": [],
  "expected_findings": [{"file": "...", "line_start": 1, "line_end": 2,
                         "category": "security", "severity": "high"}]
}
```

``fixture.type = "git"`` uses an existing repository instead:
``{"type": "git", "repo": "<path or URL>", "base": "<sha>", "head": "<sha>"}``. Use it for
fix-reversal cases from real history (base = the pre-fix state, head = the change that
introduced the bug); ``repo`` may be a plain local path. ``harness eval mine`` proposes such
cases, marked ``"curation": {"status": "candidate"}`` until a maintainer accepts them;
candidates are not loaded. ``code_neighbors`` and rules are the memory snapshot at
``fixture_ref``, so the fix cannot leak into retrieval.

Fixtures must be synthetic or permissively licensed: never private code or tenant data.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CLEAN_SUITES = {"clean"}


@dataclass
class EvalCase:
    suite: str
    name: str
    data: dict[str, Any]

    @property
    def expected(self) -> list[dict]:
        return self.data.get("expected_findings", [])

    @property
    def fixture_ref(self) -> str:
        f = self.data["fixture"]
        return f"{f.get('repo', 'inline')}@{f.get('base', 'base')}..{f.get('head', 'head')}"


def load_cases(root: Path, suites: list[str] | None = None) -> list[EvalCase]:
    """Load cases, leaving out mined candidates a maintainer has not accepted yet
    (``curation.status == "candidate"``, see :mod:`harness.evals.mine`)."""
    out = []
    for path in sorted(root.glob("*/*.json")):
        suite = path.parent.name
        if suites and suite not in suites:
            continue
        data = json.loads(path.read_text())
        if (data.get("curation") or {}).get("status") == "candidate":
            continue
        out.append(EvalCase(suite=suite, name=path.stem, data=data))
    return out


def _git(cwd: Path, *args: str) -> str:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "eval", "GIT_AUTHOR_EMAIL": "eval@invalid",
           "GIT_COMMITTER_NAME": "eval", "GIT_COMMITTER_EMAIL": "eval@invalid",
           "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
           "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def _write_tree(root: Path, files: dict[str, str]) -> None:
    for p in root.iterdir():
        if p.name != ".git":
            subprocess.run(["rm", "-rf", str(p)], check=True)
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)


def materialize(case: EvalCase) -> tuple[str, str, str, tempfile.TemporaryDirectory | None]:
    """Return ``(remote, base_sha, head_sha, tmpdir)`` for the case's fixture."""
    fx = case.data["fixture"]
    if fx["type"] == "git":
        repo = fx["repo"]
        if "://" not in repo and Path(repo).expanduser().is_dir():  # a plain local path
            repo = Path(repo).expanduser().resolve().as_uri()
        return repo, fx["base"], fx["head"], None
    tmp = tempfile.TemporaryDirectory(prefix="harness-eval-")
    root = Path(tmp.name)
    _git(root, "init", "--quiet", "-b", "main", ".")
    _write_tree(root, fx["base"])
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "--allow-empty", "-m", "base")
    base = _git(root, "rev-parse", "HEAD")
    _write_tree(root, fx["head"])
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "--allow-empty", "-m", case.data.get("title", "head"))
    head = _git(root, "rev-parse", "HEAD")
    return root.as_uri(), base, head, tmp
