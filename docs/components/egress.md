# Egress Allowlist Proxy (`harness egress-proxy`)

Minimal async HTTP and `CONNECT` proxy ([harness/gateway/egress.py](../../harness/gateway/egress.py)) listening on `:3128` inside the internal `harness-sandbox` network. Sandboxes have no other outbound internet route.

## Data flow

```
Sandbox (`HTTPS_PROXY` / `HTTP_PROXY` = http://run:<run_token>@egress-proxy:3128)
  │
  ▼
EgressProxy.handle()
  ├── 1. Parse HTTP request line / CONNECT target + `Proxy-Authorization: Basic run:<token>`
  ├── 2. RunResolver.allowlist(token) (sha256 -> Postgres task_runs + installations, cached 60s)
  │       └─ returns 407 if missing/invalid/expired/inactive
  ├── 3. Check destination:
  │       ├─ internal_endpoints (e.g. `gateway:8090` for CLIs ignoring `NO_PROXY`) -> allow
  │       └─ port in {80, 443} AND host_allowed(host, allowlist) -> allow; else 403
  └── 4. Open upstream TCP connection (15s timeout), send `200 Connection Established` or HTTP request,
         and relay bytes with `_pipe()`
```

## Important code pieces

- **`RunResolver` (`egress.py`):**
  - Hashes the `run:<token>` password with SHA-256 and queries `task_runs` joined with `installations`.
  - Grants access only while `status IN ('starting', 'running')` and `now() < deadline_at`, returning `task_settings(...).egress_allowlist` (`DEFAULT_EGRESS_ALLOWLIST` + deployment/tenant additions).
  - Caches allowlists in memory for `CACHE_S = 60` seconds.
- **`host_allowed(host, allowlist)`:**
  - Case-insensitive exact domain match or single-prefix wildcard (`*.example.com` matches `a.example.com` but not `example.com` or `evil.com`).
- **`internal_endpoints` (`serve`):**
  - Parses `settings.sandbox_gateway_url` at startup and adds `(hostname, port)` (e.g. `gateway:8090`) to `internal_endpoints` so sandbox CLIs that route all HTTP traffic through `HTTP_PROXY` even when `NO_PROXY` lists `gateway` can still reach the LLM gateway without opening port `8090` to arbitrary hosts.
- **Default allowlist (`harness/tenant_settings.py:DEFAULT_EGRESS_ALLOWLIST`):**
  - GitHub (`github.com`, `codeload.github.com`, `objects.githubusercontent.com`), npm/Yarn, PyPI, Crates.io, Go proxy/sumdb, and Maven Central. Cloud metadata IPs (`169.254.169.254`) and arbitrary domains are denied (`403`).
