# FactoryHorde Runner & Factory Isolation — Engineering Implementation Plan

**Status:** Suspended on 2026-12-22 before implementation; see [`README.md`](./README.md#status). Ready to execute (no production code modified by this plan).  
**Date:** 2026-12-21  
**Architecture Reference:** [`PLAN.md`](./PLAN.md)  
**Target File:** [`IMPLEMENTATION_PLAN.md`](./IMPLEMENTATION_PLAN.md)

### Locked-In Architectural Decisions

All six decisions from `PLAN.md` are frozen for this plan across **4 distinct single-purpose Linode components** inside an isolated Linode VPC (`10.10.0.0/16`):

1. **Single-tenant throwaway Linodes + small warm pool** — 1 disposable Linode per active conversation, build, validator factory run, or judge app sandbox inside an isolated Linode VPC. *(Trigger: >20–30 concurrent idle free chats or >1,500–2,000 chats/mo → add denser interview `RuntimeBackend` in `runner/sandbox.py`.)*
2. **Separate dedicated Credential Gateway Linode (`$5/mo`) & Egress Proxy Linode (`$5–$12/mo`) outside Trusted Linodes** — Credential Gateway holds API keys only (stateless, zero disk cache, zero registry code; separate Linode per role in production, `2 × $5 = $10/mo`). Egress Proxy holds **zero API keys** and serves `:8080` Tier 1 Read-Only Package Registry Proxy (disk cache) + `:3128` host-only GHCR pull proxy. *(Trigger: high inference or package throughput → scale either Linode independently.)*
3. **Linode VPC + Source-IP authentication (`PUT`/`DELETE /admin/workers/{vpc_ip}`) + plain `ssh :22` control** — zero inbound connections from workers to Trusted Linodes; least-privilege leasing per gateway; mandatory revoke-before-destroy on **both** gateways + hard server-side TTL + strict 1-active-job-per-VM. *(Trigger: packing multiple concurrent jobs onto one shared worker VM → add per-job token authentication in `runner/gateway.py` and the worker relay.)*
4. **Hardened `runc` inside single-tenant throwaway Linodes + external source-IP/phase gating** — native Linux container runtime inside each disposable VM; hard boundaries enforced externally by the Linode hypervisor, Cloud Firewall, Credential Gateway, and Egress Proxy. *(Trigger: second in-VM kernel boundary required → configure alternate OCI runtime on golden worker image and `LinodeSshBackend._command()`.)*
5. **Trusted `factory-horde-judge` on Trusted Linodes + thin Docker-less `executor-bridge`** — `spec/file-protocol.md` v1 and `validator/src/validator/file_communicator.py` remain untouched; only untrusted factories and `ApplicationRunner` app sandboxes leave the validator host. *(Trigger: operational cleanup → fold `executor-bridge` into `validator/src/validator/file_communicator.py`.)*
6. **External Tier 1 Read-Only Package Registry Proxy (`:8080`) + host-only GHCR pull proxy (`:3128`)** — defer Tier 2 custom-domain `CONNECT` until a task requires domains outside PyPI/npm. *(Trigger: first task needing custom external HTTPS domains → enable Tier 2 policy `CONNECT` in `runner/egress/`.)*

---

## 1. Go / No-Go Verdict: Can We Begin Implementation Immediately?

**Verdict: YES — begin immediately.**

- **Pre-merge cloud gate (Milestone 0):** Run a **1-hour (~$0.10)** live Linode VPC validation spike (2× `g6-nanode-1` at `$0.0075/hr` each for separate Credential Gateway and Egress Proxy + 1× `g6-standard-2` worker) to confirm the four cloud behaviors local Docker experiments cannot prove:
  1. Custom golden worker image boot + VPC SSH readiness time (`<60s` target for warm-pool replenish).
  2. Real Linode VPC + Cloud Firewall isolation: allows **only** `:8444` to Credential Gateway VPC IP and **only** `:8080`/`:3128` to Egress Proxy VPC IP, while dropping **both** `:8443` Admin APIs, Trusted Linodes, peer worker VPC IPs, and internet.
  3. Real HTTPS `:8444` unbuffered SSE streaming latency, chunk flushing, keepalive behavior, instant `403` after `DELETE /admin/workers/{vpc_ip}`, and hard TTL expiry under Claude Code `/v1/messages` traffic.
  4. Real `:3128` GHCR pull proxy (`ghcr.io` + `pkg-containers.githubusercontent.com`) and instant source-IP phase revocation (`allow_ghcr_pull=false` returns `403` before any factory container starts).
- **Parallelizable right now:** Milestones 1, 2, and 3 (`runner/egress/`, `runner/gateway.py`, `runner/linode_pool.py`) are pure Python 3.14 stdlib modules with full offline unit-test harnesses and **zero** impact on current Refinery/mainnet behavior. They can be written and reviewed in parallel with Milestone 0.
- **No blocker from existing repo contracts:** `runner/` and `executor/` already isolate Docker/runtime code cleanly (`runner/sandbox.py`, `executor/executor.py`) and have thorough fake-Docker test suites plus `facilitator/app/src/facilitator/factory/tests/test_runner_contract.py`.

### Rollout Dependency Graph

```mermaid
flowchart LR
    M0["Milestone 0\n1-hr Linode VPC Spike\n(~$0.10)"] --> M4["Milestone 4 (PR 4)\nRuntimeBackend +\nLinodeSshBackend"]
    M1["Milestone 1 (PR 1)\nrunner/egress/ + factory-horde-egress.service\n(Egress Proxy Linode, 0 keys)"] --> M3["Milestone 3 (PR 3)\nrunner/linode_pool.py\n(VPC pool + revoke BOTH)"]
    M2["Milestone 2 (PR 2)\nrunner/gateway.py + factory-horde-gateway.service\n(Credential GW Linode, keys only)"] --> M3
    M1 --> M4
    M2 --> M4
    M3 --> M4
    M4 --> M5["Milestone 5 (PR 5)\nexecutor-bridge +\nseparate install container"]
    M5 --> M6["Milestone 6 (PR 6)\nMainnet Subnet 12,\nObservability & Cleanup"]
```

---

## 2. Milestone 0 — 1-Hour Live Linode VPC Validation Spike (Pre-Merge Gate)

**Budget:** ~$0.10 (2× `g6-nanode-1` 1 GB at `$0.0075/hr` each for separate Credential Gateway and Egress Proxy + 1× temporary `g6-standard-2` 4 GB worker at `$0.036/hr` for 1 hour, plus 1 snapshot/image build; Linode VPC is free).

### Step-by-Step Procedure

1. **Create Linode VPC + Subnet (`fh-spike-vpc`, `10.10.0.0/16`, subnet `10.10.1.0/24`):**
   - Attach the Control Plane test host, Credential Gateway Linode, Egress Proxy Linode, and Worker Linode(s) to `10.10.1.0/24`.
   - Record VPC IPs: `<CP_VPC_IP>`, `<CRED_GW_VPC_IP>`, `<EGRESS_VPC_IP>`, `<WORKER_A_VPC_IP>`, `<WORKER_B_VPC_IP>`.
   - Never use Linode's legacy shared Private IP (`192.168.128.0/17`).

2. **Create Linode Cloud Firewall (`fh-worker-spike-fw`):**
   - Inbound policy: `DROP`.
     - Rule: `ACCEPT TCP 22` from `<CP_VPC_IP>/32`.
   - Outbound policy: `DROP`.
     - Rule: `ACCEPT TCP 8444` to `<CRED_GW_VPC_IP>/32`.
     - Rule: `ACCEPT TCP 8080, 3128` to `<EGRESS_VPC_IP>/32`.
   - Verify no default `ACCEPT` rules remain for IPv4 **or** IPv6.

3. **Provision separate `g6-nanode-1` Credential Gateway & Egress Proxy Linodes (Ubuntu 24.04/26.04):**
   - **Credential Gateway Linode (`<CRED_GW_VPC_IP>`):** Generate internal CA + server cert with SAN `IP:<CRED_GW_VPC_IP>` (save public `gateway-ca.crt`). Bind `:8444` (HTTPS Credential Gateway mock) strictly to `<CRED_GW_VPC_IP>`. Bind `:8443` Admin API strictly to CP-firewalled interface (`ACCEPT TCP 8443` from `<CP_VPC_IP>/32` only). Zero package proxy code, zero disk cache.
   - **Egress Proxy Linode (`<EGRESS_VPC_IP>`):** Bind `:8080` (Tier 1 Read-Only Package Registry mock) and `:3128` (GHCR `CONNECT` proxy) strictly to `<EGRESS_VPC_IP>`. Bind `:8443` Admin API strictly to CP-firewalled interface (`ACCEPT TCP 8443` from `<CP_VPC_IP>/32` only). Zero API keys.

4. **Build & boot Golden Worker Image (`fh-worker-golden-v1`):**
   - Base Ubuntu LTS, Docker Engine 28+ (native `runc`), `jq`, `tar`, `openssh-server`, `ca-certificates`.
   - Bake Credential Gateway's public TLS CA cert at `/etc/factory-horde/gateway-ca.crt` (public cert only — zero private keys).
   - `/etc/docker/daemon.json`: configure `"default-address-pools": [{"base": "10.200.0.0/16", "size": 24}]` and `"log-driver": "json-file"`.
   - `/etc/systemd/system/docker.service.d/proxy.conf`:
     ```ini
     [Service]
     Environment="HTTP_PROXY=http://<EGRESS_VPC_IP>:3128"
     Environment="HTTPS_PROXY=http://<EGRESS_VPC_IP>:3128"
     Environment="NO_PROXY=localhost,127.0.0.1,10.200.0.0/16"
     ```
   - `cloud-init` creates non-root `fhworker` user (in `docker` group) with Control Plane SSH public key only; password auth disabled (`PasswordAuthentication no`).
   - Capture Linode private image via API (`POST /v4/images`), then boot a fresh instance in `fh-spike-vpc` with `fh-worker-spike-fw` attached. Time **API create → plain VPC SSH `echo ok`**.

5. **Test 1 — VPC + Cloud Firewall `DROP` matrix (run inside Worker A):**
   - Expect **timeout/drop** on: `<CRED_GW_VPC_IP>:8443`, `<EGRESS_VPC_IP>:8443`, `<CRED_GW_VPC_IP>:8080`, `<EGRESS_VPC_IP>:8444`, `<WORKER_B_VPC_IP>:22`, `<CP_VPC_IP>:22`, `<CP_VPC_IP>:443`, `1.1.1.1:443`, `8.8.8.8:53` (TCP & UDP), `169.254.169.254:80`, `10.0.0.1:80`, IPv6 `2606:4700:4700::1111:443`, and ICMP ping.
   - Expect **TCP connect succeeds** only on: `<CRED_GW_VPC_IP>:8444`, `<EGRESS_VPC_IP>:8080`, and `<EGRESS_VPC_IP>:3128`.
   - Expect **Control Plane → Worker A `:22`** over VPC succeeds.

6. **Test 2 — HTTPS `:8444` unbuffered SSE streaming + revocation + hard TTL (Credential Gateway):**
   - Call `PUT /admin/workers/<WORKER_A_VPC_IP>` on `<CRED_GW_VPC_IP>:8443` with `ttl_seconds=45`.
   - Inside Worker A (and inside a hardened `runc` container via stateless local relay verifying `/etc/factory-horde/gateway-ca.crt`): stream 20 mock SSE events spaced 500 ms apart + one 20 s pause, and run one real Claude Code `/v1/messages` request.
   - Wait past `ttl_seconds=45` → next request returns `403` automatically.
   - Re-issue lease, verify `200`, then call `DELETE /admin/workers/<WORKER_A_VPC_IP>` → next request returns **`403` immediately** (`<1 s`).

7. **Test 3 — `:3128` GHCR pull + phase revocation (Egress Proxy):**
   - Call `PUT /admin/workers/<WORKER_A_VPC_IP>` on `<EGRESS_VPC_IP>:8443` with `allow_ghcr_pull=true, allow_tier1_packages=false`.
   - Inside Worker A: `docker pull --platform linux/amd64 ghcr.io/<test-factory>@sha256:<digest>` → must succeed (note any redirect domains beyond `ghcr.io` and `pkg-containers.githubusercontent.com`).
   - Flip `allow_ghcr_pull=false` → `curl -x http://<EGRESS_VPC_IP>:3128 https://ghcr.io/v2/` and uncached `docker pull` fail immediately with HTTP `403`.
   - Verify `:8080` returns `403` when `allow_tier1_packages=false`, and `200` on `GET /pypi/simple/flask/` when `allow_tier1_packages=true`.

8. **Teardown:** Delete spike worker Linodes, spike Credential Gateway and Egress Proxy Linodes (unless promoted directly to Refinery), and temporary firewall rules. Retain validated golden image ID and VPC notes in PR 1 description.

### Milestone 0 Acceptance Criteria

| Check | Pass Condition |
|---|---|
| Golden image boot → VPC SSH ready | `<90s` (target `<60s`) |
| VPC + Cloud Firewall isolation | Allows ONLY `:8444` to Credential Gateway VPC IP and ONLY `:8080`/`:3128` to Egress Proxy VPC IP; drops both `:8443` Admin APIs, Trusted Linodes, peer workers, DNS, IPv6, ICMP, and internet |
| HTTPS `:8444` SSE streaming + revoke | All 20 events arrive incrementally (`p95` jitter `<150 ms`, zero chunk batching); `DELETE /admin/workers/{vpc_ip}` and hard TTL both return `403` within `<1 s` |
| GHCR pull + revocation | Public/digest GHCR pull succeeds with `allow_ghcr_pull=true`; returns `403` within `<1 s` of flipping `allow_ghcr_pull=false` |
| Observed GHCR upstream domains | Confirmed exact allowlist (`ghcr.io`, `pkg-containers.githubusercontent.com`, or any CDN domain discovered during pull) |

---

## 3. Milestone 1 (PR 1) — Egress Proxy Linode (`runner/egress/`, Zero API Keys)

**Goal:** Pure Python 3.14 stdlib service deployed on the dedicated **Egress Proxy Linode** (`$5–$12/mo`, **zero API keys**), owning `EgressPolicyStore` (`allow_ghcr_pull`, `allow_tier1_packages`, `job_id`, server-computed `expires_at`), the Tier 1 Read-Only Package Registry Proxy (`:8080`, disk cache), the host-only GHCR `CONNECT` pull proxy (`:3128`), and its own Bearer-protected HTTPS Admin API (`:8443`).

### New Files

| File | Responsibility |
|---|---|
| `runner/egress/__init__.py` | Package marker. |
| `runner/egress/policy.py` | Thread-safe `EgressPolicyStore`: maps worker `vpc_ip` → `EgressPolicy(vpc_ip: str, allow_ghcr_pull: bool, allow_tier1_packages: bool, job_id: str | None, expires_at: float)` (**zero API keys**), server-computed hard TTL expiry, constant-time Bearer token check (`hmac.compare_digest`), active GHCR relay socket tracking/cancellation, JSON audit logger. |
| `runner/egress/registry_proxy.py` | `Tier1RegistryProxy` on `<egress_vpc_ip>:8080`: terminates HTTP from workers, enforces `allow_tier1_packages`, `GET`/`HEAD` only, header stripping, path traversal rejection, PyPI `/simple/` HTML link rewriting to `/pypi/packages/*`, npm metadata & tarball rewriting/proxying, bounded disk LRU cache, upstream HTTPS via stdlib `http.client.HTTPSConnection`. |
| `runner/egress/ghcr_proxy.py` | `GhcrPullProxy` on `<egress_vpc_ip>:3128`: enforces `allow_ghcr_pull`, `CONNECT` method + port `443` only, exact domain allowlist (`ghcr.io`, `pkg-containers.githubusercontent.com`, configurable via env), rejects IP literals and non-global resolved IPs (`ipaddress.ip_address(ip).is_global`), raw bidirectional TCP relay with idle timeout and immediate close on policy revocation. |
| `runner/egress/__main__.py` | CLI entrypoint starting `:8080` Tier 1, `:3128` GHCR, and `:8443` HTTPS Admin API (bound strictly to CP-firewalled interface), graceful `SIGTERM`/`SIGINT` shutdown, env config validation. |
| `runner/egress/factory-horde-egress.service` | Hardened systemd unit (`NoNewPrivileges=true`, `ProtectSystem=strict`, `PrivateTmp=true`, `ReadWritePaths=/var/cache/factory-horde-egress`, non-root user, `EnvironmentFile=/etc/factory-horde-egress.env`). |
| `runner/tests/test_egress.py` | Full offline unit & integration tests using loopback mock PyPI, npm, and GHCR upstream servers. |

### Exact Contracts

#### 1. `EgressPolicyStore` (`runner/egress/policy.py` — Zero API Keys)
```python
@dataclass(frozen=True)
class EgressPolicy:
    vpc_ip: str
    allow_ghcr_pull: bool
    allow_tier1_packages: bool
    job_id: str | None
    expires_at: float             # time.time() hard deadline computed server-side
```
- **Default-deny:** Any `client_address[0]` absent or past `expires_at` is denied (`403`) on both `:8080` and `:3128`.
- **Zero secrets:** Holds no OpenRouter, Anthropic, BYOK, or Pixabay keys anywhere in process memory or env.

#### 2. Tier 1 Read-Only Package Registry Proxy (`<egress_vpc_ip>:8080`, HTTP over VPC)
- Absent, expired, or `allow_tier1_packages=False` → `403` (`decision="deny", reason="phase_disabled"`).
- `GET` and `HEAD` only (`POST`/`PUT`/`DELETE`/`PATCH`/`OPTIONS`/`CONNECT` → `405` with `Allow: GET, HEAD`).
- Reject `..`, `%2e%2e` (including double-encoded), `\`, `\x00`, control chars, and unknown prefixes (`400`/`403`).
- Routes: `/healthz`, `/pypi/simple/<project>/`, `/pypi/packages/<path>` (disk LRU cache), `/npm/<pkg>`, `/npm/<pkg>/-/<tarball>.tgz` (disk LRU cache); rewrites upstream URLs to `http://<advertised_host>:8080/...`.
- Strips `Authorization`, `Cookie`, `Proxy-Authorization`, `Host`, and all `X-*` headers upstream; strips `Set-Cookie` on responses.
- Structured JSON audit log on stdout (`timestamp`, `job_id`, `worker_ip`, `tier`, `method`, `target`, `decision`, `reason`, `status`, `bytes`, `cache_hit`).

#### 3. Host-Only GHCR Pull Proxy (`<egress_vpc_ip>:3128`, `CONNECT` over VPC)
- Absent, expired, or `allow_ghcr_pull=False` → `403` (`phase_disabled`).
- `CONNECT` only (`405`), port `443` only (`403`).
- Exact allowlist (`EGRESS_GHCR_ALLOWLIST`, default `ghcr.io,pkg-containers.githubusercontent.com`), rejects IP literals and non-global resolved IPs, connects to validated resolved IP.
- Tracks active relay sockets per `vpc_ip` so flipping `allow_ghcr_pull=false` or calling `DELETE` terminates open connections immediately.

#### 4. Egress Proxy Admin API (`:8443`, HTTPS + Bearer)
- Required header: `Authorization: Bearer <EGRESS_ADMIN_TOKEN>` (fails closed if empty or `<32` chars).
- `PUT /admin/workers/{vpc_ip}`: `{"allow_ghcr_pull": bool, "allow_tier1_packages": bool, "job_id": str | None, "ttl_seconds": int}` → computes hard `expires_at` (`max_ttl_seconds=7200`), closes open GHCR sockets if `allow_ghcr_pull=false`, returns `200`.
- `DELETE /admin/workers/{vpc_ip}`: clears policy, closes active GHCR relay sockets, returns `204`.
- `GET /admin/workers` (summary list), `GET /healthz`.

### Tests & QA Commands

```bash
uv run --project validator ruff check runner
uv run --project validator ruff format --check runner
uv run --project validator basedpyright runner
uv run --project validator pytest -q --tb=short -r fE runner/tests/test_egress.py
```

---

## 4. Milestone 2 (PR 2) — Credential Gateway Linode (`runner/gateway.py`, Keys Only, Stateless)

**Goal:** Pure Python 3.14 stdlib service deployed on the dedicated **Credential Gateway Linode** (`$5/mo` per role, `g6-nanode-1`). Holds **only** API keys in memory (`LeaseStore` keyed by `vpc_ip`), **zero** disk cache, **zero** HTML/JSON registry rewriting, and **zero** package proxy code. Exposes HTTPS **`:8444`** strictly on its VPC interface and its own Bearer-protected HTTPS Admin API **`:8443`** reachable only from the Trusted Linode VPC IP.

### Exact Classes & Files

| File | Responsibility |
|---|---|
| `runner/gateway.py` | Standalone `LeaseStore` (`InferenceLease` keyed by `vpc_ip`), `CredentialGateway` HTTPS `:8444` server (TLS 1.2+), `:8443` HTTPS Bearer Admin API (`PUT`/`DELETE /admin/workers/{vpc_ip}`, `GET /admin/workers`, `GET /healthz`), unbuffered SSE streaming, zero disk cache, zero registry code. |
| `runner/factory-horde-gateway.service` | Hardened systemd unit (`NoNewPrivileges=true`, `ProtectSystem=strict`, `PrivateTmp=true`, `MemoryMax=256M`, `CPUQuota=50%`, non-root user, `EnvironmentFile=/etc/factory-horde-gateway.env`, zero writable disk paths). |
| `runner/tests/test_gateway.py` | Full offline unit & integration tests (loopback TLS, all 5 `RouteProfile`s, SSE chunking, revocation, TTL, `429`, `413`). |

```python
class RouteProfile(StrEnum):
    TURN = "turn"                        # /v1/messages* only, runner key, NO images, NO stocks
    BUILD_RUNNER = "build_runner"        # /v1/messages* + /stock/*, runner key, NO images
    BUILD_OPENROUTER = "build_openrouter"  # /v1/messages* + POST /v1/images + /stock/*, BYOK OpenRouter
    BUILD_ANTHROPIC = "build_anthropic"  # /v1/messages* + /stock/*, BYOK Anthropic
    VALIDATOR = "validator"              # /v1/messages* only, validator's OpenRouter key

@dataclass(frozen=True)
class InferenceLease:
    vpc_ip: str
    profile: RouteProfile
    secret: str                          # cleared on revoke; never logged or returned
    stock_keys: dict[str, str]
    max_requests: int
    job_id: str | None
    expires_at: float                    # time.time() hard deadline computed server-side
```

### Exact Route & Header Parity With Existing Caddyfiles

Mirrors [`runner/Caddyfile`](../../runner/Caddyfile), [`runner/openrouter.Caddyfile`](../../runner/openrouter.Caddyfile), [`runner/api-key.Caddyfile`](../../runner/api-key.Caddyfile), and [`runner/stocks/pixabay.Caddyfile`](../../runner/stocks/pixabay.Caddyfile):

| Path / Method | Profiles Allowed | Upstream Target | Request Header / Query Rewrites | Streaming |
|---|---|---|---|---|
| `GET /healthz` | Local check | Local `200 ok` | None | N/A |
| `/v1/messages*` (any method) | `TURN`, `BUILD_RUNNER`, `BUILD_OPENROUTER`, `VALIDATOR` | `https://openrouter.ai/api{uri}` | `Host: openrouter.ai`, remove `x-api-key`, set `Authorization: Bearer <secret>`, strip `oauth-[0-9-]+` from `anthropic-beta` | **Unbuffered SSE** (`read1` / small chunk loop + immediate `wfile.flush()`) |
| `/v1/messages*` (any method) | `BUILD_ANTHROPIC` | `https://api.anthropic.com{uri}` | `Host: api.anthropic.com`, remove `Authorization`, set `x-api-key: <secret>`, strip `oauth-[0-9-]+` from `anthropic-beta` | **Unbuffered SSE** |
| `POST /v1/images` (exact path) | `BUILD_OPENROUTER` **only** (all others `404`) | `https://openrouter.ai/api/v1/images` | `Host: openrouter.ai`, remove `x-api-key`, set `Authorization: Bearer <secret>` | Standard body |
| `GET /stock/pixabay/api/` | `BUILD_RUNNER`, `BUILD_OPENROUTER`, `BUILD_ANTHROPIC` (when `pixabay` key configured) | `https://pixabay.com/api/?...&key=<STOCK_PIXABAY_API_KEY>` | Strip `/stock/pixabay` prefix, **override** `key` query param with runner's key, `Host: pixabay.com`, `User-Agent: FactoryHorde runner (stock photos for a website build)`, remove `x-api-key` & `Authorization` | Standard body |
| `GET /stock/pixabay/get/*` | Same as above | `https://pixabay.com/get/*` | Strip `/stock/pixabay` prefix, `Host: pixabay.com`, same `User-Agent`, remove `x-api-key` & `Authorization` | Streaming bytes |
| Everything else | All | Local `404` | None | N/A |

### Admin API (`:8443`, HTTPS + Bearer `<CREDENTIAL_GATEWAY_ADMIN_TOKEN>`)
- `PUT /admin/workers/{vpc_ip}`: `{"profile", "secret", "stock_keys", "max_requests", "job_id", "ttl_seconds"}` → computes hard `expires_at` (`max_ttl_seconds=7200`), stores in `LeaseStore`, returns redacted `200`.
- `DELETE /admin/workers/{vpc_ip}`: immediately clears secret reference and removes lease → returns `204` (`403` on next `:8444` request).
- `GET /admin/workers`: redacted summary (zero secrets).
- `GET /healthz`: `200 ok`.

### Internal TLS Setup
- One-time internal CA per environment (`gateway-ca.key` kept offline on ops vault; public `gateway-ca.crt` baked into golden worker image at `/etc/factory-horde/gateway-ca.crt`).
- Issue server cert with SAN `IP:<CRED_GW_VPC_IP>` for the Credential Gateway Linode's `:8444` and `:8443` listeners.
- Zero secret logging; `Content-Length <= 32 MiB` (`413`, missing `411`); `oauth-*` regex parity: `re.sub(r",\s*$", "", re.sub(r"\s*oauth-[0-9-]+\s*(,|$)", "", header_value))`.

### Tests & QA Commands

```bash
uv run --project validator ruff check runner
uv run --project validator ruff format --check runner
uv run --project validator basedpyright runner
uv run --project validator pytest -q --tb=short -r fE runner/tests/test_gateway.py
```

---

## 5. Milestone 3 (PR 3) — Linode VPC Warm Pool Manager & Dual-Gateway Revoke-Before-Destroy (`runner/linode_pool.py`)

**Goal:** ~350-line stdlib module managing throwaway worker Linodes inside the **Linode VPC** via Linode API v4 (`urllib.request`), tracking `vm.vpc_ip`, holding **both** `EgressAdminClient` and `GatewayAdminClient`, and enforcing **revoke-before-destroy on both gateways** across every shutdown and reap path.

### Golden Worker Image & Cloud-Init Spec

Documented in `runner/worker/cloud-init.yaml` (referenced by `LINODE_WORKER_IMAGE_ID`):
- Ubuntu 24.04/26.04 LTS, Docker Engine 28+ (native `runc`).
- Public CA certificate baked at **`/etc/factory-horde/gateway-ca.crt`** (`0644`, public cert only) so stateless worker relays verify the Credential Gateway's HTTPS `:8444` listener.
- `/etc/docker/daemon.json`:
  ```json
  {
    "default-address-pools": [{"base": "10.200.0.0/16", "size": 24}],
    "log-driver": "json-file",
    "log-opts": {"max-size": "10m", "max-file": "3"}
  }
  ```
- `/etc/systemd/system/docker.service.d/proxy.conf`: points `dockerd` exclusively at `http://<EGRESS_VPC_IP>:3128` (`HTTP_PROXY`/`HTTPS_PROXY`), with `NO_PROXY=localhost,127.0.0.1,10.200.0.0/16`.
- `cloud-init`: creates `fhworker` user (member of `docker` group), installs Control Plane SSH public key, disables password auth and root SSH login.
- **Zero** API keys, zero wallet files, zero SSH private keys, and zero TLS private keys on the image.

### Classes & API (`runner/linode_pool.py`)

1. **`LinodeClient`** (stdlib `urllib.request`, API v4):
   - `create_instance(*, region, instance_type, image_id, firewall_id, vpc_id, subnet_id, label, tags, authorized_keys) -> LinodeInstance` — attaches VPC interface only (no public IPv4!) and records `vpc_ip`.
   - `get_instance`, `list_instances_by_tags` (paginated), `delete_instance` (idempotent on `404`).
2. **`GatewayAdminClient`** (stdlib `urllib.request`, HTTPS `:8443` + `<CREDENTIAL_GATEWAY_ADMIN_TOKEN>`):
   - `put_lease(vpc_ip, *, profile, secret, stock_keys, max_requests, job_id, ttl_seconds)` → `PUT /admin/workers/{vpc_ip}` on Credential Gateway Linode.
   - `delete_lease(vpc_ip) -> int` → `DELETE /admin/workers/{vpc_ip}` (succeeds on `200`/`204`/`404`; raises on network/5xx).
3. **`EgressAdminClient`** (stdlib `urllib.request`, HTTPS `:8443` + `<EGRESS_ADMIN_TOKEN>`):
   - `put_policy(vpc_ip, *, allow_ghcr_pull, allow_tier1_packages, job_id, ttl_seconds)` → `PUT /admin/workers/{vpc_ip}` on Egress Proxy Linode.
   - `delete_policy(vpc_ip) -> int` → `DELETE /admin/workers/{vpc_ip}` (succeeds on `200`/`204`/`404`; raises on network/5xx).

### `WorkerVM` State Machine & Dual-Gateway Revoke-Before-Destroy

```mermaid
stateDiagram-v2
    [*] --> WARMING: create_instance(vpc_id, subnet_id)
    WARMING --> READY: VPC SSH ready + warm images pulled via Egress :3128 + allow_ghcr_pull=false
    WARMING --> DESTROYING: boot timeout / error
    READY --> CLAIMED_CONVERSATION: claim_for_conversation(conv_id)
    READY --> CLAIMED_JOB: claim_for_job(job_id)
    CLAIMED_CONVERSATION --> DESTROYING: idle >= idle_timeout_seconds / delete / factory change / error
    CLAIMED_JOB --> DESTROYING: job finishes / cancelled / error
    DESTROYING --> [*]: confirm DELETE on Cred GW AND Egress Proxy -> THEN delete_instance()
```

- **Mandatory dual-gateway revoke-before-destroy in `destroy(vm)`:**
  1. Call `gateway_admin.delete_lease(vm.vpc_ip)` AND `egress_admin.delete_policy(vm.vpc_ip)`, confirming `200`/`204`/`404` on **both** (retrying with backoff).
  2. **Only after both are confirmed** call `linode.delete_instance(vm.linode_id)`.
  3. If either revocation fails after retries, increment `fh_pool_revoke_before_delete_failures_total{role,gateway}`, alert loudly, and rely on that gateway's short server-computed `expires_at` TTL before retrying deletion.
- **Linode tags:** `fh-role`, `fh-owner`, `fh-state`, `fh-job-id`, `fh-expires-at`.
- **Defaults:** `warm_pool_size=3`, `max_conversation_vms=20`, `max_build_vms=4`, `idle_timeout_seconds=900`, `job_max_ttl_seconds=7200`, `boot_timeout_seconds=180`, `reaper_interval_seconds=30`.
- **Warm-image pull hook:** Uses `egress_admin.put_policy(..., allow_ghcr_pull=True, allow_tier1_packages=False)` strictly during pull, then `delete_policy(vm.vpc_ip)` in `finally` before marking `READY` (if revocation fails, VM is destroyed).

### Tests & QA Commands

```bash
uv run --project validator ruff check runner
uv run --project validator ruff format --check runner
uv run --project validator basedpyright runner
uv run --project validator pytest -q --tb=short -r fE runner/tests/test_linode_pool.py
```

Required assertions: VPC-only creation (`vm.vpc_ip`), `allow_ghcr_pull` revoked pre-`READY`, **both** `gateway_admin.delete_lease` AND `egress_admin.delete_policy` confirmed `200`/`204`/`404` strictly **before** `delete_instance()`, failure on **either** blocks deletion and increments metric, pool caps, zero reuse, idle reaper sparing active turns, and tag-scoped startup orphan reaping.

---

## 6. Milestone 4 (PR 4) — `RuntimeBackend` + `LinodeSshBackend` in `runner/`

**Goal:** Refactor `runner/` behind `RuntimeBackend` so `LocalDockerBackend` keeps 100% of existing offline tests and `test_runner_contract.py` passing, while `LinodeSshBackend` runs every interview turn, static build, and full-stack build on throwaway VPC Linodes via plain `ssh :22` with **least-privilege leasing** across the separate Credential Gateway Linode and Egress Proxy Linode.

### Exact File-by-File Changes

| File | Exact Changes |
|---|---|
| `runner/sandbox.py` | Define `RuntimeBackend` protocol (`start`, `stop`, `prepare`, `run`, `name`, `stocks`, `release_conversation`, `bind_conversation_vm`). Move existing Docker+Caddy logic into `LocalDockerBackend` (keep `Sandbox = LocalDockerBackend` alias). Implement `LinodeSshBackend` using plain `ssh :22` over VPC + stateless relays (`inference-proxy:8080` at `.2` → `https://<CREDENTIAL_GATEWAY_VPC_HOST>:8444` verifying `gateway-ca.crt`; `registry-proxy:8080` at `.3` → `http://<EGRESS_PROXY_VPC_HOST>:8080`). |
| `runner/conversations.py` | Pass `conversation_id` to `sandbox.run(...)`. Free interview turns lease **only** `GatewayAdminClient` (`TURN` profile); Egress Proxy stays unleased (`403`). On winning factory change or `forget()`, revoke-both-before-destroy. Sync `/state` back before `_keep_state(...)` and call `gateway_admin.delete_lease(vm.vpc_ip)` in `finally`. |
| `runner/builds.py` | Pass `build_id=build.id` and `fresh_vm=True`. Map `build.api_key` to `RouteProfile`; call `egress_admin.put_policy(..., allow_tier1_packages=True)` **only** when `build.app_name is not None` (`full_stack_web_app`). Stream `factory.log` live, extract `/output` with validated `tar`, and revoke-both-before-destroy VM in `finally`. |
| `runner/app.py` | Select `LocalDockerBackend` (`RUNNER_BACKEND=local`) or `LinodeSshBackend` (`RUNNER_BACKEND=linode`), wiring `GatewayAdminClient`, `EgressAdminClient`, and `LinodePool`. |
| `runner/settings.py` | Add separate Credential Gateway, Egress Proxy, and VPC fields (table below) with safe defaults. |
| `runner/__main__.py` | Validate required env vars when `RUNNER_BACKEND=linode`. |
| `runner/full_stack/services.yaml` | Add `services-linode.yaml` (`db` + `cache` only, explicit subnet pool; no Squid container). Keep `services.yaml` intact for `LocalDockerBackend`. |

### Complete `Settings` Environment Variable Table

| Env Var | Default | Required When | Purpose |
|---|---|---|---|
| `RUNNER_BACKEND` | `local` | Always (`local` \| `linode`) | Selects `LocalDockerBackend` vs `LinodeSshBackend`. |
| `RUNNER_IMAGE` | `None` | Optional | Default factory image reference. |
| `RUNNER_MINER_HOTKEY` | `None` | Optional | Default factory miner hotkey. |
| `RUNNER_DATA` | `runner/data` | Optional | Trusted-host data dir (conversations, builds, locks). |
| `RUNNER_HOST` / `RUNNER_PORT` | `127.0.0.1` / `8080` | Optional | Runner HTTP bind address/port. |
| `RUNNER_TURN_SECONDS` / `RUNNER_BUILD_SECONDS` / `RUNNER_MAX_BUILDS` | `420` / `3600` / `2` | Optional | Turn/build deadlines & concurrency limit. |
| `LINODE_API_TOKEN` | `""` | `linode` | Linode API v4 token (never sent to workers or gateways). |
| `LINODE_REGION` | `""` | `linode` | Linode region (e.g., `eu-central`, `us-east`). |
| `LINODE_WORKER_TYPE` | `g6-standard-2` | Optional | 4 GB shared Linode (~$0.036/hr). |
| `LINODE_WORKER_IMAGE_ID` | `""` | `linode` | Golden worker image ID from Milestone 0. |
| `LINODE_FIREWALL_ID` | `0` | `linode` | Cloud Firewall ID enforcing least-privilege outbound. |
| `LINODE_VPC_ID` / `LINODE_SUBNET_ID` | `0` / `0` | `linode` | Isolated per-account Linode VPC & subnet IDs. |
| `RUNNER_POOL_ROLE` | `facilitator` | Optional | Tag `fh-role=<facilitator|validator>` isolating pools. |
| `RUNNER_WARM_POOL_SIZE` | `3` | Optional | Clean pre-booted VPC VMs kept `READY`. |
| `RUNNER_MAX_CONVERSATION_VMS` / `RUNNER_MAX_BUILD_VMS` | `20` / `4` | Optional | Hard caps for conversation & job VMs. |
| `RUNNER_VM_IDLE_SECONDS` | `900` | Optional | Conversation VM idle reaper timeout (15 min). |
| `RUNNER_SSH_USER` / `RUNNER_SSH_KEY_PATH` / `RUNNER_SSH_KNOWN_HOSTS` | `fhworker` / `""` / `""` | `linode` | Plain VPC SSH user, CP private key, and host-key pinning path. |
| `CREDENTIAL_GATEWAY_VPC_HOST` | `""` | `linode` | Credential Gateway Linode VPC IP (`:8444` HTTPS). |
| `CREDENTIAL_GATEWAY_ADMIN_URL` | `""` | `linode` | Credential Gateway Admin API (`https://<cred_gw_ip>:8443`). |
| `CREDENTIAL_GATEWAY_ADMIN_TOKEN` | `""` | `linode` | Bearer token for Credential Gateway `PUT`/`DELETE /admin/workers/{vpc_ip}`. |
| `CREDENTIAL_GATEWAY_TLS_CA_PATH` | `""` | `linode` | Internal CA cert (`gateway-ca.crt`) verifying `:8443`/`:8444`. |
| `EGRESS_PROXY_VPC_HOST` | `""` | `linode` | Egress Proxy Linode VPC IP (`:8080` Tier 1, `:3128` GHCR). |
| `EGRESS_ADMIN_URL` | `""` | `linode` | Egress Proxy Admin API (`https://<egress_ip>:8443`). |
| `EGRESS_ADMIN_TOKEN` | `""` | `linode` | Bearer token for Egress Proxy `PUT`/`DELETE /admin/workers/{vpc_ip}`. |
| `RUNNER_TURN_MAX_REQUESTS` / `RUNNER_BUILD_MAX_REQUESTS` | `60` / `600` | Optional | Per-turn / per-build Credential Gateway request caps. |
| `RUNNER_LEASE_TTL_SECONDS` | `600` | Optional | Default server-computed hard lease TTL (`expires_at`). |
| `OPENROUTER_API_KEY` / `STOCK_PIXABAY_API_KEY` | `""` | `linode` / `local` | Pushed per lease to Credential Gateway in `linode` mode; never on workers or Egress Proxy. |

### Verification & Refinery Acceptance Checklist

```bash
uv run --project validator ruff check runner
uv run --project validator ruff format --check runner
uv run --project validator basedpyright runner
uv run --project validator pytest -q --tb=short -r fE runner
uv run --project facilitator pytest facilitator/app/src/facilitator/factory/tests/test_runner_contract.py -q
```

- [ ] Multi-turn interview completes on 1 VPC conversation VM (`<1 s` Turn 1 claim, `~0.5 s` container start on Turns 2..N); Credential Gateway lease revoked between turns (`403`); Egress Proxy stays `403` throughout.
- [ ] Idle conversation VM revokes on **both** gateways first, then deletes after 15 min; resuming restores `/state` onto a fresh warm VM.
- [ ] Full-stack build runs on a **fresh** VM with Postgres + Redis + Tier 1 `:8080`, emits `/output/Dockerfile`, `PUT http://<egress_ip>:8080/npm/exfil` returns `405`, revokes on both gateways, and deletes VM immediately.
- [ ] Zero real API keys or tokens appear on any worker VM **or** on the Egress Proxy Linode.

---

## 7. Milestone 5 (PR 5) — Validator `executor-bridge` + Dedicated Validator Credential Gateway (`$5/mo`) & Trusted Judge

**Goal:** Remove **all** untrusted factory pulling, unpacking, and execution — plus local `inference-proxy` and `registry-proxy` for foreign workloads — from the validator wallet host (`pylon`). Keep `factory-horde-judge` on the Trusted Linode and preserve `spec/file-protocol.md` v1 and `validator/src/validator/file_communicator.py` **untouched**.

### Exact Changes to `executor/executor.py`

1. **Refactor `ApplicationRunner.install()` (replace live `network disconnect`/`connect` hot-swap):**
   - App container stays on `--network none` **permanently**; shares `/app/.deps` with a short-lived install container.
   - On `install`: run `STOP_PROCESSES` → lease **only** `EgressAdminClient` (`allow_tier1_packages=True`; Credential Gateway stays closed `403`!) → run short-lived install container via `http://registry-proxy:8080` relay → remove container and flip `allow_tier1_packages=False` in `finally`.
2. **Add Docker-less `executor-bridge` mode (`EXECUTOR_MODE=bridge` or `executor/bridge.py`):**
   - Preserves `control/requests/`, `control/stops/`, `control/runners/`, `control/statuses/`, `control/executor/` untouched.
   - **For `kind == "factory"`:** Claims fresh VPC Linode from `fh-role=validator` pool; pulls image via Egress Proxy `:3128` then revokes `allow_ghcr_pull`; installs `VALIDATOR` lease on the **dedicated Validator Credential Gateway Linode (`$5/mo`)**; runs hardened `runc` over plain `ssh :22` (VPC); downloads `/output` with safe tar validation; confirms `DELETE /admin/workers/{vm.vpc_ip}` on **both** gateways **before** deleting the VM.
   - **For `kind == "judge"`:** Runs trusted first-party `factory-horde-judge` locally (zero foreign images; `/report/report.json` never touches untrusted hosts; calls validator's Credential Gateway `:8444` or its own local key). Routes `argv`/`install`/`view` over plain VPC SSH to a fresh throwaway worker Linode (`--network none`). Parent terminal publication requires confirmed dual-gateway revocation and VM deletion.
   - **Restart reconciliation:** Matches live VPC Linodes tagged `fh-role=validator,fh-owner=<owner>,fh-job-id=<job_id>` against `control/executor/<job_id>.json`.

### Exact Changes to `envs/deployed/docker-compose.yml` & `installer/`

- [`envs/deployed/docker-compose.yml`](../../envs/deployed/docker-compose.yml): remove local `inference-proxy`, `registry-proxy` (Squid), and `registry` network for foreign workloads; validator host accepts **zero inbound connections** from workers.
- [`installer/release.py`](../../installer/release.py): add bridge env keys (`EXECUTOR_MODE`, `EXECUTOR_BRIDGE_*`, `LINODE_*`, `CREDENTIAL_GATEWAY_*`, `EGRESS_*`) to `EXECUTOR_KEYS` and any sibling module to `ASSETS`.
- Regenerate and verify [`installer/release-manifest.json`](../../installer/release-manifest.json) and `executor/executor.sha256`:
  ```bash
  uv run --project validator python installer/release.py manifest "$PWD"
  uv run --project validator python installer/release.py manifest "$PWD" --check
  ```

### Verification Commands & Refinery Scoring Round Acceptance

```bash
uv run --project validator ruff check executor installer
uv run --project validator ruff format --check executor installer
uv run --project validator basedpyright executor installer
uv run --project validator pytest -q --tb=short -r fE executor installer
uv run --project validator python installer/release.py manifest "$PWD" --check
```

- [ ] Full Refinery round completes with **zero** foreign miner images pulled/executed on validator host.
- [ ] Validator uses its own dedicated `$5/mo` Credential Gateway Linode (separate OpenRouter key); Egress Proxy holds zero API keys.
- [ ] Judge `install` leases **only** Egress Proxy `:8080` while Credential Gateway stays `403`.
- [ ] Every worker VM revokes on **both** gateways strictly before deletion; `file_communicator.py` and `spec/file-protocol.md` v1 untouched.

---

## 8. Milestone 6 (PR 6) — Mainnet Subnet 12 Rollout, Observability & Legacy Cleanup

### Observability & Alerts (Prometheus / Grafana Alloy)

| Metric | Type | Alert Condition |
|---|---|---|
| `fh_pool_ready_vms{role}` | Gauge | `<1` for `>5 min` (warm pool starved) |
| `fh_pool_active_vms{role,state}` | Gauge | `>= 0.9 * max_cap` for `>10 min` |
| `fh_pool_claim_seconds{role,kind}` | Histogram | `p95 > 5s` (cold-boot fallback) |
| `fh_pool_orphans_reaped_total{role}` | Counter | Any increase > 0 in 15 min (crash/leak) |
| `fh_pool_revoke_before_delete_failures_total{role,gateway}` | Counter | `>0` (stale VPC IP lease risk on `credential` or `egress` — page immediately!) |
| `fh_pool_vm_delete_failures_total{role}` | Counter | `>0` (billing leak risk — page immediately!) |
| `fh_gateway_requests_total{role,profile,status}` | Counter | Spike in `429` or `5xx` |
| `fh_gateway_denied_total{role,reason}` | Counter | Unexpected `unleased_ip` / `expired` spikes |
| `fh_egress_requests_total{tier,decision,reason,cache_hit}` | Counter | Unexpected `deny` spikes or cache hit `<30%` |
| `fh_egress_active_policies` | Gauge | Stale `allow_ghcr_pull=true` lasting `>10 min` |

### Rollout & Cleanup Sequence

1. **1-week Refinery soak:** Run facilitator (`fh-role=facilitator`) and validator (`fh-role=validator`) on Linode VPC throwaway pools (1× `$5/mo` Credential Gateway acceptable on Refinery + `$5–$12/mo` Egress Proxy). Track billing vs `PLAN.md` §6.1 (`~$87–$102/mo`), claim latency, cache hit rate, zero revoke-before-delete failures, and zero delete failures.
2. **Promote Facilitator first (`deploy-facilitator-production`):** Dedicated Facilitator Credential Gateway Linode (`$5/mo`) + production Egress Proxy Linode (`$12–$24/mo`). Remember [`facilitator/bin/follow-release.sh`](../../facilitator/bin/follow-release.sh) updates the root-owned runner checkout and restarts `factory-horde-runner` only when `runner/` changed.
3. **Promote Validator (`deploy-validator-production`, mainnet subnet 12, mechanism 1):** Dedicated Validator Credential Gateway Linode (`$5/mo`, separate OpenRouter key, `fh-role=validator` Cloud Firewall and API token). Roll out via `installer/update_compose.sh` and observe 2 consecutive clean scoring rounds.
4. **Legacy cleanup (follow-up PR):** Remove legacy local-Docker foreign workload execution paths from `executor/executor.py` after 2+ stable mainnet weeks (keep `LocalDockerBackend` for `localnet/` and CI); retire Squid `registry-proxy` from `runner/full_stack/services.yaml` once unused; update `installer/README.md`, `runner/README.md`, and `facilitator/docs/factory-protocol.md`.

---

## 9. Repo-Specific Pitfalls & Invariants Checklist

- [ ] **No top-level `uv` workspace:** Run QA via `uv run --project validator ...` from repo root (`ruff check`, `ruff format --check`, `basedpyright`, `pytest -q --tb=short -r fE`).
- [ ] **Strict Python 3.14 & root config rules:** [`ruff.toml`](../../ruff.toml) enforces `target-version = "py314"`, `line-length = 120`, `DOC501`. [`pyrightconfig.json`](../../pyrightconfig.json) enforces `typeCheckingMode: "strict"`.
- [ ] **Stdlib-only in `runner/` and `executor/`:** No third-party packages in `validator/pyproject.toml`. Use `urllib.request`, `http.client`, `ssl`, `socket`, `selectors`, `subprocess` (`ssh`), `tarfile`, `hmac`, `ipaddress`.
- [ ] **`facilitator-ci.yml` triggers on `runner/**` changes:** Keep `Settings`, `Runner`, and `Sandbox` backwards-compatible with `LocalDockerBackend` so [`test_runner_contract.py`](../../facilitator/app/src/facilitator/factory/tests/test_runner_contract.py) passes.
- [ ] **`runner/conftest.py` safety:** Never remove `collect_ignore = ["data"]`.
- [ ] **`installer/release.py manifest "$PWD" --check`:** Regenerate `installer/release-manifest.json` and `executor/executor.sha256` after editing any asset in `ASSETS`.
- [ ] **Docker 28.5.1 `gateway_mode_ipv4=isolated` `.1` ICC timeout:** Every isolated bridge network created on worker VMs **must** pass explicit `--subnet` and `--gateway` (from `10.200.0.0/16`) so containers and stateless relays start at `.2+`.
- [ ] **Strict blast-radius separation:** Egress Proxy Linode holds **zero API keys**; Credential Gateway Linode has **zero disk cache** and **zero registry parsing code**.
- [ ] **Linode VPC + dual-gateway revoke-before-destroy + hard TTL:** Attach workers ONLY to the isolated per-account Linode VPC (never public IPs or legacy `192.168.128.0/17`); confirm `DELETE /admin/workers/{vpc_ip}` (`200`/`204`/`404`) on **both** Credential Gateway AND Egress Proxy strictly **before** calling `DELETE /v4/linode/instances/{id}`; enforce server-computed `expires_at` on both gateways.
- [ ] **Least-privilege leasing & strict 1-active-job-per-VM:** Free interview turns lease only Credential Gateway (`Egress` stays `403`); judge `install` leases only Egress Proxy (`Credential GW` stays `403`); never run two concurrent jobs on one worker VPC IP.
- [ ] **Instant per-turn lease revocation:** Call `DELETE /admin/workers/{vpc_ip}` on Credential Gateway in `finally` at the end of every turn.
- [ ] **Immediate GHCR pull revocation:** Flip `allow_ghcr_pull=false` (closing active relay sockets) **before** any factory container starts; if revocation fails, destroy the VM.
- [ ] **Unbuffered SSE streaming:** Forward `/v1/messages*` chunks immediately with `flush()` in `CredentialGateway`.
- [ ] **Root-owned runner checkout:** Keep runtime data, SSH keys, TLS certs, and `known_hosts` under `RUNNER_DATA`, never inside the repo checkout (`facilitator/bin/follow-release.sh` enforces ownership).
- [ ] **Safe `tar` extraction:** Reject `..`, absolute paths, symlinks, hardlinks, FIFOs, and device nodes on every download from workers.
- [ ] **Zero secrets in logs or container env:** Never print `OPENROUTER_API_KEY`, customer BYOK keys, `STOCK_*_API_KEY`, `LINODE_API_TOKEN`, `CREDENTIAL_GATEWAY_ADMIN_TOKEN`, `EGRESS_ADMIN_TOKEN`, or query strings containing `key=`.
