"""In-memory stand-ins for GitHub, the models and git remotes (no network)."""

from __future__ import annotations

import hashlib
import itertools
import math
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from harness.agents.code.workspace import Workspace
from harness.github.client import GitHubError
from harness.llm import ChatRequest, ChatResult, EmbedResult
from harness.services import Services
from harness.spend import Usage

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class FakeChat:
    """Answers with ``responder(request)``; records every request."""

    def __init__(self, responder: Callable[[ChatRequest], dict] | None = None):
        self.responder = responder or (lambda req: default_answer(req))
        self.requests: list[ChatRequest] = []

    async def complete(self, req: ChatRequest) -> ChatResult:
        self.requests.append(req)
        prompt_chars = sum(len(b) for b in req.system_blocks) + len(req.user)
        # Pretend everything but the user message was served from cache after the first call.
        cached = sum(len(b) for b in req.system_blocks) // 4 if len(self.requests) > 1 else 0
        return ChatResult(data=self.responder(req),
                          usage=Usage(input_tokens=prompt_chars // 4, cached_input_tokens=cached,
                                      output_tokens=100),
                          model=req.model)

    def of_kind(self, kind: str) -> list[ChatRequest]:
        return [r for r in self.requests if request_kind(r) == kind]


def request_kind(req: ChatRequest) -> str:
    first = req.system_blocks[0]
    if "reviewing a pull request" in first:
        return "review"
    if "structural index" in first:
        return "summary"
    if "reusable engineering conventions" in first:
        return "extract"
    if "compare two engineering conventions" in first:
        return "classify"
    return "unknown"


def default_answer(req: ChatRequest) -> dict:
    kind = request_kind(req)
    if kind == "review":
        return {"summary": "Looks fine.", "findings": []}
    if kind == "summary":
        path = re.search(r"<file path='([^']+)'", req.user)
        return {"summary": f"Summary of {path.group(1) if path else 'file'}: "
                           + " ".join(re.findall(r"[A-Za-z_]{4,}", req.user)[:30])}
    if kind == "extract":
        return {"rules": []}
    if kind == "classify":
        return {"relation": "novel"}
    return {}


class FakeEmbedder:
    """Deterministic bag-of-words hashing embedder: shared words mean nearby vectors."""

    def __init__(self, model: str = "text-embedding-3-small", dimension: int = 1536):
        self.model = model
        self.dimension = dimension
        self.calls = 0

    def vector(self, text: str) -> list[float]:
        v = [0.0] * self.dimension
        for word in re.findall(r"[a-z0-9_]+", text.lower()):
            h = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")
            v[h % self.dimension] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    async def embed(self, texts: list[str]) -> EmbedResult:
        self.calls += 1
        return EmbedResult([self.vector(t) for t in texts], sum(len(t) // 4 for t in texts))


# ---------------------------------------------------------------------------
# Git fixtures
# ---------------------------------------------------------------------------

_GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@invalid",
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}


class LocalRepo:
    """A real git repository on disk that workspaces fetch from via file://."""

    _clock = itertools.count(1)

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.git("init", "--quiet", "-b", "main", ".")

    def git(self, *args: str) -> str:
        n = next(self._clock)
        env = {**_GIT_ENV, "GIT_AUTHOR_DATE": f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}Z",
               "GIT_COMMITTER_DATE": f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}Z"}
        return subprocess.run(["git", *args], cwd=self.root, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict[str, str | None], message: str = "change") -> str:
        for rel, content in files.items():
            target = self.root / rel
            if content is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
        self.git("add", "-A")
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def branch(self, name: str, at: str) -> None:
        self.git("branch", "-f", name, at)

    def checkout(self, ref: str) -> None:
        self.git("checkout", "--quiet", ref)

    @property
    def url(self) -> str:
        return self.root.as_uri()


# ---------------------------------------------------------------------------
# GitHub
# ---------------------------------------------------------------------------


class FakeGitHub:
    def __init__(self):
        self.prs: dict[tuple[str, int], dict] = {}
        self.files: dict[tuple[str, int], list[dict]] = {}
        self.reviews: dict[tuple[str, int], list[dict]] = {}
        self.review_comment_store: dict[int, list[dict]] = {}
        self.pr_comments: dict[tuple[str, int], list[dict]] = {}
        self.issue_comments: list[tuple[str, int, str]] = []
        self.check_runs: dict[int, dict] = {}
        self.minimized: list[str] = []
        self.reactions: dict[int, list[dict]] = {}
        self.permissions: dict[str, str] = {}
        self.reject_inline_once = False
        self._ids = itertools.count(1000)
        # Task Orchestrator
        self.git_host = "https://github.com"
        self.remotes: dict[str, LocalRepo] = {}       # full name -> repo behind branch_head
        self.issues: dict[tuple[str, int], dict] = {}
        self.issue_comment_store: dict[tuple[str, int], list[dict]] = {}
        self.labels: dict[tuple[str, int], set[str]] = {}
        self.pulls: list[dict] = []
        self.suite_runs: dict[int, list[dict]] = {}
        self.scoped: list[tuple[str, dict]] = []

    async def token(self) -> str:
        return "fake-token"

    async def pr(self, repo, number):
        return self.prs.get((repo, number), {"number": number, "title": "PR", "labels": [],
                                             "body": ""})

    async def pr_files(self, repo, number):
        return self.files.get((repo, number), [])

    async def pr_reviews(self, repo, number):
        return self.reviews.get((repo, number), [])

    async def review_comments(self, repo, number, review_id):
        return self.review_comment_store.get(review_id, [])

    async def pr_review_comments(self, repo, number):
        return self.pr_comments.get((repo, number), [])

    async def post_review(self, repo, number, *, commit_id, body, comments):
        if comments and self.reject_inline_once:
            self.reject_inline_once = False
            raise GitHubError(422, "line could not be resolved")
        rid = next(self._ids)
        stored = [{"id": next(self._ids), "node_id": f"C_{rid}_{i}", **c}
                  for i, c in enumerate(comments)]
        self.review_comment_store[rid] = stored
        review = {"id": rid, "body": body, "commit_id": commit_id,
                  "user": {"login": "harness[bot]", "type": "Bot"}, "comments": stored}
        self.reviews.setdefault((repo, number), []).append(review)
        return {"id": rid}

    async def minimize(self, node_id):
        self.minimized.append(node_id)

    async def comment_on_issue(self, repo, number, body):
        self.issue_comments.append((repo, number, body))
        return {"id": next(self._ids)}

    async def comment_reactions(self, repo, comment_id, etag):
        return self.reactions.get(comment_id, []), f'"{comment_id}"'

    async def permission(self, repo, login):
        return self.permissions.get(login, "write")

    async def create_check_run(self, repo, *, name, head_sha, status="in_progress"):
        cid = next(self._ids)
        self.check_runs[cid] = {"name": name, "head_sha": head_sha, "status": status}
        return cid

    async def complete_check_run(self, repo, check_run_id, *, conclusion, title, summary):
        self.check_runs[check_run_id].update(status="completed", conclusion=conclusion,
                                             title=title)

    # -- tasks -------------------------------------------------------------

    async def scoped_token(self, repo, permissions):
        self.scoped.append((repo, permissions))
        return "scoped-" + "-".join(f"{k}:{v}" for k, v in sorted(permissions.items()))

    async def issue(self, repo, number):
        return self.issues.get((repo, number), {"number": number, "title": "Issue",
                                                "body": "", "state": "open", "labels": [],
                                                "user": {"login": "reporter"}})

    async def list_issue_comments(self, repo, number, limit=100):
        return self.issue_comment_store.get((repo, number), [])

    async def add_labels(self, repo, number, labels):
        self.labels.setdefault((repo, number), set()).update(labels)

    async def remove_label(self, repo, number, label):
        self.labels.setdefault((repo, number), set()).discard(label)

    async def branch_head(self, repo, branch):
        remote = self.remotes.get(repo)
        if remote is None:
            return None
        try:
            return remote.git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
        except subprocess.CalledProcessError:
            return None

    async def file_at(self, repo, path, ref):
        remote = self.remotes.get(repo)
        try:
            return remote.git("show", f"{ref}:{path}").encode() + b"\n" if remote else None
        except subprocess.CalledProcessError:
            return None

    async def create_pull(self, repo, *, title, head, base, body, draft=True):
        pr = {"number": next(self._ids), "title": title, "head": head, "base": base,
              "body": body, "draft": draft, "state": "open"}
        self.pulls.append(pr)
        return pr

    async def find_pull(self, repo, *, head_owner, branch):
        return next((p for p in self.pulls if p["head"] == branch), None)

    async def suite_check_runs(self, repo, suite_id):
        return self.suite_runs.get(suite_id, [])

    async def check_run_annotations(self, repo, check_run_id):
        return []

    async def review_threads(self, repo, number):
        return []

    async def graphql(self, query, variables):
        return {}

    def comments_on(self, repo: str, number: int) -> list[str]:
        return [b for r, n, b in self.issue_comments if (r, n) == (repo, number)]

    @property
    def posted(self) -> list[dict]:
        return [r for rs in self.reviews.values() for r in rs]


class FakeSandbox:
    """Records launches; the test plays the sandbox through the callback endpoints."""

    name = "docker"

    def __init__(self):
        self.launched: list[Any] = []
        self.terminated: list[str] = []
        self.states: dict[str, str] = {}
        self.fail_next = False

    async def launch(self, spec):
        from harness.tasks.sandbox import SandboxError, SandboxRef

        if self.fail_next:
            self.fail_next = False
            raise SandboxError("throttled")
        self.launched.append(spec)
        ref = f"c{spec.run_id}"
        self.states[ref] = "running"
        return SandboxRef(self.name, ref, spec.run_id)

    async def status(self, ref):
        return self.states.get(ref.ref, "stopped")

    async def terminate(self, ref):
        self.terminated.append(ref.ref)
        self.states[ref.ref] = "stopped"

    async def list_running(self):
        from harness.tasks.sandbox import SandboxRef

        return [SandboxRef(self.name, r, int(r[1:]) if r[1:].isdigit() else None)
                for r, st in self.states.items() if st == "running"]


def make_services(repos: dict[str, LocalRepo], *, chat: FakeChat | None = None,
                  embedder: FakeEmbedder | None = None, github: FakeGitHub | None = None,
                  sandbox: FakeSandbox | None = None) -> Services:
    gh = github or FakeGitHub()
    for name, repo in repos.items():
        gh.remotes.setdefault(name, repo)

    async def open_workspace(_gh: Any, full_name: str) -> Workspace:
        return await Workspace.open(remote_url=repos[full_name].url, token=None,
                                    quota_bytes=1 << 30, allow_local=True)

    return Services(chat=chat or FakeChat(), embedder=embedder or FakeEmbedder(),
                    github_for=lambda _iid, _url: gh, open_workspace=open_workspace,
                    bot_login="harness[bot]", sandbox=sandbox or FakeSandbox())
