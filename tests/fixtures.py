"""Synthetic GitHub webhook payloads (no real tenant data)."""

from __future__ import annotations

import json

from harness.github.webhooks import sign

INSTALLATION = {
    "id": 1,
    "account": {"login": "acme", "type": "Organization"},
    "access_tokens_url": "https://api.github.com/app/installations/1/access_tokens",
}
REPO = {"id": 100, "full_name": "acme/widgets", "default_branch": "main", "archived": False}


def installation_created(iid: int = 1) -> dict:
    return {
        "action": "created",
        "installation": {**INSTALLATION, "id": iid},
        "repositories": [{"id": 100, "full_name": "acme/widgets", "private": True}],
    }


def pull_request(action: str = "opened", *, number: int = 7, head: str = "abc123",
                 draft: bool = False, fork: bool = False, merged: bool = False,
                 base_ref: str = "main", iid: int = 1, base: str = "base000",
                 title: str = "Add widget", merge_sha: str | None = None) -> dict:
    head_repo = {"id": 999 if fork else REPO["id"]}
    return {
        "action": action,
        "installation": {"id": iid},
        "repository": REPO,
        "pull_request": {
            "number": number,
            "title": title,
            "draft": draft,
            "merged": merged,
            "merge_commit_sha": (merge_sha or "m" + head) if merged else None,
            "head": {"sha": head, "repo": head_repo},
            "base": {"ref": base_ref, "sha": base},
        },
    }


def signed(payload: dict, *, event: str, delivery: str, secret: str = "test-secret"
           ) -> tuple[bytes, dict]:
    body = json.dumps(payload).encode()
    return body, {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": sign(secret, body),
        "Content-Type": "application/json",
    }
