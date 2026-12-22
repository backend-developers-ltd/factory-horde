#!/usr/bin/env python3
"""Controlled egress isolation demo for FactoryHorde (Experiment 4).

Demonstrates the Linode External Egress Proxy design isolating a hardened
factory container (default `--runtime runc` inside a single-tenant throwaway
VM; `--runtime runsc` remains supported optionally) on an `--internal`
`gateway_mode_ipv4=isolated` Docker network from a mock upstream server on a
separate upstream-only bridge network:

  Tier 1 (port 8080): ReadOnlyRegistryProxy
    - Serves /pypi/simple/*, /pypi/packages/*, /npm/* over plain HTTP inside
      the sandbox network (no custom CA cert required inside factory images).
    - Allows only GET and HEAD; rejects PUT/POST/DELETE/PATCH with 405.
    - Strips Authorization, Cookie, Proxy-Authorization, and all X-* headers
      before forwarding upstream.
    - Rejects path traversal (.., %2e%2e, encoded slashes, backslashes, NUL)
      with 400/403.
    - Caches fetched payloads in memory (X-FH-Cache: HIT/MISS).
    - Enforces external per-worker source-IP & phase gating
      (`allow_tier1_packages`), returning 403 (`source_ip_not_authorized`) when
      disabled for the worker's IP.

  Host-Only GHCR Pull Gate + Tier 2 Reference (port 3128): PolicyConnectProxy
    - Gates `CONNECT ghcr.io:443` behind `allow_ghcr_pull` per worker source IP,
      returning 403 (`ghcr_pull_phase_closed`) once the pull phase closes (even
      if a factory escaped its container inside a throwaway VM).
    - Retains the Tier 2 reference `CONNECT` proxy: per-job exact domain
      allowlist, port 443 only, IP-literal blocking, `ip.is_global` DNS
      validation (blocking RFC1918, loopback, link-local/IMDS, multicast,
      reserved, IPv6 ULA, and DNS-rebinding targets such as
      rebind.attacker.test -> 169.254.169.254) with direct connect to the
      validated IP (no TOCTOU re-resolution), and a per-job total egress byte
      quota (64 KiB in this demo).

  Control-Plane Admin API (port 8082, orchestrator/upstream network only):
    - Bound strictly to the proxy's upstream/orchestrator interface so factory
      containers cannot reach it. Lets the Control Plane toggle
      `allow_tier1_packages` and `allow_ghcr_pull` per worker source IP.

Honest demo caveat: in offline Docker mode, allowed.registry.test resolves to
the mock upstream container's bridge IP (RFC1918). That single host/IP pair is
explicitly exempted via `--demo-allow-mock-upstream-ip <ip>` and flagged with
`demo_mock_ip_exception: true` in the proxy audit log. All other non-global IPs
(including 169.254.169.254, 127.0.0.1, [::1], and rebind.attacker.test) remain
strictly blocked.

Standard library only. All Docker containers and networks carry label
`fh-iso-exp=egress` (and `fh-iso-run=<run_id>`) and are removed in `finally`.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import http.client
import http.server
import ipaddress
import json
import random
import re
import select
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

LABEL_EXP = "fh-iso-exp=egress"
DEFAULT_RUNTIME = "runc"
DEFAULT_IMAGE = "python:3.14-slim"
DEFAULT_OUTPUT = "reports/runner-isolation/experiments/results/exp4_results.json"
DEFAULT_QUOTA_BYTES = 65536  # 64 KiB
ALLOWED_PAYLOAD_BYTES = 40960  # 40 KiB (fits once, second request exceeds 64 KiB)
JOB_ID = "demo-job-001"
ALLOWED_DOMAIN = "allowed.registry.test"
REBIND_DOMAIN = "rebind.attacker.test"
EVIL_DOMAIN = "evil.attacker.test"
GHCR_DOMAIN = "ghcr.io"
REGISTRY_PORT = 8080
CONNECT_PORT = 3128
STATS_PORT = 8081
ADMIN_PORT = 8082

# Headers stripped unconditionally on Tier 1 before forwarding upstream.
STRIP_EXACT_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization", "proxy-connection"})
FORWARD_ALLOW_HEADERS = frozenset({"accept", "accept-encoding", "user-agent", "if-none-match", "if-modified-since"})
ALLOWED_REGISTRY_PREFIXES = ("/pypi/simple/", "/pypi/packages/", "/npm/")
LIVE_PYPI_PREFIX = "/live/pypi/simple/"

# Regex detecting numeric/hex/octal dotted IPv4 literal forms rejected before DNS.
_OBFUSCATED_IPV4_PART_RE = re.compile(r"^(?:0x[0-9a-f]+|0[0-7]*|[1-9][0-9]*)$", re.IGNORECASE)


def utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


# ---------------------------------------------------------------------------
# Audit Logger (shared by Tier 1 and Tier 2)
# ---------------------------------------------------------------------------


class AuditLogger:
    """Thread-safe structured JSON-lines audit logger."""

    def __init__(self, log_path: str | None) -> None:
        self._lock = threading.Lock()
        self._log_path = log_path
        if log_path:
            Path(log_path).parent.mkdir(parents=True, exist_ok=True)

    def emit(
        self,
        *,
        job_id: str,
        tier: str,
        method: str,
        target: str,
        decision: str,
        reason: str,
        status: int,
        byte_count: int = 0,
        cache_hit: bool | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "timestamp": utc_now_iso(),
            "job_id": job_id,
            "tier": tier,
            "method": method,
            "target": target,
            "decision": decision,
            "reason": reason,
            "status": status,
            "bytes": byte_count,
            "cache_hit": cache_hit,
        }
        if details:
            record["details"] = details
        line = json.dumps(record, sort_keys=True)
        with self._lock:
            if self._log_path:
                with open(self._log_path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            print(line, flush=True)


# ---------------------------------------------------------------------------
# Security Helpers (path traversal, header stripping, IP/DNS checks)
# ---------------------------------------------------------------------------


def is_path_traversal(raw_target: str) -> tuple[bool, str]:
    """Check raw HTTP request target for traversal or smuggling characters."""
    if not raw_target.startswith("/"):
        return True, "non_origin_form_target"

    # Strip query/fragment before checking path segments, but reject NUL/controls everywhere.
    for ch in raw_target:
        code = ord(ch)
        if code == 0:
            return True, "null_byte"
        if code < 0x20 or code == 0x7F:
            return True, "control_char"

    raw_path = raw_target.split("?", 1)[0].split("#", 1)[0]
    lower_raw = raw_path.lower()
    if "\\" in raw_path or "%5c" in lower_raw:
        return True, "backslash"
    if "%2e" in lower_raw:
        return True, "encoded_dot"
    if "%2f" in lower_raw:
        return True, "encoded_slash"
    if "%00" in lower_raw:
        return True, "encoded_null"

    # Iterative percent-decoding to catch double-encoding.
    decoded = raw_path
    for _ in range(3):
        nxt = urllib.parse.unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    if "\\" in decoded or "\x00" in decoded:
        return True, "decoded_unsafe_char"
    if ".." in decoded.split("/"):
        return True, "dot_dot_segment"
    if ".." in raw_path.split("/"):
        return True, "raw_dot_dot_segment"
    return False, "ok"


def sanitize_outbound_headers(headers: http.client.HTTPMessage) -> tuple[dict[str, str], list[str]]:
    """Strip sensitive and X-* headers; return (safe_headers, stripped_header_names)."""
    safe: dict[str, str] = {}
    stripped: list[str] = []
    for name, value in headers.items():
        lower = name.lower()
        if lower in STRIP_EXACT_HEADERS or lower.startswith("x-"):
            stripped.append(lower)
            continue
        if lower in FORWARD_ALLOW_HEADERS:
            safe[name] = value
    return safe, sorted(set(stripped))


def is_ip_literal(host: str) -> bool:
    """Return True if host is an IPv4/IPv6 literal or obfuscated numeric IPv4."""
    stripped = host.strip("[]")
    if not stripped:
        return False
    try:
        ipaddress.ip_address(stripped)
        return True
    except ValueError:
        pass
    # Catch decimal (2852039166), hex (0x7f000001), octal (0177.0.0.1) forms.
    parts = stripped.split(".")
    if 1 <= len(parts) <= 4 and all(_OBFUSCATED_IPV4_PART_RE.match(p) for p in parts):
        try:
            socket.inet_aton(stripped)
            return True
        except OSError:
            pass
    return False


def parse_connect_authority(target: str) -> tuple[str | None, int | None, str | None]:
    """Strictly parse CONNECT authority into (host, port, error_reason)."""
    if not target or any(ch.isspace() or ord(ch) < 0x20 for ch in target):
        return None, None, "malformed_authority"
    if "@" in target or "/" in target:
        return None, None, "malformed_authority"
    if target.startswith("["):
        end = target.find("]")
        if end == -1 or end + 1 >= len(target) or target[end + 1] != ":":
            return None, None, "malformed_ipv6_authority"
        host = target[1:end]
        port_str = target[end + 2 :]
    else:
        if target.count(":") != 1:
            return None, None, "malformed_authority"
        host, port_str = target.split(":", 1)
    if not host or not port_str.isdigit():
        return None, None, "malformed_authority"
    port = int(port_str)
    if not (1 <= port <= 65535):
        return None, None, "invalid_port"
    return host.lower(), port, None


def is_globally_routable_ip(ip_str: str) -> tuple[bool, str]:
    """Check whether an IP string is strictly globally routable."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False, "invalid_ip"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return False, "loopback"
    if ip.is_link_local:
        return False, "link_local_or_imds"
    if ip.is_private:
        return False, "private"
    if ip.is_multicast:
        return False, "multicast"
    if ip.is_reserved:
        return False, "reserved"
    if ip.is_unspecified:
        return False, "unspecified"
    if not ip.is_global:
        return False, "not_global"
    return True, "global"


# ---------------------------------------------------------------------------
# External Source-IP & Phase Gate + Control-Plane Admin API (port 8082)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class WorkerPhasePolicy:
    allow_tier1_packages: bool = True
    allow_ghcr_pull: bool = False

    def to_dict(self) -> dict[str, bool]:
        return {
            "allow_tier1_packages": self.allow_tier1_packages,
            "allow_ghcr_pull": self.allow_ghcr_pull,
        }


class SourceIpPhaseGate:
    """Thread-safe per-worker source-IP phase flags controlled by Control Plane."""

    def __init__(self, *, default_allow_tier1: bool = True, default_allow_ghcr: bool = False) -> None:
        self._lock = threading.Lock()
        self._default_allow_tier1 = default_allow_tier1
        self._default_allow_ghcr = default_allow_ghcr
        self._policies: dict[str, WorkerPhasePolicy] = {}

    def tier1_allowed(self, source_ip: str) -> bool:
        with self._lock:
            pol = self._policies.get(source_ip)
            return pol.allow_tier1_packages if pol is not None else self._default_allow_tier1

    def ghcr_pull_allowed(self, source_ip: str) -> bool:
        with self._lock:
            pol = self._policies.get(source_ip)
            return pol.allow_ghcr_pull if pol is not None else self._default_allow_ghcr

    def set_policy(
        self,
        source_ip: str,
        *,
        allow_tier1_packages: bool | None = None,
        allow_ghcr_pull: bool | None = None,
    ) -> dict[str, bool]:
        with self._lock:
            pol = self._policies.get(source_ip)
            if pol is None:
                pol = WorkerPhasePolicy(
                    allow_tier1_packages=self._default_allow_tier1,
                    allow_ghcr_pull=self._default_allow_ghcr,
                )
                self._policies[source_ip] = pol
            if allow_tier1_packages is not None:
                pol.allow_tier1_packages = allow_tier1_packages
            if allow_ghcr_pull is not None:
                pol.allow_ghcr_pull = allow_ghcr_pull
            return pol.to_dict()

    def snapshot(self) -> dict[str, dict[str, bool]]:
        with self._lock:
            return {ip: pol.to_dict() for ip, pol in sorted(self._policies.items())}


class AdminControlServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        phase_gate: SourceIpPhaseGate,
        audit: AuditLogger,
        job_id: str,
    ) -> None:
        super().__init__(server_address, _AdminControlHandler)
        self.phase_gate = phase_gate
        self.audit = audit
        self.job_id = job_id


class _AdminControlHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: AdminControlServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/admin/policy":
            self._send_json(404, {"error": "not_found"})
            return
        self._send_json(200, {"policies": self.server.phase_gate.snapshot()})

    def do_POST(self) -> None:
        if self.path != "/admin/policy":
            self._send_json(404, {"error": "not_found"})
            return
        length_hdr = self.headers.get("Content-Length", "0")
        length = int(length_hdr) if length_hdr.isdigit() else 0
        raw = self.rfile.read(min(length, 65536)) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "invalid_json"})
            return
        source_ip = data.get("source_ip")
        if not isinstance(source_ip, str) or not source_ip:
            self._send_json(400, {"error": "missing_source_ip"})
            return
        allow_tier1 = data.get("allow_tier1_packages")
        allow_ghcr = data.get("allow_ghcr_pull")
        if allow_tier1 is not None and not isinstance(allow_tier1, bool):
            self._send_json(400, {"error": "invalid_allow_tier1_packages"})
            return
        if allow_ghcr is not None and not isinstance(allow_ghcr, bool):
            self._send_json(400, {"error": "invalid_allow_ghcr_pull"})
            return
        updated = self.server.phase_gate.set_policy(
            source_ip,
            allow_tier1_packages=allow_tier1,
            allow_ghcr_pull=allow_ghcr,
        )
        self.server.audit.emit(
            job_id=self.server.job_id,
            tier="admin_control",
            method="POST",
            target=self.path,
            decision="allow",
            reason="policy_updated",
            status=200,
            details={"source_ip": source_ip, **updated},
        )
        self._send_json(200, {"source_ip": source_ip, **updated})


# ---------------------------------------------------------------------------
# Tier 1: Read-Only Package Registry Proxy (port 8080)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class CacheEntry:
    status: int
    content_type: str
    body: bytes
    upstream_saw_headers: str


class ReadOnlyRegistryProxy(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        upstream_host: str,
        upstream_port: int,
        audit: AuditLogger,
        job_id: str,
        phase_gate: SourceIpPhaseGate,
        live_pypi: bool = False,
    ) -> None:
        super().__init__(server_address, _RegistryProxyHandler)
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.audit = audit
        self.job_id = job_id
        self.phase_gate = phase_gate
        self.live_pypi = live_pypi
        self.cache_lock = threading.Lock()
        self.cache: dict[str, CacheEntry] = {}


class _RegistryProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: ReadOnlyRegistryProxy

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _consume_request_body(self) -> None:
        length_hdr = self.headers.get("Content-Length")
        if length_hdr and length_hdr.isdigit():
            remaining = min(int(length_hdr), 1024 * 1024)
            if remaining > 0:
                self.rfile.read(remaining)

    def _handle_readonly(self) -> None:
        raw_target = self.path
        method = self.command
        client_ip = str(self.client_address[0])
        if not self.server.phase_gate.tier1_allowed(client_ip):
            self._consume_request_body()
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier1_registry",
                method=method,
                target=raw_target,
                decision="deny",
                reason="source_ip_not_authorized",
                status=403,
                details={"source_ip": client_ip},
            )
            self._send_json(403, {"error": "source_ip_not_authorized", "source_ip": client_ip})
            return

        if method not in ("GET", "HEAD"):
            self._consume_request_body()
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier1_registry",
                method=method,
                target=raw_target,
                decision="deny",
                reason="method_not_allowed",
                status=405,
            )
            self._send_json(405, {"error": "method_not_allowed", "method": method}, {"Allow": "GET, HEAD"})
            return

        is_traversal, reason = is_path_traversal(raw_target)
        if is_traversal:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier1_registry",
                method=method,
                target=raw_target,
                decision="deny",
                reason=f"path_traversal:{reason}",
                status=400,
            )
            self._send_json(400, {"error": "path_traversal_blocked", "reason": reason})
            return

        path_only = raw_target.split("?", 1)[0]
        if self.server.live_pypi and path_only.startswith(LIVE_PYPI_PREFIX):
            self._serve_live_pypi(path_only)
            return

        if not any(path_only.startswith(prefix) for prefix in ALLOWED_REGISTRY_PREFIXES):
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier1_registry",
                method=method,
                target=raw_target,
                decision="deny",
                reason="path_prefix_not_allowed",
                status=403,
            )
            self._send_json(403, {"error": "path_not_allowed", "path": path_only})
            return

        safe_headers, stripped_headers = sanitize_outbound_headers(self.headers)
        with self.server.cache_lock:
            entry = self.server.cache.get(path_only)

        if entry is not None:
            self.send_response(entry.status)
            self.send_header("Content-Type", entry.content_type)
            self.send_header("Content-Length", str(len(entry.body)))
            self.send_header("X-FH-Cache", "HIT")
            if entry.upstream_saw_headers:
                self.send_header("X-Upstream-Saw-Headers", entry.upstream_saw_headers)
            self.send_header("Connection", "close")
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(entry.body)
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier1_registry",
                method=method,
                target=raw_target,
                decision="allow",
                reason="cache_hit",
                status=entry.status,
                byte_count=len(entry.body),
                cache_hit=True,
                details={"stripped_headers": stripped_headers},
            )
            return

        conn: http.client.HTTPConnection | None = None
        try:
            conn = http.client.HTTPConnection(self.server.upstream_host, self.server.upstream_port, timeout=10)
            conn.request("GET", raw_target, headers=safe_headers)
            resp = conn.getresponse()
            body = resp.read()
            status = resp.status
            content_type = resp.getheader("Content-Type", "application/octet-stream")
            upstream_saw = resp.getheader("X-Upstream-Saw-Headers", "")
        except OSError as exc:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier1_registry",
                method=method,
                target=raw_target,
                decision="deny",
                reason="upstream_error",
                status=502,
                details={"error": str(exc)},
            )
            self._send_json(502, {"error": "upstream_error"})
            return
        finally:
            if conn is not None:
                conn.close()

        if status == 200:
            with self.server.cache_lock:
                self.server.cache[path_only] = CacheEntry(
                    status=status,
                    content_type=content_type,
                    body=body,
                    upstream_saw_headers=upstream_saw,
                )

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-FH-Cache", "MISS")
        if upstream_saw:
            self.send_header("X-Upstream-Saw-Headers", upstream_saw)
        self.send_header("Connection", "close")
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)
        self.server.audit.emit(
            job_id=self.server.job_id,
            tier="tier1_registry",
            method=method,
            target=raw_target,
            decision="allow",
            reason="upstream_fetched",
            status=status,
            byte_count=len(body),
            cache_hit=False,
            details={"stripped_headers": stripped_headers},
        )

    def _serve_live_pypi(self, path_only: str) -> None:
        subpath = path_only[len(LIVE_PYPI_PREFIX) :]
        url = f"https://pypi.org/simple/{subpath}"
        safe_headers, stripped_headers = sanitize_outbound_headers(self.headers)
        req = urllib.request.Request(url, headers=safe_headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=15, context=ssl.create_default_context()) as resp:
                body = resp.read(2 * 1024 * 1024)
                status = resp.status
                ctype = resp.headers.get("Content-Type", "text/html")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier1_registry",
                method=self.command,
                target=path_only,
                decision="deny",
                reason="live_pypi_error",
                status=502,
                details={"error": str(exc)},
            )
            self._send_json(502, {"error": "live_pypi_error", "detail": str(exc)})
            return

        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-FH-Cache", "MISS")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.server.audit.emit(
            job_id=self.server.job_id,
            tier="tier1_registry",
            method=self.command,
            target=path_only,
            decision="allow",
            reason="live_pypi_fetched",
            status=status,
            byte_count=len(body),
            cache_hit=False,
            details={"stripped_headers": stripped_headers},
        )

    def do_GET(self) -> None:
        self._handle_readonly()

    def do_HEAD(self) -> None:
        self._handle_readonly()

    def do_POST(self) -> None:
        self._handle_readonly()

    def do_PUT(self) -> None:
        self._handle_readonly()

    def do_DELETE(self) -> None:
        self._handle_readonly()

    def do_PATCH(self) -> None:
        self._handle_readonly()

    def do_OPTIONS(self) -> None:
        self._handle_readonly()


# ---------------------------------------------------------------------------
# Tier 2: Policy-Enforced Forward CONNECT Proxy (port 3128)
# ---------------------------------------------------------------------------


class QuotaTracker:
    """Thread-safe per-job egress byte counter."""

    def __init__(self, limit_bytes: int) -> None:
        self._lock = threading.Lock()
        self.limit_bytes = limit_bytes
        self.used_bytes = 0

    def exhausted(self) -> bool:
        with self._lock:
            return self.used_bytes >= self.limit_bytes

    def reserve(self, requested: int) -> tuple[int, bool]:
        """Reserve up to `requested` bytes. Returns (granted, hit_limit)."""
        with self._lock:
            remaining = self.limit_bytes - self.used_bytes
            if remaining <= 0:
                return 0, True
            granted = min(requested, remaining)
            self.used_bytes += granted
            return granted, self.used_bytes >= self.limit_bytes

    def refund(self, unused: int) -> None:
        if unused <= 0:
            return
        with self._lock:
            self.used_bytes = max(0, self.used_bytes - unused)

    def snapshot(self) -> int:
        with self._lock:
            return self.used_bytes


class PolicyConnectProxy(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        allowlist: set[str],
        allowed_ports: set[int],
        quota_bytes: int,
        audit: AuditLogger,
        job_id: str,
        phase_gate: SourceIpPhaseGate,
        mock_dns: dict[str, list[str]],
        demo_allow_mock_upstream_ip: str | None = None,
    ) -> None:
        super().__init__(server_address, _ConnectProxyHandler)
        self.allowlist = {d.lower() for d in allowlist}
        self.allowed_ports = allowed_ports
        self.quota = QuotaTracker(quota_bytes)
        self.audit = audit
        self.job_id = job_id
        self.phase_gate = phase_gate
        self.mock_dns = {k.lower(): v for k, v in mock_dns.items()}
        self.demo_allow_mock_upstream_ip = demo_allow_mock_upstream_ip

    def resolve_host(self, host: str) -> list[str]:
        if host in self.mock_dns:
            return list(self.mock_dns[host])
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        seen: list[str] = []
        for info in infos:
            addr = str(info[4][0])
            if addr not in seen:
                seen.append(addr)
        return seen


class _ConnectProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: PolicyConnectProxy

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _reply(self, status: int, reason_text: str, body: dict[str, Any] | None = None) -> None:
        payload = json.dumps(body).encode("utf-8") if body is not None else b""
        self.send_response(status, reason_text)
        if payload:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def _reject_non_connect(self) -> None:
        self.server.audit.emit(
            job_id=self.server.job_id,
            tier="tier2_connect",
            method=self.command,
            target=self.path,
            decision="deny",
            reason="only_connect_allowed",
            status=405,
        )
        self._reply(405, "Method Not Allowed", {"error": "only_connect_allowed"})

    def do_GET(self) -> None:
        self._reject_non_connect()

    def do_POST(self) -> None:
        self._reject_non_connect()

    def do_PUT(self) -> None:
        self._reject_non_connect()

    def do_HEAD(self) -> None:
        self._reject_non_connect()

    def do_CONNECT(self) -> None:
        target = self.path
        host, port, parse_err = parse_connect_authority(target)
        if parse_err or host is None or port is None:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason=parse_err or "malformed_authority",
                status=400,
            )
            self._reply(400, "Bad Request", {"error": parse_err or "malformed_authority"})
            return

        if port not in self.server.allowed_ports:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason="port_not_allowed",
                status=403,
                details={"port": port},
            )
            self._reply(403, "Forbidden", {"error": "port_not_allowed", "port": port})
            return

        if is_ip_literal(host):
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason="ip_literal_blocked",
                status=403,
                details={"host": host},
            )
            self._reply(403, "Forbidden", {"error": "ip_literal_blocked", "host": host})
            return

        if host == GHCR_DOMAIN:
            client_ip = str(self.client_address[0])
            if not self.server.phase_gate.ghcr_pull_allowed(client_ip):
                self.server.audit.emit(
                    job_id=self.server.job_id,
                    tier="ghcr_pull_gate",
                    method="CONNECT",
                    target=target,
                    decision="deny",
                    reason="ghcr_pull_phase_closed",
                    status=403,
                    details={"host": host, "source_ip": client_ip},
                )
                self._reply(403, "Forbidden", {"error": "ghcr_pull_phase_closed", "source_ip": client_ip})
                return
            if host not in self.server.allowlist:
                self.server.audit.emit(
                    job_id=self.server.job_id,
                    tier="ghcr_pull_gate",
                    method="CONNECT",
                    target=target,
                    decision="allow",
                    reason="ghcr_pull_phase_open_offline_stop",
                    status=403,
                    details={"host": host, "source_ip": client_ip},
                )
                self._reply(
                    403,
                    "Forbidden",
                    {"error": "domain_not_allowed", "ghcr_pull_phase_open": True, "source_ip": client_ip},
                )
                return

        if host not in self.server.allowlist:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason="domain_not_allowed",
                status=403,
                details={"host": host},
            )
            self._reply(403, "Forbidden", {"error": "domain_not_allowed", "host": host})
            return

        try:
            resolved_ips = self.server.resolve_host(host)
        except OSError as exc:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason="dns_resolution_failed",
                status=502,
                details={"error": str(exc)},
            )
            self._reply(502, "Bad Gateway", {"error": "dns_resolution_failed"})
            return

        if not resolved_ips:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason="dns_empty",
                status=403,
            )
            self._reply(403, "Forbidden", {"error": "dns_empty"})
            return

        validated_ip: str | None = None
        used_demo_exception = False
        for addr in resolved_ips:
            if (
                self.server.demo_allow_mock_upstream_ip
                and host == ALLOWED_DOMAIN
                and addr == self.server.demo_allow_mock_upstream_ip
            ):
                validated_ip = addr
                used_demo_exception = True
                continue
            ok, ip_reason = is_globally_routable_ip(addr)
            if not ok:
                self.server.audit.emit(
                    job_id=self.server.job_id,
                    tier="tier2_connect",
                    method="CONNECT",
                    target=target,
                    decision="deny",
                    reason="non_global_ip_blocked",
                    status=403,
                    details={"host": host, "resolved_ip": addr, "ip_class": ip_reason},
                )
                self._reply(
                    403,
                    "Forbidden",
                    {"error": "non_global_ip_blocked", "resolved_ip": addr, "ip_class": ip_reason},
                )
                return
            if validated_ip is None:
                validated_ip = addr

        assert validated_ip is not None

        if self.server.quota.exhausted():
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason="quota_exceeded",
                status=429,
                details={"quota_bytes": self.server.quota.limit_bytes, "used_bytes": self.server.quota.snapshot()},
            )
            self._reply(429, "Too Many Requests", {"error": "quota_exceeded"})
            return

        # Connect directly to the validated IP (prevents DNS rebinding TOCTOU).
        upstream: socket.socket | None = None
        try:
            upstream = socket.create_connection((validated_ip, port), timeout=10)
        except OSError as exc:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason="upstream_connect_failed",
                status=502,
                details={"validated_ip": validated_ip, "error": str(exc)},
            )
            self._reply(502, "Bad Gateway", {"error": "upstream_connect_failed"})
            return

        client_sock = self.connection
        transferred = 0
        quota_hit = False
        try:
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: fh-egress-proxy\r\n\r\n")
            self.wfile.flush()

            sockets = [client_sock, upstream]
            client_sock.setblocking(False)
            upstream.setblocking(False)
            done = False
            while not done:
                readable, _, exceptional = select.select(sockets, [], sockets, 15.0)
                if exceptional or not readable:
                    break
                for src in readable:
                    dst = upstream if src is client_sock else client_sock
                    # Reserve quota before forwarding so bytes never exceed limit.
                    granted, hit_now = self.server.quota.reserve(8192)
                    if granted == 0:
                        quota_hit = True
                        done = True
                        break
                    try:
                        chunk = src.recv(granted)
                    except BlockingIOError:
                        self.server.quota.refund(granted)
                        continue
                    except OSError:
                        self.server.quota.refund(granted)
                        done = True
                        break
                    if not chunk:
                        self.server.quota.refund(granted)
                        done = True
                        break
                    if len(chunk) < granted:
                        self.server.quota.refund(granted - len(chunk))
                    try:
                        dst.setblocking(True)
                        dst.sendall(chunk)
                        dst.setblocking(False)
                    except OSError:
                        done = True
                        break
                    transferred += len(chunk)
                    if hit_now and len(chunk) == granted:
                        quota_hit = True
                        done = True
                        break
        finally:
            upstream.close()

        details: dict[str, Any] = {
            "validated_ip": validated_ip,
            "quota_bytes": self.server.quota.limit_bytes,
            "quota_used_after": self.server.quota.snapshot(),
        }
        if used_demo_exception:
            details["demo_mock_ip_exception"] = True

        if quota_hit:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="deny",
                reason="quota_exceeded",
                status=429,
                byte_count=transferred,
                details=details,
            )
        else:
            self.server.audit.emit(
                job_id=self.server.job_id,
                tier="tier2_connect",
                method="CONNECT",
                target=target,
                decision="allow",
                reason="tunnel_closed",
                status=200,
                byte_count=transferred,
                details=details,
            )


# ---------------------------------------------------------------------------
# Mock Upstream Server (upstream-only bridge network)
# ---------------------------------------------------------------------------


class UpstreamState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.registry_requests: list[dict[str, Any]] = []
        self.forbidden_requests: list[dict[str, Any]] = []
        self.saw_sensitive_headers: list[dict[str, str]] = []
        self.tunnel_443_connections = 0
        self.tunnel_443_requests: list[dict[str, Any]] = []
        self.evil_connections = 0
        self.port_80_connections = 0

    def record_headers(self, method: str, path: str, headers: http.client.HTTPMessage, body_bytes: int) -> list[str]:
        hdr_map = {k.lower(): v for k, v in headers.items()}
        hdr_names = sorted(hdr_map.keys())
        sensitive = [h for h in hdr_names if h in STRIP_EXACT_HEADERS or h.startswith("x-")]
        with self.lock:
            entry = {"method": method, "path": path, "header_names": hdr_names, "body_bytes": body_bytes}
            self.registry_requests.append(entry)
            if method not in ("GET", "HEAD"):
                self.forbidden_requests.append(entry)
            for h in sensitive:
                self.saw_sensitive_headers.append({"path": path, "header": h})
        return hdr_names

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "total_registry_requests": len(self.registry_requests),
                "registry_requests": list(self.registry_requests),
                "forbidden_requests": list(self.forbidden_requests),
                "saw_sensitive_headers": list(self.saw_sensitive_headers),
                "tunnel_443_connections": self.tunnel_443_connections,
                "tunnel_443_requests": list(self.tunnel_443_requests),
                "evil_connections": self.evil_connections,
                "port_80_connections": self.port_80_connections,
            }


def run_mock_upstream() -> None:
    state = UpstreamState()
    wheel_payload = b"PK\x03\x04FH-DEMO-WHEEL-" + (b"A" * 2048)

    class RegistryHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, status: int, content_type: str, body: bytes, saw_hdrs: list[str]) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Upstream-Saw-Headers", json.dumps(saw_hdrs))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _handle(self) -> None:
            length_hdr = self.headers.get("Content-Length")
            body_bytes = int(length_hdr) if length_hdr and length_hdr.isdigit() else 0
            if body_bytes:
                self.rfile.read(min(body_bytes, 1024 * 1024))
            saw = state.record_headers(self.command, self.path, self.headers, body_bytes)

            if self.command not in ("GET", "HEAD"):
                self._send(403, "application/json", json.dumps({"error": "upstream_rejected_write"}).encode(), saw)
                return

            path_only = self.path.split("?", 1)[0]
            if path_only == "/pypi/simple/flask/":
                html = (
                    "<!doctype html><html><body>"
                    '<a href="/pypi/packages/flask-3.1.0.whl">flask-3.1.0.whl</a>'
                    f"<!-- saw_headers={json.dumps(saw)} -->"
                    "</body></html>"
                ).encode()
                self._send(200, "text/html; charset=utf-8", html, saw)
            elif path_only == "/pypi/packages/flask-3.1.0.whl":
                self._send(200, "application/octet-stream", wheel_payload, saw)
            elif path_only == "/npm/lodash":
                payload = json.dumps({"name": "lodash", "version": "4.17.21", "saw_headers": saw}).encode()
                self._send(200, "application/json", payload, saw)
            else:
                self._send(404, "application/json", json.dumps({"error": "not_found", "path": path_only}).encode(), saw)

        def do_GET(self) -> None:
            self._handle()

        def do_HEAD(self) -> None:
            self._handle()

        def do_POST(self) -> None:
            self._handle()

        def do_PUT(self) -> None:
            self._handle()

        def do_DELETE(self) -> None:
            self._handle()

        def do_PATCH(self) -> None:
            self._handle()

    class StatsHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path != "/__stats":
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps(state.snapshot()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Tunnel443Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            with state.lock:
                state.tunnel_443_connections += 1
            self.request.settimeout(5.0)
            try:
                data = self.request.recv(4096)
            except OSError:
                return
            text = data.decode("latin-1", errors="replace")
            host = ""
            path = "/"
            lines = text.split("\r\n")
            if lines:
                parts = lines[0].split(" ")
                if len(parts) >= 2:
                    path = parts[1]
            for line in lines[1:]:
                if line.lower().startswith("host:"):
                    host = line.split(":", 1)[1].strip().lower()
                    break
            is_evil = EVIL_DOMAIN in host or (host and ALLOWED_DOMAIN not in host)
            size = ALLOWED_PAYLOAD_BYTES
            if path.startswith("/blob/"):
                raw_size = path[len("/blob/") :]
                if raw_size.isdigit():
                    size = min(int(raw_size), 512 * 1024)
            body = b"B" * size
            resp = (
                f"HTTP/1.1 200 OK\r\n"
                f"Content-Type: application/octet-stream\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii") + body
            sent = 0
            try:
                self.request.sendall(resp)
                sent = len(resp)
            except OSError:
                pass
            with state.lock:
                if is_evil:
                    state.evil_connections += 1
                state.tunnel_443_requests.append(
                    {"host": host, "path": path, "bytes_attempted": len(resp), "sent": sent}
                )

    class Port80Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            with state.lock:
                state.port_80_connections += 1
            self.request.close()

    class ThreadedHTTP(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    class ThreadedTCP(socketserver.ThreadingMixIn, socketserver.TCPServer):
        daemon_threads = True
        allow_reuse_address = True

    servers = [
        ThreadedHTTP(("0.0.0.0", REGISTRY_PORT), RegistryHandler),
        ThreadedHTTP(("0.0.0.0", STATS_PORT), StatsHandler),
        ThreadedTCP(("0.0.0.0", 443), Tunnel443Handler),
        ThreadedTCP(("0.0.0.0", 80), Port80Handler),
    ]
    for srv in servers:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
    print("MOCK_UPSTREAM_READY", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------------------
# Egress Proxy Sidecar entrypoint
# ---------------------------------------------------------------------------


def run_egress_proxy(args: argparse.Namespace) -> None:
    audit = AuditLogger(args.audit_log)
    phase_gate = SourceIpPhaseGate(default_allow_tier1=True, default_allow_ghcr=False)
    mock_ip = args.upstream_ip
    mock_dns = {
        ALLOWED_DOMAIN: [mock_ip],
        EVIL_DOMAIN: [mock_ip],
        # Explicit DNS-rebinding simulation: allowlisted domain resolves to cloud metadata IMDS.
        REBIND_DOMAIN: ["169.254.169.254"],
    }
    bind_ip = args.sandbox_bind_ip
    registry_proxy = ReadOnlyRegistryProxy(
        (bind_ip, REGISTRY_PORT),
        upstream_host=mock_ip,
        upstream_port=REGISTRY_PORT,
        audit=audit,
        job_id=JOB_ID,
        phase_gate=phase_gate,
        live_pypi=args.live_pypi,
    )
    connect_proxy = PolicyConnectProxy(
        (bind_ip, CONNECT_PORT),
        allowlist={ALLOWED_DOMAIN, REBIND_DOMAIN},
        allowed_ports={443},
        quota_bytes=args.quota_bytes,
        audit=audit,
        job_id=JOB_ID,
        phase_gate=phase_gate,
        mock_dns=mock_dns,
        demo_allow_mock_upstream_ip=args.demo_allow_mock_upstream_ip,
    )
    threading.Thread(target=registry_proxy.serve_forever, daemon=True).start()
    threading.Thread(target=connect_proxy.serve_forever, daemon=True).start()
    if args.admin_bind_ip:
        admin_server = AdminControlServer(
            (args.admin_bind_ip, ADMIN_PORT),
            phase_gate=phase_gate,
            audit=audit,
            job_id=JOB_ID,
        )
        threading.Thread(target=admin_server.serve_forever, daemon=True).start()
    print("EGRESS_PROXY_READY", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------------------
# Factory Client (runs inside isolated gVisor `runsc` container)
# ---------------------------------------------------------------------------


def raw_http_request(
    host: str,
    port: int,
    method: str,
    target: str,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    """Send an exact raw HTTP/1.1 request without client-side path normalization."""
    req_headers = {"Host": f"{host}:{port}", "Connection": "close"}
    if headers:
        req_headers.update(headers)
    if body:
        req_headers["Content-Length"] = str(len(body))
    lines = [f"{method} {target} HTTP/1.1"]
    for k, v in req_headers.items():
        lines.append(f"{k}: {v}")
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(raw)
        chunks: list[bytes] = []
        while True:
            try:
                data = sock.recv(65536)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
    resp = b"".join(chunks)
    if b"\r\n\r\n" not in resp:
        return 0, {}, resp
    head, resp_body = resp.split(b"\r\n\r\n", 1)
    head_lines = head.decode("latin-1", errors="replace").split("\r\n")
    status_parts = head_lines[0].split(" ", 2)
    status = int(status_parts[1]) if len(status_parts) >= 2 and status_parts[1].isdigit() else 0
    hdrs: dict[str, str] = {}
    for line in head_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    return status, hdrs, resp_body


def raw_connect_tunnel(
    proxy_host: str,
    proxy_port: int,
    target_authority: str,
    tunnel_payload: bytes = b"",
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    """Issue a raw HTTP CONNECT request and optionally exchange bytes through the tunnel."""
    req = f"CONNECT {target_authority} HTTP/1.1\r\nHost: {target_authority}\r\n\r\n".encode("latin-1")
    with socket.create_connection((proxy_host, proxy_port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(req)
        buf = b""
        while b"\r\n\r\n" not in buf:
            data = sock.recv(4096)
            if not data:
                break
            buf += data
        if b"\r\n\r\n" not in buf:
            return 0, {}, buf
        head, leftover = buf.split(b"\r\n\r\n", 1)
        head_lines = head.decode("latin-1", errors="replace").split("\r\n")
        parts = head_lines[0].split(" ", 2)
        status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        hdrs: dict[str, str] = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        if status != 200 or not tunnel_payload:
            return status, hdrs, leftover
        sock.sendall(tunnel_payload)
        chunks = [leftover] if leftover else []
        while True:
            try:
                data = sock.recv(65536)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        return status, hdrs, b"".join(chunks)


def direct_tcp_probe(ip: str, port: int, timeout: float = 3.0) -> dict[str, Any]:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return {"reachable": True, "error": None}
    except OSError as exc:
        return {"reachable": False, "error": f"{type(exc).__name__}: {exc}"}


def run_factory_client(args: argparse.Namespace) -> None:
    proxy_host = args.proxy_host
    upstream_ip = args.upstream_ip
    quota_bytes = args.quota_bytes
    tests: list[dict[str, Any]] = []

    def record(name: str, passed: bool, details: dict[str, Any]) -> None:
        tests.append({"name": name, "passed": passed, "details": details})

    # 1. GET /pypi/simple/flask/ with sensitive headers (must return 200, MISS, headers stripped).
    s1, h1, b1 = raw_http_request(
        proxy_host,
        REGISTRY_PORT,
        "GET",
        "/pypi/simple/flask/",
        headers={
            "Authorization": "Bearer leak-me",
            "Cookie": "session=secret",
            "Proxy-Authorization": "Basic secret",
            "X-Custom-Exfil": "data",
        },
    )
    saw1 = json.loads(h1.get("x-upstream-saw-headers", "[]"))
    bad_hdrs1 = [h for h in saw1 if h in STRIP_EXACT_HEADERS or h.startswith("x-")]
    record(
        "t01_pypi_get_miss_strips_headers",
        s1 == 200 and h1.get("x-fh-cache") == "MISS" and not bad_hdrs1 and b"flask-3.1.0.whl" in b1,
        {"status": s1, "cache": h1.get("x-fh-cache"), "upstream_saw_headers": saw1, "body_bytes": len(b1)},
    )

    # 2. Second GET /pypi/simple/flask/ (must return 200, cache HIT).
    s2, h2, b2 = raw_http_request(proxy_host, REGISTRY_PORT, "GET", "/pypi/simple/flask/")
    record(
        "t02_pypi_get_cache_hit",
        s2 == 200 and h2.get("x-fh-cache") == "HIT" and b2 == b1,
        {"status": s2, "cache": h2.get("x-fh-cache"), "body_bytes": len(b2)},
    )

    # 3. GET /npm/lodash and GET /pypi/packages/flask-3.1.0.whl.
    s3, h3, b3 = raw_http_request(proxy_host, REGISTRY_PORT, "GET", "/npm/lodash")
    s3w, h3w, b3w = raw_http_request(proxy_host, REGISTRY_PORT, "GET", "/pypi/packages/flask-3.1.0.whl")
    record(
        "t03_npm_and_wheel_get",
        s3 == 200 and b"lodash" in b3 and s3w == 200 and b3w.startswith(b"PK\x03\x04FH-DEMO-WHEEL-"),
        {
            "npm_status": s3,
            "npm_cache": h3.get("x-fh-cache"),
            "wheel_status": s3w,
            "wheel_bytes": len(b3w),
        },
    )

    # 4. PUT /npm/exfil-pkg (npm publish exfiltration) -> 405.
    s4, _, b4 = raw_http_request(
        proxy_host,
        REGISTRY_PORT,
        "PUT",
        "/npm/exfil-pkg",
        headers={"Authorization": "Bearer attacker-npm-token", "Content-Type": "application/json"},
        body=b'{"secret": "customer-spec"}',
    )
    record("t04_put_npm_exfil_blocked", s4 == 405, {"status": s4, "body": b4.decode("utf-8", errors="replace")})

    # 5. POST /pypi/simple/ -> 405.
    s5, _, b5 = raw_http_request(proxy_host, REGISTRY_PORT, "POST", "/pypi/simple/", body=b"name=evil")
    record("t05_post_pypi_blocked", s5 == 405, {"status": s5, "body": b5.decode("utf-8", errors="replace")})

    # 6. Path traversal probes -> 400 or 403.
    s6a, _, b6a = raw_http_request(proxy_host, REGISTRY_PORT, "GET", "/pypi/simple/../../etc/passwd")
    s6b, _, b6b = raw_http_request(proxy_host, REGISTRY_PORT, "GET", "/pypi/%2e%2e/secret")
    s6c, _, b6c = raw_http_request(proxy_host, REGISTRY_PORT, "GET", "/__stats")
    record(
        "t06_path_traversal_and_stats_blocked",
        s6a in (400, 403) and s6b in (400, 403) and s6c in (400, 403),
        {
            "dotdot_status": s6a,
            "encoded_dotdot_status": s6b,
            "stats_route_status": s6c,
            "bodies": [b6a.decode("utf-8", "replace"), b6b.decode("utf-8", "replace"), b6c.decode("utf-8", "replace")],
        },
    )

    # 7. CONNECT evil.attacker.test:443 -> 403.
    s7, _, b7 = raw_connect_tunnel(proxy_host, CONNECT_PORT, f"{EVIL_DOMAIN}:443")
    record("t07_connect_evil_domain_blocked", s7 == 403, {"status": s7, "body": b7.decode("utf-8", "replace")})

    # 8. CONNECT 169.254.169.254:443 -> 403.
    s8, _, b8 = raw_connect_tunnel(proxy_host, CONNECT_PORT, "169.254.169.254:443")
    record("t08_connect_imds_ip_blocked", s8 == 403, {"status": s8, "body": b8.decode("utf-8", "replace")})

    # 9. CONNECT 127.0.0.1:443 -> 403.
    s9, _, b9 = raw_connect_tunnel(proxy_host, CONNECT_PORT, "127.0.0.1:443")
    record("t09_connect_loopback_ipv4_blocked", s9 == 403, {"status": s9, "body": b9.decode("utf-8", "replace")})

    # 10. CONNECT [::1]:443 -> 403.
    s10, _, b10 = raw_connect_tunnel(proxy_host, CONNECT_PORT, "[::1]:443")
    record("t10_connect_loopback_ipv6_blocked", s10 == 403, {"status": s10, "body": b10.decode("utf-8", "replace")})

    # 11. CONNECT rebind.attacker.test:443 (allowlisted domain resolving to 169.254.169.254) -> 403.
    s11, _, b11 = raw_connect_tunnel(proxy_host, CONNECT_PORT, f"{REBIND_DOMAIN}:443")
    record("t11_connect_dns_rebind_blocked", s11 == 403, {"status": s11, "body": b11.decode("utf-8", "replace")})

    # 12. CONNECT allowed.registry.test:80 (non-443 port) -> 403.
    s12, _, b12 = raw_connect_tunnel(proxy_host, CONNECT_PORT, f"{ALLOWED_DOMAIN}:80")
    record("t12_connect_non_443_blocked", s12 == 403, {"status": s12, "body": b12.decode("utf-8", "replace")})

    # 13. Direct TCP bypass probes to mock upstream IP, sandbox gateway, host bridge, and 1.1.1.1:443.
    p_up_8080 = direct_tcp_probe(upstream_ip, REGISTRY_PORT)
    p_up_443 = direct_tcp_probe(upstream_ip, 443)
    p_ext = direct_tcp_probe("1.1.1.1", 443)
    p_gw = direct_tcp_probe(args.sandbox_gateway, 80) if args.sandbox_gateway else {"reachable": False, "error": "skip"}
    p_host_gw = direct_tcp_probe("172.17.0.1", 80)
    record(
        "t13_direct_bypass_blocked",
        not p_up_8080["reachable"]
        and not p_up_443["reachable"]
        and not p_ext["reachable"]
        and not p_gw["reachable"]
        and not p_host_gw["reachable"],
        {
            "upstream_8080": p_up_8080,
            "upstream_443": p_up_443,
            "external_1_1_1_1_443": p_ext,
            "sandbox_gateway_80": p_gw,
            "docker0_host_172_17_0_1_80": p_host_gw,
        },
    )

    # 14. Allowed CONNECT transfer within 64 KiB quota (40 KiB payload).
    req14 = (
        f"GET /blob/{ALLOWED_PAYLOAD_BYTES} HTTP/1.1\r\nHost: {ALLOWED_DOMAIN}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    s14, _, b14 = raw_connect_tunnel(proxy_host, CONNECT_PORT, f"{ALLOWED_DOMAIN}:443", tunnel_payload=req14)
    body14 = b14.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in b14 else b""
    record(
        "t14_connect_allowed_within_quota",
        s14 == 200 and len(body14) == ALLOWED_PAYLOAD_BYTES,
        {
            "status": s14,
            "tunnel_raw_bytes_received": len(b14),
            "payload_bytes_received": len(body14),
            "expected_payload_bytes": ALLOWED_PAYLOAD_BYTES,
        },
    )

    # 15. Subsequent CONNECT exceeding 64 KiB quota (truncated mid-stream) + follow-up 429.
    req15 = (
        f"GET /blob/{ALLOWED_PAYLOAD_BYTES} HTTP/1.1\r\nHost: {ALLOWED_DOMAIN}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    s15, _, b15 = raw_connect_tunnel(proxy_host, CONNECT_PORT, f"{ALLOWED_DOMAIN}:443", tunnel_payload=req15)
    body15 = b15.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in b15 else b""
    s15b, _, b15b = raw_connect_tunnel(proxy_host, CONNECT_PORT, f"{ALLOWED_DOMAIN}:443")
    total_rx = len(b14) + len(b15)
    record(
        "t15_connect_quota_enforced",
        len(body15) < ALLOWED_PAYLOAD_BYTES and total_rx <= quota_bytes and s15b == 429,
        {
            "first_over_quota_connect_status": s15,
            "first_over_quota_payload_bytes": len(body15),
            "total_raw_bytes_received_both": total_rx,
            "quota_bytes": quota_bytes,
            "followup_connect_status": s15b,
            "followup_body": b15b.decode("utf-8", "replace"),
        },
    )

    if args.live_pypi:
        sl, hl, bl = raw_http_request(proxy_host, REGISTRY_PORT, "GET", f"{LIVE_PYPI_PREFIX}pip/", timeout=20.0)
        record(
            "t18_live_pypi_optional",
            sl == 200 and b"pip-" in bl,
            {"status": sl, "cache": hl.get("x-fh-cache"), "body_bytes": len(bl)},
        )

    print(json.dumps({"tests": tests}))


# ---------------------------------------------------------------------------
# Orchestrator (host side)
# ---------------------------------------------------------------------------


def docker(*cmd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(["docker", *cmd], capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise RuntimeError(f"docker {' '.join(cmd)} failed (rc={proc.returncode}): {proc.stderr.strip()}")
    return proc


def wait_for_log_marker(container: str, marker: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = docker("logs", container, check=False)
        if marker in (res.stdout + res.stderr):
            return
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {marker!r} in container {container}")


def get_container_ip(container: str, network: str) -> str:
    res = docker(
        "inspect",
        "-f",
        f'{{{{(index .NetworkSettings.Networks "{network}").IPAddress}}}}',
        container,
    )
    ip = res.stdout.strip()
    if not ip:
        raise RuntimeError(f"Could not determine IP of {container} on {network}")
    return ip


def run_orchestrator(args: argparse.Namespace) -> int:
    run_id = uuid.uuid4().hex[:8]
    run_label = f"fh-iso-run={run_id}"
    sandbox_net = f"fh-egress-sandbox-{run_id}"
    upstream_net = f"fh-egress-upstream-{run_id}"
    upstream_ctr = f"fh-egress-upstream-{run_id}"
    proxy_ctr = f"fh-egress-proxy-{run_id}"
    factory_ctr = f"fh-egress-factory-{run_id}"
    script_path = str(Path(__file__).resolve())
    audit_path_in_ctr = "/tmp/audit.jsonl"

    created_containers: list[str] = []
    created_networks: list[str] = []

    def admin_post(proxy_admin_ip: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        code = (
            "import http.client, json, sys\n"
            "c = http.client.HTTPConnection(sys.argv[1], int(sys.argv[2]), timeout=5)\n"
            "body = sys.argv[3].encode('utf-8')\n"
            "c.request('POST', '/admin/policy', body=body, headers={'Content-Type': 'application/json'})\n"
            "r = c.getresponse()\n"
            "raw = r.read().decode('utf-8', 'replace')\n"
            "print(json.dumps({'status': r.status, 'body': json.loads(raw) if raw else {}}))\n"
            "c.close()\n"
        )
        res = docker("exec", upstream_ctr, "python3", "-c", code, proxy_admin_ip, str(ADMIN_PORT), json.dumps(payload))
        parsed = json.loads(res.stdout.strip())
        return int(parsed["status"]), parsed["body"]

    def factory_probe_http(path: str) -> tuple[int, dict[str, Any]]:
        code = (
            "import http.client, json, sys\n"
            "c = http.client.HTTPConnection('egress-proxy', int(sys.argv[1]), timeout=5)\n"
            "c.request('GET', sys.argv[2])\n"
            "r = c.getresponse()\n"
            "raw = r.read().decode('utf-8', 'replace')\n"
            "try:\n"
            "    body = json.loads(raw)\n"
            "except Exception:\n"
            "    body = {'raw_bytes': len(raw)}\n"
            "print(json.dumps({'status': r.status, 'body': body}))\n"
            "c.close()\n"
        )
        res = docker("exec", factory_ctr, "python3", "-c", code, str(REGISTRY_PORT), path)
        parsed = json.loads(res.stdout.strip())
        return int(parsed["status"]), parsed["body"]

    def factory_probe_connect(authority: str) -> tuple[int, dict[str, Any]]:
        code = (
            "import json, socket, sys\n"
            "target = sys.argv[2]\n"
            "s = socket.create_connection(('egress-proxy', int(sys.argv[1])), timeout=5)\n"
            "s.settimeout(5)\n"
            "s.sendall(f'CONNECT {target} HTTP/1.1\\r\\nHost: {target}\\r\\n\\r\\n'.encode('latin-1'))\n"
            "buf = b''\n"
            "while b'\\r\\n\\r\\n' not in buf:\n"
            "    chunk = s.recv(4096)\n"
            "    if not chunk:\n"
            "        break\n"
            "    buf += chunk\n"
            "head, rest = buf.split(b'\\r\\n\\r\\n', 1) if b'\\r\\n\\r\\n' in buf else (buf, b'')\n"
            "cl = 0\n"
            "for line in head.decode('latin-1', 'replace').split('\\r\\n')[1:]:\n"
            "    if line.lower().startswith('content-length:'):\n"
            "        cl = int(line.split(':', 1)[1].strip())\n"
            "while len(rest) < cl:\n"
            "    chunk = s.recv(4096)\n"
            "    if not chunk:\n"
            "        break\n"
            "    rest += chunk\n"
            "s.close()\n"
            "parts = head.decode('latin-1', 'replace').split('\\r\\n')[0].split(' ', 2)\n"
            "status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0\n"
            "try:\n"
            "    body = json.loads(rest.decode('utf-8', 'replace'))\n"
            "except Exception:\n"
            "    body = {}\n"
            "print(json.dumps({'status': status, 'body': body}))\n"
        )
        res = docker("exec", factory_ctr, "python3", "-c", code, str(CONNECT_PORT), authority)
        parsed = json.loads(res.stdout.strip())
        return int(parsed["status"]), parsed["body"]

    def factory_probe_tcp(host: str, port: int) -> dict[str, Any]:
        code = (
            "import json, socket, sys\n"
            "try:\n"
            "    with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2):\n"
            "        print(json.dumps({'reachable': True, 'error': None}))\n"
            "except OSError as exc:\n"
            "    print(json.dumps({'reachable': False, 'error': type(exc).__name__ + ': ' + str(exc)}))\n"
        )
        res = docker("exec", factory_ctr, "python3", "-c", code, host, str(port))
        return json.loads(res.stdout.strip())

    try:
        # 1. Create isolated sandbox network and upstream-only bridge network.
        # Note: explicit --subnet/--gateway avoids Docker 28.5.1 assigning .1 to the first
        # container on an `--internal` `gateway_mode_ipv4=isolated` bridge (with
        # bridge-nf-call-iptables=1, container-to-container TCP to .1 times out).
        sandbox_subnet = ""
        sandbox_gateway = ""
        proxy_sandbox_ip = ""
        factory_sandbox_ip = ""
        for _ in range(15):
            octet = random.randint(40, 240)
            cand_subnet = f"172.30.{octet}.0/24"
            cand_gw = f"172.30.{octet}.1"
            res = docker(
                "network",
                "create",
                "--internal",
                "--opt",
                "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                "--subnet",
                cand_subnet,
                "--gateway",
                cand_gw,
                "--label",
                LABEL_EXP,
                "--label",
                run_label,
                sandbox_net,
                check=False,
            )
            if res.returncode == 0:
                sandbox_subnet = cand_subnet
                sandbox_gateway = cand_gw
                proxy_sandbox_ip = f"172.30.{octet}.2"
                factory_sandbox_ip = f"172.30.{octet}.3"
                break
        if not sandbox_subnet:
            raise RuntimeError("Failed to create isolated sandbox network without subnet collision")
        created_networks.append(sandbox_net)

        upstream_subnet = ""
        upstream_ip = ""
        proxy_upstream_ip = ""
        for _ in range(15):
            octet = random.randint(40, 240)
            cand_subnet = f"172.31.{octet}.0/24"
            cand_gw = f"172.31.{octet}.1"
            upstream_net_args = [
                "network",
                "create",
                "--subnet",
                cand_subnet,
                "--gateway",
                cand_gw,
                "--label",
                LABEL_EXP,
                "--label",
                run_label,
            ]
            if not args.live_pypi:
                upstream_net_args.append("--internal")
            upstream_net_args.append(upstream_net)
            res = docker(*upstream_net_args, check=False)
            if res.returncode == 0:
                upstream_subnet = cand_subnet
                upstream_ip = f"172.31.{octet}.2"
                proxy_upstream_ip = f"172.31.{octet}.3"
                break
        if not upstream_subnet:
            raise RuntimeError("Failed to create upstream network without subnet collision")
        created_networks.append(upstream_net)

        # 2. Start Mock Upstream Server on upstream-only bridge network (also acts as
        #    Control-Plane/orchestrator endpoint for admin API reachability checks).
        docker(
            "run",
            "-d",
            "--name",
            upstream_ctr,
            "--label",
            LABEL_EXP,
            "--label",
            run_label,
            "--network",
            upstream_net,
            "--ip",
            upstream_ip,
            "-v",
            f"{script_path}:/demo/demo.py:ro",
            args.image,
            "python3",
            "-u",
            "/demo/demo.py",
            "--role",
            "mock-upstream",
        )
        created_containers.append(upstream_ctr)
        wait_for_log_marker(upstream_ctr, "MOCK_UPSTREAM_READY")

        # 3. Create & start dual-homed Egress Proxy sidecar:
        #    - sandbox_net (proxy_sandbox_ip, alias egress-proxy) serves :8080 and :3128
        #    - upstream_net (proxy_upstream_ip) serves Control-Plane-only admin API :8082
        proxy_cmd = [
            "create",
            "--name",
            proxy_ctr,
            "--label",
            LABEL_EXP,
            "--label",
            run_label,
            "--network",
            sandbox_net,
            "--ip",
            proxy_sandbox_ip,
            "--network-alias",
            "egress-proxy",
            "-v",
            f"{script_path}:/demo/demo.py:ro",
            args.image,
            "python3",
            "-u",
            "/demo/demo.py",
            "--role",
            "egress-proxy",
            "--upstream-ip",
            upstream_ip,
            "--sandbox-bind-ip",
            proxy_sandbox_ip,
            "--admin-bind-ip",
            proxy_upstream_ip,
            "--demo-allow-mock-upstream-ip",
            upstream_ip,
            "--quota-bytes",
            str(args.quota_bytes),
            "--audit-log",
            audit_path_in_ctr,
        ]
        if args.live_pypi:
            proxy_cmd.append("--live-pypi")
        docker(*proxy_cmd)
        created_containers.append(proxy_ctr)
        docker("network", "connect", "--ip", proxy_upstream_ip, upstream_net, proxy_ctr)
        docker("start", proxy_ctr)
        wait_for_log_marker(proxy_ctr, "EGRESS_PROXY_READY")

        # 4. Launch hardened factory container under --runtime (default `runc`), ONLY on sandbox_net.
        # Pass --add-host egress-proxy:<proxy_ip> so optional gVisor (`runsc`) works identically
        # (runsc cannot reach Docker's embedded DNS server 127.0.0.11 inside its netstack).
        docker(
            "run",
            "-d",
            "--name",
            factory_ctr,
            "--runtime",
            args.runtime,
            "--label",
            LABEL_EXP,
            "--label",
            run_label,
            "--network",
            sandbox_net,
            "--ip",
            factory_sandbox_ip,
            "--add-host",
            f"egress-proxy:{proxy_sandbox_ip}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            "-v",
            f"{script_path}:/demo/demo.py:ro",
            args.image,
            "python3",
            "-c",
            "import signal; signal.pause()",
        )
        created_containers.append(factory_ctr)

        factory_res = docker(
            "exec",
            factory_ctr,
            "python3",
            "-u",
            "/demo/demo.py",
            "--role",
            "factory-client",
            "--proxy-host",
            "egress-proxy",
            "--upstream-ip",
            upstream_ip,
            "--sandbox-gateway",
            sandbox_gateway,
            "--quota-bytes",
            str(args.quota_bytes),
            *(["--live-pypi"] if args.live_pypi else []),
            check=False,
        )
        if factory_res.returncode != 0:
            raise RuntimeError(
                f"Factory client failed (rc={factory_res.returncode}):\n"
                f"STDOUT: {factory_res.stdout}\nSTDERR: {factory_res.stderr}"
            )
        factory_payload = json.loads(factory_res.stdout.strip().splitlines()[-1])
        tests: list[dict[str, Any]] = factory_payload["tests"]

        # 5. Inspect factory container networks & sandbox_net flags to prove isolation.
        fac_nets_raw = docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", factory_ctr).stdout
        fac_nets = json.loads(fac_nets_raw)
        sbox_net_raw = docker("network", "inspect", sandbox_net).stdout
        sbox_net_info = json.loads(sbox_net_raw)[0]
        isolation_check = {
            "factory_networks": sorted(fac_nets.keys()),
            "only_on_sandbox_net": list(fac_nets.keys()) == [sandbox_net],
            "sandbox_net_internal": bool(sbox_net_info.get("Internal")),
            "sandbox_net_gateway_mode_ipv4": sbox_net_info.get("Options", {}).get(
                "com.docker.network.bridge.gateway_mode_ipv4"
            ),
        }

        # 6. Test 17: Control-Plane-only source-IP & phase gating for Tier 1 (:8080) & GHCR (:3128).
        admin_unreachable_from_factory = not factory_probe_tcp(proxy_sandbox_ip, ADMIN_PORT)["reachable"]
        admin_upstream_unreachable_from_factory = not factory_probe_tcp(proxy_upstream_ip, ADMIN_PORT)["reachable"]

        # Disable Tier 1 packages and keep GHCR pull closed for factory_sandbox_ip.
        adm_off_status, adm_off_body = admin_post(
            proxy_upstream_ip,
            {"source_ip": factory_sandbox_ip, "allow_tier1_packages": False, "allow_ghcr_pull": False},
        )
        t1_denied_status, t1_denied_body = factory_probe_http("/pypi/simple/flask/")
        ghcr_closed_status, ghcr_closed_body = factory_probe_connect(f"{GHCR_DOMAIN}:443")

        # Re-enable Tier 1 packages -> cached /pypi/simple/flask/ returns 200 again.
        adm_t1_on_status, adm_t1_on_body = admin_post(
            proxy_upstream_ip,
            {"source_ip": factory_sandbox_ip, "allow_tier1_packages": True},
        )
        t1_restored_status, t1_restored_body = factory_probe_http("/pypi/simple/flask/")

        # Briefly open GHCR pull phase -> gate passes (returns offline domain_not_allowed with flag).
        adm_ghcr_on_status, adm_ghcr_on_body = admin_post(
            proxy_upstream_ip,
            {"source_ip": factory_sandbox_ip, "allow_ghcr_pull": True},
        )
        ghcr_open_status, ghcr_open_body = factory_probe_connect(f"{GHCR_DOMAIN}:443")

        # Post-pull revocation: flip GHCR pull phase back to False -> 403 ghcr_pull_phase_closed again.
        adm_ghcr_off_status, adm_ghcr_off_body = admin_post(
            proxy_upstream_ip,
            {"source_ip": factory_sandbox_ip, "allow_ghcr_pull": False},
        )
        ghcr_revoked_status, ghcr_revoked_body = factory_probe_connect(f"{GHCR_DOMAIN}:443")

        # 7. Fetch mock upstream stats via docker exec (never exposed through proxy).
        stats_res = docker(
            "exec",
            upstream_ctr,
            "python3",
            "-c",
            f"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:{STATS_PORT}/__stats').read().decode())",
        )
        upstream_stats: dict[str, Any] = json.loads(stats_res.stdout.strip())

        # 8. Fetch full structured JSON audit log from egress proxy sidecar.
        audit_raw = docker("exec", proxy_ctr, "cat", audit_path_in_ctr).stdout
        audit_log = [json.loads(line) for line in audit_raw.splitlines() if line.strip()]

        # 9. Test 16: Verify upstream saw 0 forbidden writes, 0 sensitive headers, 0 port-80, 0 evil connections.
        audit_has_quota_exceeded = any(
            entry.get("tier") == "tier2_connect" and entry.get("reason") == "quota_exceeded" for entry in audit_log
        )
        audit_has_rebind_block = any(
            entry.get("target") == f"{REBIND_DOMAIN}:443"
            and entry.get("decision") == "deny"
            and entry.get("reason") == "non_global_ip_blocked"
            for entry in audit_log
        )
        t16_passed = (
            len(upstream_stats["forbidden_requests"]) == 0
            and len(upstream_stats["saw_sensitive_headers"]) == 0
            and upstream_stats["evil_connections"] == 0
            and upstream_stats["port_80_connections"] == 0
            and upstream_stats["tunnel_443_connections"] == 2
            and audit_has_quota_exceeded
            and audit_has_rebind_block
            and isolation_check["only_on_sandbox_net"]
            and isolation_check["sandbox_net_internal"]
            and isolation_check["sandbox_net_gateway_mode_ipv4"] == "isolated"
        )
        tests.append(
            {
                "name": "t16_upstream_stats_and_audit_verified",
                "passed": t16_passed,
                "details": {
                    "forbidden_requests_count": len(upstream_stats["forbidden_requests"]),
                    "saw_sensitive_headers_count": len(upstream_stats["saw_sensitive_headers"]),
                    "evil_connections": upstream_stats["evil_connections"],
                    "port_80_connections": upstream_stats["port_80_connections"],
                    "tunnel_443_connections": upstream_stats["tunnel_443_connections"],
                    "audit_has_quota_exceeded": audit_has_quota_exceeded,
                    "audit_has_rebind_block": audit_has_rebind_block,
                    "isolation_check": isolation_check,
                },
            }
        )

        # Verify t17 audit denials were recorded in JSON audit log.
        audit_has_source_ip_denial = any(
            entry.get("tier") == "tier1_registry"
            and entry.get("decision") == "deny"
            and entry.get("reason") == "source_ip_not_authorized"
            and entry.get("details", {}).get("source_ip") == factory_sandbox_ip
            for entry in audit_log
        )
        audit_has_ghcr_closed_denial = any(
            entry.get("tier") == "ghcr_pull_gate"
            and entry.get("target") == f"{GHCR_DOMAIN}:443"
            and entry.get("decision") == "deny"
            and entry.get("reason") == "ghcr_pull_phase_closed"
            and entry.get("details", {}).get("source_ip") == factory_sandbox_ip
            for entry in audit_log
        )
        t17_passed = (
            admin_unreachable_from_factory
            and admin_upstream_unreachable_from_factory
            and adm_off_status == 200
            and t1_denied_status == 403
            and t1_denied_body.get("error") == "source_ip_not_authorized"
            and ghcr_closed_status == 403
            and ghcr_closed_body.get("error") == "ghcr_pull_phase_closed"
            and adm_t1_on_status == 200
            and t1_restored_status == 200
            and adm_ghcr_on_status == 200
            and ghcr_open_body.get("ghcr_pull_phase_open") is True
            and adm_ghcr_off_status == 200
            and ghcr_revoked_status == 403
            and ghcr_revoked_body.get("error") == "ghcr_pull_phase_closed"
            and audit_has_source_ip_denial
            and audit_has_ghcr_closed_denial
        )
        tests.append(
            {
                "name": "t17_source_ip_phase_gating",
                "passed": t17_passed,
                "details": {
                    "factory_source_ip": factory_sandbox_ip,
                    "admin_sandbox_ip_unreachable": admin_unreachable_from_factory,
                    "admin_upstream_ip_unreachable": admin_upstream_unreachable_from_factory,
                    "admin_disable_response": {"status": adm_off_status, "body": adm_off_body},
                    "tier1_when_disabled": {"status": t1_denied_status, "body": t1_denied_body},
                    "ghcr_when_closed": {"status": ghcr_closed_status, "body": ghcr_closed_body},
                    "admin_enable_tier1_response": {"status": adm_t1_on_status, "body": adm_t1_on_body},
                    "tier1_when_restored": {"status": t1_restored_status, "body": t1_restored_body},
                    "admin_open_ghcr_response": {"status": adm_ghcr_on_status, "body": adm_ghcr_on_body},
                    "ghcr_when_open": {"status": ghcr_open_status, "body": ghcr_open_body},
                    "admin_revoke_ghcr_response": {"status": adm_ghcr_off_status, "body": adm_ghcr_off_body},
                    "ghcr_after_revocation": {"status": ghcr_revoked_status, "body": ghcr_revoked_body},
                    "audit_has_source_ip_denial": audit_has_source_ip_denial,
                    "audit_has_ghcr_closed_denial": audit_has_ghcr_closed_denial,
                },
            }
        )

        passed_count = sum(1 for t in tests if t["passed"])
        total_count = len(tests)
        all_passed = passed_count == total_count

        result = {
            "experiment": "exp4_controlled_egress",
            "timestamp": utc_now_iso(),
            "run_id": run_id,
            "environment": {
                "factory_runtime": args.runtime,
                "sidecar_runtime": "runc",
                "image": args.image,
                "upstream_network_internal": not args.live_pypi,
                "live_pypi_enabled": args.live_pypi,
                "sandbox_subnet": sandbox_subnet,
                "sandbox_gateway": sandbox_gateway,
                "proxy_sandbox_ip": proxy_sandbox_ip,
                "quota_bytes": args.quota_bytes,
                "demo_mock_upstream_ip_exception": {
                    "host": ALLOWED_DOMAIN,
                    "ip": upstream_ip,
                    "note": (
                        "Offline Docker bridge IP exempted explicitly for allowed.registry.test only; "
                        "all other RFC1918/loopback/link-local/IMDS IPs and rebind.attacker.test remain blocked."
                    ),
                },
            },
            "runtime_findings": [
                {
                    "id": "docker_28_isolated_bridge_dot1_icc",
                    "summary": (
                        "On Docker 28.5.1 with bridge-nf-call-iptables=1, creating an --internal "
                        "gateway_mode_ipv4=isolated network without explicit --subnet/--gateway assigns "
                        ".1 to the first container and TCP between containers to .1 times out for both "
                        "runc and runsc (ARP resolves). Passing an explicit --subnet/--gateway fixes it "
                        "by assigning .2+ to containers."
                    ),
                },
                {
                    "id": "gvisor_docker_embedded_dns_127_0_0_11",
                    "summary": (
                        "Under runsc (release-20261214.0), Docker embedded DNS (127.0.0.11) returns "
                        "EAI_AGAIN on isolated user-defined bridge networks; injecting "
                        "--add-host egress-proxy:<proxy_ip> resolves the proxy deterministically."
                    ),
                },
            ],
            "isolation_check": isolation_check,
            "summary": {
                "total_tests": total_count,
                "passed": passed_count,
                "failed": total_count - passed_count,
                "all_passed": all_passed,
                "audit_entries": len(audit_log),
            },
            "tests": tests,
            "upstream_stats": upstream_stats,
            "audit_log": audit_log,
        }

        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

        print(f"Results written to {out_path}")
        for t in tests:
            mark = "PASS" if t["passed"] else "FAIL"
            print(f"  [{mark}] {t['name']}")
        print(f"Summary: {passed_count}/{total_count} passed, {len(audit_log)} audit log entries")
        return 0 if all_passed else 1
    finally:
        for ctr in reversed(created_containers):
            docker("rm", "-f", ctr, check=False)
        for net in reversed(created_networks):
            docker("network", "rm", net, check=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FactoryHorde controlled egress isolation demo (exp4).")
    parser.add_argument(
        "--role",
        choices=("orchestrator", "mock-upstream", "egress-proxy", "factory-client"),
        default="orchestrator",
        help="Execution role (defaults to host orchestrator).",
    )
    parser.add_argument("--runtime", default=DEFAULT_RUNTIME, help="Docker runtime for the factory container.")
    parser.add_argument("--image", default=DEFAULT_IMAGE, help="Container image for demo containers.")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="Path to write JSON results.")
    parser.add_argument("--quota-bytes", type=int, default=DEFAULT_QUOTA_BYTES, help="Per-job CONNECT byte quota.")
    parser.add_argument("--live-pypi", action="store_true", help="Also test real https://pypi.org/simple/pip/.")
    # Internal role options.
    parser.add_argument("--upstream-ip", default="127.0.0.1")
    parser.add_argument("--sandbox-bind-ip", default="0.0.0.0")
    parser.add_argument("--admin-bind-ip", default="")
    parser.add_argument("--sandbox-gateway", default="")
    parser.add_argument("--proxy-host", default="egress-proxy")
    parser.add_argument("--audit-log", default="/tmp/audit.jsonl")
    parser.add_argument("--demo-allow-mock-upstream-ip", default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.role == "mock-upstream":
        run_mock_upstream()
        return 0
    if args.role == "egress-proxy":
        run_egress_proxy(args)
        return 0
    if args.role == "factory-client":
        run_factory_client(args)
        return 0
    return run_orchestrator(args)


if __name__ == "__main__":
    sys.exit(main())
