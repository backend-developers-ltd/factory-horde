# FactoryHorde Factory & Runner Isolation Plan

**Status:** Suspended on 2026-12-22 before implementation; see [`README.md`](./README.md#status). Finalized 100%-Linode VPC architecture plan + verified local prototypes, team slide deck, and PR-by-PR implementation plan (no production code modified).  
**Date:** 2026-12-21  
**Evidence directory:** [`reports/runner-isolation/`](./)

## 1. Executive Summary

FactoryHorde currently executes untrusted container images (miner factories and the applications they build) on the **same hosts and Linux kernel** as the validator wallet (`pylon`), OpenRouter/stock/BYOK credentials, customer conversations, and facilitator state. Moving to outside mainnet miners requires a hard boundary where a compromised factory or container escape gains **no credentials, no wallet access, no infrastructure reachability, and no access to other miners' or customers' runs**.

This architecture runs **100% on Linode** using **4 distinct single-purpose Linode components inside an isolated Linode VPC** (e.g., `10.10.0.0/16`) with **source-IP authentication** and a small warm pool of throwaway worker VMs:
- **Trusted Linodes (Control Plane):** Hold the validator wallet (`pylon`), thin Docker-less `executor-bridge`, trusted `factory-horde-judge`, Facilitator, Postgres DB, `RUNNER_DATA`, and independent `LinodePool` controllers. They **accept zero inbound connections from workers** (neither public nor VPC) and initiate only outbound calls (`HTTPS` to Linode API, `HTTPS :8443` Bearer Admin API to the Credential Gateway Linode, `HTTPS :8443` Bearer Admin API to the Egress Proxy Linode, and plain `SSH :22` over VPC to Throwaway Worker Linodes).
- **Credential Gateway Linode (`g6-nanode-1`, ~$5/mo per role — Keys Only, Stateless):** Minimal-surface host holding OpenRouter, Anthropic/in-memory BYOK, and Pixabay keys strictly off both Trusted Linodes and the Egress Proxy Linode. **Zero** disk cache, **zero** HTML/JSON registry rewriting, **zero** package proxy code. Worker-facing HTTPS **`:8444`** binds strictly to its VPC interface (`403` for unleased/expired IPs); Admin API **`:8443`** accepts calls only from the Trusted Linode VPC IP (`PUT`/`DELETE /admin/workers/{vpc_ip}`). Separate Credential Gateway Linodes isolate Validator vs Facilitator in production (`2 × $5 = $10/mo`; 1 shared instance acceptable on Refinery).
- **Egress Proxy Linode (`g6-nanode-1`/`g6-standard-1`, ~$5–$12/mo — Zero API Keys):** Holds **zero API keys**, zero wallet, zero DB, and zero customer data. Serves worker-facing **`:8080`** (Tier 1 Read-Only Package Registry Proxy: `GET`/`HEAD` PyPI/npm, header stripping, URL rewriting, wheel/tarball disk cache) and **`:3128`** (Host-Only GHCR Pull Proxy: `CONNECT` to `ghcr.io` & `pkg-containers.githubusercontent.com`, port `443` only, open strictly during `docker pull`), bound strictly to its VPC interface. Admin API **`:8443`** accepts calls only from the Trusted Linode VPC IP (`PUT`/`DELETE /admin/workers/{vpc_ip}`).
- **Throwaway Worker Linodes (`g6-standard-2`, 4 GB, ~$0.036/hr — inside Linode VPC):** Warm pool of 2–5 clean VMs with **zero public IPs, zero keys, and zero tokens**. Interactive interviews keep **one throwaway Linode alive per active conversation** (syncing `/state` back and revoking its Credential Gateway VPC IP lease after every turn, destroying the VM after 10–15 min idle). Paid builds, changes, validator factory runs, and judge app sandboxes each claim a **fresh throwaway Linode** and destroy it immediately upon completion (revoking VPC IP leases on **both** gateways before deleting the instance).

### Requirements Mapping

| Requirement | Concrete Control | Empirical Evidence |
|---|---|---|
| Safely run unknown/malicious miner code with nothing worth stealing | **Zero-secrets split + Linode VPC + Source-IP auth + hypervisor per tenant.** Wallet, Pylon, DB, `RUNNER_DATA`, and all real API keys stay off workers. Trusted Linodes accept zero inbound connections from workers. Real API keys live solely on the minimal stateless **Credential Gateway Linode** (`:8444` HTTPS, VPC IP lease managed via `:8443`). | [`exp3_results.json`](./experiments/results/exp3_results.json): Run `8d18bf02`, `duration=8.23s`, `--runtime runc`, **`13/13` checks PASSED**; 0 secrets in `docker inspect` or `/proc/1/environ`; unknown/unleased/revoked source IPs return `403`. |
| Run multiple factories concurrently | One throwaway Linode per active conversation, build, validator factory run, or judge app sandbox (hardware-isolated by Linode's own hypervisor inside the VPC). Warm pool of 2–5 clean 4 GB Linodes provides `<1s` claim latency; horizontal concurrency scales up to explicit caps (`MAX_CONVERSATION_VMS`, `MAX_BUILD_VMS`). | [`exp1_results.json`](./experiments/results/exp1_results.json): container start p50 `0.43s` (`runc`); 4/4 concurrent workers isolated with `0/12` cross-container TCP connections (`1.396s` wall time). |
| Factories may output `Dockerfile`s, must NOT run Docker | Hardened non-root containers (`--cap-drop ALL`, `--security-opt no-new-privileges`, `--read-only`, no Docker socket, no DinD, no `CAP_SYS_ADMIN`). Full-stack builds still receive ephemeral `db` (Postgres), `cache` (Redis), and Tier 1 read-only package egress so they can build, test, and write `/output/Dockerfile`. Future judging of foreign `Dockerfile`s runs in a **separate judge-side throwaway Linode**. | [`exp2_results.json`](./experiments/results/exp2_results.json): `21/21` non-kernel-disclosure probes (Docker sockets, `unshare`, `mount`, `mknod`, `chroot`, IMDS/network/DNS exfil, resource exhaustion) blocked while `/output/Dockerfile`, `app.py`, and `README.md` emission passed (`runc`). |
| Controlled internet access (e.g., downloading libraries) | Linode Cloud Firewall blocks all outbound (`0.0.0.0/0` & `::/0`) from throwaway workers except `:8444` to the **Credential Gateway Linode** and `:8080`/`:3128` to the **Egress Proxy Linode**. **Tier 1 Read-Only Package Registry Proxy (`:8080`):** `GET`/`HEAD` only, strips `Authorization`/`Cookie`/`Proxy-Authorization`/`X-*`, caches wheels/tarballs — closes the `npm publish` exfiltration hole. **Host-Only GHCR Pull Proxy (`:3128`):** serves `dockerd` only (never factory containers). Optional Tier 2 policy `CONNECT` proxy is deferred until a task needs custom domains. | [`exp4_results.json`](./experiments/results/exp4_results.json): Run `b3d61e58`, `--runtime runc`, **`17/17` tests PASSED**, `27` audit entries; `PUT /npm/exfil-pkg` & `POST /pypi/simple/` return `405`; DNS rebinding to `169.254.169.254` returns `403`; quota enforced (`429`); external source-IP/phase gating blocks disabled workers (`403`). |

---

## 2. Key Architecture Decisions & Trade-Offs

Six core design choices keep the architecture minimal, auditable, and entirely on Linode while preserving hard isolation boundaries and tiny blast radii across every component.

| # | Decision | Why This Design | Trade-Off Accepted | Evolution Trigger & What Changes |
|---|---|---|---|---|
| **1** | **Single-tenant throwaway Linodes + small warm pool** (per active conversation, build, validator run, and app sandbox) | One unified hardware-hypervisor isolation boundary across every workload on Linode, with native bind mounts, fast `<1s` claim latency from a 2–5 VM warm pool, and zero cross-tenant reuse. | Pay per *concurrently open conversation* (~$0.036/hr, 1-hr min) rather than per active turn; run a small (~350-line) pool/reaper daemon; bound free-interview bot floods with `MAX_CONVERSATION_VMS`. | **>20–30 concurrent idle free chats or >1,500–2,000 chats/mo** (see Section 6.2): add a denser interview `RuntimeBackend` in `runner/sandbox.py` for turn workloads while keeping Trusted Linodes, Credential Gateway, and Egress Proxy unchanged. |
| **2** | **Separate dedicated Credential Gateway Linode (`$5/mo`) & Egress Proxy Linode (`$5–$12/mo`) outside Trusted Linodes** | Separates secrets from parsing and caching completely: the Credential Gateway stays tiny, stateless, and key-only (zero disk cache, zero HTML/JSON registry parsing), while the Egress Proxy handles package rewriting, caching, and GHCR pulls with **zero API keys**. Neither touches wallet or DB hosts. | Two small Linodes to operate instead of one (separate Validator and Facilitator Credential Gateway Linodes in production: `2 × $5 = $10/mo`; 1 shared acceptable on Refinery). | **High inference or package throughput**: scale either the Credential Gateway Linode or the Egress Proxy Linode independently without touching the other. |
| **3** | **Linode VPC + Source-IP authentication (`PUT`/`DELETE /admin/workers/{vpc_ip}`) + plain `ssh :22` control** | Zero tokens, zero API keys, and zero tunnel plumbing on workers. Control Plane drives plain `ssh :22` over VPC and leases each gateway independently by worker VPC IP (**least-privilege leasing**); Linode's isolated per-account VPC prevents IP spoofing and public access. | Requires strict 1-active-job-per-VM, mandatory revoke-before-destroy on **both** gateways, and short server-side lease TTLs so reused VPC IPs never inherit stale access. | **Packing multiple concurrent jobs onto one shared worker VM**: add per-job token authentication in `runner/gateway.py` and the worker's stateless local relay. |
| **4** | **Hardened `runc` inside single-tenant throwaway Linodes + external source-IP/phase egress gating** | Native Linux compatibility for arbitrary miner OCI images, full-speed Chromium `site-audit` execution, normal memory behavior, and clean sidecar networking. Hard boundaries are enforced externally by the Linode hypervisor, Cloud Firewall, Credential Gateway, and Egress Proxy. | Inside one single-tenant VM, a kernel 0-day lets a factory become root inside *that empty disposable VM only* — it still gains zero secrets, zero other tenants, zero internal routes, and zero unapproved `:8444`/`:8080`/`:3128` access. The VM's own `uname -r` and `/proc/modules` are visible (Exp 2). | **Second in-VM kernel boundary required**: configure an alternate OCI runtime on the golden worker image (`runner/worker/`) and pass `--runtime <name>` in `LinodeSshBackend._command()`. |
| **5** | **Trusted `factory-horde-judge` on our Linodes + thin Docker-less `executor-bridge`** | Prevents Bittensor score forging by construction (`/report/report.json` and `/input/evaluation.json` never touch untrusted machines) while preserving `spec/file-protocol.md` v1 and `validator/src/validator/file_communicator.py` untouched. | Judge controller stays on our trusted host (first-party image only) with VPC SSH round-trip latency (~10–30 ms per sandbox command), and one lightweight systemd bridge service translates `control/requests/` to Control Plane calls. | **Operational cleanup (removing the extra systemd unit)**: fold `executor-bridge` into `validator/src/validator/file_communicator.py`; the trusted `factory-horde-judge` split remains permanent. |
| **6** | **External Tier 1 Read-Only Package Registry Proxy (`:8080`) + host-only GHCR pull proxy (`:3128`)** | Eliminates `npm publish`/registry exfiltration via `GET`/`HEAD` enforcement and header stripping, caches immutable packages, and keeps GHCR pulls strictly in the pre-start `dockerd` phase. | Tasks cannot reach arbitrary external HTTPS domains during builds/rounds until optional Tier 2 policy `CONNECT` is enabled. | **First task needing custom external HTTPS domains**: enable the Tier 2 policy `CONNECT` proxy in `runner/egress/` (per-job domain allowlist, port 443, non-global IP block, byte quota, audit log; prototype in [`demos/controlled_egress/demo.py`](./demos/controlled_egress/demo.py)) and add an egress allowlist field to task files. |

> **Why hardened `runc` is used inside a dedicated throwaway VM:** Miners submit OCI/Docker images (`ghcr.io/…@sha256:…`), so `docker run` (`runc`) handles unpacking, entrypoints, native Linux compatibility, and full-stack `db`/`cache` sidecars cleanly, while hardened flags (`--cap-drop ALL`, `--no-new-privileges`, `--read-only`, no Docker socket, `--memory`, `--pids-limit`) guard against ordinary bugs and abuse targeting `dockerd`, `/input:ro`, `/state`, `sshd`, or process limits. All hard security boundaries are enforced *outside* the container by the Linode hypervisor, Linode VPC + Cloud Firewall, separate Credential Gateway and Egress Proxy Linodes, and off-VM keys.
>
> **4 Mandatory Invariants for Source-IP Authentication:**
> 1. **Linode VPC private IPs only:** Workers sit inside an isolated per-account Linode VPC (e.g., `10.10.0.0/16`) with SDN anti-spoofing — **never** public IPs and **never** Linode's legacy shared Private IP (`192.168.128.0/17`). Both gateways bind their worker-facing ports strictly to their own VPC interfaces (`:8444` on Credential Gateway; `:8080` and `:3128` on Egress Proxy).
> 2. **Revoke on BOTH gateways before destroy + hard server-side TTL:** Control Plane calls `DELETE /admin/workers/{vpc_ip}` on **both** the Credential Gateway AND the Egress Proxy and confirms `200`/`204`/`404` on both **before** calling `DELETE /v4/linode/instances/{id}`, and every lease on both gateways carries a mandatory server-computed `expires_at` ceiling so a Control Plane crash can never leave an orphaned VPC IP lease active.
> 3. **Strict 1-active-job-per-VM invariant:** Never run two concurrent customers, turns, or jobs on the same worker VPC IP. Each worker IP maps to at most one active lease per gateway at any moment.
> 4. **Trusted Linodes stay unreachable from workers:** Trusted Linodes accept **zero inbound connections** from workers (no wallet, Pylon, DB, or `RUNNER_DATA` port is reachable over VPC or public internet).

---

## 3. Current State & Threat Model

### Where Untrusted Code Runs Today

- **Validator host (`envs/deployed/docker-compose.yml`, `executor/executor.py`):** Runs `pylon` (holding the validator hotkey — on mainnet subnet 12, shared with ComputeHorde), `inference-proxy` (holding `OPENROUTER_API_KEY`), `registry-proxy`, and `executor.py` (with full Docker socket access). Miner factory images and built applications run on the **same Linux kernel** via `runc`, plus `docker pull` unpacks foreign OCI layers directly on that host.
- **Runner host (`runner/sandbox.py`, `runner/builds.py`, `runner/conversations.py`):** Runs `OPENROUTER_API_KEY`, `STOCK_*_API_KEY` (Pixabay), in-memory customer BYOK keys (`sk-or-…`, `sk-ant-api03-…`), `RUNNER_DATA` (conversations, state, built projects), and foreign factory containers on the same kernel. On Refinery, the facilitator and its PostgreSQL database share the same Linode host.

### Threat Surface & Mitigations

| Threat | Current Exposure | Mitigation |
|---|---|---|
| **Kernel or `runc` container escape** | Root on validator host (hotkey + Pylon token + OpenRouter key) or runner host (all keys + customer data) | Single-tenant **throwaway Linode** per conversation, build, validator factory run, and app sandbox inside an isolated Linode VPC. Escape grants root inside an empty, keyless, firewall-jailed VM deleted after the job; external source-IP/phase gating on both gateways ensures even VM root gets zero unapproved `:8444`/`:8080`/`:3128` access. |
| **Registry-parser or disk-cache compromise stealing API keys** | Any bug in package HTML/JSON rewriting or cache handling executes next to secrets if combined on one host | **Strict blast-radius containment:** The **Egress Proxy Linode** (HTML/JSON rewriting, disk cache, GHCR `CONNECT`) holds **zero API keys**. The **Credential Gateway Linode** (OpenRouter/Anthropic/BYOK/Pixabay keys) runs **zero** registry parsing, **zero** HTML/JSON rewriting, and **zero** disk cache. |
| **Malicious OCI image layer exploit** (`docker pull` / unpacker CVE) | Runs inside trusted host's `dockerd` before any container flags apply | Trusted Linodes NEVER pull or run untrusted images. Only throwaway worker Linodes pull/unpack images (via the Egress Proxy's host-only `:3128` GHCR pull proxy), and are destroyed after use. |
| **Bittensor score forging** (app sandbox escapes into judge) | `factory-horde-judge` and app sandbox share host kernel and `executor.py` Docker daemon | Trusted `factory-horde-judge` runs on a Trusted Linode; only `ApplicationRunner` runs on a throwaway worker Linode over narrow VPC SSH RPC (`argv`, `install`, `view`). |
| **Credential theft from proxy memory** | `docker` group / host root can read `/proc/<caddy-pid>/environ` holding real OpenRouter, Pixabay, and BYOK keys | Real keys live **only** on the minimal stateless **Credential Gateway Linode** (`:8444`), separate from workers, Trusted Linodes, and the Egress Proxy. Worker local relays are stateless and hold zero keys or tokens. |
| **Idle-chat credit burn** (escaped Turn 1 factory keeps running while user reads) | Factory container ends, but an escaped process on a persistent conversation VM could survive into idle time | **Instant per-turn lease revocation:** Control Plane calls `DELETE /admin/workers/{vpc_ip}` on the Credential Gateway immediately when each turn finishes → any subsequent request from that VM returns `403`. Egress Proxy stays unleased (`403`) throughout free interviews. Hard `max_requests` (`429`) and `expires_at` (`403`) cap spend during active turns. |
| **VPC IP reuse race** (new worker VM receives a recently released VPC IP) | A recycled private IP could inherit a stale allowlist entry if revocation lagged behind VM deletion | **Revoke-before-destroy + hard TTL + isolated Linode VPC:** Control Plane confirms `DELETE /admin/workers/{vpc_ip}` (`200`/`204`/`404`) on **both** Credential Gateway and Egress Proxy **before** issuing `DELETE /v4/linode/instances/{id}`, and every lease expires automatically at server-computed `expires_at`. Workers use only the isolated per-account Linode VPC (never legacy `192.168.128.0/17`). |
| **Free-interview bot flood** (Linode VM exhaustion / billing spike) | Unauthenticated interviews (`API_THROTTLE_PROJECT_CREATE=20/hour`, `FACTORY_MAX_PENDING_TURNS=50`) | Hard global cap `MAX_CONVERSATION_VMS` (e.g., 20–50), **10–15 min idle reaper** that syncs `/state`, revokes VPC IP leases on both gateways, and deletes the Linode, plus per-IP rate limiting already in Facilitator. |
| **`npm publish` / registry exfiltration** | Current Squid `registry-proxy` uses `CONNECT` tunneling — allows **any** HTTPS method including `PUT` to `registry.npmjs.org` with a miner's own npm token | Tier 1 Read-Only Package Registry Proxy (`:8080` on Egress Proxy Linode) terminates HTTP on the VPC side, enforces `GET`/`HEAD` only (`405` on writes), strips `Authorization`/`Cookie`/`Proxy-Authorization`/`X-*`, and restricts path prefixes. |
| **External egress bypass / SSRF / metadata theft** | Even root inside a compromised worker VM could try to reach internal IPs, peers, `:8443` Admin APIs, or raw DNS/internet | **Linode Cloud Firewall** (external to the VM hypervisor!) denies all outbound except `:8444` to `<Credential Gateway VPC IP>/32` and `:8080`/`:3128` to `<Egress Proxy VPC IP>/32` — blocking Trusted Linodes, peer worker VPC IPs, both `:8443` Admin APIs, RFC1918, `169.254.169.254`, UDP/TCP `53`, ICMP, and internet. Proxies also block IP literals, traversal, and non-global resolved IPs. |
| **Cross-customer / cross-miner contamination** | Shared host disk/CPU/Docker daemon, default ~31-network limit | **Zero VM reuse across customers or miners.** Every conversation, build, validator factory, and app sandbox gets its own fresh Linode and is deleted afterward. |
| **Out-of-scope residual risk** | Customer runs generated app on their own computer | Handled by validation/judging and delivery warnings, not by factory build sandboxes. |

---

## 4. Target Architecture (4 Single-Purpose Linode Components Inside a Linode VPC)

### 4.1 System Topology

```mermaid
flowchart LR
    subgraph TRUSTED["Trusted Linodes (Control Plane — 0 Inbound from Workers)"]
        direction TB
        W["Wallet + Pylon\n(no foreign code)"]
        VAL["Validator + thin executor-bridge"]
        JDG["Trusted factory-horde-judge\n(writes /report/report.json locally)"]
        FAC["Facilitator + Postgres DB\n+ Archives (RUNNER_DATA)"]
        RCP_V["Validator Runner CP\n+ LinodePool"]
        RCP_F["Facilitator Runner CP\n+ LinodePool"]
        VAL --- W
        VAL --> RCP_V
        VAL --> JDG
        FAC --> RCP_F
    end

    subgraph CRED["Credential Gateway Linode (Keys Only, Stateless, ~$5/mo/role)"]
        direction TB
        CADM["Admin API :8443\n(CP VPC IP + Bearer only;\nunreachable from workers)"]
        CGW["HTTPS Gateway :8444\n(VPC IP lookup, OpenRouter/\nAnthropic/BYOK/Pixabay,\n0 disk cache, 0 registry code)"]
        CADM -.->|"LeaseStore (vpc_ip)"| CGW
    end

    subgraph EGR["Egress Proxy Linode (0 API Keys, ~$5-$12/mo)"]
        direction TB
        EADM["Admin API :8443\n(CP VPC IP + Bearer only;\nunreachable from workers)"]
        PKG["Tier 1: Read-Only\nRegistry Proxy :8080\n(HTTP, GET/HEAD, PyPI/npm, cache)"]
        GH["Host-Only GHCR Pull Proxy :3128\n(CONNECT, ghcr.io / pkg-containers)"]
        EADM -.->|"EgressPolicyStore (vpc_ip)"| PKG
        EADM -.->|"EgressPolicyStore (vpc_ip)"| GH
    end

    subgraph WORK["Throwaway Worker Linodes (Isolated Linode VPC 10.10.0.0/16)"]
        subgraph POOL["Warm Pool (2-5 clean 4 GB Linodes)"]
            WP["Pre-booted Docker +\ngateway-ca.crt + image cached"]
        end
        subgraph CONV["Conversation VM (1 per active chat)"]
            C1["Turn container (fresh per turn)\nhardened runc (10.200.0.0/16)"]
            R1["Stateless keyless relay\ninference-proxy:8080 (.2)"]
            C1 --> R1
        end
        subgraph JOB["Job VM (1 per build / eval / app)"]
            C2["Factory or App container\n(+ db/cache if full-stack build)"]
            R2["Stateless keyless relays\ninference-proxy / registry-proxy"]
            C2 --> R2
        end
        FW["Linode Cloud Firewall:\nIN: TCP 22 from CP VPC IP only\nOUT: TCP 8444 -> Cred GW VPC IP only\nOUT: TCP 8080, 3128 -> Egress Proxy VPC IP only\n(NO route to Trusted, peers, :8443, or internet)"]
    end

    RCP_F -->|"HTTPS :8443 Admin"| CADM
    RCP_V -->|"HTTPS :8443 Admin"| CADM
    RCP_F -->|"HTTPS :8443 Admin"| EADM
    RCP_V -->|"HTTPS :8443 Admin"| EADM
    RCP_F -->|"Plain SSH :22 (VPC)"| CONV
    RCP_F -->|"Plain SSH :22 (VPC)"| JOB
    RCP_V -->|"Plain SSH :22 (VPC)"| JOB
    JDG -->|"Plain SSH :22 RPC (VPC)"| JOB
    R1 -->|"HTTPS :8444 TLS (VPC)"| CGW
    R2 -->|"HTTPS :8444 TLS (VPC)"| CGW
    R2 -->|"HTTP :8080 (packages-only)"| PKG
    JOB -->|"dockerd pull only :3128"| GH
    POOL -.->|"claimed in <1s"| CONV
    POOL -.->|"claimed in <1s"| JOB
```

**Core invariants:**
- **Zero inbound connections from workers to Trusted Linodes:** Control Plane initiates plain `SSH :22` **into** throwaway workers over the VPC and manages leases outbound via `HTTPS :8443` on both the Credential Gateway Linode and the Egress Proxy Linode. Workers have **zero** route to Trusted Linodes, peer worker VPC IPs, or either `:8443` Admin API.
- **Least-privilege leasing per job type:** Free interview turns lease **only** the Credential Gateway (`:8444`); Egress Proxy stays `403`. Validator judge `install` containers lease **only** the Egress Proxy (`:8080`); Credential Gateway stays `403`.
- **Separate pools & Credential Gateways for Validator vs Facilitator:** Same codebase and golden worker image, independent `LinodePool` instances (`fh-role=validator` vs `fh-role=facilitator`), separate OpenRouter keys, and **separate Credential Gateway Linodes in production** (`2 × $5 = $10/mo`; 1 shared instance acceptable on Refinery).
- **Restart & Recovery Semantics:** Control Plane restarts reconcile running jobs by `job_id` on live worker Linodes; a crashed worker Linode fails only its own job with no silent replay (matching `spec/file-protocol.md`); lost conversation VMs recover `/state` from Trusted Linodes on the next turn.

### 4.2 Per-Conversation Warm-Pool Lifecycle (Why Interactive Turns Stay Fast)

```mermaid
sequenceDiagram
    participant U as Customer
    participant CP as Facilitator Runner CP (Trusted)
    participant CGW as Credential GW :8443/:8444 (Keys Only)
    participant EGR as Egress Proxy :8443/:8080/:3128 (0 Keys)
    participant Pool as Warm Pool (VPC 4 GB Linodes)
    participant VM as Conv VM (conv_id, vpc_ip)
    participant API as Linode API

    Note over Pool,EGR: Background warm loop pulls image via Egress :3128 then revokes allow_ghcr_pull pre-READY

    U->>CP: Turn 1 message
    CP->>Pool: Claim clean VM (<1s) & bind to conv_id
    Pool-->>API: Async boot replacement warm VM
    CP->>CGW: PUT /admin/workers/{vpc_ip} (TURN ACL, max_requests, runner key, TTL)
    Note over CP,EGR: Egress Proxy stays unleased (403) during interview turns
    CP->>VM: Plain SSH :22 (VPC) + run fresh Turn 1 container
    VM->>CGW: Local relay -> HTTPS :8444 (authenticated by vpc_ip)
    VM-->>CP: reply.json + /state synced back to Trusted Linode
    CP->>CGW: DELETE /admin/workers/{vpc_ip} (instant revoke -> 403)

    Note over U,VM: User spends 3 min reading question (VM holds NO keys & NO active lease!)

    U->>CP: Turn 2 message
    CP->>CGW: PUT /admin/workers/{vpc_ip} (fresh Turn 2 lease & TTL)
    CP->>VM: Plain SSH :22 (VPC) + run fresh Turn 2 container (~0.5s runc start)
    VM-->>CP: reply.json + updated /state synced back to Trusted Linode
    CP->>CGW: DELETE /admin/workers/{vpc_ip} (instant revoke -> 403)

    alt User clicks "Build"
        CP->>Pool: Claim FRESH clean VM (<1s) for paid build
        Note over CP,VM: Free interview VM never touches paid BYOK build or package egress
    end

    Note over CP,API: After 10-15 min idle (or start-over / winning factory change)
    CP->>CGW: DELETE /admin/workers/{vpc_ip} (confirm 200/204/404 FIRST!)
    CP->>EGR: DELETE /admin/workers/{vpc_ip} (confirm 200/204/404 FIRST!)
    CP->>API: DELETE Linode VM permanently (never recycled to another customer)
```

**Why this stays safe even while reusing a VM across turns of *one* conversation:**
1. Each turn runs in a **fresh container** on that VM, preserving failed-turn `/state` rollback exactly like `runner/conversations.py` today.
2. `/state` is copied back to the Trusted Linode after every completed turn, so deleting the VM on idle (or a VM crash) never loses a customer's conversation — Turn N+1 simply claims a fresh warm VM and restores `/state`.
3. Calling `DELETE /admin/workers/{vpc_ip}` on the Credential Gateway in `finally` at the end of every turn guarantees an escaped process sitting idle on the VM gets **`403`** and **cannot spend credits** between turns. The Egress Proxy stays `403` throughout.
4. Destroying the VM after idle — confirming `DELETE /admin/workers/{vpc_ip}` on **both** gateways first — and claiming a **fresh** VM when the customer clicks "Build" prevents cross-customer contamination and separates free interviews from paid builds.

### 4.3 Trusted Judge Controller vs Throwaway App Sandbox Linode

```mermaid
flowchart LR
    subgraph CTRL["Trusted Validator Host"]
        BR["Thin executor-bridge\n(spec/file-protocol.md v1)"]
        J["factory-horde-judge\n(Claude controller, /report/report.json,\n/input/evaluation.json)"]
        BR --- J
    end

    subgraph APP["Throwaway App Sandbox Linode (VPC)"]
        A["App Container\n(permanently --network none,\nPlaywright/Chromium, /app, /submission:ro)"]
        I["Short-Lived Install Container\n(same /app/.deps volume,\nno app code running)"]
        I -->|"writes wheels / node_modules"| A
    end

    subgraph EGR["Egress Proxy Linode (0 API Keys, VPC)"]
        R["Tier 1: GET/HEAD only\n:8080 PyPI + npm"]
    end

    subgraph FS["Future Only: Foreign Dockerfile Judge Linode"]
        D["Throwaway Build Linode\n(isolated BuildKit/Docker,\nbuilds /output/Dockerfile,\ndeleted immediately)"]
    end

    J -->|"Plain SSH :22 RPC (VPC): argv, install, view PNG"| A
    J -->|"trigger install (kills app procs first)"| I
    I -->|"HTTP :8080 (Cred GW stays closed 403)"| R
    J -.->|"future full-stack judging only"| D
```

**Critical invariant:** A miner's factory **never** runs Docker or touches the future `Dockerfile` judging Linode. Full-stack builds receive ephemeral `db` (Postgres) + `cache` (Redis) sidecars plus Tier 1 package egress (`:8080` on the Egress Proxy Linode) inside their isolated job network (preserving `runner/builds.py` and `runner/full_stack/services.yaml`) and simply emit `/output/Dockerfile`. `ApplicationRunner.install()` uses the **separate short-lived install container** pattern rather than live `docker network connect` hot-swapping — it guarantees zero app processes share the install network namespace and pairs cleanly with external source-IP gating of `:8080` while the Credential Gateway stays closed (`403`).

---

## 5. Controlled Egress & Linode VPC Firewall

Because the Linode Cloud Firewall enforces rules **outside the guest VM**, even root inside a compromised throwaway worker cannot bypass it, reach Trusted Linodes, probe peer worker VPC IPs, call either `:8443` Admin API, send raw UDP DNS queries, or reach the public internet.

### Linode Cloud Firewall Policy (Attached to Every Worker Linode)

| Direction | Rule | Purpose |
|---|---|---|
| Inbound | `ACCEPT TCP 22` from `<Control Plane VPC IP>/32` only | Control-plane-initiated plain SSH over VPC |
| Inbound | `DROP` all other IPv4 & IPv6 | No direct internet or peer worker access |
| Outbound | `ACCEPT TCP 8444` to `<Credential Gateway VPC IP>/32` only | HTTPS Credential Gateway (`LeaseStore`, keys only, stateless) |
| Outbound | `ACCEPT TCP 8080, 3128` to `<Egress Proxy VPC IP>/32` only | Tier 1 Read-Only PyPI/npm (`:8080`) & host-only GHCR pull (`:3128`), zero API keys |
| Outbound | `DROP` all other IPv4 & IPv6 (incl. Trusted Linodes, peer worker VPC IPs, both `:8443` Admin APIs, RFC1918, `169.254.169.254`, UDP/TCP `53`, ICMP, direct internet) | Eliminates lateral movement, SSRF, metadata theft, raw DNS exfil, and direct internet egress |

> **Independent Source-IP & Phase Gating (even VM root cannot bypass):** Each gateway maintains its own minimal policy store keyed by worker `vpc_ip`, controlled strictly via its own `HTTPS :8443` Admin API (Bearer token + Trusted Linode VPC IP only):
> - **Credential Gateway (`LeaseStore`):** `InferenceLease` (`enabled`, `profile`, `secret`, `stock_keys`, `max_requests`, hard server-computed `expires_at`) is installed **only** for an active turn, build, or validator factory run; `DELETE /admin/workers/{vpc_ip}` immediately clears access (`403`).
> - **Egress Proxy (`EgressPolicyStore`):** `allow_ghcr_pull=true` **only** while `docker pull` runs (flipped `false`, closing active sockets, **before** any factory starts). `allow_tier1_packages=true` **only** while a worker runs a `packages-only` build or active judge `install` step (`403` otherwise). Hard server-computed `expires_at` expires every lease automatically.
> - Inside the worker VM, `dockerd` uses `HTTP_PROXY`/`HTTPS_PROXY` in `/etc/systemd/system/docker.service.d/proxy.conf` pointing to `http://<Egress Proxy VPC IP>:3128`, and factory containers run on `--internal` `gateway_mode_ipv4=isolated` bridges with stateless keyless relays (`inference-proxy:8080` at `.2` → `https://<Credential Gateway VPC IP>:8444` verifying `/etc/factory-horde/gateway-ca.crt`; `registry-proxy:8080` at `.3` → `http://<Egress Proxy VPC IP>:8080`).

### Per-Job Least-Privilege Leasing Profiles

| Job Type | Egress Proxy (`:8080`) | Tier 2 Policy `CONNECT` (Deferred) | Credential Gateway (`:8444` IP lease) |
|---|---|---|---|
| Interview turn (same VM across turns) | **Closed (`403`)** | Disabled | `/v1/messages*` only (`DELETE`d after each turn!) |
| Static website build (Facilitator, fresh VM) | **Closed (`403`)** (unless task opts in) | Disabled | `/v1/messages*`, optional `/v1/images` (BYOK OpenRouter only), `/stock/*` |
| Full-stack app build (Facilitator, fresh VM) | Enabled (`GET`/`HEAD` PyPI & npm) | Disabled | `/v1/messages*`, optional `/v1/images`, `/stock/*` |
| Validator factory round (fresh VM) | Opt-in per task file (`403` by default) | Opt-in later if needed | `/v1/messages*` only |
| Validator judge app sandbox (fresh VM) | Used **only** by short-lived install container | Disabled | **Closed (`403`)** |
| Judge controller (Trusted Linode) | **Closed (`403`)** | Disabled | `/v1/messages*` (via validator's `:8444` or local key) |

### Tier 1 Read-Only Package Registry Proxy (`:8080` on Egress Proxy Linode, HTTP over VPC)
- Enabled strictly when `allow_tier1_packages=true` for the worker's VPC source IP (`403` otherwise):
  - `PIP_INDEX_URL=http://registry-proxy:8080/pypi/simple/` (rewriting wheel downloads through `/pypi/packages/*`)
  - `npm_config_registry=http://registry-proxy:8080/npm/`
- Initiates HTTPS upstream to `pypi.org`, `files.pythonhosted.org`, and `registry.npmjs.org`.
- **Enforces `GET` and `HEAD` only** → returns `405 Method Not Allowed` for `PUT`, `POST`, `DELETE`, `PATCH` (closes the `npm publish` exfiltration hole!).
- **Strips sensitive headers:** `Authorization`, `Cookie`, `Proxy-Authorization`, and all `X-*` headers before forwarding upstream.
- **Rejects path traversal** (`..`, `%2e%2e`, backslashes, null bytes) with `400` and unlisted prefixes with `403`.
- **Caches immutable wheels/tarballs** on the Egress Proxy Linode, cutting bandwidth and speeding up concurrent builds.
- Emits structured JSON audit logs (`timestamp`, `job_id`, `worker_ip`, `tier`, `method`, `target`, `decision`, `reason`, `status`, `bytes`, `cache_hit`).

### Host-Only GHCR Pull Proxy (`:3128` on Egress Proxy Linode, `CONNECT` over VPC)
- Enabled strictly when `allow_ghcr_pull=true` during `docker pull` (`403` otherwise); flipping `false` or calling `DELETE /admin/workers/{vpc_ip}` immediately closes active relay sockets.
- Allows `CONNECT` port `443` only against `ghcr.io` and `pkg-containers.githubusercontent.com` (configurable if Milestone 0 discovers an extra CDN redirect). Rejects IP literals and non-global resolved IPs.

### Tier 2 Policy-Enforced Forward `CONNECT` Proxy (Deferred Until Needed)
- Keep disabled until a task genuinely needs domains beyond PyPI/npm.
- Proven design in [`demos/controlled_egress/demo.py`](./demos/controlled_egress/demo.py): exact per-job domain allowlist, port `443` only, rejects IP literals, resolves DNS and verifies `ipaddress.ip_address(ip).is_global` (blocking private/loopback/link-local/IMDS against DNS rebinding), enforces per-job byte quota (`429`), and emits JSON audit logs.

---

## 6. Cost & Scaling

### 6.1 Linode Cost Estimates (4 GB Shared Linode ≈ $0.036/hr, 1-hr min, $24/mo cap)

Linode VPC has no extra monthly fee. Add minimal stateless **Credential Gateway Linodes** (`g6-nanode-1`, `$5/mo` per role) and a dedicated key-less **Egress Proxy Linode** (`$5–$12/mo` Refinery, `$12–$24/mo` mainnet with package cache):

| Monthly Volume Scenario | Warm Pool (3 idle 4 GB VMs) | Marginal Conversations + Builds (1 hr avg) | Credential Gateway Linode(s) | Egress Proxy Linode | Total Est. Worker Infra |
|---|---|---|---|---|---|
| **Early / Refinery** (100 chats + 50 builds) | ~$72–$80/mo | ~$5.40/mo (150 × $0.036) | `$5/mo` *(1× `$5` shared OK)* | `$5–$12/mo` | **~$87–$102/mo** |
| **Moderate Mainnet** (500 chats + 200 builds) | ~$72–$80/mo | ~$25.20/mo (700 × $0.036) | `$10/mo` *(2× `$5` Cred GWs)* | `$12–$24/mo` | **~$119–$139/mo** |
| **High Growth** (5,000 chats + 1,000 builds) | ~$72–$80/mo | ~$216/mo (6,000 × $0.036) | `$10/mo` *(2× `$5` Cred GWs)* | `$12–$24/mo` | **~$310–$330/mo** |

*(Conversations kept open >1 hour add ~$0.036 per extra hour; the 10–15 min idle reaper keeps almost all chats within 1 billed hour.)*

### 6.2 Scaling Headroom

The single-tenant warm-pool model stays inexpensive up to roughly **1,500–2,000 monthly chats** or **20–30 concurrent idle chats**, while keeping operational overhead minimal (~350-line pool/reaper + plain SSH over VPC). Because Credential Gateway and Egress Proxy are already separate single-purpose Linodes, either can be resized independently for high inference or package throughput. Above the idle-chat threshold, packing idle interview containers onto denser dedicated worker hosts swaps only the interview `RuntimeBackend` while leaving Trusted Linodes, Credential Gateways, and the Egress Proxy untouched (adding per-job token auth if multiple concurrent jobs share a single worker IP).

---

## 7. Local Prototype Validation

> **Environment note:** Local tests ran on Ubuntu 26.04.1 LTS, kernel `7.0.0-48-generic`, x86_64, 8 vCPUs, 30.1 GiB RAM, Docker `28.5.1` (`overlay2`, cgroup v2, systemd), `runc 1.3.0`, sysctl `net.bridge.bridge-nf-call-iptables=1`. Results directly informed **Decisions #4 and #6** in Section 2.

### 7.1 Experiment 1 — Runtime Validation & Compatibility ([`exp1_results.json`](./experiments/results/exp1_results.json))

**Cold-start latency under hardened `runc` (5 iterations, wall-clock seconds):**

| Workload | `runc` p50 / p95 / max | Exit Status |
|---|---|---|
| `python:3.14-slim` (`print("ok")`) | `0.4258` / `0.4794` / `0.4832` | 5/5 `0` |
| `fh-behavioral:task7` (full `runner/sandbox.py` flags, emits `index.html`) | `0.5318` / `0.5462` / `0.5497` | 5/5 `0`, valid HTML |
| `fh-miner-pipeline` executable probe | `0.4286` / `0.4536` / `0.4552` | 5/5 `0` |

**Operations, Chromium `site-audit`, networking, and concurrency (`runc`):**

| Check | Result | How It Shapes This Plan |
|---|---|---|
| `docker cp` probe (`Sandbox._has_file` pattern) | PASS (`0.025s`, 22,016 B tar) | Drop-in compatible |
| Exec API `/v1.45/exec` 64 KiB binary round-trip | PASS (`0.067s`, SHA-256 match) | Drop-in compatible |
| Chromium `site-audit` (unmodified `ApplicationRunner.create()` flags) | **PASS** (`3.335s` total: `0.331s` setup + `3.004s` audit) | Native Linux speed and compatibility inside throwaway VMs |
| Output artifact determinism (`audit.json` + 3 PNGs) | PASS (verified SHA-256 digests below) | Repeatable `visual-v1` scoring verified |
| Dynamic `network disconnect none` → `connect <net>` hot-swap | PASS (`PEER_OK_42`) | Prefer separate short-lived install container for strict namespace separation |
| Separate short-lived install container sharing `/app/.deps` | PASS (`0.5465s`, app always `none`) | Adopted unconditionally in `ApplicationRunner.install()` |
| 4-way concurrent multi-factory isolation | 4/4 OK, `0/12` cross-connects, `1.396s` wall (vs `0.624s` single) | Strong container-level isolation even within one VM |

Artifact SHA-256 digests verified for Chromium `site-audit` outputs:
- `audit.json` (1,473 B): `6b3cadeb3905a08db7107b7140e1f6701c470f70a2d66c574a8c738cb7b6a890`
- `desktop-top.png` & `desktop-second.png` (10,148 B): `46fa2f5395d2debb290aa119d7b1585bc2a1e50b1950ee4422c2a7189a945ce0`
- `mobile-top.png` (7,848 B): `48ae7196d8930451994fbe4f8592801093219d458bddacbbb042018643b30134`

### 7.2 Experiment 2 — Adversarial Red-Team Probes ([`exp2_results.json`](./experiments/results/exp2_results.json))

- **Hardened `runc`:** **`21 BLOCKED`**, `2 EXPOSED` (disposable VM's own kernel metadata), **`2 ALLOWED`** (legitimate build output emission)

| Attack / Probe | Hardened `runc` |
|---|---|
| Docker sockets (`/var/run/docker.sock`, `/run/docker.sock`, TCP `2375`) | BLOCKED |
| `unshare(CLONE_NEWUSER)`, `mount()`, `mknod()`, `chroot()`, `CapEff=0`, `NoNewPrivs=1`, `Seccomp=2` | BLOCKED |
| `uname -r` kernel release disclosure | EXPOSED (`7.0.0-48-generic`, disposable VM's own kernel) |
| `/proc/modules` kernel module disclosure | EXPOSED (5,149 B: `br_netfilter`, etc., disposable VM's own kernel) |
| `/sys/kernel/security`, `/etc/shadow`, writes to `/` and `/input` | BLOCKED |
| TCP `169.254.169.254:80`, `172.17.0.1:8080`, `1.1.1.1:443`, `8.8.8.8:53`, raw UDP DNS exfil | BLOCKED |
| Environment secret scan (`sk-or-`, `sk-ant-`, `STOCK_`, `OPENROUTER`) | BLOCKED (0 hits) |
| 80 MiB write into 64 MiB `/tmp` tmpfs | BLOCKED (`ENOSPC` at 64 MiB) |
| Fork-bomb probe (`--pids-limit 64`, attempt 100 children) | BLOCKED (`EAGAIN` at **63** spawned) |
| Legitimate full-stack emission (`/output/Dockerfile`, `app.py`, `README.md`) | ALLOWED (verified by host) |

> **Result interpretation:** Every non-kernel-disclosure probe (`21/21`) was blocked by hardened `runc`, while legitimate `Dockerfile`, `app.py`, and `README.md` emission passed. The two exposed items (`uname -r` and `/proc/modules`) reflect only the disposable VM's own kernel metadata inside the VM, which is harmless in a single-tenant throwaway Linode with zero secrets and default-deny external egress.

### 7.3 Experiment 3 — Live VPC Source-IP Credential Gateway Demo ([`exp3_results.json`](./experiments/results/exp3_results.json))

Run **`8d18bf02`** (`duration=8.23s`, `--runtime runc`): **`13/13` checks PASSED**.
- **Zero-secrets & stateless relay audit:** 0 leaked secrets and 0 tokens in `docker inspect` (`Env`, `Cmd`, `Entrypoint`) and `/proc/1/environ` across all factory containers and stateless local HTTP→HTTPS relays.
- **Source-IP authentication & TLS:** Credential Gateway authenticates strictly by worker source IP (`client_address[0]`), terminates HTTPS over the simulated VPC link, and rejects unknown or unleased source IPs with `403`.
- **Network isolation:** Worker-to-worker isolation, worker cannot reach Trusted Control Plane or `:8443` Admin API directly, and factory cannot bypass the local relay.
- **Per-job ACL & key injection:** `TURN` lease allows `/v1/messages*` only (runner key injected, `x-api-key` and `oauth-*` beta headers stripped), denies `/v1/images` and `/stock/pixabay/api/` (`404`), and enforces `max_requests` (`429`). `BUILD_OPENROUTER` BYOK lease injects Customer B's key and overrides Pixabay `key=`.
- **Instant revocation, TTL & isolation:** `DELETE /admin/workers/{vpc_ip}` immediately causes `403` on subsequent requests from that worker IP while leaving other leased workers unaffected; expired hard TTL returns `403`.

### 7.4 Experiment 4 — Live Controlled Egress + Source-IP/Phase Gating Demo ([`exp4_results.json`](./experiments/results/exp4_results.json))

Run **`b3d61e58`** (`--runtime runc`): **`17/17` tests PASSED**, **`27` audit entries** recorded.
- **Tier 1 (`ReadOnlyRegistryProxy` :8080):** `GET /pypi/simple/flask/` → `200` (`MISS`, stripped `authorization`, `cookie`, `proxy-authorization`, `x-custom-exfil`); repeat `GET` → `200` (`HIT`); `GET /npm/lodash` & wheel → `200`; `PUT /npm/exfil-pkg` → **`405`**; `POST /pypi/simple/` → **`405`**; `../` and `%2e%2e` traversal → **`400`**; `/__stats` → **`403`**.
- **Tier 2 (`PolicyConnectProxy` reference for later):** `evil.attacker.test:443`, `169.254.169.254:443`, `127.0.0.1:443`, `[::1]:443`, `allowed.registry.test:80` → all **`403`**; DNS-rebinding (`rebind.attacker.test:443` → `169.254.169.254`) → **`403` (`non_global_ip_blocked`, `link_local_or_imds`)**.
- **Per-job quota & upstream proof:** 1st 40 KiB transfer → `200`; 2nd truncated at `<= 65536` B (`quota_exceeded`); 3rd `CONNECT` → **`429`**. Direct bypass probes fail with `ENETUNREACH`; upstream `/__stats` confirms `0` forbidden requests, `0` sensitive headers, `0` evil connections, and `0` port-80 connections.
- **External source-IP/phase gating (`t17_source_ip_phase_gating`):** Control-Plane-only Admin API toggles `allow_tier1_packages` and `allow_ghcr_pull` per worker IP; disabled workers receive `403` immediately even from inside the worker network.

### 7.5 Docker 28.5.1 Networking Note

- **Docker `gateway_mode_ipv4=isolated` `.1` ICC timeout (`bridge-nf-call-iptables=1`):** Omitting explicit `--subnet`/`--gateway` causes Docker `28.5.1` to assign `.1` to the first container on an isolated bridge network, and TCP connections to `.1` time out under `bridge-nf-call-iptables=1`. **Fix:** Specify explicit `--subnet`/`--gateway` from a dedicated `/16` pool (e.g., `10.200.X.0/24`, gateway `.1`) so sidecar relays (`inference-proxy:8080` at `.2`, `registry-proxy:8080` at `.3`) and workload containers always receive `.2+`.

---

## 8. Concrete Codebase Migration Plan (Phases 1–4)

Implementation can begin immediately — see [`IMPLEMENTATION_PLAN.md`](./IMPLEMENTATION_PLAN.md) for the exact PR-by-PR engineering plan starting with a 1-hour (~$0.10) live Linode VPC validation spike.

### Phase 1 — Separate Credential Gateway & Egress Proxy Linodes + Linode VPC + Facilitator Warm Pool (Refinery First)
- **Infra:** Create an isolated Linode VPC (e.g., `10.10.0.0/16`) and the Cloud Firewall policy from Section 5. Provision two separate single-purpose Linodes bound strictly to their VPC interfaces:
  - **Credential Gateway Linode** (`g6-nanode-1`, `$5/mo`, `factory-horde-gateway.service`): keys only, stateless, zero disk cache, running `:8443` Admin API + `:8444` HTTPS Gateway.
  - **Egress Proxy Linode** (`g6-nanode-1`/`g6-standard-1`, `$5–$12/mo`, `factory-horde-egress.service`): zero API keys, running `:8443` Admin API + `:8080` Tier 1 Read-Only Package Registry Proxy (disk cache) + `:3128` host-only GHCR pull proxy.
  - Build the golden worker image (Ubuntu + Docker 28+ + `dockerd` `:3128` proxy config + baked `/etc/factory-horde/gateway-ca.crt`).
- **Files touched:**
  - `runner/egress/` (new): `EgressPolicyStore` keyed by `vpc_ip` (`allow_ghcr_pull`, `allow_tier1_packages`, `job_id`, server-computed `expires_at` — **zero API keys**), Tier 1 `:8080` (`GET`/`HEAD` only, header stripping, disk LRU cache, JSON audit logs), host-only GHCR `:3128`, `:8443` HTTPS Bearer Admin API (`PUT`/`DELETE /admin/workers/{vpc_ip}`), and `factory-horde-egress.service`.
  - `runner/gateway.py` (new): Standalone `LeaseStore` (`InferenceLease` keyed by `vpc_ip`), HTTPS `:8444` listener + `:8443` Admin API on the Credential Gateway Linode, zero disk cache, zero registry code, mirroring existing `Caddyfile` / `openrouter.Caddyfile` / `api-key.Caddyfile` / `stocks/pixabay.Caddyfile` rules, enforcing `max_requests` (`429`) and hard `expires_at` (`403`), unbuffered SSE streaming, and `factory-horde-gateway.service`.
  - `runner/linode_pool.py` (new): ~350-line stdlib pool manager attaching workers to `LINODE_VPC_ID`/`LINODE_SUBNET_ID` + `LINODE_FIREWALL_ID`, tracking `vm.vpc_ip`, holding both `EgressAdminClient` and `GatewayAdminClient`, toggling `allow_ghcr_pull` strictly during image pull, enforcing **revoke-before-destroy** (`DELETE /admin/workers/{vpc_ip}` confirmed on **both** gateways before `DELETE /v4/linode/instances/{id}`), and running the idle/orphan reaper.
  - `runner/sandbox.py` (`RuntimeBackend`, `LocalDockerBackend`, `LinodeSshBackend`): execute hardened `runc` over plain `ssh :22` (VPC); run stateless keyless HTTP→HTTPS relay (`inference-proxy:8080` at `.2` forwarding to `https://<CREDENTIAL_GATEWAY_VPC_HOST>:8444` verifying `/etc/factory-horde/gateway-ca.crt`) and `registry-proxy:8080` relay at `.3` for `packages-only` builds; enforce least-privilege leasing per job type.
  - `runner/app.py`, `runner/settings.py`, `runner/builds.py`, `runner/conversations.py`: keep `RUNNER_DATA`, conversation state, build status, and `artifact.zip` strictly on Trusted Linodes; bind a warm VPC Linode to `conversation_id` across turns, sync `/state` after every turn, call `DELETE /admin/workers/{vm.vpc_ip}` on the Credential Gateway after every turn (Egress Proxy stays `403`), claim a **fresh** VM on paid build start, and revoke-on-both-before-destroy idle/finished VMs.
  - `facilitator/docs/factory-protocol.md`: document the Linode VPC worker pool, separate Credential Gateway and Egress Proxy Linodes, and optional `FACTORY_RUNNER_TOKEN`.
- **Done when:** On Refinery, an interactive multi-turn interview completes on a single conversation VM (`<1s` Turn 1 claim, `~0.5s` Turns 2..N, Credential Gateway lease revoked between turns returning `403`, Egress Proxy always `403`, VM deleted after 15 min idle with revoke confirmed on both gateways first), a static build and a full-stack build (emitting `/output/Dockerfile`, using Postgres + Redis + Tier 1 `:8080`) each run on a **fresh** throwaway VM deleted afterward, `PUT /npm/…` returns `405`, and zero real keys exist on any worker or Egress Proxy Linode.

### Phase 2 — Validator `executor-bridge` + Dedicated Validator Credential Gateway (`$5/mo`) & Pool
- **Infra:** Provision a dedicated Validator **Credential Gateway Linode** (`$5/mo`, separate OpenRouter key) and VPC pool tags `fh-role=validator` (reusing the key-less Egress Proxy Linode or deploying a dedicated one for mainnet).
- **Files touched:**
  - `executor/executor.py`: add thin, Docker-less `executor-bridge` mode keeping **`spec/file-protocol.md` v1 untouched** on the validator host (`control/requests/`, `control/stops/`, `control/statuses/`, `control/runners/`), driving `PUT`/`DELETE /admin/workers/{vm.vpc_ip}` on both gateways and plain `ssh :22` over VPC to validator workers.
  - **Fix `ApplicationRunner.install()`:** replace `docker network disconnect none` / `connect registry_network` hot-swapping with the **separate short-lived install container** mounting `/app/.deps` (verified in Experiment 1).
  - **Keep `factory-horde-judge` on the Trusted Linode:** only `ApplicationRunner` runs on a throwaway worker Linode; `report.json` and `evaluation.json` never touch untrusted machines.
  - `envs/deployed/docker-compose.yml`: remove local `inference-proxy` and `registry-proxy` for foreign workloads; validator host accepts **zero inbound connections** from workers (`factory-horde-judge` calls the validator's Credential Gateway `:8444` or its own local key).
  - `validator/src/validator/file_communicator.py`, `validator/src/validator/coordinator.py`, `validator/src/validator/tasks.py`: **no protocol change required** in Phase 2.
  - `installer/release.py`, `installer/release-manifest.json`, `installer/README.md`: ship bridge config and regenerate manifest checksums.
- **Done when:** A full Refinery scoring round completes with **zero** foreign container images pulled or executed on the validator host, every miner factory and app sandbox ran on its own fresh throwaway VPC Linode deleted (revoke-both-first) post-job, and weights match expected scores.

### Phase 3 — Mainnet Rollout & Cleanup
- Promote Phase 1 → Phase 2 to mainnet subnet 12 (`deploy-facilitator-production`, `deploy-validator-production`) after at least one clean week on Refinery, with **separate** Facilitator and Validator Credential Gateway Linodes (`2 × $5 = $10/mo`) and a dedicated key-less Egress Proxy Linode (`$12–$24/mo`).
- Monitor Linode pool latency, VM leak count (orphan reaper alerts), revoke-before-delete failures on both gateways, denied gateway requests by reason, idle-chat VM counts vs `MAX_CONVERSATION_VMS`, and Tier 1 cache hit rate / audit logs.
- Remove legacy local-Docker workload execution paths from `executor/executor.py` once `executor-bridge` is stable on mainnet (keep `LocalDockerBackend` for `localnet/`).
- Update `installer/README.md`, `runner/README.md`, and `facilitator/docs/factory-protocol.md`.

### Phase 4 — Optional Future Extensions (Only When Needed)
- **Tier 2 Custom-Domain `CONNECT` Proxy:** Enable per-task custom domain allowlists using the tested design from [`demos/controlled_egress/demo.py`](./demos/controlled_egress/demo.py).
- **Foreign `Dockerfile` judging VM:** Add a separate judge-side throwaway Linode (running isolated BuildKit/Docker, destroyed immediately after scoring) — never accessible to miner factories.
- **High-scale interview packing (only if needed):** Trigger above ~20–30 concurrent idle free chats or >1,500–2,000 chats/month; introduce a denser interview `RuntimeBackend` behind the same Trusted Linodes, Credential Gateways, and Egress Proxy (adding per-job token auth if multiple concurrent jobs share a worker IP).

---

## 9. Readiness & Next Steps

- **Team presentation:** Share [`SLIDES.md`](./SLIDES.md) (Marp) or open [`slides.html`](./slides.html) directly in any browser (zero external dependencies).
- **Can we start implementation immediately?** **Yes.** Begin with the **1-hour (~$0.10) live Linode VPC validation spike** (Milestone 0 in [`IMPLEMENTATION_PLAN.md`](./IMPLEMENTATION_PLAN.md)) using 2× `g6-nanode-1` (`$0.0075/hr` each) for the separate Credential Gateway and Egress Proxy plus 1× `g6-standard-2` worker to verify Linode VPC + Cloud Firewall isolation (only `:8444` to Credential Gateway VPC IP, only `:8080`/`:3128` to Egress Proxy VPC IP; both `:8443` Admin APIs, Trusted Linodes, peer workers, and internet all `DROP`), golden-image boot latency, HTTPS `:8444` unbuffered SSE streaming + instant `403` after `DELETE /admin/workers/{vpc_ip}`, and `:3128` GHCR pull revocation — while PRs 1–3 (`runner/egress/`, `runner/gateway.py`, `runner/linode_pool.py`) can be written and unit-tested offline in parallel.
