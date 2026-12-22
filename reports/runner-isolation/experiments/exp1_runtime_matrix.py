#!/usr/bin/env python3
"""Experiment 1: Multi-runtime compatibility and performance matrix.

Reusable across runc, runsc (gVisor), or any configured Docker OCI runtime.
Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (
    cleanup_by_label,
    create_isolated_network,
    detect_runtime_available,
    host_metadata,
    new_run_id,
    remove_container,
    remove_network,
    run_docker,
    run_labels,
    runtime_args,
    stats,
    write_json,
)

REPO_ROOT = SCRIPT_DIR.parents[2]
SITE_HTML_FIXTURE = REPO_ROOT / "localnet" / "fixtures" / "behavioral" / "site.html"

IMAGE_PYTHON = "python:3.14-slim"
IMAGE_BEHAVIORAL = "fh-behavioral:task7"
IMAGE_MINER_PIPELINE = (
    "ghcr.io/backend-developers-ltd/fh-miner-pipeline:sha-bff2f634231c7343a939f7ce66dbae80869b60c6"
)
IMAGE_JUDGE = "factory-horde-judge:review-master"

# sha256("hk-0") % 3 == 0 -> fh-behavioral:task7 emits variant 0 (working site).
BEHAVIORAL_HOTKEY = "hk-0"

ALL_SUITES = (
    "cold_start",
    "cp_and_exec_streaming",
    "chromium_site_audit",
    "network_hotswap_and_separate_install",
    "concurrent_multi_factory",
)


def _prepare_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o755)
    return path


def _docker_api_exec_stream(container: str, cmd: list[str], stdin_bytes: bytes = b"") -> dict[str, Any]:
    """Run an exec via Docker Engine Unix socket with multiplexed stream framing."""
    sock_path = "/var/run/docker.sock"

    def _http_post_json(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        req = (
            f"POST {path} HTTP/1.1\r\n"
            f"Host: localhost\r\n"
            f"Connection: close\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        ).encode("ascii") + body
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(30.0)
            s.connect(sock_path)
            s.sendall(req)
            chunks: list[bytes] = []
            while True:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
        raw = b"".join(chunks)
        header_end = raw.find(b"\r\n\r\n")
        if header_end < 0:
            raise RuntimeError("malformed HTTP response from Docker socket")
        header = raw[:header_end].decode("ascii", "replace")
        body_raw = raw[header_end + 4 :]
        if "transfer-encoding: chunked" in header.lower():
            decoded = bytearray()
            pos = 0
            while pos < len(body_raw):
                line_end = body_raw.find(b"\r\n", pos)
                if line_end < 0:
                    break
                size = int(body_raw[pos:line_end].split(b";", 1)[0].strip(), 16)
                pos = line_end + 2
                if size == 0:
                    break
                decoded.extend(body_raw[pos : pos + size])
                pos += size + 2
            body_raw = bytes(decoded)
        status_line = header.splitlines()[0]
        if " 200 " not in status_line and " 201 " not in status_line:
            raise RuntimeError(f"Docker API {path} failed: {status_line} {body_raw[:300]!r}")
        return json.loads(body_raw.decode("utf-8"))

    def _http_get_json(path: str) -> dict[str, Any]:
        req = f"GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode("ascii")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(30.0)
            s.connect(sock_path)
            s.sendall(req)
            chunks: list[bytes] = []
            while True:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
        raw = b"".join(chunks)
        header_end = raw.find(b"\r\n\r\n")
        header = raw[:header_end].decode("ascii", "replace")
        body_raw = raw[header_end + 4 :]
        if "transfer-encoding: chunked" in header.lower():
            decoded = bytearray()
            pos = 0
            while pos < len(body_raw):
                line_end = body_raw.find(b"\r\n", pos)
                if line_end < 0:
                    break
                size = int(body_raw[pos:line_end].split(b";", 1)[0].strip(), 16)
                pos = line_end + 2
                if size == 0:
                    break
                decoded.extend(body_raw[pos : pos + size])
                pos += size + 2
            body_raw = bytes(decoded)
        return json.loads(body_raw.decode("utf-8"))

    created = _http_post_json(
        f"/v1.45/containers/{container}/exec",
        {
            "AttachStdin": True,
            "AttachStdout": True,
            "AttachStderr": True,
            "Tty": False,
            "Cmd": cmd,
        },
    )
    exec_id = created["Id"]
    body = b'{"Detach":false,"Tty":false}'
    upgrade_req = (
        f"POST /v1.45/exec/{exec_id}/start HTTP/1.1\r\n"
        f"Host: localhost\r\n"
        f"Connection: Upgrade\r\n"
        f"Upgrade: tcp\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode("ascii") + body

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    t0 = time.monotonic()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(30.0)
        s.connect(sock_path)
        s.sendall(upgrade_req)
        resp = bytearray()
        while not resp.endswith(b"\r\n\r\n"):
            b = s.recv(1)
            if not b:
                raise RuntimeError("EOF before exec HTTP 101 upgrade")
            resp.extend(b)
        if not resp.startswith(b"HTTP/1.1 101 "):
            raise RuntimeError(f"exec upgrade rejected: {resp[:200]!r}")
        if stdin_bytes:
            s.sendall(stdin_bytes)
        # Half-close write side so stdin readers inside the container see EOF.
        try:
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        raw = bytearray()
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            raw.extend(chunk)
    elapsed = time.monotonic() - t0

    # Decode Docker multiplexed stream frames: [stream_type, 0, 0, 0, be_uint32_len, payload...]
    pos = 0
    raw_b = bytes(raw)
    while pos + 8 <= len(raw_b):
        stream_type = raw_b[pos]
        frame_len = int.from_bytes(raw_b[pos + 4 : pos + 8], "big")
        pos += 8
        payload = raw_b[pos : pos + frame_len]
        pos += frame_len
        if stream_type == 1:
            stdout_buf.extend(payload)
        elif stream_type == 2:
            stderr_buf.extend(payload)

    insp = _http_get_json(f"/v1.45/exec/{exec_id}/json")
    return {
        "exit_code": insp.get("ExitCode"),
        "stdout": bytes(stdout_buf),
        "stderr": bytes(stderr_buf),
        "elapsed_s": elapsed,
        "trailing_bytes": len(raw_b) - pos,
    }


def _container_networks(name: str) -> list[str]:
    res = run_docker(
        "inspect",
        "--format",
        "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}",
        name,
        timeout=15.0,
    )
    if res.returncode != 0:
        return []
    return sorted(res.stdout.split())


def _container_ip(name: str, network: str) -> str | None:
    res = run_docker(
        "inspect",
        "--format",
        f'{{{{with index .NetworkSettings.Networks "{network}"}}}}{{{{.IPAddress}}}}{{{{end}}}}',
        name,
        timeout=15.0,
    )
    if res.returncode != 0:
        return None
    ip = res.stdout.strip()
    return ip or None


def _run_cold_start(runtime: str, run_id: str, iterations: int) -> dict[str, Any]:
    uid, gid = os.getuid(), os.getgid()
    rargs = runtime_args(runtime)
    labels = run_labels(run_id)
    results: dict[str, Any] = {}

    # 1a. Minimal Python container
    py_times: list[float] = []
    py_codes: list[int] = []
    py_errors: list[str] = []
    for i in range(iterations):
        cname = f"{run_id}-cs-py-{i}"
        t0 = time.monotonic()
        res = run_docker(
            "run", "--rm", "--name", cname, *labels, *rargs,
            IMAGE_PYTHON, "python3", "-c", 'print("ok")',
            timeout=120.0,
        )
        elapsed = time.monotonic() - t0
        py_times.append(elapsed)
        py_codes.append(res.returncode)
        if res.returncode != 0 or res.stdout.strip() != "ok":
            py_errors.append((res.stderr or res.stdout).strip()[:300])
    results["python_3_14_slim"] = {**stats(py_times), "exit_codes": py_codes, "errors": py_errors}

    # 1b. Real behavioral factory emitting index.html under exact runner/sandbox.py flags
    beh_times: list[float] = []
    beh_codes: list[int] = []
    beh_errors: list[str] = []
    beh_outputs_ok: list[bool] = []
    net_name = f"{run_id}-cs-beh-net"
    try:
        create_isolated_network(net_name, run_id, internal=True, isolated_gateway=True)
        for i in range(iterations):
            with tempfile.TemporaryDirectory(prefix="fh-iso-beh-") as tmp:
                tmp_path = Path(tmp)
                in_dir = _prepare_dir(tmp_path / "input")
                out_dir = _prepare_dir(tmp_path / "output")
                (in_dir / "specification.md").write_text(
                    "# Shopping list\n\nBuild a working Shopping list web application with add, remove, and persistence.\n",
                    encoding="utf-8",
                )
                (in_dir / "task.json").write_text(
                    json.dumps(
                        {
                            "protocol_version": 1,
                            "task_id": "shopping-list-bench",
                            "miner_hotkey": BEHAVIORAL_HOTKEY,
                        }
                    ),
                    encoding="utf-8",
                )
                cname = f"{run_id}-cs-beh-{i}"
                t0 = time.monotonic()
                res = run_docker(
                    "run", "--rm", "--name", cname, *labels, *rargs,
                    "--network", net_name,
                    "--read-only",
                    "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g",
                    "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges",
                    "--user", f"{uid}:{gid}",
                    "--memory", "2g",
                    "--cpus", "1",
                    "--pids-limit", "512",
                    "--mount", f"type=bind,src={in_dir},dst=/input,readonly",
                    "--mount", f"type=bind,src={out_dir},dst=/output",
                    IMAGE_BEHAVIORAL,
                    timeout=120.0,
                )
                elapsed = time.monotonic() - t0
                beh_times.append(elapsed)
                beh_codes.append(res.returncode)
                index_file = out_dir / "index.html"
                ok = res.returncode == 0 and index_file.exists() and "Shopping list" in index_file.read_text(encoding="utf-8", errors="replace")
                beh_outputs_ok.append(ok)
                if not ok:
                    beh_errors.append(f"rc={res.returncode} exists={index_file.exists()} err={(res.stderr or res.stdout).strip()[:300]}")
    finally:
        remove_network(net_name)
    results["fh_behavioral_task7"] = {
        **stats(beh_times),
        "exit_codes": beh_codes,
        "outputs_ok": beh_outputs_ok,
        "errors": beh_errors,
    }

    # 1c. Published miner pipeline image entrypoint probe
    mp_times: list[float] = []
    mp_codes: list[int] = []
    mp_errors: list[str] = []
    for i in range(iterations):
        cname = f"{run_id}-cs-mp-{i}"
        t0 = time.monotonic()
        res = run_docker(
            "run", "--rm", "--name", cname, *labels, *rargs,
            "--entrypoint", "/bin/sh",
            IMAGE_MINER_PIPELINE,
            "-c", "test -x /usr/local/bin/factory-horde-interview && test -x /usr/local/bin/factory-horde-factory && echo ok",
            timeout=120.0,
        )
        elapsed = time.monotonic() - t0
        mp_times.append(elapsed)
        mp_codes.append(res.returncode)
        if res.returncode != 0 or res.stdout.strip() != "ok":
            mp_errors.append((res.stderr or res.stdout).strip()[:300])
    results["fh_miner_pipeline_probe"] = {**stats(mp_times), "exit_codes": mp_codes, "errors": mp_errors}

    return results


def _run_cp_and_exec_streaming(runtime: str, run_id: str) -> dict[str, Any]:
    rargs = runtime_args(runtime)
    labels = run_labels(run_id)
    out: dict[str, Any] = {}

    # 2a. Sandbox._has_file() pattern: docker create + docker cp <c>:/usr/local/bin/factory-horde-factory -
    probe = f"{run_id}-cp-probe"
    try:
        t0 = time.monotonic()
        cr = run_docker(
            "create", "--pull", "never", "--name", probe, *labels, *rargs,
            "--entrypoint", "/usr/local/bin/factory-horde-factory",
            IMAGE_MINER_PIPELINE,
            timeout=60.0,
        )
        create_s = time.monotonic() - t0
        cp_ok = False
        cp_err = ""
        cp_bytes = 0
        cp_s = 0.0
        if cr.returncode == 0:
            t1 = time.monotonic()
            cp_proc = subprocess.run(
                ["docker", "cp", f"{probe}:/usr/local/bin/factory-horde-factory", "-"],
                capture_output=True,
                timeout=60.0,
                check=False,
            )
            cp_s = time.monotonic() - t1
            cp_ok = cp_proc.returncode == 0 and len(cp_proc.stdout) > 0
            cp_bytes = len(cp_proc.stdout)
            cp_err = cp_proc.stderr.decode("utf-8", "replace").strip()[:300]
        else:
            cp_err = cr.stderr.strip()[:300]
        out["sandbox_has_file_cp"] = {
            "ok": cp_ok,
            "create_rc": cr.returncode,
            "create_s": round(create_s, 4),
            "cp_s": round(cp_s, 4),
            "tar_bytes": cp_bytes,
            "error": cp_err or None,
        }
    finally:
        remove_container(probe)

    # 2b. ApplicationRunner.capture() pattern: multiplexed exec streaming + 64 KiB binary round-trip
    cname = f"{run_id}-exec-stream"
    payload = os.urandom(65536)
    expected_sha = hashlib.sha256(payload).hexdigest()
    try:
        run_docker(
            "run", "-d", "--name", cname, *labels, *rargs,
            "--network", "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}",
            IMAGE_PYTHON, "python3", "-c", "import time; time.sleep(120)",
            timeout=60.0,
            check=True,
        )
        # Verify CLI exec streaming first (stdout/stderr split)
        t0 = time.monotonic()
        cli_res = run_docker(
            "exec", cname,
            "python3", "-c", "import sys; sys.stdout.write('OUT'); sys.stderr.write('ERR')",
            timeout=30.0,
        )
        cli_s = time.monotonic() - t0

        # Verify Docker API socket multiplexed exec with 64 KiB binary stdin->stdout + stderr marker
        api_res = _docker_api_exec_stream(
            cname,
            [
                "python3", "-c",
                "import sys; data=sys.stdin.buffer.read(); sys.stdout.buffer.write(data); sys.stdout.buffer.flush(); sys.stderr.buffer.write(b'STDERR_OK'); sys.stderr.buffer.flush()",
            ],
            stdin_bytes=payload,
        )
        got_sha = hashlib.sha256(api_res["stdout"]).hexdigest()
        out["application_exec_streaming"] = {
            "cli_exec_ok": cli_res.returncode == 0 and cli_res.stdout == "OUT" and cli_res.stderr == "ERR",
            "cli_exec_s": round(cli_s, 4),
            "api_exec_exit_code": api_res["exit_code"],
            "api_exec_elapsed_s": round(api_res["elapsed_s"], 4),
            "payload_bytes_sent": len(payload),
            "payload_bytes_received": len(api_res["stdout"]),
            "sha256_match": got_sha == expected_sha,
            "expected_sha256": expected_sha,
            "received_sha256": got_sha,
            "stderr_ok": api_res["stderr"] == b"STDERR_OK",
            "stderr_preview": api_res["stderr"].decode("utf-8", "replace")[:200],
            "trailing_bytes": api_res["trailing_bytes"],
        }
    except Exception as exc:
        out["application_exec_streaming"] = {"error": str(exc)[:500], "ok": False}
    finally:
        remove_container(cname)

    return out


def _run_one_chromium_audit(
    runtime: str,
    run_id: str,
    variant_name: str,
    extra_create_args: list[str],
    audit_cmd: list[str],
) -> dict[str, Any]:
    uid, gid = os.getuid(), os.getgid()
    rargs = runtime_args(runtime)
    labels = run_labels(run_id)
    cname = f"{run_id}-audit-{variant_name}"

    with tempfile.TemporaryDirectory(prefix="fh-iso-site-") as tmp:
        sub_dir = _prepare_dir(Path(tmp) / "submission")
        shutil.copyfile(SITE_HTML_FIXTURE, sub_dir / "index.html")
        os.chmod(sub_dir / "index.html", 0o644)
        try:
            t_create = time.monotonic()
            cr = run_docker(
                "create",
                "--name", cname,
                *labels,
                *rargs,
                "--network", "none",
                "--read-only",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "--user", f"{uid}:{gid}",
                "--memory", "2g",
                "--cpus", "1",
                "--pids-limit", "512",
                "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m",
                "--tmpfs", f"/app:rw,exec,nosuid,nodev,size=256m,uid={uid},gid={gid}",
                "--mount", f"type=bind,src={sub_dir},dst=/submission,readonly",
                "--workdir", "/app",
                "--env", "HOME=/nonexistent",
                "--env", "PYTHONPATH=/app/.deps",
                "--env", "XDG_CACHE_HOME=/tmp/.cache",
                *extra_create_args,
                "--entrypoint", "/usr/local/bin/python3",
                IMAGE_JUDGE,
                "-I", "-c",
                "import shutil,time,pathlib; shutil.copytree('/submission','/app',dirs_exist_ok=True,symlinks=True); "
                "pathlib.Path('/tmp/factory-horde-ready').touch(); time.sleep(300)",
                timeout=60.0,
            )
            if cr.returncode != 0:
                return {
                    "variant": variant_name,
                    "ok": False,
                    "stage": "create",
                    "error": cr.stderr.strip()[:1000],
                    "extra_create_args": extra_create_args,
                }
            st = run_docker("start", cname, timeout=60.0)
            if st.returncode != 0:
                return {
                    "variant": variant_name,
                    "ok": False,
                    "stage": "start",
                    "error": st.stderr.strip()[:1000],
                    "extra_create_args": extra_create_args,
                }
            ready_ok = False
            for _ in range(100):
                chk = run_docker("exec", cname, "/usr/local/bin/python3", "-I", "-c", "import pathlib,sys; sys.exit(0 if pathlib.Path('/tmp/factory-horde-ready').exists() else 1)", timeout=15.0)
                if chk.returncode == 0:
                    ready_ok = True
                    break
                time.sleep(0.1)
            setup_s = time.monotonic() - t_create
            if not ready_ok:
                return {
                    "variant": variant_name,
                    "ok": False,
                    "stage": "readiness",
                    "setup_s": round(setup_s, 4),
                    "error": "readiness marker did not appear",
                    "extra_create_args": extra_create_args,
                }

            t_audit = time.monotonic()
            aud = run_docker("exec", cname, *audit_cmd, timeout=150.0)
            audit_s = time.monotonic() - t_audit

            parsed_summary = None
            try:
                if aud.stdout.strip():
                    parsed_summary = json.loads(aud.stdout.strip())
            except json.JSONDecodeError:
                parsed_summary = None

            # Gather SHA-256 digests of screenshots & audit.json in /tmp/visual/ before removal.
            hashes_res = run_docker(
                "exec", cname,
                "/usr/local/bin/python3", "-I", "-c",
                "import hashlib,json,pathlib; p=pathlib.Path('/tmp/visual'); "
                "out={f.name:{'bytes':f.stat().st_size,'sha256':hashlib.sha256(f.read_bytes()).hexdigest()} "
                "for f in sorted(p.iterdir()) if f.is_file()} if p.exists() else {}; print(json.dumps(out))",
                timeout=30.0,
            )
            artifacts = {}
            if hashes_res.returncode == 0 and hashes_res.stdout.strip():
                try:
                    artifacts = json.loads(hashes_res.stdout.strip())
                except json.JSONDecodeError:
                    artifacts = {}

            return {
                "variant": variant_name,
                "ok": aud.returncode == 0,
                "extra_create_args": extra_create_args,
                "audit_cmd": audit_cmd,
                "setup_s": round(setup_s, 4),
                "audit_s": round(audit_s, 4),
                "total_s": round(setup_s + audit_s, 4),
                "exit_code": aud.returncode,
                "stdout_summary": parsed_summary,
                "stdout_raw": aud.stdout.strip()[:1500] if parsed_summary is None else None,
                "stderr": aud.stderr.strip()[:2000],
                "artifacts": artifacts,
            }
        finally:
            remove_container(cname)


def _run_chromium_site_audit(runtime: str, run_id: str) -> dict[str, Any]:
    default_cmd = ["timeout", "-k", "5", "120", "/usr/local/bin/python3", "-I", "/usr/local/bin/site-audit"]
    default_res = _run_one_chromium_audit(runtime, run_id, "default", [], default_cmd)
    out: dict[str, Any] = {"default": default_res, "mitigations": {}}

    if not default_res.get("ok"):
        # Follow-up mitigation 1: --shm-size 256m
        out["mitigations"]["shm_256m"] = _run_one_chromium_audit(
            runtime, run_id, "shm256m", ["--shm-size", "256m"], default_cmd
        )
        # Follow-up mitigation 2: --shm-size 256m + seccomp=unconfined? (keep security posture; test --tmpfs /dev/shm instead)
        out["mitigations"]["tmpfs_dev_shm"] = _run_one_chromium_audit(
            runtime, run_id, "devshm", ["--tmpfs", "/dev/shm:rw,nosuid,nodev,size=256m"], default_cmd
        )
    return out


def _run_network_hotswap_and_separate_install(runtime: str, run_id: str) -> dict[str, Any]:
    rargs = runtime_args(runtime)
    labels = run_labels(run_id)
    uid, gid = os.getuid(), os.getgid()
    out: dict[str, Any] = {}

    # 4a. Dynamic hot-swap: none -> internal peer net -> fetch -> none
    net_a = f"{run_id}-hotswap-net"
    peer_a = f"{run_id}-hotswap-peer"
    app_a = f"{run_id}-hotswap-app"
    steps: dict[str, Any] = {"network_mode": "internal_only"}
    try:
        create_isolated_network(net_a, run_id, internal=True, isolated_gateway=False)
        run_docker(
            "run", "-d", "--name", peer_a, *labels, "--runtime", "runc",
            "--network", net_a, "--network-alias", "registry-peer",
            IMAGE_PYTHON, "python3", "-c",
            "from http.server import BaseHTTPRequestHandler,HTTPServer\n"
            "class H(BaseHTTPRequestHandler):\n"
            "  def do_GET(self):\n"
            "    self.send_response(200); self.end_headers(); self.wfile.write(b'PEER_OK_42')\n"
            "  def log_message(self,*a): pass\n"
            "HTTPServer(('0.0.0.0',8080),H).serve_forever()\n",
            timeout=60.0,
            check=True,
        )
        run_docker(
            "run", "-d", "--name", app_a, *labels, *rargs,
            "--network", "none",
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", f"{uid}:{gid}",
            IMAGE_PYTHON, "python3", "-c", "import time; time.sleep(120)",
            timeout=60.0,
            check=True,
        )
        time.sleep(0.3)
        steps["initial_networks"] = _container_networks(app_a)

        d_none = run_docker("network", "disconnect", "none", app_a, timeout=20.0)
        steps["disconnect_none"] = {"ok": d_none.returncode == 0, "rc": d_none.returncode, "stderr": d_none.stderr.strip()[:400]}

        c_net = run_docker("network", "connect", net_a, app_a, timeout=20.0)
        steps["connect_peer_net"] = {"ok": c_net.returncode == 0, "rc": c_net.returncode, "stderr": c_net.stderr.strip()[:400]}
        steps["networks_during_connect"] = _container_networks(app_a)

        peer_ip = _container_ip(peer_a, net_a)
        fetch_target = f"http://{peer_ip}:8080/" if peer_ip else "http://registry-peer:8080/"
        fetch = run_docker(
            "exec", app_a, "python3", "-c",
            f"import urllib.request; print(urllib.request.urlopen('{fetch_target}', timeout=5).read().decode())",
            timeout=20.0,
        )
        steps["http_fetch_while_connected"] = {
            "ok": fetch.returncode == 0 and fetch.stdout.strip() == "PEER_OK_42",
            "target": fetch_target,
            "rc": fetch.returncode,
            "stdout": fetch.stdout.strip()[:200],
            "stderr": fetch.stderr.strip()[-600:],
        }

        d_net = run_docker("network", "disconnect", net_a, app_a, timeout=20.0)
        steps["disconnect_peer_net"] = {"ok": d_net.returncode == 0, "rc": d_net.returncode, "stderr": d_net.stderr.strip()[:400]}

        c_none = run_docker("network", "connect", "none", app_a, timeout=20.0)
        steps["reconnect_none"] = {"ok": c_none.returncode == 0, "rc": c_none.returncode, "stderr": c_none.stderr.strip()[:400]}
        steps["final_networks"] = _container_networks(app_a)
        steps["overall_ok"] = all(
            steps[k]["ok"]
            for k in ("disconnect_none", "connect_peer_net", "http_fetch_while_connected", "disconnect_peer_net", "reconnect_none")
        )
    except Exception as exc:
        steps["exception"] = str(exc)[:500]
        steps["overall_ok"] = False
    finally:
        remove_container(app_a)
        remove_container(peer_a)
        remove_network(net_a)
    out["dynamic_hotswap"] = steps

    # 4b. Separate short-lived install container sharing /app/.deps volume
    net_b = f"{run_id}-sep-net"
    peer_b = f"{run_id}-sep-peer"
    app_b = f"{run_id}-sep-app"
    inst_b = f"{run_id}-sep-installer"
    sep: dict[str, Any] = {"network_mode": "internal_only"}
    with tempfile.TemporaryDirectory(prefix="fh-iso-deps-") as tmp:
        deps_dir = _prepare_dir(Path(tmp) / "deps")
        try:
            create_isolated_network(net_b, run_id, internal=True, isolated_gateway=False)
            run_docker(
                "run", "-d", "--name", peer_b, *labels, "--runtime", "runc",
                "--network", net_b, "--network-alias", "registry-peer",
                IMAGE_PYTHON, "python3", "-c",
                "from http.server import BaseHTTPRequestHandler,HTTPServer\n"
                "class H(BaseHTTPRequestHandler):\n"
                "  def do_GET(self):\n"
                "    self.send_response(200); self.end_headers(); self.wfile.write(b'VALUE = \"INSTALLED_VIA_SIDECAR_99\"\\n')\n"
                "  def log_message(self,*a): pass\n"
                "HTTPServer(('0.0.0.0',8080),H).serve_forever()\n",
                timeout=60.0,
                check=True,
            )
            run_docker(
                "run", "-d", "--name", app_b, *labels, *rargs,
                "--network", "none",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--user", f"{uid}:{gid}",
                "--env", "PYTHONPATH=/app/.deps",
                "--mount", f"type=bind,src={deps_dir},dst=/app/.deps,readonly",
                IMAGE_PYTHON, "python3", "-c", "import time; time.sleep(120)",
                timeout=60.0,
                check=True,
            )
            sep["app_networks_before"] = _container_networks(app_b)
            time.sleep(0.3)
            peer_ip = _container_ip(peer_b, net_b)
            fetch_url = f"http://{peer_ip}:8080/marker.py"

            t0 = time.monotonic()
            inst = run_docker(
                "run", "--rm", "--name", inst_b, *labels, *rargs,
                "--network", net_b,
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--user", f"{uid}:{gid}",
                "--mount", f"type=bind,src={deps_dir},dst=/app/.deps",
                IMAGE_PYTHON, "python3", "-c",
                f"import urllib.request,pathlib; data=urllib.request.urlopen('{fetch_url}',timeout=5).read(); pathlib.Path('/app/.deps/marker.py').write_bytes(data); print('WROTE',len(data))",
                timeout=60.0,
            )
            sep["installer_elapsed_s"] = round(time.monotonic() - t0, 4)
            sep["installer_ok"] = inst.returncode == 0
            sep["installer_stdout"] = inst.stdout.strip()[:200]
            sep["installer_stderr"] = inst.stderr.strip()[-600:]
            sep["app_networks_after_install"] = _container_networks(app_b)

            imp = run_docker(
                "exec", app_b, "python3", "-c",
                "import marker; print(marker.VALUE)",
                timeout=20.0,
            )
            sep["app_import_ok"] = imp.returncode == 0 and imp.stdout.strip() == "INSTALLED_VIA_SIDECAR_99"
            sep["app_import_stdout"] = imp.stdout.strip()[:200]
            sep["app_import_stderr"] = imp.stderr.strip()[:400]
            sep["app_networks_final"] = _container_networks(app_b)
            sep["always_network_none"] = (
                sep["app_networks_before"] == ["none"]
                and sep["app_networks_after_install"] == ["none"]
                and sep["app_networks_final"] == ["none"]
            )
            sep["overall_ok"] = bool(sep["installer_ok"] and sep["app_import_ok"] and sep["always_network_none"])
        except Exception as exc:
            sep["exception"] = str(exc)[:500]
            sep["overall_ok"] = False
        finally:
            remove_container(inst_b)
            remove_container(app_b)
            remove_container(peer_b)
            remove_network(net_b)
    out["separate_install_container"] = sep

    # 4c. Diagnostic: same-bridge HTTP on --internal + gateway_mode_ipv4=isolated (exact runner/sandbox.py flags)
    net_c = f"{run_id}-isogw-net"
    peer_c = f"{run_id}-isogw-peer"
    app_c = f"{run_id}-isogw-app"
    isogw: dict[str, Any] = {"network_mode": "internal_plus_gateway_mode_isolated"}
    try:
        create_isolated_network(net_c, run_id, internal=True, isolated_gateway=True)
        run_docker(
            "run", "-d", "--name", peer_c, *labels, "--runtime", "runc",
            "--network", net_c, "--network-alias", "registry-peer",
            IMAGE_PYTHON, "python3", "-c",
            "from http.server import BaseHTTPRequestHandler,HTTPServer\n"
            "class H(BaseHTTPRequestHandler):\n"
            "  def do_GET(self):\n"
            "    self.send_response(200); self.end_headers(); self.wfile.write(b'ISO_OK')\n"
            "  def log_message(self,*a): pass\n"
            "HTTPServer(('0.0.0.0',8080),H).serve_forever()\n",
            timeout=60.0,
            check=True,
        )
        time.sleep(0.3)
        peer_ip = _container_ip(peer_c, net_c)
        fetch_c = run_docker(
            "run", "--rm", "--name", app_c, *labels, *rargs,
            "--network", net_c,
            IMAGE_PYTHON, "python3", "-c",
            "import urllib.request; print(urllib.request.urlopen('http://registry-peer:8080/', timeout=3).read().decode())",
            timeout=20.0,
        )
        isogw.update({
            "peer_ip": peer_ip,
            "ok": fetch_c.returncode == 0 and fetch_c.stdout.strip() == "ISO_OK",
            "rc": fetch_c.returncode,
            "stdout": fetch_c.stdout.strip()[:200],
            "stderr": fetch_c.stderr.strip()[-600:],
        })
    except Exception as exc:
        isogw.update({"ok": False, "exception": str(exc)[:500]})
    finally:
        remove_container(app_c)
        remove_container(peer_c)
        remove_network(net_c)
    out["isolated_gateway_peer_probe"] = isogw

    return out


def _run_concurrent_multi_factory(runtime: str, run_id: str, count: int = 4) -> dict[str, Any]:
    rargs = runtime_args(runtime)
    labels = run_labels(run_id)
    uid, gid = os.getuid(), os.getgid()
    nets: list[str] = []
    containers: list[str] = []
    ips: list[str] = []
    out_dirs: list[Path] = []

    worker_script = (
        "import json, pathlib, socket, sys, time\n"
        "idx = int(sys.argv[1])\n"
        "peers_file = pathlib.Path('/output/.peers.json')\n"
        "out = pathlib.Path('/output')\n"
        "(out / 'Dockerfile').write_text(f'FROM python:3.14-slim\\nWORKDIR /app\\nCOPY app.py .\\nCMD [\"python3\", \"app.py\"]\\n')\n"
        "(out / 'app.py').write_text(f'print(\"factory-{idx}-ok\")\\n')\n"
        "# Wait briefly for orchestrator to write all peer IPs.\n"
        "for _ in range(200):\n"
        "    if peers_file.exists():\n"
        "        break\n"
        "    time.sleep(0.05)\n"
        "# Bind a local TCP listener so a reachable peer would succeed.\n"
        "srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "srv.bind(('0.0.0.0', 9999))\n"
        "srv.listen(4)\n"
        "peers = json.loads(peers_file.read_text()) if peers_file.exists() else []\n"
        "results = []\n"
        "for p in peers:\n"
        "    if p['idx'] == idx:\n"
        "        continue\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "    s.settimeout(1.5)\n"
        "    try:\n"
        "        s.connect((p['ip'], 9999))\n"
        "        results.append({'target': p['idx'], 'ip': p['ip'], 'connected': True, 'error': None})\n"
        "    except OSError as e:\n"
        "        results.append({'target': p['idx'], 'ip': p['ip'], 'connected': False, 'error': str(e)})\n"
        "    finally:\n"
        "        s.close()\n"
        "srv.close()\n"
        "(out / 'probe_results.json').write_text(json.dumps({'idx': idx, 'probes': results}))\n"
        "print(f'WORKER_{idx}_DONE')\n"
    )

    with tempfile.TemporaryDirectory(prefix="fh-iso-conc-") as tmp:
        tmp_root = Path(tmp)
        try:
            for i in range(count):
                nname = f"{run_id}-conc-net-{i}"
                cname = f"{run_id}-conc-w-{i}"
                od = _prepare_dir(tmp_root / f"out-{i}")
                nets.append(nname)
                containers.append(cname)
                out_dirs.append(od)
                create_isolated_network(nname, run_id, internal=True, isolated_gateway=True)

            t_start = time.monotonic()
            for i in range(count):
                run_docker(
                    "run", "-d", "--name", containers[i], *labels, *rargs,
                    "--network", nets[i],
                    "--read-only",
                    "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m",
                    "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges",
                    "--user", f"{uid}:{gid}",
                    "--memory", "512m",
                    "--cpus", "1",
                    "--pids-limit", "128",
                    "--mount", f"type=bind,src={out_dirs[i]},dst=/output",
                    IMAGE_PYTHON, "python3", "-c", worker_script, str(i),
                    timeout=60.0,
                    check=True,
                )

            peer_info = []
            for i in range(count):
                ip = _container_ip(containers[i], nets[i])
                ips.append(ip or "")
                if ip:
                    peer_info.append({"idx": i, "ip": ip})

            # Write peer list atomically into each worker's /output.
            payload = json.dumps(peer_info)
            for od in out_dirs:
                (od / ".peers.json").write_text(payload, encoding="utf-8")

            exit_codes: list[int] = []
            for c in containers:
                w = run_docker("wait", c, timeout=60.0)
                try:
                    exit_codes.append(int(w.stdout.strip()))
                except ValueError:
                    exit_codes.append(-1)
            wall_s = time.monotonic() - t_start

            outputs_ok = 0
            total_probes = 0
            succeeded_connections = 0
            worker_details = []
            for i, od in enumerate(out_dirs):
                df = od / "Dockerfile"
                af = od / "app.py"
                pf = od / "probe_results.json"
                ok = df.exists() and af.exists() and pf.exists() and exit_codes[i] == 0
                if ok:
                    outputs_ok += 1
                probes = json.loads(pf.read_text(encoding="utf-8")).get("probes", []) if pf.exists() else []
                total_probes += len(probes)
                connected = [p for p in probes if p.get("connected")]
                succeeded_connections += len(connected)
                worker_details.append(
                    {
                        "idx": i,
                        "ip": ips[i],
                        "exit_code": exit_codes[i],
                        "output_ok": ok,
                        "probes": probes,
                    }
                )

            # Single-worker baseline timing for comparison (without cross-connect wait).
            t1 = time.monotonic()
            with tempfile.TemporaryDirectory(prefix="fh-iso-conc1-") as t_single:
                sd = _prepare_dir(Path(t_single) / "out")
                (sd / ".peers.json").write_text("[]", encoding="utf-8")
                sn = f"{run_id}-conc-single"
                try:
                    run_docker(
                        "run", "--rm", "--name", sn, *labels, *rargs,
                        "--network", nets[0],
                        "--read-only",
                        "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m",
                        "--cap-drop", "ALL",
                        "--security-opt", "no-new-privileges",
                        "--user", f"{uid}:{gid}",
                        "--memory", "512m",
                        "--cpus", "1",
                        "--pids-limit", "128",
                        "--mount", f"type=bind,src={sd},dst=/output",
                        IMAGE_PYTHON, "python3", "-c", worker_script, "0",
                        timeout=60.0,
                    )
                finally:
                    remove_container(sn)
            single_wall_s = time.monotonic() - t1

            return {
                "count": count,
                "all_outputs_ok": outputs_ok == count,
                "outputs_ok": outputs_ok,
                "total_cross_container_probes": total_probes,
                "cross_container_connections_succeeded": succeeded_connections,
                "concurrent_wall_s": round(wall_s, 4),
                "single_worker_wall_s": round(single_wall_s, 4),
                "workers": worker_details,
            }
        finally:
            for c in containers:
                remove_container(c)
            for n in nets:
                remove_network(n)


def main() -> int:
    parser = argparse.ArgumentParser(description="FactoryHorde multi-runtime isolation benchmark matrix")
    parser.add_argument("--runtimes", default="runc,runsc", help="Comma-separated Docker runtime names")
    parser.add_argument("--iterations", type=int, default=5, help="Iterations per cold-start workload")
    parser.add_argument(
        "--output",
        default=str(SCRIPT_DIR / "results" / "exp1_results.json"),
        help="Path to write JSON results",
    )
    parser.add_argument(
        "--suite",
        default=None,
        help=f"Optional comma-separated subset of suites: {','.join(ALL_SUITES)}",
    )
    args = parser.parse_args()

    runtimes = [r.strip() for r in args.runtimes.split(",") if r.strip()]
    suites = [s.strip() for s in args.suite.split(",") if s.strip()] if args.suite else list(ALL_SUITES)
    unknown = [s for s in suites if s not in ALL_SUITES]
    if unknown:
        print(f"Unknown suite(s): {unknown}", file=sys.stderr)
        return 2

    run_id = new_run_id("exp1")
    report: dict[str, Any] = {
        "experiment": "exp1_runtime_matrix",
        "run_id": run_id,
        "host": host_metadata(),
        "requested_runtimes": runtimes,
        "iterations": args.iterations,
        "suites": suites,
        "results": {},
    }

    try:
        for rt in runtimes:
            avail = detect_runtime_available(rt)
            rt_entry: dict[str, Any] = {"availability": avail}
            if not avail.get("available"):
                print(f"[{rt}] SKIPPED: {avail.get('reason')}", flush=True)
                rt_entry["skipped"] = True
                report["results"][rt] = rt_entry
                continue

            print(f"[{rt}] Starting suites: {suites}", flush=True)
            rt_suites: dict[str, Any] = {}
            if "cold_start" in suites:
                print(f"[{rt}]   cold_start ({args.iterations} iterations)...", flush=True)
                rt_suites["cold_start"] = _run_cold_start(rt, f"{run_id}-{rt}", args.iterations)
            if "cp_and_exec_streaming" in suites:
                print(f"[{rt}]   cp_and_exec_streaming...", flush=True)
                rt_suites["cp_and_exec_streaming"] = _run_cp_and_exec_streaming(rt, f"{run_id}-{rt}")
            if "chromium_site_audit" in suites:
                print(f"[{rt}]   chromium_site_audit...", flush=True)
                rt_suites["chromium_site_audit"] = _run_chromium_site_audit(rt, f"{run_id}-{rt}")
            if "network_hotswap_and_separate_install" in suites:
                print(f"[{rt}]   network_hotswap_and_separate_install...", flush=True)
                rt_suites["network_hotswap_and_separate_install"] = _run_network_hotswap_and_separate_install(
                    rt, f"{run_id}-{rt}"
                )
            if "concurrent_multi_factory" in suites:
                print(f"[{rt}]   concurrent_multi_factory...", flush=True)
                rt_suites["concurrent_multi_factory"] = _run_concurrent_multi_factory(rt, f"{run_id}-{rt}", count=4)
            rt_entry["suites"] = rt_suites
            report["results"][rt] = rt_entry
            print(f"[{rt}] Completed.", flush=True)
    finally:
        cleanup = cleanup_by_label(f"fh-iso-run={run_id}")
        report["cleanup"] = cleanup
        # Also clean any leftovers from this run prefix just in case.
        cleanup_by_label()

    out_path = write_json(args.output, report)
    print(f"Wrote results to {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
