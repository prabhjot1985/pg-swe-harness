"""M1 rollout tooling: golden-case mining, App permission checks, shadow-week labels."""

from __future__ import annotations

import json
import subprocess
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from psycopg.types.json import Jsonb

from harness.api.app import create_app
from harness.evals import mine
from harness.evals.cases import load_cases, materialize
from harness.github import requirements
from tests import fixtures as fx
from tests.test_api import send

ADMIN = {"Authorization": "Bearer admin-token"}
ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Mining fix-reversal cases
# ---------------------------------------------------------------------------

def _commit(repo: Path, files: dict[str, str], message: str, when: str) -> str:
    for rel, content in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(content)
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@invalid", "GIT_AUTHOR_DATE": when,
           "GIT_COMMITTER_DATE": when, "PATH": "/usr/bin:/bin:/opt/homebrew/bin"}
    subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=repo, env=env, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def history(tmp_path: Path) -> dict[str, str | Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", "."], cwd=repo, check=True)
    page = "def paginate(items, page, size):\n    start = page * size\n" \
           "    return items[start:start + size]\n"
    base = _commit(repo, {"app/pages.py": page, "README.md": "x\n"}, "initial",
                   "2026-01-01T00:00:00Z")
    buggy = page.replace("    start = page * size\n", "    start = (page + 1) * size\n")
    bug = _commit(repo, {"app/pages.py": buggy}, "Support 1-based pages",
                  "2026-01-02T00:00:00Z")
    # Shift the line numbers so the case must use the bug commit's numbering.
    shifted = "import math\n\n\n" + buggy
    _commit(repo, {"app/pages.py": shifted}, "Add import", "2026-01-03T00:00:00Z")
    _commit(repo, {"README.md": "y\n"}, "fix typo in readme", "2026-01-04T00:00:00Z")
    fixed = shifted.replace("(page + 1) * size", "(page - 1) * size")
    fix = _commit(repo, {"app/pages.py": fixed}, "Fix off-by-one in paginate",
                  "2026-01-05T00:00:00Z")
    return {"repo": repo, "base": base, "bug": bug, "fix": fix}


def test_fix_detection_and_category():
    assert mine.is_fix("Fix off-by-one in paginate")
    assert mine.is_fix("hotfix: crash on empty list")
    assert not mine.is_fix("fix typo in readme")
    assert not mine.is_fix("Fix flaky tests")
    assert not mine.is_fix("Add pagination")
    assert mine.guess_category("fix SQL injection in search") == "security"
    assert mine.guess_category("fix: errors were silently swallowed") == "observability"
    assert mine.guess_category("fix off-by-one") == "logic"
    assert mine.is_reviewable_path("app/pages.py")
    assert not mine.is_reviewable_path("tests/test_pages.py")
    assert not mine.is_reviewable_path("docs/guide.md")
    assert mine.merge_ranges([5, 1, 2, 3, 9]) == [(1, 5), (9, 9)]


def test_mine_reverses_a_fix(history, tmp_path):
    report = mine.mine(history["repo"])
    assert report.examined == 1  # the typo fix is not examined
    [cand] = report.candidates
    fixture = cand.data["fixture"]
    assert (fixture["base"], fixture["head"]) == (history["base"], history["bug"])
    # Line 2 in the bug commit, although it is line 5 by the time of the fix.
    assert cand.data["expected_findings"] == [
        {"file": "app/pages.py", "line_start": 2, "line_end": 2, "category": "logic",
         "severity": "medium"}]
    assert cand.data["curation"]["status"] == "candidate"
    assert cand.data["curation"]["fix_commit"] == history["fix"]

    out = tmp_path / "mined"
    assert len(mine.write_candidates(report, out / "logic")) == 1
    assert mine.write_candidates(report, out / "logic") == []  # never overwrites
    assert load_cases(out) == []  # candidates are not loaded until accepted

    path = next((out / "logic").glob("*.json"))
    data = json.loads(path.read_text())
    data["curation"]["status"] = "accepted"
    data["fixture"]["repo"] = str(history["repo"])  # a plain path works too
    path.write_text(json.dumps(data))
    [case] = load_cases(out)
    remote, base, head, tmp = materialize(case)
    assert remote == Path(history["repo"]).resolve().as_uri() and tmp is None
    assert (base, head) == (history["base"], history["bug"])


def test_mine_skips_large_and_old_bug_commits(history):
    assert mine.mine(history["repo"], mine.MineOptions(max_bug_lines=1)).skipped == {
        "bug_commit_too_large": 1}
    assert mine.mine(history["repo"], mine.MineOptions(max_age_days=1)).skipped == {
        "bug_too_old": 1}


# ---------------------------------------------------------------------------
# GitHub App permissions
# ---------------------------------------------------------------------------

def test_manifest_matches_requirements():
    shipped = json.loads((ROOT / "deploy/github-app-manifest.json").read_text())
    assert shipped["default_permissions"] == requirements.REQUIRED_PERMISSIONS
    assert shipped["default_events"] == requirements.REQUIRED_EVENTS


def test_check_grant():
    full = dict(requirements.REQUIRED_PERMISSIONS)
    assert requirements.check_grant("app", {**full, "contents": "write"},
                                    requirements.REQUIRED_EVENTS).ok
    bad = requirements.check_grant("app", {**full, "pull_requests": "read", "checks": "none",
                                           "workflows": "write"}, ["pull_request"])
    assert bad.missing_permissions == {"pull_requests": "read (needs write)",
                                       "checks": "none (needs write)",
                                       "workflows": "write (must be none)"}
    assert set(bad.missing_events) == set(requirements.REQUIRED_EVENTS) - {"pull_request"}


async def test_check_app_reports_lagging_installation():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from harness.github.app import GitHubApp

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    full = dict(requirements.REQUIRED_PERMISSIONS)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"].startswith("Bearer ")
        if request.url.path == "/app":
            return httpx.Response(200, json={"slug": "harness", "permissions": full,
                                             "events": requirements.REQUIRED_EVENTS})
        assert request.url.path == "/app/installations"
        old = {k: v for k, v in full.items() if k != "checks"}
        return httpx.Response(200, json=[
            {"id": 1, "account": {"login": "acme"}, "permissions": full,
             "events": requirements.REQUIRED_EVENTS},
            {"id": 2, "account": {"login": "beta"}, "permissions": old,
             "events": ["pull_request"]}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        grants = await requirements.check_app(GitHubApp("1", pem), client=client)
    assert [(g.subject, g.ok) for g in grants] == [
        ("app harness", True), ("installation 1 (acme)", True),
        ("installation 2 (beta)", False)]
    assert grants[2].missing_permissions == {"checks": "none (needs write)"}


# ---------------------------------------------------------------------------
# Shadow-week labels and report
# ---------------------------------------------------------------------------

@pytest.fixture
async def client(settings, pool):
    app = create_app(settings)
    await app.state.pool.open()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as c:
        yield c
    await app.state.pool.close()


def _finding(fid: str, category: str = "logic") -> dict:
    return {"finding_id": fid, "file": "a.py", "line_start": 1, "line_end": 1,
            "side": "RIGHT", "category": category, "severity": "high", "title": fid,
            "body": f"body of {fid}", "cited_rule_ids": [], "posted_inline": False,
            "github_comment_id": None}


async def _shadow_review(conn, pr_id: int, findings: list[dict], *, days_ago: float,
                         model: str = "m", live: bool = False) -> int:
    cur = await conn.execute(
        "INSERT INTO reviews (installation_id, pull_request_id, head_sha, prompt_version,"
        " model, findings, is_shadow, cost_usd, created_at)"
        " VALUES (1, %s, 'h', 'review-v1', %s, %s, %s, 0.5, now() - %s) RETURNING id",
        (pr_id, model, Jsonb(findings), not live, timedelta(days=days_ago)))
    return (await cur.fetchone())["id"]


async def test_shadow_labels_and_report(client, conn, settings):
    settings.shadow_min_labeled = 4
    await send(client, fx.installation_created(), event="installation", delivery="d1")
    cur = await conn.execute(
        "INSERT INTO pull_requests (installation_id, repo_id, pr_number, title, base_ref,"
        " status, head_sha, base_sha) VALUES (1, 100, 7, 'Add pages', 'main', 'completed',"
        " 'h', 'b') RETURNING id")
    pr_id = (await cur.fetchone())["id"]
    r1 = await _shadow_review(conn, pr_id, [_finding("a"), _finding("b", "security")],
                              days_ago=8)
    r2 = await _shadow_review(conn, pr_id, [_finding("c"), _finding("d")], days_ago=0)
    await _shadow_review(conn, pr_id, [_finding("x")], days_ago=0, model="other")
    await _shadow_review(conn, pr_id, [_finding("live")], days_ago=0, live=True)
    await conn.commit()

    listed = (await client.get("/admin/reviews/shadow?installation_id=1&unlabeled=true",
                               headers=ADMIN)).json()["reviews"]
    assert len(listed) == 3 and listed[-1]["repo"] == "acme/widgets"
    assert listed[-1]["findings"][0]["body"] == "body of a"

    async def label(rid, fid, verdict, **kw):
        return await client.put(f"/admin/reviews/{rid}/findings/{fid}/label", headers=ADMIN,
                                json={"verdict": verdict, **kw})

    assert (await label(r1, "nope", "valid")).status_code == 404
    assert (await label(r1, "a", "maybe")).status_code == 422
    assert (await label(r1, "a", "invalid")).status_code == 200
    assert (await label(r1, "a", "valid", labeled_by="alice")).status_code == 200  # relabel
    await label(r1, "b", "valid")
    await label(r2, "c", "valid")
    await label(r2, "d", "nit", note="style only")

    listed = (await client.get("/admin/reviews/shadow?installation_id=1&unlabeled=true",
                               headers=ADMIN)).json()["reviews"]
    assert [r["findings"][0]["finding_id"] for r in listed] == ["x"]
    all_reviews = (await client.get("/admin/reviews/shadow?installation_id=1",
                                    headers=ADMIN)).json()["reviews"]
    labelled = {f["finding_id"]: f["label"] for r in all_reviews for f in r["findings"]}
    assert labelled["a"]["verdict"] == "valid" and labelled["a"]["labeled_by"] == "alice"

    report = (await client.get("/admin/reviews/shadow/report?installation_id=1",
                               headers=ADMIN)).json()
    current = next(c for c in report["configs"] if c["current"])
    assert (current["reviews"], current["findings"], current["labeled"]) == (2, 4, 4)
    assert (current["valid"], current["nit"], current["precision"]) == (3, 1, 0.75)
    assert current["by_category"]["security"] == {"valid": 1, "invalid": 0, "nit": 0,
                                                  "precision": 1.0}
    assert current["ready"] and report["ready"], current["blockers"]
    other = next(c for c in report["configs"] if not c["current"])
    assert not other["ready"] and other["labeled"] == 0

    await label(r2, "c", "invalid")
    report = (await client.get("/admin/reviews/shadow/report?installation_id=1",
                               headers=ADMIN)).json()
    assert not report["ready"]
    assert (await client.get("/admin/reviews/shadow/report?installation_id=9",
                             headers=ADMIN)).status_code == 404
