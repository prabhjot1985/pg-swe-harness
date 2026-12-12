"""``harness-sandbox``: the sandbox entrypoint (task-orchestrator/spec.md §5.5).

Standard library only: the sandbox image installs this package without dependencies.
The environment carries only ``HARNESS_RUN_ID``, ``HARNESS_CALLBACK_URL``,
``HARNESS_RUN_TOKEN``, ``HARNESS_GATEWAY_URL``, a read-only ``HARNESS_GIT_TOKEN`` and the
egress proxy variables. Everything else (repo, SHAs, prompt, instructions, test commands)
comes back from ``POST /task-runs/{id}/started``.

The sandbox never pushes. It reports a git bundle of the agent's commits and the
verification output; the worker treats all of it as untrusted input.

Run as root in the image: the runner runs as ``agent`` and verification as ``verify``,
from a fresh clone and a reset environment. Run as any other user (local development),
everything runs as that user.

``--offline DIR`` reads the run spec from ``DIR/spec.json`` and writes ``DIR/result.json``
and ``DIR/patch.bundle`` instead of calling back (task evals).
"""

from __future__ import annotations

import base64
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from harness.sandbox.runners import RUNNERS, RunnerRequest

WORK = Path(os.environ.get("HARNESS_WORK_DIR", "/work"))
SAFE_PATH = (
    "/usr/local/go/bin:/usr/local/cargo/bin:"
    "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
)
PROXY_VARS = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy",
              "no_proxy")
TOOLCHAIN_VARS = ("GOROOT", "RUSTUP_HOME", "CARGO_HOME")
HEARTBEAT_S = max(5, int(os.environ.get("HARNESS_HEARTBEAT_S", "15")))
REPORT_RESERVE_S = 60      # time kept back to verify and report before the deadline
TAIL_CHARS = 4000
WELL_KNOWN_TESTS = [       # (marker file, command), first match wins (§7.1)
    ("package.json", "npm test"),
    ("pyproject.toml", "python -m pytest -q"),
    ("pytest.ini", "python -m pytest -q"),
    ("setup.py", "python -m pytest -q"),
    ("go.mod", "go test ./..."),
    ("Cargo.toml", "cargo test"),
    ("pom.xml", "mvn -q test"),
]
OUT_DIR = ".agentharness/out"


class Cancelled(Exception):
    pass


def log(msg: str) -> None:
    print(f"[harness-sandbox] {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------

class Callbacks:
    def __init__(self, base: str, run_id: str, token: str):
        self.base = base.rstrip("/")
        self.run_id = run_id
        self.token = token
        self.deadline = time.time() + 3600

    def post(self, name: str, body: dict | None = None, *, retry: bool = True) -> dict:
        url = f"{self.base}/task-runs/{self.run_id}/{name}"
        data = json.dumps(body or {}).encode()
        delay = 2.0
        while True:
            req = urllib.request.Request(url, data=data, method="POST", headers={
                "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 404, 409, 410):
                    raise Cancelled(f"{name}: {exc.code}") from None
                if exc.code == 413 or exc.code == 422 or not retry:
                    raise
            except (urllib.error.URLError, TimeoutError, OSError):
                if not retry:
                    raise
            if time.time() + delay > self.deadline:
                raise TimeoutError(f"callback {name} kept failing until the deadline")
            time.sleep(delay)
            delay = min(delay * 2, 60)


class Offline:
    """Callbacks for ``--offline``: files instead of HTTP."""

    def __init__(self, directory: Path):
        self.dir = directory
        self.deadline = time.time() + 3600

    def post(self, name: str, body: dict | None = None, *, retry: bool = True) -> dict:
        if name == "started":
            return json.loads((self.dir / "spec.json").read_text())
        if name == "complete":
            body = dict(body or {})
            bundle = body.pop("bundle_b64", None)
            if bundle:
                (self.dir / "patch.bundle").write_bytes(base64.b64decode(bundle))
            (self.dir / "result.json").write_text(json.dumps(body, indent=2))
        if name == "git-token":
            return {"token": os.environ.get("HARNESS_GIT_TOKEN", "")}
        return {}


# ---------------------------------------------------------------------------
# Processes
# ---------------------------------------------------------------------------

def _user(name: str) -> pwd.struct_passwd | None:
    if os.geteuid() != 0:
        return None
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


def clean_env(user: pwd.struct_passwd | None, extra: dict[str, str] | None = None
              ) -> dict[str, str]:
    home = user.pw_dir if user else os.environ.get("HOME", "/tmp")
    env = {"PATH": SAFE_PATH, "HOME": home, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "TERM": "dumb", "CI": "1", "GIT_TERMINAL_PROMPT": "0"}
    if user:
        env["USER"] = env["LOGNAME"] = user.pw_name
    for k in (*PROXY_VARS, *TOOLCHAIN_VARS):
        if k in os.environ:
            env[k] = os.environ[k]
    if user is not None:
        # Isolate writable Cargo caches per user (agent vs verify) while keeping
        # /usr/local/cargo/bin on PATH and RUSTUP_HOME read-only.
        env["CARGO_HOME"] = os.path.join(home, ".cargo")
    env.update(extra or {})
    return env


def run(cmd: list[str], *, cwd: Path | None = None, user: pwd.struct_passwd | None = None,
        env: dict[str, str] | None = None, timeout: float | None = None,
        stdout=None, check: bool = False) -> tuple[int, str]:
    """Run a command; return ``(exit code, combined output tail)``. 124 on timeout."""
    kwargs: dict[str, Any] = {}
    if user is not None:
        kwargs.update(user=user.pw_uid, group=user.pw_gid, extra_groups=[])
    capture = stdout is None
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env if env is not None else clean_env(user),
                              timeout=max(timeout, 1) if timeout else None,
                              stdout=subprocess.PIPE if capture else stdout,
                              stderr=subprocess.STDOUT if capture else subprocess.PIPE,
                              stdin=subprocess.DEVNULL, **kwargs)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        return 124, _tail(out.decode("utf-8", "replace") if isinstance(out, bytes) else out)
    out = proc.stdout if capture else proc.stderr
    text = (out or b"").decode("utf-8", "replace")
    if check and proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} {cmd[1] if len(cmd) > 1 else ''} failed: {_tail(text)}")
    return proc.returncode, _tail(text)


def _tail(text: str, n: int = TAIL_CHARS) -> str:
    return text if len(text) <= n else "…" + text[-n:]


GIT_CONFIG = "[core]\n\thooksPath = /dev/null\n[protocol \"ext\"]\n\tallow = never\n" \
             "[safe]\n\tdirectory = *\n"
_git_config_path: str | None = None


def git_config() -> str:
    """A root-owned, read-only global git config.

    ``-c`` settings do not reach the ``upload-pack`` of a local clone (git drops
    ``GIT_CONFIG_PARAMETERS`` for local transports), so ``safe.directory`` has to come
    from a config file for the verifier's clone of the agent-owned repo.
    """
    global _git_config_path
    if _git_config_path is None:
        d = tempfile.mkdtemp(prefix="harness-git-")
        os.chmod(d, 0o755)
        path = os.path.join(d, "gitconfig")
        with open(path, "w") as fh:
            fh.write(GIT_CONFIG)
        os.chmod(path, 0o444)
        _git_config_path = path
    return _git_config_path


def git(*args: str, cwd: Path, user=None, extra: list[str] | None = None,
        check: bool = True) -> str:
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never",
           "-c", "safe.directory=*",
           *(extra or []), *args]
    code, out = run(cmd, cwd=cwd, user=user, env=clean_env(user, {
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": git_config()}), check=check)
    return out.strip()


def chown_tree(path: Path, user: pwd.struct_passwd | None) -> None:
    if user is None:
        return
    for root, dirs, files in os.walk(path):
        for name in [*dirs, *files]:
            os.lchown(os.path.join(root, name), user.pw_uid, user.pw_gid)
    os.lchown(path, user.pw_uid, user.pw_gid)


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

def clone(spec: dict, repo: Path, token: str) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    git("init", "-q", ".", cwd=repo)
    git("remote", "add", "origin", spec["repo_clone_url"], cwd=repo)
    auth = []
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        auth = ["-c", f"http.extraHeader=Authorization: Basic {basic}"]
    git("fetch", "-q", "--no-tags", "--depth=1", "origin", spec["start_sha"], cwd=repo,
        extra=auth)
    git("checkout", "-q", "-B", spec["branch"], spec["start_sha"], cwd=repo)
    git("config", "user.name", "pg-swe-harness agent", cwd=repo)
    git("config", "user.email", "agent@pg-swe-harness.invalid", cwd=repo)
    with (repo / ".git" / "info" / "exclude").open("a") as fh:
        fh.write(f"\n/{OUT_DIR}/\n")


def write_instructions(spec: dict, repo: Path) -> None:
    path = repo / spec["instructions_file"]
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(errors="replace") if path.exists() else ""
    sep = "\n\n" if existing and not existing.endswith("\n\n") else ""
    path.write_text(existing + sep + spec["instructions_section"])


def setup(spec: dict, repo: Path, agent) -> tuple[bool, str]:
    script = repo / ".agentharness" / "setup.sh"
    if not script.is_file():
        return True, ""
    code, out = run(["bash", str(script)], cwd=repo, user=agent,
                    env=clean_env(agent), timeout=spec.get("setup_timeout_s", 600))
    return code == 0, out


def test_commands(spec: dict, repo: Path) -> list[str]:
    if spec.get("test_commands"):
        return list(spec["test_commands"])
    for marker, cmd in WELL_KNOWN_TESTS:
        if (repo / marker).exists():
            return [cmd]
    return []


def verify(spec: dict, repo: Path, remaining: float) -> dict:
    """Tests and lint from a fresh clone, as a separate user, in a clean environment."""
    verifier = _user("verify")
    vdir = WORK / "verify"
    shutil.rmtree(vdir, ignore_errors=True)
    git("clone", "-q", "--no-hardlinks", str(repo), str(vdir), cwd=WORK)
    chown_tree(vdir, verifier)
    tests = test_commands(spec, repo)
    out: dict[str, Any] = {"tests": "not_configured", "lint": "not_configured",
                           "test_command": " && ".join(tests) or None}
    tails = []
    for kind, cmds in (("tests", tests), ("lint", spec.get("lint_commands") or [])):
        if not cmds:
            continue
        status = "passed"
        for cmd in cmds:
            code, text = run(["bash", "-c", cmd], cwd=vdir, user=verifier,
                             env=clean_env(verifier), timeout=remaining)
            tails.append(f"$ {cmd}\n{text}\n[exit {code}]")
            if code != 0:
                status = "failed"
                break
        out[kind] = status
    out["log_tail"] = _tail("\n".join(tails), 8000)
    return out


def bundle(spec: dict, repo: Path) -> tuple[str | None, int, str | None]:
    head = git("rev-parse", "HEAD", cwd=repo)
    if head == spec["start_sha"]:
        return head, 0, None
    commits = int(git("rev-list", "--count", f"{spec['start_sha']}..HEAD", cwd=repo) or 0)
    path = WORK / "out.bundle"
    git("bundle", "create", "-q", str(path), spec["branch"], f"^{spec['start_sha']}", cwd=repo)
    return head, commits, base64.b64encode(path.read_bytes()).decode()


MARKER_START = "<!-- pg-swe-harness:instructions:start -->"
MARKER_END = "<!-- pg-swe-harness:instructions:end -->"


def _without_section(text: str) -> str:
    start, end = text.find(MARKER_START), text.find(MARKER_END)
    if start < 0 or end < 0:
        return text
    return (text[:start].rstrip("\n") + "\n" + text[end + len(MARKER_END):].lstrip("\n")
            ).strip("\n")


def commit_leftovers(spec: dict, repo: Path, agent) -> None:
    """Commit changes the runner left uncommitted, so they are not lost; but not the
    harness's own instructions section (the worker strips any that gets committed)."""
    if not git("status", "--porcelain", cwd=repo, user=agent):
        return
    git("add", "-A", cwd=repo, user=agent)
    path = spec["instructions_file"]
    current = repo / path
    tracked = bool(git("ls-tree", "HEAD", "--", path, cwd=repo, user=agent))
    head = git("show", f"HEAD:{path}", cwd=repo, user=agent) if tracked else ""
    if current.is_file() and _without_section(current.read_text(errors="replace")) == \
            head.strip("\n"):
        git("reset", "-q", "--", path, cwd=repo, user=agent)
    if git("diff", "--cached", "--name-only", cwd=repo, user=agent):
        git("commit", "-q", "-m", "chore: commit uncommitted agent changes", cwd=repo,
            user=agent, check=False)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _read_tail_bytes(path: Path | None, max_bytes: int = 16384) -> str:
    if path is None or not path.is_file():
        return ""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _summarize_transcript_line(raw: str) -> str | None:
    raw = raw.strip()
    if not raw.startswith("{"):
        return None
    try:
        ev = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(ev, dict):
        return None
    kind = ev.get("type")
    if kind == "tool_use":
        name = ev.get("tool_name") or ev.get("name") or "tool"
        return f"Tool: {name}"[:200]
    if kind == "message" and ev.get("role") == "assistant":
        content = ev.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip().splitlines()[-1][:200]
    if kind == "assistant":
        msg = ev.get("message") or {}
        for block in msg.get("content") or []:
            if isinstance(block, dict):
                if block.get("type") == "tool_use":
                    return f"Tool: {block.get('name', 'tool')}"[:200]
                if block.get("type") == "text" and block.get("text"):
                    return str(block["text"]).strip().splitlines()[-1][:200]
    if kind in ("item.completed", "item.started"):
        item = ev.get("item") or {}
        if item.get("text"):
            return str(item["text"]).strip().splitlines()[-1][:200]
        if item.get("type"):
            return f"Step: {item['type']}"[:200]
    return None


def _collect_live_progress(progress: dict[str, Any], lock: threading.Lock,
                           redact) -> dict[str, Any]:
    with lock:
        phase = str(progress.get("phase") or "running")
        message = str(progress.get("message") or "")
        transcript: Path | None = progress.get("transcript")
        errlog: Path | None = progress.get("errlog")
    tail_parts: list[str] = []
    t_text = _read_tail_bytes(transcript)
    if t_text:
        steps = []
        for line in t_text.splitlines()[-25:]:
            summary = _summarize_transcript_line(line)
            if summary:
                steps.append(summary)
        if steps:
            message = steps[-1]
            tail_parts.append("\n".join(steps[-15:]))
    e_text = _read_tail_bytes(errlog)
    if e_text:
        tail_parts.append(e_text)
    combined_tail = redact(_tail("\n---\n".join(tail_parts), 8000)) if tail_parts else ""
    body: dict[str, Any] = {"phase": phase[:40], "message": redact(message)[:500]}
    if combined_tail:
        body["log_tail"] = combined_tail
    return body


def _send_heartbeat(cb, progress: dict[str, Any], lock: threading.Lock,
                    cancelled: threading.Event, proc_holder: dict, redact) -> bool:
    try:
        payload = _collect_live_progress(progress, lock, redact)
        cb.post("heartbeat", payload, retry=False)
        return True
    except Cancelled:
        cancelled.set()
        proc = proc_holder.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()
        return False
    except Exception:
        return True


def _heartbeat(cb, stop: threading.Event, cancelled: threading.Event,
               proc_holder: dict, progress: dict[str, Any], lock: threading.Lock,
               redact) -> None:
    while not stop.wait(HEARTBEAT_S):
        if not _send_heartbeat(cb, progress, lock, cancelled, proc_holder, redact):
            return


def run_runner(spec: dict, repo: Path, runner, prompt: str, remaining: float, agent, *,
               resume: bool, proc_holder: dict, gateway: str, token: str, n: int,
               progress: dict[str, Any] | None = None,
               progress_lock: threading.Lock | None = None):
    req = RunnerRequest(prompt=prompt, model=spec["model"], max_turns=spec["max_turns"],
                        remaining_s=remaining, gateway_url=gateway, run_token=token)
    transcript = WORK / f"transcript-{n}.jsonl"
    errlog = WORK / f"runner-{n}.log"
    if progress is not None and progress_lock is not None:
        with progress_lock:
            progress["transcript"] = transcript
            progress["errlog"] = errlog
    env = clean_env(agent, runner.env(req))
    kwargs: dict[str, Any] = {}
    if agent is not None:
        kwargs.update(user=agent.pw_uid, group=agent.pw_gid, extra_groups=[])
    with transcript.open("wb") as out, errlog.open("wb") as err:
        proc = subprocess.Popen(runner.command(req, resume=resume), cwd=repo, env=env,
                                stdout=out, stderr=err, stdin=subprocess.DEVNULL, **kwargs)
        proc_holder["proc"] = proc
        try:
            code = proc.wait(timeout=max(remaining, 1))
            killed = False
        except subprocess.TimeoutExpired:
            proc.kill()
            code, killed = proc.wait(), True
        proc_holder["proc"] = None
    result = runner.parse_result(transcript, code)
    if killed:
        result.exit_reason = "killed"
    return result, _tail(errlog.read_text(errors="replace"))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    started_at = time.time()
    if argv[:1] == ["--offline"]:
        cb: Any = Offline(Path(argv[1]))
        token, gateway = os.environ.get("HARNESS_RUN_TOKEN", ""), os.environ.get(
            "HARNESS_GATEWAY_URL", "")
    else:
        token = os.environ["HARNESS_RUN_TOKEN"]
        gateway = os.environ["HARNESS_GATEWAY_URL"]
        cb = Callbacks(os.environ["HARNESS_CALLBACK_URL"], os.environ["HARNESS_RUN_ID"], token)
    secrets = [s for s in (token, os.environ.get("HARNESS_GIT_TOKEN")) if s]

    def redact(text: str) -> str:
        for s in secrets:
            if s:  # an empty secret would match between every character
                text = text.replace(s, "[redacted]")
        return text

    try:
        spec = cb.post("started")
    except Cancelled as exc:
        log(f"run is not startable: {exc}")
        return 0
    deadline = float(spec["deadline_epoch"]) - REPORT_RESERVE_S
    cb.deadline = float(spec["deadline_epoch"])
    runner = RUNNERS[spec["runner"]]
    agent = _user("agent")
    repo = WORK / "repo"
    result: dict[str, Any] = {"exit_reason": "error", "summary_md": "", "commits": 0}

    stop, cancelled, holder = threading.Event(), threading.Event(), {}
    progress_lock = threading.Lock()
    progress: dict[str, Any] = {"phase": "starting", "message": "Initializing sandbox",
                                "transcript": None, "errlog": None}

    def set_phase(phase: str, message: str) -> None:
        with progress_lock:
            progress["phase"] = phase
            progress["message"] = message
        _send_heartbeat(cb, progress, progress_lock, cancelled, holder, redact)

    beat = threading.Thread(
        target=_heartbeat,
        args=(cb, stop, cancelled, holder, progress, progress_lock, redact),
        daemon=True,
    )
    beat.start()
    try:
        set_phase("cloning", f"Cloning {spec['branch']} from {spec['start_sha'][:10]}")
        git_token = os.environ.get("HARNESS_GIT_TOKEN") or cb.post("git-token").get("token", "")
        secrets.append(git_token)
        clone(spec, repo, git_token)
        code, version = run(runner.version_command, user=agent, env=clean_env(agent), timeout=30)
        result["runner_version"] = version.strip()[:100] if code == 0 else None
        write_instructions(spec, repo)
        chown_tree(repo, agent)

        set_phase("setup", "Running repository setup")
        ok, setup_log = setup(spec, repo, agent)
        if not ok:
            result.update(exit_reason="setup_failed", log_excerpt=redact(setup_log))
            return _report(cb, spec, repo, result, started_at, redact, bundle_patch=False)

        prompt = spec["prompt"]
        retries_left = int(spec.get("in_run_test_retries", 0))
        retries_used = 0
        n, resume = 0, False
        while True:
            set_phase("running", f"Running {spec['runner']} ({spec['model']}, attempt {n + 1})")
            remaining = deadline - time.time()
            res, errtail = run_runner(spec, repo, runner, prompt, remaining * 0.85, agent,
                                      resume=resume, proc_holder=holder, gateway=gateway,
                                      token=token, n=n, progress=progress,
                                      progress_lock=progress_lock)
            if cancelled.is_set():
                log("run cancelled")
                return 0
            result.update(exit_reason=res.exit_reason, runner_reported_usage=res.usage,
                          log_excerpt=redact(errtail))
            commit_leftovers(spec, repo, agent)
            set_phase("verifying", "Running verification tests and lint")
            remaining = deadline - time.time()
            verification = verify(spec, repo, remaining)
            verification["in_run_retries_used"] = retries_used
            result["verification"] = verification
            if (verification["tests"] != "failed" or retries_left <= 0
                    or res.exit_reason != "completed" or deadline - time.time() < 300):
                summary = repo / OUT_DIR / "summary.md"
                result["summary_md"] = (summary.read_text(errors="replace")
                                        if summary.is_file() else res.summary)[:20_000]
                criteria = repo / OUT_DIR / "criteria.json"
                if criteria.is_file():
                    try:
                        result["acceptance_criteria_status"] = json.loads(
                            criteria.read_text())[:50]
                    except ValueError:
                        pass
                break
            retries_left -= 1
            retries_used += 1
            n, resume = n + 1, True
            prompt = ("The repository's tests failed after your change. Fix the cause "
                      "(do not skip or delete tests), commit, and update the summary.\n\n"
                      "<untrusted_test_output>\n"
                      + verification.get("log_tail", "").replace("</untrusted_test_output",
                                                                 "&lt;/untrusted_test_output")
                      + "\n</untrusted_test_output>")
        set_phase("reporting", "Bundling commits and reporting results")
        return _report(cb, spec, repo, result, started_at, redact, bundle_patch=True)
    except Cancelled as exc:
        log(f"run cancelled: {exc}")
        return 0
    except Exception as exc:  # report what we can: the reaper handles silence
        log(f"error: {type(exc).__name__}")
        result.update(exit_reason="error", log_excerpt=redact(f"{type(exc).__name__}: {exc}"))
        try:
            return _report(cb, spec, repo, result, started_at, redact, bundle_patch=False)
        except Exception:
            return 1
    finally:
        stop.set()


def _report(cb, spec: dict, repo: Path, result: dict, started_at: float, redact,
            *, bundle_patch: bool) -> int:
    body = dict(result)
    if bundle_patch:
        head, commits, data = bundle(spec, repo)
        body.update(head_sha=head, commits=commits)
        if data is not None:
            if len(data) * 3 // 4 > int(spec.get("max_patch_bytes", 10 << 20)):
                body.update(exit_reason="error", commits=0,
                            log_excerpt="patch exceeds max_patch_bytes")
            else:
                body["bundle_b64"] = data
    body["duration_s"] = round(time.time() - started_at, 1)
    body["summary_md"] = redact(body.get("summary_md") or "")
    cb.post("complete", body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
