# Runner & Factory Isolation — Plan, Slides, Implementation Plan & Local Demos

This directory contains the finalized **Linode VPC + Source-IP Authentication Isolation Architecture** (4 distinct single-purpose Linode components: Trusted Control Plane Linodes, minimal stateless **Credential Gateway Linode** holding keys only, key-less **Egress Proxy Linode** holding PyPI/npm cache + GHCR pull, and throwaway worker Linodes), team presentation deck, PR-by-PR implementation plan, and runnable local experiments/demos for isolating untrusted FactoryHorde miner factories and evaluated app sandboxes.

## Status

**Suspended on 2026-12-22, before implementation started.** The design is final and its local prototypes pass. None of it is built into `runner/`, `executor/` or `installer/`, the Linode trial (Milestone 0) has not been run, and the live deployments are unaffected: factories still run in Docker on the validator and runner hosts.

### How to pick this up

1. Read `PLAN.md` for the design: §1–2 give the requirements and decisions, §3 the threats. `SLIDES.md` is the short version.
2. Rebase on `master` and check the plan against what changed. Its references were last checked against `5848d29` (2026-12-21); paths it names that do not exist, such as `runner/egress/` and `runner/gateway.py`, are the files it proposes to create.
3. Run the local demos below to confirm that the prototypes still pass.
4. Follow `IMPLEMENTATION_PLAN.md`. Milestone 0, a one-hour trial on real Linodes, comes first: it needs a Linode account and API token, and checks what local Docker cannot (VPC and Cloud Firewall rules, worker boot time, streaming through the gateway, GHCR pulls). Milestones 1–3 are new, separate modules and can be written alongside it.

### Known open points

- **Nothing has been tested on Linode.** The VPC, firewall and boot-time behaviour and the costs are assumptions until Milestone 0 has run. Check current Linode prices too.
- **Draft PR [#73](https://github.com/backend-developers-ltd/factory-horde/pull/73) overlaps with Milestone 5.** It changes `executor/executor.py` to build and run factory-written `Dockerfile`s on the validator host, which the plan leaves to a separate throwaway VM in Phase 4. If it is merged, the `executor-bridge` design must cover this path as well.
- **The demos are prototypes, not production code.** They simulate the VPC with Docker networks. `demos/` shows the intended behaviour of the two gateways; the modules in Milestones 1 and 2 are still to be written.

### Note for future agents: discarded ideas

The design runs plain Docker (`runc`) inside single-tenant throwaway Linodes. Kata Containers and gVisor (`runsc`) belonged to earlier ideas that were discarded. References to them were removed from this folder on 2026-12-22, but some may remain, including in the Git history of this branch. Ignore any you find and treat `PLAN.md` as authoritative. The gVisor half of the recorded `exp1` and `exp2` results was removed at the same time; the `runc` measurements are as recorded.

## Scripts

All Python scripts use the **Python 3 standard library only**, label every Docker resource they create under `fh-iso-exp=*`, and clean up unconditionally in `try/finally` blocks.

## Contents

| Path | Purpose |
|---|---|
| [`PLAN.md`](./PLAN.md) | Finalized 100%-Linode architecture (4 single-purpose Linode components inside an isolated Linode VPC `10.10.0.0/16`, `ssh :22`, separate **Credential Gateway Linode** `$5/mo` keys-only/stateless `:8444` and **Egress Proxy Linode** `$5–$12/mo` zero-keys `:8080`/`:3128`, independent `:8443` Admin APIs, source-IP auth & dual-gateway revoke-before-destroy invariants, cost & scaling, local validation, and Phases 1–4 rollout). |
| [`IMPLEMENTATION_PLAN.md`](./IMPLEMENTATION_PLAN.md) | Engineering implementation plan: Go/No-Go verdict, Milestone 0 (1-hour `~$0.10` live Linode VPC validation spike with 2× `g6-nanode-1` separate gateways + 1× worker), Milestones 1–6 (`factory-horde-egress.service`, `factory-horde-gateway.service`, dual-gateway `LinodePool`, `LinodeSshBackend`, `executor-bridge`), observability alerts, and CI/QA invariants. |
| [`SLIDES.md`](./SLIDES.md) | 8-slide Marp-compatible Markdown presentation deck covering the 4 Linode components, separate Credential Gateway and Egress Proxy flows, cost, and rollout phases (with speaker notes). |
| [`slides.html`](./slides.html) | Standalone offline single-file HTML slide deck (8 slides, 5 inline SVG communication diagrams, keyboard navigation, zero external dependencies). |
| [`experiments/common.py`](./experiments/common.py) | Shared Docker CLI helpers, unique run labels, cleanup, latency stats, JSON writer, and runtime/host detection. |
| [`experiments/exp1_runtime_matrix.py`](./experiments/exp1_runtime_matrix.py) | Cold-start benchmarks (`python:3.14-slim`, `fh-behavioral:task7`, `fh-miner-pipeline`), `docker cp` / exec streaming, Chromium `site-audit`, network hot-swap vs separate install container, and 4-way concurrent isolation. |
| [`experiments/exp2_adversarial_probes.py`](./experiments/exp2_adversarial_probes.py) | Red-team probes covering Docker sockets, privilege/namespace syscalls, kernel/module exposure, IMDS/network/DNS exfiltration, env secrets, tmpfs & PID fork-bomb bounds, and legitimate `Dockerfile` emission. |
| [`demos/keyless_gateway/demo.py`](./demos/keyless_gateway/demo.py) | Live **VPC Source-IP Credential Gateway** demo (Run `8d18bf02`, `duration=8.23s`, `--runtime runc`, `13/13` checks PASSED): stateless keyless local HTTP→HTTPS relays, worker source-IP authentication over TLS (`:8444`), per-job ACLs, `max_requests` (`429`), hard TTL expiry (`403`), upstream key injection, and immediate revocation (`DELETE /admin/workers/{vpc_ip}` → `403`). |
| [`demos/controlled_egress/demo.py`](./demos/controlled_egress/demo.py) | Live **Controlled Egress + Source-IP/Phase Gating** demo (Run `b3d61e58`, `--runtime runc`, `17/17` tests PASSED, `27` audit entries): Tier 1 Read-Only PyPI/npm Proxy (`GET`/`HEAD` only, strips `Authorization`/`Cookie`/`Proxy-Authorization`/`X-*`, caches), host-only GHCR pull gate, external Control-Plane source-IP/phase gating (`t17_source_ip_phase_gating`), and Tier 2 reference `CONNECT` proxy. |
| [`experiments/results/`](./experiments/results) | Recorded JSON outputs (`exp1_results.json` – `exp4_results.json`). |

## Prerequisites (Local Runs)

- Linux x86_64 with Docker Engine 28+ (native `runc`)
- Python 3.10+ (stdlib only; no virtualenv or pip install required)
- For the demos and `exp2_adversarial_probes.py`, only `python:3.14-slim`
- For `exp1_runtime_matrix.py`, also these images, under exactly these tags:

```bash
docker pull python:3.14-slim
docker pull ghcr.io/backend-developers-ltd/fh-miner-pipeline:sha-bff2f634231c7343a939f7ce66dbae80869b60c6
docker build -t fh-behavioral:task7 localnet/fixtures/behavioral
docker build -t factory-horde-judge:review-master judge
```

## Running Locally

From the repository root, **one script at a time**: the experiments end by removing every container labelled `fh-iso-exp`, including those of another running script.

These commands overwrite the recorded results; pass another `--output` path to keep them. In `exp1`, `isolated_gateway_peer_probe` is expected to report `ok: false` (`PLAN.md` §7.5).

```bash
# Experiment 1: Runtime validation matrix
python3 reports/runner-isolation/experiments/exp1_runtime_matrix.py \
  --iterations 5 \
  --output reports/runner-isolation/experiments/results/exp1_results.json

# Experiment 2: Adversarial probes
python3 reports/runner-isolation/experiments/exp2_adversarial_probes.py \
  --output reports/runner-isolation/experiments/results/exp2_results.json

# Demo 3: VPC Source-IP Credential Gateway (13/13 checks, default: --runtime runc)
python3 reports/runner-isolation/demos/keyless_gateway/demo.py \
  --output reports/runner-isolation/experiments/results/exp3_results.json

# Demo 4: Controlled egress + source-IP/phase gating (17/17 tests, default: --runtime runc; add --live-pypi to probe live PyPI)
python3 reports/runner-isolation/demos/controlled_egress/demo.py \
  --output reports/runner-isolation/experiments/results/exp4_results.json
```

Verify zero leftover Docker resources:

```bash
docker ps -a --filter label=fh-iso-exp
docker network ls --filter label=fh-iso-exp
```

## Viewing the Slide Deck

- Open [`slides.html`](./slides.html) directly in any browser (works fully offline; use Arrow keys / Space / `F` for fullscreen).
- Or render [`SLIDES.md`](./SLIDES.md) with Marp.
