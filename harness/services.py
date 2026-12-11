"""External dependencies of the job handlers, injectable for tests and evals."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.agents.code.workspace import Workspace
from harness.config import Settings
from harness.github.app import GitHubApp
from harness.github.client import GitHubClient
from harness.llm import ChatModel, Embedder, build_models


@dataclass
class Services:
    chat: ChatModel
    embedder: Embedder
    # (installation_id, api_url) -> client; Any so tests can pass a fake.
    github_for: Callable[[int, str], Any]
    # (github client, 'org/repo') -> scratch workspace
    open_workspace: Callable[[Any, str], Awaitable[Workspace]]
    bot_login: str | None = None
    # Task Orchestrator: the sandbox provider, and a workspace that can push to one repo
    # (a write token scoped to it). Defaults to open_workspace when unset (tests).
    sandbox: Any = None
    open_push_workspace: Callable[[Any, str], Awaitable[Workspace]] | None = None

    def __post_init__(self) -> None:
        if self.open_push_workspace is None:
            self.open_push_workspace = self.open_workspace


def build_services(settings: Settings) -> Services:
    if not (settings.github_app_id and settings.github_private_key_path):
        raise RuntimeError("HARNESS_GITHUB_APP_ID and HARNESS_GITHUB_PRIVATE_KEY_PATH are required")
    app = GitHubApp(settings.github_app_id, Path(settings.github_private_key_path).read_text())
    clients: dict[int, GitHubClient] = {}

    def github_for(installation_id: int, api_url: str) -> GitHubClient:
        client = clients.get(installation_id)
        if client is None or client.api_url != api_url.rstrip("/"):
            client = clients[installation_id] = GitHubClient(app, installation_id, api_url)
        return client

    async def open_workspace(gh: GitHubClient, full_name: str) -> Workspace:
        return await Workspace.open(remote_url=f"{gh.git_host}/{full_name}.git",
                                    token=await gh.token(),
                                    quota_bytes=settings.code_workspace_quota_bytes)

    async def open_push_workspace(gh: GitHubClient, full_name: str) -> Workspace:
        token = await gh.scoped_token(full_name, {"contents": "write",
                                                  "pull_requests": "write"})
        return await Workspace.open(remote_url=f"{gh.git_host}/{full_name}.git", token=token,
                                    quota_bytes=settings.code_workspace_quota_bytes)

    from harness.tasks.sandbox import build_provider

    chat, embedder = build_models(settings)
    bot = f"{settings.github_app_slug}[bot]" if settings.github_app_slug else None
    return Services(chat=chat, embedder=embedder, github_for=github_for,
                    open_workspace=open_workspace, bot_login=bot,
                    sandbox=build_provider(settings), open_push_workspace=open_push_workspace)
