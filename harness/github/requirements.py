"""What the GitHub App must be granted, and a check against what it has.

``deploy/github-app-manifest.json`` is generated from the same constants (a test keeps
them in step). ``harness doctor github`` compares them with the App's configuration
and with each installation: an installation keeps its old grant until the account
owner accepts a permission change, so both must be checked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from harness.github.app import GitHubApp, raise_for_rate_limit

LEVEL = {"none": 0, "read": 1, "write": 2, "admin": 3}

REQUIRED_PERMISSIONS: dict[str, str] = {
    "metadata": "read",        # repository and collaborator-permission lookups
    "contents": "write",       # Code Agent clones; Task Orchestrator pushes agent branches
    "pull_requests": "write",  # reviews, review comments, minimizing, draft agent PRs
    "issues": "write",         # task status labels and comments on issues
    "checks": "write",         # the harness/review check run; CI failure details
    "organization_projects": "write",  # Projects v2 task source (Status write-back)
}
# Deliberately absent: `workflows` (agents must never be able to push CI changes,
# task-orchestrator/spec.md §7.2) and `administration`.

# installation and installation_repositories are always delivered and cannot be chosen.
REQUIRED_EVENTS: list[str] = [
    "check_suite",                  # CI failures on agent branches (iterations)
    "issue_comment",                # /agent commands
    "issues",                       # agent:ready label, assignment, close
    "projects_v2_item",             # Projects v2 Status changes
    "pull_request",
    "pull_request_review_comment",  # feedback: deleted comments
    "pull_request_review_thread",   # feedback: resolved threads
    "repository",                   # renames, archive, default-branch changes
]


@dataclass
class Grant:
    subject: str                    # "app" or "installation <id> (<login>)"
    missing_permissions: dict[str, str] = field(default_factory=dict)  # name -> "has/needs"
    missing_events: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing_permissions and not self.missing_events


def check_grant(subject: str, permissions: dict[str, str] | None,
                events: list[str] | None) -> Grant:
    grant = Grant(subject)
    permissions = permissions or {}
    for name, needed in REQUIRED_PERMISSIONS.items():
        has = permissions.get(name, "none")
        if LEVEL.get(has, 0) < LEVEL[needed]:
            grant.missing_permissions[name] = f"{has} (needs {needed})"
    if LEVEL.get(permissions.get("workflows", "none"), 0) >= LEVEL["write"]:
        grant.missing_permissions["workflows"] = f"{permissions['workflows']} (must be none)"
    have_events = set(events or [])
    grant.missing_events = [e for e in REQUIRED_EVENTS if e not in have_events]
    return grant


def manifest(*, name: str = "pg-swe-harness", url: str = "https://example.invalid",
             webhook_url: str = "https://example.invalid/webhooks/github") -> dict[str, Any]:
    """A GitHub App manifest (https://docs.github.com/apps/sharing-github-apps/
    registering-a-github-app-from-a-manifest) with the required grant."""
    return {
        "name": name,
        "url": url,
        "hook_attributes": {"url": webhook_url, "active": True},
        "public": False,
        "default_permissions": dict(REQUIRED_PERMISSIONS),
        "default_events": list(REQUIRED_EVENTS),
    }


async def check_app(app: GitHubApp, api_url: str = "https://api.github.com",
                    *, client: httpx.AsyncClient | None = None,
                    installation_id: int | None = None) -> list[Grant]:
    """Check the App's own configuration, then each installation (or just one)."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    headers = {"Authorization": f"Bearer {app.app_jwt()}",
               "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    base = api_url.rstrip("/")
    try:
        async def get(path: str, params: dict | None = None) -> httpx.Response:
            resp = await client.get(f"{base}{path}", headers=headers, params=params)
            raise_for_rate_limit(resp)
            resp.raise_for_status()
            return resp

        body = (await get("/app")).json()
        grants = [check_grant(f"app {body.get('slug', '')}".strip(), body.get("permissions"),
                              body.get("events"))]
        if installation_id is not None:
            installs = [(await get(f"/app/installations/{installation_id}")).json()]
        else:
            installs, page = [], 1
            while True:
                batch = (await get("/app/installations",
                                   {"per_page": 100, "page": page})).json()
                installs += batch
                if len(batch) < 100:
                    break
                page += 1
        for inst in installs:
            login = (inst.get("account") or {}).get("login", "?")
            grants.append(check_grant(f"installation {inst['id']} ({login})",
                                      inst.get("permissions"), inst.get("events")))
        return grants
    finally:
        if own:
            await client.aclose()
