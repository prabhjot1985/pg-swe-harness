"""Installation-scoped GitHub REST/GraphQL client used by the agents.

Tokens come from :class:`harness.github.app.GitHubApp` (memory only). Every
response passes through :func:`raise_for_rate_limit`, so a 403/429 rate limit
surfaces as :class:`RateLimited` and pauses the tenant (spec.md §5.4).
"""

from __future__ import annotations

from typing import Any

import httpx

from harness.github.app import GitHubApp, raise_for_rate_limit

_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
MAX_PR_FILES = 3000  # GitHub's cap on GET /pulls/{n}/files


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub {status}: {message}")
        self.status = status


class GitHubClient:
    def __init__(self, app: GitHubApp, installation_id: int, api_url: str,
                 *, client: httpx.AsyncClient | None = None):
        self._app = app
        self.installation_id = installation_id
        self.api_url = api_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=30)

    async def token(self) -> str:
        return await self._app.installation_token(self.installation_id, self.api_url)

    @property
    def git_host(self) -> str:
        """Base URL for git over HTTPS (github.com or a GHES host)."""
        if self.api_url == "https://api.github.com":
            return "https://github.com"
        return self.api_url.removesuffix("/api/v3")

    async def request(self, method: str, path: str, *, json: Any = None,
                      params: dict | None = None, headers: dict | None = None,
                      ok: tuple[int, ...] = ()) -> httpx.Response:
        url = path if path.startswith("http") else f"{self.api_url}{path}"
        hdrs = {**_HEADERS, "Authorization": f"Bearer {await self.token()}", **(headers or {})}
        resp = await self._client.request(method, url, json=json, params=params, headers=hdrs)
        if resp.status_code == 401:
            self._app.forget(self.installation_id)
        raise_for_rate_limit(resp)
        if resp.status_code >= 400 and resp.status_code not in ok:
            raise GitHubError(resp.status_code, resp.text[:300])
        return resp

    async def paginate(self, path: str, *, params: dict | None = None,
                       limit: int = 10_000) -> list[Any]:
        out: list[Any] = []
        url: str | None = path
        query = {"per_page": 100, **(params or {})}
        while url and len(out) < limit:
            resp = await self.request("GET", url, params=query)
            out.extend(resp.json())
            url = resp.links.get("next", {}).get("url")
            query = None  # the next link already carries the query
        return out[:limit]

    async def graphql(self, query: str, variables: dict) -> dict:
        url = f"{self.api_url}/graphql" if self.api_url == "https://api.github.com" \
            else f"{self.api_url.removesuffix('/v3')}/graphql"
        resp = await self.request("POST", url, json={"query": query, "variables": variables})
        body = resp.json()
        if body.get("errors"):
            raise GitHubError(200, str(body["errors"])[:300])
        return body.get("data") or {}

    # -- pull requests ---------------------------------------------------------

    async def pr_files(self, repo: str, number: int) -> list[dict]:
        """Changed files of a PR: ``filename``, ``status``, ``previous_filename``."""
        return await self.paginate(f"/repos/{repo}/pulls/{number}/files", limit=MAX_PR_FILES)

    async def pr(self, repo: str, number: int) -> dict:
        return (await self.request("GET", f"/repos/{repo}/pulls/{number}")).json()

    async def pr_reviews(self, repo: str, number: int) -> list[dict]:
        return await self.paginate(f"/repos/{repo}/pulls/{number}/reviews")

    async def review_comments(self, repo: str, number: int, review_id: int) -> list[dict]:
        return await self.paginate(f"/repos/{repo}/pulls/{number}/reviews/{review_id}/comments")

    async def pr_review_comments(self, repo: str, number: int) -> list[dict]:
        return await self.paginate(f"/repos/{repo}/pulls/{number}/comments")

    async def post_review(self, repo: str, number: int, *, commit_id: str, body: str,
                          comments: list[dict]) -> dict:
        resp = await self.request(
            "POST", f"/repos/{repo}/pulls/{number}/reviews",
            json={"commit_id": commit_id, "body": body, "event": "COMMENT",
                  "comments": comments},
            ok=(422,))
        if resp.status_code == 422:
            raise GitHubError(422, resp.text[:300])
        return resp.json()

    async def minimize(self, node_id: str) -> None:
        await self.graphql(
            "mutation($id: ID!) { minimizeComment(input: {subjectId: $id,"
            " classifier: OUTDATED}) { minimizedComment { isMinimized } } }",
            {"id": node_id})

    async def comment_on_issue(self, repo: str, number: int, body: str) -> dict:
        return (await self.request("POST", f"/repos/{repo}/issues/{number}/comments",
                                   json={"body": body})).json()

    async def comment_reactions(self, repo: str, comment_id: int, etag: str | None
                                ) -> tuple[list[dict] | None, str | None]:
        """Reactions on a PR review comment; ``None`` when unchanged (304)."""
        resp = await self.request(
            "GET", f"/repos/{repo}/pulls/comments/{comment_id}/reactions",
            headers={"If-None-Match": etag} if etag else None, ok=(304, 404))
        if resp.status_code in (304, 404):
            return None, etag
        return resp.json(), resp.headers.get("ETag")

    async def permission(self, repo: str, login: str) -> str:
        resp = await self.request("GET", f"/repos/{repo}/collaborators/{login}/permission",
                                  ok=(404,))
        if resp.status_code == 404:
            return "none"
        return resp.json().get("permission", "none")

    # -- check runs ------------------------------------------------------------

    async def create_check_run(self, repo: str, *, name: str, head_sha: str,
                               status: str = "in_progress") -> int:
        resp = await self.request("POST", f"/repos/{repo}/check-runs",
                                  json={"name": name, "head_sha": head_sha, "status": status})
        return resp.json()["id"]

    async def complete_check_run(self, repo: str, check_run_id: int, *, conclusion: str,
                                 title: str, summary: str) -> None:
        await self.request("PATCH", f"/repos/{repo}/check-runs/{check_run_id}",
                           json={"status": "completed", "conclusion": conclusion,
                                 "output": {"title": title, "summary": summary}})

    # -- tasks (task-orchestrator/spec.md §3, §8, §9) --------------------------

    async def scoped_token(self, repo: str, permissions: dict[str, str]) -> str:
        token, _ = await self._app.scoped_token(self.installation_id, self.api_url,
                                                repository=repo, permissions=permissions)
        return token

    async def issue(self, repo: str, number: int) -> dict:
        return (await self.request("GET", f"/repos/{repo}/issues/{number}")).json()

    async def list_issue_comments(self, repo: str, number: int, limit: int = 100) -> list[dict]:
        return await self.paginate(f"/repos/{repo}/issues/{number}/comments", limit=limit)

    async def add_labels(self, repo: str, number: int, labels: list[str]) -> None:
        await self.request("POST", f"/repos/{repo}/issues/{number}/labels",
                           json={"labels": labels})

    async def remove_label(self, repo: str, number: int, label: str) -> None:
        from urllib.parse import quote

        await self.request("DELETE", f"/repos/{repo}/issues/{number}/labels/"
                           f"{quote(label, safe='')}", ok=(404,))

    async def branch_head(self, repo: str, branch: str) -> str | None:
        from urllib.parse import quote

        resp = await self.request("GET", f"/repos/{repo}/git/ref/heads/{quote(branch)}",
                                  ok=(404, 409))
        if resp.status_code != 200:
            return None
        return resp.json()["object"]["sha"]

    async def file_at(self, repo: str, path: str, ref: str) -> bytes | None:
        resp = await self.request("GET", f"/repos/{repo}/contents/{path}",
                                  params={"ref": ref},
                                  headers={"Accept": "application/vnd.github.raw+json"},
                                  ok=(404,))
        return None if resp.status_code == 404 else resp.content

    async def create_pull(self, repo: str, *, title: str, head: str, base: str, body: str,
                          draft: bool = True) -> dict:
        return (await self.request("POST", f"/repos/{repo}/pulls", json={
            "title": title, "head": head, "base": base, "body": body, "draft": draft,
            "maintainer_can_modify": False})).json()

    async def find_pull(self, repo: str, *, head_owner: str, branch: str) -> dict | None:
        resp = await self.request("GET", f"/repos/{repo}/pulls",
                                  params={"head": f"{head_owner}:{branch}", "state": "all"})
        pulls = resp.json()
        return pulls[0] if pulls else None

    async def suite_check_runs(self, repo: str, suite_id: int) -> list[dict]:
        resp = await self.request("GET", f"/repos/{repo}/check-suites/{suite_id}/check-runs",
                                  params={"per_page": 100})
        return resp.json().get("check_runs", [])

    async def check_run_annotations(self, repo: str, check_run_id: int) -> list[dict]:
        resp = await self.request("GET", f"/repos/{repo}/check-runs/{check_run_id}/"
                                  "annotations", params={"per_page": 50}, ok=(403, 404))
        return resp.json() if resp.status_code == 200 else []

    async def review_threads(self, repo: str, number: int) -> list[dict]:
        owner, name = repo.split("/", 1)
        data = await self.graphql(
            """query($owner: String!, $name: String!, $number: Int!) {
                 repository(owner: $owner, name: $name) { pullRequest(number: $number) {
                   reviewThreads(first: 50) { nodes { isResolved path line
                     comments(first: 1) { nodes { body author { login } } } } } } } }""",
            {"owner": owner, "name": name, "number": number})
        pr = ((data.get("repository") or {}).get("pullRequest") or {})
        return (pr.get("reviewThreads") or {}).get("nodes") or []


def is_bot(user: dict | None, bot_login: str | None = None) -> bool:
    """Bots (including this harness) never feed learning or feedback."""
    if not user:
        return True
    return user.get("type") == "Bot" or (bot_login is not None and user.get("login") == bot_login)
