"""Sandbox providers (task-orchestrator/spec.md §5.1).

``launch`` returns as soon as the sandbox is scheduled: workers never wait on one.
Every sandbox is labelled/tagged with its run id so ``list_running`` can find orphans.

* :class:`DockerProvider`: plain containers (Docker Engine API over the socket) on an
  internal network where only the egress proxy, gateway and API are reachable.
  **Development only: not a security boundary.**
* :class:`FargateProvider`: ECS ``RunTask`` on Fargate, one lightweight VM per run, in a
  private subnet with no public IP. Needs the ``aws`` extra (boto3).
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from harness.config import Settings

log = logging.getLogger(__name__)

LABEL = "pg-swe-harness.run"
SIZES = {"small": (2, 4), "medium": (4, 8), "large": (8, 16)}  # vCPU, GiB


@dataclass
class SandboxSpec:
    run_id: int
    image: str
    size: str
    disk_gib: int
    env: dict[str, str]
    timeout_s: int
    labels: dict[str, str] = field(default_factory=dict)


@dataclass
class SandboxRef:
    provider: str
    ref: str
    run_id: int | None = None


class SandboxError(Exception):
    """Launch failed: an infrastructure failure, retried as a new attempt (§11)."""


class SandboxProvider(Protocol):
    name: str

    async def launch(self, spec: SandboxSpec) -> SandboxRef: ...
    async def status(self, ref: SandboxRef) -> str: ...   # pending | running | stopped | unknown
    async def terminate(self, ref: SandboxRef) -> None: ...
    async def list_running(self) -> list[SandboxRef]: ...


# ---------------------------------------------------------------------------
# Docker (local development)
# ---------------------------------------------------------------------------

class DockerProvider:
    """Docker Engine API over its unix socket (no docker CLI needed in the worker)."""

    name = "docker"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None,
                 socket: str = "/var/run/docker.sock"):
        self.settings = settings
        self.client = client or httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=socket), base_url="http://docker",
            timeout=60)

    async def _call(self, method: str, path: str, **kw) -> httpx.Response:
        resp = await self.client.request(method, f"/v1.43{path}", **kw)
        return resp

    async def launch(self, spec: SandboxSpec) -> SandboxRef:
        cpus, gib = SIZES[spec.size]
        body = {
            "Image": spec.image,
            "Env": [f"{k}={v}" for k, v in spec.env.items()],
            "Labels": {LABEL: str(spec.run_id), **spec.labels},
            "HostConfig": {
                "NetworkMode": self.settings.sandbox_docker_network,
                "NanoCpus": cpus * 1_000_000_000, "Memory": gib * 1024 ** 3,
                "PidsLimit": 4096, "SecurityOpt": ["no-new-privileges"],
                "CapDrop": ["NET_RAW", "NET_ADMIN", "SYS_ADMIN"],
                "AutoRemove": False,
            },
        }
        name = f"harness-run-{spec.run_id}"
        try:
            resp = await self._call("POST", "/containers/create", params={"name": name},
                                    json=body)
            if resp.status_code == 409:  # a previous attempt left it behind
                await self._call("DELETE", f"/containers/{name}", params={"force": "true"})
                resp = await self._call("POST", "/containers/create", params={"name": name},
                                        json=body)
            if resp.status_code >= 300:
                raise SandboxError(f"create: {resp.status_code} {resp.text[:200]}")
            cid = resp.json()["Id"]
            resp = await self._call("POST", f"/containers/{cid}/start")
            if resp.status_code not in (204, 304):
                raise SandboxError(f"start: {resp.status_code} {resp.text[:200]}")
        except httpx.HTTPError as exc:
            raise SandboxError(f"docker: {type(exc).__name__}") from exc
        return SandboxRef(self.name, cid[:64], spec.run_id)

    async def status(self, ref: SandboxRef) -> str:
        resp = await self._call("GET", f"/containers/{ref.ref}/json")
        if resp.status_code == 404:
            return "stopped"
        if resp.status_code >= 300:
            return "unknown"
        state = (resp.json().get("State") or {}).get("Status", "")
        return {"created": "pending", "running": "running", "restarting": "running",
                "paused": "running", "exited": "stopped", "dead": "stopped",
                "removing": "stopped"}.get(state, "unknown")

    async def terminate(self, ref: SandboxRef) -> None:
        await self._call("DELETE", f"/containers/{ref.ref}", params={"force": "true"})

    async def list_running(self) -> list[SandboxRef]:
        resp = await self._call("GET", "/containers/json", params={
            "all": "true", "filters": json.dumps({"label": [LABEL]})})
        refs = []
        for c in resp.json() if resp.status_code == 200 else []:
            run = (c.get("Labels") or {}).get(LABEL, "")
            refs.append(SandboxRef(self.name, c["Id"][:64], int(run) if run.isdigit() else None))
        return refs


# ---------------------------------------------------------------------------
# Fargate (AWS)
# ---------------------------------------------------------------------------

class FargateProvider:
    name = "fargate"

    def __init__(self, settings: Settings, client: Any = None):
        if client is None:
            try:
                import boto3
            except ImportError as exc:  # pragma: no cover - depends on the extra
                raise RuntimeError("the fargate provider needs `pip install "
                                   "pg-swe-harness[aws]`") from exc
            client = boto3.client("ecs")
        self.ecs = client
        self.settings = settings
        if not (settings.sandbox_fargate_cluster and settings.sandbox_fargate_task_definition
                and settings.sandbox_fargate_subnets):
            raise RuntimeError("fargate provider needs HARNESS_SANDBOX_FARGATE_CLUSTER, "
                               "_TASK_DEFINITION and _SUBNETS")

    async def launch(self, spec: SandboxSpec) -> SandboxRef:
        cpus, gib = SIZES[spec.size]
        s = self.settings
        kwargs = {
            "cluster": s.sandbox_fargate_cluster,
            "taskDefinition": s.sandbox_fargate_task_definition,
            "launchType": "FARGATE",
            "count": 1,
            "startedBy": f"harness-run-{spec.run_id}"[:36],
            "networkConfiguration": {"awsvpcConfiguration": {
                "subnets": s.sandbox_fargate_subnets,
                "securityGroups": s.sandbox_fargate_security_groups,
                "assignPublicIp": "DISABLED"}},
            "overrides": {
                "cpu": str(cpus * 1024), "memory": str(gib * 1024),
                "ephemeralStorage": {"sizeInGiB": max(21, spec.disk_gib)},
                "containerOverrides": [{
                    "name": s.sandbox_fargate_container,
                    "environment": [{"name": k, "value": v} for k, v in spec.env.items()]}]},
            "tags": [{"key": LABEL, "value": str(spec.run_id)},
                     *({"key": k, "value": v} for k, v in spec.labels.items())],
            "propagateTags": "TASK_DEFINITION",
        }
        resp = await asyncio.to_thread(self.ecs.run_task, **kwargs)
        if resp.get("failures") or not resp.get("tasks"):
            raise SandboxError(f"RunTask: {json.dumps(resp.get('failures'))[:300]}")
        return SandboxRef(self.name, resp["tasks"][0]["taskArn"], spec.run_id)

    async def status(self, ref: SandboxRef) -> str:
        resp = await asyncio.to_thread(self.ecs.describe_tasks,
                                       cluster=self.settings.sandbox_fargate_cluster,
                                       tasks=[ref.ref])
        if not resp.get("tasks"):
            return "stopped"
        last = resp["tasks"][0].get("lastStatus", "")
        if last in ("PROVISIONING", "PENDING", "ACTIVATING"):
            return "pending"
        if last == "RUNNING":
            return "running"
        if last in ("DEACTIVATING", "STOPPING", "DEPROVISIONING", "STOPPED"):
            return "stopped"
        return "unknown"

    async def terminate(self, ref: SandboxRef) -> None:
        try:
            await asyncio.to_thread(self.ecs.stop_task,
                                    cluster=self.settings.sandbox_fargate_cluster,
                                    task=ref.ref, reason="pg-swe-harness terminate")
        except Exception as exc:  # already stopped or gone: terminate is idempotent
            log.info("stop_task: %s", type(exc).__name__)

    async def list_running(self) -> list[SandboxRef]:
        arns: list[str] = []
        token = None
        while True:
            kwargs = {"cluster": self.settings.sandbox_fargate_cluster,
                      "desiredStatus": "RUNNING"}
            if token:
                kwargs["nextToken"] = token
            resp = await asyncio.to_thread(self.ecs.list_tasks, **kwargs)
            arns += resp.get("taskArns", [])
            token = resp.get("nextToken")
            if not token:
                break
        refs = []
        for i in range(0, len(arns), 100):
            resp = await asyncio.to_thread(self.ecs.describe_tasks,
                                           cluster=self.settings.sandbox_fargate_cluster,
                                           tasks=arns[i:i + 100], include=["TAGS"])
            for t in resp.get("tasks", []):
                run = next((tag["value"] for tag in t.get("tags", [])
                            if tag["key"] == LABEL), None)
                if run is not None or (t.get("startedBy") or "").startswith("harness-run-"):
                    refs.append(SandboxRef(self.name, t["taskArn"],
                                           int(run) if run and run.isdigit() else None))
        return refs


def build_provider(settings: Settings) -> SandboxProvider:
    if settings.sandbox_provider == "fargate":
        return FargateProvider(settings)
    if settings.sandbox_provider == "docker":
        return DockerProvider(settings)
    raise RuntimeError(f"unknown sandbox provider {settings.sandbox_provider!r}")
