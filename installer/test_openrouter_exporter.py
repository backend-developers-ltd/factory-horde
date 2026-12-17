"""Exercise the deployed OpenRouter exporter against local responses."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import yaml

from .release import COMPOSE_FILE


class KeyHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/rejected":
            self.send_error(401)
            return
        daily = {
            "scope": "workspace",
            "reset_interval": "daily",
            "resets_at": "2026-12-18T00:00:00.000Z",
            "limit_usd": 10,
            "spend_usd": 5,
            "remaining_usd": 5,
        }
        monthly = {
            **daily,
            "reset_interval": "monthly",
            "resets_at": "2027-01-01T00:00:00.000Z",
            "limit_usd": 100,
            "spend_usd": 100,
            "remaining_usd": 0,
        }
        lifetime = {**monthly, "reset_interval": None, "resets_at": None, "limit_usd": 200, "remaining_usd": 100}
        if self.path == "/malformed":
            daily["resets_at"] = "invalid"
        budgets = [daily, monthly, lifetime] if self.path == "/exhausted" else [daily]
        body = json.dumps(
            {"data": {"budgets": budgets, "effective_budget": monthly if self.path == "/exhausted" else daily}}
        )
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[:10].encode() if self.path == "/truncated" else body.encode())


def test_exporter_recovers_and_distinguishes_workspace_windows() -> None:
    compose = yaml.safe_load((Path(__file__).resolve().parents[1] / COMPOSE_FILE).read_text())
    exporter: dict[str, Any] = {"__name__": "exporter"}
    exec(compose["services"]["openrouter-usage-exporter"]["entrypoint"][2], exporter)
    with HTTPServer(("127.0.0.1", 0), KeyHandler) as server:

        def poll(path: str) -> list[str]:
            thread = threading.Thread(target=server.handle_request, daemon=True)
            thread.start()
            lines = exporter["poll"](f"http://127.0.0.1:{server.server_port}/{path}", "test")
            thread.join(timeout=2)
            return lines

        assert 'openrouter_key_state{state="ok"} 1' in poll("ok")
        for path in ("truncated", "malformed"):
            failed = poll(path)
            assert 'openrouter_key_state{state="unreachable"} 1' in failed
            assert "openrouter_key_response_status 200" in failed
            assert not any(line.startswith("openrouter_budget_") for line in failed)
        assert 'openrouter_key_state{state="rejected"} 1' in poll("rejected")
        lines = poll("exhausted")

    assert 'openrouter_key_state{state="exhausted"} 1' in lines
    assert 'openrouter_budget_remaining_usd{scope="workspace",reset_interval="daily"} 5.0' in lines
    assert 'openrouter_budget_remaining_usd{scope="workspace",reset_interval="monthly"} 0.0' in lines
    assert 'openrouter_budget_remaining_usd{scope="workspace",reset_interval="lifetime"} 100.0' in lines
    assert 'openrouter_budget_effective{scope="workspace",reset_interval="monthly"} 1' in lines
    assert 'openrouter_budget_effective{scope="workspace",reset_interval="daily"} 0' in lines
    assert sum(line.startswith("openrouter_budget_reset_timestamp_seconds{") for line in lines) == 2
