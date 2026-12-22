---
marp: true
theme: default
paginate: true
size: 16:9
backgroundColor: #0f172a
color: #f8fafc
title: FactoryHorde Factory Isolation — 100% Linode VPC Architecture
style: |
  section {
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    padding: 40px 54px;
    background: #0f172a;
    color: #f8fafc;
  }
  h1, h2 {
    color: #f8fafc;
    letter-spacing: -0.02em;
  }
  h1 { font-size: 2.3em; margin-bottom: 0.25em; }
  h2 { font-size: 1.45em; border-bottom: 2px solid #334155; padding-bottom: 0.22em; margin-bottom: 0.55em; }
  p, li { color: #cbd5e1; font-size: 0.9em; line-height: 1.42; }
  strong { color: #f8fafc; }
  code {
    background: #1e293b;
    color: #60a5fa;
    padding: 0.08em 0.32em;
    border-radius: 4px;
    font-size: 0.88em;
  }
  pre {
    background: #0b1222;
    border: 1px solid #263349;
    border-radius: 10px;
    padding: 18px 20px;
    font-size: 0.72em;
    line-height: 1.45;
  }
  section.lead {
    display: flex;
    flex-direction: column;
    justify-content: center;
  }
  .blue { color: #60a5fa; }
  .amber { color: #fb923c; }
  .emerald { color: #34d399; }
---

<!-- _class: lead -->

# FactoryHorde Factory Isolation

### <span class="blue">Single-Tenant VPC Linodes</span> · <span class="emerald">Dedicated Credential Gateway</span> · <span class="amber">Dedicated Egress Proxy</span>

<br>

- **Trusted Linodes** (*Control Plane*) — Wallet, DB, judge, pools — zero inbound from workers.
- **Credential Gateway** (*Keys Only*) — Stateless VPC proxy (`:8444`) — holds API keys, zero disk cache.
- **Egress Proxy** (*Zero Keys*) — VPC IP-gated `:8080` PyPI/npm & `:3128` GHCR — zero API keys.
- **Throwaway Workers** (*Untrusted*) — One clean VPC VM per active chat or job.

*Architecture & Rollout Briefing · 2026-12-21*

<!--
Speaker notes:
- This 8-slide deck presents the Linode VPC architecture with two single-purpose gateway Linodes: a stateless Credential Gateway ($5/mo, keys only) and a dedicated Egress Proxy ($5–$12/mo, zero API keys).
- Workers sit in the middle of the VPC behind Cloud Firewall rules; Trusted Linodes accept zero inbound connections from workers.
-->

---

## System Map: Components & Communication

```text
          +------------ HTTPS · create / delete VPC VMs ------------+
          |                                                         v
          |                                                +------------------+
          |                                                |    Linode API    |
+-------------------+   HTTPS :8443 Admin   +--------------------------+   +------------------+
|  TRUSTED LINODES  |---------------------->|  EGRESS PROXY (0 KEYS)   |-->| GHCR (HTTPS)     |
|  • Validator/Pylon|                       |  • GHCR Pull :3128       |   +------------------+
|  • Facilitator/DB |                       |  • PyPI / npm :8080      |-->| PyPI/npm (HTTPS) |
|  • Runner CPs     |                       +--------------------------+   +------------------+
|                   |                                    ^
|                   |  SSH :22 (VPC)                     | VPC :8080 / :3128 (IP-gated)
|                   |  CP initiates         +--------------------------+   +------------------+
|                   |---------------------->| THROWAWAY WORKERS (VPC)  |-X>| Direct Internet  |
|                   |<--- X BLOCKED --------| Warm Pool -> 1 VM        |   | (BLOCKED)        |
|                   |   (zero inbound)      | 0 secrets                |   +------------------+
|  (zero inbound    |                       +--------------------------+
|   from workers)   |                                    | VPC HTTPS :8444 (IP-gated)
|                   |   HTTPS :8443 Admin                v
|                   |---------------------->+--------------------------+   +-----------------------+
+-------------------+                       | CREDENTIAL GATEWAY       |-->| OpenRouter/Anthropic  |
                                            | (KEYS ONLY · :8444)      |   | & Pixabay (HTTPS+keys)|
                                            +--------------------------+   +-----------------------+
```

- Egress Proxy holds zero API keys; Credential Gateway does zero package parsing or caching.
- Trusted Linodes accept zero inbound connections from workers.

<!--
Speaker notes:
- Separating the Egress Proxy (zero keys) and Credential Gateway (keys only, stateless) keeps each node single-purpose with a minimal attack surface.
- Throwaway workers sit strictly between the two gates inside the VPC; Cloud Firewall blocks Direct Internet and any inbound connection to Trusted Linodes.
-->

---

## Inference & Secrets Flow (VPC Source-IP Auth)

```text
                                                   +------------------------+
                                                   |     Control Plane      |
                                                   |  HTTPS :8443           |
                                                   |  PUT/DELETE            |
                                                   |  /admin/workers/{ip}   |
                                                   +-----------+------------+
                                                               |
+--- THROWAWAY WORKER (0 SECRETS, 0 TOKENS) ---+               v
| +------------+  HTTP   +------------------+  | HTTPS :8444 +--------------------+ HTTPS + real key +-------------------+
| |  Factory   |-------->|  Worker Local    |--|------------>| Credential Gateway |----------------->| OpenRouter /      |
| | Container  |         |  Relay           |  |   (VPC)     | Keys only·stateless|                  | Anthropic         |
| | (no keys)  |         |  (stateless TLS) |  |             | Lookup VPC IP      |                  | & Pixabay         |
| +------------+         +------------------+  |             | ACL + cap + TTL    |                  +-------------------+
+----------------------------------------------+             +--------------------+
                           [ X Idle / Unleased VPC IP -> 403 Forbidden ]

Lifecycle: [1. PUT /admin/workers/{ip}] -> [2. Plain SSH runs factory] -> [3. DELETE /admin/workers/{ip}] -> [4. Revoke both IPs & delete VM]
```

- Workers hold zero keys or tokens — authenticated by VPC IP.
- Per-turn lease enforces ACL, request cap, and hard TTL.
- Revoked on exit and before VM deletion — zero idle spend.

<!--
Speaker notes:
- Before running a factory turn or job, the Control Plane registers the worker's VPC IP on port :8443 with its exact ACL, request cap, and hard TTL.
- The Credential Gateway is stateless and holds only API keys; it matches the source VPC IP over :8444 and injects the real key upstream.
- Both gateway leases are revoked immediately on exit and before the VM is deleted.
-->

---

## Warm Pool: Chat vs. Build Lifecycle

```text
INTERACTIVE CHAT:
  [ Warm Pool ]  -- <1s claim -->  [ Turn 1 ]  -- same VM -->  [ Turns 2..N ]  -- 10-15m idle -->  [ Delete VM ]
   (2-5 VMs)                       IP lease,                    ~0.5s start                         revoke IPs,
                                  sync /state                 fresh container                        delete

BUILD / VALIDATOR RUN:
  [ Warm Pool ]  -- <1s claim -->  [ Fresh VM ]  -- finish -->  [ Stream /output ]  -- immediately -->  [ Delete VM ]
   (2-5 VMs)                      1 isolated job                   back to CP                           revoke IPs,
                                                                                                        delete
```

- Warm pool hides VM boot time.
- `/state` syncs back after every turn.
- VMs are never reused across customers or miners.

<!--
Speaker notes:
- Interactive chats keep one throwaway VPC VM alive for the active session, leasing and revoking the worker's VPC IP around each turn.
- Builds and validator runs always claim a fresh VM from the warm pool, revoke its IP leases on completion, and delete the VM immediately.
-->

---

## Controlled Egress & Source-IP Gating

```text
                         +----------------------------------------+
                         |   Control Plane -> Egress Admin API    |
                         |  HTTPS :8443 PUT/DELETE /workers/{ip}  |
                         +-------------------+--------------------+
                                             |
                                             v
+-[ Linode Cloud Firewall ]-+    +----------------------------------------+    +---------------+
|  +---------------------+  |    |       EGRESS PROXY LINODE (0 KEYS)     |    |               |
|  | Throwaway Worker    |==|===>|  Door 1 · :3128  GHCR Pull             |--->|     GHCR      |
|  | (VPC)               |  |    |  docker pull only, closed before run   |    |    (HTTPS)    |
|  | OUT: Egress         |  |    |                                        |    +---------------+
|  | :8080 / :3128 only  |  |    |  Door 2 · :8080  PyPI / npm            |    +---------------+
|  | (Cred GW :8444 sep) |  |    |  GET/HEAD only (PUT/POST = 405)        |--->|  PyPI / npm   |
|  +---------------------+  |    +----------------------------------------+    |    (HTTPS)    |
|            |              |                                                  +---------------+
|            +-- X BLOCKED -|---> Direct Net / DNS / Internal
+---------------------------+
```

- Cloud Firewall enforces rules outside the guest VM.
- Control Plane gates `:3128` and `:8080` by worker IP and phase.

<!--
Speaker notes:
- The dedicated Egress Proxy Linode holds zero API keys and handles only :3128 (GHCR pull) and :8080 (read-only PyPI/npm).
- Credential Gateway traffic (:8444) goes to its own separate stateless Linode.
-->

---

## Validator & Judge Communication

```text
+----- TRUSTED VALIDATOR LINODE -----+                      +------- THROWAWAY APP LINODE -------+
|                                    |                      |                                    |
|  +-----------+    protocol v1      |                      |  +------------------------------+  |
|  | Validator |-------------------->|                      |  |  App Container               |  |
|  +-----------+                     |    SSH RPC (VPC)     |  |  (--network none)            |  |
|        |                           |  (trusted initiates) |  +--------------+---------------+  |
|  +-----v------------+    local     |  run cmd / install   |                 |                  |
|  | executor-bridge  |------------->|  / fetch PNG         |          [ /app/.deps ]            |
|  |   (no Docker)    |              |=====================>|                 |                  |
|  +------------------+              |                      |  +--------------v---------------+  |
|  +--------------------------+      |                      |  | Short-Lived Install Ctr      |  |
|  |  factory-horde-judge     |      |                      |  | -> :8080 Egress Proxy        |  |
|  |  writes /report/*.json   |      |                      |  |    (VPC IP-gated)            |  |
|  +--------------------------+      |                      |  +------------------------------+  |
+------------------------------------+                      +------------------------------------+
```

- File protocol v1 stays untouched.
- Judge controller and scores stay on trusted Linode.
- Future full-stack `Dockerfile` judging uses a separate throwaway VM.

<!--
Speaker notes:
- Only the app execution sandbox runs on a throwaway VPC Linode, driven over narrow SSH RPC initiated from the Trusted Validator Linode.
- Dependency installation runs in a short-lived container sharing /app/.deps while calling :8080 on the dedicated Egress Proxy Linode; the app container stays networkless.
-->

---

## Cost & Phased Rollout

### Estimated Worker Infra (`4 GB Linode ≈ $0.036/hr + $5 Cred GW + $5–$12 Egress`)

- **Early / Refinery:** **`~$87–$102/mo`** *(100 chats + 50 builds)*
- **Moderate Mainnet:** **`~$119–$139/mo`** *(500 chats + 200 builds)*
- **High Growth:** **`~$310–$330/mo`** *(5,000 chats + 1,000 builds)*

### Rollout Phases

- **Phase 1 (Refinery):** Credential Gateway + Egress Proxy + Linode VPC + Facilitator Warm Pool
- **Phase 2 (Refinery):** Validator `executor-bridge` + Judge Split
- **Phase 3 (Mainnet):** Subnet 12 rollout + legacy executor cleanup
- **Phase 4 (Optional):** Tier 2 Custom-Domain Egress · Full-stack Judging VM · High-scale Interview Packing

<!--
Speaker notes:
- Fixed baseline covers a 3-VM warm pool (~$72–$80/mo), a dedicated Credential Gateway Linode ($5/mo per role), and a dedicated Egress Proxy Linode ($5–$12/mo).
- Each additional chat or build averages one billed Linode hour ($0.036).
- Rollout validates customer flows on Refinery first before promoting mainnet subnet 12 in Phase 3.
-->

---

## Validation & Next Steps

### Proven Locally

- **Hardened `runc` containment:** `21/21` non-kernel-disclosure probes blocked
- **Deterministic Chromium audits:** `3.335s` total, bit-identical PNGs
- **VPC source-IP credential gateway:** `13/13` checks passed *(zero keys or tokens; instant revoke + TTL)*
- **Read-only egress proxy & IP gating:** `17/17` checks passed *(GET/HEAD only, phase-gated `:3128`/`:8080`)*

### Immediate Next Steps

1. **1-hour live Linode VPC spike (`~$0.10`):** Confirm VPC + Cloud Firewall `DROP` rules, golden-image boot, HTTPS `:8444` SSE streaming, and `:3128` pull revocation.
2. **Start Phase 1 implementation:** Egress Proxy → Credential Gateway → Linode VPC Pool → `LinodeSshBackend` (`IMPLEMENTATION_PLAN.md`).

<!--
Speaker notes:
- All core components have passed local prototype verification.
- Next milestone is the 1-hour live Linode VPC spike followed immediately by Phase 1 on Refinery.
-->
