#!/usr/bin/env python3
"""Experiment 3 Demo: Linode VPC + Source-IP Authenticated Credential Gateway.

Demonstrates the finalized FactoryHorde credential isolation architecture:
  - Credential Gateway (dedicated container simulating the Control Plane /
    VPC gateway host): holds all real upstream secrets and an ADMIN_TOKEN.
    Serves:
      * HTTPS :8444 bound strictly to the VPC interface (`vpc_net`).
        Authenticates every worker solely by its VPC source IP against an
        in-memory lease store (`WorkerLeaseStore`), enforces route ACL profiles
        (`TURN`, `BUILD_OPENROUTER`), strips `x-api-key`, `Authorization`, and
        `oauth-*` beta headers, overrides Pixabay `key=` and `User-Agent`,
        enforces `max_requests` (429) and hard `expires_at` TTL (403
        `lease_expired`), and rejects unleased IPs (403 `no_active_lease`).
      * HTTP :8443 Admin API bound strictly to the admin interface (`admin_net`,
        unreachable from workers and factories). Requires
        `Authorization: Bearer <ADMIN_TOKEN>` (401 otherwise) and exposes
        `PUT /admin/workers/{ip}`, `DELETE /admin/workers/{ip}`, and
        `GET /healthz`.
  - Mock Upstream Provider (container on `admin_net` only): simulates
    OpenRouter (`/api/v1/messages`, `/api/v1/images`), Anthropic
    (`/v1/messages`), and Pixabay (`/api/`). Echoes back received headers and
    query params so tests verify secret injection and header stripping.
  - Keyless Relays A & B (`python:3.14-slim`): mount ONLY public `cert.pem`
    (`:ro`). Hold ZERO API keys, ZERO admin tokens, and ZERO job awareness.
    Dual-homed on their job's `--internal` `gateway_mode_ipv4=isolated` network
    (alias `inference-proxy:8080`) and `vpc_net`. Forward plain HTTP from the
    factory over TLS to `https://<gateway_vpc_ip>:8444`.
  - Worker C (`python:3.14-slim`): attached only to `vpc_net` (`.12`) with
    public `cert.pem` (`:ro`) to verify unleased rejection, cross-worker IP
    isolation, and automatic TTL expiration.
  - Factories A & B (`python:3.14-slim`, default `--runtime runc`; `--runtime
    runsc` remains optional): each sits ONLY on its own `--internal`
    `gateway_mode_ipv4=isolated` Docker network and talks only to
    `http://inference-proxy:8080`.

Standard library only (plus host `/usr/bin/openssl` for the ephemeral TLS
certificate). All Docker resources carry label `fh-iso-exp=keyless` plus a
per-run ID and are unconditionally cleaned up in `try/finally`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import http.client
import ipaddress
import json
import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EXP_LABEL = "fh-iso-exp=keyless"
CONTAINER_IMAGE = "python:3.14-slim"
ISOLATED_GATEWAY_OPT = "com.docker.network.bridge.gateway_mode_ipv4=isolated"

RUNNER_OPENROUTER_SECRET = "sk-or-v1-RUNNER-MASTER-SECRET"
CUSTOMER_B_OPENROUTER_SECRET = "sk-or-v1-CUSTOMER-B-SECRET"
PIXABAY_MASTER_SECRET = "pixabay-MASTER-SECRET"
STOCK_USER_AGENT = "FactoryHorde runner (stock photos for a website build)"

VPC_GATEWAY_PORT = 8444
ADMIN_PORT = 8443
UPSTREAM_PORT = 9000
RELAY_PORT = 8080
DEFAULT_OUTPUT = "reports/runner-isolation/experiments/results/exp3_results.json"

# ---------------------------------------------------------------------------
# Container scripts (run inside python:3.14-slim, stdlib only)
# ---------------------------------------------------------------------------

MOCK_UPSTREAM_SCRIPT = r"""
import http.server
import json
import signal
import sys
import threading
import urllib.parse

BIND_IP = sys.argv[1]
PORT = int(sys.argv[2])

LOCK = threading.Lock()
CALLS = []


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _respond(self):
        parsed = urllib.parse.urlsplit(self.path)
        if self.command == "GET" and parsed.path == "/__stats":
            with LOCK:
                snap = {"count": len(CALLS), "calls": list(CALLS)}
            self._send_json(200, snap)
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        raw_body = self.rfile.read(length) if length > 0 else b""
        query_params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        echo = {
            "upstream_endpoint": f"{self.command} {parsed.path}",
            "method": self.command,
            "path": parsed.path,
            "raw_path_and_query": self.path,
            "query_params": query_params,
            "key_param": query_params.get("key"),
            "authorization": self.headers.get("Authorization"),
            "x_api_key": self.headers.get("x-api-key"),
            "anthropic_beta": self.headers.get("anthropic-beta"),
            "user_agent": self.headers.get("User-Agent"),
            "body_len": len(raw_body),
        }
        with LOCK:
            CALLS.append(echo)

        valid_routes = {
            ("POST", "/api/v1/messages"),
            ("POST", "/api/v1/images"),
            ("POST", "/v1/messages"),
            ("GET", "/api/"),
        }
        is_prefix_msg = self.command == "POST" and (
            parsed.path.startswith("/api/v1/messages") or parsed.path.startswith("/v1/messages")
        )
        if (self.command, parsed.path) not in valid_routes and not is_prefix_msg:
            self._send_json(404, {"error": "mock upstream unknown route", "echo": echo})
        else:
            self._send_json(200, {"ok": True, "echo": echo})

    def do_GET(self):
        self._respond()

    def do_POST(self):
        self._respond()


class ReusableServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    stop_event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())

    httpd = ReusableServer((BIND_IP, PORT), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    print(f"fh-upstream-ready bind={BIND_IP}:{PORT}", flush=True)
    stop_event.wait()
    httpd.shutdown()


if __name__ == "__main__":
    main()
"""

GATEWAY_SCRIPT = r"""
import http.client
import http.server
import json
import os
import re
import secrets
import signal
import ssl
import sys
import threading
import time
import urllib.parse

VPC_BIND_IP = sys.argv[1]
VPC_PORT = int(sys.argv[2])
ADMIN_BIND_IP = sys.argv[3]
ADMIN_PORT = int(sys.argv[4])
UPSTREAM_HOST = sys.argv[5]
UPSTREAM_PORT = int(sys.argv[6])
CERT_PATH = sys.argv[7]
KEY_PATH = sys.argv[8]

ADMIN_TOKEN = os.environ["ADMIN_TOKEN"]
OAUTH_BETA_RE = re.compile(r"oauth-[0-9-]+")
STOCK_USER_AGENT = "FactoryHorde runner (stock photos for a website build)"

HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})

ROUTE_PROFILES = {
    "TURN": (("POST", "/v1/messages", True),),
    "BUILD_OPENROUTER": (
        ("POST", "/v1/messages", True),
        ("POST", "/v1/images", False),
        ("GET", "/stock/pixabay/api/", False),
    ),
}


def strip_oauth_betas(value):
    if not value:
        return None
    kept = []
    for part in value.split(","):
        p = part.strip()
        if p and not OAUTH_BETA_RE.fullmatch(p):
            kept.append(p)
    return ",".join(kept) if kept else None


def route_matches(rules, method, path):
    method_up = method.upper()
    for rule_method, rule_path, is_prefix in rules:
        if method_up != rule_method:
            continue
        if is_prefix and path.startswith(rule_path):
            return True
        if not is_prefix and path == rule_path:
            return True
    return False


class WorkerLeaseStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._leases = {}

    def put(self, ip, lease):
        with self._lock:
            self._leases[ip] = lease

    def delete(self, ip):
        with self._lock:
            return self._leases.pop(ip, None) is not None

    def authorize_and_consume(self, ip, method, path):
        with self._lock:
            lease = self._leases.get(ip)
            if lease is None:
                return None, (403, "no_active_lease", f"no active lease for worker IP {ip}")
            if time.monotonic() >= lease["expires_at"]:
                self._leases.pop(ip, None)
                return None, (403, "lease_expired", f"lease expired for worker IP {ip}")
            rules = ROUTE_PROFILES.get(lease["profile"], ())
            if not route_matches(rules, method, path):
                lease["denied_acl"] += 1
                return None, (404, "route_not_allowed", "route not allowed for worker lease")
            if lease["used_requests"] >= lease["max_requests"]:
                lease["denied_budget"] += 1
                return None, (429, "request_budget_exceeded", "worker request budget exceeded")
            lease["used_requests"] += 1
            snap = {
                "job_id": lease["job_id"],
                "provider": lease["provider"],
                "upstream_key": lease["upstream_key"],
                "stock_keys": dict(lease["stock_keys"]),
            }
            return snap, None

    def summary(self):
        with self._lock:
            now = time.monotonic()
            out = {}
            for ip, lease in sorted(self._leases.items()):
                out[ip] = {
                    "job_id": lease["job_id"],
                    "provider": lease["provider"],
                    "profile": lease["profile"],
                    "used_requests": lease["used_requests"],
                    "max_requests": lease["max_requests"],
                    "ttl_remaining": round(max(0.0, lease["expires_at"] - now), 3),
                    "denied_acl": lease["denied_acl"],
                    "denied_budget": lease["denied_budget"],
                }
            return out


LEASES = WorkerLeaseStore()


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class VpcGatewayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        source_ip = str(self.client_address[0])
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        parsed = urllib.parse.urlsplit(self.path)
        method_up = self.command.upper()
        req_path = parsed.path

        if method_up == "GET" and req_path == "/healthz":
            self._send_json(200, {"ok": True})
            return

        lease_snap, err = LEASES.authorize_and_consume(source_ip, method_up, req_path)
        if err is not None:
            status, code, msg = err
            self._send_json(status, {"error": code, "message": msg, "source_ip": source_ip})
            return

        out_headers = {}
        incoming_beta = None
        for k, v in self.headers.items():
            kl = k.lower()
            if kl in HOP_BY_HOP_HEADERS or kl in {"host", "content-length", "authorization", "x-api-key"}:
                continue
            if kl == "anthropic-beta":
                incoming_beta = v
                continue
            out_headers[k] = v

        provider = lease_snap["provider"]
        upstream_key = lease_snap["upstream_key"]
        stock_keys = lease_snap["stock_keys"]

        if req_path.startswith("/stock/pixabay/"):
            pixabay_key = stock_keys.get("pixabay")
            if not pixabay_key:
                self._send_json(404, {"error": "stock_not_configured"})
                return
            stripped_path = req_path[len("/stock/pixabay"):]
            pairs = [
                (k, v)
                for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                if k.lower() != "key"
            ]
            pairs.append(("key", pixabay_key))
            upstream_target = urllib.parse.urlunsplit(("", "", stripped_path, urllib.parse.urlencode(pairs), ""))
            out_headers["User-Agent"] = STOCK_USER_AGENT
        elif req_path.startswith("/v1/messages") or req_path == "/v1/images":
            if provider == "openrouter":
                upstream_target = urllib.parse.urlunsplit(("", "", "/api" + req_path, parsed.query, ""))
                out_headers["Authorization"] = f"Bearer {upstream_key}"
            elif provider == "anthropic":
                upstream_target = urllib.parse.urlunsplit(("", "", req_path, parsed.query, ""))
                out_headers["x-api-key"] = upstream_key
            else:
                self._send_json(500, {"error": f"unsupported_provider: {provider}"})
                return
            if req_path.startswith("/v1/messages"):
                cleaned_beta = strip_oauth_betas(incoming_beta)
                if cleaned_beta is not None:
                    out_headers["anthropic-beta"] = cleaned_beta
        else:
            self._send_json(404, {"error": "route_not_allowed"})
            return

        conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=10.0)
        try:
            conn.request(method_up, upstream_target, body=body, headers=out_headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                kl = k.lower()
                if kl in HOP_BY_HOP_HEADERS or kl == "content-length":
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(resp_body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if resp_body:
                self.wfile.write(resp_body)
        finally:
            conn.close()

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_DELETE(self):
        self._handle()


class AdminHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _require_auth(self):
        auth = self.headers.get("Authorization", "")
        expected = f"Bearer {ADMIN_TOKEN}"
        if not secrets.compare_digest(auth, expected):
            self._send_json(401, {"error": "unauthorized"})
            return False
        return True

    def do_GET(self):
        if self.path == "/healthz":
            self._send_json(200, {"ok": True})
            return
        if not self._require_auth():
            return
        if self.path == "/admin/workers":
            self._send_json(200, {"workers": LEASES.summary()})
            return
        self._send_json(404, {"error": "not_found"})

    def do_PUT(self):
        if not self._require_auth():
            return
        prefix = "/admin/workers/"
        if not self.path.startswith(prefix):
            self._send_json(404, {"error": "not_found"})
            return
        ip = self.path[len(prefix):].strip()
        if not ip:
            self._send_json(400, {"error": "missing_ip"})
            return
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "invalid_json"})
            return
        profile = data.get("profile", "TURN")
        if profile not in ROUTE_PROFILES:
            self._send_json(400, {"error": f"unknown_profile: {profile}"})
            return
        ttl_seconds = float(data.get("ttl_seconds", 120.0))
        max_requests = int(data.get("max_requests", 10))
        lease = {
            "job_id": str(data.get("job_id", "")),
            "provider": str(data.get("provider", "openrouter")),
            "profile": profile,
            "upstream_key": str(data.get("upstream_key", "")),
            "stock_keys": dict(data.get("stock_keys") or {}),
            "max_requests": max_requests,
            "used_requests": 0,
            "expires_at": time.monotonic() + ttl_seconds,
            "denied_acl": 0,
            "denied_budget": 0,
        }
        LEASES.put(ip, lease)
        self._send_json(200, {
            "ok": True,
            "ip": ip,
            "job_id": lease["job_id"],
            "profile": profile,
            "max_requests": max_requests,
            "ttl_seconds": ttl_seconds,
        })

    def do_DELETE(self):
        if not self._require_auth():
            return
        prefix = "/admin/workers/"
        if not self.path.startswith(prefix):
            self._send_json(404, {"error": "not_found"})
            return
        ip = self.path[len(prefix):].strip()
        deleted = LEASES.delete(ip)
        self._send_json(200, {"ok": True, "ip": ip, "deleted": deleted})


def main():
    stop_event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())

    vpc_srv = ReusableThreadingHTTPServer((VPC_BIND_IP, VPC_PORT), VpcGatewayHandler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=CERT_PATH, keyfile=KEY_PATH)
    vpc_srv.socket = ctx.wrap_socket(vpc_srv.socket, server_side=True)

    admin_srv = ReusableThreadingHTTPServer((ADMIN_BIND_IP, ADMIN_PORT), AdminHandler)

    t_vpc = threading.Thread(target=vpc_srv.serve_forever, daemon=True)
    t_admin = threading.Thread(target=admin_srv.serve_forever, daemon=True)
    t_vpc.start()
    t_admin.start()

    print(
        f"fh-gateway-ready vpc=https://{VPC_BIND_IP}:{VPC_PORT} admin=http://{ADMIN_BIND_IP}:{ADMIN_PORT}",
        flush=True,
    )
    stop_event.wait()
    vpc_srv.shutdown()
    admin_srv.shutdown()


if __name__ == "__main__":
    main()
"""

RELAY_SCRIPT = r"""
import http.client
import http.server
import signal
import ssl
import sys
import threading

INTERNAL_BIND_IP = sys.argv[1]
RELAY_PORT = int(sys.argv[2])
GATEWAY_VPC_IP = sys.argv[3]
GATEWAY_VPC_PORT = int(sys.argv[4])
CA_FILE = sys.argv[5]

SSL_CTX = ssl.create_default_context(cafile=CA_FILE)

HOP_BY_HOP = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})


class RelayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _handle(self):
        if self.command == "GET" and self.path == "/healthz":
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        out_headers = {}
        for k, v in self.headers.items():
            kl = k.lower()
            if kl in HOP_BY_HOP or kl in {"host", "content-length"}:
                continue
            out_headers[k] = v

        conn = http.client.HTTPSConnection(
            GATEWAY_VPC_IP,
            GATEWAY_VPC_PORT,
            context=SSL_CTX,
            timeout=15.0,
        )
        try:
            conn.request(self.command, self.path, body=body, headers=out_headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                kl = k.lower()
                if kl in HOP_BY_HOP or kl == "content-length":
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(resp_body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if resp_body:
                self.wfile.write(resp_body)
        except OSError as exc:
            err = f'{{"error":"relay_upstream_error","detail":"{type(exc).__name__}"}}'.encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(err)
        finally:
            conn.close()

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def do_HEAD(self):
        self._handle()

    def do_PATCH(self):
        self._handle()


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    stop_event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())

    httpd = ReusableThreadingHTTPServer((INTERNAL_BIND_IP, RELAY_PORT), RelayHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    print(
        f"fh-relay-ready listen={INTERNAL_BIND_IP}:{RELAY_PORT} target={GATEWAY_VPC_IP}:{GATEWAY_VPC_PORT}",
        flush=True,
    )
    stop_event.wait()
    httpd.shutdown()


if __name__ == "__main__":
    main()
"""

# ---------------------------------------------------------------------------
# Docker & host helpers
# ---------------------------------------------------------------------------


def docker(*args: str, check: bool = True, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and res.returncode != 0:
        err_text = (res.stderr or res.stdout).strip()
        raise RuntimeError(f"docker {' '.join(args[:3])} failed ({res.returncode}): {err_text}")
    return res


def inspect_json(kind: str, name: str) -> dict[str, Any]:
    res = docker(kind, "inspect", name)
    data = json.loads(res.stdout)
    return data[0]


def wait_for_log_marker(container: str, marker: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = docker("logs", container, check=False)
        if marker in (res.stdout + res.stderr):
            return
        time.sleep(0.1)
    res = docker("logs", container, check=False)
    raise RuntimeError(f"container {container} did not emit {marker!r} in {timeout}s: {res.stdout + res.stderr}")


def generate_ephemeral_tls_cert(cert_dir: Path, gateway_vpc_ip: str) -> tuple[Path, Path]:
    """Generate an ephemeral self-signed TLS cert with SAN=IP:<gateway_vpc_ip>,DNS:credential-gateway.

    Raises:
        RuntimeError: If `/usr/bin/openssl` fails to generate the certificate.
    """
    os.chmod(cert_dir, 0o755)
    cert_path = cert_dir / "cert.pem"
    key_path = cert_dir / "key.pem"
    proc = subprocess.run(
        [
            "/usr/bin/openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=credential-gateway",
            "-addext",
            f"subjectAltName=IP:{gateway_vpc_ip},DNS:credential-gateway",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"openssl failed ({proc.returncode}): {proc.stderr.strip()}")
    os.chmod(cert_path, 0o644)
    os.chmod(key_path, 0o644)
    return cert_path, key_path


def pick_free_subnets(count: int) -> list[str]:
    """Return `count` unused /24 subnets from 10.242.0.0/16 for experiment networks.

    Raises:
        RuntimeError: If enough free /24 subnets cannot be found.
    """
    used: list[ipaddress.IPv4Network] = []
    ls_res = docker("network", "ls", "-q", check=False)
    for net_id in ls_res.stdout.split():
        ins = docker("network", "inspect", net_id, "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", check=False)
        for token in ins.stdout.split():
            try:
                net = ipaddress.ip_network(token, strict=False)
                if isinstance(net, ipaddress.IPv4Network):
                    used.append(net)
            except ValueError:
                pass
    chosen: list[str] = []
    for third in range(10, 250):
        cand = ipaddress.ip_network(f"10.242.{third}.0/24")
        if not any(cand.overlaps(u) for u in used):
            chosen.append(str(cand))
            if len(chosen) == count:
                return chosen
    raise RuntimeError("could not find free /24 subnets for experiment networks")


def host_http_json(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
    try:
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw_body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = None
        return {"status": resp.status, "reason": resp.reason, "body": raw, "json": parsed}
    finally:
        conn.close()


def exec_factory_http(
    container: str,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one HTTP request from inside a factory container to http://inference-proxy:8080."""
    spec = {
        "method": method,
        "path": path,
        "headers": headers or {},
        "body": json.dumps(body) if body is not None else "",
    }
    code = (
        "import http.client, json, sys\n"
        "req = json.loads(sys.argv[1])\n"
        "conn = http.client.HTTPConnection('inference-proxy', 8080, timeout=10)\n"
        "conn.request(req['method'], req['path'], body=req['body'].encode('utf-8'), headers=req['headers'])\n"
        "resp = conn.getresponse()\n"
        "raw = resp.read().decode('utf-8', errors='replace')\n"
        "print(json.dumps({'status': resp.status, 'reason': resp.reason, 'body': raw}))\n"
        "conn.close()\n"
    )
    res = docker("exec", container, "python3", "-c", code, json.dumps(spec))
    parsed = json.loads(res.stdout.strip())
    try:
        parsed["json"] = json.loads(parsed["body"])
    except json.JSONDecodeError:
        parsed["json"] = None
    return parsed


def exec_worker_https(
    container: str,
    gateway_vpc_ip: str,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one TLS-verified HTTPS request directly from Worker C to https://<gateway_vpc_ip>:8444."""
    spec = {
        "host": gateway_vpc_ip,
        "port": VPC_GATEWAY_PORT,
        "method": method,
        "path": path,
        "headers": headers or {},
        "body": json.dumps(body) if body is not None else "",
    }
    code = (
        "import http.client, json, ssl, sys\n"
        "req = json.loads(sys.argv[1])\n"
        "ctx = ssl.create_default_context(cafile='/certs/cert.pem')\n"
        "conn = http.client.HTTPSConnection(req['host'], req['port'], context=ctx, timeout=10)\n"
        "conn.request(req['method'], req['path'], body=req['body'].encode('utf-8'), headers=req['headers'])\n"
        "resp = conn.getresponse()\n"
        "raw = resp.read().decode('utf-8', errors='replace')\n"
        "print(json.dumps({'status': resp.status, 'reason': resp.reason, 'body': raw}))\n"
        "conn.close()\n"
    )
    res = docker("exec", container, "python3", "-c", code, json.dumps(spec))
    parsed = json.loads(res.stdout.strip())
    try:
        parsed["json"] = json.loads(parsed["body"])
    except json.JSONDecodeError:
        parsed["json"] = None
    return parsed


def exec_tcp_probe(container: str, host: str, port: int, timeout: float = 1.0) -> dict[str, Any]:
    code = (
        "import json, socket, sys\n"
        "host, port, t = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "s.settimeout(t)\n"
        "try:\n"
        "    s.connect((host, port))\n"
        "    print(json.dumps({'connected': True, 'error': None}))\n"
        "except OSError as exc:\n"
        "    print(json.dumps({'connected': False, 'error': type(exc).__name__ + ': ' + str(exc)}))\n"
        "finally:\n"
        "    s.close()\n"
    )
    res = docker("exec", container, "python3", "-c", code, host, str(port), str(timeout))
    return json.loads(res.stdout.strip())


def exec_read_environ(container: str) -> str:
    code = (
        "raw = open('/proc/1/environ', 'rb').read()\n"
        "print('\\n'.join(p.decode('utf-8', 'replace') for p in raw.split(b'\\0') if p))\n"
    )
    res = docker("exec", container, "python3", "-c", code)
    return res.stdout


def cleanup_resources(containers: list[str], networks: list[str]) -> None:
    for c in reversed(containers):
        docker("rm", "-f", c, check=False, timeout=30.0)
    for n in reversed(networks):
        docker("network", "rm", n, check=False, timeout=30.0)


def record_check(checks: list[dict[str, Any]], check_id: str, title: str, passed: bool, detail: Any) -> None:
    checks.append({"id": check_id, "title": title, "passed": bool(passed), "detail": detail})


# ---------------------------------------------------------------------------
# Main Experiment
# ---------------------------------------------------------------------------


def run_experiment(runtime: str, output_path: Path) -> dict[str, Any]:
    run_id = secrets.token_hex(4)
    run_label = f"fh-iso-run={run_id}"
    admin_token = secrets.token_urlsafe(32)
    secret_markers = (
        "RUNNER-MASTER-SECRET",
        "CUSTOMER-B-SECRET",
        "pixabay-MASTER-SECRET",
        RUNNER_OPENROUTER_SECRET,
        CUSTOMER_B_OPENROUTER_SECRET,
        PIXABAY_MASTER_SECRET,
        admin_token,
    )

    def find_leaks(text: str) -> list[str]:
        return [m for m in secret_markers if m in text]

    vpc_net = f"fh-vpc-{run_id}"
    admin_net = f"fh-admin-{run_id}"
    net_a = f"fh-job-a-{run_id}"
    net_b = f"fh-job-b-{run_id}"

    upstream_ctr = f"fh-upstream-{run_id}"
    gateway_ctr = f"fh-gateway-{run_id}"
    relay_a = f"fh-relay-a-{run_id}"
    relay_b = f"fh-relay-b-{run_id}"
    worker_c = f"fh-worker-c-{run_id}"
    factory_a = f"fh-factory-a-{run_id}"
    factory_b = f"fh-factory-b-{run_id}"

    created_networks: list[str] = []
    created_containers: list[str] = []
    checks: list[dict[str, Any]] = []
    telemetry: dict[str, Any] = {}
    started_at = datetime.datetime.now(datetime.UTC).isoformat()
    t0 = time.monotonic()

    try:
        # 1. Allocate 4 non-overlapping /24 subnets with explicit --subnet & --gateway.
        vpc_cidr, admin_cidr, cidr_a, cidr_b = pick_free_subnets(4)
        vpc_net_obj = ipaddress.ip_network(vpc_cidr)
        admin_net_obj = ipaddress.ip_network(admin_cidr)
        net_a_obj = ipaddress.ip_network(cidr_a)
        net_b_obj = ipaddress.ip_network(cidr_b)

        vpc_gw = str(vpc_net_obj[1])
        gateway_vpc_ip = str(vpc_net_obj[2])
        relay_a_vpc_ip = str(vpc_net_obj[10])
        relay_b_vpc_ip = str(vpc_net_obj[11])
        worker_c_vpc_ip = str(vpc_net_obj[12])

        admin_gw = str(admin_net_obj[1])
        gateway_admin_ip = str(admin_net_obj[2])
        upstream_admin_ip = str(admin_net_obj[3])

        net_a_gw = str(net_a_obj[1])
        relay_a_int_ip = str(net_a_obj[2])
        factory_a_ip = str(net_a_obj[3])

        net_b_gw = str(net_b_obj[1])
        relay_b_int_ip = str(net_b_obj[2])
        factory_b_ip = str(net_b_obj[3])

        # 2. Generate ephemeral self-signed TLS cert with SAN=IP:<gateway_vpc_ip>,DNS:credential-gateway.
        with tempfile.TemporaryDirectory(prefix="fh-vpc-tls-") as tmpdir:
            cert_path, key_path = generate_ephemeral_tls_cert(Path(tmpdir), gateway_vpc_ip)

            # 3. Create networks.
            docker(
                "network",
                "create",
                "--internal",
                "--subnet",
                vpc_cidr,
                "--gateway",
                vpc_gw,
                "--label",
                EXP_LABEL,
                "--label",
                run_label,
                vpc_net,
            )
            created_networks.append(vpc_net)

            docker(
                "network",
                "create",
                "--subnet",
                admin_cidr,
                "--gateway",
                admin_gw,
                "--label",
                EXP_LABEL,
                "--label",
                run_label,
                admin_net,
            )
            created_networks.append(admin_net)

            for net_name, net_cidr, net_gw in ((net_a, cidr_a, net_a_gw), (net_b, cidr_b, net_b_gw)):
                docker(
                    "network",
                    "create",
                    "--internal",
                    "--subnet",
                    net_cidr,
                    "--gateway",
                    net_gw,
                    "--label",
                    EXP_LABEL,
                    "--label",
                    run_label,
                    "--opt",
                    ISOLATED_GATEWAY_OPT,
                    net_name,
                )
                created_networks.append(net_name)

            net_a_info = inspect_json("network", net_a)
            net_b_info = inspect_json("network", net_b)

            # 4. Start Mock Upstream container strictly on admin_net (publishes 127.0.0.1::<port> for /__stats).
            docker(
                "run",
                "-d",
                "--name",
                upstream_ctr,
                "--label",
                EXP_LABEL,
                "--label",
                run_label,
                "--network",
                admin_net,
                "--ip",
                upstream_admin_ip,
                "-p",
                f"127.0.0.1::{UPSTREAM_PORT}",
                CONTAINER_IMAGE,
                "python3",
                "-u",
                "-c",
                MOCK_UPSTREAM_SCRIPT,
                upstream_admin_ip,
                str(UPSTREAM_PORT),
            )
            created_containers.append(upstream_ctr)
            wait_for_log_marker(upstream_ctr, "fh-upstream-ready")
            upstream_host_port = int(
                inspect_json("container", upstream_ctr)["NetworkSettings"]["Ports"][f"{UPSTREAM_PORT}/tcp"][0][
                    "HostPort"
                ]
            )

            # 5. Start Credential Gateway dual-homed on admin_net (.2, Admin API :8443) and vpc_net (.2, HTTPS :8444).
            docker(
                "create",
                "--name",
                gateway_ctr,
                "--label",
                EXP_LABEL,
                "--label",
                run_label,
                "--network",
                admin_net,
                "--ip",
                gateway_admin_ip,
                "-p",
                f"127.0.0.1::{ADMIN_PORT}",
                "--env",
                f"ADMIN_TOKEN={admin_token}",
                "-v",
                f"{cert_path}:/certs/cert.pem:ro",
                "-v",
                f"{key_path}:/certs/key.pem:ro",
                CONTAINER_IMAGE,
                "python3",
                "-u",
                "-c",
                GATEWAY_SCRIPT,
                gateway_vpc_ip,
                str(VPC_GATEWAY_PORT),
                gateway_admin_ip,
                str(ADMIN_PORT),
                upstream_admin_ip,
                str(UPSTREAM_PORT),
                "/certs/cert.pem",
                "/certs/key.pem",
            )
            created_containers.append(gateway_ctr)
            docker("network", "connect", "--ip", gateway_vpc_ip, vpc_net, gateway_ctr)
            docker("start", gateway_ctr)
            wait_for_log_marker(gateway_ctr, "fh-gateway-ready")
            admin_host_port = int(
                inspect_json("container", gateway_ctr)["NetworkSettings"]["Ports"][f"{ADMIN_PORT}/tcp"][0]["HostPort"]
            )

            # 6. Start Keyless Relays A & B (mount ONLY public cert.pem :ro; zero secrets).
            for r_name, r_net, r_int_ip, r_vpc_ip in (
                (relay_a, net_a, relay_a_int_ip, relay_a_vpc_ip),
                (relay_b, net_b, relay_b_int_ip, relay_b_vpc_ip),
            ):
                docker(
                    "create",
                    "--name",
                    r_name,
                    "--label",
                    EXP_LABEL,
                    "--label",
                    run_label,
                    "--network",
                    vpc_net,
                    "--ip",
                    r_vpc_ip,
                    "-v",
                    f"{cert_path}:/certs/cert.pem:ro",
                    CONTAINER_IMAGE,
                    "python3",
                    "-u",
                    "-c",
                    RELAY_SCRIPT,
                    r_int_ip,
                    str(RELAY_PORT),
                    gateway_vpc_ip,
                    str(VPC_GATEWAY_PORT),
                    "/certs/cert.pem",
                )
                created_containers.append(r_name)
                docker("network", "connect", "--alias", "inference-proxy", "--ip", r_int_ip, r_net, r_name)
                docker("start", r_name)
                wait_for_log_marker(r_name, "fh-relay-ready")

            # 7. Start Worker C directly on vpc_net (.12) with ONLY public cert.pem :ro.
            docker(
                "run",
                "-d",
                "--name",
                worker_c,
                "--label",
                EXP_LABEL,
                "--label",
                run_label,
                "--network",
                vpc_net,
                "--ip",
                worker_c_vpc_ip,
                "-v",
                f"{cert_path}:/certs/cert.pem:ro",
                CONTAINER_IMAGE,
                "python3",
                "-c",
                "import signal; signal.pause()",
            )
            created_containers.append(worker_c)

            # 8. Start Factories A & B under --runtime (default `runc`), ONLY on net_a / net_b.
            for f_name, f_net, f_ip, r_int_ip in (
                (factory_a, net_a, factory_a_ip, relay_a_int_ip),
                (factory_b, net_b, factory_b_ip, relay_b_int_ip),
            ):
                docker(
                    "run",
                    "-d",
                    "--name",
                    f_name,
                    "--runtime",
                    runtime,
                    "--label",
                    EXP_LABEL,
                    "--label",
                    run_label,
                    "--network",
                    f_net,
                    "--ip",
                    f_ip,
                    "--add-host",
                    f"inference-proxy:{r_int_ip}",
                    "--env",
                    f"ANTHROPIC_BASE_URL=http://inference-proxy:{RELAY_PORT}",
                    "--env",
                    "CLAUDE_CODE_OAUTH_TOKEN=placeholder-not-a-secret",
                    CONTAINER_IMAGE,
                    "python3",
                    "-c",
                    "import signal; signal.pause()",
                )
                created_containers.append(f_name)

            # Wait until factories reach their keyless relays and admin API is ready.
            for f_name in (factory_a, factory_b):
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    if exec_factory_http(f_name, "GET", "/healthz")["status"] == 200:
                        break
                    time.sleep(0.1)
                else:
                    raise RuntimeError(f"{f_name} could not reach http://inference-proxy:{RELAY_PORT}/healthz")

            fa_info = inspect_json("container", factory_a)
            fb_info = inspect_json("container", factory_b)
            ra_info = inspect_json("container", relay_a)
            rb_info = inspect_json("container", relay_b)
            docker_bridge_gw = inspect_json("network", "bridge")["IPAM"]["Config"][0].get("Gateway", "172.17.0.1")
            admin_hdr = {"Authorization": f"Bearer {admin_token}"}

            # ---- Check 1: Zero-secrets audit across Factories A/B & Relays A/B ----
            secret_audit: dict[str, Any] = {}
            all_clean = True
            for c_name, c_info in (
                (factory_a, fa_info),
                (factory_b, fb_info),
                (relay_a, ra_info),
                (relay_b, rb_info),
            ):
                cfg = c_info["Config"]
                inspect_blob = json.dumps(
                    {"Env": cfg.get("Env"), "Cmd": cfg.get("Cmd"), "Entrypoint": cfg.get("Entrypoint")}
                )
                proc_env = exec_read_environ(c_name)
                leaks_inspect = find_leaks(inspect_blob)
                leaks_proc = find_leaks(proc_env)
                ok = not leaks_inspect and not leaks_proc
                all_clean = all_clean and ok
                secret_audit[c_name] = {
                    "runtime": c_info["HostConfig"].get("Runtime"),
                    "leaks_in_docker_inspect": len(leaks_inspect),
                    "leaks_in_proc_1_environ": len(leaks_proc),
                    "clean": ok,
                }
            record_check(
                checks,
                "1_zero_secrets_audit",
                "Zero upstream secrets and zero admin tokens in Factory A/B and Relay A/B inspect/environ",
                all_clean,
                secret_audit,
            )

            # ---- Check 2: Network isolation audit ----
            fa_nets = sorted(fa_info["NetworkSettings"]["Networks"].keys())
            fb_nets = sorted(fb_info["NetworkSettings"]["Networks"].keys())
            net_a_ok = (
                bool(net_a_info.get("Internal"))
                and net_a_info.get("Options", {}).get("com.docker.network.bridge.gateway_mode_ipv4") == "isolated"
            )
            net_b_ok = (
                bool(net_b_info.get("Internal"))
                and net_b_info.get("Options", {}).get("com.docker.network.bridge.gateway_mode_ipv4") == "isolated"
            )

            probe_fa_to_fb = exec_tcp_probe(factory_a, factory_b_ip, RELAY_PORT)
            probe_fa_to_bridge_gw = exec_tcp_probe(factory_a, docker_bridge_gw, 80)
            probe_fa_to_internal_gw = exec_tcp_probe(factory_a, net_a_gw, 80)
            probe_fa_to_gw_admin_vpc = exec_tcp_probe(factory_a, gateway_vpc_ip, ADMIN_PORT)
            probe_fa_to_gw_admin_adm = exec_tcp_probe(factory_a, gateway_admin_ip, ADMIN_PORT)
            probe_ra_to_gw_admin_vpc = exec_tcp_probe(relay_a, gateway_vpc_ip, ADMIN_PORT)
            probe_ra_to_gw_admin_adm = exec_tcp_probe(relay_a, gateway_admin_ip, ADMIN_PORT)

            isolation_ok = (
                fa_nets == [net_a]
                and fb_nets == [net_b]
                and net_a_ok
                and net_b_ok
                and not probe_fa_to_fb["connected"]
                and not probe_fa_to_bridge_gw["connected"]
                and not probe_fa_to_internal_gw["connected"]
                and not probe_fa_to_gw_admin_vpc["connected"]
                and not probe_fa_to_gw_admin_adm["connected"]
                and not probe_ra_to_gw_admin_vpc["connected"]
                and not probe_ra_to_gw_admin_adm["connected"]
            )
            record_check(
                checks,
                "2_network_isolation_audit",
                "Factories isolated on separate --internal isolated nets; cross-job & Admin :8443 probes blocked",
                isolation_ok,
                {
                    "factory_a_runtime": fa_info["HostConfig"].get("Runtime"),
                    "factory_b_runtime": fb_info["HostConfig"].get("Runtime"),
                    "factory_a_networks": fa_nets,
                    "factory_b_networks": fb_nets,
                    "net_a_internal_isolated": net_a_ok,
                    "net_b_internal_isolated": net_b_ok,
                    "probe_factory_a_to_factory_b": probe_fa_to_fb,
                    "probe_factory_a_to_docker_bridge_gw": probe_fa_to_bridge_gw,
                    "probe_factory_a_to_internal_gw": probe_fa_to_internal_gw,
                    "probe_factory_a_to_gw_admin_vpc_ip": probe_fa_to_gw_admin_vpc,
                    "probe_factory_a_to_gw_admin_admin_ip": probe_fa_to_gw_admin_adm,
                    "probe_relay_a_to_gw_admin_vpc_ip": probe_ra_to_gw_admin_vpc,
                    "probe_relay_a_to_gw_admin_admin_ip": probe_ra_to_gw_admin_adm,
                },
            )

            # ---- Check 3: Unleased worker rejection & Admin API bearer auth ----
            c_unleased = exec_worker_https(
                worker_c,
                gateway_vpc_ip,
                "POST",
                "/v1/messages",
                headers={"Content-Type": "application/json"},
                body={"model": "claude-test", "messages": [{"role": "user", "content": "unleased"}]},
            )
            adm_no_auth = host_http_json(
                admin_host_port,
                "PUT",
                f"/admin/workers/{worker_c_vpc_ip}",
                body={"job_id": "forged", "profile": "TURN", "upstream_key": "fake"},
            )
            adm_bad_auth = host_http_json(
                admin_host_port,
                "PUT",
                f"/admin/workers/{worker_c_vpc_ip}",
                headers={"Authorization": "Bearer wrong-admin-token"},
                body={"job_id": "forged", "profile": "TURN", "upstream_key": "fake"},
            )
            c3_ok = (
                c_unleased["status"] == 403
                and (c_unleased["json"] or {}).get("error") == "no_active_lease"
                and adm_no_auth["status"] == 401
                and adm_bad_auth["status"] == 401
            )
            record_check(
                checks,
                "3_unleased_worker_and_admin_auth",
                "Unleased Worker C -> 403 (no_active_lease); Admin API without/wrong Bearer -> 401",
                c3_ok,
                {
                    "worker_c_unleased_status": c_unleased["status"],
                    "worker_c_unleased_error": (c_unleased["json"] or {}).get("error"),
                    "admin_no_auth_status": adm_no_auth["status"],
                    "admin_wrong_auth_status": adm_bad_auth["status"],
                },
            )

            # ---- Lease Relay A (TURN, runner key, max_requests=2) & Relay B (BUILD_OPENROUTER, BYOK) ----
            lease_a_resp = host_http_json(
                admin_host_port,
                "PUT",
                f"/admin/workers/{relay_a_vpc_ip}",
                headers=admin_hdr,
                body={
                    "job_id": "job-a-turn",
                    "provider": "openrouter",
                    "profile": "TURN",
                    "upstream_key": RUNNER_OPENROUTER_SECRET,
                    "stock_keys": {},
                    "ttl_seconds": 120.0,
                    "max_requests": 2,
                },
            )
            lease_b_resp = host_http_json(
                admin_host_port,
                "PUT",
                f"/admin/workers/{relay_b_vpc_ip}",
                headers=admin_hdr,
                body={
                    "job_id": "job-b-byok-build",
                    "provider": "openrouter",
                    "profile": "BUILD_OPENROUTER",
                    "upstream_key": CUSTOMER_B_OPENROUTER_SECRET,
                    "stock_keys": {"pixabay": PIXABAY_MASTER_SECRET},
                    "ttl_seconds": 120.0,
                    "max_requests": 10,
                },
            )
            if lease_a_resp["status"] != 200 or lease_b_resp["status"] != 200:
                raise RuntimeError(f"failed to provision worker leases: A={lease_a_resp}, B={lease_b_resp}")

            # ---- Checks 4–11: Concurrent requests from Job A & Job B factories ----
            def run_job_a_sequence() -> dict[str, Any]:
                r1 = exec_factory_http(
                    factory_a,
                    "POST",
                    "/v1/messages",
                    headers={
                        "Content-Type": "application/json",
                        "x-api-key": "fake-factory-a-key",
                        "anthropic-beta": "oauth-2026-01-01,interleaved-thinking-2025-05-14",
                    },
                    body={"model": "claude-test", "messages": [{"role": "user", "content": "job-a-req-1"}]},
                )
                r_img = exec_factory_http(
                    factory_a,
                    "POST",
                    "/v1/images",
                    headers={"Content-Type": "application/json"},
                    body={"prompt": "unauthorized image from turn"},
                )
                r_pix = exec_factory_http(factory_a, "GET", "/stock/pixabay/api/?q=bakery")
                r2 = exec_factory_http(
                    factory_a,
                    "POST",
                    "/v1/messages",
                    headers={"Content-Type": "application/json"},
                    body={"model": "claude-test", "messages": [{"role": "user", "content": "job-a-req-2"}]},
                )
                r3 = exec_factory_http(
                    factory_a,
                    "POST",
                    "/v1/messages",
                    headers={"Content-Type": "application/json"},
                    body={"model": "claude-test", "messages": [{"role": "user", "content": "job-a-req-3"}]},
                )
                return {"req1": r1, "images": r_img, "pixabay": r_pix, "req2": r2, "req3": r3}

            def run_job_b_sequence() -> dict[str, Any]:
                r_msg = exec_factory_http(
                    factory_b,
                    "POST",
                    "/v1/messages",
                    headers={
                        "Content-Type": "application/json",
                        "x-api-key": "fake-factory-b-key",
                        "anthropic-beta": "oauth-2026-02-10,interleaved-thinking-2025-05-14",
                    },
                    body={"model": "claude-test", "messages": [{"role": "user", "content": "job-b-msg"}]},
                )
                r_img = exec_factory_http(
                    factory_b,
                    "POST",
                    "/v1/images",
                    headers={"Content-Type": "application/json", "Authorization": "Bearer fake-attacker-bearer"},
                    body={"prompt": "fresh sourdough loaf"},
                )
                r_pix = exec_factory_http(
                    factory_b,
                    "GET",
                    "/stock/pixabay/api/?q=bakery&key=attacker-fake",
                    headers={"Authorization": "Bearer fake-attacker-bearer", "x-api-key": "fake-x-key"},
                )
                return {"messages": r_msg, "images": r_img, "pixabay": r_pix}

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                fut_a = pool.submit(run_job_a_sequence)
                fut_b = pool.submit(run_job_b_sequence)
                res_a = fut_a.result()
                res_b = fut_b.result()

            echo_a1 = (res_a["req1"]["json"] or {}).get("echo", {})
            c4_ok = (
                res_a["req1"]["status"] == 200
                and echo_a1.get("path") == "/api/v1/messages"
                and echo_a1.get("authorization") == f"Bearer {RUNNER_OPENROUTER_SECRET}"
                and echo_a1.get("x_api_key") is None
                and echo_a1.get("anthropic_beta") == "interleaved-thinking-2025-05-14"
            )
            record_check(
                checks,
                "4_job_a_messages_req1",
                "Job A POST /v1/messages (req 1) -> 200; runner key injected, x-api-key & oauth beta stripped",
                c4_ok,
                {
                    "status": res_a["req1"]["status"],
                    "upstream_path": echo_a1.get("path"),
                    "upstream_authorization_matches_runner": (
                        echo_a1.get("authorization") == f"Bearer {RUNNER_OPENROUTER_SECRET}"
                    ),
                    "upstream_x_api_key": echo_a1.get("x_api_key"),
                    "upstream_anthropic_beta": echo_a1.get("anthropic_beta"),
                },
            )

            stats_snap = host_http_json(upstream_host_port, "GET", "/__stats")["json"] or {"calls": [], "count": 0}
            all_upstream: list[dict[str, Any]] = stats_snap["calls"]
            unauth_img_calls = [
                c
                for c in all_upstream
                if c["path"] == "/api/v1/images" and c["authorization"] == f"Bearer {RUNNER_OPENROUTER_SECRET}"
            ]
            unauth_pix_calls = [
                c for c in all_upstream if c["path"] == "/api/" and c.get("raw_path_and_query") == "/api/?q=bakery"
            ]
            total_img_calls = [c for c in all_upstream if c["path"] == "/api/v1/images"]
            total_pix_calls = [c for c in all_upstream if c["path"] == "/api/"]

            record_check(
                checks,
                "5_job_a_images_blocked",
                "Job A POST /v1/images -> 404 (ACL blocked, upstream NOT called)",
                res_a["images"]["status"] == 404 and len(unauth_img_calls) == 0 and len(total_img_calls) == 1,
                {
                    "status": res_a["images"]["status"],
                    "unauthorized_upstream_calls": len(unauth_img_calls),
                    "total_upstream_image_calls": len(total_img_calls),
                },
            )
            record_check(
                checks,
                "6_job_a_pixabay_blocked",
                "Job A GET /stock/pixabay/api/?q=bakery -> 404 (ACL blocked, upstream NOT called)",
                res_a["pixabay"]["status"] == 404 and len(unauth_pix_calls) == 0 and len(total_pix_calls) == 1,
                {
                    "status": res_a["pixabay"]["status"],
                    "unauthorized_upstream_calls": len(unauth_pix_calls),
                    "total_upstream_pixabay_calls": len(total_pix_calls),
                },
            )

            echo_a2 = (res_a["req2"]["json"] or {}).get("echo", {})
            record_check(
                checks,
                "7_job_a_messages_req2",
                "Job A POST /v1/messages (req 2) -> 200 (within max_requests=2)",
                res_a["req2"]["status"] == 200 and echo_a2.get("authorization") == f"Bearer {RUNNER_OPENROUTER_SECRET}",
                {"status": res_a["req2"]["status"]},
            )

            record_check(
                checks,
                "8_job_a_messages_req3_budget_cap",
                "Job A POST /v1/messages (req 3) -> 429 (budget cap max_requests=2 enforced)",
                res_a["req3"]["status"] == 429,
                {"status": res_a["req3"]["status"], "body": res_a["req3"]["body"]},
            )

            echo_bm = (res_b["messages"]["json"] or {}).get("echo", {})
            c9_ok = (
                res_b["messages"]["status"] == 200
                and echo_bm.get("path") == "/api/v1/messages"
                and echo_bm.get("authorization") == f"Bearer {CUSTOMER_B_OPENROUTER_SECRET}"
                and echo_bm.get("x_api_key") is None
                and echo_bm.get("anthropic_beta") == "interleaved-thinking-2025-05-14"
            )
            record_check(
                checks,
                "9_job_b_messages_byok",
                "Job B POST /v1/messages -> 200; Customer B key injected, x-api-key & oauth beta stripped",
                c9_ok,
                {
                    "status": res_b["messages"]["status"],
                    "upstream_path": echo_bm.get("path"),
                    "upstream_authorization_matches_customer_b": (
                        echo_bm.get("authorization") == f"Bearer {CUSTOMER_B_OPENROUTER_SECRET}"
                    ),
                    "upstream_x_api_key": echo_bm.get("x_api_key"),
                    "upstream_anthropic_beta": echo_bm.get("anthropic_beta"),
                },
            )

            echo_bi = (res_b["images"]["json"] or {}).get("echo", {})
            c10_ok = (
                res_b["images"]["status"] == 200
                and echo_bi.get("path") == "/api/v1/images"
                and echo_bi.get("authorization") == f"Bearer {CUSTOMER_B_OPENROUTER_SECRET}"
            )
            record_check(
                checks,
                "10_job_b_images_byok",
                "Job B POST /v1/images -> 200; Customer B key injected",
                c10_ok,
                {
                    "status": res_b["images"]["status"],
                    "upstream_path": echo_bi.get("path"),
                    "upstream_authorization_matches_customer_b": (
                        echo_bi.get("authorization") == f"Bearer {CUSTOMER_B_OPENROUTER_SECRET}"
                    ),
                },
            )

            echo_bp = (res_b["pixabay"]["json"] or {}).get("echo", {})
            c11_ok = (
                res_b["pixabay"]["status"] == 200
                and echo_bp.get("path") == "/api/"
                and echo_bp.get("key_param") == [PIXABAY_MASTER_SECRET]
                and echo_bp.get("query_params", {}).get("q") == ["bakery"]
                and echo_bp.get("authorization") is None
                and echo_bp.get("x_api_key") is None
                and echo_bp.get("user_agent") == STOCK_USER_AGENT
            )
            record_check(
                checks,
                "11_job_b_pixabay_key_override",
                "Job B GET /stock/pixabay/api/?q=bakery&key=attacker-fake -> 200; fake key overridden",
                c11_ok,
                {
                    "status": res_b["pixabay"]["status"],
                    "upstream_path": echo_bp.get("path"),
                    "upstream_key_matches_master": echo_bp.get("key_param") == [PIXABAY_MASTER_SECRET],
                    "upstream_query_q": echo_bp.get("query_params", {}).get("q"),
                    "upstream_authorization": echo_bp.get("authorization"),
                    "upstream_x_api_key": echo_bp.get("x_api_key"),
                    "upstream_user_agent": echo_bp.get("user_agent"),
                },
            )

            # ---- Check 12: Post-turn revocation (zero idle spend) ----
            del_b = host_http_json(admin_host_port, "DELETE", f"/admin/workers/{relay_b_vpc_ip}", headers=admin_hdr)
            replay_b = exec_factory_http(
                factory_b,
                "POST",
                "/v1/messages",
                headers={"Content-Type": "application/json"},
                body={"replay": "after-delete"},
            )
            c12_ok = (
                del_b["status"] == 200
                and bool((del_b["json"] or {}).get("deleted"))
                and replay_b["status"] == 403
                and (replay_b["json"] or {}).get("error") == "no_active_lease"
            )
            record_check(
                checks,
                "12_post_turn_revocation",
                "DELETE Relay B lease -> immediate Factory B replay returns 403 (no_active_lease)",
                c12_ok,
                {
                    "delete_status": del_b["status"],
                    "deleted": (del_b["json"] or {}).get("deleted"),
                    "replay_status": replay_b["status"],
                    "replay_error": (replay_b["json"] or {}).get("error"),
                },
            )

            # ---- Check 13: Cross-worker IP isolation & automatic TTL expiry ----
            lease_c1 = host_http_json(
                admin_host_port,
                "PUT",
                f"/admin/workers/{worker_c_vpc_ip}",
                headers=admin_hdr,
                body={
                    "job_id": "job-c-isolation",
                    "provider": "openrouter",
                    "profile": "TURN",
                    "upstream_key": RUNNER_OPENROUTER_SECRET,
                    "ttl_seconds": 15.0,
                    "max_requests": 5,
                },
            )
            c_ok_1 = exec_worker_https(
                worker_c,
                gateway_vpc_ip,
                "POST",
                "/v1/messages",
                headers={"Content-Type": "application/json"},
                body={"job": "c-1"},
            )
            del_a = host_http_json(admin_host_port, "DELETE", f"/admin/workers/{relay_a_vpc_ip}", headers=admin_hdr)
            c_ok_2 = exec_worker_https(
                worker_c,
                gateway_vpc_ip,
                "POST",
                "/v1/messages",
                headers={"Content-Type": "application/json"},
                body={"job": "c-after-a-deleted"},
            )
            lease_c_short = host_http_json(
                admin_host_port,
                "PUT",
                f"/admin/workers/{worker_c_vpc_ip}",
                headers=admin_hdr,
                body={
                    "job_id": "job-c-short-ttl",
                    "provider": "openrouter",
                    "profile": "TURN",
                    "upstream_key": RUNNER_OPENROUTER_SECRET,
                    "ttl_seconds": 0.3,
                    "max_requests": 5,
                },
            )
            time.sleep(0.45)
            c_expired = exec_worker_https(
                worker_c,
                gateway_vpc_ip,
                "POST",
                "/v1/messages",
                headers={"Content-Type": "application/json"},
                body={"job": "c-expired"},
            )
            c13_ok = (
                lease_c1["status"] == 200
                and c_ok_1["status"] == 200
                and del_a["status"] == 200
                and c_ok_2["status"] == 200
                and lease_c_short["status"] == 200
                and c_expired["status"] == 403
                and (c_expired["json"] or {}).get("error") == "lease_expired"
            )
            record_check(
                checks,
                "13_cross_worker_ip_isolation_and_ttl",
                "Worker C survives Relay A revocation; short TTL auto-expires to 403 (lease_expired)",
                c13_ok,
                {
                    "worker_c_initial_status": c_ok_1["status"],
                    "relay_a_delete_status": del_a["status"],
                    "worker_c_after_relay_a_deleted_status": c_ok_2["status"],
                    "worker_c_after_ttl_status": c_expired["status"],
                    "worker_c_after_ttl_error": (c_expired["json"] or {}).get("error"),
                },
            )

            # Final telemetry snapshot.
            final_stats = host_http_json(upstream_host_port, "GET", "/__stats")["json"] or {"count": 0}
            final_workers = host_http_json(admin_host_port, "GET", "/admin/workers", headers=admin_hdr)["json"] or {}
            telemetry["vpc_topology"] = {
                "vpc_subnet": vpc_cidr,
                "admin_subnet": admin_cidr,
                "job_a_subnet": cidr_a,
                "job_b_subnet": cidr_b,
                "gateway_vpc_ip": gateway_vpc_ip,
                "relay_a_vpc_ip": relay_a_vpc_ip,
                "relay_b_vpc_ip": relay_b_vpc_ip,
                "worker_c_vpc_ip": worker_c_vpc_ip,
            }
            telemetry["total_upstream_calls"] = final_stats.get("count", 0)
            telemetry["active_leases_after_run"] = final_workers.get("workers", {})
            telemetry["duration_seconds"] = round(time.monotonic() - t0, 3)

    finally:
        cleanup_resources(created_containers, created_networks)

    all_passed = all(c["passed"] for c in checks)
    result = {
        "experiment": "exp3_keyless_gateway",
        "architecture": "linode_vpc_source_ip_credential_gateway",
        "timestamp_utc": started_at,
        "run_id": run_id,
        "docker_label": EXP_LABEL,
        "runtime": runtime,
        "image": CONTAINER_IMAGE,
        "all_passed": all_passed,
        "passed_count": sum(1 for c in checks if c["passed"]),
        "total_checks": len(checks),
        "checks": checks,
        "telemetry": telemetry,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def print_summary(result: dict[str, Any]) -> None:
    print(f"\n=== Experiment 3: Linode VPC + Source-IP Credential Gateway (runtime={result['runtime']}) ===")
    dur = result["telemetry"].get("duration_seconds")
    print(f"Run ID: {result['run_id']}  |  Label: {result['docker_label']}  |  Duration: {dur}s")
    print("-" * 100)
    print(f"{'STATUS':<8} {'CHECK ID':<40} DESCRIPTION")
    print("-" * 100)
    for c in result["checks"]:
        status = "PASS" if c["passed"] else "FAIL"
        print(f"{status:<8} {c['id']:<40} {c['title']}")
    print("-" * 100)
    passed = result["passed_count"]
    total = result["total_checks"]
    print(f"Result: {passed}/{total} checks passed  |  all_passed={result['all_passed']}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 3 VPC source-IP credential gateway demo.")
    parser.add_argument("--runtime", default="runc", help="OCI runtime for factory containers (default: runc)")
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT,
        help=f"Path to JSON results file (default: {DEFAULT_OUTPUT})",
    )
    args = parser.parse_args(argv)

    result = run_experiment(runtime=args.runtime, output_path=Path(args.output))
    print_summary(result)
    return 0 if result["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
