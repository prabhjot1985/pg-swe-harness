# Sandbox Runtime & Runners (`harness-sandbox`)

Ephemeral execution environment built from [deploy/sandbox/Dockerfile](../../deploy/sandbox/Dockerfile) (`pg-swe-harness/sandbox:dev`), driven by standard-library-only [harness/sandbox/entrypoint.py](../../harness/sandbox/entrypoint.py) and runner adapters in [harness/sandbox/runners.py](../../harness/sandbox/runners.py).

## Data flow

```
Container starts as root (env: HARNESS_RUN_ID, HARNESS_RUN_TOKEN, HARNESS_CALLBACK_URL,
                          HARNESS_GATEWAY_URL, HARNESS_GIT_TOKEN, HTTPS_PROXY, NO_PROXY)
  │
  ├── POST /task-runs/{id}/started  ──► receives `run_spec`
  ├── git clone (read-only token, core.hooksPath=/dev/null, protocol.ext.allow=never)
  ├── runner --version (as `agent` uid 1001) + write CLAUDE.md / AGENTS.md / GEMINI.md
  ├── bash .agentharness/setup.sh (as `agent` uid 1001, isolated HOME/CARGO_HOME)
  │
  ├── Loop (in-run test retries up to `in_run_test_retries`):
  │     ├── Run headless CLI (`claude` | `codex` | `gemini`) as `agent`
  │     │     └─ API calls -> HARNESS_GATEWAY_URL (`x-api-key`/`x-goog-api-key` = RUN_TOKEN)
  │     ├── commit_leftovers() (excludes harness instruction section)
  │     └── verify(): fresh `git clone` into /work/verify -> run tests/lint as `verify` (uid 1002)
  │
  ├── git bundle create out.bundle <branch> ^<start_sha>
  └── POST /task-runs/{id}/complete (redacted summary + verification + bundle_b64)
```

## Important code pieces

- **Zero-dependency entrypoint (`harness/sandbox/entrypoint.py`):**
  - Uses only Python standard library modules (`urllib`, `subprocess`, `threading`, `pwd`) so the image installs no extra Python packages at runtime.
  - `SAFE_PATH` includes `/usr/local/go/bin:/usr/local/cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`, and `clean_env` forwards `PROXY_VARS` (`HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`) and `TOOLCHAIN_VARS` (`GOROOT`, `RUSTUP_HOME`, `CARGO_HOME`).
  - When dropping privileges to a `pwd.struct_passwd` user (`agent` uid `1001` or `verify` uid `1002`), `clean_env` sets `CARGO_HOME = <user.pw_dir>/.cargo` so `agent` and `verify` never collide on Cargo registry file permissions.
  - `_heartbeat` posts `POST /task-runs/{id}/heartbeat` every `60 s`; a `409` / `401` / `403` / `404` / `410` response raises `Cancelled` and kills the active runner subprocess.
  - `WELL_KNOWN_TESTS` auto-detects `npm test`, `python -m pytest -q`, `go test ./...`, `cargo test --quiet`, and `mvn -q test` when `.agentharness/config.yml` omits `test_commands`.
  - Supports `--offline DIR` for `harness eval tasks` (`Offline` reads `DIR/spec.json` and writes `DIR/result.json` + `DIR/patch.bundle`).
- **Runner adapters (`harness/sandbox/runners.py`):**
  - `ClaudeCode` (`claude-code`, `CLAUDE.md`): `claude -p ... --output-format stream-json --verbose --max-turns N --model M --dangerously-skip-permissions` (`--continue` on retry), sets `ANTHROPIC_BASE_URL=<gateway>/anthropic`.
  - `Codex` (`codex`, `AGENTS.md`): `codex exec --json --skip-git-repo-check --sandbox danger-full-access --model M <prompt>` (`codex exec resume --last --json --skip-git-repo-check --model M <prompt>` on retry), sets `OPENAI_API_KEY=<run_token>`, `CODEX_API_KEY=<run_token>`, and `OPENAI_BASE_URL=<gateway>/openai/v1`.
  - `Gemini` (`gemini`, `GEMINI.md`): `gemini -p ... --output-format stream-json --model M --approval-mode yolo --skip-trust` (`--resume latest` on retry), sets `GEMINI_API_KEY=<run_token>` and `GOOGLE_GEMINI_BASE_URL=<gateway>/gemini`.
- **Sandbox image (`deploy/sandbox/Dockerfile`):**
  - Bundles Python 3.12, Node 22, Go 1.23, Rust, OpenJDK 17 + Maven, `git`, `ripgrep`, `jq`, `pytest`, `@anthropic-ai/claude-code`, `@openai/codex`, and `@google/gemini-cli`.
  - Pre-seeds `/home/agent/.gemini/settings.json` with `{"security":{"auth":{"selectedType":"gemini-api-key"}}}` so headless `gemini` uses `GEMINI_API_KEY` with `GOOGLE_GEMINI_BASE_URL`.
