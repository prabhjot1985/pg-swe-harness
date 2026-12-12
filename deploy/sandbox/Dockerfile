# Sandbox image for Task Orchestrator runs (task-orchestrator/spec.md §5.2).
#
# Common toolchains, git, the runner CLIs and the `harness-sandbox` entrypoint. Release
# builds pin every runner version (--build-arg CLAUDE_CODE_VERSION=x.y.z,
# CODEX_VERSION=x.y.z) and deploy the image by digest. The entrypoint runs as root only
# to drop to the `agent` (runner) and `verify` (verification) users.
#
#   docker build -f deploy/sandbox/Dockerfile -t pg-swe-harness/sandbox:dev .

ARG PYTHON_IMAGE=python:3.12-bookworm
ARG NODE_IMAGE=node:22-bookworm
ARG GO_IMAGE=golang:1.23-bookworm
ARG RUST_IMAGE=rust:1-bookworm

FROM ${NODE_IMAGE} AS node
FROM ${GO_IMAGE} AS go
FROM ${RUST_IMAGE} AS rust

FROM ${PYTHON_IMAGE}
ARG CLAUDE_CODE_VERSION=latest
ARG CODEX_VERSION=latest
ARG GEMINI_CLI_VERSION=latest

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    GOROOT=/usr/local/go RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo \
    PATH=/usr/local/go/bin:/usr/local/cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates openjdk-17-jdk-headless \
      maven build-essential jq ripgrep \
 && rm -rf /var/lib/apt/lists/*

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
COPY --from=go /usr/local/go /usr/local/go
COPY --from=rust /usr/local/rustup /usr/local/rustup
COPY --from=rust /usr/local/cargo /usr/local/cargo

RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
                   "@openai/codex@${CODEX_VERSION}" \
                   "@google/gemini-cli@${GEMINI_CLI_VERSION}" \
 && npm cache clean --force \
 && pip install --no-cache-dir pytest

# Runner and verification users; caches they may write to are theirs.
RUN useradd --uid 1001 --create-home agent \
 && useradd --uid 1002 --create-home verify \
 && mkdir -p /home/agent/.gemini /work && chmod 755 /work \
 && printf '{"security":{"auth":{"selectedType":"gemini-api-key"}}}\n' \
      > /home/agent/.gemini/settings.json \
 && chown -R agent:agent /home/agent/.gemini \
 && chmod -R a+rX /usr/local/cargo /usr/local/rustup /usr/local/go

# The entrypoint is standard-library-only Python: no dependencies are installed.
COPY harness/__init__.py /opt/harness/harness/__init__.py
COPY harness/sandbox /opt/harness/harness/sandbox
ENV PYTHONPATH=/opt/harness
WORKDIR /work
ENTRYPOINT ["python3", "-m", "harness.sandbox.entrypoint"]
