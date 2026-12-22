"""Shared standard-library helpers for FactoryHorde runner isolation benchmarks."""

from __future__ import annotations

import json
import math
import os
import platform
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

EXP_LABEL_KEY = "fh-iso-exp"
EXP_LABEL_VAL = "bench"
EXP_LABEL = f"{EXP_LABEL_KEY}={EXP_LABEL_VAL}"
RUN_LABEL_KEY = "fh-iso-run"
ISOLATED_GATEWAY = "com.docker.network.bridge.gateway_mode_ipv4=isolated"


def new_run_id(prefix: str = "exp") -> str:
    """Return a short unique run identifier for Docker labeling and names."""
    return f"{prefix}-{int(time.time())}-{secrets.token_hex(4)}"


def run_labels(run_id: str) -> list[str]:
    """Return Docker label arguments applied to every created resource."""
    return ["--label", EXP_LABEL, "--label", f"{RUN_LABEL_KEY}={run_id}"]


def runtime_args(runtime: str) -> list[str]:
    """Return Docker CLI flags selecting the OCI runtime."""
    if runtime == "runc":
        return ["--runtime", "runc"]
    return ["--runtime", runtime]


def run_docker(
    *args: str,
    timeout: float = 120.0,
    check: bool = False,
    input_bytes: bytes | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess[Any]:
    """Execute one Docker CLI invocation with bounded timeout."""
    cmd = ["docker", *args]
    if input_bytes is not None or not text:
        proc = subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    else:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    if check and proc.returncode != 0:
        err = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode("utf-8", "replace")
        out = proc.stdout if isinstance(proc.stdout, str) else proc.stdout.decode("utf-8", "replace")
        raise RuntimeError(f"docker {' '.join(args[:4])} failed (rc={proc.returncode}): {(err or out).strip()[:600]}")
    return proc


def create_isolated_network(name: str, run_id: str, internal: bool = True, isolated_gateway: bool = True) -> str:
    """Create a labeled Docker bridge network matching runner/sandbox.py."""
    cmd = ["network", "create"]
    if internal:
        cmd.append("--internal")
    if isolated_gateway:
        cmd.extend(["--opt", ISOLATED_GATEWAY])
    cmd.extend(run_labels(run_id))
    cmd.append(name)
    res = run_docker(*cmd, timeout=30.0)
    if res.returncode != 0:
        raise RuntimeError(f"network create {name} failed: {res.stderr.strip()[:400]}")
    return name


def remove_network(name: str) -> None:
    """Best-effort removal of a Docker network, retrying briefly for detach races."""
    for _ in range(10):
        res = run_docker("network", "rm", name, timeout=20.0)
        if res.returncode == 0 or "not found" in res.stderr.lower():
            return
        time.sleep(0.3)


def remove_container(name: str) -> None:
    """Best-effort forced removal of a Docker container."""
    run_docker("rm", "--force", name, timeout=30.0)


def cleanup_by_label(label_filter: str = EXP_LABEL) -> dict[str, list[str]]:
    """Remove all containers and networks matching the given Docker label filter."""
    removed_containers: list[str] = []
    removed_networks: list[str] = []

    ps = run_docker("ps", "--all", "--quiet", "--filter", f"label={label_filter}", timeout=30.0)
    cids = [line.strip() for line in ps.stdout.splitlines() if line.strip()]
    if cids:
        run_docker("rm", "--force", *cids, timeout=60.0)
        removed_containers.extend(cids)

    ls = run_docker("network", "ls", "--quiet", "--filter", f"label={label_filter}", timeout=30.0)
    nids = [line.strip() for line in ls.stdout.splitlines() if line.strip()]
    for nid in nids:
        # Force-disconnect any stragglers before removing.
        insp = run_docker(
            "network",
            "inspect",
            "--format",
            "{{range $k, $v := .Containers}}{{$k}} {{end}}",
            nid,
            timeout=20.0,
        )
        if insp.returncode == 0:
            for cid in insp.stdout.split():
                run_docker("network", "disconnect", "--force", nid, cid, timeout=15.0)
        rm = run_docker("network", "rm", nid, timeout=20.0)
        if rm.returncode == 0:
            removed_networks.append(nid)

    return {"containers": removed_containers, "networks": removed_networks}


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_vals[lo]
    weight = rank - lo
    return sorted_vals[lo] * (1.0 - weight) + sorted_vals[hi] * weight


def stats(values: list[float]) -> dict[str, Any]:
    """Compute min/p50/p95/max/mean summary statistics plus raw samples."""
    if not values:
        return {"min": None, "p50": None, "p95": None, "max": None, "mean": None, "samples": []}
    s = sorted(float(v) for v in values)
    return {
        "min": round(s[0], 4),
        "p50": round(_percentile(s, 50.0), 4),
        "p95": round(_percentile(s, 95.0), 4),
        "max": round(s[-1], 4),
        "mean": round(sum(s) / len(s), 4),
        "samples": [round(float(v), 4) for v in values],
    }


def write_json(path: str | Path, data: Any) -> Path:
    """Write formatted JSON, creating parent directories if necessary."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return target


def detect_runtime_available(runtime: str) -> dict[str, Any]:
    """Check whether Docker advertises the named OCI runtime and report its path/status."""
    res = run_docker("info", "--format", "{{json .Runtimes}}", timeout=20.0)
    if res.returncode != 0:
        return {"available": False, "reason": f"docker info failed: {res.stderr.strip()[:200]}"}
    try:
        runtimes = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        return {"available": False, "reason": f"invalid JSON from docker info: {exc}"}
    if not isinstance(runtimes, dict):
        return {"available": False, "reason": "unexpected runtimes payload"}
    info = runtimes.get(runtime)
    if info is None:
        return {
            "available": False,
            "configured_runtimes": sorted(runtimes.keys()),
            "reason": f"runtime '{runtime}' not registered in Docker daemon",
        }
    return {
        "available": True,
        "path": info.get("path"),
        "configured_runtimes": sorted(runtimes.keys()),
    }


def _read_cmd_first_line(cmd: list[str], timeout: float = 10.0) -> str | None:
    try:
        if shutil.which(cmd[0]) is None:
            return None
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
        out = (proc.stdout or proc.stderr).strip()
        return out.splitlines()[0] if out else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def host_metadata() -> dict[str, Any]:
    """Collect non-sensitive host and Docker metadata for reproducible results."""
    docker_version = None
    storage_driver = None
    cgroup_version = None
    cgroup_driver = None
    info = run_docker(
        "info",
        "--format",
        "{{.ServerVersion}}|{{.Driver}}|{{.CgroupVersion}}|{{.CgroupDriver}}|{{.NCPU}}|{{.MemTotal}}",
        timeout=20.0,
    )
    ncpu = None
    mem_total = None
    if info.returncode == 0 and "|" in info.stdout:
        parts = info.stdout.strip().split("|")
        if len(parts) == 6:
            docker_version, storage_driver, cgroup_version, cgroup_driver = parts[:4]
            try:
                ncpu = int(parts[4])
                mem_total = int(parts[5])
            except ValueError:
                pass

    os_release = {}
    os_rel_path = Path("/etc/os-release")
    if os_rel_path.exists():
        for line in os_rel_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                os_release[k] = v.strip().strip('"')

    daemon_cfg = None
    daemon_path = Path("/etc/docker/daemon.json")
    if daemon_path.exists():
        try:
            daemon_cfg = json.loads(daemon_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            daemon_cfg = None

    return {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hostname": platform.node(),
        "os_pretty_name": os_release.get("PRETTY_NAME"),
        "kernel_release": platform.release(),
        "kernel_version": platform.version(),
        "architecture": platform.machine(),
        "cpu_count": ncpu or os.cpu_count(),
        "memory_total_bytes": mem_total,
        "kvm_present": Path("/dev/kvm").exists(),
        "docker_version": docker_version,
        "docker_storage_driver": storage_driver,
        "docker_cgroup_version": cgroup_version,
        "docker_cgroup_driver": cgroup_driver,
        "docker_daemon_json": daemon_cfg,
        "runc_version": _read_cmd_first_line(["runc", "--version"]),
        "runsc_version": _read_cmd_first_line(["runsc", "--version"]),
        "kata_runtime_version": _read_cmd_first_line(["kata-runtime", "--version"]),
        "uid": os.getuid(),
        "gid": os.getgid(),
    }
