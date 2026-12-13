"""Runner adapters (task-orchestrator/spec.md §6). Standard library only: this module
runs inside the sandbox image.

Each adapter builds the headless command for one coding-agent CLI, points it at the
LLM gateway with the run token as its API key, and parses its JSON transcript. The
flags are pinned per adapter version; check them when the image bumps a CLI.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RunnerRequest:
    prompt: str
    model: str
    max_turns: int
    remaining_s: float
    gateway_url: str
    run_token: str


@dataclass
class RunnerResult:
    exit_reason: str                 # completed | max_turns | error | killed
    summary: str = ""
    usage: dict[str, int] = field(default_factory=dict)  # self-reported, comparison only
    transcript: Path | None = None


class ClaudeCode:
    name = "claude-code"
    instructions_file = "CLAUDE.md"
    version_command = ["claude", "--version"]
    adapter_version = "1"

    def command(self, req: RunnerRequest, *, resume: bool = False) -> list[str]:
        cmd = ["claude", "-p", req.prompt, "--output-format", "stream-json", "--verbose",
               "--max-turns", str(req.max_turns), "--model", req.model,
               "--dangerously-skip-permissions"]
        if resume:
            cmd.append("--continue")
        return cmd

    def env(self, req: RunnerRequest) -> dict[str, str]:
        env = {"ANTHROPIC_API_KEY": req.run_token,
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
               "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1",
               "DISABLE_ERROR_REPORTING": "1"}
        if req.gateway_url:  # empty only in offline evals, which call the provider directly
            env["ANTHROPIC_BASE_URL"] = f"{req.gateway_url.rstrip('/')}/anthropic"
        return env

    def parse_result(self, transcript: Path, exit_code: int) -> RunnerResult:
        final = None
        for line in _lines(transcript):
            if line.get("type") == "result":
                final = line
        if final is None:
            return RunnerResult("error" if exit_code else "completed", transcript=transcript)
        subtype = final.get("subtype", "")
        reason = ("completed" if subtype == "success" and not final.get("is_error")
                  else "max_turns" if subtype == "error_max_turns" else "error")
        usage = final.get("usage") or {}
        return RunnerResult(
            reason, summary=str(final.get("result") or "")[:20_000],
            usage={"input": int(usage.get("input_tokens", 0))
                   + int(usage.get("cache_read_input_tokens", 0))
                   + int(usage.get("cache_creation_input_tokens", 0)),
                   "output": int(usage.get("output_tokens", 0))},
            transcript=transcript)


class Codex:
    name = "codex"
    instructions_file = "AGENTS.md"
    version_command = ["codex", "--version"]
    adapter_version = "1"

    def command(self, req: RunnerRequest, *, resume: bool = False) -> list[str]:
        if resume:
            return ["codex", "exec", "resume", "--last", "--json", "--skip-git-repo-check",
                    "--model", req.model, req.prompt]
        # Codex's own sandbox is set to full access: the outer sandbox is the boundary.
        return ["codex", "exec", "--json", "--skip-git-repo-check",
                "--sandbox", "danger-full-access", "--model", req.model, req.prompt]

    def env(self, req: RunnerRequest) -> dict[str, str]:
        env = {"OPENAI_API_KEY": req.run_token, "CODEX_API_KEY": req.run_token}
        if req.gateway_url:
            env["OPENAI_BASE_URL"] = f"{req.gateway_url.rstrip('/')}/openai/v1"
        return env

    def parse_result(self, transcript: Path, exit_code: int) -> RunnerResult:
        summary, usage, failed = "", {"input": 0, "output": 0}, False
        for line in _lines(transcript):
            kind = line.get("type", "")
            item = line.get("item") or {}
            if kind == "item.completed" and item.get("type") in ("agent_message",
                                                                 "assistant_message"):
                summary = str(item.get("text") or "")
            elif kind == "turn.completed":
                u = line.get("usage") or {}
                usage["input"] += int(u.get("input_tokens", 0))
                usage["output"] += int(u.get("output_tokens", 0))
            elif kind in ("turn.failed", "error"):
                failed = True
        reason = "error" if failed or exit_code else "completed"
        return RunnerResult(reason, summary=summary[:20_000], usage=usage,
                            transcript=transcript)


class Gemini:
    name = "gemini"
    instructions_file = "GEMINI.md"
    version_command = ["gemini", "--version"]
    adapter_version = "1"

    def command(self, req: RunnerRequest, *, resume: bool = False) -> list[str]:
        cmd = ["gemini", "-p", req.prompt, "--output-format", "stream-json",
               "--model", req.model, "--approval-mode", "yolo", "--skip-trust"]
        if resume:
            cmd += ["--resume", "latest"]
        return cmd

    def env(self, req: RunnerRequest) -> dict[str, str]:
        env = {"GEMINI_API_KEY": req.run_token,
               "GEMINI_TELEMETRY_ENABLED": "false"}
        if req.gateway_url:
            env["GOOGLE_GEMINI_BASE_URL"] = f"{req.gateway_url.rstrip('/')}/gemini"
        return env

    def parse_result(self, transcript: Path, exit_code: int) -> RunnerResult:
        chunks: list[str] = []
        usage = {"input": 0, "output": 0}
        final = None
        saw_error = False
        for line in _lines(transcript):
            kind = line.get("type", "")
            if kind == "message" and line.get("role") == "assistant":
                content = line.get("content")
                if isinstance(content, str) and content:
                    chunks.append(content)
            elif kind == "error":
                saw_error = True
            elif kind == "result":
                final = line
        summary = "".join(chunks)
        if final is None:
            reason = "error" if exit_code or saw_error else "completed"
            return RunnerResult(reason, summary=summary[:20_000], usage=usage,
                                transcript=transcript)
        stats = final.get("stats") or {}
        usage = {
            "input": int(stats.get("input_tokens") or stats.get("input") or 0),
            "output": int(stats.get("output_tokens") or stats.get("output") or 0),
        }
        status = str(final.get("status") or "").lower()
        reason = "completed" if status == "success" and exit_code == 0 else "error"
        return RunnerResult(reason, summary=summary[:20_000], usage=usage,
                            transcript=transcript)


RUNNERS = {r.name: r for r in (ClaudeCode(), Codex(), Gemini())}


def _lines(path: Path):
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                raw = raw.strip()
                if raw.startswith("{"):
                    try:
                        yield json.loads(raw)
                    except ValueError:
                        continue
    except FileNotFoundError:
        return
