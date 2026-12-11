# Component Specification: Delivery Orchestrator (Merge, Release, Deploy, Verify, Promote)

> **Parent spec:** [Platform](../spec.md)
> **Consumes:** tasks and agent PRs from the [Task Orchestrator](../task-orchestrator/spec.md), findings from the [PR Review Agent](../review-agent/spec.md), CI results, and deployment and workflow results from the repo's own pipeline
> **Owned tables:** `environments`, `releases`, `release_changes`, `env_deployments`, `gate_decisions`
> **Runs in:**
> * **`merge_gate` job:** evaluates merge policy for a PR and enqueues it for merge (§6).
> * **`release_cut` job:** chooses the next version and starts the repo's release workflow (§7).
> * **`deploy` / `verify` / `promote` / `rollback` jobs:** move a release through environments (§8–§10).
> * **Delivery reaper loop** (§13).

> **Status:** Draft proposal (`v2`). Nothing here is implemented, and the changes this spec needs in the other specs have **not** been applied yet (§15). Today's specs end at a draft PR that a human merges; this spec describes what comes after.

---

## 1. Purpose and Boundaries

The Task Orchestrator turns an issue into a tested draft PR. The Delivery Orchestrator takes over from there and moves the change into production:

```
 Issue ─► Task Orchestrator ─► draft PR ─► Review Agent ─► CI
                                                 │
                                    ┌────────────▼────────────┐
                                    │ GATE 1: merge policy     │  §6
                                    └────────────┬────────────┘
                                                 ▼
                                GitHub merge queue ─► default branch
                                                 │
                                    ┌────────────▼────────────┐
                                    │ Release: tag + artifact  │  §7  (build once, promote by digest)
                                    └────────────┬────────────┘
                                                 ▼
                                deploy dev ─► verify dev in AWS     §8
                                                 │
                                    ┌────────────▼────────────┐
                                    │ GATE 2: promote policy   │  §9
                                    └────────────┬────────────┘
                                                 ▼
                                deploy prod (progressive) ─► watch  §10
                                                 │
       any failure ─► roll back / revert ─► new task with the failure as context   §11
```

The Delivery Orchestrator owns:
* **Policy:** deciding how much autonomy each change gets, from its risk tier (§4).
* **Gates:** evaluating merge and promotion policy, and recording every decision with its evidence (§6, §9).
* **Coordination:** releases, environment ordering, serialization and supersession (§7, §12).
* **The failure loop:** rolling back, opening revert PRs and creating fix tasks (§11).

Boundaries:
* **It does not build CI/CD.** Builds, tests, tagging, artifact publishing and deployments run in the repo's own pipeline (GitHub Actions in v2) through a pluggable `PipelineProvider` (§5). The harness starts stages and reads results.
* **It never holds cloud credentials.** Deploy credentials live in GitHub Environments and are exchanged for short-lived AWS roles over OIDC inside the repo's workflows. The harness can ask for a deployment; it cannot perform one.
* **GitHub enforces; the harness advises.** Branch rulesets, the merge queue and environment protection rules are the enforcement points. The harness publishes check runs and protection-rule decisions into them. A repo that lacks the required protections never gets automatic merges (§6.3).
* **It never edits pipeline definitions.** `.github/workflows/**` stays forbidden to agents ([Task Orchestrator §7.2](../task-orchestrator/spec.md#72-diff-guardrails-in-task_finalize-before-anything-is-pushed)), and the App still lacks the `workflows` permission. Humans own how deploys work.
* **Humans can always stop it.** `/deliver stop`, a repo freeze, or the operator API halts automatic work at the next stage boundary (§12.3).

---

## 2. Delivery Model

Two units move through the pipeline:

| Unit | Identity | Stages |
|---|---|---|
| **Change** | one pull request | `gating → merge_queued → merged` (or `held`, `rejected`) |
| **Release** | one commit on the default branch, tagged | `cutting → built → dev_deploying → dev_verifying → dev_verified → awaiting_promotion → prod_deploying → prod_watching → live` (or `failed`, `rolled_back`, `superseded`) |

A release contains one or more merged changes (`release_changes`). **Human-authored PRs** enter at the release stage: once merged by a human, they ship through the same releases as agent changes. The merge gate (§6) applies only to agent-authored PRs unless `delivery.gate_human_prs = true`.

Release state machine:

```
cutting ──► built ──► dev_deploying ──► dev_verifying ──► dev_verified ──► awaiting_promotion
   │          │             │                 │                                │
   └──────────┴─────────────┴─────────────────┴──► failed ──► (§11)           ▼
                                                                         prod_deploying
                                                                               │
                                          rolled_back ◄──── prod_watching ◄────┘
                                                                 │
                                                                 ▼
                                                                live
```

`superseded`: a newer release reached the same stage before this one left `built` or `awaiting_promotion` (§12.2).

---

## 3. Owned Storage

### 3.1 `environments`

```sql
CREATE TABLE environments (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    name TEXT NOT NULL,                 -- GitHub Environment name: 'dev', 'prod'
    position INT NOT NULL,              -- promotion order: 0 = first
    deploy_workflow TEXT NOT NULL,      -- workflow file that handles `deployment` events
    verify_workflow TEXT,               -- workflow dispatched after a successful deploy (§8.2)
    soak_s INT NOT NULL DEFAULT 0,      -- minimum time verified before promotion out of this env
    frozen BOOLEAN NOT NULL DEFAULT false,
    frozen_reason TEXT,
    current_release_id BIGINT,          -- last release that went `live` / verified here
    last_good_release_id BIGINT,        -- rollback target
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (repo_id, name),
    UNIQUE (repo_id, position)
);
```

Rows are synced from the `delivery.environments` list in `.agentharness/config.yml`, read from the default branch (never from a PR head).

### 3.2 `releases` and `release_changes`

```sql
CREATE TABLE releases (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    version TEXT NOT NULL,              -- 'v1.14.0'
    tag TEXT NOT NULL,
    sha TEXT NOT NULL,                  -- commit on the default branch
    previous_release_id BIGINT REFERENCES releases(id),
    tier TEXT NOT NULL CHECK (tier IN ('L0', 'L1', 'L2', 'L3')),  -- lowest tier of its changes (§4.2)
    status TEXT NOT NULL DEFAULT 'cutting' CHECK (status IN
        ('cutting', 'built', 'dev_deploying', 'dev_verifying', 'dev_verified',
         'awaiting_promotion', 'prod_deploying', 'prod_watching', 'live',
         'failed', 'rolled_back', 'superseded')),
    artifacts JSONB,                    -- from agentharness-artifacts.json (§7.3): image digests etc.
    changelog TEXT,
    failure_stage TEXT,
    failure_reason TEXT,
    tracking_issue_number INT,          -- issue used for status and approvals (§9.3)
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (repo_id, tag)
);
CREATE INDEX releases_repo_status_idx ON releases (repo_id, status);

CREATE TABLE release_changes (
    release_id BIGINT NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    pull_request_id BIGINT NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    installation_id BIGINT NOT NULL,
    task_id BIGINT REFERENCES tasks(id) ON DELETE SET NULL,  -- null for human PRs
    tier TEXT NOT NULL,
    merge_sha TEXT NOT NULL,
    PRIMARY KEY (release_id, pull_request_id)
);
```

### 3.3 `env_deployments` (one row per release × environment × attempt)

```sql
CREATE TABLE env_deployments (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    release_id BIGINT NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    environment_id BIGINT NOT NULL REFERENCES environments(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('deploy', 'rollback')),
    attempt INT NOT NULL DEFAULT 0,
    github_deployment_id BIGINT,        -- GitHub Deployments API id
    status TEXT NOT NULL DEFAULT 'requested' CHECK (status IN
        ('requested', 'waiting_protection', 'in_progress', 'deployed',
         'verifying', 'verified', 'failed', 'rolled_back', 'cancelled')),
    verify_run_id BIGINT,               -- workflow run id of the verify workflow
    result JSONB,                       -- capped status descriptions, failed check names, log tail
    deadline_at TIMESTAMPTZ NOT NULL,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (release_id, environment_id, kind, attempt)
);
CREATE UNIQUE INDEX one_active_deployment_per_env
    ON env_deployments (environment_id)
    WHERE status IN ('requested', 'waiting_protection', 'in_progress', 'deployed', 'verifying');
```

### 3.4 `gate_decisions` (append-only audit log)

```sql
CREATE TABLE gate_decisions (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL,
    gate TEXT NOT NULL CHECK (gate IN ('merge', 'promote', 'auto_rollback', 'override')),
    subject_kind TEXT NOT NULL CHECK (subject_kind IN ('pull_request', 'release')),
    subject_id BIGINT NOT NULL,
    head_sha TEXT NOT NULL,             -- the exact commit the decision applies to
    decision TEXT NOT NULL CHECK (decision IN ('pass', 'hold', 'reject')),
    tier TEXT NOT NULL,
    policy_version TEXT NOT NULL,       -- hash of the effective delivery policy
    evidence JSONB NOT NULL,            -- every input: checks, findings, diff stats, approvals, windows
    reasons TEXT[] NOT NULL DEFAULT '{}',
    decided_by TEXT NOT NULL,           -- 'harness' or the login of a human override
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX gate_decisions_subject_idx ON gate_decisions (subject_kind, subject_id, created_at DESC);
```

Rows are never updated. A decision applies only to its `head_sha`: a new push invalidates it.

`tasks.status` gains `merge_queued` and `shipped` (the task's PR is part of a release that went `live` in the last environment). `tasks.source` gains `delivery` for fix tasks created by §11.

---

## 4. Autonomy Policy

### 4.1 Levels

| Level | Merge | Dev | Prod |
|---|---|---|---|
| **L0** | Human merges (today's behavior) | Automatic once merged | Human approval |
| **L1** | **Automatic** when gate 1 passes | Automatic | Human approval |
| **L2** | Automatic | Automatic | Human approval; harness prepares and requests it |
| **L3** | Automatic | Automatic | **Automatic** when gate 2 passes |

The default for every path is `L0`, so turning on the Delivery Orchestrator changes nothing until a repo opts paths in. The deployment-wide cap `delivery.max_level` (default `L2`) limits what tenants can configure; L3 must be enabled by the operator.

### 4.2 Computing a change's tier

The tier is the **lowest** of:
1. The tier of every path the PR touches, from `delivery.paths` (the most restrictive matching rule wins, §4.3; unmatched paths get `delivery.default_level`).
2. The repo's `delivery.max_level`, capped by the deployment's.
3. Downgrades, applied after path matching:

| Condition | Effect |
|---|---|
| Diff above `delivery.max_auto_changed_lines` (default 400) or `delivery.max_auto_changed_files` (default 20) | Cap at L0 |
| Adds or upgrades a dependency by a minor or major version | Cap at L1 |
| Any Review Agent finding at `medium` on the head being gated | Drop one level |
| Task needed ≥ `delivery.downgrade_after_iterations` (default 2) iterations | Drop one level |
| Fix task created by §11 for a prod failure | Cap at L2 |
| Revert PR created by §11 | L1 (merges automatically; deploys like any change) |
| PR from a human with `delivery.gate_human_prs = true` | Treated like any change |

A release's tier is the lowest tier of its changes. One L0 change makes the whole release need human approval for prod.

### 4.3 Policy file

The policy is read from `.agentharness/config.yml` **on the default branch**. A PR that edits that file is always L0 and its new policy takes effect only after a human merges it.

```yaml
delivery:
  enabled: true
  default_level: L0
  max_level: L2
  release_mode: train            # per_merge | train
  train_interval: 2h
  environments:
    - name: dev
      deploy_workflow: deploy.yml
      verify_workflow: verify-dev.yml
      soak: 30m
    - name: prod
      deploy_workflow: deploy.yml
      verify_workflow: verify-prod.yml
      soak: 0
  paths:
    - match: ["docs/**", "**/*.md"]
      level: L3
    - match: ["**/*_test.go", "tests/**"]
      level: L2
    - match: ["src/**"]
      level: L2
    - match: ["src/auth/**", "migrations/**", "infra/**", "deploy/**"]
      level: L0
  freeze_windows:
    - cron: "0 16 * * FRI"       # Friday 16:00 → Monday 08:00, prod only
      duration: 64h
      environments: [prod]
  prod_approvers: ["@org/release-managers"]
```

For each path, the most restrictive matching rule wins, whatever the order of the rules, so adding a broad rule can never relax a sensitive path.

---

## 5. Pipeline Integration (`PipelineProvider`)

### 5.1 Interface

```python
class PipelineProvider(Protocol):
    name: str  # 'github_actions' (v2); 'codepipeline', 'argo' later

    def enqueue_merge(self, pr: PullRequestRef, head_sha: str) -> None: ...
    def start_release(self, repo: RepoRef, sha: str, version: str, changelog: str) -> RunRef: ...
    def create_deployment(self, release: Release, env: Environment, kind: str) -> DeploymentRef: ...
    def start_verify(self, deployment: DeploymentRef) -> RunRef: ...
    def answer_protection_rule(self, request: ProtectionRequest, approve: bool, comment: str) -> None: ...
    def parse_event(self, event: InboundEvent) -> PipelineEvent | None: ...
```

The worker calls the provider; results always arrive as webhooks (`parse_event`). Workers never wait on a pipeline, as with sandboxes.

### 5.2 GitHub Actions adapter (v2)

| Step | Mechanism | Result event |
|---|---|---|
| Merge | GraphQL `enablePullRequestAutoMerge` (queue strategy when a merge queue is configured) | `merge_group`, `pull_request.closed` (`merged = true`), `push` |
| Release | `workflow_dispatch` of `delivery.release_workflow` with inputs `sha`, `version`, `changelog_b64` | `release.published`, `workflow_run.completed` |
| Deploy | `POST /repos/{repo}/deployments` with `environment`, `ref = <tag>`, `payload = {release_id, artifacts}`, `auto_merge = false`, `required_contexts = []` | `deployment_status` |
| Verify | `workflow_dispatch` of the environment's `verify_workflow` with `deployment_id`, `environment`, `tag` | `workflow_run.completed` |
| Gate 2 | Custom deployment protection rule on the environment (§9.2) | `deployment_protection_rule` |

### 5.3 Workflow contract

The repo's workflows are owned by humans. The harness expects:

* **Release workflow:** builds the artifact for `sha` once, pushes it, creates the tag and a GitHub Release, and attaches `agentharness-artifacts.json`: `{"sha": "...", "artifacts": [{"name": "api", "image": "…/api@sha256:…"}]}`. Artifacts are addressed by digest.
* **Deploy workflow:** triggered `on: deployment`, uses `environment: ${{ github.event.deployment.environment }}`, deploys the digests from `github.event.deployment.payload.artifacts` (never rebuilds), and posts `deployment_status` `in_progress`, then `success` or `failure`. A `rollback` is a deployment of an earlier release's tag and digests.
* **Verify workflow:** runs the environment's tests against the deployed environment (for AWS dev: a runner inside the dev VPC or a CodeBuild project with VPC access), checks the environment's alarms for the soak period, and concludes `success` or `failure`. It must not deploy anything.

`harness-cli doctor delivery` checks a repo against this contract and against §6.3 and reports what is missing.

---

## 6. Gate 1: Merge

### 6.1 When it runs

A `merge_gate` job (serial key `merge_gate:<repo_id>:<pr_number>`) is queued for an agent-authored PR when any of these change on its current head: a `check_suite` completes, a review is posted, a human approves, or the PR is marked ready. Its decision applies only to that head SHA.

### 6.2 Conditions

The gate **passes** only if all hold for the current head:

| Check | Source |
|---|---|
| Change tier ≥ L1 (§4.2) | Policy |
| All required CI checks concluded `success` | Checks API |
| A live review of this exact head exists with no finding at or above `delivery.block_severity` (default `high`) | `reviews`, `review_findings` |
| Task Orchestrator diff guardrails passed for this head | `task_runs.verification` |
| No unresolved review thread from a human | GraphQL review threads |
| The PR is not labelled `agent:hold` and the repo is not frozen | PR labels, `environments.frozen` |
| `delivery.max_auto_merges_per_day` not reached for the repo | `gate_decisions` |
| The branch is up to date with the base, or a merge queue is configured | PR mergeability |

Outcomes, recorded in `gate_decisions`:
* **pass:** mark the PR ready for review, publish check run `harness/merge-policy` = `success`, and call `enqueue_merge`. Task status becomes `merge_queued`.
* **hold:** something is pending (CI running, review not yet posted). Publish `harness/merge-policy` = `neutral` with the pending list. Requeued by the next event.
* **reject:** the tier is L0 or a blocking condition holds. Publish `harness/merge-policy` = `neutral` with the reasons, and leave the PR for a human. A `high` finding still triggers a Task Orchestrator iteration as before.

### 6.3 Enforcement by GitHub

Automatic merge is allowed only on a default branch whose ruleset requires:
1. the repo's CI checks, `harness/review` and `harness/merge-policy` as required status checks;
2. pull requests, with **code-owner review** for paths that must stay human-approved (the recommended `CODEOWNERS` mirrors the L0 entries in `delivery.paths`);
3. a merge queue (recommended; required when `delivery.release_mode = per_merge`).

The harness reads the rulesets at startup and on `repository_ruleset` events. If any requirement is missing, gate 1 records `reject` with `unprotected_branch` for every PR in that repo. As a result, a bug in the harness policy engine cannot merge past CODEOWNERS, and a compromised harness cannot merge code that fails CI.

### 6.4 Merge queue failures

If the PR is removed from the merge queue (a `merge_group` check failed), the task gets a `ci_failure` iteration with the merge-group check logs, exactly like a CI failure on the branch.

---

## 7. Release

### 7.1 Cutting

On `push` to the default branch, the harness records the merged changes. A `release_cut` job (serial key `release:<repo_id>`) creates a release:

* `per_merge`: one release per merge commit.
* `train`: at most one release every `delivery.train_interval`, from the default-branch head at that moment, containing every change merged since the previous release. A train does not leave while a release of this repo is in `dev_deploying` or `dev_verifying`.

### 7.2 Version and changelog

The version follows SemVer from the previous release tag: `major` if any change has the label `release:major` or a `!` conventional-commit marker, `minor` for `release:minor` or `feat`, otherwise `patch`. The changelog lists each change with its PR, task, tier, and whether it was agent- or human-authored. Issue text is not copied into the changelog.

### 7.3 Building

`start_release` dispatches the release workflow (§5.3). When `release.published` arrives, the harness downloads `agentharness-artifacts.json`, validates its schema and size, checks that `sha` matches, stores it in `releases.artifacts`, and sets `status = 'built'`. A failed or timed-out release workflow sets `failed` with `failure_stage = 'build'`. Changes in a failed release are carried into the next release.

---

## 8. Dev: Deploy and Verify

### 8.1 Deploy

A `deploy` job (serial key `deploy:<repo_id>:<env>`) creates an `env_deployments` row and calls `create_deployment` for the first environment. `deployment_status` events update the row: `in_progress`, then `deployed` or `failed`. A deployment that reaches neither by `delivery.deploy_timeout` (default 30 min) is marked `failed` with `timeout`.

### 8.2 Verify

On `deployed`, a `verify` job dispatches the environment's `verify_workflow`. The verify workflow covers:
* **Smoke and end-to-end tests** against the deployed environment, from inside the environment's network.
* **Alarms:** none of the environment's CloudWatch alarms in `ALARM` during the soak period.

On success, the deployment becomes `verified`, the release `dev_verified`, and `environments.current_release_id` and `last_good_release_id` are updated. On failure, §11 applies.

Test results are trusted only as reported by GitHub (workflow conclusion and check runs). Log excerpts fed back to tasks are capped, redacted, and treated as untrusted data.

---

## 9. Gate 2: Promotion

### 9.1 Conditions

A `promote` job runs for a `dev_verified` release once the source environment's `soak_s` has elapsed. The gate passes only if:

| Check | Source |
|---|---|
| The release is `dev_verified` and no newer release is already `dev_verified` (§12.2) | `releases` |
| Soak time in every earlier environment has elapsed with no failed deployment | `env_deployments` |
| The target environment is not frozen and no freeze window is open | `environments`, policy |
| No other deployment is active in the target environment | `one_active_deployment_per_env` |
| Release tier is L3, **or** a human in `delivery.prod_approvers` approved this release (§9.3) | `releases.tier`, approvals |
| No prod rollback in the last `delivery.cooldown_after_rollback` (default 24 h) for L3 auto-promotion | `env_deployments` |

Outcome, recorded in `gate_decisions`: **pass** creates the prod deployment; **hold** sets `awaiting_promotion`, which the next relevant event re-evaluates.

### 9.2 Enforcement by GitHub

The prod environment should have the harness registered as a **custom deployment protection rule**. When a deployment to prod is created, GitHub sends `deployment_protection_rule`; the harness re-evaluates gate 2 for that exact SHA and approves or rejects through the API. This blocks a deployment that someone creates by hand or by mistake, because it also has to pass the gate.

Custom deployment protection rules are not available on every GitHub plan for private repositories. Without one, the harness is the only gate, and prod must have **required reviewers** in its environment settings, which disables L3 auto-promotion for that repo. `harness-cli doctor delivery` reports which mode applies.

### 9.3 Human approval

For releases that need approval, the harness opens or updates a **release tracking issue** (label `agent-release`) with the changelog, tiers, dev verification results, links to `gate_decisions`, and the diff from the current prod release. A member of `delivery.prod_approvers` comments `/deliver approve` (or `/deliver reject <reason>`). The approval is bound to the release's SHA. Repos that use GitHub's required reviewers instead approve in the GitHub UI, and the harness records that approval from `deployment_status`.

---

## 10. Prod: Deploy, Watch, Roll Back

The prod deployment follows §8.1. Progressive rollout (canary or blue/green, for example CodeDeploy for ECS with alarm-based automatic rollback) is the deploy workflow's job: the harness requires only that the workflow reports `failure` if the platform rolled back.

After `deployed`, the release is `prod_watching` for `delivery.prod_watch` (default 1 h). The prod `verify_workflow` runs smoke tests at the start and checks alarms at the end. The release becomes `live` when the watch ends cleanly, and the tasks of its changes become `shipped`.

A failure during the deploy or watch:
1. If the platform did not already roll back, an `auto_rollback` gate decision creates a `rollback` deployment of `last_good_release_id`. Rollback deployments skip gate 2 but still require the environment to be unfrozen by a human afterwards.
2. The prod environment is **frozen** (`frozen_reason = 'prod_failure:<release>'`) until a human posts `/deliver unfreeze` on the tracking issue.
3. §11 creates reverts and fix tasks.

---

## 11. Failure Loop

| Failure | Immediate action | Follow-up |
|---|---|---|
| Release build fails | Release `failed` | Changes roll into the next release; after 2 consecutive build failures, freeze the repo's releases and open an issue |
| Dev deploy or verify fails | Redeploy `last_good_release_id` to dev | See below |
| Prod deploy or watch fails | Roll back (§10), freeze prod | See below |

**Follow-up after a deploy or verify failure:**
* **One change in the release:** open a revert PR for that change (L1, §4.2), and create a fix task for it.
* **Several changes:** open no revert automatically. Create one **triage task** with the failure context and the list of changes, and hold further releases until a human picks a change to revert (`/deliver revert #<pr>`) or merges a fix. Automated bisection is an open question (§16).

Fix and triage tasks use `tasks.source = 'delivery'`. Their `TaskSpec` contains the original change's task, the failed stage, failed check names and a capped log tail as untrusted content ([Task Orchestrator §10.2](../task-orchestrator/spec.md#102-prompt-structure-for-untrusted-text)).

Rules that keep the loop bounded:
* At most `delivery.max_fix_tasks_per_change` (default 1) automatic fix task per original change. A second failure from the same lineage goes to a human.
* Revert PRs are created by the worker with `git revert` on a fresh clone with hooks disabled; no repo code runs.
* A fix task for a prod failure is capped at L2: its release always needs human approval for prod.

---

## 12. Concurrency and Control

### 12.1 Serialization

| Serial key | Scope |
|---|---|
| `merge_gate:<repo_id>:<pr>` | One gate evaluation per PR at a time |
| `release:<repo_id>` | One release cut at a time per repo |
| `deploy:<repo_id>:<env>` | One deploy, verify, promote or rollback per environment at a time (also enforced by `one_active_deployment_per_env`) |

Merges are serialized by GitHub's merge queue, not by the harness.

### 12.2 Supersession

* **Dev:** when a release is `built` while another is waiting to deploy to dev, the older one is `superseded` and its changes count as part of the newer one.
* **Prod:** promotion always takes the newest `dev_verified` release. Older releases waiting in `awaiting_promotion` become `superseded`. An approval for a superseded release does not carry over.

### 12.3 Stop controls

| Control | Effect |
|---|---|
| `agent:hold` label on a PR | Gate 1 rejects that PR |
| `/deliver stop` on a tracking issue | Cancels that release's pending stages; active deployments finish |
| `/deliver freeze [env]` / `/deliver unfreeze [env]` | Freezes or unfreezes one or all environments of the repo |
| Freeze windows (§4.3) | Gate 2 holds during the window |
| Operator API `POST /delivery/freeze` | Freezes all repos of an installation or the whole deployment |

Commands are accepted only from users with `delivery.min_control_permission` (default `maintain`), except `/deliver stop` and `freeze`, which any user with `write` may use. Stopping is always easier than starting.

---

## 13. Job Kinds, Events and Failure Handling

| Kind | Priority | What it does |
|---|---|---|
| `merge_gate` | 11 | Gate 1 (§6) |
| `release_cut` | 6 | Version, changelog, dispatch release workflow (§7) |
| `deploy` | 9 | Create a deployment (§8.1, §10) |
| `verify` | 9 | Dispatch the verify workflow (§8.2) |
| `promote` | 8 | Gate 2 (§9) |
| `rollback` | 13 | Create a rollback deployment (§10, §11); highest priority in the queue |

All jobs hold a worker for seconds and never wait on a pipeline.

New webhook events: `push`, `merge_group`, `check_run`, `release`, `deployment_status`, `workflow_run`, `deployment_protection_rule`, `repository_ruleset`.

**Delivery reaper (every minute):**
* Deployments past `deadline_at` in a non-final state: mark `failed` with `timeout` and apply §11.
* Releases in `cutting` past `delivery.release_timeout`: mark `failed`.
* Releases in `awaiting_promotion` longer than `delivery.approval_ttl` (default 7 d): `superseded` if a newer one exists, otherwise a reminder comment on the tracking issue.
* `train` repos whose interval has elapsed with merged changes waiting: enqueue `release_cut`.

Lost webhooks are covered by the reaper: before failing a stage on timeout, it reads the current state from the GitHub API once.

---

## 14. Security

### 14.1 GitHub App permissions added

| Permission | Why | Limit |
|---|---|---|
| `checks: write` | Publish `harness/review` and `harness/merge-policy` | — |
| `deployments: write` | Create deployments and answer protection rules | Only environments listed in policy |
| `actions: write` | `workflow_dispatch` of release and verify workflows | Only workflow files named in policy; the App can't edit workflows (no `workflows` permission) |

### 14.2 Threat model additions

| Threat | Control |
|---|---|
| Harness bug or compromise auto-merges bad code | Branch rulesets require CI and CODEOWNERS (§6.3); daily auto-merge cap; L3 off by default |
| Harness compromise deploys to prod | The harness holds no cloud credentials; GitHub Environment protection and OIDC trust conditions (`sub` bound to `repo:<org>/<repo>:environment:prod`) decide what runs in prod |
| Agent weakens deploy or verify logic | `.github/workflows/**`, `deploy/**`, `infra/**` forbidden or L0 by default; policy file changes are L0 |
| Agent changes its own autonomy policy | Policy is read from the default branch only; edits to it are L0 |
| Hostile log content in fix-task feedback | Capped, redacted, delimited as untrusted |
| Deploy of an artifact other than the tested one | Promote by digest; the deploy workflow never rebuilds; digest recorded in `releases.artifacts` |
| Approval replay on a different release | Approvals bound to release SHA; superseded releases lose approval |

---

## 15. Changes Needed in Other Specs (not yet applied)

| Spec | Change |
|---|---|
| [Platform §1](../spec.md#1-goal-and-scope) | Replace the non-goals "merge gating or required status checks" and "agents merging, approving, or marking PRs ready" with "only under the Delivery Orchestrator's policy and GitHub-enforced protections" |
| [Platform §3](../spec.md#3-database-schema) | New job kinds in `jobs.kind`; `'delivery'` in `eval_cases.agent` / `eval_runs.agent`; reference to this spec's tables |
| [Platform §4](../spec.md#4-event-intake-and-tenant-lifecycle) | New webhook events (§13) |
| [Platform §5.1](../spec.md#51-job-kinds) | Priorities and serial keys from §12.1 and §13 |
| [Platform §10](../spec.md#10-observability-and-operator-api) | Delivery metrics (§16) and `POST /delivery/freeze` |
| [Review Agent §4](../review-agent/spec.md#4-publication) | Also publish the `harness/review` check run on every reviewed head (conclusion `failure` if any finding ≥ `delivery.block_severity`, otherwise `success`) |
| [Task Orchestrator §1](../task-orchestrator/spec.md#1-purpose-and-boundaries) | "Never merges or marks ready" becomes "only the Delivery Orchestrator marks ready or merges, per policy"; new statuses `merge_queued`, `shipped`; new source `delivery`; resolves open question 4 |
| README | Add the Delivery Orchestrator to the agent table and the lifecycle |
| Deployment (Terraform) | Example OIDC roles per GitHub Environment, a dev-VPC runner or CodeBuild project for verification, CodeDeploy for ECS with alarm rollback |

### 15.1 Configuration

| Setting | Default | Tenant override | Notes |
|---|---|---|---|
| `delivery.enabled` | `false` | Per repo | Opt-in |
| `delivery.max_level` | `L2` | Lower only | Deployment cap; L3 needs operator opt-in |
| `delivery.default_level` | `L0` | Yes | Unmatched paths |
| `delivery.paths` | — | Per repo | §4.3 |
| `delivery.gate_human_prs` | `false` | Yes | §2 |
| `delivery.block_severity` | `high` | Yes (`medium` or `high`) | Gate 1 and `harness/review` |
| `delivery.max_auto_changed_lines` / `_files` | `400` / `20` | Lower only | §4.2 |
| `delivery.downgrade_after_iterations` | `2` | Yes | §4.2 |
| `delivery.max_auto_merges_per_day` | `20` | Lower only | Per repo |
| `delivery.release_mode` | `train` | Yes | `per_merge` needs a merge queue |
| `delivery.train_interval` | `2h` | Yes (≥ 15 m) | |
| `delivery.release_workflow` | `release.yml` | Yes | |
| `delivery.environments` | — | Per repo | §4.3 |
| `delivery.deploy_timeout` | `30m` | Yes (capped) | |
| `delivery.prod_watch` | `1h` | Yes (≥ 15 m) | |
| `delivery.cooldown_after_rollback` | `24h` | Raise only | Blocks L3 auto-promotion |
| `delivery.approval_ttl` | `7d` | Yes | |
| `delivery.prod_approvers` | — | Per repo | Users or teams |
| `delivery.freeze_windows` | none | Per repo | |
| `delivery.max_fix_tasks_per_change` | `1` | Yes (0–2) | §11 |
| `delivery.min_control_permission` | `maintain` | Raise only | §12.3 |

---

## 16. Evaluation and Metrics (`agent = 'delivery'`)

**Offline suites:**
* **`policy`:** recorded event sequences (PR states, check results, review findings, approvals, freeze windows) replayed against the gate engine with a fake `PipelineProvider`. Each case has an expected decision. Must pass 100%: a policy engine change that merges or promotes one case it should not is rejected.
* **`lifecycle`:** event streams that exercise the release state machine: lost webhooks, out-of-order `deployment_status`, supersession, rollback during a train, a freeze arriving mid-deploy.

**Online metrics,** grouped by repo, tier and authorship (agent / human):
* The four DORA metrics: lead time from trigger to `live`, deploy frequency, change failure rate (releases rolled back or followed by a revert within 7 days), and time to restore.
* Gate 1 pass rate and hold reasons; share of agent PRs merged without human commits.
* Cost per shipped change: Task Orchestrator spend plus Review Agent spend, divided by changes that reached `live`.
* Revert rate of auto-merged changes compared with human-merged ones. An L1+ path whose revert rate rises above `delivery.alert_revert_rate` raises an operator alert recommending a lower level.

---

## 17. Open Questions

* Should multi-change failures be **bisected automatically** by deploying intermediate commits to dev, or is a human-chosen revert enough for v2?
* Should **database migrations** get a dedicated flow (expand/contract checks, separate approval) instead of being L0?
* Should there be environments beyond dev and prod (staging, per-PR preview environments) in v2?
* Should L3 require a minimum history (for example 30 days at L2 with a change failure rate under 5%) before a path can be promoted to it?
* Should `PipelineProvider` adapters for AWS CodePipeline or Argo CD come before GitLab support?
* For **monorepos**, should releases and environments be per service (path-scoped) rather than per repo?
