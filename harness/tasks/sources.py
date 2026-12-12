"""Task sources (task-orchestrator/spec.md §3.1, §3.2): fetching the spec, writing
status back, and checking the item is still wanted. Worker side only.

* ``github_issue`` / ``pr_comment``: labels and comments on the issue or PR.
* ``github_project``: the linked issue plus the Projects v2 Status field via GraphQL.
"""

from __future__ import annotations

import logging
from typing import Any

from harness.github.client import GitHubError, is_bot
from harness.tasks import intake as task_intake
from harness.tasks.spec import (
    BODY_MAX_CHARS,
    COMMENT_MAX_CHARS,
    MAX_COMMENTS,
    Budget,
    TaskSpec,
    acceptance_criteria,
    cap,
    path_mentions,
)
from harness.tenant_settings import TaskSettings

log = logging.getLogger(__name__)

MARKER = "<!-- pg-swe-harness:task -->"

PROJECT_ITEM_QUERY = """
query($id: ID!) { node(id: $id) { ... on ProjectV2Item {
  id
  project { id field(name: "Status") { ... on ProjectV2SingleSelectField {
    id options { id name } } } }
  content { __typename ... on Issue { number title body url state
    repository { databaseId nameWithOwner } } } } } }
"""
PROJECT_STATUS_MUTATION = """
mutation($p: ID!, $i: ID!, $f: ID!, $o: String!) {
  updateProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f,
                                        value: {singleSelectOptionId: $o}}) {
    projectV2Item { id } } }
"""
PROJECT_STATUS = {"started": "In Progress", "pr_open": "In Review"}

MESSAGES = {
    "live": "This task is already in progress{pr}.",
    "merged": "This task's pull request was already merged{pr}. Open a new issue for "
              "further work.",
    "draft_item": "Draft Project items can't be worked on: convert the item to an issue "
                  "first.",
    "unauthorized": "Only people with `{perm}` access to this repository can start agent "
                    "work, so nothing was started.",
    "not_enabled": "Agent tasks are not enabled for this repository.",
    "spend_ceiling": "This installation has reached its monthly spend ceiling, so the "
                     "task was not started.",
    "budget_exhausted": "The agent has used its iteration or spend budget for this task "
                        "and will stop responding to automatic triggers. What remains:\n\n"
                        "{detail}\n\nA maintainer can grant one more iteration with "
                        "`/agent fix <instructions>`.",
    "started": "Working on this (run {run}). I'll open a draft pull request when done.",
    "iterating": "Working on {trigger} feedback (run {run}).",
    "no_changes": "The agent finished without changing any code. Its explanation:\n\n"
                  "{detail}",
    "rejected": "The agent's changes were rejected by a guardrail (`{detail}`), so nothing "
                "was pushed.",
    "setup_failed": "`.agentharness/setup.sh` failed, so the agent did not run. Log tail:"
                    "\n\n```\n{detail}\n```",
    "failed": "The agent run failed: {detail}",
    "pr_open": "Opened draft pull request #{pr_number}.",
    "pushed": "Pushed new commits to #{pr_number} ({trigger}).",
}


def message(key: str, **kw: Any) -> str:
    kw.setdefault("pr", "")
    return MESSAGES[key].format(**kw) + "\n\n" + MARKER


class IssueSource:
    """``github_issue`` and ``pr_comment``: the item is an issue or a PR in the repo."""

    def __init__(self, gh, task: dict, repo: str):
        self.gh, self.task, self.repo = gh, task, repo

    @property
    def number(self) -> int:
        return self.task["source_number"]

    async def fetch_spec(self, *, base_branch: str, ts: TaskSettings, bot_login: str | None,
                         known_paths: set[str]) -> TaskSpec:
        issue = await self.gh.issue(self.repo, self.number)
        comments = []
        for c in (await self.gh.list_issue_comments(self.repo, self.number))[-50:]:
            body = c.get("body") or ""
            if is_bot(c.get("user"), bot_login) or MARKER in body:
                continue
            if task_intake.parse_command(body) is not None:
                continue  # the trigger itself; its text is in instructions_untrusted
            comments.append(f"{(c.get('user') or {}).get('login', '?')}: "
                            f"{cap(body, COMMENT_MAX_CHARS)}")
        body = issue.get("body") or ""
        stored = self.task.get("spec") or {}
        hints = [p for p in path_mentions(issue.get("title") or "", body) if p in known_paths]
        return TaskSpec(
            task_id=self.task["id"], repo=self.repo, base_branch=base_branch,
            title=issue.get("title") or self.task["title"],
            body_untrusted=cap(body, BODY_MAX_CHARS),
            comments_untrusted=comments[-MAX_COMMENTS:],
            instructions_untrusted=stored.get("instructions_untrusted") or "",
            author=(issue.get("user") or {}).get("login", ""),
            acceptance_criteria=acceptance_criteria(body),
            labels=[lb.get("name", "") for lb in issue.get("labels") or []],
            linked_files_hint=hints,
            budget=Budget(max_wall_clock_s=ts.max_wall_clock_s,
                          max_usd_per_run=float(ts.max_usd_per_run),
                          max_iterations=ts.max_iterations))

    async def is_still_wanted(self) -> bool:
        issue = await self.gh.issue(self.repo, self.number)
        return issue.get("state") == "open"

    async def comment(self, text: str, *, on_pr: int | None = None) -> None:
        try:
            await self.gh.comment_on_issue(self.repo, on_pr or self.number, text)
        except GitHubError as exc:
            log.warning("status comment failed", extra={"status": exc.status})

    async def write_status(self, stage: str, ts: TaskSettings, **kw: Any) -> None:
        """Labels and a comment for one stage (§3.2)."""
        try:
            if self.task["source"] == "github_issue":
                if stage == "started":
                    await self.gh.remove_label(self.repo, self.number, ts.trigger_label)
                    await self.gh.add_labels(self.repo, self.number,
                                             [task_intake.WORKING_LABEL])
                elif stage == "pr_open":
                    await self.gh.remove_label(self.repo, self.number,
                                               task_intake.WORKING_LABEL)
                    await self.gh.add_labels(self.repo, self.number,
                                             [task_intake.PR_OPEN_LABEL])
                elif stage in ("failed", "rejected", "no_changes", "setup_failed",
                               "budget_exhausted"):
                    await self.gh.remove_label(self.repo, self.number,
                                               task_intake.WORKING_LABEL)
        except GitHubError as exc:
            log.warning("status labels failed", extra={"status": exc.status, "stage": stage})
        if stage in MESSAGES:
            await self.comment(message(stage, **kw))


class ProjectSource(IssueSource):
    """``github_project``: the linked issue, plus the item's Status field."""

    async def write_status(self, stage: str, ts: TaskSettings, **kw: Any) -> None:
        await super().write_status(stage, ts, **kw)
        item = self.task.get("project_item") or {}
        option = (item.get("options") or {}).get(PROJECT_STATUS.get(stage, ""))
        if not option or not item.get("field_id"):
            return
        try:
            await self.gh.graphql(PROJECT_STATUS_MUTATION, {
                "p": item["project_id"], "i": item["item_id"], "f": item["field_id"],
                "o": option})
        except GitHubError as exc:
            log.warning("project status update failed", extra={"status": exc.status})


def source_for(gh, task: dict, repo: str) -> IssueSource:
    if task["source"] == "github_project":
        return ProjectSource(gh, task, repo)
    if task["source"] in ("github_issue", "pr_comment"):
        return IssueSource(gh, task, repo)
    raise ValueError(f"unsupported task source {task['source']!r}")


async def resolve_project_item(gh, item_id: str) -> dict | None:
    """``{issue, repo_id, repo, project_item}`` for an item linked to an issue."""
    data = await gh.graphql(PROJECT_ITEM_QUERY, {"id": item_id})
    node = data.get("node") or {}
    content = node.get("content") or {}
    if content.get("__typename") != "Issue":
        return None
    field = ((node.get("project") or {}).get("field")) or {}
    return {
        "number": content["number"], "title": content.get("title") or "",
        "body": content.get("body") or "", "url": content.get("url") or "",
        "repo_id": content["repository"]["databaseId"],
        "repo": content["repository"]["nameWithOwner"],
        "project_item": {"item_id": node["id"], "project_id": node["project"]["id"],
                         "field_id": field.get("id"),
                         "options": {o["name"]: o["id"] for o in field.get("options") or []}},
    }
